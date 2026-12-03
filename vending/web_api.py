"""API de la interfaz: cuentas, tienda del huésped y administración (requiere REGISTRO=mysql).

Autenticación por cookie de sesión "vs" (HttpOnly, SameSite=Lax, Secure bajo https).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pymysql
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .catalogo import ErrorCatalogo
from .cuentas import Cuentas, ErrorCuenta, publico, verificar
from .flujo import PuertaOcupada
from .pedidos import Pedido

log = logging.getLogger(__name__)
COOKIE = "vs"


# ---------- modelos de entrada ----------
class Registro(BaseModel):
    nombre: str = Field(max_length=120)
    apellido: str = Field("", max_length=120)
    documento: str = Field("", max_length=30)
    nacionalidad: str = Field("", max_length=60)
    direccion: str = Field("", max_length=200)
    pais: str = Field("", max_length=60)
    email: str = Field(max_length=190)
    telefono: str = Field("", max_length=40)       # celular (es también el WhatsApp)
    departamento: str = Field("", max_length=20)   # ya no se pide; queda para cuentas viejas
    clave: str = Field(max_length=200)
    clave2: str | None = Field(None, max_length=200)

    def datos_extra(self) -> dict:
        return {k: getattr(self, k) for k in ("apellido", "documento", "nacionalidad", "direccion", "pais")}


OBLIGATORIOS_HUESPED = {"nombre": "el nombre", "apellido": "el apellido", "documento": "el número de documento",
                        "nacionalidad": "la nacionalidad", "direccion": "la dirección", "pais": "el país",
                        "telefono": "el WhatsApp / celular"}


class Ingreso(BaseModel):
    email: str = Field(max_length=190)
    clave: str = Field(max_length=200)


class CambioClave(BaseModel):
    actual: str = Field(max_length=200)
    nueva: str = Field(max_length=200)


class Item(BaseModel):
    producto_id: int
    cantidad: int = 1


class Compra(BaseModel):
    puerta: str
    items: list[Item]


class Producto(BaseModel):
    sku: str = Field(min_length=1, max_length=40)
    nombre: str = Field(min_length=1, max_length=120)
    categoria: str = Field("bebida", max_length=40)
    precio_gs: int = Field(ge=0, le=10_000_000)
    imagen: str | None = Field(None, max_length=255)
    activo: bool = True


class StockFijar(BaseModel):
    puerta: str
    producto_id: int
    cantidad: int = Field(ge=0, le=10_000)
    minimo: int = Field(2, ge=0, le=1000)
    nota: str = Field("", max_length=200)


class UsuarioCambio(BaseModel):
    activo: bool | None = None
    rol: str | None = None
    departamento: str | None = Field(None, max_length=20)


class UsuarioNuevo(Registro):
    rol: str = "huesped"


class Liberar(BaseModel):
    segundos: int = Field(8, ge=2, le=30)
    motivo: str = Field("mantenimiento", max_length=200)


def crear_routers(cfg, db, cuentas: Cuentas, catalogo, registro, flujo, equipos) -> list[APIRouter]:
    # ---------- sesión ----------
    def usuario_actual(request: Request) -> dict:
        u = cuentas.por_sesion(request.cookies.get(COOKIE))
        if not u:
            raise HTTPException(401, "Iniciá sesión")
        return u

    def admin_actual(u: dict = Depends(usuario_actual)) -> dict:
        if u["rol"] != "admin":
            raise HTTPException(403, "Sólo administradores")
        return u

    def poner_cookie(request: Request, resp: Response, token: str) -> None:
        segura = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        resp.set_cookie(COOKIE, token, max_age=30 * 86400, httponly=True, samesite="lax", secure=segura, path="/")

    def auditar(u: dict, accion: str, detalle: dict | str) -> None:
        texto = detalle if isinstance(detalle, str) else json.dumps(detalle, ensure_ascii=False, default=str)
        with db.cursor() as c:
            c.execute("INSERT INTO auditoria (usuario_id, accion, detalle) VALUES (%s,%s,%s)", (u["id"], accion, texto[:1000]))

    # ---------- cuenta ----------
    cuenta = APIRouter(prefix="/api/cuenta")

    @cuenta.get("/opciones")
    async def _opciones():
        return {"departamentos": cfg.departamentos}

    @cuenta.post("/registro")
    async def _registro(datos: Registro, request: Request, response: Response):
        for campo, texto in OBLIGATORIOS_HUESPED.items():
            if not getattr(datos, campo).strip():
                raise HTTPException(422, f"Falta {texto}")
        if datos.clave2 is None or datos.clave != datos.clave2:
            raise HTTPException(422, "Las dos claves no coinciden")
        try:
            u = cuentas.crear(datos.email, datos.nombre, datos.clave, datos.telefono, "", **datos.datos_extra())
        except ErrorCuenta as e:
            raise HTTPException(422, str(e))
        poner_cookie(request, response, cuentas.abrir_sesion(u["id"]))
        return publico(u)

    @cuenta.post("/ingresar")
    async def _ingresar(datos: Ingreso, request: Request, response: Response):
        ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "").split(",")[0].strip()
        try:
            u, token = cuentas.ingresar(datos.email, datos.clave, ip)
        except ErrorCuenta as e:
            raise HTTPException(401, str(e))
        poner_cookie(request, response, token)
        return publico(u)

    @cuenta.post("/salir")
    async def _salir(request: Request, response: Response):
        cuentas.cerrar_sesion(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @cuenta.get("/yo")
    async def _yo(u: dict = Depends(usuario_actual)):
        return publico(u)

    @cuenta.post("/clave")
    async def _clave(datos: CambioClave, request: Request, response: Response, u: dict = Depends(usuario_actual)):
        if not verificar(datos.actual, u["clave_hash"]):
            raise HTTPException(422, "La clave actual no es correcta")
        try:
            cuentas.cambiar_clave(u["id"], datos.nueva)
        except ErrorCuenta as e:
            raise HTTPException(422, str(e))
        poner_cookie(request, response, cuentas.abrir_sesion(u["id"]))
        return {"ok": True}

    # ---------- tienda ----------
    tienda = APIRouter(prefix="/api/tienda")

    @tienda.get("/catalogo")
    async def _catalogo(u: dict = Depends(usuario_actual)):
        res = []
        for pid, p in cfg.puertas.items():
            e = equipos[pid]
            res.append({"id": pid, "nombre": p.nombre, "en_linea": bool(e.en_linea),
                        "ocupada": flujo.ocupada(pid),
                        "segundos_liberada": cfg.segundos_liberada,
                        "simulador": bool(cfg.simulador_url),
                        "productos": catalogo.listar(pid)})
        return res

    @tienda.post("/pedidos")
    async def _comprar(datos: Compra, u: dict = Depends(usuario_actual)):
        if datos.puerta not in cfg.puertas:
            raise HTTPException(404, "Puerta desconocida")
        if not equipos[datos.puerta].en_linea:
            raise HTTPException(503, "La puerta no está disponible en este momento")
        try:
            items = catalogo.preparar(datos.puerta, [i.model_dump() for i in datos.items])
            p = flujo.iniciar(Pedido(datos.puerta, items, usuario_id=u["id"]))
        except ErrorCatalogo as e:
            raise HTTPException(422, str(e))
        except PuertaOcupada:
            raise HTTPException(409, "Alguien está usando esa puerta. Probá en un minuto.")
        return p.a_dict()

    @tienda.get("/pedidos/{pid}")
    async def _pedido(pid: str, u: dict = Depends(usuario_actual)):
        d = registro.obtener(pid)
        if not d or (d.get("usuario_id") != u["id"] and u["rol"] != "admin"):
            raise HTTPException(404)
        return d

    @tienda.post("/pedidos/{pid}/simular/{accion}")
    async def _simular(pid: str, accion: str, u: dict = Depends(usuario_actual)):
        """Sólo laboratorio: abre o cierra la puerta en el Shelly simulado, como lo haría el huésped."""
        if not cfg.simulador_url or accion not in ("abrir", "cerrar"):
            raise HTTPException(404)
        d = registro.obtener(pid)
        if not d or (d.get("usuario_id") != u["id"] and u["rol"] != "admin"):
            raise HTTPException(404)
        if d.get("terminado"):
            raise HTTPException(409, "La compra ya terminó")
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5) as cli:
                r = await cli.post(f"{cfg.simulador_url.rstrip('/')}/api/puerta/{d['puerta']}/{accion}",
                                   headers={"x-token": cfg.token_lab})
                r.raise_for_status()
        except httpx.HTTPError:
            raise HTTPException(503, "El simulador no responde")
        return {"ok": True}

    @tienda.get("/mis-pedidos")
    async def _mis(u: dict = Depends(usuario_actual)):
        return registro.buscar(n=30, usuario_id=u["id"])

    # ---------- administración ----------
    adm = APIRouter(prefix="/api/admin", dependencies=[Depends(admin_actual)])

    @adm.get("/resumen")
    async def _resumen():
        hoy = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)
        with db.cursor() as c:
            c.execute("""SELECT COUNT(*) n, COALESCE(SUM(monto_gs),0) total FROM pedidos
                         WHERE creado >= %s AND estado IN ('completado','revisar')""", (hoy,))
            ventas = c.fetchone()
            c.execute("SELECT COUNT(*) n FROM pedidos WHERE estado='revisar'")
            revisar = c.fetchone()["n"]
            c.execute("""SELECT s.puerta_id puerta, pr.nombre, s.cantidad, s.minimo FROM stock s
                         JOIN productos pr ON pr.id=s.producto_id
                         WHERE pr.activo=1 AND s.cantidad <= s.minimo ORDER BY s.cantidad""")
            bajo = c.fetchall()
            c.execute("SELECT COUNT(*) n FROM usuarios WHERE rol='huesped'")
            huespedes = c.fetchone()["n"]
        return {"ventas_24h": {"pedidos": ventas["n"], "total_gs": int(ventas["total"])},
                "pedidos_a_revisar": revisar, "stock_bajo": bajo, "huespedes": huespedes,
                "puertas": [equipos[p].estado() | {"ocupada": flujo.ocupada(p)} for p in cfg.puertas]}

    @adm.get("/pedidos")
    async def _pedidos(n: int = 50, estado: str = "", puerta: str = "", usuario_id: int | None = None):
        return registro.buscar(n=n, estado=estado or None, puerta=puerta or None, usuario_id=usuario_id)

    @adm.get("/productos")
    async def _productos():
        with db.cursor() as c:
            c.execute("SELECT * FROM productos ORDER BY activo DESC, categoria, nombre")
            return c.fetchall()

    @adm.post("/productos")
    async def _producto_nuevo(datos: Producto, u: dict = Depends(admin_actual)):
        try:
            with db.cursor() as c:
                c.execute("""INSERT INTO productos (sku, nombre, categoria, precio_gs, imagen, activo)
                             VALUES (%s,%s,%s,%s,%s,%s)""",
                          (datos.sku.strip(), datos.nombre.strip(), datos.categoria, datos.precio_gs, datos.imagen, datos.activo))
                nuevo = c.lastrowid
        except pymysql.err.IntegrityError:
            raise HTTPException(422, "Ya existe un producto con ese código (SKU)")
        auditar(u, "producto_nuevo", {"id": nuevo, **datos.model_dump()})
        return {"id": nuevo}

    @adm.put("/productos/{prod_id}")
    async def _producto_editar(prod_id: int, datos: Producto, u: dict = Depends(admin_actual)):
        try:
            with db.cursor() as c:
                n = c.execute("""UPDATE productos SET sku=%s, nombre=%s, categoria=%s, precio_gs=%s, imagen=%s, activo=%s
                                 WHERE id=%s""",
                              (datos.sku.strip(), datos.nombre.strip(), datos.categoria, datos.precio_gs, datos.imagen,
                               datos.activo, prod_id))
        except pymysql.err.IntegrityError:
            raise HTTPException(422, "Ya existe un producto con ese código (SKU)")
        if not n:  # MySQL cuenta 0 filas si no cambió nada: confirmar que exista
            with db.cursor() as c:
                c.execute("SELECT id FROM productos WHERE id=%s", (prod_id,))
                if not c.fetchone():
                    raise HTTPException(404)
        auditar(u, "producto_editar", {"id": prod_id, **datos.model_dump()})
        return {"ok": True}

    @adm.get("/stock")
    async def _stock(puerta: str):
        if puerta not in cfg.puertas:
            raise HTTPException(404)
        with db.cursor() as c:
            c.execute("""SELECT pr.id producto_id, pr.sku, pr.nombre, pr.categoria, pr.precio_gs, pr.activo,
                                s.cantidad, s.minimo, (s.producto_id IS NOT NULL) asignado
                         FROM productos pr LEFT JOIN stock s ON s.producto_id=pr.id AND s.puerta_id=%s
                         ORDER BY asignado DESC, pr.categoria, pr.nombre""", (puerta,))
            filas = c.fetchall()
        for f in filas:
            f["asignado"] = bool(f["asignado"])
            f["activo"] = bool(f["activo"])
        return filas

    @adm.put("/stock")
    async def _stock_fijar(datos: StockFijar, u: dict = Depends(admin_actual)):
        if datos.puerta not in cfg.puertas:
            raise HTTPException(404, "Puerta desconocida")
        ahora = datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            with db.cursor() as c:
                c.execute("SELECT cantidad FROM stock WHERE puerta_id=%s AND producto_id=%s FOR UPDATE",
                          (datos.puerta, datos.producto_id))
                fila = c.fetchone()
                previo = fila["cantidad"] if fila else 0
                c.execute("""INSERT INTO stock (puerta_id, producto_id, cantidad, minimo) VALUES (%s,%s,%s,%s)
                             ON DUPLICATE KEY UPDATE cantidad=%s, minimo=%s""",
                          (datos.puerta, datos.producto_id, datos.cantidad, datos.minimo, datos.cantidad, datos.minimo))
                dif = datos.cantidad - previo
                if dif:
                    c.execute("""INSERT INTO movimientos_stock (puerta_id, producto_id, cantidad, motivo, nota, creado)
                                 VALUES (%s,%s,%s,%s,%s,%s)""",
                              (datos.puerta, datos.producto_id, dif, "reposicion" if dif > 0 else "ajuste",
                               datos.nota or f"admin {u['email']}", ahora))
        except pymysql.err.IntegrityError:
            raise HTTPException(422, "Producto inexistente")
        auditar(u, "stock", datos.model_dump() | {"previo": previo})
        return {"ok": True, "previo": previo}

    @adm.delete("/stock/{puerta}/{prod_id}")
    async def _stock_quitar(puerta: str, prod_id: int, u: dict = Depends(admin_actual)):
        with db.cursor() as c:
            c.execute("SELECT cantidad FROM stock WHERE puerta_id=%s AND producto_id=%s", (puerta, prod_id))
            fila = c.fetchone()
            if not fila:
                raise HTTPException(404)
            if fila["cantidad"]:
                raise HTTPException(422, "Primero dejá el stock en 0")
            c.execute("DELETE FROM stock WHERE puerta_id=%s AND producto_id=%s", (puerta, prod_id))
        auditar(u, "stock_quitar", {"puerta": puerta, "producto_id": prod_id})
        return {"ok": True}

    @adm.get("/movimientos")
    async def _movimientos(puerta: str = "", n: int = 100):
        with db.cursor() as c:
            c.execute(f"""SELECT m.*, pr.nombre FROM movimientos_stock m JOIN productos pr ON pr.id=m.producto_id
                          {'WHERE m.puerta_id=%s' if puerta else ''} ORDER BY m.id DESC LIMIT %s""",
                      ((puerta,) if puerta else ()) + (max(1, min(n, 500)),))
            return c.fetchall()

    @adm.get("/usuarios")
    async def _usuarios():
        with db.cursor() as c:
            c.execute("""SELECT u.*, (SELECT COUNT(*) FROM pedidos p WHERE p.usuario_id=u.id) pedidos,
                                (SELECT COALESCE(SUM(monto_gs),0) FROM pedidos p WHERE p.usuario_id=u.id
                                   AND p.estado IN ('completado','revisar')) gastado
                         FROM usuarios u ORDER BY u.creado DESC""")
            filas = c.fetchall()
        return [publico(f) | {"pedidos": f["pedidos"], "gastado_gs": int(f["gastado"])} for f in filas]

    @adm.post("/usuarios")
    async def _usuario_nuevo(datos: UsuarioNuevo, u: dict = Depends(admin_actual)):
        try:
            nuevo = cuentas.crear(datos.email, datos.nombre, datos.clave, datos.telefono, datos.departamento, datos.rol,
                                  **datos.datos_extra())
        except ErrorCuenta as e:
            raise HTTPException(422, str(e))
        auditar(u, "usuario_nuevo", {"id": nuevo["id"], "email": nuevo["email"], "rol": nuevo["rol"]})
        return publico(nuevo)

    @adm.put("/usuarios/{uid}")
    async def _usuario_editar(uid: int, datos: UsuarioCambio, u: dict = Depends(admin_actual)):
        if uid == u["id"] and (datos.activo is False or (datos.rol and datos.rol != "admin")):
            raise HTTPException(422, "No podés desactivarte ni quitarte el rol de administrador a vos mismo")
        if datos.rol and datos.rol not in ("huesped", "admin"):
            raise HTTPException(422, "Rol inválido")
        cambios = {k: v for k, v in datos.model_dump().items() if v is not None}
        if not cambios:
            return {"ok": True}
        with db.cursor() as c:
            n = c.execute(f"UPDATE usuarios SET {', '.join(f'{k}=%s' for k in cambios)} WHERE id=%s",
                          (*cambios.values(), uid))
            if datos.activo is False:
                c.execute("DELETE FROM sesiones WHERE usuario_id=%s", (uid,))
        auditar(u, "usuario_editar", {"id": uid, **cambios})
        return {"ok": True, "cambiados": n}

    @adm.post("/puertas/{pid}/liberar")
    async def _liberar(pid: str, datos: Liberar, u: dict = Depends(admin_actual)):
        if pid not in equipos:
            raise HTTPException(404)
        if flujo.ocupada(pid):
            raise HTTPException(409, "Hay una compra en curso en esa puerta")
        try:
            await equipos[pid].liberar(datos.segundos)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(503, f"El equipo no respondió: {e}")
        auditar(u, "liberar_puerta", {"puerta": pid, "segundos": datos.segundos, "motivo": datos.motivo})
        return {"ok": True}

    @adm.get("/auditoria")
    async def _auditoria(n: int = 100):
        with db.cursor() as c:
            c.execute("""SELECT a.*, u.email FROM auditoria a LEFT JOIN usuarios u ON u.id=a.usuario_id
                         ORDER BY a.id DESC LIMIT %s""", (max(1, min(n, 500)),))
            return c.fetchall()

    return [cuenta, tienda, adm]
