"""Pedidos y su registro.

Dos registros con los mismos métodos:
  - RegistroArchivo: datos/pedidos.jsonl (laboratorio sin MySQL).
  - RegistroMySQL (vending/db.py): base `vending` en MySQL. Se elige con REGISTRO=mysql.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

ESTADOS_FINALES = {"completado", "revisar", "pago_rechazado", "no_abrio", "error"}


@dataclass
class Pedido:
    puerta: str
    items: list[dict]               # [{"producto_id", "nombre", "cantidad", "precio_gs"}]
    id: str = field(default_factory=lambda: time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4])
    estado: str = "nuevo"
    creado: float = field(default_factory=time.time)
    pago_ref: str | None = None
    foto_antes: str | None = None
    foto_despues: str | None = None
    verificacion: dict | None = None
    alerta: str | None = None
    usuario_id: int | None = None
    eventos: list[dict] = field(default_factory=list)
    _al_cambiar: Callable[["Pedido"], None] | None = field(default=None, repr=False, compare=False)

    @property
    def monto(self) -> int:
        return sum(int(i["cantidad"]) * int(i["precio_gs"]) for i in self.items)

    @property
    def productos(self) -> list[str]:
        return [f'{i["cantidad"]} x {i["nombre"]}' if i["cantidad"] != 1 else i["nombre"] for i in self.items]

    @property
    def terminado(self) -> bool:
        return self.estado in ESTADOS_FINALES

    def evento(self, estado: str, detalle: str = "") -> None:
        self.estado = estado
        self.eventos.append({"t": round(time.time(), 3), "estado": estado, "detalle": detalle})
        if self._al_cambiar:
            self._al_cambiar(self)

    def a_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if not k.startswith("_")}
        d["items"] = [dict(i) for i in self.items]
        d["eventos"] = [dict(e) for e in self.eventos]
        d.update(monto=self.monto, productos=self.productos, terminado=self.terminado)
        return d


class Registro(Protocol):
    def guardar(self, p: Pedido) -> None: ...
    def registrar_pago(self, p: Pedido, pasarela: str, tipo: str, aprobado: bool, referencia: str | None, detalle: str) -> None: ...
    def obtener(self, pid: str) -> dict | None: ...
    def ultimos(self, n: int = 20) -> list[dict]: ...


class RegistroArchivo:
    def __init__(self, datos: Path):
        self.archivo = datos / "pedidos.jsonl"
        self.activos: dict[str, Pedido] = {}

    def guardar(self, p: Pedido) -> None:
        nuevo_final = p.terminado and p.id in self.activos
        self.activos[p.id] = p
        if nuevo_final:
            with self.archivo.open("a", encoding="utf-8") as f:
                f.write(json.dumps(p.a_dict(), ensure_ascii=False) + "\n")
            del self.activos[p.id]

    def registrar_pago(self, p, pasarela, tipo, aprobado, referencia, detalle) -> None:
        pass  # queda en los eventos del pedido

    def obtener(self, pid: str) -> dict | None:
        if pid in self.activos:
            return self.activos[pid].a_dict()
        return next((d for d in self.ultimos(500) if d["id"] == pid), None)

    def ultimos(self, n: int = 20) -> list[dict]:
        vistos: dict[str, dict] = {}
        if self.archivo.exists():
            for linea in self.archivo.read_text(encoding="utf-8").splitlines()[-n:]:
                d = json.loads(linea)
                vistos[d["id"]] = d
        for p in self.activos.values():
            vistos[p.id] = p.a_dict()
        return sorted(vistos.values(), key=lambda d: d["creado"], reverse=True)[:n]
