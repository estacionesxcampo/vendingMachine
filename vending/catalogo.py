"""Productos, precios y stock por puerta.

Interfaz común:
  listar(puerta)                       -> productos de esa puerta con precio y stock
  preparar(puerta, [{producto_id, cantidad}]) -> items con nombre y precio (valida stock)
  descontar(pedido) / devolver(pedido) -> mueve el stock (venta / anulación)
  reponer(puerta, producto_id, cantidad, nota)

CatalogoMemoria: lee config/productos_ejemplo.json (laboratorio sin MySQL; el stock se pierde al reiniciar).
CatalogoMySQL:   vending/db.py.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Protocol


class ErrorCatalogo(Exception):
    """Producto inexistente, de otra puerta, o sin stock suficiente."""


class Catalogo(Protocol):
    def listar(self, puerta: str) -> list[dict]: ...
    def preparar(self, puerta: str, pedido_items: list[dict]) -> list[dict]: ...
    def descontar(self, pedido) -> None: ...
    def devolver(self, pedido) -> None: ...
    def reponer(self, puerta: str, producto_id: int, cantidad: int, nota: str = "") -> int: ...


def normalizar(pedido_items: list[dict]) -> dict[int, int]:
    """Junta cantidades por producto y valida que sean positivas."""
    total: dict[int, int] = {}
    for it in pedido_items:
        try:
            pid, cant = int(it["producto_id"]), int(it.get("cantidad", 1))
        except (KeyError, TypeError, ValueError):
            raise ErrorCatalogo("Item inválido")
        if cant <= 0 or cant > 20:
            raise ErrorCatalogo("Cantidad inválida")
        total[pid] = total.get(pid, 0) + cant
    if not total:
        raise ErrorCatalogo("El pedido no tiene productos")
    return total


class CatalogoMemoria:
    def __init__(self, archivo: Path):
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        self.productos = {i + 1: {"producto_id": i + 1, **p} for i, p in enumerate(datos["productos"])}
        por_sku = {p["sku"]: pid for pid, p in self.productos.items()}
        self.stock = {puerta: {por_sku[sku]: c for sku, c in items.items()} for puerta, items in datos["stock"].items()}
        self._lock = threading.Lock()

    def listar(self, puerta):
        return [{**self.productos[pid], "stock": c} for pid, c in self.stock.get(puerta, {}).items()]

    def preparar(self, puerta, pedido_items):
        items = []
        for pid, cant in normalizar(pedido_items).items():
            if pid not in self.stock.get(puerta, {}):
                raise ErrorCatalogo(f"El producto {pid} no está en esta puerta")
            if self.stock[puerta][pid] < cant:
                raise ErrorCatalogo(f"Sin stock de {self.productos[pid]['nombre']}")
            p = self.productos[pid]
            items.append({"producto_id": pid, "nombre": p["nombre"], "cantidad": cant, "precio_gs": p["precio_gs"]})
        return items

    def descontar(self, pedido):
        with self._lock:
            s = self.stock[pedido.puerta]
            if any(s.get(i["producto_id"], 0) < i["cantidad"] for i in pedido.items):
                raise ErrorCatalogo("Sin stock suficiente")
            for i in pedido.items:
                s[i["producto_id"]] -= i["cantidad"]

    def devolver(self, pedido):
        with self._lock:
            for i in pedido.items:
                self.stock[pedido.puerta][i["producto_id"]] += i["cantidad"]

    def reponer(self, puerta, producto_id, cantidad, nota=""):
        if producto_id not in self.productos:
            raise ErrorCatalogo("Producto inexistente")
        with self._lock:
            s = self.stock.setdefault(puerta, {})
            s[producto_id] = max(0, s.get(producto_id, 0) + cantidad)
            return s[producto_id]
