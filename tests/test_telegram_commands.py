"""Tests de los comandos de Telegram y del flujo de aprobación.

Cubre las cinco puertas que debe pasar un ``/execute``, la seguridad del
``chat_id``, el throttle de ``/reanalizar`` y el comportamiento del kill switch
—incluida la protección de un fill parcial interrumpido, que es el punto donde
un kill switch mal implementado dejaría capital desnudo.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List

import pytest

from src.notifications.telegram import TelegramCommands, TelegramNotifier
from src.timeutils import a_iso_utc, ahora_utc
from src.trading.state_store import (
    AccionRecomendada,
    EstadoPausa,
    OrigenPausa,
    Recomendacion,
    TipoRecomendacion,
)


# ===========================================================================
# Seguridad: validación del chat_id
# ===========================================================================
class SesionFalsa:
    """Doble de ``requests.Session`` que registra los envíos."""

    def __init__(self) -> None:
        """Inicializa la sesión falsa."""
        self.enviados: List[Dict[str, Any]] = []
        self.codigo = 200

    def post(self, url: str, json: Dict[str, Any], timeout: int = 15) -> Any:
        """Registra el mensaje en vez de enviarlo."""
        self.enviados.append(json)

        class Respuesta:
            status_code = self.codigo
            text = "ok"

        return Respuesta()

    def get(self, url: str, params: Dict[str, Any], timeout: int = 40) -> Any:
        """Devuelve una respuesta vacía: el polling no se usa en estos tests."""

        class Respuesta:
            status_code = 200

            @staticmethod
            def json() -> Dict[str, Any]:
                return {"result": []}

        return Respuesta()


class TestSeguridadChatId:
    """Solo el chat autorizado puede dar órdenes al bot."""

    def _comandos(self, config: Any) -> TelegramCommands:
        """Construye un receptor de comandos con sesión falsa."""
        sesion = SesionFalsa()
        return TelegramCommands(
            config=config,
            notifier=TelegramNotifier(config, sesion=sesion),
            manejadores={"status": lambda args: "ok"},
            sesion=sesion,
        )

    def test_chat_autorizado_se_encola(self, config: Any) -> None:
        """Un mensaje del chat correcto produce un comando encolado."""
        comandos = self._comandos(config)

        comandos._procesar_actualizacion(
            {
                "update_id": 1,
                "message": {"chat": {"id": 987654321}, "text": "/status", "from": {"id": 1}},
            }
        )

        assert comandos.pendientes == 1

    def test_chat_no_autorizado_se_ignora(self, config: Any) -> None:
        """Un mensaje de otro chat no se encola."""
        comandos = self._comandos(config)

        comandos._procesar_actualizacion(
            {
                "update_id": 1,
                "message": {"chat": {"id": 111222333}, "text": "/pausar", "from": {"id": 9}},
            }
        )

        assert comandos.pendientes == 0

    def test_intento_no_autorizado_se_registra_en_el_log(
        self, config: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """El intento queda en el log con nivel WARNING y todo el detalle.

        Es la única forma de enterarse de que el token del bot se filtró.
        """
        comandos = self._comandos(config)

        with caplog.at_level("WARNING"):
            comandos._procesar_actualizacion(
                {
                    "update_id": 1,
                    "message": {
                        "chat": {"id": 111222333},
                        "text": "/execute NVDA",
                        "from": {"id": 999, "username": "atacante"},
                    },
                }
            )

        registro = caplog.text
        assert "INTENTO NO AUTORIZADO" in registro
        assert "111222333" in registro
        assert "atacante" in registro
        assert "/execute NVDA" in registro

    def test_no_se_responde_al_remitente_no_autorizado(self, config: Any) -> None:
        """No se contesta: responder confirmaría que el bot existe."""
        sesion = SesionFalsa()
        comandos = TelegramCommands(
            config=config,
            notifier=TelegramNotifier(config, sesion=sesion),
            manejadores={},
            sesion=sesion,
        )

        comandos._procesar_actualizacion(
            {"update_id": 1, "message": {"chat": {"id": 999}, "text": "/status"}}
        )
        comandos.procesar_pendientes()

        assert sesion.enviados == []


# ===========================================================================
# /execute — las cinco puertas
# ===========================================================================
class TestComandoExecute:
    """``/execute`` solo procede si pasa las cinco validaciones."""

    def test_sin_recomendacion_pendiente(self, controller: Any) -> None:
        """Puerta 1: no hay nada que ejecutar."""
        resultado = controller.ejecutar_recomendacion("NVDA")

        assert not resultado.aceptada
        assert resultado.motivo_rechazo == "sin_recomendacion"
        assert "/reanalizar" in resultado.mensaje

    def test_rechaza_mientras_esta_pausado_manual(
        self, controller: Any, estado: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Puerta 2: una pausa manual bloquea aunque la recomendación siga viva."""
        estado.guardar_recomendacion(recomendacion_nvda)
        controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)

        resultado = controller.ejecutar_recomendacion("NVDA")

        assert not resultado.aceptada
        assert resultado.motivo_rechazo == "pausado"
        assert "/reanudar" in resultado.mensaje

    def test_rechaza_recomendacion_generada_antes_de_la_pausa(
        self, controller: Any, estado: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Una recomendación anterior a la pausa tampoco se ejecuta."""
        estado.guardar_recomendacion(recomendacion_nvda)
        controller.activar_pausa_manual("límite tocado", OrigenPausa.LIMITE_RIESGO)

        assert not controller.ejecutar_recomendacion("NVDA").aceptada

    def test_rechaza_recomendacion_de_estado_actual(
        self, controller: Any, estado: Any
    ) -> None:
        """Puerta 3: un informe de posición abierta no es ejecutable.

        Ejecutarlo apilaría exposición sobre una posición existente.
        """
        estado.guardar_recomendacion(
            Recomendacion.crear(
                simbolo="NVDA",
                tipo=TipoRecomendacion.ESTADO_ACTUAL,
                accion=AccionRecomendada.MANTENER,
                cantidad=0,
                precio_referencia=120.0,
                stop_loss=114.0,
                profit_target=144.0,
                confianza=0.7,
                razonamiento="La posición sigue teniendo sentido.",
                ciclo="lunes_premarket",
                horas_validez=2,
                ejecutable=False,
            )
        )

        resultado = controller.ejecutar_recomendacion("NVDA")

        assert not resultado.aceptada
        assert resultado.motivo_rechazo == "tipo_no_ejecutable"
        assert "apilaría" in resultado.mensaje

    def test_rechaza_simbolo_de_solo_sugerencia(self, controller: Any, estado: Any) -> None:
        """TTWO nunca se ejecuta desde el bot."""
        estado.guardar_recomendacion(
            Recomendacion.crear(
                simbolo="TTWO",
                tipo=TipoRecomendacion.NUEVA_ENTRADA,
                accion=AccionRecomendada.COMPRAR,
                cantidad=20,
                precio_referencia=150.0,
                stop_loss=142.0,
                profit_target=165.0,
                confianza=0.8,
                razonamiento="Buena señal.",
                ciclo="viernes_preanalisis",
                horas_validez=2,
                ejecutable=False,
            )
        )

        resultado = controller.ejecutar_recomendacion("TTWO")

        assert not resultado.aceptada
        assert resultado.motivo_rechazo == "simbolo_manual"
        assert "broker secundario" in resultado.mensaje

    def test_rechaza_recomendacion_expirada(
        self, controller: Any, estado: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Puerta 4: pasadas las 2 horas, la recomendación ya no vale."""
        recomendacion_nvda.valida_hasta_utc = a_iso_utc(ahora_utc() - timedelta(minutes=5))
        estado.guardar_recomendacion(recomendacion_nvda)

        resultado = controller.ejecutar_recomendacion("NVDA")

        assert not resultado.aceptada
        assert resultado.motivo_rechazo == "expirada"

    def test_el_mensaje_de_expiracion_compara_precios(
        self, controller: Any, estado: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Se muestra el precio original frente al actual, y cómo pedir uno nuevo."""
        recomendacion_nvda.valida_hasta_utc = a_iso_utc(ahora_utc() - timedelta(minutes=5))
        estado.guardar_recomendacion(recomendacion_nvda)

        mensaje = controller.ejecutar_recomendacion("NVDA").mensaje

        assert "120.00" in mensaje  # precio de referencia original
        assert "120.00" in mensaje or "Precio ahora" in mensaje
        assert "/reanalizar NVDA" in mensaje

    def test_revalida_los_limites_al_ejecutar(
        self, controller: Any, estado: Any, journal: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Puerta 5: si se tocó un límite mientras esperabas, no se ejecuta.

        Es el escenario real: la recomendación llega a las 15:00, el usuario la
        aprueba a las 16:30, y entre medias otro trade cerró en pérdida y agotó
        el límite diario.
        """
        from src.compliance.trade_journal import TipoEvento

        estado.guardar_recomendacion(recomendacion_nvda)
        journal.registrar(TipoEvento.POSICION_CERRADA, simbolo="TTWO", pnl_realizado=-2_600.0)

        resultado = controller.ejecutar_recomendacion("NVDA")

        assert not resultado.aceptada
        assert resultado.motivo_rechazo == "limite_riesgo"

    def test_ejecucion_exitosa(
        self, controller: Any, estado: Any, ib_falso: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Con todas las puertas superadas, la orden se envía."""
        estado.guardar_recomendacion(recomendacion_nvda)

        resultado = controller.ejecutar_recomendacion("NVDA")

        assert resultado.aceptada
        assert any(o.action == "BUY" for o in ib_falso.ordenes_colocadas)

    def test_la_recomendacion_se_consume(
        self, controller: Any, estado: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Tras ejecutar, la recomendación desaparece: no se puede repetir."""
        estado.guardar_recomendacion(recomendacion_nvda)
        controller.ejecutar_recomendacion("NVDA")

        assert estado.obtener_recomendacion("NVDA") is None

        segundo = controller.ejecutar_recomendacion("NVDA")
        assert not segundo.aceptada
        assert segundo.motivo_rechazo == "sin_recomendacion"


# ===========================================================================
# /skip
# ===========================================================================
def test_skip_descarta_la_recomendacion(
    controller: Any, estado: Any, recomendacion_nvda: Recomendacion
) -> None:
    """``/skip`` borra la recomendación sin ejecutar nada."""
    estado.guardar_recomendacion(recomendacion_nvda)

    mensaje = controller.rechazar_recomendacion("NVDA")

    assert "descartada" in mensaje
    assert estado.obtener_recomendacion("NVDA") is None


# ===========================================================================
# /pausar — kill switch
# ===========================================================================
class TestKillSwitch:
    """``/pausar`` frena entradas nuevas sin desproteger nada."""

    def test_activa_pausado_manual(self, controller: Any, estado: Any) -> None:
        """El estado persistido es ``pausado_manual`` con origen usuario."""
        controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)

        pausa = estado.obtener_pausa()
        assert pausa.estado == EstadoPausa.PAUSADO_MANUAL.value
        assert pausa.origen == OrigenPausa.USUARIO.value

    def test_cancela_ordenes_de_entrada_working(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """Las órdenes de entrada vivas se cancelan de inmediato."""
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=0)

        resultado = controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)

        assert len(resultado.ordenes_canceladas) == 1
        assert "NVDA" in resultado.mensaje

    def test_un_fill_parcial_recibe_su_bracket_gtc_con_oca(
        self, controller: Any, ib_falso: Any, estado: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """El requisito más delicado del kill switch.

        Si al cancelar la orden ya se habían ejecutado 5 de 10 acciones, esas 5
        son una posición real. Deben recibir su stop-loss y profit target
        inmediatamente, vinculados por OCA y con TIF=GTC. Un kill switch que
        dejara esas acciones sin protección sería peor que no tener kill switch.
        """
        estado.guardar_recomendacion(recomendacion_nvda)
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=5, precio=121.0)

        resultado = controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)

        assert "NVDA" in resultado.fills_parciales_protegidos

        protecciones = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        assert len(protecciones) == 2
        assert all(o.totalQuantity == 5 for o in protecciones), (
            "La protección debe cubrir las 5 acciones realmente ejecutadas, no las 10 "
            "solicitadas."
        )
        assert all(o.tif == "GTC" for o in protecciones)
        assert len({o.ocaGroup for o in protecciones}) == 1
        assert all(o.ocaType == 1 for o in protecciones)

    def test_protege_el_fill_parcial_aunque_la_recomendacion_ya_se_consumio(
        self, controller: Any, ib_falso: Any, position_manager: Any
    ) -> None:
        """Caso real: la orden venía de un ``/execute`` y ya no hay recomendación.

        Los niveles se registran antes de enviar la orden justamente para que
        el kill switch pueda encontrarlos en este momento.
        """
        position_manager.registrar_niveles("NVDA", 114.0, 144.0)
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=5, precio=121.0)

        resultado = controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)

        assert "NVDA" in resultado.fills_parciales_protegidos

    def test_alerta_si_no_encuentra_los_niveles(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Sin niveles conocidos, se alerta en vez de fallar en silencio."""
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=5, precio=121.0)

        controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)

        criticas = [m for m, critica in alertas if critica]
        assert any("fill parcial" in m for m in criticas)
        assert any("a mano" in m for m in criticas)

    def test_no_cancela_las_protecciones_existentes(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """Las órdenes de venta se dejan intactas: son la red de seguridad."""
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=0, action="SELL")

        controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)

        assert not any(o.action == "SELL" for o in ib_falso.ordenes_canceladas)


# ===========================================================================
# /reanalizar — throttle
# ===========================================================================
class TestThrottleReanalizar:
    """No más de un reanálisis por símbolo cada 5 minutos."""

    def test_primera_solicitud_permitida(self, controller: Any) -> None:
        """La primera vez siempre se permite."""
        permitido, _, _ = controller.reanalizar("NVDA")
        assert permitido

    def test_segunda_solicitud_inmediata_bloqueada(self, controller: Any) -> None:
        """Una segunda solicitud seguida se rechaza sin llamar a Claude."""
        controller.reanalizar("NVDA")
        permitido, mensaje, resultado = controller.reanalizar("NVDA")

        assert not permitido
        assert resultado is None
        assert "Faltan" in mensaje
        assert "minuto" in mensaje

    def test_el_throttle_es_por_simbolo(self, controller: Any) -> None:
        """Reanalizar NVDA no bloquea reanalizar TTWO."""
        controller.reanalizar("NVDA")
        permitido, _, _ = controller.reanalizar("TTWO")

        assert permitido

    def test_no_reanaliza_durante_discrepancia_de_cuenta(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """Con la cuenta equivocada no se analiza nada."""
        from src.broker.ib_integration import MomentoValidacion

        ib_falso.cuentas = ["U7654321"]
        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        permitido, mensaje, _ = controller.reanalizar("NVDA")

        assert not permitido
        assert "discrepancia" in mensaje.lower()


# ===========================================================================
# /reanudar
# ===========================================================================
def test_reanudar_levanta_la_pausa_manual(controller: Any, estado: Any) -> None:
    """``/reanudar`` devuelve el bot a operación normal."""
    controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)

    mensaje = controller.reanudar()

    assert "reanudada" in mensaje.lower()
    assert not estado.obtener_pausa().esta_pausado


def test_reanudar_sin_pausa_activa(controller: Any) -> None:
    """Reanudar sin pausa activa lo dice claramente."""
    assert "ya estaba" in controller.reanudar()


class TestReanudarReiniciaElCircuitBreaker:
    """``/reanudar`` es la única salida del circuit breaker.

    El breaker se abre SIN activar ninguna pausa. Si el reinicio se hiciera
    después de comprobar "¿hay pausa activa?", /reanudar nunca lo limpiaría, y
    como vive en memoria el bot quedaría sin poder ejecutar entradas hasta que
    alguien reiniciara el servicio.
    """

    def test_reinicia_el_breaker_sin_pausa_activa(self, controller: Any) -> None:
        """Es el caso real: breaker abierto y ninguna pausa."""
        controller.executor._fallos_consecutivos = 3
        assert controller.executor.circuito_abierto

        mensaje = controller.reanudar()

        assert not controller.executor.circuito_abierto
        assert "circuit breaker" in mensaje.lower()

    def test_lo_reinicia_tambien_junto_con_una_pausa(self, controller: Any) -> None:
        """Si hay pausa Y breaker abierto, se limpian los dos."""
        controller.activar_pausa_manual("kill switch", OrigenPausa.USUARIO)
        controller.executor._fallos_consecutivos = 3

        controller.reanudar()

        assert not controller.executor.circuito_abierto
        assert not controller.estado.obtener_pausa().esta_pausado

    def test_execute_vuelve_a_funcionar_tras_reanudar(
        self, controller: Any, estado: Any, ib_falso: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Comprobación de punta a punta: el breaker bloquea y /reanudar libera."""
        controller.executor._fallos_consecutivos = 3
        estado.guardar_recomendacion(recomendacion_nvda)

        bloqueado = controller.ejecutar_recomendacion("NVDA")
        assert not bloqueado.aceptada
        assert "reanudar" in bloqueado.mensaje.lower()

        controller.reanudar()
        estado.guardar_recomendacion(recomendacion_nvda)

        assert controller.ejecutar_recomendacion("NVDA").aceptada

    def test_el_mensaje_recuerda_resolver_la_causa(self, controller: Any) -> None:
        """Reiniciar el breaker no arregla lo que lo abrió."""
        controller.executor._fallos_consecutivos = 3

        mensaje = controller.reanudar()

        assert "volverá a abrirse" in mensaje


class TestTodaAprobacionDejaRastro:
    """Invariante de auditoría: una aprobación SIEMPRE tiene desenlace escrito.

    Si el journal registra `recomendacion_aprobada` y después nada, el fallo es
    invisible. Pasó de verdad: cuatro entradas aprobadas terminaron en
    `PendingSubmit` sin ningún rastro auditable, y solo se descubrió leyendo los
    logs del sistema semanas después.
    """

    # Eventos que cierran el ciclo de una aprobación.
    TERMINALES = {
        "entrada_ejecutada",
        "entrada_parcial",
        "entrada_fallida",
        "entrada_no_llenada",
        "bloqueo_instrumento_halted",
        "cierre_automatico_por_proteccion",
        "requiere_revision_manual",
    }

    def _aprobar(self, controller: Any, estado: Any, recomendacion: Any) -> None:
        """Guarda la recomendación y ejecuta /execute."""
        estado.guardar_recomendacion(recomendacion)
        controller.ejecutar_recomendacion("NVDA")

    def _tiene_desenlace(self, journal: Any) -> bool:
        """Comprueba que tras cada aprobación hay un evento terminal."""
        eventos = journal.eventos()
        aprobaciones = [i for i, e in enumerate(eventos) if e.tipo == "recomendacion_aprobada"]
        if not aprobaciones:
            return True
        for indice in aprobaciones:
            if not any(e.tipo in self.TERMINALES for e in eventos[indice + 1:]):
                return False
        return True

    def test_entrada_no_llenada_deja_rastro(
        self, controller: Any, estado: Any, journal: Any, ib_falso: Any,
        recomendacion_nvda: Recomendacion,
    ) -> None:
        """El hueco original: la orden se envió pero el mercado no llegó."""
        ib_falso.fill_entrada_cero = True

        self._aprobar(controller, estado, recomendacion_nvda)

        eventos = journal.eventos()
        no_llenadas = [e for e in eventos if e.tipo == "entrada_no_llenada"]
        assert len(no_llenadas) == 1, "Sin esto, cuatro fallos pasaron inadvertidos semanas"
        assert no_llenadas[0].detalle["motivo"] == "el mercado no alcanzó el precio límite"
        assert no_llenadas[0].detalle["capital_expuesto"] is False
        assert self._tiene_desenlace(journal)

    def test_rechazo_de_ib_deja_rastro(
        self, controller: Any, estado: Any, journal: Any, ib_falso: Any,
        recomendacion_nvda: Recomendacion,
    ) -> None:
        """Margen insuficiente, halted, compliance."""
        ib_falso.rechazar_entrada = True

        self._aprobar(controller, estado, recomendacion_nvda)

        assert [e for e in journal.eventos() if e.tipo == "entrada_fallida"]
        assert self._tiene_desenlace(journal)

    def test_circuit_breaker_abierto_deja_rastro(
        self, controller: Any, estado: Any, journal: Any,
        recomendacion_nvda: Recomendacion,
    ) -> None:
        """Un rechazo por circuito abierto también es un desenlace."""
        controller.executor._fallos_consecutivos = 3
        estado.guardar_recomendacion(recomendacion_nvda)

        # El breaker bloquea antes de /execute, así que se invoca al ejecutor
        # directamente para ejercitar esa rama concreta.
        controller.executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        fallidas = [e for e in journal.eventos() if e.tipo == "entrada_fallida"]
        assert fallidas
        assert fallidas[-1].detalle["origen"] == "circuito_abierto"

    def test_instrumento_halted_deja_rastro(
        self, controller: Any, estado: Any, journal: Any, ib_falso: Any,
        recomendacion_nvda: Recomendacion,
    ) -> None:
        """Un halt bloquea la entrada, y eso también se audita."""
        ib_falso.halted = 1.0

        self._aprobar(controller, estado, recomendacion_nvda)

        assert [e for e in journal.eventos() if e.tipo == "bloqueo_instrumento_halted"]
        assert self._tiene_desenlace(journal)

    def test_error_inesperado_deja_rastro(
        self, controller: Any, estado: Any, journal: Any,
        recomendacion_nvda: Recomendacion, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Una excepción imprevista no puede dejar la aprobación huérfana."""
        def explotar(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("fallo imprevisto")

        monkeypatch.setattr(
            controller.executor, "ejecutar_entrada_con_bracket", explotar
        )

        self._aprobar(controller, estado, recomendacion_nvda)

        revision = [e for e in journal.eventos() if e.tipo == "requiere_revision_manual"]
        assert revision
        assert revision[-1].detalle["capital_expuesto"] == "desconocido", (
            "Tras un error imprevisto no se puede afirmar que no haya capital expuesto"
        )
        assert self._tiene_desenlace(journal)

    def test_ejecucion_exitosa_deja_rastro(
        self, controller: Any, estado: Any, journal: Any,
        recomendacion_nvda: Recomendacion,
    ) -> None:
        """El camino feliz también cierra el ciclo."""
        self._aprobar(controller, estado, recomendacion_nvda)

        assert [e for e in journal.eventos() if e.tipo == "entrada_ejecutada"]
        assert self._tiene_desenlace(journal)

    def test_bloqueos_de_revalidacion_dejan_rastro(
        self, controller: Any, estado: Any, journal: Any,
        recomendacion_nvda: Recomendacion, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """PDT y riesgo rechazan ANTES de aprobar, pero deben auditarse igual."""
        from src.risk.pdt_checker import ResultadoPDT

        monkeypatch.setattr(
            controller.pdt_checker, "verificar",
            lambda *a, **k: ResultadoPDT(permitido=False, motivo="bloqueo simulado"),
        )
        estado.guardar_recomendacion(recomendacion_nvda)

        controller.ejecutar_recomendacion("NVDA")

        bloqueos = [e for e in journal.eventos() if e.tipo == "bloqueo_pdt"]
        assert bloqueos
        assert bloqueos[-1].detalle["origen"] == "revalidacion_en_execute"


class TestRecuperacionDeFillTardio:
    """La ventana de carrera entre el timeout de fill y el cancel que procesa IB.

    `cancelOrder` es asíncrono: pide la cancelación, no la garantiza. En el
    instante entre la petición y su procesamiento la orden todavía puede
    llenarse — total o parcialmente. Cuando eso pasa, las órdenes de protección
    ya fueron canceladas, así que queda una posición viva y desnuda.
    """

    def _posicion_tardia(self, ib_falso: Any, cantidad: int = 10) -> None:
        """Simula que IB reporta una posición que el bot no esperaba."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", cantidad, 120.36)]
        ib_falso.trades_de_la_sesion = []

    def test_los_niveles_se_conservan_tras_no_llenada(
        self, controller: Any, estado: Any, ib_falso: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Arreglo A: descartarlos impedía toda recuperación automática.

        La justificación original para borrarlos ('el monitoreo creería que hay
        una posición desprotegida') era incorrecta:
        `posiciones_sin_proteccion()` solo itera sobre posiciones que existen de
        verdad en IB.
        """
        ib_falso.fill_entrada_cero = True
        estado.guardar_recomendacion(recomendacion_nvda)

        controller.ejecutar_recomendacion("NVDA")

        assert controller.position_manager.niveles_conocidos("NVDA") == {
            "stop_loss": 114.0,
            "profit_target": 144.0,
        }

    def test_reconstruye_la_proteccion_sola(
        self, controller: Any, estado: Any, ib_falso: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Con los niveles conservados, la tarea periódica se recupera sin ayuda."""
        ib_falso.fill_entrada_cero = True
        estado.guardar_recomendacion(recomendacion_nvda)
        controller.ejecutar_recomendacion("NVDA")

        self._posicion_tardia(ib_falso)
        ib_falso.ordenes_colocadas.clear()
        acciones = controller.tarea_periodica()

        assert acciones["protecciones_rehechas"] == ["NVDA"]
        protecciones = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        assert len(protecciones) == 2
        assert all(o.tif == "GTC" for o in protecciones)
        assert len({o.ocaGroup for o in protecciones}) == 1

    def test_protege_la_cantidad_parcial_real(
        self, controller: Any, estado: Any, ib_falso: Any, recomendacion_nvda: Recomendacion
    ) -> None:
        """Un fill parcial en la ventana de carrera: 4 de 10.

        Nada en la cadena asume '0 o todo': la cantidad sale de `ib.positions()`.
        """
        ib_falso.fill_entrada_cero = True
        estado.guardar_recomendacion(recomendacion_nvda)
        controller.ejecutar_recomendacion("NVDA")

        self._posicion_tardia(ib_falso, cantidad=4)
        ib_falso.ordenes_colocadas.clear()
        controller.tarea_periodica()

        protecciones = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        assert all(o.totalQuantity == 4 for o in protecciones), (
            "Debe proteger las 4 acciones reales, no las 10 solicitadas."
        )

    def test_no_coloca_niveles_incoherentes_con_la_posicion(
        self, controller: Any, ib_falso: Any
    ) -> None:
        """Salvaguarda: unos niveles viejos pueden no valer para esta posición.

        Un stop por encima del precio de entrada se ejecutaría de inmediato.
        """
        from tests.conftest import PosicionFalsa

        controller.position_manager.registrar_niveles("NVDA", 114.0, 132.0)
        # Posición abierta a un precio muy inferior: el stop de 114 quedaría
        # por ENCIMA de la entrada.
        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 100.0)]
        ib_falso.ordenes_colocadas.clear()

        acciones = controller.tarea_periodica()

        assert acciones["protecciones_rehechas"] == []
        assert [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"] == []


class TestAlertaDePosicionSinNiveles:
    """Arreglos B y C: atribución correcta y deduplicación que no silencia."""

    def _sin_niveles(self, ib_falso: Any) -> None:
        """Posición abierta en IB de la que el bot no conoce los niveles."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 120.36)]

    @staticmethod
    def _viajar_a(monkeypatch: pytest.MonkeyPatch, momento: Any) -> None:
        """Fija el reloj en TODOS los módulos que lo consultan.

        Parchear solo `trade_controller.ahora_utc` no basta: `state_store` sella
        con el suyo el instante del último aviso. Si uno avanza y el otro no, el
        throttle siempre ve un intervalo enorme y nunca frena — el test pasaría
        sin comprobar nada.
        """
        import src.trading.state_store as modulo_estado
        import src.trading.trade_controller as modulo_controlador

        for modulo in (modulo_controlador, modulo_estado):
            monkeypatch.setattr(modulo, "ahora_utc", lambda m=momento: m)

    def test_no_afirma_que_hubo_un_reinicio(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Arreglo B: el reinicio es UNA causa posible, no la explicación."""
        self._sin_niveles(ib_falso)

        controller.tarea_periodica()

        mensaje = alertas[-1][0]
        assert "probablemente por un reinicio" not in mensaje
        assert "Causas posibles" in mensaje
        assert "se llenó justo después" in mensaje

    def test_dice_que_hacer(self, controller: Any, ib_falso: Any, alertas: List[tuple]) -> None:
        """Una alerta crítica sin acción concreta no sirve de nada."""
        self._sin_niveles(ib_falso)

        controller.tarea_periodica()

        assert "Qué hacer ahora" in alertas[-1][0]

    def test_no_se_repite_cada_minuto(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Arreglo C: antes salían 390 alertas idénticas por sesión."""
        self._sin_niveles(ib_falso)

        for _ in range(10):  # 10 minutos de tarea_periodica
            controller.tarea_periodica()

        criticas = [m for m, critica in alertas if critica and "SIN protección" in m]
        assert len(criticas) == 1, f"Se esperaba 1 aviso en 10 minutos, hubo {len(criticas)}"

    def test_SI_vuelve_a_avisar_si_el_problema_persiste(
        self, controller: Any, ib_falso: Any, alertas: List[tuple], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """El requisito clave: deduplicar NO es silenciar.

        Hay capital expuesto sin stop-loss. Avisar una sola vez y callar sería
        peor que el ruido: la situación exige acción y sigue sin resolverse.
        """
        from datetime import timedelta
        from src.timeutils import ahora_utc

        self._sin_niveles(ib_falso)
        controller.tarea_periodica()
        assert len([m for m, c in alertas if c]) == 1

        # Avanza el reloj más allá del intervalo de repetición.
        intervalo = int(
            controller.config.risk["protection_orders"][
                "unprotected_position_alert_interval_minutes"
            ]
        )
        self._viajar_a(monkeypatch, ahora_utc() + timedelta(minutes=intervalo + 1))

        controller.tarea_periodica()

        criticas = [m for m, c in alertas if c and "SIN protección" in m]
        assert len(criticas) == 2, "La posición sigue desprotegida: debe volver a avisar"
        assert "Lleva" in criticas[-1], "La repetición debe decir cuánto lleva sin resolverse"

    def test_el_backoff_se_espacia_pero_nunca_calla(self, controller: Any) -> None:
        """Insistente al principio, espaciado después, nunca en silencio."""
        from datetime import timedelta

        base = 2
        tramos = [
            (timedelta(minutes=1), base),
            (timedelta(minutes=10), 5),
            (timedelta(minutes=60), 15),
            (timedelta(hours=5), 30),
            (timedelta(days=2), 30),
        ]

        for transcurrido, esperado in tramos:
            assert controller._intervalo_backoff(transcurrido, base) == esperado

        assert controller._intervalo_backoff(timedelta(days=30), base) > 0, (
            "Por muy viejo que sea el problema, nunca debe dejar de avisar: hay capital "
            "sin protección."
        )

    def test_el_backoff_reduce_el_ruido_de_forma_medible(
        self, controller: Any, ib_falso: Any, alertas: List[tuple], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Una sesión completa sin resolver: de ~390 avisos a unas decenas."""
        from datetime import timedelta
        from src.timeutils import ahora_utc

        self._sin_niveles(ib_falso)
        inicio = ahora_utc()

        for minuto in range(390):  # 6.5 h de sesión, tarea_periodica cada minuto
            self._viajar_a(monkeypatch, inicio + timedelta(minutes=minuto))
            controller.tarea_periodica()

        criticas = [m for m, c in alertas if c and "SIN protección" in m]
        assert 5 <= len(criticas) <= 40, (
            f"Se esperaban unas decenas de avisos en una sesión, hubo {len(criticas)}"
        )

    def test_al_resolverse_se_reinicia_el_aviso(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Si vuelve a ocurrir después, el primer aviso sale de inmediato."""
        self._sin_niveles(ib_falso)
        controller.tarea_periodica()

        ib_falso.posiciones = []  # posición cerrada: problema resuelto
        controller.tarea_periodica()
        alertas.clear()

        self._sin_niveles(ib_falso)  # vuelve a ocurrir
        controller.tarea_periodica()

        assert len([m for m, c in alertas if c and "SIN protección" in m]) == 1


class TestAlertaDeProteccionDescuadrada:
    """La protección existe pero cubre la cantidad equivocada."""

    def _descuadrada(self, ib_falso: Any, posicion: int, protegido: int) -> None:
        """Deja una posición con protección de tamaño distinto."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", posicion, 120.36)]
        stop = ib_falso.agregar_orden_working("NVDA", protegido, action="SELL")
        stop.order.orderType = "STP"
        target = ib_falso.agregar_orden_working("NVDA", protegido, action="SELL")
        target.order.orderType = "LMT"

    def test_alerta_critica_al_sobredimensionar(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """50 acciones con protección para 2.242."""
        self._descuadrada(ib_falso, posicion=50, protegido=2242)

        controller.tarea_periodica()

        criticas = [m for m, c in alertas if c and "MÁS acciones" in m]
        assert len(criticas) == 1
        assert "2192" in criticas[0], "Debe decir cuántas se venderían en corto"
        assert "CORTA no intencional" in criticas[0]

    def test_NO_coloca_ordenes_nuevas(self, controller: Any, ib_falso: Any) -> None:
        """Un bracket nuevo encima dejaría dos juegos vivos."""
        self._descuadrada(ib_falso, posicion=50, protegido=2242)
        ib_falso.ordenes_colocadas.clear()

        acciones = controller.tarea_periodica()

        assert acciones["protecciones_rehechas"] == []
        assert ib_falso.ordenes_colocadas == []

    def test_dice_que_el_bot_no_lo_arregla_solo(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """El usuario no debe quedarse esperando una corrección automática."""
        self._descuadrada(ib_falso, posicion=50, protegido=2242)

        controller.tarea_periodica()

        assert "NO va a corregirlo solo" in alertas[-1][0]

    def test_usa_el_mismo_backoff(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """No repite cada minuto, igual que el resto de alertas persistentes."""
        self._descuadrada(ib_falso, posicion=50, protegido=2242)

        for _ in range(10):
            controller.tarea_periodica()

        assert len([m for m, c in alertas if c and "MÁS acciones" in m]) == 1

    def test_cantidad_correcta_no_alerta(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Sin falsos positivos en el caso normal."""
        self._descuadrada(ib_falso, posicion=2242, protegido=2242)

        controller.tarea_periodica()

        assert not [m for m, c in alertas if "acciones" in m and c]


def test_mensaje_de_no_llenada_no_miente_sobre_la_cancelacion(
    executor: Any, ib_falso: Any
) -> None:
    """La orden se cancela en el acto, no 'al cierre' como decía el texto."""
    ib_falso.fill_entrada_cero = True

    resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

    assert "se cancelará al cierre" not in resultado.mensaje
    assert "cancelación a IB" in resultado.mensaje
    assert "asíncrona" in resultado.mensaje
    assert ib_falso.ordenes_canceladas, "Y efectivamente se cancela ya"


class TestStatusDuranteUnHalt:
    """La condición que hay que garantizar antes de operar en paper.

    ``/status`` NO puede mostrar un P&L calculado sobre un precio congelado como
    si fuera actual.
    """

    def _posicion_halted(self) -> Any:
        """Construye una posición abierta con el instrumento halted."""
        from src.timeutils import a_iso_utc, ahora_utc
        from src.trading.position_manager import EstadoPosicion

        return EstadoPosicion(
            simbolo="NVDA",
            cantidad=10,
            precio_entrada=120.0,
            precio_actual=117.60,  # último negociado antes del halt
            pnl_no_realizado=-24.0,
            pnl_no_realizado_pct=-2.0,
            halted=True,
            halt_detectado_utc=a_iso_utc(ahora_utc()),
        )

    def _texto(self, config: Any, posicion: Any) -> str:
        """Genera la respuesta de /status para una posición dada."""
        from src.trading.state_store import EstadoDePausa

        return TelegramNotifier(config).formatear_status(
            posiciones={"NVDA": posicion},
            posiciones_manuales={},
            resumen_cuenta=None,
            pausa=EstadoDePausa(),
            recomendaciones={},
        )

    def test_NO_muestra_el_pnl_como_si_fuera_actual(self, config: Any) -> None:
        """La condición central: ni la cifra de P&L ni el porcentaje aparecen."""
        texto = self._texto(config, self._posicion_halted())

        assert "-24.00" not in texto and "-24,00" not in texto
        assert "-2.00%" not in texto
        assert "P&L no disponible" in texto

    def test_avisa_desde_cuando_no_hay_precio(self, config: Any) -> None:
        """Formato pedido: 'precio no actualizado desde [hora] — instrumento halted'."""
        texto = self._texto(config, self._posicion_halted())

        assert "INSTRUMENTO HALTED" in texto
        assert "precio no actualizado desde" in texto

    def test_marca_el_ultimo_precio_como_anterior_a_la_suspension(
        self, config: Any
    ) -> None:
        """El número sigue visible, pero etiquetado."""
        texto = self._texto(config, self._posicion_halted())

        assert "117.60" in texto
        assert "NO es el precio de ahora" in texto

    def test_sin_halt_el_pnl_se_muestra_normal(self, config: Any) -> None:
        """La ruta normal no cambia."""
        posicion = self._posicion_halted()
        posicion.halted = False
        posicion.halt_detectado_utc = None

        texto = self._texto(config, posicion)

        assert "-24.00" in texto
        assert "HALTED" not in texto


def test_status_muestra_el_circuit_breaker_abierto(config: Any) -> None:
    """``/status`` reporta el breaker: si no, sería un estado invisible.

    Bloquea las entradas sin activar ninguna pausa, así que sin mostrarlo aquí
    el usuario no tendría forma de enterarse de que existe.
    """
    from src.trading.state_store import EstadoDePausa

    texto = TelegramNotifier(config).formatear_status(
        posiciones={},
        posiciones_manuales={},
        resumen_cuenta=None,
        pausa=EstadoDePausa(),
        recomendaciones={},
        circuito_abierto=True,
    )

    assert "Circuit breaker de entrada ABIERTO" in texto
    assert "/reanudar" in texto


# ===========================================================================
# Envío de mensajes
# ===========================================================================
class TestEnvioDeMensajes:
    """El notificador debe ser robusto: una alerta crítica no puede perderse."""

    def test_reintenta_sin_formato_si_telegram_rechaza_el_markdown(
        self, config: Any
    ) -> None:
        """Un Markdown mal balanceado no debe impedir que llegue la alerta."""

        class SesionQueRechazaMarkdown(SesionFalsa):
            def post(self, url: str, json: Dict[str, Any], timeout: int = 15) -> Any:
                self.enviados.append(json)

                class Respuesta:
                    status_code = 400 if "parse_mode" in json else 200
                    text = "Bad Request: can't parse entities"

                return Respuesta()

        sesion = SesionQueRechazaMarkdown()
        notifier = TelegramNotifier(config, sesion=sesion)

        assert notifier.enviar("Error con guion_bajo suelto", critica=True)
        assert len(sesion.enviados) == 2
        assert "parse_mode" not in sesion.enviados[1]

    def test_divide_mensajes_muy_largos(self, config: Any) -> None:
        """Telegram corta a 4096 caracteres; el mensaje se parte por líneas."""
        sesion = SesionFalsa()
        notifier = TelegramNotifier(config, sesion=sesion)

        notifier.enviar("\n".join(f"línea {i}" for i in range(1000)))

        assert len(sesion.enviados) > 1
        assert all(len(e["text"]) <= 4000 for e in sesion.enviados)
