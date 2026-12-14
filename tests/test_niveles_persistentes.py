"""Pruebas de la persistencia y autorreparación de los niveles de protección.

Origen en producción
--------------------
Los niveles de stop-loss y profit target vivían **solo en memoria**. El
21/08/2026 se perdieron de dos formas distintas el mismo día, con una posición
real de 2284 acciones de NVDA abierta:

1. Un reinicio del servicio.
2. Un falso cierre —provocado por una lectura de posiciones vacía durante el
   reinicio de IBGateway— que llamó a ``olvidar_niveles`` sobre una posición
   perfectamente viva.

Sin niveles, el bot no puede reconstruir la protección de una posición si esta
desapareciera de IB. Las órdenes GTC ya colocadas seguían protegiendo el
capital, pero la red de respaldo del bot no existía.
"""

from __future__ import annotations

from typing import Any

import pytest


class TestPersistencia:
    """Un reinicio ya no puede borrar los niveles."""

    def test_los_niveles_sobreviven_a_una_instancia_nueva(
        self, config: Any, ib: Any, estado: Any
    ) -> None:
        from src.trading.position_manager import PositionManager

        primero = PositionManager(ib, estado, config)
        primero.registrar_niveles("NVDA", 212.0, 235.5)

        # Otra instancia = lo que ocurre tras `systemctl restart`.
        segundo = PositionManager(ib, estado, config)

        assert segundo.niveles_conocidos("NVDA") == {"stop_loss": 212.0, "profit_target": 235.5}

    def test_olvidar_tambien_persiste(self, config: Any, ib: Any, estado: Any) -> None:
        from src.trading.position_manager import PositionManager

        gestor = PositionManager(ib, estado, config)
        gestor.registrar_niveles("NVDA", 212.0, 235.5)
        gestor.olvidar_niveles("NVDA")

        assert PositionManager(ib, estado, config).niveles_conocidos("NVDA") is None

    def test_sin_niveles_guardados_devuelve_None(
        self, config: Any, ib: Any, estado: Any
    ) -> None:
        from src.trading.position_manager import PositionManager

        assert PositionManager(ib, estado, config).niveles_conocidos("TTWO") is None


class TestAutorreparacion:
    """Los niveles siguen en IB: el stop y el target SON los niveles."""

    @staticmethod
    def _con_protecciones(ib_falso: Any) -> None:
        """Deja en IB un stop y un target vivos para NVDA.

        Args:
            ib_falso: Doble de IB.
        """
        from tests.conftest import ContratoFalso, EstadoOrdenFalso, OrdenFalsa, TradeFalso

        stop = OrdenFalsa("SELL", 2284, "STP", auxPrice=212.0)
        target = OrdenFalsa("SELL", 2284, "LMT", lmtPrice=235.5)
        ib_falso.trades_de_la_sesion = [
            TradeFalso(ContratoFalso("NVDA"), stop, EstadoOrdenFalso("PreSubmitted")),
            TradeFalso(ContratoFalso("NVDA"), target, EstadoOrdenFalso("Submitted")),
        ]

    def test_se_recuperan_de_las_ordenes_vivas(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        self._con_protecciones(ib_falso)

        recuperados = position_manager.recuperar_niveles_desde_ib("NVDA")

        assert recuperados == {"stop_loss": 212.0, "profit_target": 235.5}

    def test_quedan_persistidos_tras_recuperarlos(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        self._con_protecciones(ib_falso)

        position_manager.recuperar_niveles_desde_ib("NVDA")

        assert position_manager.niveles_conocidos("NVDA")["stop_loss"] == 212.0

    def test_con_una_sola_pata_no_se_inventa_la_otra(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """Media protección es justo lo que las alertas deben denunciar, no
        completar con un número inventado."""
        from tests.conftest import ContratoFalso, EstadoOrdenFalso, OrdenFalsa, TradeFalso

        solo_stop = OrdenFalsa("SELL", 2284, "STP", auxPrice=212.0)
        ib_falso.trades_de_la_sesion = [
            TradeFalso(ContratoFalso("NVDA"), solo_stop, EstadoOrdenFalso("PreSubmitted"))
        ]

        assert position_manager.recuperar_niveles_desde_ib("NVDA") is None
        assert position_manager.niveles_conocidos("NVDA") is None

    def test_sin_ordenes_no_recupera_nada(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        ib_falso.trades_de_la_sesion = []

        assert position_manager.recuperar_niveles_desde_ib("NVDA") is None


class TestAutorreparacionEnElCiclo:
    """No basta con que el método exista: tiene que llamarse solo."""

    def test_la_tarea_periodica_repuebla_los_niveles(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """El caso real: NVDA abierta y sin niveles tras el falso cierre."""
        from tests.conftest import (
            ContratoFalso,
            EstadoOrdenFalso,
            OrdenFalsa,
            PosicionFalsa,
            TradeFalso,
        )

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 2284, 217.63)]
        ib_falso.trades_de_la_sesion = [
            TradeFalso(
                ContratoFalso("NVDA"),
                OrdenFalsa("SELL", 2284, "STP", auxPrice=212.0),
                EstadoOrdenFalso("PreSubmitted"),
            ),
            TradeFalso(
                ContratoFalso("NVDA"),
                OrdenFalsa("SELL", 2284, "LMT", lmtPrice=235.5),
                EstadoOrdenFalso("Submitted"),
            ),
        ]
        controller.position_manager.olvidar_niveles("NVDA")

        controller.tarea_periodica()

        assert controller.position_manager.niveles_conocidos("NVDA") == {
            "stop_loss": 212.0,
            "profit_target": 235.5,
        }
