"""Pruebas de la detección de posiciones cerradas por Interactive Brokers.

Origen del agujero
------------------
Cuando salta el stop-loss o el profit target, **quien cierra la posición es
IB**, no el bot. Hasta el 21/08/2026 el bot no lo miraba: el tipo de evento
``CIERRE_AUTOMATICO_POR_PROTECCION`` existía y lo consumían los informes, pero
**nadie lo escribía**. El único productor de un cierre en toda la bitácora era
el comando manual ``/ttwo_cerrada``.

Lo que eso arrastraba, todo en silencio:

* El win rate y el P&L del informe leen los cierres de la bitácora, así que
  ninguna operación cerrada por IB entraba en las métricas. La validación de 30
  días se habría construido sobre un conjunto vacío.
* El contador de PDT se alimenta de los cierres registrados: una entrada y
  salida el mismo día no habría contado como *day trade*, que es una protección
  regulatoria.
* Los niveles de stop/target seguían en memoria para una posición inexistente.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict

import pytest

from src.compliance.trade_journal import TipoEvento
from src.trading.reconciliacion import (
    PosicionVista,
    calcular_pnl,
    clasificar_salida,
    detectar_cierres,
)


class TestDeteccionDeCierres:
    """La comparación de dos fotos de posiciones."""

    def test_una_posicion_que_desaparece_es_un_cierre_total(self) -> None:
        previas = {"NVDA": PosicionVista("NVDA", 2284, 217.63, "2026-08-20")}

        cierres = detectar_cierres(previas, actuales={})

        assert len(cierres) == 1
        assert cierres[0].cantidad_cerrada == 2284
        assert cierres[0].cantidad_restante == 0
        assert cierres[0].total is True

    def test_una_posicion_que_encoge_es_un_cierre_parcial(self) -> None:
        previas = {"NVDA": PosicionVista("NVDA", 2284, 217.63)}

        cierres = detectar_cierres(previas, actuales={"NVDA": 1000})

        assert cierres[0].cantidad_cerrada == 1284
        assert cierres[0].cantidad_restante == 1000
        assert cierres[0].total is False

    def test_sin_cambios_no_hay_cierre(self) -> None:
        previas = {"NVDA": PosicionVista("NVDA", 2284, 217.63)}

        assert detectar_cierres(previas, actuales={"NVDA": 2284}) == []

    def test_un_aumento_no_es_un_cierre(self) -> None:
        """Una entrada nueva ya la registra el ejecutor al enviarla."""
        previas = {"NVDA": PosicionVista("NVDA", 100, 217.63)}

        assert detectar_cierres(previas, actuales={"NVDA": 200}) == []

    def test_un_simbolo_nuevo_no_genera_nada(self) -> None:
        assert detectar_cierres({}, actuales={"TTWO": 500}) == []


class TestClasificacionDeSalida:
    """Deducir por qué pata se salió, comparando precios."""

    def test_cerca_del_stop_es_stop(self) -> None:
        assert clasificar_salida(211.90, stop_loss=212.0, profit_target=235.5) == "stop_loss"

    def test_cerca_del_target_es_target(self) -> None:
        assert clasificar_salida(235.60, stop_loss=212.0, profit_target=235.5) == "profit_target"

    def test_sin_precio_no_se_inventa_una_causa(self) -> None:
        assert clasificar_salida(None, stop_loss=212.0, profit_target=235.5) == "desconocida"

    def test_sin_niveles_conocidos_tampoco(self) -> None:
        assert clasificar_salida(220.0, stop_loss=None, profit_target=None) == "desconocida"


class TestCalculoDePnl:
    """Un P&L inventado falsearía el win rate."""

    def test_ganancia(self) -> None:
        assert calcular_pnl(217.63, 235.5, 100) == pytest.approx(1787.0, abs=0.01)

    def test_perdida(self) -> None:
        assert calcular_pnl(217.63, 212.0, 100) == pytest.approx(-563.0, abs=0.01)

    def test_sin_precio_de_salida_devuelve_None_y_no_cero(self) -> None:
        """Cero significaría "cerró en tablas", que es una afirmación distinta."""
        assert calcular_pnl(217.63, None, 100) is None


def _preparar(controller: Any, ib_falso: Any, cantidad: float, precio_medio: float) -> None:
    """Deja una posición abierta y su foto guardada, como en un ciclo previo.

    Args:
        controller: Orquestador bajo prueba.
        ib_falso: Doble de IB.
        cantidad: Acciones de la posición.
        precio_medio: Coste medio.
    """
    from tests.conftest import PosicionFalsa

    ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", int(cantidad), precio_medio)]
    controller.reconciliar_posiciones()  # primera pasada: solo toma la foto


def _confirmar(controller: Any) -> Any:
    """Corre dos ciclos: un cierre necesita confirmarse para darse por bueno.

    Args:
        controller: Orquestador bajo prueba.

    Returns:
        Lo que devuelva la segunda pasada, que es la que confirma.
    """
    controller.reconciliar_posiciones()
    return controller.reconciliar_posiciones()


class TestRegistroDelCierre:
    """El cierre tiene que dejar rastro auditable, no solo un aviso."""

    def test_la_primera_pasada_solo_toma_la_foto(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Sin foto previa no se puede afirmar que algo se cerró."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 2284, 217.63)]

        assert controller.reconciliar_posiciones() == []
        assert journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]) == []

    def test_un_cierre_queda_en_la_bitacora(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        from tests.conftest import EjecucionFalsa, FillFalso, ContratoFalso

        _preparar(controller, ib_falso, 2284, 217.63)
        controller.position_manager.registrar_niveles("NVDA", 212.0, 235.5)
        ib_falso.posiciones = []
        ib_falso.ejecuciones = [
            FillFalso(ContratoFalso("NVDA"), EjecucionFalsa("SLD", 2284, 235.5, orderId=66))
        ]

        assert _confirmar(controller) == ["NVDA"]

        eventos = journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION])
        assert len(eventos) == 1
        evento = eventos[0]
        assert evento.simbolo == "NVDA"
        assert evento.cantidad == 2284
        assert evento.precio == pytest.approx(235.5)
        assert evento.pnl_realizado == pytest.approx((235.5 - 217.63) * 2284, abs=1)
        assert evento.detalle["causa"] == "profit_target"
        assert evento.detalle["excluir_de_metricas"] is False

    def test_sin_precio_de_salida_se_registra_pero_fuera_de_las_metricas(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Registrarlo vale mucho más que el silencio; inventar el P&L, no."""
        _preparar(controller, ib_falso, 2284, 217.63)
        ib_falso.posiciones = []
        ib_falso.ejecuciones = []  # el bot se reinició después del cierre

        _confirmar(controller)

        detalle = journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION])[0].detalle
        assert detalle["precio_desconocido"] is True
        assert detalle["excluir_de_metricas"] is True
        assert detalle["causa"] == "desconocida"

    def test_se_avisa_por_telegram(
        self, controller: Any, ib_falso: Any, alertas: Any
    ) -> None:
        from tests.conftest import EjecucionFalsa, FillFalso, ContratoFalso

        _preparar(controller, ib_falso, 2284, 217.63)
        controller.position_manager.registrar_niveles("NVDA", 212.0, 235.5)
        ib_falso.posiciones = []
        ib_falso.ejecuciones = [
            FillFalso(ContratoFalso("NVDA"), EjecucionFalsa("SLD", 2284, 212.0, orderId=67))
        ]
        alertas.clear()

        _confirmar(controller)

        assert len(alertas) == 1
        texto, critica = alertas[0]
        assert "NVDA" in texto
        assert "stop-loss" in texto
        assert critica is False, "un cierre esperado no es una emergencia"

    def test_no_se_repite_en_la_siguiente_pasada(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """La foto se actualiza siempre, así que el cierre se registra una vez."""
        _preparar(controller, ib_falso, 2284, 217.63)
        ib_falso.posiciones = []

        _confirmar(controller)
        controller.reconciliar_posiciones()
        controller.reconciliar_posiciones()

        assert len(journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION])) == 1

    def test_un_cierre_total_olvida_los_niveles(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """Si no, el bot seguiría creyendo que hay algo que proteger."""
        _preparar(controller, ib_falso, 2284, 217.63)
        controller.position_manager.registrar_niveles("NVDA", 212.0, 235.5)
        ib_falso.posiciones = []

        _confirmar(controller)

        assert controller.position_manager.niveles_conocidos("NVDA") is None

    def test_un_cierre_parcial_conserva_los_niveles(
        self, controller: Any, ib_falso: Any
    ) -> None:
        from tests.conftest import PosicionFalsa

        _preparar(controller, ib_falso, 2284, 217.63)
        controller.position_manager.registrar_niveles("NVDA", 212.0, 235.5)
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 1000, 217.63)]

        _confirmar(controller)

        assert controller.position_manager.niveles_conocidos("NVDA") is not None


