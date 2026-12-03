# Expendedora: laboratorio (fase 1)

Visicooler y armario con cerraduras electromagnéticas manejadas por Shelly Plus 1,
sensores de puerta, fotos de verificación y pago. Todo corre en el servidor (EC2);
en el edificio sólo hay Shelly, cámaras y router.

En esta fase todo el hardware está **simulado**, pero el sistema habla exactamente
el mismo idioma que el equipo real, así que después sólo hay que comprar e integrar.

| Pieza | Hoy (laboratorio) | Después (real) | Qué cambia |
|---|---|---|---|
| Cerradura + sensor de puerta | `simulador/shelly_sim.py` (Shelly falso por MQTT) | Shelly Plus 1 real conectado al mismo broker MQTT | Nada en el código. Al Shelly se le carga el broker y el prefijo de `config/puertas.json` |
| Fotos | Celular con la página `/camara` | Cámaras IP que suben por FTP a `datos/ftp/<camara>/` | `FUENTE_FOTOS=carpeta` en `.env` |
| Verificación IA | `VerificadorSimulado` | LLM con visión / modelo propio | Nueva clase en `vending/verificacion/` + `VERIFICADOR=...` |
| Pago | `PagoSimulado` | Bancard vPOS | Nueva clase en `vending/pagos/` + `PAGO=bancard` |
| Registro de pedidos | `datos/pedidos.jsonl` | MySQL (fase 2) | Reemplazar `RegistroPedidos` |

## Flujo de una compra

```
pago → foto ANTES → liberar cerradura (Switch.Set con toggle_after)
     → esperar que abra → trabar de nuevo (el imán agarra al cerrar)
     → esperar que cierre → foto DESPUÉS → verificación → completado / revisar
```

Si el cliente no abre a tiempo: se traba, se anula el cobro y queda `no_abrio`.
Si la puerta queda abierta: alerta y, pasado el máximo, `revisar`.
El propio Shelly vuelve a trabar con `toggle_after` aunque se corte internet.

## Cómo levantar el laboratorio en una PC (Linux, Mac o WSL)

```bash
git clone https://github.com/estacionesxcampo/vendingMachine.git
cd vendingMachine
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.ejemplo .env          # cambiar TOKEN_LAB por algo propio
./scripts/laboratorio.sh
```

El script muestra tres enlaces:

- **Compras** (`:8100/?token=...`): se elige puerta y productos y se "paga".
- **Celular** (`:8100/camara?token=...`): abrirlo en el celular conectado a la misma wifi.
  Cuando el sistema pide una foto aparece el aviso; se toca **Sacar foto**.
- **Simulador** (`:8101/?token=...`): botones para abrir y cerrar cada puerta y para simular un corte de internet.

Prueba automática de todo el flujo (con el laboratorio corriendo):

```bash
python scripts/prueba_punta_a_punta.py
```

### Recorrido manual sugerido

1. En el celular, abrí la página de cámara y elegí `cam-visicooler`.
2. En Compras, elegí Visicooler y tocá **Pagar (simulado) y abrir**.
3. El celular avisa "Foto de ANTES": sacala.
4. En el Simulador, el visicooler pasa a 🔓 Liberada: tocá **Abrir puerta** y después **Cerrar puerta**.
5. El celular avisa "Foto de DESPUÉS": sacala.
6. En Compras el pedido queda `completado`, con las dos fotos.

Casos para probar: no abrir la puerta (queda `no_abrio`), dejarla abierta más de
`ESPERA_CIERRE`, cortar internet del Shelly, `PAGO_SIMULADO=rechazar`,
`VERIFICACION_SIMULADA=revisar`.

## Fase 2 y 3: base de datos, tienda y administración

Con `REGISTRO=mysql` el sistema usa la base `vending` (base y usuario propios; no toca otras bases):

- **Tienda** (`/tienda`): el huésped crea su cuenta (nombre y apellido completos, documento, nacionalidad, dirección, país, email, WhatsApp / celular y clave repetida), elige productos
  de cada puerta con precio y stock reales, paga (simulado por ahora) y sigue en pantalla cada paso:
  abrir, sacar, cerrar. Ve su historial de compras. Mientras se usa el simulador (`SIMULADOR_URL`), la
  pantalla de seguimiento muestra un botón para abrir y cerrar la puerta simulada.
- **Administración** (`/admin`): resumen (ventas 24 h, puertas, stock bajo), pedidos con fotos y pasos,
  productos y precios, stock por puerta (con historial de movimientos), usuarios (activar, desactivar, crear),
  apertura manual de puertas para reponer y auditoría de todo lo que hace cada admin.
- Tablas: `productos`, `stock`, `pedidos`, `pedido_items`, `pedido_eventos`, `pagos`, `movimientos_stock`,
  `usuarios`, `sesiones`, `auditoria`. Se crean y actualizan solas al arrancar (`despliegue/mysql/*.sql`).

En el servidor, después de `instalar.sh`:

