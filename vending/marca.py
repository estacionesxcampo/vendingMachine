"""Marca visible (nombre, logo, colores, tipografía), leída de config/marcas.json.

Para cambiar de marca: editar "activa" en config/marcas.json (o MARCA=... en /etc/vending.env)
y reiniciar vending-app. Las páginas usan marcadores {{MARCA_*}} que se completan acá.
"""
from __future__ import annotations

import html
import json
import os
from pathlib import Path

from .config import RAIZ

ARCHIVO = Path(os.environ.get("MARCAS_JSON", str(RAIZ / "config" / "marcas.json")))


def _vars(c: dict) -> str:
    return (f"--bg:{c['bg']}; --card:{c['card']}; --txt:{c['txt']}; --sub:{c['sub']}; --line:{c['line']}; "
            f"--pri:{c['pri']}; --pri-txt:{c['pri_txt']}; --sol:{c['acento']};")


class Marca:
    def __init__(self, archivo: Path = ARCHIVO, clave: str | None = None):
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        self.clave = clave or os.environ.get("MARCA") or datos["activa"]
        if self.clave not in datos["marcas"]:
            raise ValueError(f"Marca desconocida: {self.clave}. Opciones: {', '.join(datos['marcas'])}")
        m = datos["marcas"][self.clave]
        self.datos = m
        self.logo_svg = m["logo"]
        estilo = (f"<style id=\"marca\">\n  :root {{ {_vars(m['claro'])} --fuente-marca:{m['fuente']}; --peso-marca:{m['peso']}; }}\n"
                  f"  @media (prefers-color-scheme: dark) {{ :root {{ {_vars(m['oscuro'])} }} }}\n</style>")
        self.reemplazos = {
            "{{MARCA_NOMBRE}}": html.escape(m["nombre"]),
            "{{MARCA_LEMA}}": html.escape(m["lema"]),
            "{{MARCA_LOGO}}": m["logo"],
            "{{MARCA_FUENTE_CSS}}": m["fuente_css"],
            "{{MARCA_BARRA}}": m["barra"],
            "{{MARCA_ESTILO}}": estilo,
        }

    def aplicar(self, texto: str) -> str:
        for k, v in self.reemplazos.items():
            texto = texto.replace(k, v)
        return texto

    def svg_archivo(self) -> str:
        return self.logo_svg.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
