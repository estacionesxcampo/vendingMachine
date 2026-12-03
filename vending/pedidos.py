"""Pedidos y su registro.

Fase 1: en memoria + un archivo pedidos.jsonl (una línea por pedido terminado).
Fase 2: se reemplaza RegistroPedidos por uno que escriba en MySQL, con los mismos métodos.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Pedido:
    puerta: str
    productos: list[str]
    monto: int                      # en guaraníes
    id: str = field(default_factory=lambda: time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4])
    estado: str = "nuevo"
    creado: float = field(default_factory=time.time)
    pago_ref: str | None = None
    foto_antes: str | None = None
    foto_despues: str | None = None
    verificacion: dict | None = None
    alerta: str | None = None
    eventos: list[dict] = field(default_factory=list)

    def evento(self, estado: str, detalle: str = "") -> None:
        self.estado = estado
        self.eventos.append({"t": round(time.time(), 2), "estado": estado, "detalle": detalle})

    @property
    def terminado(self) -> bool:
        return self.estado in ESTADOS_FINALES

    def a_dict(self) -> dict:
        d = asdict(self)
        d["terminado"] = self.terminado
        return d


ESTADOS_FINALES = {"completado", "revisar", "pago_rechazado", "no_abrio", "error"}


class RegistroPedidos:
    def __init__(self, datos: Path):
        self.archivo = datos / "pedidos.jsonl"
        self.activos: dict[str, Pedido] = {}

    def guardar(self, p: Pedido) -> None:
        self.activos[p.id] = p
        if p.terminado:
            with self.archivo.open("a", encoding="utf-8") as f:
                f.write(json.dumps(p.a_dict(), ensure_ascii=False) + "\n")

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