class TestSalvaguardas:
    """Lo que la reconciliación NO debe hacer."""

    def test_con_discrepancia_de_cuenta_no_se_consulta_nada(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Las posiciones que se verían podrían ser de otra cuenta."""
        from src.trading.state_store import EstadoPausa, OrigenPausa

        _preparar(controller, ib_falso, 2284, 217.63)
        ib_falso.posiciones = []
        controller.estado.establecer_pausa(
            EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
            OrigenPausa.VALIDACION_CUENTA,
            "cuenta equivocada",
            {},
        )

        assert controller.reconciliar_posiciones() == []
        assert journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]) == []

    def test_la_foto_persiste_para_sobrevivir_a_un_reinicio(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """El caso que la memoria no cubre: el bot se reinicia con la posición
        abierta y esta se cierra antes del siguiente arranque."""
        _preparar(controller, ib_falso, 2284, 217.63)

        guardadas = controller.estado.leer_posiciones_vistas()

        assert "NVDA" in guardadas
        assert guardadas["NVDA"]["cantidad"] == 2284


class TestCableadoEnElCicloPeriodico:
    """No basta con que el método exista: tiene que llamarse cada minuto."""

    def test_la_tarea_periodica_reconcilia(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Sin esto, quitar la llamada del ciclo dejaría la reconciliación
        muerta en producción sin que ninguna prueba se enterara."""
        _preparar(controller, ib_falso, 2284, 217.63)
        ib_falso.posiciones = []
        controller.tarea_periodica()  # primera observación

        acciones = controller.tarea_periodica()

        assert acciones["cierres_detectados"] == ["NVDA"]
        assert len(journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION])) == 1

    def test_reconcilia_ANTES_de_avisar_de_posiciones_sin_proteccion(
        self, controller: Any, ib_falso: Any, alertas: Any
    ) -> None:
        """El orden importa: una posición recién cerrada no puede generar una
        alerta crítica de "posición sin protección"."""
        _preparar(controller, ib_falso, 2284, 217.63)
        ib_falso.posiciones = []
        ib_falso.ordenes_abiertas = []
        alertas.clear()

        controller.tarea_periodica()
        controller.tarea_periodica()

        criticas = [texto for texto, critica in alertas if critica]
        assert criticas == [], f"no debía haber alertas críticas, hubo: {criticas}"


