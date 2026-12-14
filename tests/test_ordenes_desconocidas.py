"""'No pude preguntar por las órdenes' no es 'no hay órdenes'.

El 21 y el 23/10/2026, a las 19:45:00 NY —el autorreinicio diario de
IBGateway—, la tarea periódica vio la posición de MSFT y, en el mismo segundo,
una lista de órdenes vacía porque la conexión ya se estaba cayendo. Concluyó
que MSFT había perdido su protección e intentó colocarle un bracket nuevo. Si
la reconexión hubiera ganado la carrera, habría enviado un segundo juego de
ventas encima del que seguía vivo en IB.

Cada prueba de "no reconstruye" va con su pareja de control que SÍ
reconstruye con las órdenes conocidas y vacías: sin ella, un bot que nunca
reconstruyera nada pasaría estas pruebas.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.notifications.telegram import TelegramNotifier
from src.trading.position_manager import EstadoPosicion
from tests.conftest import PosicionFalsa


def _posicion_sin_ordenes(controller: Any, ib_falso: Any) -> None:
    """NVDA abierta en IB, con niveles conocidos y ninguna orden viva."""
    controller.position_manager.registrar_niveles("NVDA", 114.0, 144.0)
    ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 120.0)]
    ib_falso.trades_de_la_sesion = []
    ib_falso.ordenes_colocadas.clear()
    ib_falso.intentos_de_envio.clear()


def _ventas_enviadas(ib_falso: Any) -> list:
    return [o for o in ib_falso.intentos_de_envio if o.action == "SELL"]


def _open_trades_que_falla() -> Any:
    def fallar() -> Any:
        raise ConnectionError("Not connected")

    return fallar


# ===========================================================================
# La primitiva distingue las dos respuestas
# ===========================================================================
class TestLaPrimitivaDistingue:
    def test_sin_conexion_devuelve_None(self, ib: Any, ib_falso: Any) -> None:
        ib_falso.conectado = False
        assert ib.obtener_ordenes_abiertas() is None

    def test_si_la_consulta_lanza_devuelve_None(
        self, ib: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ib_falso, "openTrades", _open_trades_que_falla())
        assert ib.obtener_ordenes_abiertas() is None

    def test_con_conexion_y_sin_ordenes_devuelve_lista_vacia(
        self, ib: Any, ib_falso: Any
    ) -> None:
        """La pareja: ``[]`` sigue existiendo, y significa "IB dice que no hay"."""
        ib_falso.trades_de_la_sesion = []
        resultado = ib.obtener_ordenes_abiertas()
        assert resultado == [] and resultado is not None


# ===========================================================================
# Primera capa: una protección desconocida no es una protección ausente
# ===========================================================================
class TestProteccionDesconocida:
    def test_control_ordenes_conocidas_y_vacias_se_reconstruye(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """Si esto falla, las demás pruebas de la clase no prueban nada."""
        _posicion_sin_ordenes(controller, ib_falso)

        acciones = controller.tarea_periodica()

        assert acciones["protecciones_rehechas"] == ["NVDA"]
        assert len(_ventas_enviadas(ib_falso)) == 2

    def test_la_carrera_del_19_45_no_coloca_bracket(
        self,
        controller: Any,
        ib_falso: Any,
        alertas: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Posición visible, órdenes sin respuesta: el caso exacto de MSFT."""
        _posicion_sin_ordenes(controller, ib_falso)
        monkeypatch.setattr(ib_falso, "openTrades", _open_trades_que_falla())

        acciones = controller.tarea_periodica()

        assert acciones["protecciones_rehechas"] == []
        assert _ventas_enviadas(ib_falso) == []
        assert [m for m, critica in alertas if critica] == []

    def test_el_estado_dice_desconocida_no_ausente(
        self, position_manager: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 120.0)]
        monkeypatch.setattr(ib_falso, "openTrades", _open_trades_que_falla())

        estado = position_manager.evaluar_posicion("NVDA")

        assert estado is not None
        assert estado.proteccion_desconocida is True
        assert estado.tiene_proteccion_activa is False
        assert any("no está CONFIRMADA" in a for a in estado.advertencias)
        assert not any("NO se detectaron" in a for a in estado.advertencias)
        assert position_manager.posiciones_sin_proteccion() == []

    def test_con_respuesta_vacia_no_es_desconocida(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 120.0)]
        ib_falso.trades_de_la_sesion = []

        estado = position_manager.evaluar_posicion("NVDA")

        assert estado.proteccion_desconocida is False
        assert [p.simbolo for p in position_manager.posiciones_sin_proteccion()] == [
            "NVDA"
        ]


