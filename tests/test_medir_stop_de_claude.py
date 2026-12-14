# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_stop_de_claude.py` que no necesitan datos.

Fijan las tres cuentas que el script hace a mano: el riesgo planificado, el
resultado en múltiplos de R, y la detección del stop en el suelo de la banda. Un
error en el denominador de R movería toda la columna de esperanza, que es la que
decide si los stops de Claude le quitan la ventaja a la estrategia.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.backtest.estudio import parametros_de_produccion
from src.backtest.replay import MotivoSalida, Operacion

RAIZ = Path(__file__).resolve().parent.parent
RUTA = RAIZ / "scripts" / "medir_stop_de_claude.py"


def _cargar() -> Any:
    """Importa el script por ruta. Necesita ``scripts/`` en el path: importa
    ``curva_diaria`` del script de los frenos."""
    sys.path.insert(0, str(RAIZ / "scripts"))
    especificacion = importlib.util.spec_from_file_location("stop_claude", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["stop_claude"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


def _op(limite: float, stop: float, acciones: int, pnl: float) -> Operacion:
    return Operacion(
        simbolo="AAA",
        fecha_entrada="2020-01-02",
        precio_entrada=limite,
        stop=stop,
        target=limite + 4 * (limite - stop),
        fecha_salida="2020-01-06",
        precio_salida=limite,
        motivo_salida=MotivoSalida.STOP,
        acciones=acciones,
        confluencia=3,
        comisiones=0.0,
        pnl=pnl,
        precio_limite=limite,
    )


def test_el_riesgo_planificado_es_desde_el_peor_llenado() -> None:
    """Es lo que el gestor de riesgo creyó arriesgar: acciones x (límite - stop)."""
    modulo = _cargar()

    assert modulo.riesgo_planificado(_op(100.0, 98.0, 50, -100.0)) == pytest.approx(100.0)


def test_perder_exactamente_el_riesgo_es_menos_1_R() -> None:
    modulo = _cargar()

    assert modulo.multiplo_r(_op(100.0, 98.0, 50, -100.0)) == pytest.approx(-1.0)


def test_un_hueco_que_salta_el_stop_pasa_del_umbral() -> None:
    """LA COLUMNA DE HUECOS. Perder 3 veces el riesgo solo pasa saltando el stop."""
    modulo = _cargar()

    r = modulo.multiplo_r(_op(100.0, 98.0, 50, -300.0))

    assert r == pytest.approx(-3.0)
    assert r < -modulo.UMBRAL_HUECO_R


def test_sin_limite_registrado_no_inventa_un_R() -> None:
    """``None`` no es cero: una operación sin límite no entra en la esperanza."""
    modulo = _cargar()
    op = dataclasses.replace(_op(100.0, 98.0, 50, -100.0), precio_limite=None)

    assert modulo.multiplo_r(op) is None


def test_detecta_el_stop_en_el_suelo_desde_el_limite() -> None:
    """La referencia no se guarda, pero se recupera exacta del límite.

    Con margen 0,6% y suelo 1,5%: referencia 100 -> límite 100,6 y stop 98,5.
    """
    modulo = _cargar()
    params = parametros_de_produccion()
    en_suelo = _op(100.0 * (1 + params.margen_entrada_pct), 98.5, 10, -10.0)
    lejos = _op(100.0 * (1 + params.margen_entrada_pct), 95.0, 10, -10.0)

    assert modulo.stop_en_el_suelo(en_suelo, params)
    assert not modulo.stop_en_el_suelo(lejos, params)


def test_el_validado_esta_entre_los_multiplos() -> None:
    """Sin el 2,0 no habría contra qué juzgar el resto."""
    modulo = _cargar()

    assert modulo.VALIDADO in modulo.MULTIPLOS
    assert modulo.VALIDADO == parametros_de_produccion().multiplo_atr_stop


def test_la_cartera_va_por_salida(monkeypatch: pytest.MonkeyPatch) -> None:
    """`soportabilidad.medir` la exige por SALIDA y no reordena; hasta el
    28/10/2026 iba por entrada y los veredictos de M-47 salían de otro orden."""
    modulo = _cargar()
    temprana = SimpleNamespace(fecha_entrada="2020-03-01", fecha_salida="2020-03-05", simbolo="B")
    tardia = SimpleNamespace(fecha_entrada="2020-01-01", fecha_salida="2020-06-01", simbolo="A")
    monkeypatch.setattr(
        modulo, "repetir_senales", lambda **kwargs: SimpleNamespace(operaciones=[tardia, temprana])
    )

    operaciones, _ = modulo._correr({"NVDA": (None, {})}, modulo.VALIDADO)

    assert operaciones == [temprana, tardia]