class TestFechaDeApertura:
    """El contador de PDT es regulatorio: sus datos tienen que ser ciertos."""

    def test_se_toma_de_la_bitacora_y_no_del_dia_en_que_se_vio(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """La primera vez que el bot ve una posición NO es cuando se abrió.

        Pasó de verdad: al desplegar la reconciliación con una posición ya
        viva desde el día anterior, la foto registró "hoy" como apertura. Si
        hubiera cerrado ese mismo día se habría marcado como day trade sin
        serlo.
        """
        from tests.conftest import PosicionFalsa

        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=2284,
            precio=217.63,
            momento=datetime(2026, 8, 20, 14, 0, tzinfo=timezone.utc),
        )
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 2284, 217.63)]

        controller.reconciliar_posiciones()

        guardada = controller.estado.leer_posiciones_vistas()["NVDA"]["fecha_apertura"]
        assert guardada == "2026-08-20", "debe venir de la entrada, no del día en que se vio"

    def test_sin_entrada_registrada_se_cae_a_hoy(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """Una posición abierta a mano fuera del bot no tiene entrada en la
        bitácora. Se usa hoy y se avisa en el log."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "TTWO", 100, 240.0)]

        controller.reconciliar_posiciones()

        guardada = controller.estado.leer_posiciones_vistas()["TTWO"]["fecha_apertura"]
        assert guardada == controller.position_manager.fecha_mercado_actual().isoformat()


class TestFalsoPositivoPorDesconexion:
    """Regresión del incidente del 21/08/2026, 19:45:28 NY.

    Durante el reinicio diario de IBGateway la consulta de posiciones devolvió
    vacío por no haber conexión, y el bot registró y notificó el cierre de 2284
    acciones de NVDA que seguían perfectamente abiertas.

    "No pude preguntar" llegaba como el mismo diccionario vacío que "IB dice
    que no hay posiciones".
    """

    def test_sin_conexion_no_se_declara_ningun_cierre(
        self, controller: Any, ib_falso: Any, journal: Any, alertas: Any
    ) -> None:
        _preparar(controller, ib_falso, 2284, 217.63)
        ib_falso.posiciones = []
        ib_falso.conectado = False  # IBGateway reiniciándose
        alertas.clear()

        assert controller.reconciliar_posiciones() == []
        assert journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]) == []
        assert alertas == [], "una alerta falsa destruye la utilidad del canal"

    def test_un_parpadeo_de_un_solo_ciclo_no_cuenta(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Aunque haya conexión, una lectura vacía aislada no es un cierre."""
        from tests.conftest import PosicionFalsa

        _preparar(controller, ib_falso, 2284, 217.63)

        ib_falso.posiciones = []          # parpadeo
        assert controller.reconciliar_posiciones() == []

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 2284, 217.63)]
        controller.reconciliar_posiciones()

        assert journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]) == []

    def test_un_cierre_real_se_confirma_en_el_segundo_ciclo(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Retrasar la detección un minuto no cuesta nada en swing trading;
        avisar de un cierre falso, sí."""
        _preparar(controller, ib_falso, 2284, 217.63)
        ib_falso.posiciones = []

        assert controller.reconciliar_posiciones() == []   # primera observación
        assert controller.reconciliar_posiciones() == ["NVDA"]  # confirmada

        assert len(journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION])) == 1

    def test_una_desconexion_borra_la_confirmacion_pendiente(
        self, controller: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Si no, la lectura vacía de antes de la caída confirmaría la de
        después, que es el mismo falso positivo con un paso más."""
        _preparar(controller, ib_falso, 2284, 217.63)

        ib_falso.posiciones = []
        controller.reconciliar_posiciones()      # primera observación vacía

        ib_falso.conectado = False
        controller.reconciliar_posiciones()      # caída: limpia lo pendiente

        ib_falso.conectado = True
        assert controller.reconciliar_posiciones() == []
        assert journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]) == []


