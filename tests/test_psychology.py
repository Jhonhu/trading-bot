"""Tests de las protecciones psicológicas.

Estos bloqueos no analizan el mercado: analizan el comportamiento. Existen
porque las estadísticas de swing trading no se rompen por malos indicadores,
se rompen por sobretrading, por *revenge trading* tras una pérdida, y por
perseguir movimientos que ya ocurrieron.

En un bot con aprobación manual esto importa más todavía: la recomendación
llega a Telegram justo cuando el usuario está peor preparado emocionalmente
para juzgarla.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from src.compliance.trade_journal import TipoEvento
from src.risk.psychology_checker import PsychologyChecker

MOMENTO = datetime(2026, 7, 27, 17, 0, tzinfo=timezone.utc)  # lunes 13:00 NY
FECHA = MOMENTO.date()


@pytest.fixture
def checker(journal: Any, config: Any) -> PsychologyChecker:
    """Checker psicológico con la configuración real."""
    return PsychologyChecker(
        journal, config.risk.get("psychology", {}), config.market_timezone
    )


# ===========================================================================
# Límites de frecuencia
# ===========================================================================
class TestLimitesDeFrecuencia:
    """Máximo 2 operaciones al día y 5 a la semana."""

    def test_sin_operaciones_permite(self, checker: PsychologyChecker) -> None:
        """Sin actividad previa no hay bloqueo."""
        resultado = checker.verificar("NVDA", FECHA, momento=MOMENTO)

        assert resultado.permitido
        assert resultado.trades_hoy == 0

    def test_bloquea_al_llegar_al_limite_diario(
        self, checker: PsychologyChecker, journal: Any
    ) -> None:
        """Dos entradas en el día agotan el cupo."""
        for _ in range(2):
            journal.registrar(TipoEvento.ENTRADA_EJECUTADA, simbolo="NVDA", momento=MOMENTO)

        resultado = checker.verificar("NVDA", FECHA, momento=MOMENTO)

        assert not resultado.permitido
        assert any("Límite diario" in b for b in resultado.bloqueos_activos)
        assert "sobretrading" in resultado.motivo

    def test_bloquea_al_llegar_al_limite_semanal(
        self, checker: PsychologyChecker, journal: Any
    ) -> None:
        """Cinco entradas en la semana agotan el cupo semanal."""
        # Se reparten en días distintos de la misma semana para no chocar con
        # el límite diario.
        for dias in range(5):
            journal.registrar(
                TipoEvento.ENTRADA_EJECUTADA,
                simbolo="NVDA",
                momento=MOMENTO + timedelta(days=dias),
            )

        resultado = checker.verificar(
            "NVDA", FECHA + timedelta(days=4), momento=MOMENTO + timedelta(days=4)
        )

        assert not resultado.permitido
        assert any("Límite semanal" in b for b in resultado.bloqueos_activos)


# ===========================================================================
# Bloqueos emocionales
# ===========================================================================
class TestBloqueosEmocionales:
    """Enfriamiento tras una pérdida y tras una ganancia."""

    def test_bloquea_tras_una_perdida_reciente(
        self, checker: PsychologyChecker, journal: Any
    ) -> None:
        """Dos horas de enfriamiento tras cerrar en pérdida."""
        journal.registrar(
            TipoEvento.POSICION_CERRADA,
            simbolo="NVDA",
            pnl_realizado=-450.0,
            momento=MOMENTO,
        )

        resultado = checker.verificar(
            "NVDA", FECHA, momento=MOMENTO + timedelta(minutes=30)
        )

        assert not resultado.permitido
        assert any("revenge trading" in b for b in resultado.bloqueos_activos)

    def test_permite_pasado_el_enfriamiento(
        self, checker: PsychologyChecker, journal: Any
    ) -> None:
        """Pasadas las 2 horas configuradas, el bloqueo se levanta."""
        journal.registrar(
            TipoEvento.POSICION_CERRADA,
            simbolo="NVDA",
            pnl_realizado=-450.0,
            momento=MOMENTO,
        )

        resultado = checker.verificar(
            "NVDA", FECHA, momento=MOMENTO + timedelta(hours=3)
        )

        assert resultado.permitido

    def test_bloquea_tras_una_ganancia_reciente(
        self, checker: PsychologyChecker, journal: Any
    ) -> None:
        """Una hora de enfriamiento tras un acierto, contra el exceso de confianza."""
        journal.registrar(
            TipoEvento.POSICION_CERRADA,
            simbolo="NVDA",
            pnl_realizado=800.0,
            momento=MOMENTO,
        )

        resultado = checker.verificar(
            "NVDA", FECHA, momento=MOMENTO + timedelta(minutes=15)
        )

        assert not resultado.permitido
        assert any("exceso de confianza" in b for b in resultado.bloqueos_activos)

    def test_el_enfriamiento_por_ganancia_es_mas_corto(
        self, checker: PsychologyChecker, journal: Any
    ) -> None:
        """60 minutos tras ganar, frente a 120 tras perder."""
        journal.registrar(
            TipoEvento.POSICION_CERRADA,
            simbolo="NVDA",
            pnl_realizado=800.0,
            momento=MOMENTO,
        )

        assert checker.verificar(
            "NVDA", FECHA, momento=MOMENTO + timedelta(minutes=90)
        ).permitido


# ===========================================================================
# FOMO
# ===========================================================================
class TestFOMO:
    """No perseguir movimientos que ya ocurrieron."""

    def test_bloquea_si_el_precio_ya_subio_mucho(self, checker: PsychologyChecker) -> None:
        """Una subida del 6% desde el cierre previo bloquea la entrada."""
        resultado = checker.verificar(
            "NVDA",
            FECHA,
            precio_actual=127.2,
            cierre_previo=120.0,
            momento=MOMENTO,
        )

        assert not resultado.permitido
        assert any("FOMO" in b for b in resultado.bloqueos_activos)
        assert any("stop-loss necesariamente más lejos" in b for b in resultado.bloqueos_activos)

    def test_permite_una_subida_moderada(self, checker: PsychologyChecker) -> None:
        """Un 2% de subida es movimiento normal, no FOMO."""
        resultado = checker.verificar(
            "NVDA", FECHA, precio_actual=122.4, cierre_previo=120.0, momento=MOMENTO
        )

        assert resultado.permitido

    def test_una_caida_fuerte_solo_advierte(self, checker: PsychologyChecker) -> None:
        """Una caída grande no bloquea, pero pide revisar si hay noticias."""
        resultado = checker.verificar(
            "NVDA", FECHA, precio_actual=112.8, cierre_previo=120.0, momento=MOMENTO
        )

        assert resultado.permitido
        assert any("noticia negativa" in a for a in resultado.advertencias)

    def test_spike_de_volumen_advierte(self, checker: PsychologyChecker) -> None:
        """Un volumen 4x el promedio se menciona como contexto."""
        resultado = checker.verificar(
            "NVDA",
            FECHA,
            volumen_actual=200_000_000,
            volumen_promedio=50_000_000,
            momento=MOMENTO,
        )

        assert resultado.permitido
        assert any("Volumen" in a for a in resultado.advertencias)


# ===========================================================================
# Racha de pérdidas
# ===========================================================================
def test_racha_de_perdidas_advierte_sin_bloquear(
    checker: PsychologyChecker, journal: Any
) -> None:
    """Tres pérdidas seguidas generan una advertencia, no un bloqueo.

    Bloquear aquí apagaría el sistema justo por una racha estadísticamente
    normal. La decisión de parar es del usuario.
    """
    for indice in range(3):
        journal.registrar(
            TipoEvento.POSICION_CERRADA,
            simbolo="NVDA",
            pnl_realizado=-200.0,
            momento=MOMENTO - timedelta(days=indice + 1),
        )

    resultado = checker.verificar("NVDA", FECHA, momento=MOMENTO + timedelta(days=1))

    assert resultado.perdidas_consecutivas == 3
    assert any("racha" in a.lower() for a in resultado.advertencias)
