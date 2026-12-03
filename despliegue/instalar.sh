#!/usr/bin/env bash
# Instala (o actualiza) la expendedora en el servidor, al lado de lo que ya corre.
#
#   sudo ./despliegue/instalar.sh vending.tudominio.com
#
# Qué hace:
#   - Usuario "vending", código en /opt/vending, datos en /var/lib/vending, entorno Python propio.
#   - Broker MQTT propio (servicio vending-broker) sólo en 127.0.0.1:1884. No toca Mosquitto ni el 1883.
#   - Servicios systemd: vending-app (127.0.0.1:8100) y vending-sim (127.0.0.1:8101).
#   - VirtualHost de Apache en un archivo aparte para el subdominio, con SSL por certbot.
# Qué NO hace: no toca otros VirtualHost, ni MySQL, ni Mosquitto, ni abre puertos nuevos.
# Antes de recargar Apache respalda su configuración y corre configtest; si falla, deshace y sale.
set -euo pipefail

DOMINIO="${1:-}"
[[ -n "$DOMINIO" ]] || { echo "Uso: sudo $0 vending.tudominio.com"; exit 1; }
[[ $EUID -eq 0 ]] || { echo "Correr con sudo"; exit 1; }

ORIGEN="$(cd "$(dirname "$0")/.." && pwd)"
DESTINO=/opt/vending
DATOS=/var/lib/vending
USUARIO=vending
FECHA=$(date +%Y%m%d-%H%M%S)
paso() { echo -e "\n==> $*"; }

# ---------- Distro ----------
if command -v apt-get >/dev/null; then
  FAMILIA=debian; APACHE_SVC=apache2; APACHE_CONF=/etc/apache2; VHOST=$APACHE_CONF/sites-available/vending.conf
  APACHECTL="apache2ctl"; LOGDIR=/var/log/apache2
else
  FAMILIA=redhat; APACHE_SVC=httpd; APACHE_CONF=/etc/httpd; VHOST=$APACHE_CONF/conf.d/vending.conf
  APACHECTL="apachectl"; LOGDIR=/var/log/httpd
fi
paso "Sistema: $FAMILIA, Apache: $APACHE_SVC"

# ---------- Paquetes ----------
paso "Paquetes del sistema"
if [[ $FAMILIA == debian ]]; then
  # Un repositorio ajeno roto (PPA, Grafana, etc.) no debe frenar la instalación.
  apt-get update -qq || apt-get update -qq --allow-releaseinfo-change \
    || echo "   AVISO: apt-get update tuvo errores en otros repositorios; se sigue con lo que hay."
  apt-get install -y -qq python3 python3-venv python3-pip rsync curl >/dev/null
else
  dnf install -y -q python3 python3-pip rsync >/dev/null
fi
# Hace falta Python 3.10+. Amazon Linux 2023 trae 3.9 como python3, pero ofrece python3.11.
py_ok() { command -v "$1" >/dev/null && "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; }
PY=""
for c in python3.12 python3.11 python3; do py_ok $c && { PY=$(command -v $c); break; }; done
if [[ -z $PY && $FAMILIA == redhat ]]; then
  dnf install -y -q python3.11 python3.11-pip >/dev/null && PY=$(command -v python3.11)
fi
[[ -n $PY ]] || { echo "Hace falta Python 3.10 o más nuevo"; exit 1; }
echo "   Python: $PY ($("$PY" -V))"

# ---------- Usuario y carpetas ----------
paso "Usuario y carpetas"
id "$USUARIO" >/dev/null 2>&1 || useradd --system --home "$DESTINO" --shell /usr/sbin/nologin "$USUARIO"
mkdir -p "$DESTINO" "$DATOS"
rsync -a --delete --exclude .git --exclude .venv --exclude datos --exclude .env "$ORIGEN"/ "$DESTINO"/
chown -R root:root "$DESTINO"
chown -R "$USUARIO":"$USUARIO" "$DATOS"
chmod 750 "$DATOS"

paso "Entorno Python"
[[ -d "$DESTINO/.venv" ]] || "$PY" -m venv "$DESTINO/.venv"
"$DESTINO/.venv/bin/pip" install -q --upgrade pip
"$DESTINO/.venv/bin/pip" install -q -r "$DESTINO/requirements.txt"

# ---------- Configuración ----------
ENVF=/etc/vending.env
if [[ ! -f $ENVF ]]; then
  paso "Configuración nueva en $ENVF"
  TOKEN=$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 24)
  sed -e "s/^TOKEN_LAB=.*/TOKEN_LAB=$TOKEN/" "$DESTINO/.env.ejemplo" > $ENVF
  echo "DATOS_DIR=$DATOS" >> $ENVF
  chown root:"$USUARIO" $ENVF; chmod 640 $ENVF
else
  paso "Se mantiene la configuración existente de $ENVF"
fi
TOKEN=$(grep -E '^TOKEN_LAB=' $ENVF | cut -d= -f2)
# Ajustes de versiones anteriores: 8 s era poco para que el huésped llegue a abrir.
sed -i -e 's/^SEGUNDOS_LIBERADA=8$/SEGUNDOS_LIBERADA=20/' -e 's/^ESPERA_APERTURA=30$/ESPERA_APERTURA=22/' $ENVF
grep -q '^DEPARTAMENTOS=' $ENVF || echo "DEPARTAMENTOS=1,2,3,4,5,6" >> $ENVF
# Botones "Abrir/Cerrar puerta (simulado)" en la tienda mientras no haya Shelly reales (dejar vacío para quitarlos).
grep -q '^SIMULADOR_URL=' $ENVF || echo "SIMULADOR_URL=http://127.0.0.1:8101" >> $ENVF

