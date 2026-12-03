#!/usr/bin/env bash
# Crea la base `vending` y el usuario MySQL `vending`@`localhost` con permisos SÓLO sobre esa base.
# No lee, modifica ni borra ninguna otra base del servidor.
#
#   sudo ./despliegue/crear_base.sh            (usa la conexión de root por socket, como en Ubuntu)
#
# Escribe REGISTRO=mysql y los datos de conexión en /etc/vending.env.
# Si root de MySQL tiene clave, crear /root/.my.cnf con [client] user=root password=... y volver a correr.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Correr con sudo"; exit 1; }

ENVF=/etc/vending.env
BASE=vending
USUARIO=vending
[[ -f $ENVF ]] || { echo "Primero correr despliegue/instalar.sh"; exit 1; }

mysql -N -e "SELECT 1" >/dev/null 2>&1 || {
  echo "No se pudo entrar a MySQL como root. Si root tiene clave, crear /root/.my.cnf:"
  echo "  [client]"; echo "  user=root"; echo "  password=LA_CLAVE"
  echo "y volver a correr este script."; exit 1; }

CLAVE_ACTUAL=$(grep -E '^MYSQL_CLAVE=' $ENVF | cut -d= -f2- || true)
EXISTE_USUARIO=$(mysql -N -e "SELECT COUNT(*) FROM mysql.user WHERE user='$USUARIO' AND host='localhost'")
EXISTE_BASE=$(mysql -N -e "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name='$BASE'")

if [[ $EXISTE_BASE == 1 ]]; then
  # Si la base ya existe, tiene que ser nuestra (vacía o con nuestra tabla de migraciones).
  TABLAS=$(mysql -N -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$BASE'")
  NUESTRA=$(mysql -N -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$BASE' AND table_name='schema_migraciones'")
  if [[ $TABLAS != 0 && $NUESTRA == 0 ]]; then
    echo "Ya existe una base '$BASE' que no es de la expendedora. No se toca. Avisar antes de seguir."; exit 1
  fi
fi

if [[ $EXISTE_USUARIO == 1 && -n $CLAVE_ACTUAL ]]; then
  echo "La base y el usuario ya estaban creados; no se cambia nada."
elif [[ $EXISTE_USUARIO == 1 ]]; then
  echo "Ya existe un usuario MySQL '$USUARIO' que no figura en $ENVF. No se toca. Avisar antes de seguir."; exit 1
else
  # Clave larga al azar que cumple validate_password (mayúscula, minúscula, número y símbolo).
  CLAVE="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 24)Vx7_q"
  mysql <<SQL
CREATE DATABASE IF NOT EXISTS \`$BASE\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER '$USUARIO'@'localhost' IDENTIFIED BY '$CLAVE';
GRANT ALL PRIVILEGES ON \`$BASE\`.* TO '$USUARIO'@'localhost';
SQL
  for k in REGISTRO MYSQL_HOST MYSQL_PUERTO MYSQL_BASE MYSQL_USUARIO MYSQL_CLAVE; do sed -i "/^$k=/d" $ENVF; done
  cat >> $ENVF <<EOF
REGISTRO=mysql
MYSQL_HOST=localhost
MYSQL_PUERTO=3306
MYSQL_BASE=$BASE
MYSQL_USUARIO=$USUARIO
MYSQL_CLAVE=$CLAVE
EOF
  echo "Base '$BASE' y usuario '$USUARIO'@'localhost' creados. Datos guardados en $ENVF."
fi

systemctl restart vending-app
sleep 4
systemctl is-active --quiet vending-app && echo "vending-app reiniciado con MySQL; las tablas se crean solas al arrancar." \
  || { journalctl -u vending-app -n 30 --no-pager; exit 1; }
