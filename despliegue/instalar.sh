#!/usr/bin/env bash
# Instala (o actualiza) la expendedora en el servidor, al lado de lo que ya corre.
#
#   sudo ./despliegue/instalar.sh vending.tudominio.com
#
# Qué hace:
#   - Usuario "vending", código en /opt/vending, datos en /var/lib/vending, entorno Python propio.
#   - Broker MQTT (Mosquitto, o el broker de Python si la distro no trae Mosquitto) sólo en 127.0.0.1.
#   - Servicios systemd: vending-app (127.0.0.1:8100) y vending-sim (127.0.0.1:8101).
#   - VirtualHost de Apache en un archivo aparte para el subdominio, con SSL por certbot.
# Qué NO hace: no toca otros VirtualHost, ni MySQL, ni abre puertos nuevos.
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
  apt-get install -y -qq mosquitto >/dev/null || echo "   (no se pudo instalar Mosquitto: se usa el broker de Python)"
else
  dnf install -y -q python3 python3-pip rsync >/dev/null
  dnf install -y -q mosquitto >/dev/null 2>&1 || echo "   (Mosquitto no está en los repositorios: se usa el broker de Python)"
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

# ---------- Broker MQTT ----------
paso "Broker MQTT (sólo 127.0.0.1:1883)"
if command -v mosquitto >/dev/null; then
  mkdir -p /etc/mosquitto/conf.d
  install -m 644 "$DESTINO/despliegue/mosquitto-vending.conf" /etc/mosquitto/conf.d/vending.conf
  systemctl enable --now mosquitto
  systemctl restart mosquitto
  BROKER_UNIT=mosquitto.service
  systemctl disable --now vending-broker 2>/dev/null || true
else
  install -m 644 "$DESTINO/despliegue/vending-broker.service" /etc/systemd/system/
  BROKER_UNIT=vending-broker.service
fi

# ---------- Servicios ----------
paso "Servicios systemd"
for u in vending-app vending-sim; do
  sed "s/@BROKER@/$BROKER_UNIT/" "$DESTINO/despliegue/$u.service" > /etc/systemd/system/$u.service
done
systemctl daemon-reload
[[ $BROKER_UNIT == vending-broker.service ]] && systemctl enable --now vending-broker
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
  Compras:    https://$DOMINIO/?token=$TOKEN
  Celular:    https://$DOMINIO/camara?token=$TOKEN
  Simulador:  https://$DOMINIO/sim/?token=$TOKEN

Logs:        journalctl -u vending-app -f      journalctl -u vending-sim -f
Actualizar:  cd <carpeta del repo> && git pull && sudo ./despliegue/instalar.sh $DOMINIO
EOF
