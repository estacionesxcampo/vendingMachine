"""Prueba automática del flujo completo contra el sistema corriendo (broker + simulador + app).

Hace de huésped y de celular: compra, sube la foto de antes, abre y cierra la puerta
en el simulador, sube la foto de después y verifica que el pedido termine "completado".
También prueba el caso "el cliente nunca abre".

Uso:  python scripts/prueba_punta_a_punta.py [--app http://127.0.0.1:8100] [--sim http://127.0.0.1:8101]
"""
from __future__ import annotations

import argparse
import base64
import os
import sys
import time

import httpx

# JPG mínimo válido (1x1) para simular la foto del celular.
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
    a = ap.parse_args()
    app = httpx.Client(base_url=a.app, headers={"x-token": a.token}, timeout=10)
    sim = httpx.Client(base_url=a.sim, headers={"x-token": a.token}, timeout=10)
    fallas = 0

    def paso(ok: bool, texto: str):
        nonlocal fallas
        print(("  OK   " if ok else "  FALLA ") + texto)
        fallas += 0 if ok else 1

    def estado(pid):
        return app.get(f"/api/pedidos/{pid}").json()

    def subir_foto(camara):
        sol = esperar(lambda: (app.get("/api/camara/pendientes", params={"camara": camara}).json() or [None])[0])
        if not sol:
            return None
        r = app.post("/api/camara/foto", data={"camara": camara, "solicitud": str(sol["id"])},
                     files={"foto": ("foto.jpg", JPG, "image/jpeg")})
        return r.json().get("solicitud")

    puertas = app.get("/api/puertas").json()
    paso(all(p["en_linea"] for p in puertas), f"Shelly en línea: {[p['puerta'] for p in puertas]}")
    paso(all(p["abierta"] is False for p in puertas), "todas las puertas empiezan cerradas")

    def stock(puerta, pid):
        return next(x["stock"] for x in app.get("/api/productos", params={"puerta": puerta}).json() if x["producto_id"] == pid)

    print(f"Registro: {app.get('/api/sistema').json()['registro']}")
    print("Caso 1: compra normal en el visicooler (2 unidades)")
    prod = app.get("/api/productos", params={"puerta": "visicooler"}).json()[0]
    antes_stock = stock("visicooler", prod["producto_id"])
    r = app.post("/api/pedidos", json={"puerta": "visicooler", "items": [{"producto_id": prod["producto_id"], "cantidad": 99}]})
    paso(r.status_code == 422, "pedir más de lo que hay en stock se rechaza")
    p = app.post("/api/pedidos", json={"puerta": "visicooler", "items": [{"producto_id": prod["producto_id"], "cantidad": 2}]}).json()
    paso(p["monto"] == 2 * prod["precio_gs"], f"el monto sale del precio de la base: Gs. {p['monto']}")
    pid = p["id"]
    paso(bool(subir_foto("cam-visicooler")), "foto de ANTES subida")
    paso(bool(esperar(lambda: sim.get("/api/estado").json()[0]["cerradura_liberada"])), "cerradura liberada")
    paso(app.post("/api/pedidos", json={"puerta": "visicooler", "items": [{"producto_id": prod["producto_id"]}]}).status_code == 409, "segunda compra en la misma puerta se rechaza (ocupada)")
    sim.post("/api/puerta/visicooler/abrir")
    paso(bool(esperar(lambda: "abierta" in [e["estado"] for e in estado(pid)["eventos"]])), "el sistema vio la puerta ABIERTA")
    paso(bool(esperar(lambda: not sim.get("/api/estado").json()[0]["cerradura_liberada"], 5)), "se volvió a trabar (imán energizado) con la puerta abierta")
    sim.post("/api/puerta/visicooler/cerrar")
    paso(bool(subir_foto("cam-visicooler")), "foto de DESPUÉS subida")
    fin = esperar(lambda: (d := estado(pid))["terminado"] and d, 15)
    paso(bool(fin) and fin["estado"] == "completado", f"pedido terminado: {fin and fin['estado']}")
    if fin:
        paso(bool(fin["foto_antes"] and fin["foto_despues"]), "el pedido tiene las dos fotos")
        r = app.get(f"/fotos/{fin['foto_despues']}")
        paso(r.status_code == 200 and r.content == JPG, "la foto se puede ver desde la web")
    paso(stock("visicooler", prod["producto_id"]) == antes_stock - 2, "el stock bajó 2 unidades")
    paso(any(x["id"] == pid and x["estado"] == "completado" for x in app.get("/api/pedidos").json()), "el pedido aparece en el historial")

    print("Caso 2: el cliente paga pero nunca abre (armario)")
    snack = app.get("/api/productos", params={"puerta": "armario"}).json()[0]
    antes_snack = stock("armario", snack["producto_id"])
    p = app.post("/api/pedidos", json={"puerta": "armario", "items": [{"producto_id": snack["producto_id"]}]}).json()
    subir_foto("cam-balcon")
    fin = esperar(lambda: (d := estado(p["id"]))["terminado"] and d, int(os.environ.get("ESPERA_APERTURA", "30")) + 10)
    paso(bool(fin) and fin["estado"] == "no_abrio", f"pedido terminado: {fin and fin['estado']}")
    paso(not sim.get("/api/estado").json()[1]["cerradura_liberada"], "la cerradura quedó trabada")
    paso(stock("armario", snack["producto_id"]) == antes_snack, "el stock volvió (no se llevó nada)")
    paso(app.post("/api/pedidos", json={"puerta": "armario", "items": [{"producto_id": prod["producto_id"]}]}).status_code == 422,
         "no se puede comprar en una puerta un producto de otra")

    print("Caso 3: seguridad")
    paso(httpx.get(a.app + "/api/pedidos").status_code == 401, "sin token no se accede a la API")
    paso(app.get("/fotos/../../config/puertas.json").status_code in (403, 404), "no se pueden leer archivos fuera de fotos/")

    print(f"\n{'TODO OK' if not fallas else f'{fallas} FALLAS'}")
    return 1 if fallas else 0


if __name__ == "__main__":
    sys.exit(main())
