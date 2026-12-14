"""Tests de la puerta que evita preguntar por entradas que no se tomarían.

El sistema aplica su propio umbral de confluencia **por encima** del criterio de
Claude: un COMPRAR por debajo del umbral se descarta igual en
``_construir_nueva_entrada``. Así que esa llamada no puede cambiar el resultado,
solo cuesta.

Y medido: **45 análisis por debajo del umbral, CERO compras** — 32 en los logs
del 27/09/2026 y 13 más en la bitácora del 03/10. Ni una excepción.

Lo que se prueba aquí, en orden de importancia:

1. **La exención con posición abierta.** Es la que no se puede romper: una
   confluencia baja en algo que ya tienes es justo cuando más vale el criterio
   de Claude, y cerrarle la puerta ahí le quitaría al usuario el análisis de la
   posición que sí tiene dinero dentro.
2. **La muestra de control.** Las 45 observaciones existen porque se llamaba; al
   cerrar la puerta se corta la fuente que prueba que es segura. Sin la muestra,
   el filtro se vuelve autojustificante.
3. **Que el análisis saltado sigue contándose** en la bitácora. Un ahorro que no
   deja rastro es indistinguible de un bot que dejó de analizar.
"""

from __future__ import annotations

from datetime import date
from typing import Any, List

import pytest

from src.analysis.signal_filter import SignalFilter, TipoAnalisisSolicitado
from src.trading.strategy import Ciclo, SwingTradingStrategy
from tests.test_strategy import (
    ClaudeFalso,
    NoticiasFalsas,
    analisis_tecnico_alcista,
    velas_alcistas,
)

FECHA = date(2026, 10, 5)


def tecnico_con(simbolo: str, alcistas: int, minimo: int = 3) -> Any:
    """Construye un análisis técnico con la confluencia indicada."""
    from src.analysis.technical import AnalisisTecnico, LecturaIndicador, Señal

    lecturas = [
        LecturaIndicador(
            f"ind{i}",
            Señal.ALCISTA.value if i < alcistas else Señal.BAJISTA.value,
            1.0,
            "sintético",
        )
        for i in range(5)
    ]
    return AnalisisTecnico(
        simbolo=simbolo,
        precio_actual=120.0,
        cierre_previo=119.0,
        cambio_pct=0.8,
        lecturas=lecturas,
        indicadores_alcistas=alcistas,
        indicadores_bajistas=5 - alcistas,
        confluencia_suficiente=alcistas >= minimo,
        velas_analizadas=120,
    )


