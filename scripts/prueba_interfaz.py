"""Prueba de la interfaz (requiere REGISTRO=mysql): cuentas, tienda del huésped y administración.

Uso:  python scripts/prueba_interfaz.py --admin-email X --admin-clave Y [--app ...] [--sim ...]
"""
from __future__ import annotations

import argparse
import base64
import os
import secrets
import sys
import time

import httpx

JPG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////"
    "////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA=")


def esperar(fn, segundos=20, cada=0.3):
    fin = time.time() + segundos
    while time.time() < fin:
        r = fn()
        if r:
            return r
        time.sleep(cada)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="http://127.0.0.1:8100")
    ap.add_argument("--sim", default="http://127.0.0.1:8101")
    ap.add_argument("--token", default=os.environ.get("TOKEN_LAB", "cambiar-esto"))
    ap.add_argument("--admin-email", required=True)
    ap.add_argument("--admin-clave", required=True)
    a = ap.parse_args()
    lab = httpx.Client(base_url=a.app, headers={"x-token": a.token}, timeout=10)
    sim = httpx.Client(base_url=a.sim, headers={"x-token": a.token}, timeout=10)
    huesped = httpx.Client(base_url=a.app, timeout=10)
    admin = httpx.Client(base_url=a.app, timeout=10)
    fallas = 0

    def paso(ok, texto):
        nonlocal fallas
        print(("  OK   " if ok else "  FALLA ") + texto)
        fallas += 0 if ok else 1

    def foto(camara):
        sol = esperar(lambda: (lab.get("/api/camara/pendientes", params={"camara": camara}).json() or [None])[0])
        return sol and lab.post("/api/camara/foto", data={"camara": camara, "solicitud": str(sol["id"])},
                                files={"foto": ("f.jpg", JPG, "image/jpeg")}).status_code == 200

    print("Cuentas")
    email = f"huesped-{secrets.token_hex(3)}@prueba.com"
    paso(huesped.get("/api/tienda/catalogo").status_code == 401, "sin sesión no se ve la tienda")
    def ficha(**kw):
        d = {"nombre": "Ana María", "apellido": "Huésped Gómez", "documento": "4.123.456", "nacionalidad": "paraguaya",
             "direccion": "Av. San Blas 123", "pais": "Paraguay", "email": email, "telefono": "+595981000000",
             "clave": "clave-segura-1", "clave2": "clave-segura-1"}
        return d | kw
    paso(huesped.post("/api/cuenta/registro", json=ficha(clave="corta", clave2="corta")).status_code == 422, "clave corta rechazada")
    paso(huesped.post("/api/cuenta/registro", json=ficha(clave2="otra-clave-1")).status_code == 422, "las dos claves tienen que coincidir")
    for campo in ("apellido", "documento", "nacionalidad", "direccion", "pais", "telefono"):
        paso(huesped.post("/api/cuenta/registro", json=ficha(**{campo: " "})).status_code == 422, f"sin {campo} no se registra")
    r = huesped.post("/api/cuenta/registro", json=ficha())
    paso(r.status_code == 200 and "vs" in huesped.cookies, "registro crea la cuenta y deja la sesión abierta")
    paso(r.json().get("nombre_completo") == "Ana María Huésped Gómez" and r.json().get("documento") == "4.123.456",
         "se guardan nombre, apellido y documento")
    r = httpx.post(a.app + "/api/cuenta/registro", json=ficha(nombre="Otra"))
    paso(r.status_code == 422, "no se puede registrar dos veces el mismo email")
    paso(httpx.post(a.app + "/api/cuenta/ingresar", json={"email": email, "clave": "mala-clave"}).status_code == 401, "clave incorrecta rechazada")
    paso(huesped.get("/api/admin/resumen").status_code == 403, "un huésped no entra a administración")

    print("Compra del huésped")
    cat = huesped.get("/api/tienda/catalogo").json()
    visi = next(p for p in cat if p["id"] == "visicooler")
    prod = visi["productos"][0]
    r = huesped.post("/api/tienda/pedidos", json={"puerta": "visicooler", "items": [{"producto_id": prod["producto_id"]}]})
    paso(r.status_code == 200, "compra iniciada")
    pid = r.json()["id"]
    paso(foto("cam-visicooler"), "foto de antes")
    esperar(lambda: sim.get("/api/estado").json()[0]["cerradura_liberada"])
    sim.post("/api/puerta/visicooler/abrir")
    esperar(lambda: "abierta" in [e["estado"] for e in huesped.get(f"/api/tienda/pedidos/{pid}").json()["eventos"]])
    sim.post("/api/puerta/visicooler/cerrar")
    paso(foto("cam-visicooler"), "foto de después")
    fin = esperar(lambda: (d := huesped.get(f"/api/tienda/pedidos/{pid}").json())["terminado"] and d, 15)
    paso(bool(fin) and fin["estado"] == "completado", f"pedido completado ({fin and fin['estado']})")
    paso(any(p["id"] == pid for p in huesped.get("/api/tienda/mis-pedidos").json()), "aparece en 'mis compras'")
    otro = httpx.Client(base_url=a.app)
    otro.post("/api/cuenta/registro", json=ficha(nombre="Beto", email=f"b-{secrets.token_hex(3)}@prueba.com"))
    paso(otro.get(f"/api/tienda/pedidos/{pid}").status_code == 404, "otro huésped no ve ese pedido")

    print("Administración")
    r = admin.post("/api/cuenta/ingresar", json={"email": a.admin_email, "clave": a.admin_clave})
    paso(r.status_code == 200 and r.json()["rol"] == "admin", "admin ingresa")
    res = admin.get("/api/admin/resumen").json()
    paso(res["ventas_24h"]["pedidos"] >= 1, f"resumen: {res['ventas_24h']}")
    peds = admin.get("/api/admin/pedidos").json()
    paso(any(p["id"] == pid and p["usuario"]["nombre"] == "Ana María Huésped Gómez" for p in peds), "el pedido figura con el nombre del huésped")
    paso(admin.get(f"/fotos/{fin['foto_despues']}").status_code == 200, "el admin ve las fotos sin token de laboratorio")
    sku = "TEST-" + secrets.token_hex(3)
    r = admin.post("/api/admin/productos", json={"sku": sku, "nombre": "Jugo de prueba", "categoria": "bebida", "precio_gs": 7500})
    paso(r.status_code == 200, "alta de producto")
    nuevo = r.json()["id"]
    paso(admin.post("/api/admin/productos", json={"sku": sku, "nombre": "x", "precio_gs": 1}).status_code == 422, "SKU repetido rechazado")
    r = admin.put(f"/api/admin/productos/{nuevo}", json={"sku": sku, "nombre": "Jugo de prueba", "categoria": "bebida", "precio_gs": 8000, "activo": True})
    paso(r.status_code == 200, "edición de precio")
    r = admin.put("/api/admin/stock", json={"puerta": "visicooler", "producto_id": nuevo, "cantidad": 5, "minimo": 1})
    paso(r.status_code == 200, "se agrega el producto a la puerta con 5 unidades")
    visi = next(p for p in huesped.get("/api/tienda/catalogo").json() if p["id"] == "visicooler")
    paso(any(x["producto_id"] == nuevo and x["stock"] == 5 and x["precio_gs"] == 8000 for x in visi["productos"]), "el huésped ve el producto nuevo con su precio")
    paso(admin.delete(f"/api/admin/stock/visicooler/{nuevo}").status_code == 422, "no se quita de la puerta con stock > 0")
    admin.put("/api/admin/stock", json={"puerta": "visicooler", "producto_id": nuevo, "cantidad": 0, "minimo": 1})
    paso(admin.delete(f"/api/admin/stock/visicooler/{nuevo}").status_code == 200, "con stock 0 se quita de la puerta")
    movs = admin.get("/api/admin/movimientos", params={"puerta": "visicooler"}).json()
    paso(any(m["producto_id"] == nuevo and m["cantidad"] == 5 for m in movs), "los movimientos de stock quedan registrados")
    usrs = admin.get("/api/admin/usuarios").json()
    ana = next(u for u in usrs if u["email"] == email)
    paso(ana["pedidos"] >= 1, "el listado de usuarios muestra sus compras")
    paso(ana["documento"] == "4.123.456" and ana["pais"] == "Paraguay" and ana["telefono"] == "+595981000000",
         "administración ve documento, país y celular")
    paso(admin.put(f"/api/admin/usuarios/{ana['id']}", json={"activo": False}).status_code == 200, "desactivar huésped")
    paso(huesped.get("/api/tienda/catalogo").status_code == 401, "el huésped desactivado pierde la sesión")
    admin.put(f"/api/admin/usuarios/{ana['id']}", json={"activo": True})
    yo = admin.get("/api/cuenta/yo").json()
    paso(admin.put(f"/api/admin/usuarios/{yo['id']}", json={"activo": False}).status_code == 422, "el admin no puede desactivarse a sí mismo")
    paso(admin.post("/api/admin/puertas/armario/liberar", json={"segundos": 3}).status_code == 200, "apertura manual para reponer")
    paso(bool(esperar(lambda: sim.get("/api/estado").json()[1]["cerradura_liberada"], 3)), "el simulador ve la cerradura liberada")
    aud = admin.get("/api/admin/auditoria").json()
    paso({"producto_nuevo", "stock", "usuario_editar", "liberar_puerta"} <= {x["accion"] for x in aud}, "auditoría de acciones del admin")
    paso(admin.post("/api/cuenta/salir").status_code == 200 and admin.get("/api/admin/resumen").status_code == 401, "salir cierra la sesión")

    print(f"\n{'TODO OK' if not fallas else f'{fallas} FALLAS'}")
    return 1 if fallas else 0


if __name__ == "__main__":
    sys.exit(main())