# ===========================================================================
# Segunda capa: la conexión cae entre la consulta y el envío
# ===========================================================================
class TestSegundaCapa:
    def test_se_cae_justo_antes_del_envio_no_coloca_nada(
        self,
        controller: Any,
        ib_falso: Any,
        alertas: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """La lista ya dijo "sin protección"; la conexión cae después."""
        _posicion_sin_ordenes(controller, ib_falso)
        original = controller.position_manager.posiciones_sin_proteccion

        def lista_y_se_cae() -> Any:
            # La lista se calcula CON conexión —las órdenes se consultaron y no
            # había ninguna— y la conexión cae en cuanto se devuelve.
            resultado = original()
            ib_falso.conectado = False
            return resultado

        monkeypatch.setattr(
            controller.position_manager, "posiciones_sin_proteccion", lista_y_se_cae
        )

        acciones = controller.tarea_periodica()

        # Sin esto la prueba no prueba nada: la lista tiene que haber visto NVDA.
        assert ib_falso.conectado is False
        assert acciones["protecciones_rehechas"] == []
        assert _ventas_enviadas(ib_falso) == []
        # Lo que se veía en producción: sin esta capa, `asegurar_proteccion`
        # captura el "Not connected", manda el 🚨 CRÍTICO y deja a NVDA en
        # `posiciones_desprotegidas`, que repite la alerta cada 2 minutos.
        assert [m for m, critica in alertas if critica] == []
        assert "NVDA" not in controller.executor.posiciones_desprotegidas

    def test_excepcion_por_desconexion_no_sube(
        self, controller: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _posicion_sin_ordenes(controller, ib_falso)

        def se_cae_al_enviar(**_: Any) -> Any:
            ib_falso.conectado = False
            raise ConnectionError("Not connected")

        monkeypatch.setattr(controller.executor, "asegurar_proteccion", se_cae_al_enviar)

        acciones = controller.tarea_periodica()

        assert acciones["protecciones_rehechas"] == []

    def test_excepcion_con_conexion_si_sube(
        self, controller: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """La pareja: un fallo real de protección sigue siendo una alerta crítica."""
        _posicion_sin_ordenes(controller, ib_falso)

        def falla_de_verdad(**_: Any) -> Any:
            raise RuntimeError("fallo real colocando el bracket")

        monkeypatch.setattr(controller.executor, "asegurar_proteccion", falla_de_verdad)

        with pytest.raises(RuntimeError, match="fallo real"):
            controller.tarea_periodica()


# ===========================================================================
# Los demás llamadores no se rompen con None
# ===========================================================================
class TestLosDemasLlamadores:
    def test_cancelar_ventas_vivas_no_se_da_por_completa(
        self, executor: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Conectado al entrar, pero la consulta no contesta: no es "nada que cancelar"."""
        monkeypatch.setattr(ib_falso, "openTrades", _open_trades_que_falla())

        resultado = executor.cancelar_ventas_vivas_de("NVDA")

        assert resultado.pudo_leer is False
        assert resultado.completa is False

    def test_cancelar_entradas_working_sin_respuesta(
        self, executor: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ib_falso, "openTrades", _open_trades_que_falla())
        assert executor.cancelar_ordenes_de_entrada_working() == []

    def test_cancelar_remanentes_sin_respuesta(
        self, executor: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ib_falso, "openTrades", _open_trades_que_falla())
        assert executor.cancelar_remanentes_de_entrada() == []

    def test_recuperar_niveles_sin_respuesta(
        self, position_manager: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ib_falso, "openTrades", _open_trades_que_falla())
        assert position_manager.recuperar_niveles_desde_ib("NVDA") is None


# ===========================================================================
# /status no grita "NO DETECTADA" por algo que no se pudo mirar
# ===========================================================================
class TestStatus:
    def _texto(self, config: Any, **campos: Any) -> str:
        from src.trading.state_store import EstadoDePausa

        posicion = EstadoPosicion(
            simbolo="NVDA",
            cantidad=10,
            precio_entrada=120.0,
            precio_actual=121.0,
            origen="ib",
            **campos,
        )
        return TelegramNotifier(config).formatear_status(
            posiciones={"NVDA": posicion},
            posiciones_manuales={},
            resumen_cuenta=None,
            pausa=EstadoDePausa(),
            recomendaciones={},
        )

    def test_desconocida_dice_sin_confirmar(self, config: Any) -> None:
        texto = self._texto(config, proteccion_desconocida=True)
        assert "sin confirmar" in texto
        assert "NO DETECTADA" not in texto

    def test_ausente_sigue_diciendo_no_detectada(self, config: Any) -> None:
        texto = self._texto(config)
        assert "NO DETECTADA" in texto
        assert "sin confirmar" not in texto


# ===========================================================================
# La hermana: las órdenes de la SESIÓN (IB.trades()), desde el 26/10/2026
# ===========================================================================
class TestLasOrdenesDeLaSesion:
    """Misma familia: "no pude preguntar" no es "no hay ninguna".

    Aquí la confusión no dañaba —los dos llamadores ya trataban la falta de
    dato hacia el lado seguro—, pero por coincidencia. Estas pruebas fijan que
    lo siga haciendo por diseño.
    """

    def test_sin_conexion_devuelve_None(self, ib: Any, ib_falso: Any) -> None:
        ib_falso.conectado = False
        assert ib.obtener_ordenes_de_la_sesion() is None

    def test_si_la_consulta_lanza_devuelve_None(
        self, ib: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ib_falso, "trades", _open_trades_que_falla())
        assert ib.obtener_ordenes_de_la_sesion() is None

    def test_con_conexion_y_sin_ordenes_devuelve_lista_vacia(
        self, ib: Any, ib_falso: Any
    ) -> None:
        ib_falso.trades_de_la_sesion = []
        resultado = ib.obtener_ordenes_de_la_sesion()
        assert resultado == [] and resultado is not None

    def test_sin_dato_toda_venta_cuenta_viva(
        self, executor: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """La regla que decide si se vende: lo que no consta muerto, vive."""
        monkeypatch.setattr(executor.ib, "obtener_ordenes_de_la_sesion", lambda: None)
        assert executor._ventas_sin_confirmar({7, 8}) == {7, 8}

    def test_sin_dato_ninguna_consta_ejecutada(
        self, executor: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(executor.ib, "obtener_ordenes_de_la_sesion", lambda: None)
        assert executor._ventas_ejecutadas({7, 8}) == []

    def test_cancelar_sin_poder_confirmar_no_se_da_por_completa(
        self, executor: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Conectado, la venta se cancela, pero IB no contesta el estado: no
        se puede afirmar que murió, y el cierre manual no debe vender."""
        from tests.test_cierre_manual import _trade_venta

        ib_falso.trades_de_la_sesion = [_trade_venta(ib_falso, "NVDA", 100, order_id=300)]
        monkeypatch.setattr(executor.ib, "obtener_ordenes_de_la_sesion", lambda: None)

        resultado = executor.cancelar_ventas_vivas_de("NVDA")

        assert resultado.completa is False
        assert resultado.supervivientes == [300]