class TestLaPuerta:
    """Cuándo se salta la llamada y cuándo no."""

    @pytest.fixture
    def filtro(self, config: Any) -> SignalFilter:
        """Filtro con la configuración real."""
        return SignalFilter(config)

    @pytest.mark.parametrize("alcistas", [0, 1, 2])
    def test_bajo_el_umbral_no_se_llama(
        self, filtro: SignalFilter, alcistas: int
    ) -> None:
        """Con la muestra de control activa, algún símbolo sí pasa.

        Se busca uno que NO caiga en la muestra para probar la puerta; que la
        muestra exista lo cubre su propio test.
        """
        saltados = [
            s
            for s in ("NVDA", "MSFT", "KO", "UNH", "JPM", "XOM", "CAT", "DIS")
            if not filtro.evaluar_ciclo_de_entrada(
                s, tecnico_con(s, alcistas), hay_posicion_abierta=False
            ).llamar_a_ia
        ]

        assert saltados, (
            f"Con {alcistas} de 5 alcistas, NINGÚN símbolo se saltó la llamada. "
            f"La puerta no está cerrando."
        )

        decision = filtro.evaluar_ciclo_de_entrada(
            saltados[0], tecnico_con(saltados[0], alcistas), hay_posicion_abierta=False
        )
        assert decision.tipo_analisis == TipoAnalisisSolicitado.NINGUNO.value
        assert "NO se llama a Claude" in decision.resumen

    @pytest.mark.parametrize("alcistas", [3, 4, 5])
    def test_en_el_umbral_o_por_encima_si_se_llama(
        self, filtro: SignalFilter, alcistas: int
    ) -> None:
        """El umbral 3/5 le ganó a 4/5 en las 28 elecciones de pliegue.

        Cerrar la puerta en el 3 sería aplicar el umbral que el estudio rechazó.
        """
        decision = filtro.evaluar_ciclo_de_entrada(
            "NVDA", tecnico_con("NVDA", alcistas), hay_posicion_abierta=False
        )

        assert decision.llamar_a_ia
        assert decision.tipo_analisis == TipoAnalisisSolicitado.NUEVA_ENTRADA.value

    def test_con_posicion_abierta_se_llama_aunque_la_confluencia_sea_cero(
        self, filtro: SignalFilter
    ) -> None:
        """La exención que no se puede romper.

        Una confluencia baja en algo que YA TIENES es justo cuando más vale el
        criterio de Claude: la pregunta no es si entrar, es si seguir dentro.
        Cerrar la puerta aquí le quitaría al usuario el análisis de la única
        posición con dinero dentro.
        """
        decision = filtro.evaluar_ciclo_de_entrada(
            "NVDA", tecnico_con("NVDA", 0), hay_posicion_abierta=True
        )

        assert decision.llamar_a_ia
        assert decision.tipo_analisis == TipoAnalisisSolicitado.MANTENER_O_AJUSTAR.value

    def test_sin_analisis_tecnico_tampoco_se_llama(self, filtro: SignalFilter) -> None:
        """Comportamiento previo, que debe seguir igual."""
        decision = filtro.evaluar_ciclo_de_entrada("NVDA", None, hay_posicion_abierta=False)

        assert not decision.llamar_a_ia


class TestLaMuestraDeControl:
    """Sin ella, el filtro se vuelve autojustificante."""

    def test_algunos_simbolos_pasan_pese_a_la_confluencia_baja(
        self, config: Any
    ) -> None:
        """Las 45 observaciones existen porque se llamaba.

        Al cerrar la puerta se corta la fuente de datos que prueba que la puerta
        es segura: si cambiara el modelo o el prompt, nunca nos enteraríamos.
        """
        filtro = SignalFilter(config)
        universo = [f"S{i:03d}" for i in range(300)]

        llamados = [
            s
            for s in universo
            if filtro.evaluar_ciclo_de_entrada(
                s, tecnico_con(s, 0), hay_posicion_abierta=False
            ).llamar_a_ia
        ]

        cada = int(config.cost_optimization["ai_call_sample_rate_below_confluence"])
        esperados = len(universo) / cada

        assert llamados, "La muestra de control no deja pasar nada: la evidencia muere."
        # Margen amplio: es un hash, no un generador uniforme perfecto.
        assert esperados * 0.4 <= len(llamados) <= esperados * 2.0, (
            f"{len(llamados)} de {len(universo)} pasaron; se esperaban ~{esperados:.0f} "
            f"con 1 de cada {cada}."
        )

    def test_el_muestreo_es_determinista(self, config: Any) -> None:
        """Dos llamadas con el mismo símbolo y día dan lo mismo.

        Con un RNG, un test tendría que parchear el azar y la cobertura
        dependería de la semilla. Y en producción, dos pasadas del mismo ciclo
        podrían decidir distinto sin motivo.
        """
        filtro = SignalFilter(config)

        for simbolo in ("NVDA", "MSFT", "KO", "UNH"):
            primera = filtro.evaluar_ciclo_de_entrada(
                simbolo, tecnico_con(simbolo, 1), hay_posicion_abierta=False
            ).llamar_a_ia
            segunda = filtro.evaluar_ciclo_de_entrada(
                simbolo, tecnico_con(simbolo, 1), hay_posicion_abierta=False
            ).llamar_a_ia
            assert primera == segunda, f"{simbolo} decidió distinto en dos llamadas."

    def test_con_la_muestra_en_cero_se_salta_siempre(self, config: Any) -> None:
        """Desactivarla es posible, y el YAML dice que no se recomienda."""
        config.cost_optimization["ai_call_sample_rate_below_confluence"] = 0
        try:
            filtro = SignalFilter(config)
            llamados = [
                s
                for s in (f"S{i:03d}" for i in range(100))
                if filtro.evaluar_ciclo_de_entrada(
                    s, tecnico_con(s, 0), hay_posicion_abierta=False
                ).llamar_a_ia
            ]
            assert llamados == []
        finally:
            config.cost_optimization["ai_call_sample_rate_below_confluence"] = 5

    def test_con_la_puerta_desactivada_se_llama_como_antes(self, config: Any) -> None:
        """El comportamiento anterior sigue disponible en una línea."""
        config.cost_optimization["skip_ai_call_below_confluence"] = False
        try:
            filtro = SignalFilter(config)
            decision = filtro.evaluar_ciclo_de_entrada(
                "NVDA", tecnico_con("NVDA", 0), hay_posicion_abierta=False
            )
            assert decision.llamar_a_ia
        finally:
            config.cost_optimization["skip_ai_call_below_confluence"] = True


