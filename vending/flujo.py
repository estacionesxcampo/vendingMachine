"""El flujo de una compra, de punta a punta.

  pago -> foto antes -> liberar cerradura -> esperar apertura -> trabar
       -> esperar cierre -> foto después -> verificación -> fin

Sólo usa interfaces (Pasarela, Cerradura/SensorPuerta, FuenteFotos, Verificador, Catalogo, Registro),
así que funciona igual con equipos simulados o reales.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from pathlib import Path

from .camara import FuenteFotos
from .catalogo import Catalogo, ErrorCatalogo
from .config import Config
from .hardware import ShellyPlus1
from .mqtt_bus import ErrorRPC
from .pagos import Pasarela
from .pedidos import Pedido, Registro
from .verificacion import Verificador

log = logging.getLogger(__name__)


class PuertaOcupada(Exception):
    pass


class Flujo:
    def __init__(self, cfg: Config, puertas: dict[str, ShellyPlus1], pasarela: Pasarela,
                 fotos: FuenteFotos, verificador: Verificador, registro: Registro, catalogo: Catalogo):
        self.cfg = cfg
        self.puertas = puertas
        self.pasarela = pasarela
        self.fotos = fotos
        self.verificador = verificador
        self.registro = registro
        self.catalogo = catalogo
        self._ocupada: dict[str, asyncio.Lock] = {pid: asyncio.Lock() for pid in puertas}

    def _rel(self, ruta: Path | None) -> str | None:
        """Ruta de la foto relativa a datos/fotos (es la que sirve /fotos/...)."""
        if ruta is None:
            return None
        try:
            return str(Path(ruta).relative_to(self.cfg.datos / "fotos"))
        except ValueError:
            return str(ruta)

    def ocupada(self, puerta: str) -> bool:
        return self._ocupada[puerta].locked()

    def iniciar(self, pedido: Pedido) -> Pedido:
        if pedido.puerta not in self.puertas:
            raise KeyError(pedido.puerta)
        if self._ocupada[pedido.puerta].locked():
            raise PuertaOcupada(pedido.puerta)
        pedido._al_cambiar = self._guardar
        pedido.evento("nuevo")
        asyncio.ensure_future(self._correr(pedido))
        return pedido

    async def _correr(self, p: Pedido) -> None:
        async with self._ocupada[p.puerta]:
            try:
                await self._pasos(p)
            except Exception as e:  # noqa: BLE001
                log.exception("pedido %s", p.id)
                detalle = f"Sin respuesta del equipo: {e}" if isinstance(e, ErrorRPC) else repr(e)
                p.alerta = str(e)[:250]
                # Si ya se cobró pero la puerta nunca se abrió, el cliente no se llevó nada: se anula.
                if p.pago_ref and not any(ev["estado"] == "abierta" for ev in p.eventos):
                    try:
                        await self._anular(p, detalle, devolver_stock=True)
                        detalle += "; se anula el cobro y vuelve el stock"
                    except Exception:  # noqa: BLE001
                        log.exception("No se pudo anular el pedido %s", p.id)
                        detalle += "; NO se pudo anular, revisar a mano"
                p.evento("error", detalle)
            finally:
                self._guardar(p)

    def _guardar(self, p: Pedido) -> None:
        try:
            self.registro.guardar(p)
        except Exception:  # noqa: BLE001  (que una falla de la base no deje una puerta trabada a mitad de compra)
            log.exception("No se pudo guardar el pedido %s", p.id)

    async def _anular(self, p: Pedido, motivo: str, devolver_stock: bool) -> None:
        await self.pasarela.anular(p)
        self.registro.registrar_pago(p, self.cfg.pago, "anulacion", True, p.pago_ref, motivo)
        if devolver_stock:
            self.catalogo.devolver(p)

    async def _pasos(self, p: Pedido) -> None:
        cfg = self.cfg
        equipo = self.puertas[p.puerta]
        camara = cfg.puertas[p.puerta].camara

        # 1. Pago
        p.evento("cobrando")
        pago = await self.pasarela.cobrar(p)
        self.registro.registrar_pago(p, cfg.pago, "cobro", pago.aprobado, pago.referencia or None, pago.detalle)
        if not pago.aprobado:
            p.evento("pago_rechazado", pago.detalle)
            return
        p.pago_ref = pago.referencia
        try:
            self.catalogo.descontar(p)      # el stock baja recién con el pago aprobado
        except ErrorCatalogo as e:
            await self._anular(p, str(e), devolver_stock=False)
            p.evento("error", f"{e}; se anula el cobro")
            return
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
        # El Shelly vuelve a trabar solo a los segundos_liberada: no tiene sentido esperar mucho más.
        if not await equipo.esperar(abierta=True, segundos=min(cfg.espera_apertura, cfg.segundos_liberada + 2)):
            await equipo.trabar()
            await self._anular(p, "No abrió la puerta", devolver_stock=True)
            p.evento("no_abrio", "El cliente no abrió la puerta a tiempo; se anula el cobro y vuelve el stock")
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
