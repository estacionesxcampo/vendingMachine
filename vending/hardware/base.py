"""Interfaces del hardware de una puerta.

El resto del sistema sólo conoce estas interfaces. Hoy las implementa ShellyPlus1
(que funciona igual contra el simulador o contra un Shelly real). Si algún día se
cambia de marca de relé o de sensor, se escribe otra clase con estos métodos.
"""
from __future__ import annotations

from typing import Callable, Protocol


class Cerradura(Protocol):
    async def liberar(self, segundos: int) -> None:
        """Libera la cerradura; se vuelve a trabar sola a los `segundos`."""

    async def trabar(self) -> None:
        """Vuelve a trabar ya (p.ej. apenas se abrió la puerta)."""


class SensorPuerta(Protocol):
    abierta: bool | None   # None = estado desconocido
    en_linea: bool | None

    async def esperar(self, abierta: bool, segundos: float) -> bool:
        """Espera hasta que la puerta quede en ese estado. False si se venció el tiempo."""

    def al_cambiar(self, fn: Callable[[bool], None]) -> None:
        """Registra una función que recibe True (abierta) / False (cerrada)."""
