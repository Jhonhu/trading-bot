# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_potencia_libro_sombra.py` sin datos de mercado.

Lo crítico es que la ventana cuente SOLO lo que el libro vería: operaciones que
entraron dentro y ya cerraron. Si contara también las que cierran después, la
potencia saldría inflada justo por las ganadoras lentas, que es el sesgo que
la barra de 122 sesiones existe para controlar.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from src.backtest.replay import MotivoSalida, Operacion

RUTA = Path(__file__).resolve().parent.parent / "scripts" / "medir_potencia_libro_sombra.py"


def _cargar() -> Any:
    especificacion = importlib.util.spec_from_file_location("potencia_libro", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["potencia_libro"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


M = _cargar()


def _op(entrada: str, salida: str, precio_salida: float, limite: float = 101.0) -> Operacion:
    return Operacion(
        simbolo="MSFT", fecha_entrada=entrada, precio_entrada=100.0, stop=95.0, target=120.0,
        fecha_salida=salida, precio_salida=precio_salida, motivo_salida=MotivoSalida.STOP,
        acciones=10, confluencia=4, comisiones=0.0, pnl=0.0, precio_limite=limite,
    )


def test_r_bruto_sobre_el_llenado_no_sobre_el_limite() -> None:
    """Como `OperacionSombra.riesgo_asumido`: (llenado - stop)."""
    assert M.r_bruto(_op("2020-01-02", "2020-01-10", 90.0)) == pytest.approx(-2.0)
    assert M.r_bruto(_op("2020-01-02", "2020-01-10", 120.0)) == pytest.approx(4.0)


def test_el_gemelo_es_bruto_y_con_el_plazo_del_libro() -> None:
    params = M.parametros_gemelo()
    assert params.deslizamiento_salida_pct == 0.0
    assert params.comision_por_accion == 0.0
    assert params.deslizamiento_pct == 0.0
    assert params.maximo_velas_en_posicion == 250
    assert params.modelo_de_llenado is True
    assert params.margen_entrada_pct == pytest.approx(0.006)


def test_el_libro_vigila_los_16_declarados() -> None:
    assert len(M.simbolos_declarados()) == 16


class TestLoQueVeriaElLibro:
    def test_cuenta_las_que_entraron_y_cerraron_dentro(self) -> None:
        ops = [_op("2020-02-03", "2020-02-20", 120.0)]
        assert M.lo_que_veria_el_libro(ops, "2020-02-01", "2020-03-01") == [pytest.approx(4.0)]

    def test_no_cuenta_la_que_sigue_abierta_al_final(self) -> None:
        """La ganadora lenta: entró dentro y cierra después."""
        ops = [_op("2020-02-03", "2020-05-20", 120.0)]
        assert M.lo_que_veria_el_libro(ops, "2020-02-01", "2020-03-01") == []

    def test_no_cuenta_la_que_entro_antes(self) -> None:
        ops = [_op("2020-01-15", "2020-02-10", 90.0)]
        assert M.lo_que_veria_el_libro(ops, "2020-02-01", "2020-03-01") == []

    def test_los_bordes_cuentan(self) -> None:
        ops = [_op("2020-02-01", "2020-03-01", 90.0)]
        assert len(M.lo_que_veria_el_libro(ops, "2020-02-01", "2020-03-01")) == 1


def test_ventanas_de_largo_fijo_cada_paso() -> None:
    sesiones = [f"d{i:03d}" for i in range(10)]
    assert M.ventanas(sesiones, 4, 3) == [("d000", "d003"), ("d003", "d006"), ("d006", "d009")]


def test_estadistico_t() -> None:
    assert M.estadistico_t([1.0]) is None
    assert M.estadistico_t([1.0, 1.0]) is None
    assert M.estadistico_t([1.0, 3.0]) == pytest.approx(2.0)  # media 2, desv 1.414, n 2


def test_n_para_potencia_80() -> None:
    """(1,645 + 0,8416) x 2,2 / 0,35 al cuadrado = 245."""
    assert M.n_para_potencia_80(0.35, 2.2) == 245
    assert M.n_para_potencia_80(-0.1, 2.2) is None


def test_resumir_potencia_es_la_fraccion_significativa() -> None:
    sesiones = [f"2020-01-{d:02d}" for d in range(1, 31)]
    # Ventana 1 (01-10): tres ganadoras claras -> significativa. Ventana 2: nada.
    ops = [_op("2020-01-02", "2020-01-05", 120.0), _op("2020-01-03", "2020-01-06", 119.0),
           _op("2020-01-04", "2020-01-07", 121.0)]
    r = M.resumir(ops, sesiones, largo=10)
    assert r["ventanas"] == 1
    assert r["potencia"] == 1.0


def test_media_positiva_no_es_ventaja_demostrada() -> None:
    """+4R, -1R, -1R: media +0,67R pero t = 0,4. Es lo que se espera ver en
    marzo con pocas cerradas, y no demuestra nada."""
    sesiones = [f"2020-01-{d:02d}" for d in range(1, 31)]
    ops = [_op("2020-01-02", "2020-01-05", 120.0), _op("2020-01-03", "2020-01-06", 95.0),
           _op("2020-01-04", "2020-01-07", 95.0)]
    r = M.resumir(ops, sesiones, largo=10)
    assert r["positiva"] == 1.0
    assert r["potencia"] == 0.0
