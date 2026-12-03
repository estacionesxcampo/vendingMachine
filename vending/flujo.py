"""El flujo de una compra, de punta a punta.

  pago -> foto antes -> liberar cerradura -> esperar apertura -> trabar
       -> esperar cierre -> foto después -> verificación -> fin

Sólo usa interfaces (Pasarela, Cerradura/SensorPuerta, FuenteFotos, Verificador),
así que funciona igual con equipos simulados o reales.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from pathlib import Path

from .camara import FuenteFotos
from .config import Config
from .hardware import ShellyPlus1
from .mqtt_bus import ErrorRPC
from .pagos import Pasarela
from .pedidos import Pedido, RegistroPedidos
from .verificacion import Verificador

log = logging.getLogger(__name__)


class PuertaOcupada(Exception):
    pass


class Flujo:
    def __init__(self, cfg: Config, puertas: dict[str, ShellyPlus1], pasarela: Pasarela,
                 fotos: FuenteFotos, verificador: Verificador, registro: RegistroPedidos):
        self.cfg = cfg
        self.puertas = puertas
        self.pasarela = pasarela
        self.fotos = fotos
        self.verificador = verificador
        self.registro = registro
        self._ocupada: dict[str, asyncio.Lock] = {pid: asyncio.Lock() for pid in puertas}

    def _rel(self, ruta: Path | None) -> str | None:
        """Ruta de la foto relativa a datos/fotos (es la que sirve /fotos/...)."""
        if ruta is None:
            return None
        try:
            return str(Path(ruta).relative_to(self.cfg.datos / "fotos"))
        except ValueError:
            return str(ruta)

    def iniciar(self, pedido: Pedido) -> Pedido:
        if pedido.puerta not in self.puertas:
            raise KeyError(pedido.puerta)
        if self._ocupada[pedido.puerta].locked():
            raise PuertaOcupada(pedido.puerta)
        pedido.evento("nuevo")
        self.registro.guardar(pedido)
        asyncio.ensure_future(self._correr(pedido))
        return pedido

    async def _correr(self, p: Pedido) -> None:
        async with self._ocupada[p.puerta]:
            try:
                await self._pasos(p)
            except ErrorRPC as e:
                log.exception("pedido %s", p.id)
                p.alerta = str(e)
                p.evento("error", f"Sin respuesta del equipo: {e}")
            except Exception as e:  # noqa: BLE001
                log.exception("pedido %s", p.id)
                p.evento("error", repr(e))
            finally:
                self.registro.guardar(p)

    async def _pasos(self, p: Pedido) -> None:
        cfg = self.cfg
        equipo = self.puertas[p.puerta]
        camara = cfg.puertas[p.puerta].camara

        # 1. Pago
        p.evento("cobrando")
        pago = await self.pasarela.cobrar(p)
        if not pago.aprobado:
            p.evento("pago_rechazado", pago.detalle)
            return
        p.pago_ref = pago.referencia
        p.evento("pagado", pago.referencia)

        # 2. Foto de antes (opcional; si no llega, se sigue igual)
        antes: Path | None = None
        if cfg.foto_antes:
            p.evento("foto_antes", f"esperando foto de {camara}")
            antes = await self.fotos.pedir_foto(camara, p.id, "antes", cfg.espera_foto)
            p.foto_antes = self._rel(antes)

        # 3. Liberar cerradura (el Shelly la vuelve a trabar solo)
        await equipo.liberar(cfg.segundos_liberada)
        p.evento("liberada", f"{cfg.segundos_liberada}s para abrir")

        # 4. Esperar que abra
        if not await equipo.esperar(abierta=True, segundos=cfg.espera_apertura):
            await equipo.trabar()
            await self.pasarela.anular(p)
            p.evento("no_abrio", "El cliente no abrió la puerta a tiempo; se anula el cobro")
            return
        p.evento("abierta")
        # Con la puerta abierta ya se puede volver a energizar el imán: traba sola al cerrar.
        await equipo.trabar()

        # 5. Esperar que cierre
        if not await equipo.esperar(abierta=False, segundos=cfg.espera_cierre):
            p.alerta = "Puerta abierta demasiado tiempo"
            p.evento("alerta_puerta_abierta", f"Más de {cfg.espera_cierre}s abierta")
            if not await equipo.esperar(abierta=False, segundos=cfg.espera_cierre_max - cfg.espera_cierre):
                p.evento("revisar", "La puerta quedó abierta")
                return
        p.evento("cerrada")

        # 6. Foto de después + verificación
        p.evento("foto_despues", f"esperando foto de {camara}")
        despues = await self.fotos.pedir_foto(camara, p.id, "despues", cfg.espera_foto)
        p.foto_despues = self._rel(despues)
        p.evento("verificando")
        res = await self.verificador.verificar(p, antes, despues)
        p.verificacion = asdict(res)
        p.evento("completado" if res.estado == "ok" else "revisar", res.detalle)
