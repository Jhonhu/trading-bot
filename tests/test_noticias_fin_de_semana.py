"""El aviso de noticias del fin de semana dice lo que de verdad pasa.

Hasta el 25/10/2026 prometía que "el contexto se incluirá en el análisis del
lunes", y nada lo guardaba: `_noticias_fin_de_semana` descartaba la decisión.
El lunes las noticias se vuelven a pedir con `lookback_hours`, así que el aviso
tiene que nombrar esa ventana —leída de la configuración, no escrita a mano—.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, List, Tuple

import pytest

from src.analysis.signal_filter import SignalFilter
from src.main import TradingBot


def _bot(config: Any, criticas: List[str], lookback: int = 48) -> Tuple[Any, list]:
    enviados: list = []
    bot = TradingBot.__new__(TradingBot)
    bot.config = SimpleNamespace(
        news_source={"weekend_passive_logging": True, "lookback_hours": lookback},
        simbolos_habilitados=lambda: ["MSFT"],
    )
    resumen = SimpleNamespace(criticas=[SimpleNamespace(titular=t) for t in criticas])
    bot.news = SimpleNamespace(registro_pasivo_fin_de_semana=lambda simbolos: {"MSFT": resumen})
    bot.strategy = SimpleNamespace(filtro=SignalFilter(config))
    bot.telegram = SimpleNamespace(
        enviar=lambda texto, critica=False: enviados.append((texto, critica))
    )
    return bot, enviados


class TestAvisoDeFinDeSemana:
    def test_no_promete_guardar_nada_para_el_lunes(self, config: Any) -> None:
        bot, enviados = _bot(config, ["Microsoft earnings lawsuit"])

        bot._noticias_fin_de_semana()

        assert len(enviados) == 1
        texto, critica = enviados[0]
        assert "se incluirá" not in texto
        assert "análisis del lunes" not in texto
        assert "NO se guarda" in texto
        assert critica is False

    def test_la_ventana_sale_de_la_configuracion(self, config: Any) -> None:
        """Si el texto tuviera "48" escrito a mano, cambiar la config lo dejaría mintiendo."""
        bot, enviados = _bot(config, ["Microsoft earnings lawsuit"], lookback=72)

        bot._noticias_fin_de_semana()

        assert "72 h" in enviados[0][0]
        assert "48 h" not in enviados[0][0]

    def test_sin_criticas_no_avisa(self, config: Any) -> None:
        bot, enviados = _bot(config, [])

        bot._noticias_fin_de_semana()

        assert enviados == []

    def test_el_log_tampoco_lo_promete(
        self, config: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        bot, _ = _bot(config, ["Microsoft earnings lawsuit"])

        with caplog.at_level(logging.WARNING):
            bot._noticias_fin_de_semana()

        assert "Fin de semana con 1 noticia(s) CRITICAL" in caplog.text
        assert "se marca" not in caplog.text
