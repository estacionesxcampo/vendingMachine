"""Verificación de lo que se llevó el cliente, comparando foto de antes y de después.

Interfaz: `await verificador.verificar(pedido, foto_antes, foto_despues) -> Resultado`.
Hoy hay un verificador simulado; la IA real (LLM con visión, y más adelante un modelo
propio) se enchufa escribiendo otra clase con el mismo método.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass
class Resultado:
    estado: str                     # "ok" | "revisar" | "sin_foto"
    detalle: str = ""
    detectado: list[dict] = field(default_factory=list)   # [{"producto": "...", "cantidad": 1}]
    confianza: float | None = None


class Verificador(Protocol):
    async def verificar(self, pedido, foto_antes: Path | None, foto_despues: Path | None) -> Resultado: ...


class VerificadorSimulado:
    """Devuelve "ok" si hay foto de después (o lo que diga VERIFICACION_SIMULADA)."""

    async def verificar(self, pedido, foto_antes, foto_despues):
        if foto_despues is None:
            return Resultado("sin_foto", "No llegó la foto de después")
        forzado = os.environ.get("VERIFICACION_SIMULADA", "ok")
        kb = round(Path(foto_despues).stat().st_size / 1024)
        return Resultado(
            estado=forzado,
            detalle=f"Simulado: foto de después de {kb} KB" + ("" if foto_antes else ", sin foto de antes"),
            detectado=[{"producto": i, "cantidad": 1} for i in pedido.productos],
            confianza=1.0 if forzado == "ok" else 0.4,
        )


def crear_verificador(nombre: str) -> Verificador:
    if nombre == "simulado":
        return VerificadorSimulado()
    raise ValueError(f"Verificador desconocido: {nombre}")
