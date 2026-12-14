"""Tests de los indicadores técnicos.

Se comprueba la aritmética contra casos con resultado conocido. Los
indicadores se implementaron a mano (en vez de usar TA-Lib) precisamente para
poder verificarlos así: si un número sale raro, la fórmula está a la vista.

También se comprueba el comportamiento defensivo: con datos insuficientes NO
se devuelve un análisis parcial. Una confluencia calculada sobre indicadores
incompletos daría una señal falsa, que es peor que no dar señal.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from src.analysis.technical import (
    Señal,
    TechnicalAnalyzer,
    calcular_atr,
    calcular_bollinger,
    calcular_ema,
    calcular_macd,
    calcular_rsi,
    calcular_sma,
)


def marco(cierres: list, volumenes: list | None = None) -> pd.DataFrame:
    """Construye un DataFrame de velas a partir de una lista de cierres.

    Args:
        cierres: Precios de cierre.
        volumenes: Volúmenes. Por defecto, constantes.

    Returns:
        DataFrame con las columnas que espera el analizador.
    """
    serie = np.array(cierres, dtype=float)
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=len(serie), freq="D"),
            "open": serie - 0.5,
            "high": serie + 1.0,
            "low": serie - 1.0,
            "close": serie,
            "volume": np.array(volumenes if volumenes else [1_000_000.0] * len(serie)),
        }
    )


# ===========================================================================
# Fórmulas básicas
# ===========================================================================
class TestFormulas:
    """Comprobaciones aritméticas de cada indicador."""

    def test_sma(self) -> None:
        """La media móvil simple es el promedio de la ventana."""
        serie = pd.Series([10.0, 20.0, 30.0, 40.0, 50.0])
        resultado = calcular_sma(serie, 3)

        assert pd.isna(resultado.iloc[0])
        assert resultado.iloc[2] == pytest.approx(20.0)
        assert resultado.iloc[4] == pytest.approx(40.0)

    def test_ema_reacciona_mas_rapido_que_la_sma(self) -> None:
        """Ante un salto de precio, la EMA se mueve más que la SMA."""
        serie = pd.Series([10.0] * 20 + [30.0])
        ema = calcular_ema(serie, 10).iloc[-1]
        sma = calcular_sma(serie, 10).iloc[-1]

        assert ema > sma

    def test_rsi_en_subida_continua_es_alto(self) -> None:
        """Sin bajadas, el RSI tiende a 100."""
        serie = pd.Series(np.linspace(100, 140, 40))
        assert calcular_rsi(serie, 14).iloc[-1] > 90

    def test_rsi_en_bajada_continua_es_bajo(self) -> None:
        """Sin subidas, el RSI tiende a 0."""
        serie = pd.Series(np.linspace(140, 100, 40))
        assert calcular_rsi(serie, 14).iloc[-1] < 10

    def test_rsi_se_mantiene_en_rango(self) -> None:
        """El RSI nunca sale de 0-100, ni con datos raros."""
        serie = pd.Series(np.random.RandomState(42).uniform(90, 110, 100))
        rsi = calcular_rsi(serie, 14).dropna()

        assert rsi.min() >= 0
        assert rsi.max() <= 100

    def test_macd_positivo_en_tendencia_alcista(self) -> None:
        """En tendencia alcista, la EMA rápida supera a la lenta."""
        serie = pd.Series(np.linspace(100, 150, 80))
        resultado = calcular_macd(serie)

        assert resultado["macd"].iloc[-1] > 0

    def test_bandas_de_bollinger_contienen_el_precio(self) -> None:
        """La banda superior está por encima de la media y la inferior por debajo."""
        serie = pd.Series(np.random.RandomState(7).normal(120, 3, 60))
        bandas = calcular_bollinger(serie, 20, 2.0)

        assert bandas["superior"].iloc[-1] > bandas["media"].iloc[-1]
        assert bandas["media"].iloc[-1] > bandas["inferior"].iloc[-1]

    def test_atr_es_positivo(self) -> None:
        """El rango verdadero promedio nunca es negativo."""
        datos = marco(list(np.linspace(100, 130, 60)))
        atr = calcular_atr(datos, 14).dropna()

        assert (atr > 0).all()


# ===========================================================================
# Análisis compuesto
# ===========================================================================
class TestAnalizador:
    """El analizador combina los cinco indicadores y evalúa la confluencia."""

    def _analizador(self, config: Any) -> TechnicalAnalyzer:
        """Construye el analizador con la configuración real de NVDA."""
        return TechnicalAnalyzer(config.symbol_config("NVDA"))

    def test_rechaza_historico_insuficiente(self, config: Any) -> None:
        """Con pocas velas NO se devuelve un análisis parcial.

        Devolver una confluencia calculada sobre indicadores incompletos daría
        una señal falsa sobre la que se podría llegar a operar.
        """
        analizador = self._analizador(config)

        assert analizador.analizar("NVDA", marco([100.0] * 20)) is None

    def test_rechaza_columnas_faltantes(self, config: Any) -> None:
        """Sin las columnas necesarias no se analiza nada."""
        analizador = self._analizador(config)
        incompleto = pd.DataFrame({"close": [100.0] * 100})

        assert analizador.analizar("NVDA", incompleto) is None

    def test_rechaza_marco_vacio(self, config: Any) -> None:
        """Un DataFrame vacío no produce análisis."""
        assert self._analizador(config).analizar("NVDA", pd.DataFrame()) is None

    def test_devuelve_las_cinco_lecturas(self, config: Any) -> None:
        """Siempre se evalúan los cinco indicadores del sistema."""
        datos = marco(list(np.linspace(100, 130, 120)))

        resultado = self._analizador(config).analizar("NVDA", datos)

        assert resultado is not None
        assert len(resultado.lecturas) == 5
        assert {l.nombre for l in resultado.lecturas} == {
            "rsi",
            "medias_moviles",
            "macd",
            "bollinger",
            "volumen",
        }

    def test_tendencia_alcista_produce_medias_alcistas(self, config: Any) -> None:
        """Con precio sobre SMA20 sobre SMA50, el indicador de medias es alcista."""
        datos = marco(list(np.linspace(100, 140, 120)))

        resultado = self._analizador(config).analizar("NVDA", datos)
        medias = next(l for l in resultado.lecturas if l.nombre == "medias_moviles")

        assert medias.señal == Señal.ALCISTA.value

    def test_tendencia_bajista_produce_medias_bajistas(self, config: Any) -> None:
        """Con precio bajo ambas medias, el indicador es bajista."""
        datos = marco(list(np.linspace(140, 100, 120)))

        resultado = self._analizador(config).analizar("NVDA", datos)
        medias = next(l for l in resultado.lecturas if l.nombre == "medias_moviles")

        assert medias.señal == Señal.BAJISTA.value

    def test_confluencia_exige_el_minimo_configurado(self, config: Any) -> None:
        """La confluencia se marca solo al alcanzar el umbral de 3 de 5."""
        datos = marco(list(np.linspace(140, 100, 120)))

        resultado = self._analizador(config).analizar("NVDA", datos)

        assert not resultado.confluencia_suficiente
        assert resultado.indicadores_alcistas < 3

    def test_el_cambio_porcentual_se_calcula_bien(self, config: Any) -> None:
        """El cambio se mide contra el cierre de la vela anterior."""
        cierres = list(np.linspace(100, 118, 119)) + [121.0]
        datos = marco(cierres)

        resultado = self._analizador(config).analizar("NVDA", datos)

        esperado = (121.0 - cierres[-2]) / cierres[-2] * 100
        assert resultado.cambio_pct == pytest.approx(esperado, abs=0.01)

    def test_volumen_alto_con_precio_al_alza_es_alcista(self, config: Any) -> None:
        """Un movimiento con volumen es convicción; sin volumen, se agota."""
        cierres = list(np.linspace(100, 130, 119)) + [133.0]
        volumenes = [1_000_000.0] * 119 + [5_000_000.0]
        datos = marco(cierres, volumenes)

        resultado = self._analizador(config).analizar("NVDA", datos)
        volumen = next(l for l in resultado.lecturas if l.nombre == "volumen")

        assert volumen.señal == Señal.ALCISTA.value

    def test_serializacion_compacta(self, config: Any) -> None:
        """El detalle que se manda a Claude es compacto y completo."""
        datos = marco(list(np.linspace(100, 130, 120)))

        detalle = self._analizador(config).analizar("NVDA", datos).como_detalle()

        assert detalle["simbolo"] == "NVDA"
        assert "indicadores" in detalle
        assert len(detalle["indicadores"]) == 5
        assert "confluencia_ok" in detalle
