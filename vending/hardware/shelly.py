"""Shelly Plus 1 por MQTT: relé = cerradura, entrada (SW) = sensor de puerta.

Cableado previsto (ver documento de arquitectura):
  - Cerradura electromagnética 12 V alimentada por el contacto NC de un módulo relé
    que maneja el Shelly. Relé del Shelly ENCENDIDO = imán sin corriente = puerta liberada.
  - Sensor magnético (reed) de la puerta conectado a la entrada SW del Shelly,
    configurada como "switch". input:0 state=true => puerta abierta (configurable).

Se usa `toggle_after` para que el propio Shelly vuelva a trabar aunque se corte
internet entre el EC2 y el edificio.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from ..config import Puerta
from ..mqtt_bus import ErrorRPC, MqttBus

log = logging.getLogger(__name__)


class ShellyPlus1:
    def __init__(self, bus: MqttBus, puerta: Puerta):
        self.bus = bus
        self.puerta = puerta
        self.prefijo = puerta.shelly
        self.abierta: bool | None = None
        self.en_linea: bool | None = None
        self.rele_encendido: bool | None = None
        self.ultimo_cambio: float | None = None
        self._oyentes: list[Callable[[bool], None]] = []
        self._cambio = asyncio.Condition()
        bus.suscribir(f"{self.prefijo}/events/rpc", self._evento)
        bus.suscribir(f"{self.prefijo}/online", self._online)

    # ---- Cerradura ----
    async def liberar(self, segundos: int) -> None:
        await self.bus.rpc(self.prefijo, "Switch.Set",
                           {"id": self.puerta.rele_id, "on": True, "toggle_after": segundos})
        self.rele_encendido = True

    async def trabar(self) -> None:
        await self.bus.rpc(self.prefijo, "Switch.Set", {"id": self.puerta.rele_id, "on": False})
        self.rele_encendido = False

    # ---- Sensor ----
    def al_cambiar(self, fn: Callable[[bool], None]) -> None:
        self._oyentes.append(fn)

    async def esperar(self, abierta: bool, segundos: float) -> bool:
        async def _cond():
            async with self._cambio:
                await self._cambio.wait_for(lambda: self.abierta is abierta)
        try:
            await asyncio.wait_for(_cond(), timeout=segundos)
            return True
        except asyncio.TimeoutError:
            return False

    async def refrescar(self) -> None:
        """Lee el estado actual (al arrancar o después de reconectar)."""
        try:
            st = await self.bus.rpc(self.prefijo, "Shelly.GetStatus", espera=3)
        except ErrorRPC as e:
            log.warning("%s: %s", self.puerta.id, e)
            return
        self.en_linea = True
        sw = st.get(f"switch:{self.puerta.rele_id}") or {}
        self.rele_encendido = sw.get("output")
        ent = st.get(f"input:{self.puerta.entrada_id}") or {}
        if "state" in ent:
            await self._fijar_puerta(ent["state"])

    def estado(self) -> dict[str, Any]:
        return {
            "puerta": self.puerta.id,
            "nombre": self.puerta.nombre,
            "en_linea": self.en_linea,
            "abierta": self.abierta,
            "cerradura_liberada": self.rele_encendido,
            "ultimo_cambio": self.ultimo_cambio,
        }

    # ---- mensajes entrantes ----
    async def _evento(self, _topic: str, datos: Any) -> None:
        if not isinstance(datos, dict) or datos.get("method") != "NotifyStatus":
            return
        p = datos.get("params", {})
        ent = p.get(f"input:{self.puerta.entrada_id}")
        if isinstance(ent, dict) and "state" in ent:
            await self._fijar_puerta(ent["state"])
        sw = p.get(f"switch:{self.puerta.rele_id}")
        if isinstance(sw, dict) and "output" in sw:
            self.rele_encendido = sw["output"]

    async def _online(self, _topic: str, datos: Any) -> None:
        self.en_linea = str(datos).lower() == "true"
        if self.en_linea:
            asyncio.ensure_future(self.refrescar())

    async def _fijar_puerta(self, estado_entrada: bool) -> None:
        abierta = bool(estado_entrada) == self.puerta.abierta_si_entrada
        if abierta == self.abierta:
            return
        self.abierta = abierta
        self.ultimo_cambio = time.time()
        log.info("Puerta %s %s", self.puerta.id, "ABIERTA" if abierta else "cerrada")
        async with self._cambio:
            self._cambio.notify_all()
        for fn in self._oyentes:
            try:
                fn(abierta)
            except Exception:  # noqa: BLE001
                log.exception("oyente de puerta")
