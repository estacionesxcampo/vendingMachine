"""Conexión MQTT compartida y llamadas RPC al estilo Shelly Gen2.

Protocolo Shelly Gen2 por MQTT (igual en el simulador y en el equipo real):
  - Pedido:     topic "<prefijo>/rpc"  {"id": 7, "src": "<cliente>", "method": "Switch.Set", "params": {...}}
  - Respuesta:  topic "<cliente>/rpc"  {"id": 7, "src": "<id-equipo>", "dst": "<cliente>", "result": {...}}
  - Eventos:    topic "<prefijo>/events/rpc" {"method": "NotifyStatus", "params": {"input:0": {"state": true}}}
  - En línea:   topic "<prefijo>/online" "true" / "false" (retenido)
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import ssl
from typing import Any, Awaitable, Callable

import paho.mqtt.client as mqtt

from .config import Config

log = logging.getLogger(__name__)

Manejador = Callable[[str, Any], Awaitable[None] | None]


class ErrorRPC(Exception):
    pass


class MqttBus:
    def __init__(self, cfg: Config, cliente_id: str):
        self.cfg = cfg
        self.cliente_id = cliente_id
        self.topic_respuestas = f"{cliente_id}/rpc"
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: list[tuple[str, Manejador]] = []
        self._pendientes: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self.conectado = asyncio.Event()

        self.cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cliente_id)
        if cfg.mqtt_usuario:
            self.cliente.username_pw_set(cfg.mqtt_usuario, cfg.mqtt_clave)
        if cfg.mqtt_tls:
            self.cliente.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        self.cliente.on_connect = self._al_conectar
        self.cliente.on_disconnect = self._al_desconectar
        self.cliente.on_message = self._al_recibir

    # ---- ciclo de vida ----
    async def iniciar(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.cliente.connect_async(self.cfg.mqtt_host, self.cfg.mqtt_port, keepalive=30)
        self.cliente.loop_start()
        try:
            await asyncio.wait_for(self.conectado.wait(), timeout=10)
        except asyncio.TimeoutError:
            log.warning("MQTT: sin conexión a %s:%s todavía; sigue reintentando", self.cfg.mqtt_host, self.cfg.mqtt_port)

    async def detener(self) -> None:
        self.cliente.loop_stop()
        self.cliente.disconnect()

    # ---- API ----
    def suscribir(self, topic: str, manejador: Manejador) -> None:
        self._subs.append((topic, manejador))
        if self.cliente.is_connected():
            self.cliente.subscribe(topic, qos=1)

    def publicar(self, topic: str, datos: Any, retener: bool = False) -> None:
        carga = datos if isinstance(datos, (str, bytes)) else json.dumps(datos)
        self.cliente.publish(topic, carga, qos=1, retain=retener)

    async def rpc(self, prefijo: str, metodo: str, params: dict | None = None, espera: float = 5.0) -> Any:
        assert self._loop is not None, "llamar iniciar() primero"
        rid = next(self._ids)
        fut = self._loop.create_future()
        self._pendientes[rid] = fut
        self.publicar(f"{prefijo}/rpc", {"id": rid, "src": self.cliente_id, "method": metodo, "params": params or {}})
        try:
            resp = await asyncio.wait_for(fut, timeout=espera)
        except asyncio.TimeoutError as e:
            raise ErrorRPC(f"{prefijo} no respondió a {metodo} en {espera}s") from e
        finally:
            self._pendientes.pop(rid, None)
        if "error" in resp:
            raise ErrorRPC(f"{prefijo} {metodo}: {resp['error']}")
        return resp.get("result")

    # ---- callbacks de paho (corren en el hilo de paho) ----
    def _al_conectar(self, cliente, _ud, _flags, codigo, _props=None):
        if codigo != 0:
            log.error("MQTT: conexión rechazada (%s)", codigo)
            return
        cliente.subscribe(self.topic_respuestas, qos=1)
        for topic, _ in self._subs:
            cliente.subscribe(topic, qos=1)
        log.info("MQTT conectado a %s:%s como %s", self.cfg.mqtt_host, self.cfg.mqtt_port, self.cliente_id)
        if self._loop:
            self._loop.call_soon_threadsafe(self.conectado.set)

    def _al_desconectar(self, *_args):
        log.warning("MQTT desconectado; paho reintenta solo")
        if self._loop:
            self._loop.call_soon_threadsafe(self.conectado.clear)

    def _al_recibir(self, _cliente, _ud, msg):
        if self._loop is None:
            return
        texto = msg.payload.decode("utf-8", errors="replace")
        try:
            datos: Any = json.loads(texto)
        except ValueError:
            datos = texto
        self._loop.call_soon_threadsafe(self._despachar, msg.topic, datos)

    def _despachar(self, topic: str, datos: Any) -> None:
        if topic == self.topic_respuestas and isinstance(datos, dict):
            fut = self._pendientes.get(datos.get("id"))
            if fut and not fut.done():
                fut.set_result(datos)
            return
        for patron, manejador in self._subs:
            if mqtt.topic_matches_sub(patron, topic):
                try:
                    r = manejador(topic, datos)
                    if asyncio.iscoroutine(r):
                        asyncio.ensure_future(r)
                except Exception:  # noqa: BLE001
                    log.exception("Error manejando %s", topic)
