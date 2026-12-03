"""Servidor principal (FastAPI). En el EC2 corre en 127.0.0.1:8100 detrás de Apache.

Páginas de laboratorio:
  /            prueba de compra (pago simulado) y estado de puertas y pedidos
  /camara      para el celular: saca y sube las fotos de verificación
Todas piden ?token=<TOKEN_LAB>.
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from .camara import FuenteCarpeta, FuenteCelular
from .config import Config
from .flujo import Flujo, PuertaOcupada
from .marca import Marca
from .hardware import ShellyPlus1
from .mqtt_bus import MqttBus
from .pagos import crear_pasarela
from .catalogo import CatalogoMemoria, ErrorCatalogo
from .pedidos import Pedido, RegistroArchivo
from .verificacion import crear_verificador

log = logging.getLogger("vending")
WEB = Path(__file__).parent / "web"
MAX_FOTO = 15 * 1024 * 1024


class ItemPedido(BaseModel):
    producto_id: int
    cantidad: int = 1


class NuevoPedido(BaseModel):
    puerta: str
    items: list[ItemPedido]


class Reposicion(BaseModel):
    puerta: str
    producto_id: int
    cantidad: int
    nota: str = ""


def crear_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config()
    bus = MqttBus(cfg, os.environ.get("MQTT_CLIENTE", "vending-ec2"))
    equipos = {pid: ShellyPlus1(bus, p) for pid, p in cfg.puertas.items()}
    celular = FuenteCelular(cfg.datos)
    fuente = celular if cfg.fuente_fotos == "celular" else FuenteCarpeta(cfg.datos)
    db = cuentas = None
    if cfg.registro == "mysql":
        from .cuentas import Cuentas
        from .db import BaseDatos, CatalogoMySQL, RegistroMySQL
        db = BaseDatos(cfg)
        registro, catalogo, cuentas = RegistroMySQL(db), CatalogoMySQL(db), Cuentas(db)
    else:
        registro, catalogo = RegistroArchivo(cfg.datos), CatalogoMemoria(cfg.archivo_productos)
    flujo = Flujo(cfg, equipos, crear_pasarela(cfg.pago), fuente, crear_verificador(cfg.verificador), registro, catalogo)

    @asynccontextmanager
    async def vida(_app):
        if db is not None:
            db.migrar()
            db.sincronizar_puertas()
            if cfg.cargar_ejemplo:
                db.cargar_ejemplo(cfg.archivo_productos)
        await bus.iniciar()
        for e in equipos.values():
            await e.refrescar()
        yield
        await bus.detener()

    app = FastAPI(title="Expendedora", lifespan=vida)

    if cuentas is not None:
        from .web_api import COOKIE, crear_routers
        for r in crear_routers(cfg, db, cuentas, catalogo, registro, flujo, equipos):
            app.include_router(r)

    def es_admin(request: Request) -> bool:
        if cuentas is None:
            return False
        u = cuentas.por_sesion(request.cookies.get(COOKIE))
        return bool(u and u["rol"] == "admin")

    @app.middleware("http")
    async def _token(request: Request, call_next):
        """Las rutas de laboratorio piden TOKEN_LAB; las de la interfaz usan la sesión del usuario."""
        ruta = request.url.path
        if ruta.startswith(("/api/cuenta", "/api/tienda", "/api/admin")):
            return await call_next(request)
        if ruta.startswith(("/api", "/fotos")):
            tok = request.headers.get("x-token") or request.query_params.get("token")
            if tok != cfg.token_lab and not (ruta.startswith("/fotos") and es_admin(request)):
                return JSONResponse({"detail": "token inválido"}, status_code=401)
        return await call_next(request)

    marca = Marca()

    def pagina(nombre: str) -> HTMLResponse:
        return HTMLResponse(marca.aplicar((WEB / nombre).read_text(encoding="utf-8")), headers={"Cache-Control": "no-cache"})

    @app.get("/")
    async def _inicio():
        return RedirectResponse("/tienda" if cuentas is not None else "/lab")

    @app.get("/tienda", response_class=HTMLResponse)
    async def _tienda():
        return pagina("tienda.html")

    @app.get("/admin", response_class=HTMLResponse)
    async def _admin():
        return pagina("admin.html")

    @app.get("/logo.svg")
    async def _logo():
        return Response(marca.svg_archivo(), media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})

    @app.get("/lab", response_class=HTMLResponse)
    async def _compra():
        return pagina("compra.html")

    @app.get("/camara", response_class=HTMLResponse)
    async def _camara():
        return pagina("camara.html")

    @app.get("/api/puertas")
    async def _puertas():
        return [e.estado() | {"camara": cfg.puertas[pid].camara} for pid, e in equipos.items()]

    @app.get("/api/sistema")
    async def _sistema():
        return {"registro": cfg.registro, "pago": cfg.pago, "verificador": cfg.verificador, "fotos": cfg.fuente_fotos}

    @app.get("/api/camaras")
    async def _camaras():
        return sorted({p.camara for p in cfg.puertas.values()})

    @app.post("/api/pedidos")
    async def _nuevo(datos: NuevoPedido):
        try:
            if datos.puerta not in cfg.puertas:
                raise KeyError(datos.puerta)
            items = catalogo.preparar(datos.puerta, [i.model_dump() for i in datos.items])
            p = flujo.iniciar(Pedido(datos.puerta, items))
        except ErrorCatalogo as e:
            raise HTTPException(422, str(e))
        except KeyError:
            raise HTTPException(404, "Puerta desconocida")
        except PuertaOcupada:
            raise HTTPException(409, "Esa puerta tiene una compra en curso")
        return p.a_dict()

    @app.get("/api/productos")
    async def _productos(puerta: str):
        if puerta not in cfg.puertas:
            raise HTTPException(404, "Puerta desconocida")
        return catalogo.listar(puerta)

    @app.post("/api/stock")
    async def _reponer(datos: Reposicion):
        if datos.puerta not in cfg.puertas:
            raise HTTPException(404, "Puerta desconocida")
        if not -1000 <= datos.cantidad <= 1000 or datos.cantidad == 0:
            raise HTTPException(422, "Cantidad inválida")
        try:
            queda = catalogo.reponer(datos.puerta, datos.producto_id, datos.cantidad, datos.nota)
        except Exception as e:  # producto inexistente (clave foránea) u otro error de datos
            raise HTTPException(422, f"No se pudo reponer: {e.__class__.__name__}")
        return {"puerta": datos.puerta, "producto_id": datos.producto_id, "stock": queda}

    @app.get("/api/pedidos")
    async def _pedidos(n: int = 20):
        return registro.ultimos(n)

    @app.get("/api/pedidos/{pid}")
    async def _pedido(pid: str):
        d = registro.obtener(pid)
        if not d:
            raise HTTPException(404)
        return d

    @app.get("/api/camara/pendientes")
    async def _pendientes(camara: str = ""):
        return celular.listar(camara)

    @app.post("/api/camara/foto")
    async def _subir(camara: str = Form(...), foto: UploadFile = File(...), solicitud: int | None = Form(None)):
        if camara not in {p.camara for p in cfg.puertas.values()}:
            raise HTTPException(404, "Cámara desconocida")
        contenido = await foto.read(MAX_FOTO + 1)
        if len(contenido) > MAX_FOTO:
            raise HTTPException(413, "Foto demasiado grande")
        if not contenido.startswith((b"\xff\xd8", b"\x89PNG")):
            raise HTTPException(415, "Sólo JPG o PNG")
        ext = ".png" if contenido.startswith(b"\x89PNG") else ".jpg"
        ruta, sol = celular.entregar(camara, contenido, solicitud, ext)
        return {"guardada": str(ruta.relative_to(cfg.datos)), "solicitud": sol}

    @app.get("/fotos/{ruta:path}")
    async def _foto(ruta: str):
        base = (cfg.datos / "fotos").resolve()
        archivo = (base / ruta).resolve()
        if base not in archivo.parents or not archivo.is_file():
            raise HTTPException(404)
        return FileResponse(archivo)

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    uvicorn.run(crear_app(), host=os.environ.get("APP_HOST", "127.0.0.1"), port=int(os.environ.get("APP_PUERTO", "8100")))


if __name__ == "__main__":
    main()
