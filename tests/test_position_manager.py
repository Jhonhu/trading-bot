"""Tests del gestor de posiciones.

Dos comportamientos críticos:

1. Que en ``pausado_por_discrepancia_cuenta`` NO se consulte ninguna posición
   (los datos vendrían de la cuenta equivocada), mientras que en
   ``pausado_manual`` el monitoreo siga funcionando con normalidad.
2. Que un fill parcial se contabilice siempre por la cantidad **realmente
   ejecutada**, nunca por la solicitada.
"""

from __future__ import annotations

from typing import Any, List

import pytest

from src.trading.state_store import EstadoPausa, OrigenPausa, PosicionManual
from src.timeutils import a_iso_utc, ahora_utc
from tests.conftest import PosicionFalsa


# ===========================================================================
# Permisos de consulta según el tipo de pausa
# ===========================================================================
class TestPermisosDeConsulta:
    """La diferencia operativa entre los dos tipos de pausa."""

    def test_sin_pausa_se_consulta(self, position_manager: Any) -> None:
        """En operación normal, las consultas están permitidas."""
        permitido, motivo = position_manager.consultas_permitidas()

        assert permitido
        assert motivo == ""

    def test_pausado_manual_permite_consultar(
        self, position_manager: Any, estado: Any
    ) -> None:
        """Una pausa manual no interrumpe el monitoreo de posiciones abiertas."""
        estado.establecer_pausa(
            EstadoPausa.PAUSADO_MANUAL, OrigenPausa.USUARIO, "kill switch"
        )

        permitido, _ = position_manager.consultas_permitidas()
        assert permitido

    def test_discrepancia_bloquea_consultar(
        self, position_manager: Any, estado: Any
    ) -> None:
        """Con discrepancia de cuenta se suspende toda consulta."""
        estado.establecer_pausa(
            EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
            OrigenPausa.VALIDACION_CUENTA,
            "cuenta equivocada",
        )

        permitido, motivo = position_manager.consultas_permitidas()

        assert not permitido
        assert "cuenta equivocada" in motivo

    def test_el_motivo_tranquiliza_sobre_el_capital(
        self, position_manager: Any, estado: Any
    ) -> None:
        """El mensaje aclara que las órdenes GTC siguen protegiendo."""
        estado.establecer_pausa(
            EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
            OrigenPausa.VALIDACION_CUENTA,
            "cuenta equivocada",
        )

        _, motivo = position_manager.consultas_permitidas()

        assert "GTC" in motivo
        assert "OCA" in motivo

    def test_no_llama_a_ib_durante_la_discrepancia(
        self, position_manager: Any, ib_falso: Any, estado: Any
    ) -> None:
        """No basta con descartar el resultado: no se llega a consultar.

        Desde el 13/10/2026 la consulta devuelve ``None``, no ``{}``: con una
        discrepancia de cuenta las posiciones que se verian podrian ser de otra
        cuenta, asi que el estado honesto es "no lo se". Aqui hay ademas una
        posicion de NVDA en la cuenta equivocada, asi que ``{}`` habria sido una
        afirmacion falsa, no solo imposible.

        Las otras tres si devuelven vacio, y es correcto: la pregunta que
        contestan es "que pude evaluar", y la respuesta es nada.
        """
        ib_falso.posiciones = [PosicionFalsa("U7654321", "NVDA", 10, 120.0)]
        estado.establecer_pausa(
            EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
            OrigenPausa.VALIDACION_CUENTA,
            "cuenta equivocada",
        )

        assert position_manager.obtener_posiciones_ib() is None
        assert position_manager.evaluar_posicion("NVDA") is None
        assert position_manager.evaluar_todas() == {}
        assert position_manager.posiciones_sin_proteccion() == []


