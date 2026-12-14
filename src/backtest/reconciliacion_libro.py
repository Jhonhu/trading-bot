"""Reconciliación del libro sombra contra lo que dicen las velas CERRADAS.

Es la pregunta de marzo de 2027 desde el 26/10/2026 (CLAUDE.md §6): ya no
"¿el libro demuestra ventaja?" —no tiene potencia—, sino "¿producción
reproduce al gemelo operación por operación?". Mismas reglas y mismos datos
deben dar las mismas operaciones; cada diferencia es un defecto de
implementación hasta que se explique.

Parte A (este módulo): la RESOLUCIÓN de cada operación ya registrada —si llenó,
a qué precio, cuándo y cómo cerró— recalculada con las mismas funciones del
libro (`avanzar`) pero SOLO sobre velas cerradas. El libro, en cambio, resuelve
salidas también con la vela de hoy a medias (asimetría deliberada de
`avanzar`). Si un día tocó el target a media sesión y el stop después,
producción pudo cerrar por target y la vela completa diría stop: esa es la
clase de diferencia que esto existe para encontrar.

Criterios de "igual", acordados con el usuario el 26/10/2026: fechas, estado y
motivo exactos; precios exactos a 4 decimales (lo que guarda el libro).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from src.backtest.libro_sombra import (
    EstadoSombra,
    OperacionSombra,
    avanzar,
    fechas_de_mercado,
    precio_limite_de_entrada,
)

NY = ZoneInfo("America/New_York")
CIERRE = time(16, 0)
TOLERANCIA_PRECIO = 1e-4

CONFIRMAR = "resuelta con una vela que en estos datos aún no está cerrada: confirmar con datos más nuevos"
SIN_EXPLICAR = "SIN EXPLICAR"

CAMPOS = ("estado", "fecha_llenado", "precio_llenado", "fecha_cierre", "precio_cierre", "motivo_cierre")


@dataclass(frozen=True)
class Diferencia:
    """Un campo en que el libro y las velas cerradas no coinciden."""

    simbolo: str
    fecha_senal: str
    campo: str
    libro: Any
    cerradas: Any
    causa: str


def ultima_sesion_cerrada(guardado_utc: str) -> str:
    """Fecha de la última sesión completa en un marco guardado en ese instante.

    Guardado antes de las 16:00 NY, la vela de ese día está a medias y la última
    cerrada es la anterior. Se devuelve como cota: se usan las velas con fecha
    ESTRICTAMENTE menor que la devuelta si el guardado fue en sesión.

    Args:
        guardado_utc: Instante ISO del guardado de la caché.

    Returns:
        ``YYYY-MM-DD`` del primer día NO cerrado (las velas válidas son las
        anteriores a él).
    """
    instante = datetime.fromisoformat(guardado_utc.replace("Z", "+00:00")).astimezone(NY)
    if instante.time() >= CIERRE:
        siguiente = instante.date().toordinal() + 1
        return datetime.fromordinal(siguiente).date().isoformat()
    return instante.date().isoformat()


def velas_cerradas(barras: pd.DataFrame, primer_dia_abierto: str) -> pd.DataFrame:
    """Solo las velas con fecha anterior a ``primer_dia_abierto``."""
    fechas = pd.Series(fechas_de_mercado(barras), index=barras.index)
    return barras[fechas < primer_dia_abierto].reset_index(drop=True)


def resolver_con_cerradas(
    detalle: Mapping[str, Any], barras_cerradas: pd.DataFrame, maximo_velas: int
) -> OperacionSombra:
    """La operación vuelta a resolver desde su nacimiento, con velas cerradas.

    Se parte de la señal tal como quedó registrada —límite, stop, target— y se
    borra todo lo que vino después, para que `avanzar` lo decida otra vez.
    """
    operacion = OperacionSombra.desde_detalle(dict(detalle))
    operacion.estado = EstadoSombra.PENDIENTE.value
    for campo in ("fecha_llenado", "precio_llenado", "fecha_cierre", "precio_cierre",
                  "motivo_cierre", "velas_sostenida"):
        setattr(operacion, campo, None)
    # Sin `fecha_mercado_actual`: las velas ya vienen recortadas a las cerradas.
    avanzar(operacion, barras_cerradas, maximo_velas)
    return operacion


def _iguales(campo: str, a: Any, b: Any) -> bool:
    if campo.startswith("precio") and a is not None and b is not None:
        return abs(float(a) - float(b)) <= TOLERANCIA_PRECIO
    return a == b


def comparar(
    detalle: Mapping[str, Any],
    barras_cerradas: pd.DataFrame,
    primer_dia_abierto: str,
    maximo_velas: int,
    margen_entrada: float,
) -> List[Diferencia]:
    """Diferencias entre una operación del libro y su resolución con cerradas.

    Args:
        detalle: La operación tal como está en el archivo del libro.
        barras_cerradas: Velas cerradas del símbolo.
        primer_dia_abierto: Primer día cuya vela NO está cerrada en los datos.
        maximo_velas: Plazo del libro.
        margen_entrada: Margen del límite (``entry_limit_slippage_delayed_pct``).

    Returns:
        Las diferencias, cada una con su causa probable.
    """
    simbolo, fecha = detalle["simbolo"], detalle["fecha_senal"]
    diferencias: List[Diferencia] = []

    limite = round(precio_limite_de_entrada(float(detalle["precio_referencia"]), margen_entrada), 4)
    if not _iguales("precio_limite", detalle["precio_limite"], limite):
        diferencias.append(Diferencia(simbolo, fecha, "precio_limite", detalle["precio_limite"],
                                      limite, SIN_EXPLICAR))

    gemelo = resolver_con_cerradas(detalle, barras_cerradas, maximo_velas)
    # Si el libro decidió algo con una vela que aquí todavía no está cerrada,
    # la discrepancia no es un defecto todavía: se confirma con datos nuevos.
    fechas_libro = [detalle.get("fecha_llenado"), detalle.get("fecha_cierre")]
    usa_vela_abierta = any(f is not None and f >= primer_dia_abierto for f in fechas_libro)

    for campo in CAMPOS:
        del_libro, de_cerradas = detalle.get(campo), getattr(gemelo, campo)
        if not _iguales(campo, del_libro, de_cerradas):
            diferencias.append(Diferencia(simbolo, fecha, campo, del_libro, de_cerradas,
                                          CONFIRMAR if usa_vela_abierta else SIN_EXPLICAR))
    return diferencias


def reconciliar(
    operaciones: List[Mapping[str, Any]],
    velas: Mapping[str, pd.DataFrame],
    primer_dia_abierto: Mapping[str, str],
    maximo_velas: int,
    margen_entrada: float,
) -> Dict[str, Any]:
    """Reconcilia un libro entero.

    Returns:
        ``{"revisadas", "sin_velas": [...], "diferencias": [Diferencia, ...]}``.
    """
    diferencias: List[Diferencia] = []
    sin_velas: List[str] = []
    for detalle in operaciones:
        simbolo = detalle["simbolo"]
        if simbolo not in velas:
            sin_velas.append(f"{simbolo} {detalle['fecha_senal']}")
            continue
        cerradas = velas_cerradas(velas[simbolo], primer_dia_abierto[simbolo])
        diferencias += comparar(detalle, cerradas, primer_dia_abierto[simbolo],
                                maximo_velas, margen_entrada)
    return {"revisadas": len(operaciones) - len(sin_velas), "sin_velas": sin_velas,
            "diferencias": diferencias}
