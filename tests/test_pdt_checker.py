"""Tests de la protección PDT (Pattern Day Trader), con doble capa.

La regla: 4 o más day trades en 5 días hábiles rodantes, con una cuenta de
margen por debajo de $25,000, marca la cuenta como Pattern Day Trader y
congela la operativa 90 días o hasta reponer capital.

Este bot es de swing trading, así que en operación normal no debería acercarse
al límite. El checker existe por un caso realista: entrar por la mañana y que
el stop-loss salte esa misma tarde. Eso es un day trade completo que no decidió
el bot, sino el mercado.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from src.broker.ib_integration import ResumenCuenta
from src.compliance.trade_journal import TipoEvento
from src.risk.pdt_checker import PDTChecker

FECHA = date(2026, 7, 27)  # lunes, día hábil de mercado
# 13:00 en Nueva York del mismo día: fija la fecha de mercado sin depender
# de cuándo se ejecute la suite (un test que corre en sábado no debe fallar).
MOMENTO = datetime(2026, 7, 27, 17, 0, tzinfo=timezone.utc)


def cuenta(patrimonio: float, day_trades_restantes: int = -1) -> ResumenCuenta:
    """Construye un resumen de cuenta para los tests.

    Args:
        patrimonio: Patrimonio líquido.
        day_trades_restantes: Valor que reportaría IB.

    Returns:
        El resumen de cuenta.
    """
    return ResumenCuenta(
        cuenta="DU1234567",
        patrimonio_liquido=patrimonio,
        efectivo_disponible=patrimonio * 0.9,
        poder_compra=patrimonio * 2,
        pnl_no_realizado=0.0,
        pnl_realizado_dia=0.0,
        day_trades_restantes=day_trades_restantes,
    )


@pytest.fixture
def checker(journal: Any, config: Any) -> PDTChecker:
    """Checker de PDT con la configuración real del proyecto."""
    return PDTChecker(journal, config.risk.get("pdt", {}))


# ===========================================================================
# Umbral de patrimonio
# ===========================================================================
class TestUmbralDePatrimonio:
    """Por encima de $25,000 la regla no aplica."""

    def test_cuenta_grande_no_le_aplica(self, checker: PDTChecker) -> None:
        """Con $50.000 la regla PDT es irrelevante."""
        resultado = checker.verificar(FECHA, cuenta(50_000))

        assert resultado.permitido
        assert not resultado.aplica_regla

    def test_cuenta_pequena_si_le_aplica(self, checker: PDTChecker) -> None:
        """Con $10.000 la regla está activa."""
        resultado = checker.verificar(FECHA, cuenta(10_000))

        assert resultado.aplica_regla

    def test_justo_en_el_umbral_no_aplica(self, checker: PDTChecker) -> None:
        """El umbral es inclusivo: con exactamente $25.000 no aplica."""
        assert not checker.verificar(FECHA, cuenta(25_000)).aplica_regla


# ===========================================================================
# Capa 1: contador interno
# ===========================================================================
class TestCapaInterna:
    """El contador propio del bot no depende de que IB reporte nada."""

    def test_cuenta_los_day_trades_de_la_ventana(
        self, checker: PDTChecker, journal: Any
    ) -> None:
        """Se cuentan solo los day trades de los últimos 5 días hábiles."""
        for _ in range(2):
            journal.registrar(
                TipoEvento.POSICION_CERRADA,
                simbolo="NVDA",
                es_day_trade=True,
                momento=MOMENTO,
            )

        assert checker.contar_day_trades_internos(FECHA) == 2

    def test_bloquea_al_llegar_al_umbral_de_seguridad(
        self, checker: PDTChecker, journal: Any
    ) -> None:
        """Se bloquea en 2, sin esperar al límite regulatorio de 3."""
        for _ in range(2):
            journal.registrar(
                TipoEvento.POSICION_CERRADA,
                simbolo="NVDA",
                es_day_trade=True,
                momento=MOMENTO,
            )

        resultado = checker.verificar(FECHA, cuenta(10_000))

        assert not resultado.permitido
        assert resultado.capa_que_bloqueo == "interna"
        assert "capa interna" in resultado.motivo

    def test_no_bloquea_con_un_solo_day_trade(
        self, checker: PDTChecker, journal: Any
    ) -> None:
        """Un day trade suelto no bloquea nada."""
        journal.registrar(
            TipoEvento.POSICION_CERRADA,
            simbolo="NVDA",
            es_day_trade=True,
            momento=MOMENTO,
        )

        assert checker.verificar(FECHA, cuenta(10_000)).permitido

    def test_los_cierres_normales_no_cuentan(
        self, checker: PDTChecker, journal: Any
    ) -> None:
        """Un cierre a varios días no es un day trade."""
        for _ in range(5):
            journal.registrar(
                TipoEvento.POSICION_CERRADA,
                simbolo="NVDA",
                es_day_trade=False,
                momento=MOMENTO,
            )

        assert checker.verificar(FECHA, cuenta(10_000)).permitido


# ===========================================================================
# Capa 2: valor reportado por IB
# ===========================================================================
class TestCapaIB:
    """El dato que reporta la propia cuenta también puede bloquear."""

    def test_bloquea_con_uno_o_menos_restantes(self, checker: PDTChecker) -> None:
        """Se bloquea al quedar 1 para conservar margen ante un stop del día."""
        resultado = checker.verificar(FECHA, cuenta(10_000, day_trades_restantes=1))

        assert not resultado.permitido
        assert resultado.capa_que_bloqueo == "ib"

    def test_permite_con_margen_suficiente(self, checker: PDTChecker) -> None:
        """Con 3 restantes se puede operar."""
        assert checker.verificar(FECHA, cuenta(10_000, day_trades_restantes=3)).permitido

    def test_menos_uno_significa_sin_limite(self, checker: PDTChecker) -> None:
        """IB devuelve −1 cuando la cuenta no tiene límite: no es un bloqueo."""
        assert checker.verificar(FECHA, cuenta(10_000, day_trades_restantes=-1)).permitido


# ===========================================================================
# Comportamiento defensivo
# ===========================================================================
class TestComportamientoDefensivo:
    """Ante la duda, no se opera."""

    def test_sin_datos_de_cuenta_bloquea(self, checker: PDTChecker) -> None:
        """Sin saber el patrimonio no se puede saber si la regla aplica."""
        resultado = checker.verificar(FECHA, None)

        assert not resultado.permitido
        assert "precaución" in resultado.motivo

    def test_cualquiera_de_las_dos_capas_puede_bloquear(
        self, checker: PDTChecker, journal: Any
    ) -> None:
        """Nunca se usa una capa para 'corregir' a la otra hacia arriba."""
        # IB dice que hay margen de sobra, pero el contador interno no.
        for _ in range(2):
            journal.registrar(
                TipoEvento.POSICION_CERRADA,
                simbolo="NVDA",
                es_day_trade=True,
                momento=MOMENTO,
            )

        resultado = checker.verificar(FECHA, cuenta(10_000, day_trades_restantes=3))

        assert not resultado.permitido


# ===========================================================================
# Identificación de un day trade
# ===========================================================================
class TestIdentificacionDeDayTrade:
    """Abrir y cerrar el mismo día de mercado es un day trade."""

    def test_mismo_dia_es_day_trade(self, checker: PDTChecker) -> None:
        """Apertura y cierre el mismo día."""
        assert checker.cerrar_seria_day_trade(FECHA, FECHA)

    def test_dias_distintos_no_lo_es(self, checker: PDTChecker) -> None:
        """Una posición de swing que cruza la noche no es day trade."""
        assert not checker.cerrar_seria_day_trade(FECHA, FECHA + timedelta(days=1))