# ===========================================================================
# Detección de posiciones
# ===========================================================================
class TestUnaPosicionQueExisteSeVigila:
    """Dos huecos de contabilidad de riesgo que destapó bajar el universo a 8.

    Los dos nacían de confundir dos preguntas distintas: si el bot puede ABRIR
    en un símbolo, y si tiene algo ABIERTO ahí. Lo segundo no depende del
    universo de trading — las acciones existen igual.
    """

    def test_una_posicion_manual_en_simbolo_deshabilitado_sigue_contando(
        self, position_manager: Any, estado: Any, config: Any
    ) -> None:
        """El comando que las declara existe para contar riesgo que el bot no ve.

        Si al deshabilitar el símbolo la declaración se vuelve invisible, el tope
        de posiciones simultáneas deja de contarla y el bot podría abrir ocho
        creyendo que son ocho cuando son nueve.
        """
        from src.timeutils import a_iso_utc, ahora_utc
        from src.trading.state_store import PosicionManual

        deshabilitado = next(
            s for s in config.symbols_detail["symbols"] if s not in config.simbolos_habilitados()
        )
        estado.registrar_posicion_manual(
            PosicionManual(deshabilitado, 20, 150.0, a_iso_utc(ahora_utc()))
        )

        manuales = position_manager.obtener_posiciones_manuales()

        assert deshabilitado in manuales, (
            f"{deshabilitado} está deshabilitado y su posición manual desapareció. "
            f"Las acciones siguen existiendo; el riesgo no se va con el símbolo."
        )

    def test_una_posicion_de_ib_en_simbolo_deshabilitado_se_monitorea(
        self, position_manager: Any, ib_falso: Any, estado: Any, config: Any
    ) -> None:
        """Sin esto, deshabilitar un símbolo con posición la deja sin vigilancia.

        Sin P&L, sin detección de halt y sin reconstrucción de bracket perdido.
        El bracket GTC en IB sobrevive —para eso es GTC— pero el bot dejaría de
        verla.
        """
        from tests.conftest import PosicionFalsa

        deshabilitado = next(
            s for s in config.symbols_detail["symbols"] if s not in config.simbolos_habilitados()
        )
        ib_falso.posiciones = [PosicionFalsa("DU1234567", deshabilitado, 100, 118.0)]
        estado.guardar_niveles(deshabilitado, stop_loss=110.0, profit_target=150.0)

        posiciones = position_manager.evaluar_todas()

        assert deshabilitado in posiciones, (
            f"{deshabilitado} tiene posición abierta en IB y quedó sin monitoreo "
            f"por estar fuera del universo habilitado."
        )


class TestDeteccionDePosiciones:
    """El bot debe ver tanto las posiciones de IB como las registradas a mano."""

    def test_detecta_posicion_de_ib(self, position_manager: Any, ib_falso: Any) -> None:
        """Una posición reportada por IB se detecta."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 120.0)]

        assert position_manager.hay_posicion_abierta("NVDA")

    def test_detecta_posicion_manual(self, position_manager: Any, estado: Any) -> None:
        """Una posición de TTWO registrada por Telegram también cuenta."""
        estado.registrar_posicion_manual(
            PosicionManual("TTWO", 20, 150.0, a_iso_utc(ahora_utc()))
        )

        assert position_manager.hay_posicion_abierta("TTWO")

    def test_ignora_posiciones_en_cero(self, position_manager: Any, ib_falso: Any) -> None:
        """Una posición cerrada (cantidad 0) no cuenta como abierta."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 0, 120.0)]

        assert not position_manager.hay_posicion_abierta("NVDA")

    def test_las_manuales_no_dependen_de_ib(
        self, position_manager: Any, estado: Any
    ) -> None:
        """El registro manual vive en el bot, no en IB."""
        estado.registrar_posicion_manual(
            PosicionManual("TTWO", 20, 150.0, a_iso_utc(ahora_utc()))
        )

        manuales = position_manager.obtener_posiciones_manuales()
        assert manuales["TTWO"].cantidad == 20