# ---------- Broker MQTT propio ----------
# La expendedora usa su PROPIO broker en 127.0.0.1:$PUERTO_MQTT. Nunca toca el Mosquitto
# del sistema ni el puerto 1883, que pueden estar en uso por otros productos del servidor.
PUERTO_MQTT=1884
paso "Broker MQTT propio (sólo 127.0.0.1:$PUERTO_MQTT)"
# Limpieza de una versión anterior de este script que agregaba un archivo al Mosquitto del sistema.
if [[ -f /etc/mosquitto/conf.d/vending.conf ]]; then
  rm -f /etc/mosquitto/conf.d/vending.conf
  echo "   Se quitó /etc/mosquitto/conf.d/vending.conf (de una instalación anterior)."
  systemctl is-enabled --quiet mosquitto 2>/dev/null && { systemctl restart mosquitto || true; }
fi
if ! systemctl is-active --quiet vending-broker 2>/dev/null \
   && (exec 3<>/dev/tcp/127.0.0.1/$PUERTO_MQTT) 2>/dev/null; then
  echo "El puerto $PUERTO_MQTT ya lo usa otro programa. Avisar antes de seguir."; exit 1
fi
grep -q '^MQTT_PORT=' $ENVF && sed -i "s/^MQTT_PORT=.*/MQTT_PORT=$PUERTO_MQTT/" $ENVF || echo "MQTT_PORT=$PUERTO_MQTT" >> $ENVF
sed -i "s/^MQTT_HOST=.*/MQTT_HOST=127.0.0.1/" $ENVF
install -m 644 "$DESTINO/despliegue/vending-broker.service" /etc/systemd/system/
BROKER_UNIT=vending-broker.service

# ---------- Servicios ----------
paso "Servicios systemd"
for u in vending-app vending-sim; do
  sed "s/@BROKER@/$BROKER_UNIT/" "$DESTINO/despliegue/$u.service" > /etc/systemd/system/$u.service
done
systemctl daemon-reload
systemctl enable vending-broker
systemctl restart vending-broker
systemctl enable vending-app vending-sim
systemctl restart vending-sim vending-app
sleep 3
for u in vending-app vending-sim; do
  systemctl is-active --quiet $u || { journalctl -u $u -n 30 --no-pager; echo "$u no arrancó"; exit 1; }
done

# ---------- Apache ----------
paso "Apache: respaldo de la configuración en /root/respaldo-apache-$FECHA.tgz"
tar czf /root/respaldo-apache-$FECHA.tgz -C / "${APACHE_CONF#/}"

if [[ $FAMILIA == debian ]]; then
  a2enmod -q proxy proxy_http headers rewrite ssl >/dev/null
else
  httpd -M 2>/dev/null | grep -q proxy_http_module || { echo "Falta mod_proxy_http en Apache"; exit 1; }
fi

VHOST_PREVIO=""
[[ -f $VHOST ]] && { VHOST_PREVIO=$(mktemp); cp "$VHOST" "$VHOST_PREVIO"; }
sed -e "s/@DOMINIO@/$DOMINIO/g" -e "s#@LOGDIR@#$LOGDIR#g" "$DESTINO/despliegue/apache-vending.conf" > "$VHOST"
[[ $FAMILIA == debian ]] && a2ensite -q vending >/dev/null

if ! $APACHECTL configtest 2>/tmp/vending-configtest.log; then
  cat /tmp/vending-configtest.log
  echo "La configuración de Apache no pasó la prueba: se deshace el cambio y NO se recarga."
  if [[ -n $VHOST_PREVIO ]]; then cp "$VHOST_PREVIO" "$VHOST"; else
    [[ $FAMILIA == debian ]] && a2dissite -q vending >/dev/null; rm -f "$VHOST"; fi
  exit 1
fi
systemctl reload $APACHE_SVC

# ---------- SSL ----------
if command -v certbot >/dev/null; then
  if [[ ! -d /etc/letsencrypt/live/$DOMINIO ]]; then
    paso "Certificado SSL para $DOMINIO"
    certbot --apache -d "$DOMINIO" --non-interactive --agree-tos --register-unsafely-without-email --redirect \
      || echo "   certbot falló: revisá que el DNS de $DOMINIO apunte a este servidor y volvé a correr el script."
  fi
else
  echo "   certbot no está instalado: el sitio queda sólo en http hasta configurar SSL."
fi

# ---------- Prueba ----------
paso "Prueba rápida"
OK=""
for i in $(seq 1 30); do
  if R=$(curl -fsS -H "x-token: $TOKEN" http://127.0.0.1:8100/api/puertas 2>/dev/null) && [[ $R == *'"en_linea":true'* ]]; then OK=1; break; fi
  sleep 1
done
if [[ -n $OK ]]; then
  echo "   App respondiendo y viendo los Shelly simulados."
else
  echo "   ATENCIÓN: la app no responde o no ve los Shelly. Revisar: journalctl -u vending-app -n 50"
fi

cat <<EOF

Listo. Enlaces (guardalos, llevan el token):
  Tienda (huéspedes):  https://$DOMINIO/tienda
  Administración:      https://$DOMINIO/admin      (primer admin: ./despliegue/crear_admin.sh tu@email.com "Tu nombre")
  Celular (cámara):    https://$DOMINIO/camara?token=$TOKEN
  Simulador:           https://$DOMINIO/sim/?token=$TOKEN
  Laboratorio:         https://$DOMINIO/lab?token=$TOKEN

Logs:        journalctl -u vending-app -f      journalctl -u vending-sim -f
Actualizar:  cd <carpeta del repo> && git pull && sudo ./despliegue/instalar.sh $DOMINIO
EOF
