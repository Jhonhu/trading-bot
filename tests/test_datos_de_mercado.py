"""Pruebas del tipo de dato de mercado y del bloqueo por precio no fiable.

Origen en producción
--------------------
El pre-market del lunes 17/08/2026 corrió entero **sin un solo precio**. IB
respondía:

    Error 10089: Requested market data requires additional subscription for
                 API. ... Delayed market data is available.

Es decir: la cuenta no tiene datos en tiempo real, IB ofrece los diferidos,
pero **no los entrega si no se piden** con ``reqMarketDataType``. El bot nunca
los pedía.

Y lo que convirtió eso en un problema de seguridad, no solo de datos: el ciclo
de análisis **no se detuvo**. Los indicadores técnicos se calculan con datos
HISTÓRICOS, que sí llegan, así que se generó una recomendación completa
(TTWO, 2030 acciones, stop 239.50, target 262.50) cuyos niveles estaban
anclados al cierre del viernes. Para TTWO resultó inocuo porque está en modo
``manual_suggestion_only``, pero NVDA sí es ejecutable por API.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.broker.ib_integration import (
    TIPO_DATO_DIFERIDO,
    TIPO_DATO_EN_VIVO,
    EstadoMercado,
)
from src.compliance.trade_journal import TipoEvento
from src.trading.order_executor import EstadoEjecucion


class TestSolicitudDelTipoDeDato:
    """Sin esta petición, una cuenta sin suscripción se queda sin precio."""

    def test_se_pide_al_conectar(self, ib: Any, ib_falso: Any) -> None:
        ib.conectar(es_reconexion=False)

        assert ib_falso.tipos_de_dato_solicitados == [TIPO_DATO_DIFERIDO]

    def test_se_pide_otra_vez_en_cada_reconexion(self, ib: Any, ib_falso: Any) -> None:
        """El ajuste vive en la sesión de API, no en la cuenta.

        Una reconexión lo devuelve al valor por omisión (en vivo), y sin
        suscripción eso significa quedarse sin precio de nuevo.
        """
        ib.conectar(es_reconexion=False)
        ib.desconectar()
        ib_falso.conectado = False
        ib.conectar()

        assert ib_falso.tipos_de_dato_solicitados == [
            TIPO_DATO_DIFERIDO,
            TIPO_DATO_DIFERIDO,
        ]

    def test_respeta_lo_configurado(self, ib: Any, ib_falso: Any) -> None:
        ib.config.interactive_brokers["market_data_type"] = TIPO_DATO_EN_VIVO

        ib.conectar(es_reconexion=False)

        assert ib_falso.tipos_de_dato_solicitados == [TIPO_DATO_EN_VIVO]


class TestEstadoMercadoConoceElTipoDeDato:
    """El estado tiene que poder decir si el precio es de fiar."""

    def test_refleja_el_tipo_servido_por_ib(self, ib: Any, ib_falso: Any) -> None:
        ib.conectar(es_reconexion=False)
        ib_falso.tipo_dato_servido = TIPO_DATO_DIFERIDO

        estado = ib.consultar_mercado("NVDA", timeout_segundos=0.01)

        assert estado.tipo_dato == TIPO_DATO_DIFERIDO
        assert estado.dato_en_vivo is False
        assert "diferido" in estado.descripcion_tipo_dato

    def test_en_vivo_solo_si_ib_lo_confirma(self) -> None:
        assert EstadoMercado("NVDA", precio=1.0, tipo_dato=TIPO_DATO_EN_VIVO).dato_en_vivo is True
        # Tipo no informado: NO cuenta como en vivo. La asimetría es deliberada,
        # porque de esto depende mandar una orden con dinero.
        assert EstadoMercado("NVDA", precio=1.0, tipo_dato=0).dato_en_vivo is False

    def test_el_tipo_de_dato_queda_en_la_bitacora(self) -> None:
        detalle = EstadoMercado("NVDA", precio=1.0, tipo_dato=TIPO_DATO_DIFERIDO).como_detalle()

        assert detalle["tipo_dato"] == TIPO_DATO_DIFERIDO
        assert detalle["dato_en_vivo"] is False


class TestBloqueoSinPrecioEnVivo:
    """El caso de producción: recomendación con precio del cierre anterior."""

    def test_sin_precio_no_se_envia_ninguna_orden(
        self, executor: Any, ib_falso: Any
    ) -> None:
        ib_falso.precio_mercado = None  # cuenta sin suscripción de datos

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado == EstadoEjecucion.BLOQUEADA_SIN_PRECIO_EN_VIVO.value
        assert not resultado.exito
        assert ib_falso.intentos_de_envio == [], (
            "no debe salir ni la entrada ni las protecciones"
        )

    def test_precio_diferido_tampoco_basta(self, executor: Any, ib_falso: Any) -> None:
        """~15 min de retraso contra un margen de límite del 0,3 %.

        El permiso se fija aquí de forma explícita en lugar de confiar en el
        valor del YAML: hoy está en `true` por una excepción temporal, y una
        prueba que dependa de ese ajuste deja de comprobar lo que dice
        comprobar en cuanto alguien lo cambie.
        """
        executor._config_entrada["allow_execution_with_delayed_price"] = False
        ib_falso.tipo_dato_servido = TIPO_DATO_DIFERIDO

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado == EstadoEjecucion.BLOQUEADA_SIN_PRECIO_EN_VIVO.value
        assert ib_falso.intentos_de_envio == []

    def test_el_bloqueo_no_consume_reintentos_ni_abre_el_breaker(
        self, executor: Any, ib_falso: Any
    ) -> None:
        ib_falso.precio_mercado = None

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.intentos_entrada == 0
        assert executor.circuito_abierto is False

    def test_queda_registrado_en_la_bitacora(
        self, executor: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Todo resultado de un /execute debe dejar rastro auditable."""
        ib_falso.precio_mercado = None

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        eventos = journal.eventos(tipos=[TipoEvento.BLOQUEO_SIN_PRECIO_EN_VIVO])
        assert len(eventos) == 1
        assert eventos[0].simbolo == "NVDA"
        # Con la suscripción rechazada, IB no manda el callback de tipo de dato
        # y el ticker conserva su valor por omisión (1 = en vivo). Lo que delata
        # el problema es la ausencia de precio, no el tipo.
        assert eventos[0].detalle["precio"] is None
        assert "10089" in eventos[0].detalle["motivo_bloqueo"]
        # `motivo` lo aporta el estado de mercado y no debe quedar pisado.
        assert eventos[0].detalle["motivo"] == "estado de halt no disponible"

    def test_se_avisa_como_critica(
        self, executor: Any, ib_falso: Any, alertas: Any
    ) -> None:
        """A diferencia de un halt, esto NO se arregla esperando.

        Un halt es transitorio y ajeno al usuario. Esto requiere una decisión
        suya —contratar datos o cambiar el ajuste— y hasta que la tome el bot no
        puede ejecutar ninguna entrada.
        """
        ib_falso.precio_mercado = None

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        criticas = [texto for texto, critica in alertas if critica]
        assert len(criticas) == 1
        assert "10089" in criticas[0], "el mensaje debe nombrar la causa real"

    def test_el_mensaje_explica_que_los_niveles_vienen_del_historico(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Es el punto que no era obvio y que hay que decirle al usuario."""
        ib_falso.precio_mercado = None

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert "HISTÓRICOS" in resultado.mensaje
        assert "no hay capital expuesto" in resultado.mensaje.lower()


class TestElBloqueoSePuedeAflojar:
    """Configurable, pero cerrado por omisión."""

    def test_con_el_permiso_puesto_la_orden_sale(
        self, executor: Any, ib_falso: Any
    ) -> None:
        ib_falso.tipo_dato_servido = TIPO_DATO_DIFERIDO
        executor.config.risk["order_execution"]["allow_execution_with_delayed_price"] = True

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado != EstadoEjecucion.BLOQUEADA_SIN_PRECIO_EN_VIVO.value
        assert ib_falso.intentos_de_envio, "con el permiso puesto sí debe enviarse"

    def test_sin_precio_alguno_el_permiso_NO_alcanza(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Aflojar el ajuste permite dato diferido, no ausencia de dato.

        Sin ningún precio no hay nada con lo que comprobar que el mercado se
        parece a lo que la recomendación supone.
        """
        ib_falso.precio_mercado = None
        executor.config.risk["order_execution"]["allow_execution_with_delayed_price"] = True

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado == EstadoEjecucion.BLOQUEADA_SIN_PRECIO_EN_VIVO.value
        assert ib_falso.intentos_de_envio == []


class TestElCaminoNormalSigueFuncionando:
    """Guardia de regresión: con dato en vivo nada de esto debe estorbar."""

    def test_con_precio_en_vivo_la_entrada_procede(
        self, executor: Any, ib_falso: Any
    ) -> None:
        assert ib_falso.tipo_dato_servido == TIPO_DATO_EN_VIVO

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado != EstadoEjecucion.BLOQUEADA_SIN_PRECIO_EN_VIVO.value
        assert ib_falso.intentos_de_envio


class TestEjecucionConPrecioDiferido:
    """Excepción temporal aceptada el 17/08/2026 para poder verificar el OCA.

    El bot llevaba semanas sin conseguir un solo fill, así que el vínculo OCA
    —la protección de la que depende todo el diseño— nunca se pudo comprobar
    contra IB real. Se aceptó operar en PAPER con precio diferido, con la
    condición de que esas operaciones queden marcadas y separables.
    """

    @staticmethod
    def _permitir_diferido(executor: Any, ib_falso: Any) -> None:
        """Pone el escenario: permiso concedido y dato diferido.

        Args:
            executor: Ejecutor bajo prueba.
            ib_falso: Doble de IB.
        """
        executor._config_entrada["allow_execution_with_delayed_price"] = True
        ib_falso.tipo_dato_servido = TIPO_DATO_DIFERIDO

    def test_con_permiso_la_orden_sale(self, executor: Any, ib_falso: Any) -> None:
        self._permitir_diferido(executor, ib_falso)

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado != EstadoEjecucion.BLOQUEADA_SIN_PRECIO_EN_VIVO.value
        assert ib_falso.intentos_de_envio, "debía enviarse el bracket"

    def test_el_margen_del_limite_se_amplia_solo_con_dato_diferido(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """0,3 % cubre el p75 de la deriva de 15 min; 0,6 % cubre el p90."""
        self._permitir_diferido(executor, ib_falso)

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 100.0, 95.0, 110.0)
        limite_diferido = ib_falso.intentos_de_envio[0].lmtPrice

        ib_falso.intentos_de_envio.clear()
        ib_falso.tipo_dato_servido = TIPO_DATO_EN_VIVO
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 100.0, 95.0, 110.0)
        limite_en_vivo = ib_falso.intentos_de_envio[0].lmtPrice

        assert limite_diferido == pytest.approx(100.60, abs=0.01)
        assert limite_en_vivo == pytest.approx(100.30, abs=0.01)
        assert limite_diferido > limite_en_vivo, (
            "con dato diferido el techo debe ser más alto, no igual"
        )

    def test_no_es_un_cambio_permanente(self, executor: Any, ib_falso: Any) -> None:
        """Al recuperar el dato en vivo, el margen vuelve solo al estrecho."""
        self._permitir_diferido(executor, ib_falso)
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 100.0, 95.0, 110.0)

        ib_falso.intentos_de_envio.clear()
        ib_falso.tipo_dato_servido = TIPO_DATO_EN_VIVO
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 100.0, 95.0, 110.0)

        assert ib_falso.intentos_de_envio[0].lmtPrice == pytest.approx(100.30, abs=0.01)

    def test_la_bitacora_marca_la_procedencia_del_precio(
        self, executor: Any, ib_falso: Any, journal: Any
    ) -> None:
        self._permitir_diferido(executor, ib_falso)

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        eventos = journal.eventos(tipos=[TipoEvento.ENTRADA_EJECUTADA])
        assert eventos, "la entrada debía quedar registrada"
        detalle = eventos[-1].detalle
        assert detalle["precio_en_vivo"] is False
        assert detalle["excluir_de_metricas"] is True
        assert detalle["tipo_dato_ib"] == TIPO_DATO_DIFERIDO
        assert detalle["antiguedad_estimada_segundos"] == 900
        # La antigüedad NO se puede medir desde la API: si algún día se
        # presenta como dato medido, este aviso tiene que caer con ella.
        assert detalle["antiguedad_es_estimada"] is True
        assert detalle["margen_limite_aplicado_pct"] == pytest.approx(0.6)

    def test_una_entrada_en_vivo_no_queda_marcada(
        self, executor: Any, ib_falso: Any, journal: Any
    ) -> None:
        """La marca debe distinguir, no ponerse a todo."""
        ib_falso.tipo_dato_servido = TIPO_DATO_EN_VIVO

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        detalle = journal.eventos(tipos=[TipoEvento.ENTRADA_EJECUTADA])[-1].detalle
        assert detalle["precio_en_vivo"] is True
        assert detalle["excluir_de_metricas"] is False
        assert "antiguedad_estimada_segundos" not in detalle


