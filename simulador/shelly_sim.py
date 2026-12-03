"""Simulador de Shelly Plus 1 por MQTT + panel web para "abrir" y "cerrar" puertas.

Imita lo que hace el Shelly real por MQTT (API Gen2):
  - Atiende RPC en "<prefijo>/rpc": Switch.Set (con toggle_after), Switch.GetStatus,
    Input.GetStatus, Shelly.GetStatus, Shelly.GetDeviceInfo.
  - Publica NotifyStatus en "<prefijo>/events/rpc" cuando cambia la entrada o el relé.
  - Publica "<prefijo>/online" = true (retenido) y deja como testamento "false".

Cada Shelly simulado usa su propia conexión MQTT, igual que el equipo real.
Uso:  python -m simulador.shelly_sim   (panel en http://<pc>:8101/?token=<TOKEN_LAB>)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

import paho.mqtt.client as mqtt
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from vending.config import Config, Puerta

log = logging.getLogger("shelly_sim")


class ShellySimulado:
    def __init__(self, cfg: Config, puerta: Puerta, loop: asyncio.AbstractEventLoop):
        self.cfg = cfg
        self.puerta = puerta
        self.prefijo = puerta.shelly
        self.dev_id = f"{puerta.shelly}-sim"
        self.loop = loop
        self.rele = False
        # Puerta arranca cerrada: la entrada vale lo contrario de "abierta_si_entrada".
        self.entrada = not puerta.abierta_si_entrada
        self.log: list[str] = []
        self._timer: asyncio.TimerHandle | None = None
        self._vence: float | None = None
        self._inicio_timer: float = 0.0

        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.dev_id)
        if cfg.mqtt_usuario:
            c.username_pw_set(cfg.mqtt_usuario, cfg.mqtt_clave)
        if cfg.mqtt_tls:
            c.tls_set()
        c.will_set(f"{self.prefijo}/online", "false", qos=1, retain=True)
        c.on_connect = self._al_conectar
        c.on_message = lambda _c, _u, m: self.loop.call_soon_threadsafe(self._rpc, m.payload)
        self.mqtt = c

    def iniciar(self) -> None:
        self.mqtt.connect_async(self.cfg.mqtt_host, self.cfg.mqtt_port, keepalive=30)
        self.mqtt.loop_start()

    def detener(self) -> None:
        self.mqtt.publish(f"{self.prefijo}/online", "false", qos=1, retain=True)
        self.mqtt.loop_stop()
        self.mqtt.disconnect()

    # ---- estado ----
    def _anotar(self, texto: str) -> None:
        self.log.append(time.strftime("%H:%M:%S ") + texto)
        del self.log[:-30]
        log.info("[%s] %s", self.puerta.id, texto)

    @property
    def puerta_abierta(self) -> bool:
        return self.entrada == self.puerta.abierta_si_entrada

    def status_switch(self) -> dict:
        d = {"id": self.puerta.rele_id, "source": "MQTT", "output": self.rele, "temperature": {"tC": 41.2}}
        if self._vence:
            d["timer_started_at"] = round(self._inicio_timer, 2)
            d["timer_duration"] = round(self._vence - self._inicio_timer, 1)
        return d

    def status_input(self) -> dict:
        return {"id": self.puerta.entrada_id, "state": self.entrada}

    def _notificar(self, params: dict) -> None:
        params = {"ts": round(time.time(), 2), **params}
        self.mqtt.publish(f"{self.prefijo}/events/rpc", json.dumps(
            {"src": self.dev_id, "dst": f"{self.prefijo}/events", "method": "NotifyStatus", "params": params}), qos=1)

    def fijar_rele(self, encendido: bool, toggle_after: float | None = None) -> bool:
        previo = self.rele
        self.rele = encendido
        if self._timer:
            self._timer.cancel()
            self._timer = self._vence = None
        if toggle_after:
            self._inicio_timer = time.time()
            self._vence = self._inicio_timer + toggle_after
            self._timer = self.loop.call_later(toggle_after, self.fijar_rele, not encendido)
        self._anotar(f"relé {'ENCENDIDO (cerradura LIBERADA)' if encendido else 'apagado (cerradura trabada)'}"
                     + (f", vuelve en {toggle_after}s" if toggle_after else ""))
        self._notificar({f"switch:{self.puerta.rele_id}": {"id": self.puerta.rele_id, "output": encendido}})
        return previo

    def fijar_puerta(self, abierta: bool) -> None:
        if abierta and not self.rele:
            # En la vida real no se puede abrir una puerta trabada; el panel igual lo
            # permite para simular un forcejeo, pero lo deja anotado.
            self._anotar("⚠ puerta abierta con la cerradura TRABADA (forzada)")
        self.entrada = abierta == self.puerta.abierta_si_entrada
        self._anotar(f"puerta {'ABIERTA' if abierta else 'cerrada'}")
        self._notificar({f"input:{self.puerta.entrada_id}": self.status_input()})

    # ---- MQTT ----
    def _al_conectar(self, c, _u, _f, codigo, _p=None):
        if codigo != 0:
            log.error("%s: conexión rechazada %s", self.dev_id, codigo)
            return
        c.subscribe(f"{self.prefijo}/rpc", qos=1)
        c.publish(f"{self.prefijo}/online", "true", qos=1, retain=True)
        self.loop.call_soon_threadsafe(self._anotar, "conectado al broker MQTT")

    def _rpc(self, carga: bytes) -> None:
        try:
            req = json.loads(carga)
        except ValueError:
            return
        metodo, params, src = req.get("method"), req.get("params") or {}, req.get("src")
        resp: dict = {"id": req.get("id"), "src": self.dev_id, "dst": src}
        try:
            resp["result"] = self._ejecutar(metodo, params)
        except KeyError as e:
            resp["error"] = {"code": -114, "message": f"Método o parámetro inválido: {e}"}
        if src:
            self.mqtt.publish(f"{src}/rpc", json.dumps(resp), qos=1)

    def _ejecutar(self, metodo: str, p: dict):
        if metodo == "Switch.Set":
            previo = self.fijar_rele(bool(p["on"]), p.get("toggle_after"))
            return {"was_on": previo}
        if metodo == "Switch.Toggle":
            return {"was_on": self.fijar_rele(not self.rele)}
        if metodo == "Switch.GetStatus":
            return self.status_switch()
        if metodo == "Input.GetStatus":
            return self.status_input()
        if metodo == "Shelly.GetStatus":
            return {f"switch:{self.puerta.rele_id}": self.status_switch(),
                    f"input:{self.puerta.entrada_id}": self.status_input(),
                    "sys": {"uptime": int(time.monotonic())}}
        if metodo == "Shelly.GetDeviceInfo":
            return {"id": self.dev_id, "model": "SNSW-001X16EU", "gen": 2, "app": "Plus1", "ver": "simulado"}
        raise KeyError(metodo)

    def resumen(self) -> dict:
        return {"puerta": self.puerta.id, "nombre": self.puerta.nombre, "shelly": self.prefijo,
                "conectado": self.mqtt.is_connected(), "cerradura_liberada": self.rele,
                "vuelve_a_trabar_en": round(self._vence - time.time(), 1) if self._vence else None,
                "puerta_abierta": self.puerta_abierta, "log": list(reversed(self.log))}


def crear_app(cfg: Config) -> FastAPI:
    app = FastAPI(title="Simulador Shelly")
    sims: dict[str, ShellySimulado] = {}
    panel = (Path(__file__).parent / "panel.html").read_text(encoding="utf-8")

    @app.middleware("http")
    async def _token(request: Request, call_next):
        if request.url.path.startswith("/api"):
            tok = request.headers.get("x-token") or request.query_params.get("token")
            if tok != cfg.token_lab:
                return JSONResponse({"detail": "token inválido"}, status_code=401)
        return await call_next(request)

    @app.on_event("startup")
    async def _inicio():
        loop = asyncio.get_running_loop()
        for p in cfg.puertas.values():
            s = ShellySimulado(cfg, p, loop)
            s.iniciar()
            sims[p.id] = s

    @app.on_event("shutdown")
    async def _fin():
        for s in sims.values():
            s.detener()

    @app.get("/", response_class=HTMLResponse)
    async def _panel():
        return panel

    @app.get("/api/estado")
    async def _estado():
        return [s.resumen() for s in sims.values()]

    @app.post("/api/puerta/{pid}/{accion}")
    async def _accion(pid: str, accion: str):
        s = sims.get(pid)
        if not s or accion not in ("abrir", "cerrar", "desconectar", "conectar"):
            raise HTTPException(404)
        if accion in ("abrir", "cerrar"):
            s.fijar_puerta(accion == "abrir")
        elif accion == "desconectar":
            s.detener()
            s._anotar("desconectado (simula corte de internet)")
        else:
            s.iniciar()
        return s.resumen()

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    cfg = Config()
    uvicorn.run(crear_app(cfg), host=os.environ.get("SIM_HOST", "127.0.0.1"), port=int(os.environ.get("SIM_PUERTO", "8101")))


if __name__ == "__main__":
    main()
