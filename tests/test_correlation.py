"""Tests del análisis de correlación entre símbolos.

NVDA y TTWO parecen apuestas distintas —semiconductores y videojuegos— pero
ambos responden al mismo apetito de riesgo por tecnología. Cuando su
correlación es alta, tener posición abierta en los dos no diversifica: duplica
la misma apuesta con dos nombres.

El sistema no bloquea por correlación (sería demasiado rígido con solo dos
símbolos), pero sí reduce el tamaño de la segunda posición.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from src.analysis.correlation import CorrelationAnalyzer


def serie_precios(retornos: np.ndarray, inicio: float = 100.0) -> pd.DataFrame:
    """Convierte una serie de retornos en un DataFrame de precios.

    Args:
        retornos: Retornos diarios.
        inicio: Precio inicial.

    Returns:
        DataFrame con columna ``close``.
    """
    precios = inicio * np.cumprod(1 + retornos)
    return pd.DataFrame({"close": precios})


@pytest.fixture
def analizador(config: Any) -> CorrelationAnalyzer:
    """Analizador con la configuración real del proyecto."""
    return CorrelationAnalyzer(config.risk.get("correlation", {}))


# ===========================================================================
# Cálculo
# ===========================================================================
class TestCalculoDeCorrelacion:
    """Correlación de Pearson sobre retornos diarios, no sobre precios."""

    def test_series_identicas_dan_correlacion_uno(
        self, analizador: CorrelationAnalyzer
    ) -> None:
        """Dos series con los mismos retornos están perfectamente correlacionadas."""
        aleatorio = np.random.RandomState(1)
        retornos = aleatorio.normal(0, 0.02, 80)
        historicos = {
            "NVDA": serie_precios(retornos),
            "TTWO": serie_precios(retornos, inicio=200.0),
        }

        resultado = analizador.calcular("NVDA", historicos, [])

        assert resultado.correlacion_maxima == pytest.approx(1.0, abs=0.01)

    def test_usa_retornos_y_no_precios(self, analizador: CorrelationAnalyzer) -> None:
        """Precios muy distintos con el mismo movimiento siguen correlacionados.

        Es la razón de usar retornos: NVDA a $120 y TTWO a $200 pueden moverse
        exactamente igual, y eso es lo que importa para el riesgo.
        """
        aleatorio = np.random.RandomState(2)
        retornos = aleatorio.normal(0, 0.015, 80)
        historicos = {
            "NVDA": serie_precios(retornos, inicio=15.0),
            "TTWO": serie_precios(retornos, inicio=2_000.0),
        }

        assert analizador.calcular("NVDA", historicos, []).correlacion_maxima > 0.95

    def test_series_opuestas_dan_correlacion_negativa(
        self, analizador: CorrelationAnalyzer
    ) -> None:
        """Movimientos inversos producen correlación negativa."""
        aleatorio = np.random.RandomState(3)
        retornos = aleatorio.normal(0, 0.02, 80)
        historicos = {
            "NVDA": serie_precios(retornos),
            "TTWO": serie_precios(-retornos),
        }

        assert analizador.calcular("NVDA", historicos, []).correlacion_maxima < -0.9

    def test_sin_datos_suficientes_devuelve_neutro(
        self, analizador: CorrelationAnalyzer
    ) -> None:
        """Con menos de 20 observaciones no se calcula nada."""
        historicos = {"NVDA": pd.DataFrame({"close": [100.0] * 5})}

        resultado = analizador.calcular("NVDA", historicos, [])

        assert resultado.factor_reduccion_tamano == 1.0
        assert not resultado.correlacion_alta_con_posicion_abierta

    def test_un_solo_simbolo_no_tiene_con_que_comparar(
        self, analizador: CorrelationAnalyzer
    ) -> None:
        """Sin otros símbolos, no hay correlación que medir."""
        aleatorio = np.random.RandomState(4)
        historicos = {"NVDA": serie_precios(aleatorio.normal(0, 0.02, 80))}

        assert analizador.calcular("NVDA", historicos, []).correlaciones == {}


# ===========================================================================
# Efecto sobre el tamaño de posición
# ===========================================================================
class TestReduccionDeTamano:
    """La correlación alta con una posición abierta reduce el tamaño."""

    def test_reduce_si_hay_posicion_en_el_simbolo_correlacionado(
        self, analizador: CorrelationAnalyzer
    ) -> None:
        """Correlación alta + posición abierta = tamaño reducido al 50%."""
        aleatorio = np.random.RandomState(5)
        retornos = aleatorio.normal(0, 0.02, 80)
        historicos = {
            "NVDA": serie_precios(retornos),
            "TTWO": serie_precios(retornos * 0.98),
        }

        resultado = analizador.calcular("NVDA", historicos, ["TTWO"])

        assert resultado.correlacion_alta_con_posicion_abierta
        assert resultado.factor_reduccion_tamano == 0.5
        assert "no diversifica" in resultado.explicacion

    def test_no_reduce_si_no_hay_posicion_abierta(
        self, analizador: CorrelationAnalyzer
    ) -> None:
        """Sin posición en el otro símbolo, la correlación no importa todavía."""
        aleatorio = np.random.RandomState(6)
        retornos = aleatorio.normal(0, 0.02, 80)
        historicos = {
            "NVDA": serie_precios(retornos),
            "TTWO": serie_precios(retornos),
        }

        resultado = analizador.calcular("NVDA", historicos, [])

        assert not resultado.correlacion_alta_con_posicion_abierta
        assert resultado.factor_reduccion_tamano == 1.0

    def test_no_reduce_con_correlacion_baja(
        self, analizador: CorrelationAnalyzer
    ) -> None:
        """Con series independientes, tener ambas sí diversifica."""
        aleatorio = np.random.RandomState(7)
        historicos = {
            "NVDA": serie_precios(aleatorio.normal(0, 0.02, 200)),
            "TTWO": serie_precios(aleatorio.normal(0, 0.02, 200)),
        }

        resultado = analizador.calcular("NVDA", historicos, ["TTWO"])

        assert abs(resultado.correlacion_maxima) < 0.7
        assert resultado.factor_reduccion_tamano == 1.0

    def test_serializacion_para_el_prompt(self, analizador: CorrelationAnalyzer) -> None:
        """El detalle que viaja a Claude trae lo justo."""
        aleatorio = np.random.RandomState(8)
        retornos = aleatorio.normal(0, 0.02, 80)
        historicos = {"NVDA": serie_precios(retornos), "TTWO": serie_precios(retornos)}

        detalle = analizador.calcular("NVDA", historicos, ["TTWO"]).como_detalle()

        assert "correlacion_maxima" in detalle
        assert "factor_reduccion_tamano" in detalle
        assert "explicacion" in detalle
