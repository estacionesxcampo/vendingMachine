"""De dónde salen las fotos de verificación.

Interfaz única: `await fuente.pedir_foto(camara, pedido_id, etapa, segundos) -> Path | None`.

  - FuenteCelular: laboratorio. Deja un pedido pendiente que ve la página /camara del
    celular; cuando alguien saca la foto y la sube, se entrega.
  - FuenteCarpeta: producción. Las cámaras IP suben por FTP a datos/ftp/<camara>/;
    se toma la primera foto que llega después del pedido.

Las dos guardan la foto final en el mismo lugar (datos/fotos/AAAA/MM/DD/<pedido>/),
que después se sube a S3.
"""
from __future__ import annotations

import asyncio
import itertools
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class FuenteFotos(Protocol):
    async def pedir_foto(self, camara: str, pedido_id: str, etapa: str, segundos: float) -> Path | None: ...


def ruta_final(datos: Path, pedido_id: str, etapa: str, camara: str, ext: str = ".jpg") -> Path:
    dia = time.strftime("%Y/%m/%d")
    d = datos / "fotos" / dia / pedido_id
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{etapa}_{camara}_{time.strftime('%H%M%S')}{ext}"


@dataclass
class SolicitudFoto:
    id: int
    camara: str
    pedido_id: str
    etapa: str
    creada: float = field(default_factory=time.time)
    futuro: asyncio.Future | None = None

    def publico(self) -> dict:
        return {"id": self.id, "camara": self.camara, "pedido": self.pedido_id, "etapa": self.etapa,
                "hace_segundos": round(time.time() - self.creada)}


class FuenteCelular:
    def __init__(self, datos: Path):
        self.datos = datos
        self._ids = itertools.count(1)
        self.pendientes: dict[int, SolicitudFoto] = {}
        self._visto: dict[str, float] = {}   # última vez que la página /camara consultó por cada cámara

    SIN_CELULAR = 10     # si la página de cámara no consultó en estos segundos, no hay nadie para sacar la foto
    ESPERA_SIN_CELULAR = 3

    def conectada(self, camara: str) -> bool:
        return time.time() - self._visto.get(camara, 0) < self.SIN_CELULAR

    async def pedir_foto(self, camara, pedido_id, etapa, segundos):
        s = SolicitudFoto(next(self._ids), camara, pedido_id, etapa, futuro=asyncio.get_running_loop().create_future())
        self.pendientes[s.id] = s
        limite = time.time() + segundos
        minimo = time.time() + self.ESPERA_SIN_CELULAR
        try:
            while time.time() < limite:
                try:
                    return await asyncio.wait_for(asyncio.shield(s.futuro), timeout=min(1.0, max(0.05, limite - time.time())))
                except asyncio.TimeoutError:
                    # Nadie tiene abierta la página de cámara: no hacer esperar al cliente por una foto que no va a llegar.
                    if time.time() >= minimo and not self.conectada(camara):
                        return None
            return None
        finally:
            self.pendientes.pop(s.id, None)

    def listar(self, camara: str | None = None) -> list[dict]:
        if camara:
            self._visto[camara] = time.time()
        return [s.publico() for s in self.pendientes.values() if camara in (None, "", s.camara)]

    def entregar(self, camara: str, contenido: bytes, solicitud_id: int | None = None, ext: str = ".jpg") -> tuple[Path, dict | None]:
        """Guarda una foto subida. Si hay un pedido pendiente para esa cámara, lo cumple."""
        sol = self.pendientes.get(solicitud_id) if solicitud_id else None
        if sol is None:
            sol = next((s for s in self.pendientes.values() if s.camara == camara), None)
        if sol is None:
            # Foto suelta (sin pedido): queda en la carpeta de entrada, igual que un FTP.
            d = self.datos / "ftp" / camara
            d.mkdir(parents=True, exist_ok=True)
            ruta = d / f"{time.strftime('%Y%m%d_%H%M%S')}{ext}"
            ruta.write_bytes(contenido)
            return ruta, None
        ruta = ruta_final(self.datos, sol.pedido_id, sol.etapa, camara, ext)
        ruta.write_bytes(contenido)
        if sol.futuro and not sol.futuro.done():
            sol.futuro.set_result(ruta)
        return ruta, sol.publico()


class FuenteCarpeta:
    """Espera la primera imagen nueva en datos/ftp/<camara>/ (donde escribe el FTP)."""

    EXT = {".jpg", ".jpeg", ".png"}

    def __init__(self, datos: Path, intervalo: float = 1.0):
        self.datos = datos
        self.intervalo = intervalo

    async def pedir_foto(self, camara, pedido_id, etapa, segundos):
        carpeta = self.datos / "ftp" / camara
        carpeta.mkdir(parents=True, exist_ok=True)
        desde = time.time()
        limite = desde + segundos
        while time.time() < limite:
            nuevas = sorted((p for p in carpeta.iterdir() if p.suffix.lower() in self.EXT and p.stat().st_mtime >= desde),
                            key=lambda p: p.stat().st_mtime)
            if nuevas:
                await asyncio.sleep(0.5)  # que termine de escribirse
                destino = ruta_final(self.datos, pedido_id, etapa, camara, nuevas[0].suffix.lower())
                shutil.copy2(nuevas[0], destino)
                return destino
            await asyncio.sleep(self.intervalo)
        return None
