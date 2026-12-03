"""MySQL: conexión, migraciones, registro de pedidos y catálogo con stock.

Usa sólo la base configurada (MYSQL_BASE, por defecto `vending`) con su propio usuario.
Las consultas son cortas y locales; se hacen sincrónicas desde el flujo (milisegundos).
"""
from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pymysql
import pymysql.cursors

from .catalogo import ErrorCatalogo, normalizar
from .config import RAIZ, Config
from .pedidos import ESTADOS_FINALES, Pedido

log = logging.getLogger(__name__)
MIGRACIONES = RAIZ / "despliegue" / "mysql"


def _dt(t: float) -> datetime:
    return datetime.fromtimestamp(t, timezone.utc).replace(tzinfo=None)


def _ts(d: datetime | None) -> float | None:
    return d.replace(tzinfo=timezone.utc).timestamp() if d else None


class BaseDatos:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    @contextmanager
    def cursor(self):
        con = pymysql.connect(
            host=self.cfg.mysql_host, port=self.cfg.mysql_puerto, user=self.cfg.mysql_usuario,
            password=self.cfg.mysql_clave, database=self.cfg.mysql_base, charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor, autocommit=False, connect_timeout=5,
            init_command="SET time_zone='+00:00'",   # todo en UTC
        )
        try:
            with con.cursor() as cur:
                yield cur
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    # ---- arranque ----
    def migrar(self) -> list[str]:
        """Aplica los .sql de despliegue/mysql que falten, en orden."""
        aplicadas = []
        with self.cursor() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS schema_migraciones (
                           nombre VARCHAR(100) NOT NULL PRIMARY KEY,
                           aplicado DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            c.execute("SELECT nombre FROM schema_migraciones")
            hechas = {r["nombre"] for r in c.fetchall()}
        for archivo in sorted(MIGRACIONES.glob("*.sql")):
            if archivo.name in hechas:
                continue
            with self.cursor() as c:
                for sentencia in _sentencias(archivo.read_text(encoding="utf-8")):
                    c.execute(sentencia)
                c.execute("INSERT INTO schema_migraciones (nombre) VALUES (%s)", (archivo.name,))
            log.info("Migración aplicada: %s", archivo.name)
            aplicadas.append(archivo.name)
        return aplicadas

    def sincronizar_puertas(self) -> None:
        with self.cursor() as c:
            for p in self.cfg.puertas.values():
                c.execute("""INSERT INTO puertas (id, nombre, shelly, camara) VALUES (%s,%s,%s,%s)
                             ON DUPLICATE KEY UPDATE nombre=VALUES(nombre), shelly=VALUES(shelly), camara=VALUES(camara)""",
                          (p.id, p.nombre, p.shelly, p.camara))

    def cargar_ejemplo(self, archivo: Path) -> bool:
        """Carga productos y stock de ejemplo sólo si la tabla de productos está vacía."""
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        with self.cursor() as c:
            c.execute("SELECT COUNT(*) n FROM productos")
            if c.fetchone()["n"]:
                return False
            for p in datos["productos"]:
                c.execute("INSERT INTO productos (sku, nombre, categoria, precio_gs) VALUES (%s,%s,%s,%s)",
                          (p["sku"], p["nombre"], p["categoria"], p["precio_gs"]))
            ahora = _dt(datetime.now(timezone.utc).timestamp())
            for puerta, items in datos["stock"].items():
                if puerta not in self.cfg.puertas:
                    continue
                for sku, cant in items.items():
                    c.execute("""INSERT INTO stock (puerta_id, producto_id, cantidad)
                                 SELECT %s, id, %s FROM productos WHERE sku=%s""", (puerta, cant, sku))
                    c.execute("""INSERT INTO movimientos_stock (puerta_id, producto_id, cantidad, motivo, nota, creado)
                                 SELECT %s, id, %s, 'reposicion', 'carga inicial de ejemplo', %s FROM productos WHERE sku=%s""",
                              (puerta, cant, ahora, sku))
        log.info("Productos de ejemplo cargados")
        return True


def _sentencias(sql: str) -> list[str]:
    limpio = "\n".join(l for l in sql.splitlines() if not l.strip().startswith("--"))
    return [s.strip() for s in limpio.split(";") if s.strip()]


class RegistroMySQL:
    def __init__(self, db: BaseDatos):
        self.db = db
        self.activos: dict[str, Pedido] = {}
        self._guardados: dict[str, tuple[bool, int]] = {}   # pedido -> (items guardados, eventos guardados)
        self._lock = threading.Lock()

    def guardar(self, p: Pedido) -> None:
        with self._lock:
            items_ok, n_ev = self._guardados.get(p.id, (False, 0))
            v = p.verificacion or {}
            ahora = _dt(p.eventos[-1]["t"]) if p.eventos else _dt(p.creado)
            with self.db.cursor() as c:
                c.execute("""INSERT INTO pedidos (id, puerta_id, usuario_id, estado, terminado, monto_gs, pago_ref, foto_antes, foto_despues,
                               alerta, verif_estado, verif_detalle, verif_confianza, verif_detectado, creado, actualizado)
                             VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                             ON DUPLICATE KEY UPDATE estado=VALUES(estado), terminado=VALUES(terminado), pago_ref=VALUES(pago_ref),
                               foto_antes=VALUES(foto_antes), foto_despues=VALUES(foto_despues), alerta=VALUES(alerta),
                               verif_estado=VALUES(verif_estado), verif_detalle=VALUES(verif_detalle),
                               verif_confianza=VALUES(verif_confianza), verif_detectado=VALUES(verif_detectado),
                               actualizado=VALUES(actualizado)""",
                          (p.id, p.puerta, p.usuario_id, p.estado, p.terminado, p.monto, p.pago_ref, p.foto_antes, p.foto_despues,
                           p.alerta, v.get("estado"), v.get("detalle"), v.get("confianza"),
                           json.dumps(v.get("detectado"), ensure_ascii=False) if v else None, _dt(p.creado), ahora))
                if not items_ok:
                    c.executemany("""INSERT INTO pedido_items (pedido_id, producto_id, nombre, cantidad, precio_unit_gs)
                                     VALUES (%s,%s,%s,%s,%s)""",
                                  [(p.id, i.get("producto_id"), i["nombre"], i["cantidad"], i["precio_gs"]) for i in p.items])
                nuevos = p.eventos[n_ev:]
                if nuevos:
                    c.executemany("INSERT INTO pedido_eventos (pedido_id, orden, t, estado, detalle) VALUES (%s,%s,%s,%s,%s)",
                                  [(p.id, n_ev + k, _dt(e["t"]), e["estado"], e["detalle"][:500]) for k, e in enumerate(nuevos)])
            self._guardados[p.id] = (True, len(p.eventos))
            if p.terminado:
                self.activos.pop(p.id, None)   # _guardados se conserva: el flujo puede volver a guardar al final
            else:
                self.activos[p.id] = p

    def registrar_pago(self, p, pasarela, tipo, aprobado, referencia, detalle) -> None:
        with self.db.cursor() as c:
            c.execute("""INSERT INTO pagos (pedido_id, pasarela, tipo, aprobado, referencia, monto_gs, detalle, creado)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                      (p.id, pasarela, tipo, aprobado, referencia, p.monto, detalle[:500],
                       _dt(datetime.now(timezone.utc).timestamp())))

    def obtener(self, pid: str) -> dict | None:
        if pid in self.activos:
            return self.activos[pid].a_dict()
        r = self._leer("WHERE p.id=%s", (pid,))
        return r[0] if r else None

    def ultimos(self, n: int = 20) -> list[dict]:
        return self.buscar(n=n)

    def buscar(self, n: int = 50, usuario_id: int | None = None, puerta: str | None = None,
               estado: str | None = None, desde: datetime | None = None) -> list[dict]:
        cond, args = [], []
        for campo, valor in (("p.usuario_id", usuario_id), ("p.puerta_id", puerta), ("p.estado", estado)):
            if valor not in (None, ""):
                cond.append(f"{campo}=%s")
                args.append(valor)
        if desde:
            cond.append("p.creado >= %s")
            args.append(desde)
        donde = ("WHERE " + " AND ".join(cond)) if cond else ""
        return self._leer(f"{donde} ORDER BY p.creado DESC LIMIT %s", (*args, max(1, min(n, 500))))

    def _leer(self, filtro: str, args: tuple) -> list[dict]:
        with self.db.cursor() as c:
            c.execute(f"""SELECT p.*, TRIM(CONCAT(u.nombre, ' ', u.apellido)) usuario_nombre, u.departamento usuario_depto,
                                 u.telefono usuario_tel
                          FROM pedidos p LEFT JOIN usuarios u ON u.id = p.usuario_id {filtro}""", args)
            pedidos = c.fetchall()
            if not pedidos:
                return []
            ids = [p["id"] for p in pedidos]
            marcas = ",".join(["%s"] * len(ids))
            c.execute(f"SELECT * FROM pedido_items WHERE pedido_id IN ({marcas}) ORDER BY id", ids)
            items = c.fetchall()
            c.execute(f"SELECT * FROM pedido_eventos WHERE pedido_id IN ({marcas}) ORDER BY orden", ids)
            eventos = c.fetchall()
        res = []
        for p in pedidos:
            ped = Pedido(puerta=p["puerta_id"], id=p["id"], estado=p["estado"], creado=_ts(p["creado"]),
                         pago_ref=p["pago_ref"], foto_antes=p["foto_antes"], foto_despues=p["foto_despues"],
                         alerta=p["alerta"], usuario_id=p["usuario_id"],
                         items=[{"producto_id": i["producto_id"], "nombre": i["nombre"], "cantidad": i["cantidad"],
                                 "precio_gs": i["precio_unit_gs"]} for i in items if i["pedido_id"] == p["id"]])
            ped.eventos = [{"t": _ts(e["t"]), "estado": e["estado"], "detalle": e["detalle"]}
                           for e in eventos if e["pedido_id"] == p["id"]]
            if p["verif_estado"]:
                ped.verificacion = {"estado": p["verif_estado"], "detalle": p["verif_detalle"],
                                    "confianza": float(p["verif_confianza"]) if p["verif_confianza"] is not None else None,
                                    "detectado": json.loads(p["verif_detectado"]) if p["verif_detectado"] else []}
            # Si el proceso se reinició con un pedido a medio camino, se muestra como tal.
            if p["id"] not in self.activos and p["estado"] not in ESTADOS_FINALES:
                ped.alerta = ped.alerta or "Pedido interrumpido (reinicio del sistema)"
            d = ped.a_dict()
            d["usuario"] = {"nombre": p["usuario_nombre"], "departamento": p["usuario_depto"], "celular": p["usuario_tel"]} if p["usuario_id"] else None
            res.append(d)
        return res


class CatalogoMySQL:
    def __init__(self, db: BaseDatos):
        self.db = db

    def listar(self, puerta):
        with self.db.cursor() as c:
            c.execute("""SELECT pr.id producto_id, pr.sku, pr.nombre, pr.categoria, pr.precio_gs, pr.imagen,
                                s.cantidad stock, s.minimo
                         FROM stock s JOIN productos pr ON pr.id = s.producto_id
                         WHERE s.puerta_id=%s AND pr.activo=1 ORDER BY pr.categoria, pr.nombre""", (puerta,))
            return c.fetchall()

    def preparar(self, puerta, pedido_items):
        pedidos = normalizar(pedido_items)
        disponibles = {r["producto_id"]: r for r in self.listar(puerta)}
        items = []
        for pid, cant in pedidos.items():
            r = disponibles.get(pid)
            if r is None:
                raise ErrorCatalogo(f"El producto {pid} no está en esta puerta")
            if r["stock"] < cant:
                raise ErrorCatalogo(f"Sin stock de {r['nombre']}")
            items.append({"producto_id": pid, "nombre": r["nombre"], "cantidad": cant, "precio_gs": r["precio_gs"]})
        return items

    def _mover(self, pedido, signo: int, motivo: str) -> None:
        ahora = _dt(datetime.now(timezone.utc).timestamp())
        with self.db.cursor() as c:     # una sola transacción: o se mueve todo o nada
            for i in pedido.items:
                n = c.execute("""UPDATE stock SET cantidad = cantidad + %s
                                 WHERE puerta_id=%s AND producto_id=%s AND cantidad + %s >= 0""",
                              (signo * i["cantidad"], pedido.puerta, i["producto_id"], signo * i["cantidad"]))
                if n != 1:
                    raise ErrorCatalogo(f"Sin stock de {i['nombre']}")
                c.execute("""INSERT INTO movimientos_stock (puerta_id, producto_id, cantidad, motivo, pedido_id, creado)
                             VALUES (%s,%s,%s,%s,%s,%s)""",
                          (pedido.puerta, i["producto_id"], signo * i["cantidad"], motivo, pedido.id, ahora))

    def descontar(self, pedido):
        self._mover(pedido, -1, "venta")

    def devolver(self, pedido):
        self._mover(pedido, +1, "anulacion")

    def reponer(self, puerta, producto_id, cantidad, nota=""):
        ahora = _dt(datetime.now(timezone.utc).timestamp())
        motivo = "reposicion" if cantidad > 0 else "ajuste"
        with self.db.cursor() as c:
            c.execute("""INSERT INTO stock (puerta_id, producto_id, cantidad) VALUES (%s, %s, GREATEST(0, %s))
                         ON DUPLICATE KEY UPDATE cantidad = GREATEST(0, cantidad + %s)""",
                      (puerta, producto_id, cantidad, cantidad))
            c.execute("""INSERT INTO movimientos_stock (puerta_id, producto_id, cantidad, motivo, nota, creado)
                         VALUES (%s,%s,%s,%s,%s,%s)""", (puerta, producto_id, cantidad, motivo, nota[:255], ahora))
            c.execute("SELECT cantidad FROM stock WHERE puerta_id=%s AND producto_id=%s", (puerta, producto_id))
            return c.fetchone()["cantidad"]
