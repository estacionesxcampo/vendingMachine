"""Broker MQTT mínimo en Python, sólo para probar en una PC sin Mosquitto.

En el EC2 (y para el laboratorio si se puede) usar Mosquitto:  sudo apt install mosquitto
Uso:  python scripts/broker_dev.py   (escucha en 0.0.0.0:1883, sin usuario)
"""
import asyncio
import logging

from amqtt.broker import Broker

CONFIG = {
    "listeners": {"default": {"type": "tcp", "bind": "0.0.0.0:1883"}},
    "plugins": {
        "amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True},
        "amqtt.plugins.sys.broker.BrokerSysPlugin": {"sys_interval": 0},
    },
}


async def main() -> None:
    broker = Broker(CONFIG)
    await broker.start()
    logging.info("Broker MQTT de desarrollo escuchando en :1883")
    await asyncio.Event().wait()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("amqtt").setLevel(logging.WARNING)
    asyncio.run(main())
