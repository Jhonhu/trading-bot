# -*- coding: utf-8 -*-
"""La regla "no sostener a través de un reporte", en `replay.py`.

El escenario de todas las pruebas: velas planas en 100, una señal en la vela
20 (entrada en la 21) y un reporte cuya sesión de reacción es la 25, que ABRE
en 90 —un hueco que salta el stop—. Sosteniendo, la operación muere en 90 por
STOP; con la regla, se vende a 100 al cierre de la víspera (vela 24).
"""

from __future__ import annotations

from typing import Dict, Optional

import pandas as pd
import pytest

from src.backtest.replay import (
    MotivoSalida,
    ParametrosReplay,
    repetir_senales,
    resolver_salida,
)

SESIONES = [str(d.date()) for d in pd.bdate_range("2026-01-05", periods=40)]
REACCION = SESIONES[25]


def _velas(**cambios: Dict[str, float]) -> pd.DataFrame:
    filas = [
        {"date": f, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1e6}
        for f in SESIONES
    ]
    filas[25].update(open=90.0, low=89.0, close=91.0)  # el hueco del reporte
    for indice, valores in cambios.items():
        filas[int(indice[1:])].update(valores)
    return pd.DataFrame(filas)


class _Analizador:
    def __init__(self, *senales: int) -> None:
        self.senales = set(senales)

    def indicadores_alcistas(self, marco: pd.DataFrame) -> Optional[int]:
        return 5 if len(marco) - 1 in self.senales else 0


def _params(sesiones: Optional[Dict[str, frozenset]]) -> ParametrosReplay:
    return ParametrosReplay(
        confluencia_minima=3,
        ratio_riesgo_beneficio=4.0,
        maximo_velas_en_posicion=100_000,
        sesiones_de_reaccion=sesiones,
    )


def _correr(sesiones: Optional[Dict[str, frozenset]], velas: pd.DataFrame = None, *senales: int):
    return repetir_senales(
        "MSFT",
        _velas() if velas is None else velas,
        _Analizador(*(senales or (20,))),
        _params(sesiones),
        desde_indice=15,
    )


class TestSostenerEsElDefecto:
    def test_sin_reportes_el_hueco_salta_el_stop(self) -> None:
        operacion = _correr(None).operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.STOP
        assert operacion.fecha_salida == REACCION
        assert operacion.precio_salida == pytest.approx(90.0)

    def test_none_y_vacio_dan_lo_mismo(self) -> None:
        assert _correr(None).operaciones == _correr({}).operaciones


class TestSalirAntesDelReporte:
    def test_vende_al_cierre_de_la_vispera(self) -> None:
        operacion = _correr({"MSFT": frozenset({REACCION})}).operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.REPORTE
        assert operacion.fecha_salida == SESIONES[24]
        assert operacion.precio_salida == pytest.approx(100.0)

    def test_si_la_vispera_toca_el_stop_sale_por_stop(self) -> None:
        """La posición sigue protegida durante la víspera."""
        velas = _velas(v24={"low": 90.0})
        operacion = _correr({"MSFT": frozenset({REACCION})}, velas).operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.STOP
        assert operacion.fecha_salida == SESIONES[24]

    def test_los_reportes_de_otro_simbolo_no_cuentan(self) -> None:
        operacion = _correr({"KO": frozenset({REACCION})}).operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.STOP

    def test_no_abre_si_la_entrada_es_la_vispera(self) -> None:
        """Señal en la 23, entrada en la 24, reporte en la 25: entraría y
        saldría el mismo día."""
        resultado = _correr({"MSFT": frozenset({REACCION})}, None, 23)
        assert resultado.operaciones == []
        assert resultado.senales_omitidas_por_reporte == 1

    def test_tras_salir_el_simbolo_queda_libre(self) -> None:
        """Una señal posterior entra: el símbolo no queda ocupado por la
        operación que se vendió antes del reporte."""
        velas = _velas(v35={"high": 200.0})
        resultado = _correr({"MSFT": frozenset({REACCION})}, velas, 20, 30)
        assert [op.motivo_salida for op in resultado.operaciones] == [
            MotivoSalida.REPORTE,
            MotivoSalida.TARGET,
        ]


