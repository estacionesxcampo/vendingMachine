"""Crea (o reactiva y le cambia la clave a) un administrador.

    python -m vending.crear_admin email@ejemplo.com "Nombre"      -> imprime una clave al azar
"""
from __future__ import annotations

import secrets
import sys

from .config import Config
from .cuentas import Cuentas, ErrorCuenta
from .db import BaseDatos


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    email, nombre = sys.argv[1].strip().lower(), sys.argv[2]
    cfg = Config()
    if cfg.registro != "mysql":
        print("Hace falta REGISTRO=mysql (correr antes despliegue/crear_base.sh)")
        return 1
    db = BaseDatos(cfg)
    db.migrar()
    cuentas = Cuentas(db)
    clave = secrets.token_urlsafe(9)
    with db.cursor() as c:
        c.execute("SELECT id FROM usuarios WHERE email=%s", (email,))
        fila = c.fetchone()
    if fila:
        cuentas.cambiar_clave(fila["id"], clave)
        with db.cursor() as c:
            c.execute("UPDATE usuarios SET rol='admin', activo=1 WHERE id=%s", (fila["id"],))
        print(f"El usuario {email} ya existía: ahora es administrador y tiene clave nueva.")
    else:
        try:
            cuentas.crear(email, nombre, clave, rol="admin")
        except ErrorCuenta as e:
            print(f"Error: {e}")
            return 1
        print(f"Administrador {email} creado.")
    print(f"Clave: {clave}   (cambiala desde el panel, en 'Mi cuenta')")
    return 0


if __name__ == "__main__":
    sys.exit(main())
