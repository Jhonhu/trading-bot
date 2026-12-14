"""Tests que atan la configuración de los estudios a la de producción.

Esta es la prueba que faltaba. ``walkforward_multi.py`` lleva semanas
imprimiendo ``TOTAL producción 3/5 R:B 1.5`` cuando
``config/risk_config.yaml`` dice ``min_risk_reward_ratio: 4.0``, y nada avisaba:
las cifras seguían saliendo, solo que de otra estrategia. Y la primera versión
del sobre de dolor heredó ``riesgo_por_operacion = 0.02`` —el valor anterior al
27/09/2026— e infló los dólares cuatro veces.

Las dos cosas son el mismo defecto: varias copias de lo que gobierna, sin nada
que las ate. Estos tests son esa atadura.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import pytest
import yaml

from src.backtest.estudio import (
    CALENTAMIENTO,
    COMISION_POR_ACCION,
    DISTANCIA_STOP_MAXIMA_PCT,
    DISTANCIA_STOP_MINIMA_PCT,
    MULTIPLO_ATR_STOP,
    PATRIMONIO_INICIAL,
    PERIODO_ATR,
    RATIO,
    RIESGO_POR_OPERACION,
    SIN_TOPE_DE_PLAZO,
    caida_maxima_pct,
    correr_cartera,
    parametros_de_produccion,
)
from src.backtest.replay import MotivoSalida, Operacion

RUTA_CONFIG = Path(__file__).resolve().parent.parent / "config" / "risk_config.yaml"


@pytest.fixture(scope="module")
def riesgo() -> Dict[str, Any]:
    """Carga ``config/risk_config.yaml``, que es lo que gobierna."""
    return yaml.safe_load(RUTA_CONFIG.read_text(encoding="utf-8"))


def _operacion(fecha_salida: str, pnl: float) -> Operacion:
    """Operación cerrada con el resultado y la fecha que importan."""
    return Operacion(
        simbolo="TEST",
        fecha_entrada="2018-01-01",
        precio_entrada=100.0,
        stop=98.0,
        target=108.0,
        fecha_salida=fecha_salida,
        precio_salida=99.0,
        motivo_salida=MotivoSalida.STOP,
        acciones=10,
        confluencia=3,
        comisiones=1.0,
        pnl=pnl,
    )


class TestLasConstantesCoincidenConProduccion:
    """Si producción cambia y esto no, los estudios miden otra estrategia."""

    def test_el_ratio_coincide(self, riesgo: Dict[str, Any]) -> None:
        """El caso real: walkforward_multi.py sigue diciendo 1.5."""
        assert RATIO == riesgo["stop_and_target"]["min_risk_reward_ratio"]

    def test_el_riesgo_por_operacion_coincide(self, riesgo: Dict[str, Any]) -> None:
        """El caso real: el sobre de dolor heredó 0.02 e infló los dólares 4x."""
        assert RIESGO_POR_OPERACION == riesgo["capital"]["risk_per_trade"]

    def test_el_multiplo_del_atr_coincide(self, riesgo: Dict[str, Any]) -> None:
        """Gobierna la distancia del stop, y con ella el tamaño de la posición."""
        assert MULTIPLO_ATR_STOP == riesgo["stop_and_target"]["atr_stop_multiple"]

    def test_los_limites_del_stop_coinciden(self, riesgo: Dict[str, Any]) -> None:
        """Son el suelo y el techo que recortan la distancia del ATR."""
        seccion = riesgo["stop_and_target"]
        assert DISTANCIA_STOP_MINIMA_PCT == seccion["min_stop_distance_pct"]
        assert DISTANCIA_STOP_MAXIMA_PCT == seccion["max_stop_distance_pct"]

    def test_el_periodo_del_atr_coincide(self, riesgo: Dict[str, Any]) -> None:
        """Un ATR de otra ventana da otra distancia y otro tamaño."""
        assert PERIODO_ATR == riesgo["stop_and_target"]["atr_period"]


class TestParametrosDeProduccion:
    """La fábrica no debe heredar ningún defecto de ParametrosReplay."""

    def test_declara_todos_los_valores_que_gobiernan(self) -> None:
        """Heredar un defecto es exactamente lo que hizo falsa una medición."""
        params = parametros_de_produccion()

        assert params.ratio_riesgo_beneficio == RATIO
        assert params.riesgo_por_operacion == RIESGO_POR_OPERACION
        assert params.multiplo_atr_stop == MULTIPLO_ATR_STOP
        assert params.periodo_atr == PERIODO_ATR
        assert params.comision_por_accion == COMISION_POR_ACCION
        assert params.patrimonio_inicial == PATRIMONIO_INICIAL

    def test_no_hereda_el_tope_de_plazo_de_sesenta_velas(self) -> None:
        """Con ratio 4:1 el p90 de sostenimiento es 122 dias.

        Un tope de 60 cerraria por tiempo justo a los ganadores que pagan la
        estrategia, y el bot real no tiene tope.
        """
        assert parametros_de_produccion().maximo_velas_en_posicion == (
            SIN_TOPE_DE_PLAZO
        )
        assert SIN_TOPE_DE_PLAZO > 60

    def test_sin_anadidos_no_filtra_ni_enfria(self) -> None:
        """El caso base tiene que reproducir los estudios ya publicados."""
        params = parametros_de_produccion()

        assert params.fechas_permitidas is None
        assert params.enfriamiento_tras_stop == 0

    def test_pasa_los_anadidos_que_se_estan_midiendo(self) -> None:
        """Régimen y enfriamiento son los dos que hay sobre la mesa."""
        params = parametros_de_produccion(
            fechas_permitidas=frozenset({"2018-02-05"}),
            enfriamiento_tras_stop=21,
        )

        assert params.fechas_permitidas == frozenset({"2018-02-05"})
        assert params.enfriamiento_tras_stop == 21


class TestCaidaMaxima:
    """El denominador, que ya produjo un 121,3% imposible una vez."""

    def test_se_mide_sobre_la_equidad_y_no_sobre_el_acumulado(self) -> None:
        """Dividir por el pico del P&L da porcentajes por encima del 100%.

        Aqui el pico del acumulado es 1.000 y la caida 2.000: sobre el
        acumulado serian el 200%, un imposible. Sobre la equidad son 2.000
        contra un pico de 1.001.000, o sea el 0,2%.
        """
        operaciones = [
            _operacion("2018-01-01", +1_000.0),
            _operacion("2018-01-02", -2_000.0),
        ]

        caida = caida_maxima_pct(operaciones)

        assert caida == pytest.approx(2_000.0 / 1_001_000.0)
        assert caida < 1.0

    def test_sin_operaciones_la_caida_es_cero(self) -> None:
        """No operar no es perder."""
        assert caida_maxima_pct([]) == 0.0

    def test_una_curva_que_solo_sube_no_tiene_caida(self) -> None:
        """Definición: la caída se mide contra el pico anterior."""
        operaciones = [
            _operacion("2018-01-01", +100.0),
            _operacion("2018-01-02", +100.0),
        ]

        assert caida_maxima_pct(operaciones) == 0.0

    def test_toma_la_peor_y_no_la_ultima(self) -> None:
        """Una recuperación posterior no borra el dolor que ya ocurrió."""
        operaciones = [
            _operacion("2018-01-01", -100_000.0),
            _operacion("2018-01-02", +200_000.0),
            _operacion("2018-01-03", -1_000.0),
        ]

        assert caida_maxima_pct(operaciones) == pytest.approx(0.1)


class TestCorrerCartera:
    """El orden y los contadores, que son decisiones de medición."""

    def _datos(self) -> Dict[str, Any]:
        """Dos símbolos planos con una señal cada uno, en fechas distintas."""
        datos: Dict[str, Any] = {}
        for simbolo, indice_senal in (("AAA", 5), ("BBB", 8)):
            fechas = pd.bdate_range("2026-01-05", periods=80)
            filas: List[Dict[str, Any]] = [
                {
                    "date": fecha.strftime("%Y-%m-%d"),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.0,
                    "volume": 1_000_000.0,
                }
                for fecha in fechas
            ]
            barras = pd.DataFrame(filas)
            barras.loc[CALENTAMIENTO + indice_senal + 1, "low"] = 90.0
            confluencias = {CALENTAMIENTO + indice_senal: 4}
            datos[simbolo] = (barras, confluencias)
        return datos

    def test_ordena_por_fecha_de_salida(self) -> None:
        """Una pérdida se siente cuando se materializa, no cuando se abrió.

        Es el criterio del sobre de dolor; cambiarlo haria las cifras
        incomparables con las ya publicadas.
        """
        operaciones, _ = correr_cartera(self._datos(), parametros_de_produccion())

        fechas = [operacion.fecha_salida for operacion in operaciones]
        assert fechas == sorted(fechas)

    def test_devuelve_los_contadores_separados_por_causa(self) -> None:
        """Régimen, enfriamiento y posición abierta tienen remedios distintos."""
        _, omitidas = correr_cartera(self._datos(), parametros_de_produccion())

        assert set(omitidas) == {"regimen", "enfriamiento", "posicion_abierta"}


class TestBarridoDeParametros:
    """Barrer umbral y ratio no puede arrastrar el resto a los defectos."""

    def test_el_barrido_conserva_riesgo_y_ausencia_de_tope(self) -> None:
        """EL DEFECTO DE walkforward_multi.py, arreglado el 07/10/2026.

        Su rejilla construia ParametrosReplay a mano y heredaba riesgo 0,02 y
        tope de 60 velas, mientras risk_config.yaml citaba esa tabla diciendo
        "sin tope de plazo". Lo delato un conteo: con R:B 1.5 el numero de
        operaciones coincidia con lo citado y con R:B 4.0 no, porque el tope
        solo muerde cuando la operacion dura -p90 de 122 dias con ratio 4:1-.
        """
        barrido = parametros_de_produccion(
            confluencia_minima=4, ratio_riesgo_beneficio=6.0
        )

        assert barrido.confluencia_minima == 4
        assert barrido.ratio_riesgo_beneficio == 6.0
        assert barrido.riesgo_por_operacion == RIESGO_POR_OPERACION
        assert barrido.maximo_velas_en_posicion == SIN_TOPE_DE_PLAZO
        assert barrido.multiplo_atr_stop == MULTIPLO_ATR_STOP
        assert barrido.periodo_atr == PERIODO_ATR

    def test_sin_barrido_devuelve_produccion(self) -> None:
        """``None`` no es un valor a barrer: es "deja el de produccion"."""
        base = parametros_de_produccion(
            confluencia_minima=None, ratio_riesgo_beneficio=None
        )

        assert base.confluencia_minima == 3
        assert base.ratio_riesgo_beneficio == RATIO