class TestSinReentrada:
    """M-54 no separaba cuánto cuesta la salida y cuánto las reentradas (+48%
    de operaciones). La variante C vende igual antes del reporte, pero el
    símbolo sigue OCUPADO hasta donde habría salido sosteniendo: mismas
    entradas que A, solo cambia la salida.

    Escenario propio: sin hueco en la 25 (sosteniendo, la operación sobrevive
    al reporte) y un target en la 35. La señal de la 28 cae entre la venta por
    reporte (24) y la salida sostenida (35).
    """

    @staticmethod
    def _correr(reentrada: bool, *senales: int, velas: pd.DataFrame = None):
        velas = _velas(v25={"open": 100.0, "low": 99.0, "close": 100.0},
                       v35={"high": 200.0}) if velas is None else velas
        params = ParametrosReplay(
            confluencia_minima=3,
            ratio_riesgo_beneficio=4.0,
            maximo_velas_en_posicion=100_000,
            sesiones_de_reaccion={"MSFT": frozenset({REACCION})},
            reentrada_tras_reporte=reentrada,
        )
        return repetir_senales("MSFT", velas, _Analizador(*senales), params, desde_indice=15)

    def test_con_reentrada_la_senal_intermedia_entra(self) -> None:
        """B, el defecto: vender libera el símbolo."""
        resultado = self._correr(True, 20, 28)

        assert [op.motivo_salida for op in resultado.operaciones] == [
            MotivoSalida.REPORTE, MotivoSalida.TARGET,
        ]

    def test_sin_reentrada_la_senal_intermedia_no_entra(self) -> None:
        resultado = self._correr(False, 20, 28)

        assert [op.motivo_salida for op in resultado.operaciones] == [MotivoSalida.REPORTE]
        assert resultado.senales_omitidas_por_posicion_abierta == 1

    def test_sin_reentrada_el_simbolo_se_libera_tras_la_salida_sostenida(self) -> None:
        """Sosteniendo, el target salta en la 35: la señal de la 36 sí entra.

        La segunda necesita su propio target (la 39): una operación que sigue
        abierta al final no se cuenta.
        """
        velas = _velas(v25={"open": 100.0, "low": 99.0, "close": 100.0},
                       v35={"high": 200.0}, v39={"high": 200.0})

        resultado = self._correr(False, 20, 36, velas=velas)

        assert [op.motivo_salida for op in resultado.operaciones] == [
            MotivoSalida.REPORTE, MotivoSalida.TARGET,
        ]
        assert resultado.operaciones[1].fecha_entrada == SESIONES[37]

    def test_si_sosteniendo_seguiria_abierta_queda_ocupado_hasta_el_final(self) -> None:
        velas = _velas(v25={"open": 100.0, "low": 99.0, "close": 100.0})

        resultado = self._correr(False, 20, 30, 38, velas=velas)

        assert [op.motivo_salida for op in resultado.operaciones] == [MotivoSalida.REPORTE]
        # Lo que distingue "ocupado" de "libre": aquí una operación sin salida
        # tampoco se cuenta, así que solo el conteo de omitidas lo ve.
        assert resultado.senales_omitidas_por_posicion_abierta == 2

    def test_sin_reportes_no_cambia_nada(self) -> None:
        """La variante solo muerde tras una salida POR REPORTE."""
        sin = ParametrosReplay(confluencia_minima=3, ratio_riesgo_beneficio=4.0,
                               maximo_velas_en_posicion=100_000, reentrada_tras_reporte=False)
        con = ParametrosReplay(confluencia_minima=3, ratio_riesgo_beneficio=4.0,
                               maximo_velas_en_posicion=100_000)
        velas = _velas(v35={"high": 200.0})

        assert (repetir_senales("MSFT", velas, _Analizador(20, 30), sin, desde_indice=15).operaciones
                == repetir_senales("MSFT", velas, _Analizador(20, 30), con, desde_indice=15).operaciones)


def test_resolver_salida_sin_reacciones_no_cambia() -> None:
    velas = _velas()
    assert resolver_salida(velas, 21, 96.0, 120.0, 1000) == (25, 90.0, MotivoSalida.STOP)
    assert resolver_salida(velas, 21, 96.0, 120.0, 1000, frozenset({25})) == (
        24,
        100.0,
        MotivoSalida.REPORTE,
    )