class TestElAhorroDejaRastro:
    """Un ahorro que no se registra es indistinguible de un bot que se paró."""

    @pytest.fixture
    def strategy(
        self,
        config: Any,
        ib: Any,
        position_manager: Any,
        risk_manager: Any,
        journal: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> SwingTradingStrategy:
        """Estrategia cuyo análisis técnico da confluencia CERO."""
        from src.data.cache import Cache
        from src.risk.pdt_checker import PDTChecker
        from src.risk.psychology_checker import PsychologyChecker

        estrategia = SwingTradingStrategy(
            config=config,
            ib=ib,
            position_manager=position_manager,
            risk_manager=risk_manager,
            pdt_checker=PDTChecker(journal, config.risk.get("pdt", {})),
            psychology_checker=PsychologyChecker(
                journal, config.risk.get("psychology", {}), config.market_timezone
            ),
            news=NoticiasFalsas(),
            claude=ClaudeFalso(),
            journal=journal,
            cache=Cache(config.state_path("cache_directory")),
        )
        monkeypatch.setattr(
            estrategia,
            "_analizar_tecnico",
            lambda simbolo: (tecnico_con(simbolo, 0), velas_alcistas()),
        )
        return estrategia

    def test_el_analisis_saltado_se_registra_como_sin_llamada(
        self, strategy: SwingTradingStrategy, journal: Any, resumen_cuenta: Any
    ) -> None:
        """La bitácora distingue "no le pregunté" de "preguntó y dijo esperar".

        Confundirlos arruinaría la medición: un ESPERAR de Claude es evidencia
        sobre Claude, una llamada que nunca se hizo no lo es.
        """
        from src.compliance.trade_journal import TipoEvento

        # Un símbolo que no cae en la muestra de control.
        filtro = SignalFilter(strategy.config)
        simbolo = next(
            s
            for s in strategy.config.simbolos_habilitados()
            if not filtro.evaluar_ciclo_de_entrada(
                s, tecnico_con(s, 0), hay_posicion_abierta=False
            ).llamar_a_ia
        )

        resultado = strategy.ejecutar_ciclo_de_entrada(
            simbolo, Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )

        assert not resultado.hubo_llamada_ia
        assert not resultado.genero_recomendacion

        eventos = journal.eventos(tipos=[TipoEvento.ANALISIS_DE_ENTRADA])
        assert eventos, "El análisis saltado no dejó rastro en la bitácora."
        detalle = eventos[-1].detalle
        assert detalle["hubo_llamada_ia"] is False
        assert detalle["veredicto_ia"] == "sin_llamada"
        assert detalle["confluencia"] == 0
