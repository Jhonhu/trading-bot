# -*- coding: utf-8 -*-
"""Pruebas de `src/backtest/reconciliacion_libro.py` (parte A).

Un "0 diferencias" solo vale si el comparador es capaz de ver una. Cada prueba
de aquí fabrica una discrepancia concreta y exige que salga, con su causa.
"""

from __future__ import annotations

from typing import Any, Dict

import pandas as pd
import pytest

from src.backtest.reconciliacion_libro import (
    CONFIRMAR,
    SIN_EXPLICAR,
    comparar,
    reconciliar,
    ultima_sesion_cerrada,
    velas_cerradas,
)

SESIONES = [str(d.date()) for d in pd.bdate_range("2026-10-01", periods=12)]
ABIERTO = "2026-10-17"  # posterior a todas: las 12 velas cuentan como cerradas


def _velas(**cambios: Dict[str, float]) -> pd.DataFrame:
    filas = [{"date": f, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}
             for f in SESIONES]
    for indice, valores in cambios.items():
        filas[int(indice[1:])].update(valores)
    return pd.DataFrame(filas)


def _op(**cambios: Any) -> Dict[str, Any]:
    """Señal el día 0, límite 100,6: llena el día 1 a 100 (abre por debajo)."""
    base = dict(simbolo="MSFT", fecha_senal=SESIONES[0], senal_utc="2026-10-01T14:00:00+00:00",
                confluencia=4, precio_referencia=100.0, precio_limite=100.6, stop=95.0,
                target=120.0, cantidad=10, estado="abierta", fecha_llenado=SESIONES[1],
                precio_llenado=100.0, fecha_cierre=None, precio_cierre=None,
                motivo_cierre=None, velas_sostenida=None)
    base.update(cambios)
    return base


def _diferencias(op: Dict[str, Any], velas: pd.DataFrame, abierto: str = ABIERTO):
    return comparar(op, velas_cerradas(velas, abierto), abierto, 250, 0.006)


def test_una_operacion_coherente_no_da_diferencias() -> None:
    assert _diferencias(_op(), _velas()) == []


def test_un_cierre_por_stop_coherente_tampoco() -> None:
    velas = _velas(v5={"low": 94.0})
    op = _op(estado="cerrada", fecha_cierre=SESIONES[5], precio_cierre=95.0,
             motivo_cierre="stop", velas_sostenida=4)
    assert _diferencias(op, velas) == []


def test_target_en_el_libro_pero_la_vela_completa_toca_los_dos() -> None:
    """La clase de defecto que esto existe para ver: con la vela entera, una
    sesión que toca stop y target se resuelve por STOP (el peor caso)."""
    velas = _velas(v5={"low": 94.0, "high": 121.0})
    op = _op(estado="cerrada", fecha_cierre=SESIONES[5], precio_cierre=120.0,
             motivo_cierre="target", velas_sostenida=4)
    campos = {d.campo: d for d in _diferencias(op, velas)}
    assert campos["motivo_cierre"].cerradas == "stop"
    assert campos["motivo_cierre"].causa == SIN_EXPLICAR


def test_lo_decidido_con_una_vela_aun_abierta_se_marca_para_confirmar() -> None:
    velas = _velas(v5={"low": 94.0})
    op = _op(estado="cerrada", fecha_cierre=SESIONES[5], precio_cierre=95.0,
             motivo_cierre="stop", velas_sostenida=4)
    difs = _diferencias(op, velas, abierto=SESIONES[5])  # el día 5 aún no cerró
    assert difs and all(d.causa == CONFIRMAR for d in difs)


def test_no_llenada_en_el_libro_pero_las_cerradas_llenan() -> None:
    op = _op(estado="no_llenada", fecha_llenado=None, precio_llenado=None,
             fecha_cierre=SESIONES[1])
    campos = {d.campo for d in _diferencias(op, _velas())}
    assert {"estado", "fecha_llenado", "precio_llenado"} <= campos


def test_un_precio_de_llenado_distinto() -> None:
    """Una milésima: el criterio acordado es exacto a 4 decimales, y 0,01 no
    discriminaba (por coma flotante, también lo veía una tolerancia de 0,01)."""
    campos = {d.campo for d in _diferencias(_op(precio_llenado=100.001), _velas())}
    assert campos == {"precio_llenado"}


def test_un_limite_mal_calculado() -> None:
    campos = {d.campo for d in _diferencias(_op(precio_limite=100.5), _velas())}
    assert "precio_limite" in campos


def test_un_simbolo_sin_velas_se_lista_no_se_salta() -> None:
    r = reconciliar([_op(simbolo="KO")], {"MSFT": _velas()}, {"MSFT": ABIERTO}, 250, 0.006)
    assert r["revisadas"] == 0 and r["sin_velas"] == [f"KO {SESIONES[0]}"]


@pytest.mark.parametrize(
    "guardado, primer_abierto",
    [
        ("2026-10-26T17:31:00+00:00", "2026-10-26"),  # 13:31 NY: el 26 está a medias
        ("2026-10-26T21:30:00+00:00", "2026-10-27"),  # 17:30 NY: el 26 ya cerró
        ("2026-10-26T20:00:00+00:00", "2026-10-27"),  # 16:00 NY exacto: cerrada
        ("2026-01-05T20:30:00+00:00", "2026-01-05"),  # 15:30 EST en invierno: a medias
    ],
)
def test_ultima_sesion_cerrada(guardado: str, primer_abierto: str) -> None:
    assert ultima_sesion_cerrada(guardado) == primer_abierto