class TestReparacionDeLaFechaDeApertura:
    """La bitácora manda sobre la foto.

    El 21/08/2026 un falso cierre sacó NVDA de la foto y el ciclo siguiente la
    volvió a dar de alta con la fecha de ESE día en vez de la de su entrada
    real. Consultar la bitácora solo al dar de alta un símbolo nuevo no arregla
    las fechas que ya se guardaron mal.
    """

    def test_una_fecha_equivocada_se_corrige_al_arrancar(
        self, controller: Any, ib_falso: Any
    ) -> None:
        from tests.conftest import PosicionFalsa

        controller.journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=2284,
            precio=217.63,
            momento=datetime(2026, 8, 20, 14, 0, tzinfo=timezone.utc),
        )
        controller.estado.guardar_posiciones_vistas(
            {"NVDA": {"cantidad": 2284.0, "precio_entrada": 217.63, "fecha_apertura": "2026-08-21"}}
        )
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 2284, 217.63)]

        controller.reconciliar_posiciones()  # primer ciclo: repara

        guardada = controller.estado.leer_posiciones_vistas()["NVDA"]["fecha_apertura"]
        assert guardada == "2026-08-20"

    def test_sin_entrada_en_la_bitacora_se_conserva_lo_guardado(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """Sustituirlo por la fecha de hoy sería un dato peor que el que había."""
        from tests.conftest import PosicionFalsa

        controller.estado.guardar_posiciones_vistas(
            {"TTWO": {"cantidad": 100.0, "precio_entrada": 240.0, "fecha_apertura": "2026-08-18"}}
        )
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "TTWO", 100, 240.0)]

        controller.reconciliar_posiciones()

        guardada = controller.estado.leer_posiciones_vistas()["TTWO"]["fecha_apertura"]
        assert guardada == "2026-08-18"
