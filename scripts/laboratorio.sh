#!/usr/bin/env bash
# Levanta todo el laboratorio en una sola PC: broker MQTT, simulador de Shelly y app.
# Ctrl+C para cortar todo.
set -euo pipefail
cd "$(dirname "$0")/.."
export APP_HOST="${APP_HOST:-0.0.0.0}" SIM_HOST="${SIM_HOST:-0.0.0.0}"   # para que el celular de la misma wifi pueda entrar

pids=()
trap 'kill "${pids[@]}" 2>/dev/null' EXIT

if command -v mosquitto >/dev/null && ! nc -z 127.0.0.1 1883 2>/dev/null; then
  mosquitto -p 1883 & pids+=($!)
elif ! nc -z 127.0.0.1 1883 2>/dev/null; then
  python scripts/broker_dev.py & pids+=($!)
fi
sleep 1
python -m simulador.shelly_sim & pids+=($!)
sleep 1
python -m vending.app & pids+=($!)

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
TOKEN=$(grep -E '^TOKEN_LAB=' .env 2>/dev/null | cut -d= -f2 || true)
echo
echo "  Tienda:      http://${IP:-localhost}:8100/tienda      (con REGISTRO=mysql)"
echo "  Admin:       http://${IP:-localhost}:8100/admin"
echo "  Laboratorio: http://${IP:-localhost}:8100/lab?token=${TOKEN:-cambiar-esto}"
echo "  Celular:     http://${IP:-localhost}:8100/camara?token=${TOKEN:-cambiar-esto}"
echo "  Simulador:   http://${IP:-localhost}:8101/?token=${TOKEN:-cambiar-esto}"
echo
wait
