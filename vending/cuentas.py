"""Usuarios, claves y sesiones (MySQL).

- Claves con PBKDF2-SHA256 (biblioteca estándar, sin dependencias).
- Sesión = token al azar en una cookie HttpOnly; en la base sólo se guarda su hash.
- Límite simple de intentos de ingreso por email e IP.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import pymysql

from .db import BaseDatos

ITERACIONES = 310_000
DURACION_SESION = timedelta(days=30)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ErrorCuenta(Exception):
    pass


def hashear(clave: str) -> str:
    sal = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", clave.encode(), sal, ITERACIONES)
    return f"pbkdf2_sha256${ITERACIONES}${base64.b64encode(sal).decode()}${base64.b64encode(dk).decode()}"


def verificar(clave: str, guardado: str) -> bool:
    try:
        _alg, it, sal, dk = guardado.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", clave.encode(), base64.b64decode(sal), int(it))
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


EXTRA = ("apellido", "documento", "nacionalidad", "direccion", "pais")
LARGO_EXTRA = {"apellido": 120, "documento": 30, "nacionalidad": 60, "direccion": 200, "pais": 60}
PUBLICO = ("id", "email", "nombre", *EXTRA, "telefono", "departamento", "rol", "activo", "creado", "ultimo_acceso")


def publico(u: dict) -> dict:
    d = {k: u.get(k) for k in PUBLICO}
    for k in ("creado", "ultimo_acceso"):
        if isinstance(d.get(k), datetime):
            d[k] = d[k].isoformat(timespec="seconds")
    d["activo"] = bool(d.get("activo"))
    d["nombre_completo"] = " ".join(x for x in (d.get("nombre"), d.get("apellido")) if x)
    return d


class Limitador:
    """Máximo `n` intentos fallidos por clave en `ventana` segundos."""

    def __init__(self, n: int = 6, ventana: int = 600):
        self.n, self.ventana = n, ventana
        self._fallos: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def bloqueado(self, clave: str) -> bool:
        with self._lock:
            ahora = time.time()
            f = [t for t in self._fallos.get(clave, []) if ahora - t < self.ventana]
            self._fallos[clave] = f
            return len(f) >= self.n

    def fallo(self, clave: str) -> None:
        with self._lock:
            self._fallos.setdefault(clave, []).append(time.time())

    def limpiar(self, clave: str) -> None:
        with self._lock:
            self._fallos.pop(clave, None)


class Cuentas:
    def __init__(self, db: BaseDatos):
        self.db = db
        self.limitador = Limitador()

    def crear(self, email: str, nombre: str, clave: str, telefono: str = "", departamento: str = "", rol: str = "huesped",
              **extra: str) -> dict:
        email = email.strip().lower()
        nombre = nombre.strip()
        if not EMAIL_RE.match(email) or len(email) > 190:
            raise ErrorCuenta("Email inválido")
        if not 2 <= len(nombre) <= 120:
            raise ErrorCuenta("Nombre inválido")
        if len(clave) < 8:
            raise ErrorCuenta("La clave debe tener al menos 8 caracteres")
        if rol not in ("huesped", "admin"):
            raise ErrorCuenta("Rol inválido")
        extra = {k: str(extra.get(k) or "").strip()[:LARGO_EXTRA[k]] for k in EXTRA}
        try:
            with self.db.cursor() as c:
                c.execute(f"""INSERT INTO usuarios (email, nombre, {', '.join(EXTRA)}, telefono, departamento, clave_hash, rol)
                             VALUES (%s,%s,{', '.join(['%s'] * len(EXTRA))},%s,%s,%s,%s)""",
                          (email, nombre, *extra.values(), telefono.strip()[:40], departamento.strip()[:20], hashear(clave), rol))
                uid = c.lastrowid
        except pymysql.err.IntegrityError:
            raise ErrorCuenta("Ya existe una cuenta con ese email")
        return self.por_id(uid)

    def por_id(self, uid: int) -> dict | None:
        with self.db.cursor() as c:
            c.execute("SELECT * FROM usuarios WHERE id=%s", (uid,))
            return c.fetchone()

    def ingresar(self, email: str, clave: str, ip: str) -> tuple[dict, str]:
        email = email.strip().lower()
        for k in (f"e:{email}", f"i:{ip}"):
            if self.limitador.bloqueado(k):
                raise ErrorCuenta("Demasiados intentos. Probá de nuevo en unos minutos.")
        with self.db.cursor() as c:
            c.execute("SELECT * FROM usuarios WHERE email=%s", (email,))
            u = c.fetchone()
        if not u or not verificar(clave, u["clave_hash"]):
            self.limitador.fallo(f"e:{email}")
            self.limitador.fallo(f"i:{ip}")
            raise ErrorCuenta("Email o clave incorrectos")
        if not u["activo"]:
            raise ErrorCuenta("La cuenta está desactivada")
        self.limitador.limpiar(f"e:{email}")
        return u, self.abrir_sesion(u["id"])

    def abrir_sesion(self, uid: int) -> str:
        token = secrets.token_urlsafe(32)
        with self.db.cursor() as c:
            c.execute("DELETE FROM sesiones WHERE expira < UTC_TIMESTAMP()")
            c.execute("INSERT INTO sesiones (token_hash, usuario_id, expira) VALUES (%s,%s,%s)",
                      (_h(token), uid, datetime.now(timezone.utc).replace(tzinfo=None) + DURACION_SESION))
            c.execute("UPDATE usuarios SET ultimo_acceso=UTC_TIMESTAMP() WHERE id=%s", (uid,))
        return token

    def por_sesion(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self.db.cursor() as c:
            c.execute("""SELECT u.* FROM sesiones s JOIN usuarios u ON u.id = s.usuario_id
                         WHERE s.token_hash=%s AND s.expira > UTC_TIMESTAMP() AND u.activo=1""", (_h(token),))
            return c.fetchone()

    def cerrar_sesion(self, token: str | None) -> None:
        if token:
            with self.db.cursor() as c:
                c.execute("DELETE FROM sesiones WHERE token_hash=%s", (_h(token),))

    def cambiar_clave(self, uid: int, clave: str) -> None:
        if len(clave) < 8:
            raise ErrorCuenta("La clave debe tener al menos 8 caracteres")
        with self.db.cursor() as c:
            c.execute("UPDATE usuarios SET clave_hash=%s WHERE id=%s", (hashear(clave), uid))
            c.execute("DELETE FROM sesiones WHERE usuario_id=%s", (uid,))
