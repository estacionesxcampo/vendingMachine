"""Cobro. Interfaz: `await pasarela.cobrar(pedido) -> ResultadoPago`.

Hoy: pago simulado (aprueba siempre, o rechaza si PAGO_SIMULADO=rechazar).
Al final: Bancard vPOS (single_buy + confirmación), con el mismo método.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import dataclass
from typing import Protocol


@dataclass
class ResultadoPago:
    aprobado: bool
    referencia: str
    detalle: str = ""


class Pasarela(Protocol):
    async def cobrar(self, pedido) -> ResultadoPago: ...
    async def anular(self, pedido) -> None: ...


class PagoSimulado:
    async def cobrar(self, pedido):
        await asyncio.sleep(0.5)
        if os.environ.get("PAGO_SIMULADO", "aprobar") == "rechazar":
            return ResultadoPago(False, "", "Rechazado (simulado)")
        return ResultadoPago(True, "SIM-" + uuid.uuid4().hex[:8].upper(), "Aprobado (simulado)")

    async def anular(self, pedido):
        return None


def crear_pasarela(nombre: str) -> Pasarela:
    if nombre == "simulado":
        return PagoSimulado()
    raise ValueError(f"Pasarela desconocida: {nombre}")
