#!/usr/bin/env bash
# Crea el primer administrador (o le resetea la clave a uno existente).
#   sudo ./despliegue/crear_admin.sh tu@email.com "Tu nombre"
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Correr con sudo"; exit 1; }
[[ $# -ge 2 ]] || { echo "Uso: sudo $0 tu@email.com \"Tu nombre\""; exit 1; }
set -a; . /etc/vending.env; set +a
cd /opt/vending
exec runuser -u vending -- /opt/vending/.venv/bin/python -m vending.crear_admin "$1" "$2"
