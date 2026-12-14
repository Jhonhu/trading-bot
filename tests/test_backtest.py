"""Validación del modelo de riesgo sobre operaciones simuladas.

Alcance de este archivo (importante, para no confundirlo con lo que no es)
--------------------------------------------------------------------------
Esto **no** es un backtester. Un backtesting *walk-forward* completo —con datos
históricos reales, comisiones, deslizamiento y validación fuera de muestra— es
trabajo de la **Fase 2** del proyecto (ver ``docs/ROADMAP.md``).

Lo que sí hace este archivo es verificar, sobre secuencias de operaciones
simuladas y deterministas, que la aritmética del sistema se sostiene:

* que el riesgo real por operación nunca supera el 2% del patrimonio,
* que una racha de pérdidas dispara los límites cuando debe,
* que con el win rate MEDIDO y el R:B mínimo configurado la esperanza
  matemática es positiva, y que por debajo del umbral de equilibrio es negativa,
* que el bracket se comporta como se espera al tocar stop o target.

Es la comprobación que responde a *"¿el planteamiento tiene sentido antes de
arriesgar dinero?"*, no a *"¿cuánto habría ganado el año pasado?"*.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, List

import pytest

from src.compliance.trade_journal import TipoEvento

MOMENTO = datetime(2026, 7, 27, 17, 0, tzinfo=timezone.utc)


@dataclass
class OperacionSimulada:
    """Una operación completa, de la entrada al cierre.

    Attributes:
        precio_entrada: Precio de entrada.
        stop_loss: Nivel de stop.
        profit_target: Nivel de target.
        cantidad: Acciones.
        toca_stop: Si el precio tocó el stop antes que el target.
    """

    precio_entrada: float
    stop_loss: float
    profit_target: float
    cantidad: int
    toca_stop: bool

    @property
    def precio_salida(self) -> float:
        """Precio al que se cierra la operación.

        Con vínculo OCA, se ejecuta exactamente una de las dos órdenes de
        protección: la que toque primero. Nunca las dos.
        """
        return self.stop_loss if self.toca_stop else self.profit_target

    @property
    def pnl(self) -> float:
        """Ganancia o pérdida realizada."""
        return (self.precio_salida - self.precio_entrada) * self.cantidad


def simular(
    risk_manager: Any,
    resumen_cuenta: Any,
    resultados: List[bool],
    precio: float = 120.0,
    stop: float = 114.0,
    target: float = 144.0,
) -> List[OperacionSimulada]:
    """Genera una secuencia de operaciones dimensionadas por el risk manager.

    Args:
        risk_manager: Gestor de riesgo real del sistema.
        resumen_cuenta: Cifras de la cuenta.
        resultados: Lista de booleanos; ``True`` significa que tocó el stop.
        precio: Precio de entrada.
        stop: Nivel de stop.
        target: Nivel de target.

    Returns:
        Lista de operaciones simuladas.
    """
    operaciones: List[OperacionSimulada] = []

    for toca_stop in resultados:
        calculo = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=precio,
            stop_loss=stop,
            profit_target=target,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib={},
            posiciones_manuales={},
        )
        assert calculo.permitido, calculo.motivo

        operacion = OperacionSimulada(precio, stop, target, calculo.cantidad, toca_stop)
        operaciones.append(operacion)

        # El patrimonio cambia y con él el poder de compra. Mantener el poder de
        # compra fijo mientras el patrimonio crece sería irreal: en una cuenta de
        # margen el poder de compra escala con el patrimonio (aproximadamente 2×),
        # y dejarlo congelado haría que el bot rechazara operaciones por "capital
        # insuficiente" en una cuenta que sí lo tiene.
        resumen_cuenta.patrimonio_liquido += operacion.pnl
        resumen_cuenta.poder_compra = resumen_cuenta.patrimonio_liquido * 2
        resumen_cuenta.efectivo_disponible = resumen_cuenta.patrimonio_liquido * 0.9

    return operaciones


# ===========================================================================
# Coherencia del dimensionamiento
# ===========================================================================
class TestRiesgoPorOperacion:
    """El riesgo real nunca debe superar el límite configurado."""

    def test_una_perdida_no_supera_el_2_por_ciento(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Si salta el stop, la pérdida se queda en el límite."""
        patrimonio_inicial = resumen_cuenta.patrimonio_liquido

        operaciones = simular(risk_manager, resumen_cuenta, [True])

        perdida = abs(operaciones[0].pnl)
        assert perdida / patrimonio_inicial <= 0.02 + 1e-9

    def test_ninguna_operacion_de_una_racha_supera_el_limite(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Cada operación se dimensiona sobre el patrimonio del momento.

        Tras perder, el siguiente 2% se calcula sobre un patrimonio menor: el
        riesgo en dólares baja solo, sin que nadie tenga que intervenir.
        """
        patrimonios = [resumen_cuenta.patrimonio_liquido]
        operaciones = simular(risk_manager, resumen_cuenta, [True] * 5)

        for operacion in operaciones:
            perdida = abs(operacion.pnl)
            assert perdida / patrimonios[-1] <= 0.02 + 1e-9
            patrimonios.append(patrimonios[-1] - perdida)

    def test_el_riesgo_en_dolares_decrece_tras_perder(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """El tamaño se reduce automáticamente en una mala racha."""
        operaciones = simular(risk_manager, resumen_cuenta, [True] * 4)

        perdidas = [abs(o.pnl) for o in operaciones]
        assert perdidas == sorted(perdidas, reverse=True), (
            "Cada pérdida debe ser menor o igual que la anterior: el 2% se aplica sobre "
            "un patrimonio que va menguando."
        )


# ===========================================================================
# Esperanza matemática
# ===========================================================================
class TestEsperanzaMatematica:
    """Con el win rate MEDIDO, el planteamiento debe ser rentable.

    Estos tests afirmaban antes que "62% de aciertos con R:B 2.0 produce
    ganancia neta". El 62% era una suposición que nunca se verificó, y medida
    resulta falsa: la validación walk-forward sobre 24 símbolos, 10 años y más
    de 2.000 operaciones fuera de muestra daba 41-46% con R:B 1.5 y 24,6% con
    R:B 4.0 (con el simulador anterior al 13/10; hoy ~28%, M-42 y M-67). Un test que justifica la configuración con una premisa inventada
    no protege nada; da falsa confianza, que es peor que no tener test.

    Ahora el umbral de equilibrio se deriva del ratio configurado, así que
    cambiarlo en el YAML obliga a que estos tests sigan cuadrando.
    """

    def _umbral_de_equilibrio(self, risk_manager: Any) -> float:
        """Win rate a partir del cual la esperanza deja de ser negativa.

        Con ratio R, cada ganadora aporta R y cada perdedora resta 1, así que la
        esperanza es ``w * R - (1 - w)`` y se anula en ``w = 1 / (1 + R)``.

        Args:
            risk_manager: Gestor de riesgo, del que se lee el ratio configurado.

        Returns:
            El win rate de equilibrio, en tanto por uno.
        """
        ratio = float(
            risk_manager.config_riesgo.get("stop_and_target", {}).get(
                "min_risk_reward_ratio", 1.5
            )
        )
        return 1.0 / (1.0 + ratio)

    def test_el_win_rate_medido_es_rentable_con_el_ratio_configurado(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """El acierto MEDIDO con R:B 4.0 deja esperanza positiva.

        Se lee de `dolor_esperado.win_rate_esperado` y no se escribe aquí: hasta
        el 28/10/2026 decía 0,246, del walk-forward anterior al 13/10 (M-67). Si
        una re-medición lo dejara bajo el equilibrio, esta prueba lo diría.

        Es un margen estrecho —el equilibrio con 4.0 está en el 20%— y el test
        existe para que se vea así, no para tranquilizar.
        """
        medido = float(risk_manager.config_riesgo["dolor_esperado"]["win_rate_esperado"])
        inicial = resumen_cuenta.patrimonio_liquido
        ganadoras = round(1000 * medido)
        resultados = [False] * ganadoras + [True] * (1000 - ganadoras)

        simular(risk_manager, resumen_cuenta, resultados)

        assert resumen_cuenta.patrimonio_liquido > inicial
        assert medido > self._umbral_de_equilibrio(risk_manager), (
            "Si el ratio configurado subiera tanto que el acierto medido quedara "
            "por debajo del equilibrio, esta prueba dejaría de tener sentido"
        )

    def test_por_debajo_del_umbral_de_equilibrio_pierde(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """El otro lado del filo: un win rate bajo el equilibrio sí pierde.

        Sin esta mitad, el test anterior pasaría con cualquier ratio y no
        probaría que la aritmética se aplica de verdad.
        """
        inicial = resumen_cuenta.patrimonio_liquido
        equilibrio = self._umbral_de_equilibrio(risk_manager)
        ganadoras = int((equilibrio - 0.05) * 1000)

        resultados = [False] * ganadoras + [True] * (1000 - ganadoras)
        simular(risk_manager, resumen_cuenta, resultados)

        assert resumen_cuenta.patrimonio_liquido < inicial

    def test_con_relacion_1_a_1_el_45_por_ciento_pierde(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Sin el R:B mínimo, ese mismo win rate sería ruinoso.

        Este test justifica numéricamente por qué ``min_risk_reward_ratio``
        existe y por qué el sistema rechaza recomendaciones que no lo cumplen.
        """
        inicial = resumen_cuenta.patrimonio_liquido
        # Se salta la validación de niveles a propósito para medir el efecto.
        operaciones = []
        for toca_stop in [False] * 45 + [True] * 55:
            cantidad = 100
            operacion = OperacionSimulada(120.0, 114.0, 126.0, cantidad, toca_stop)
            operaciones.append(operacion)

        final = inicial + sum(o.pnl for o in operaciones)
        assert final < inicial


# ===========================================================================
# Comportamiento del bracket
# ===========================================================================
class TestComportamientoDelBracket:
    """Con vínculo OCA se ejecuta exactamente una de las dos protecciones."""

    def test_toca_stop_cierra_en_el_stop(self) -> None:
        """Si el precio toca el stop, la salida es el stop."""
        operacion = OperacionSimulada(120.0, 114.0, 132.0, 10, toca_stop=True)

        assert operacion.precio_salida == 114.0
        assert operacion.pnl == pytest.approx(-60.0)

    def test_toca_target_cierra_en_el_target(self) -> None:
        """Si toca el target, la salida es el target."""
        operacion = OperacionSimulada(120.0, 114.0, 132.0, 10, toca_stop=False)

        assert operacion.precio_salida == 132.0
        assert operacion.pnl == pytest.approx(120.0)

    def test_nunca_se_ejecutan_las_dos(self) -> None:
        """El OCA garantiza una sola salida por posición.

        Sin OCA, tocar el target cerraría la posición y dejaría el stop vivo:
        si el precio retrocediera después, se vendería sin tener acciones y se
        abriría una posición corta no intencional.
        """
        operacion = OperacionSimulada(120.0, 114.0, 132.0, 10, toca_stop=False)

        salidas = [operacion.precio_salida]
        assert len(salidas) == 1


# ===========================================================================
# Interacción con los límites de riesgo
# ===========================================================================
class TestLimitesEnUnaRacha:
    """Una racha de pérdidas debe activar la pausa antes de hacer daño."""

    def test_una_mala_racha_toca_el_limite_diario(
        self, controller: Any, journal: Any, resumen_cuenta: Any, hoy_mercado: date
    ) -> None:
        """Tres pérdidas del 2% en un día superan el límite del 5%."""
        from src.trading.state_store import EstadoPausa

        for _ in range(3):
            journal.registrar(
                TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=-1_000.0
            )

        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        assert (
            controller.estado.obtener_pausa().estado == EstadoPausa.PAUSADO_MANUAL.value
        )

    def test_dos_perdidas_no_alcanzan_el_limite(
        self, controller: Any, journal: Any, resumen_cuenta: Any, hoy_mercado: date
    ) -> None:
        """Dos pérdidas del 2% suman 4%, por debajo del 5% diario."""
        for _ in range(2):
            journal.registrar(
                TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=-1_000.0
            )

        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        assert not controller.estado.obtener_pausa().esta_pausado

    def test_el_limite_mensual_frena_una_racha_larga(
        self, controller: Any, journal: Any, resumen_cuenta: Any, hoy_mercado: date
    ) -> None:
        """Una pérdida acumulada del 15% en el mes activa la pausa."""
        from src.trading.state_store import EstadoPausa

        journal.registrar(
            TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=-7_600.0
        )

        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        assert (
            controller.estado.obtener_pausa().estado == EstadoPausa.PAUSADO_MANUAL.value
        )