class TestSlippageRegistrado:
    """Sin precio pedido y precio pagado no se puede medir nada después."""

    def test_se_registran_referencia_limite_y_fill(
        self, executor: Any, ib_falso: Any, journal: Any
    ) -> None:
        ib_falso.tipo_dato_servido = TIPO_DATO_EN_VIVO
        ib_falso.precio_fill = 121.0

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        detalle = journal.eventos(tipos=[TipoEvento.ENTRADA_EJECUTADA])[-1].detalle
        assert detalle["precio_referencia"] == pytest.approx(120.0)
        assert detalle["precio_limite"] == pytest.approx(120.36, abs=0.01)
        assert detalle["precio_fill"] == pytest.approx(121.0)
        assert detalle["slippage_absoluto"] == pytest.approx(1.0)
        assert detalle["slippage_pct"] == pytest.approx(0.8333, abs=0.001)

    def test_el_signo_del_slippage_distingue_caro_de_barato(
        self, executor: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Positivo = se pagó MÁS caro que la referencia, que es lo que infla
        el riesgo por encima del 2 % previsto."""
        ib_falso.tipo_dato_servido = TIPO_DATO_EN_VIVO
        ib_falso.precio_fill = 119.0

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        detalle = journal.eventos(tipos=[TipoEvento.ENTRADA_EJECUTADA])[-1].detalle
        assert detalle["slippage_pct"] < 0
