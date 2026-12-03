"""Configuración del sistema, leída de variables de entorno (o de un archivo .env).

Todo lo que cambia entre laboratorio y producción vive acá o en config/puertas.json,
así el código no se toca al pasar de equipos simulados a reales.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def _cargar_env(ruta: Path) -> None:
    """Carga un .env simple (CLAVE=valor) sin pisar variables ya definidas."""
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        os.environ.setdefault(clave.strip(), valor.strip().strip('"').strip("'"))


_cargar_env(RAIZ / ".env")


def _bool(nombre: str, defecto: bool) -> bool:
    v = os.environ.get(nombre)
    if v is None:
        return defecto
    return v.strip().lower() in ("1", "true", "si", "sí", "yes", "on")


@dataclass
class Puerta:
    id: str
    nombre: str
    shelly: str              # prefijo MQTT del Shelly (topic prefix), p.ej. "shelly-visicooler"
    camara: str              # id de la cámara que mira esta puerta
    abierta_si_entrada: bool = True  # estado de input:0 que significa "puerta abierta"
    entrada_id: int = 0
    rele_id: int = 0


@dataclass
class Config:
    mqtt_host: str = os.environ.get("MQTT_HOST", "127.0.0.1")
    mqtt_port: int = int(os.environ.get("MQTT_PORT", "1883"))
    mqtt_usuario: str | None = os.environ.get("MQTT_USUARIO") or None
    mqtt_clave: str | None = os.environ.get("MQTT_CLAVE") or None
    mqtt_tls: bool = _bool("MQTT_TLS", False)

    datos: Path = Path(os.environ.get("DATOS_DIR", str(RAIZ / "datos")))
    archivo_puertas: Path = Path(os.environ.get("PUERTAS_JSON", str(RAIZ / "config" / "puertas.json")))
    token_lab: str = os.environ.get("TOKEN_LAB", "cambiar-esto")

    # Tiempos del flujo (segundos)
    segundos_liberada: int = int(os.environ.get("SEGUNDOS_LIBERADA", "20"))
    espera_apertura: int = int(os.environ.get("ESPERA_APERTURA", "22"))
    espera_cierre: int = int(os.environ.get("ESPERA_CIERRE", "120"))
    espera_cierre_max: int = int(os.environ.get("ESPERA_CIERRE_MAX", "600"))
    espera_foto: int = int(os.environ.get("ESPERA_FOTO", "90"))
    foto_antes: bool = _bool("FOTO_ANTES", True)

    # Qué implementación usar en cada pieza
    fuente_fotos: str = os.environ.get("FUENTE_FOTOS", "celular")   # celular | carpeta
    verificador: str = os.environ.get("VERIFICADOR", "simulado")    # simulado | (ia, más adelante)
    # Simulador de Shelly (laboratorio). Si está, la tienda muestra botones "Abrir/Cerrar puerta (prueba)".
    # Dejarlo vacío cuando estén los Shelly reales.
    simulador_url: str = os.environ.get("SIMULADOR_URL", "")
    pago: str = os.environ.get("PAGO", "simulado")                   # simulado | (bancard, al final)
    registro: str = os.environ.get("REGISTRO", "archivo")            # archivo | mysql

    # MySQL (base y usuario propios de la expendedora)
    mysql_host: str = os.environ.get("MYSQL_HOST", "127.0.0.1")
    mysql_puerto: int = int(os.environ.get("MYSQL_PUERTO", "3306"))
    mysql_base: str = os.environ.get("MYSQL_BASE", "vending")
    mysql_usuario: str = os.environ.get("MYSQL_USUARIO", "vending")
    mysql_clave: str = os.environ.get("MYSQL_CLAVE", "")
    cargar_ejemplo: bool = _bool("CARGAR_EJEMPLO", True)   # productos de ejemplo si la base está vacía
    archivo_productos: Path = Path(os.environ.get("PRODUCTOS_JSON", str(RAIZ / "config" / "productos_ejemplo.json")))

    # Departamentos para el registro de huéspedes (vacío = campo libre)
    departamentos: list[str] = field(default_factory=lambda: [d.strip() for d in
                                     os.environ.get("DEPARTAMENTOS", "1,2,3,4,5,6").split(",") if d.strip()])

    puertas: dict[str, Puerta] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.datos.mkdir(parents=True, exist_ok=True)
        if not self.puertas:
            self.puertas = cargar_puertas(self.archivo_puertas)


def cargar_puertas(ruta: Path) -> dict[str, Puerta]:
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    return {pid: Puerta(id=pid, **valores) for pid, valores in datos["puertas"].items()}