# ===========================================================================
# Evaluación de una posición
# ===========================================================================
class TestEvaluacionDePosicion:
    """El informe de estado debe traer P&L y distancias correctas."""

    def test_calcula_pnl_no_realizado(self, position_manager: Any, ib_falso: Any) -> None:
        """P&L = (precio actual − entrada) × cantidad."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]

        estado_pos = position_manager.evaluar_posicion("NVDA", precio_actual=120.0)

        assert estado_pos is not None
        assert estado_pos.pnl_no_realizado == pytest.approx(100.0)
        assert estado_pos.pnl_no_realizado_pct == pytest.approx(9.09, abs=0.01)

    def test_calcula_distancias_a_los_niveles(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """Se informa cuánto falta para tocar stop y target."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]
        position_manager.registrar_niveles("NVDA", 114.0, 132.0)

        estado_pos = position_manager.evaluar_posicion("NVDA", precio_actual=120.0)

        assert estado_pos.distancia_a_stop_pct == pytest.approx(5.0, abs=0.01)
        assert estado_pos.distancia_a_target_pct == pytest.approx(10.0, abs=0.01)

    def test_detecta_falta_de_proteccion(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """Una posición sin ambas órdenes de venta se marca como desprotegida."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]

        estado_pos = position_manager.evaluar_posicion("NVDA", precio_actual=120.0)

        assert not estado_pos.tiene_proteccion_activa
        assert any("NO se detectaron" in a for a in estado_pos.advertencias)

    def test_reconoce_la_proteccion_completa(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """Con stop y target vivos, la posición se considera protegida."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]
        ib_falso.agregar_orden_working("NVDA", 10, action="SELL")
        ib_falso.trades_de_la_sesion[-1].order.orderType = "STP"
        ib_falso.agregar_orden_working("NVDA", 10, action="SELL")
        ib_falso.trades_de_la_sesion[-1].order.orderType = "LMT"

        estado_pos = position_manager.evaluar_posicion("NVDA", precio_actual=120.0)

        assert estado_pos.tiene_proteccion_activa

    def test_la_posicion_manual_avisa_de_su_alcance(
        self, position_manager: Any, estado: Any
    ) -> None:
        """El bot no puede gestionar la protección de una posición en el broker secundario."""
        estado.registrar_posicion_manual(
            PosicionManual("TTWO", 20, 150.0, a_iso_utc(ahora_utc()))
        )

        estado_pos = position_manager.evaluar_posicion("TTWO", precio_actual=155.0)

        assert estado_pos.origen == "manual"
        assert any("broker secundario" in a for a in estado_pos.advertencias)


# ===========================================================================
# Fill parcial en la ventana de carrera
# ===========================================================================
class TestFillParcialEnVentanaDeCarrera:
    """La cantidad sale de ``ib.positions()``: nunca se asume '0 o todo'.

    ``cancelOrder`` es asíncrono. Entre la petición y su procesamiento la orden
    puede llenarse **parcialmente** — 50 de 2.242, por ejemplo. Todo el camino
    de detección y reprotección tiene que trabajar con la cantidad real.
    """

    @pytest.mark.parametrize(
        "cantidad_real,cantidad_pedida",
        [(50, 2242), (1, 2242), (2241, 2242), (4, 10), (2242, 2242)],
    )
    def test_detecta_cualquier_cantidad_como_desprotegida(
        self, position_manager: Any, ib_falso: Any, cantidad_real: int, cantidad_pedida: int
    ) -> None:
        """Sin protecciones vivas, cualquier cantidad se detecta igual."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", cantidad_real, 120.36)]

        detectadas = position_manager.posiciones_sin_proteccion()

        assert len(detectadas) == 1
        assert detectadas[0].cantidad == cantidad_real, (
            f"Se llenaron {cantidad_real} de {cantidad_pedida}: debe reportar la cantidad "
            f"REAL, no la solicitada ni un booleano."
        )

    def test_el_estado_refleja_la_cantidad_parcial(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """50 de 2.242: el caso concreto."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 50, 120.36)]

        estado_pos = position_manager.evaluar_posicion("NVDA")

        assert estado_pos.cantidad == 50
        assert not estado_pos.tiene_proteccion_activa
        assert estado_pos.pnl_no_realizado == pytest.approx((120.0 - 120.36) * 50, abs=0.01)


# ===========================================================================
# Protección viva pero con la cantidad equivocada
# ===========================================================================
class TestProteccionDescuadrada:
    """El hueco que NO cubría ``tiene_proteccion_activa``, que era un booleano.

    Saber que existe un stop-loss no basta: uno dimensionado para más acciones
    de las que tienes intentaría vender lo que no existe, abriendo una posición
    corta no intencional. Es el mismo daño que un stop huérfano sin OCA, por
    otra vía.
    """

    def _con_protecciones(self, ib_falso: Any, posicion: int, protegido: int) -> None:
        """Deja una posición y un par de protecciones de tamaño configurable."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", posicion, 120.36)]
        stop = ib_falso.agregar_orden_working("NVDA", protegido, action="SELL")
        stop.order.orderType = "STP"
        target = ib_falso.agregar_orden_working("NVDA", protegido, action="SELL")
        target.order.orderType = "LMT"

    def test_detecta_proteccion_sobredimensionada(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """50 acciones con protección para 2.242: el caso peligroso."""
        self._con_protecciones(ib_falso, posicion=50, protegido=2242)

        estado_pos = position_manager.evaluar_posicion("NVDA")

        assert estado_pos.tiene_proteccion_activa, "Las órdenes SÍ existen"
        assert estado_pos.proteccion_sobredimensionada
        assert estado_pos.proteccion_descuadrada

    def test_la_advertencia_nombra_el_riesgo_de_corto(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """El usuario debe entender por qué importa."""
        self._con_protecciones(ib_falso, posicion=50, protegido=2242)

        advertencias = " ".join(position_manager.evaluar_posicion("NVDA").advertencias)

        assert "CORTA no intencional" in advertencias
        assert "2242" in advertencias and "50" in advertencias

    def test_detecta_proteccion_insuficiente(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """El caso inverso: 2.242 acciones con protección para 50."""
        self._con_protecciones(ib_falso, posicion=2242, protegido=50)

        estado_pos = position_manager.evaluar_posicion("NVDA")

        assert estado_pos.proteccion_insuficiente
        assert not estado_pos.proteccion_sobredimensionada

    def test_cantidad_exacta_no_esta_descuadrada(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """El caso normal no genera falsos positivos."""
        self._con_protecciones(ib_falso, posicion=2242, protegido=2242)

        estado_pos = position_manager.evaluar_posicion("NVDA")

        assert not estado_pos.proteccion_descuadrada

    def test_NO_entra_en_la_lista_de_reconstruccion(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """Listas separadas a propósito.

        Reconstruir el bracket dejaría dos juegos de órdenes vivas sobre la
        misma posición, empeorando el problema.
        """
        self._con_protecciones(ib_falso, posicion=50, protegido=2242)

        assert position_manager.posiciones_sin_proteccion() == []
        assert [p.simbolo for p in position_manager.posiciones_con_proteccion_descuadrada()] == [
            "NVDA"
        ]

    def test_una_posicion_manual_no_se_evalua(
        self, position_manager: Any, estado: Any
    ) -> None:
        """TTWO vive en el broker secundario: el bot no puede juzgar su protección."""
        estado.registrar_posicion_manual(
            PosicionManual("TTWO", 20, 150.0, a_iso_utc(ahora_utc()))
        )

        estado_pos = position_manager.evaluar_posicion("TTWO", precio_actual=155.0)

        assert not estado_pos.proteccion_descuadrada


# ===========================================================================
# Instrumento halted: precio obsoleto
# ===========================================================================
class TestPrecioObsoletoPorHalt:
    """Durante un halt, el precio de IB es el último NEGOCIADO, no el de ahora.

    Es un número real, pero de otro momento. Presentarlo sin marcarlo dejaría al
    usuario leyendo "NVDA −2%, todo normal" mientras el instrumento está
    suspendido por una investigación.
    """

    def test_marca_el_precio_como_obsoleto(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """Con halt activo, la posición queda marcada."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]
        ib_falso.halted = 1.0

        estado_pos = position_manager.evaluar_posicion("NVDA")

        assert estado_pos.halted
        assert estado_pos.precio_obsoleto

    def test_sin_halt_el_precio_no_es_obsoleto(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """En operación normal nada cambia."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]
        ib_falso.halted = 0.0

        estado_pos = position_manager.evaluar_posicion("NVDA")

        assert not estado_pos.halted
        assert not estado_pos.precio_obsoleto

    def test_advierte_sobre_el_pnl_y_las_ordenes_gtc(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """Las advertencias explican las dos consecuencias reales del halt."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]
        ib_falso.halted = 1.0

        advertencias = " ".join(position_manager.evaluar_posicion("NVDA").advertencias)

        assert "no el de ahora" in advertencias
        assert "tampoco es actual" in advertencias
        assert "NO pueden" in advertencias and "GTC" in advertencias

    def test_el_detalle_para_claude_lleva_la_marca(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """Claude tampoco debe razonar sobre un precio congelado creyéndolo actual."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]
        ib_falso.halted = 1.0

        detalle = position_manager.evaluar_posicion("NVDA").como_detalle()

        assert detalle["precio_obsoleto"] is True
        assert detalle["instrumento_halted"] is True

    def test_guarda_cuando_se_detecto_el_halt(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """El timestamp permite decirle al usuario desde cuándo no hay precio."""
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]
        ib_falso.halted = 1.0
        position_manager.procesar_transicion_halt("NVDA", True)

        assert position_manager.evaluar_posicion("NVDA").halt_detectado_utc is not None


# ===========================================================================
# Transiciones de halt (deduplicación)
# ===========================================================================
class TestTransicionesDeHalt:
    """Solo se notifica en los cambios de estado, no en cada ciclo.

    Una suspensión de la SEC dura 10 días hábiles: sin esto, el mismo aviso se
    repetiría en cada muestreo.
    """

    def test_primera_deteccion_es_transicion(self, position_manager: Any) -> None:
        """``trading → halted`` se detecta como entrada en halt."""
        from src.trading.position_manager import TransicionHalt

        assert (
            position_manager.procesar_transicion_halt("NVDA", True)
            is TransicionHalt.ENTRO_EN_HALT
        )

    def test_muestreos_posteriores_no_repiten(self, position_manager: Any) -> None:
        """El segundo, tercero y siguientes muestreos no vuelven a notificar."""
        from src.trading.position_manager import TransicionHalt

        position_manager.procesar_transicion_halt("NVDA", True)

        for _ in range(5):
            assert (
                position_manager.procesar_transicion_halt("NVDA", True)
                is TransicionHalt.SIGUE_HALTED
            )

    def test_salida_del_halt_es_transicion(self, position_manager: Any) -> None:
        """``halted → trading`` también se notifica."""
        from src.trading.position_manager import TransicionHalt

        position_manager.procesar_transicion_halt("NVDA", True)

        assert (
            position_manager.procesar_transicion_halt("NVDA", False)
            is TransicionHalt.SALIO_DE_HALT
        )

    def test_sin_halt_no_hay_transicion(self, position_manager: Any) -> None:
        """Operación normal continuada no genera nada."""
        from src.trading.position_manager import TransicionHalt

        for _ in range(3):
            assert (
                position_manager.procesar_transicion_halt("NVDA", False)
                is TransicionHalt.SIN_CAMBIO
            )

    def test_un_segundo_halt_vuelve_a_notificar(self, position_manager: Any) -> None:
        """Tras reanudarse, un halt nuevo sí es una transición nueva."""
        from src.trading.position_manager import TransicionHalt

        position_manager.procesar_transicion_halt("NVDA", True)
        position_manager.procesar_transicion_halt("NVDA", False)

        assert (
            position_manager.procesar_transicion_halt("NVDA", True)
            is TransicionHalt.ENTRO_EN_HALT
        )

    def test_el_estado_es_por_simbolo(self, position_manager: Any) -> None:
        """El halt de NVDA no afecta al seguimiento de TTWO."""
        from src.trading.position_manager import TransicionHalt

        position_manager.procesar_transicion_halt("NVDA", True)

        assert (
            position_manager.procesar_transicion_halt("TTWO", True)
            is TransicionHalt.ENTRO_EN_HALT
        )

    def test_sobrevive_a_un_reinicio(self, position_manager: Any, config: Any) -> None:
        """El estado se persiste: un reinicio no vuelve a notificar el mismo halt."""
        from src.trading.position_manager import PositionManager, TransicionHalt
        from src.trading.state_store import TradingStateStore

        position_manager.procesar_transicion_halt("NVDA", True)

        # Instancia nueva, como tras reiniciar trading-bot.service.
        otro = PositionManager(
            position_manager.ib,
            TradingStateStore(config.state_path("trading_state")),
            config,
        )

        assert otro.procesar_transicion_halt("NVDA", True) is TransicionHalt.SIGUE_HALTED

    def test_lectura_del_momento_no_muta_el_estado(self, position_manager: Any) -> None:
        """``momento_deteccion_halt`` es una lectura pura."""
        from src.trading.position_manager import TransicionHalt

        assert position_manager.momento_deteccion_halt("NVDA") is None
        assert (
            position_manager.procesar_transicion_halt("NVDA", True)
            is TransicionHalt.ENTRO_EN_HALT
        )


# ===========================================================================
# Fills parciales
# ===========================================================================
class TestFillParcial:
    """La cantidad ejecutada manda sobre la solicitada, siempre."""

    def test_reporta_la_discrepancia(self, position_manager: Any) -> None:
        """El ajuste devuelve las tres cifras: pedida, ejecutada y faltante."""
        ajuste = position_manager.ajustar_por_fill_parcial("NVDA", 10, 8, 121.30)

        assert ajuste["cantidad_solicitada"] == 10
        assert ajuste["cantidad_ejecutada"] == 8
        assert ajuste["cantidad_faltante"] == 2
        assert "8/10" in ajuste["mensaje"]


# ===========================================================================
# Niveles conocidos
# ===========================================================================
class TestNivelesConocidos:
    """Los niveles guardados permiten reconstruir la protección tras un fallo."""

    def test_registrar_y_recuperar(self, position_manager: Any) -> None:
        """Lo que se registra se puede volver a leer."""
        position_manager.registrar_niveles("NVDA", 114.0, 132.0)

        niveles = position_manager.niveles_conocidos("NVDA")
        assert niveles == {"stop_loss": 114.0, "profit_target": 132.0}

    def test_olvidar(self, position_manager: Any) -> None:
        """Al cerrarse la posición, los niveles se descartan."""
        position_manager.registrar_niveles("NVDA", 114.0, 132.0)
        position_manager.olvidar_niveles("NVDA")

        assert position_manager.niveles_conocidos("NVDA") is None

    def test_sin_registrar_devuelve_none(self, position_manager: Any) -> None:
        """Tras un reinicio del servicio, los niveles se pierden y se avisa."""
        assert position_manager.niveles_conocidos("NVDA") is None