```bash
sudo ./despliegue/crear_base.sh                                  # base + usuario MySQL propios
sudo ./despliegue/crear_admin.sh tu@email.com "Tu nombre"         # primer administrador (imprime la clave)
```

Pruebas automáticas: `scripts/prueba_punta_a_punta.py` (flujo y stock) y
`scripts/prueba_interfaz.py --admin-email ... --admin-clave ...` (cuentas, tienda y administración).

### Marca

El nombre, logo, colores y tipografía de la tienda y del panel salen de `config/marcas.json`
(hoy: `buygo24h`; también están `abri`, `pasillo24` y `skyvend`). Para cambiar: poner `MARCA=pasillo24` en
`/etc/vending.env` y `sudo systemctl restart vending-app`, o cambiar `"activa"` en el JSON.

## Instalar en el servidor (EC2)

Queda al lado de lo que ya corre, sin tocarlo: subdominio propio, código en `/opt/vending`,
usuario `vending`, servicios que escuchan sólo en `127.0.0.1`, y un VirtualHost de Apache aparte.
No abre puertos nuevos (el MQTT para los Shelly reales se habilita más adelante).

1. Crear el registro DNS tipo A del subdominio (p. ej. `vending.tudominio.com`) con la IP del EC2.
2. En el EC2, bajar el repo (es privado: hace falta una *deploy key* de sólo lectura o un token de GitHub):
   ```bash
   git clone git@github.com:estacionesxcampo/vendingMachine.git ~/vendingMachine
   cd ~/vendingMachine
   sudo ./despliegue/instalar.sh vending.tudominio.com
   ```
3. El script imprime los enlaces de Compras, Celular y Simulador (con el token). La configuración queda en `/etc/vending.env`.

Lo que hace el script, en orden: instala Python 3.10+ si falta, copia el código,
crea el entorno Python, genera `/etc/vending.env` con un token al azar (sólo la primera vez),
levanta un broker MQTT propio (`vending-broker`, sólo `127.0.0.1:1884`; **no toca el Mosquitto del sistema** que usa lavarropas), instala los servicios `vending-app` y `vending-sim`,
**respalda la configuración de Apache** en `/root/respaldo-apache-<fecha>.tgz`, agrega el VirtualHost,
corre `apachectl configtest` (si falla, deshace y no recarga), recarga Apache y pide el certificado con certbot.

Para actualizar: `git pull && sudo ./despliegue/instalar.sh vending.tudominio.com` (se puede correr las veces que haga falta).
Para quitarlo: `sudo systemctl disable --now vending-app vending-sim vending-broker`, `sudo a2dissite vending` (o borrar
`/etc/httpd/conf.d/vending.conf`) y recargar Apache.

## Cuando llegue el Shelly real

1. Una instancia de Mosquitto **propia de la expendedora** (unit y config aparte, nunca la del sistema que usa lavarropas) con usuario y TLS en el puerto 8883; en `/etc/vending.env`: `MQTT_HOST`, `MQTT_PORT=8883`, `MQTT_TLS=1`, usuario y clave.
2. En la web del Shelly: *Settings → MQTT*: activar, servidor `tu-dominio:8883`, usuario/clave,
   **MQTT prefix** = el de `config/puertas.json` (p. ej. `shelly-visicooler`),
   activar *RPC over MQTT* y *Generic status update over MQTT*, SSL activado.
3. Entrada SW del Shelly en modo **switch** (no "button"), con el sensor magnético de la puerta.
   Si "abierta" sale al revés, cambiar `abierta_si_entrada` en `config/puertas.json`.
4. Apagar el simulador y dejar `SIMULADOR_URL=` vacío en `/etc/vending.env` (quita los botones de prueba de la tienda). Nada más cambia.

## Estructura

```
vending/
  app.py               API + páginas (FastAPI, 127.0.0.1:8100 detrás de Apache en el EC2)
  flujo.py             pasos de una compra
  mqtt_bus.py          conexión MQTT y RPC estilo Shelly Gen2
  hardware/            interfaces Cerradura/SensorPuerta + ShellyPlus1
  camara/              FuenteCelular (lab) y FuenteCarpeta (FTP de cámaras)
  verificacion/        interfaz + verificador simulado
  pagos/               interfaz + pago simulado
  pedidos.py           pedidos y registro (MySQL en fase 2)
  web/                 compra.html, camara.html
simulador/             Shelly Plus 1 simulado + panel
scripts/               laboratorio.sh, broker_dev.py, prueba_punta_a_punta.py
despliegue/            instalar.sh, Apache y servicios systemd para el EC2
config/puertas.json    puertas, prefijos MQTT de cada Shelly y cámara asociada
```

## Notas

- Las páginas usan un token simple (`TOKEN_LAB`) sólo para el laboratorio; la web del huésped
  (fase 3) tendrá su propio acceso.
- La cámara del celular funciona por http en la wifi local. Si se prueba contra el EC2,
  usar el dominio con SSL.
- `scripts/broker_dev.py` es un broker MQTT en Python para no instalar nada; si la PC tiene
  Mosquitto, `laboratorio.sh` lo usa.
