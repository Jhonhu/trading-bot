"""Tests del ejecutor de órdenes — el módulo con más riesgo de capital.

Cada test de este archivo corresponde a un escenario en el que un fallo
costaría dinero real:

* que el stop-loss y el profit target no queden vinculados por OCA,
* que una orden de protección expire al cierre del día,
* que una posición quede viva sin ninguna red de seguridad,
* que el circuit breaker no frene una racha de fallos de entrada.
"""

from __future__ import annotations

from typing import Any, List

import pytest

from src.compliance.trade_journal import TipoEvento
from src.trading.order_executor import EstadoEjecucion, RechazoDeEntrada


# ===========================================================================
# Detección preventiva de halt
# ===========================================================================
class TestInstrumentoHalted:
    """Un instrumento detenido se detecta ANTES de dimensionar o enviar nada.

    Un halt no llega como código de error: viaja por el canal de datos de
    mercado, como *generic tick 49*. Por eso no se puede detectar inspeccionando
    el rechazo de una orden — hay que preguntarlo antes. Y hay que pedir el tick
    explícitamente: sin pedirlo, ``ticker.halted`` es ``nan`` para siempre.
    """

    def test_NO_se_solicita_el_tick_49(self, ib: Any, ib_falso: Any) -> None:
        """49 es un tickType que se RECIBE, no un genérico que se pueda pedir.

        Verificado contra IBGateway: pedirlo devuelve
        ``Error 321: Incorrect generic tick list of 49`` y mata la suscripción,
        dejando al bot sin precio. Sin precio, el ciclo de análisis se aborta —
        o sea, pedirlo impedía operar.
        """
        ib.consultar_mercado("NVDA")

        assert "49" not in ib_falso.generic_ticks_solicitados, (
            "Pedir el generic tick 49 invalida la petición entera en IB (Error 321) y deja "
            "al bot sin precio."
        )
        assert ib_falso.generic_ticks_solicitados == [""], (
            "Debe pedirse la suscripción estándar, sin genéricos."
        )

    def test_NO_envia_la_orden_si_esta_halted(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """El test central: con halted=1.0 no se envía ninguna orden."""
        ib_falso.halted = 1.0

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado == EstadoEjecucion.BLOQUEADA_POR_HALT.value
        assert not resultado.exito
        assert ib_falso.ordenes_colocadas == [], (
            "No debe salir ni la orden de entrada ni las de protección."
        )

    def test_halted_por_volatilidad_tambien_bloquea(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """El tick 49 devuelve 2 para halts por volatilidad."""
        ib_falso.halted = 2.0

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado == EstadoEjecucion.BLOQUEADA_POR_HALT.value
        assert "volatilidad" in resultado.mensaje

    def test_no_consume_reintentos_ni_abre_el_breaker(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Un halt es exógeno y transitorio: no debe gastar el circuit breaker.

        Si lo gastara, las entradas quedarían bloqueadas mucho después de que el
        halt se hubiera levantado, y hasta que alguien usara /reanudar.
        """
        ib_falso.halted = 1.0

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.intentos_entrada == 0
        assert executor._fallos_consecutivos == 0
        assert not executor.circuito_abierto

    def test_notifica_pero_sin_severidad_critica(
        self, executor: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Se avisa (el silencio parecería una avería) pero no como crítica.

        Marcar como crítico algo que no requiere acción entrenaría al usuario a
        ignorar las alertas críticas — justo lo que no se quiere el día que
        llegue una de verdad.
        """
        ib_falso.halted = 1.0

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert alertas, "No avisar dejaría al usuario pensando que el bot está roto"
        assert not any(critica for _, critica in alertas), (
            "Un halt no requiere ninguna acción del usuario: no es una alerta crítica."
        )
        assert "no hace falta que hagas nada" in alertas[-1][0]

    def test_registra_en_la_bitacora_con_detalle_completo(
        self, executor: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Mismo nivel de detalle que un rechazo de IB, para la auditoría."""
        ib_falso.halted = 1.0

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        eventos = journal.eventos(tipos=[TipoEvento.BLOQUEO_INSTRUMENTO_HALTED])
        assert len(eventos) == 1
        evento = eventos[0]
        assert evento.simbolo == "NVDA"
        assert evento.cantidad == 10
        assert evento.timestamp_utc
        assert evento.detalle["motivo"] == "instrumento halted"
        assert evento.detalle["reintentos_consumidos"] == 0
        assert evento.detalle["circuit_breaker_afectado"] is False
        assert evento.detalle["esta_halted"] is True

    def test_no_halted_deja_pasar_la_orden(self, executor: Any, ib_falso: Any) -> None:
        """Con el tick en 0 la operación procede con normalidad."""
        ib_falso.halted = 0.0

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.exito

    def test_estado_desconocido_NO_bloquea(self, executor: Any, ib_falso: Any) -> None:
        """La decisión más delicada del diseño: ausencia de dato no es un halt.

        El tick 49 falta con frecuencia en datos retrasados y en cuentas paper.
        Bloquear ante su ausencia convertiría un problema de suscripción de datos
        en un kill switch permanente.
        """
        ib_falso.halted = float("nan")

        assert executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0).exito

    def test_menos_uno_tampoco_bloquea(self, executor: Any, ib_falso: Any) -> None:
        """IB usa −1 para 'estado de halt no disponible'."""
        ib_falso.halted = -1.0

        assert executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0).exito

    def test_se_comprueba_en_el_momento_de_ejecutar(
        self, controller: Any, estado: Any, ib_falso: Any, recomendacion_nvda: Any
    ) -> None:
        """Entre la recomendación y el /execute pueden pasar 2 horas.

        Un instrumento que se negociaba con normalidad al generarse la
        recomendación puede estar halted cuando el usuario la aprueba.
        """
        estado.guardar_recomendacion(recomendacion_nvda)
        ib_falso.halted = 1.0

        resultado = controller.ejecutar_recomendacion("NVDA")

        assert not resultado.aceptada
        assert not any(o.action == "BUY" for o in ib_falso.ordenes_colocadas)

    def test_interpretacion_de_los_valores_del_tick(self, ib: Any, ib_falso: Any) -> None:
        """Comprobación directa de la tabla de valores del tick 49."""
        casos = {
            0.0: (True, False),          # conocido, no halted
            1.0: (True, True),           # conocido, halted
            2.0: (True, True),           # conocido, halted por volatilidad
            -1.0: (False, False),        # no disponible
            float("nan"): (False, False),  # nunca llegó
        }

        for valor, (conocido, halted) in casos.items():
            ib_falso.halted = valor
            estado_mercado = ib.consultar_mercado("NVDA")
            assert estado_mercado.halted_conocido is conocido, f"valor {valor}"
            assert estado_mercado.esta_halted is halted, f"valor {valor}"


# ===========================================================================
# Rechazos de negocio de IB
# ===========================================================================
class TestRechazoDeIB:
    """IB comunica los rechazos de negocio de forma ASÍNCRONA, no lanzando.

    Margen insuficiente, instrumento halted o una restricción de compliance no
    hacen fallar ``placeOrder``: la orden queda en ``Cancelled`` y el motivo
    llega por ``errorEvent``.

    Antes eso salía por la rama "no llenada", sin reintentos y sin tocar el
    circuit breaker — justamente el escenario que el breaker debe frenar.
    """

    def test_un_rechazo_agota_los_reintentos(self, executor: Any, ib_falso: Any) -> None:
        """Un rechazo se reintenta las veces configuradas, no una sola."""
        ib_falso.rechazar_entrada = True

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado == EstadoEjecucion.REQUIERE_REVISION_MANUAL.value
        assert resultado.intentos_entrada == 3

    def test_un_rechazo_abre_el_circuit_breaker(self, executor: Any, ib_falso: Any) -> None:
        """El caso que el breaker existe para frenar ahora sí lo abre."""
        ib_falso.rechazar_entrada = True

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert executor.circuito_abierto, (
            "Un margen insuficiente no se arregla solo: reintentar con otro símbolo daría "
            "el mismo error. El breaker debe abrirse."
        )

    def test_el_motivo_de_ib_llega_al_usuario(
        self, executor: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """El mensaje incluye el texto de error que reportó IB.

        Sin esto el usuario solo vería 'estado: Cancelled', que no le dice si
        fue margen, un halt o compliance — y por tanto no sabría qué arreglar.
        """
        ib_falso.rechazar_entrada = True
        ib_falso.error_entrada = (201, "Order rejected - reason: insufficient margin")

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        texto = " ".join(mensaje for mensaje, _ in alertas)
        assert "insufficient margin" in texto
        assert "201" in texto

    def test_el_journal_distingue_rechazo_de_error_de_conexion(
        self, executor: Any, ib_falso: Any, journal: Any
    ) -> None:
        """La bitácora marca si fue un rechazo de IB, para la auditoría."""
        ib_falso.rechazar_entrada = True

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        eventos = journal.eventos(tipos=[TipoEvento.ENTRADA_FALLIDA])
        assert eventos[-1].detalle["rechazo_de_ib"] is True

    def test_no_deja_protecciones_huerfanas_entre_reintentos(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Cada reintento limpia sus órdenes hijas antes de volver a intentar.

        Si no, tres reintentos dejarían seis órdenes de venta vivas en IB sobre
        una posición que no existe.
        """
        ib_falso.rechazar_entrada = True

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        protecciones_colocadas = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        protecciones_canceladas = [o for o in ib_falso.ordenes_canceladas if o.action == "SELL"]
        assert len(protecciones_canceladas) == len(protecciones_colocadas)

    def test_estado_inactive_tambien_cuenta_como_rechazo(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """``Inactive`` es ambiguo en IB, pero tampoco va a ejecutarse."""
        ib_falso.rechazar_entrada = True
        ib_falso.estado_rechazo_entrada = "Inactive"

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert executor.circuito_abierto

    def test_una_orden_viva_sin_llenarse_NO_es_un_rechazo(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Distinción clave: una orden límite que el mercado no alcanzó.

        No hay nada que corregir, así que no se reintenta ni se abre el breaker.
        """
        ib_falso.fill_entrada_cero = True

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado == EstadoEjecucion.NO_LLENADA.value
        assert resultado.intentos_entrada == 1
        assert not executor.circuito_abierto

    def test_la_excepcion_lleva_el_detalle(self, executor: Any, ib_falso: Any) -> None:
        """``RechazoDeEntrada`` conserva símbolo, estado y motivo."""
        ib_falso.rechazar_entrada = True
        ib_falso.error_entrada = (201, "insufficient margin")
        contrato = executor.ib.crear_contrato("NVDA")

        with pytest.raises(RechazoDeEntrada) as capturada:
            executor._intentar_entrada("NVDA", 10, 120.0, 114.0, 132.0, 1)

        assert capturada.value.simbolo == "NVDA"
        assert capturada.value.estado_ib == "Cancelled"
        assert "insufficient margin" in (capturada.value.motivo_ib or "")


# ===========================================================================
# Fallo posterior a un fill confirmado
# ===========================================================================
class TestFalloPosteriorAlFill:
    """Una excepción después de que la entrada se ejecutó NO es un fallo de entrada.

    Si se propagara al bucle de reintentos, el usuario recibiría el mensaje "no
    hay capital expuesto" siendo falso, y el bot reintentaría la compra sobre
    una posición que ya existe.
    """

    def _romper_tras_el_fill(self, executor: Any) -> None:
        """Hace fallar el registro del evento de entrada ejecutada."""
        original = executor.journal.registrar

        def registrar(tipo: Any, *args: Any, **kwargs: Any) -> Any:
            if tipo == TipoEvento.ENTRADA_EJECUTADA:
                raise RuntimeError("disco lleno (simulado)")
            return original(tipo, *args, **kwargs)

        executor.journal.registrar = registrar

    def test_no_se_reintenta_la_compra(self, executor: Any, ib_falso: Any) -> None:
        """No se envía una segunda orden de compra sobre la posición existente."""
        self._romper_tras_el_fill(executor)

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        compras = [o for o in ib_falso.ordenes_colocadas if o.action == "BUY"]
        assert len(compras) == 1, (
            "Reintentar tras un fill confirmado apilaría exposición justo cuando algo ya "
            "está yendo mal."
        )

    def test_no_abre_el_circuit_breaker(self, executor: Any) -> None:
        """La entrada funcionó: el breaker de ENTRADA no debe abrirse."""
        self._romper_tras_el_fill(executor)

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert not executor.circuito_abierto

    def test_reporta_la_cantidad_realmente_ejecutada(self, executor: Any) -> None:
        """El resultado refleja que hay posición abierta."""
        self._romper_tras_el_fill(executor)

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.estado == EstadoEjecucion.REQUIERE_REVISION_MANUAL.value
        assert resultado.cantidad_ejecutada == 10
        assert not resultado.exito

    def test_el_mensaje_NO_dice_que_no_hay_capital_expuesto(self, executor: Any) -> None:
        """La corrección central: no se puede afirmar algo falso sobre dinero real."""
        self._romper_tras_el_fill(executor)

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert "no hay capital expuesto" not in resultado.mensaje.lower()
        assert "HAY CAPITAL EXPUESTO" in resultado.mensaje

    def test_alerta_critica_con_los_niveles_a_verificar(
        self, executor: Any, alertas: List[tuple]
    ) -> None:
        """El usuario recibe los números exactos que debe comprobar en IB."""
        self._romper_tras_el_fill(executor)

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        criticas = [m for m, critica in alertas if critica]
        assert criticas
        assert "114.00" in criticas[-1]
        assert "132.00" in criticas[-1]

    def test_marca_la_posicion_como_desprotegida(self, executor: Any) -> None:
        """Se asume lo pesimista: no se sabe si la protección quedó activa."""
        self._romper_tras_el_fill(executor)

        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert "NVDA" in executor.posiciones_desprotegidas


# ===========================================================================
# Vínculo OCA
# ===========================================================================
class TestVinculoOCA:
    """El stop-loss y el profit target SIEMPRE deben compartir grupo OCA.

    Sin ese vínculo, cuando el profit target se ejecuta (el caso más común en
    un trade exitoso) el stop-loss queda huérfano y vivo en IB. Si el precio
    retrocede y lo toca, IB vendería acciones que ya no existen en la cuenta,
    abriendo una posición CORTA no intencional.
    """

    def test_ambas_hijas_comparten_ocagroup(self, executor: Any, ib_falso: Any) -> None:
        """Las dos órdenes de protección de un bracket comparten ocaGroup."""
        executor.ejecutar_entrada_con_bracket(
            simbolo="NVDA",
            cantidad=10,
            precio_referencia=120.0,
            stop_loss=114.0,
            profit_target=132.0,
        )

        protecciones = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        assert len(protecciones) == 2, "Deben colocarse exactamente dos órdenes de protección"

        stop = next(o for o in protecciones if o.orderType == "STP")
        target = next(o for o in protecciones if o.orderType == "LMT")

        assert stop.ocaGroup, "El stop-loss debe llevar un ocaGroup asignado"
        assert stop.ocaGroup == target.ocaGroup, (
            "Stop-loss y profit target DEBEN compartir el mismo ocaGroup. Sin eso, al "
            "ejecutarse uno el otro quedaría huérfano y podría abrir una posición corta."
        )

    def test_ambas_hijas_usan_ocatype_1(self, executor: Any, ib_falso: Any) -> None:
        """El tipo de OCA debe ser 1 (cancelar la hermana, no reducir su tamaño)."""
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        for orden in [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]:
            assert orden.ocaType == 1, (
                "ocaType debe ser 1. Los tipos 2 y 3 reducen el tamaño de la hermana en vez "
                "de cancelarla, lo que dejaría una orden residual viva."
            )

    def test_un_fill_cancela_la_hermana(self, executor: Any, ib_falso: Any) -> None:
        """Al ejecutarse una protección, la otra queda cancelada.

        La cancelación real la hace el servidor de IB, no el bot. Aquí se
        simula ese comportamiento sobre el ``ocaGroup`` que el bot asignó, que
        es lo único que el bot controla: si el grupo está bien puesto, IB hará
        lo correcto.

        ⚠️ Esta simulación NO sustituye a la validación en paper trading. Antes
        de operar en live hay que confirmar contra un IBGateway real que al
        ejecutarse el profit target el stop-loss desaparece de la lista de
        órdenes abiertas.
        """
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        protecciones = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        target = next(o for o in protecciones if o.orderType == "LMT")
        stop = next(o for o in protecciones if o.orderType == "STP")

        # Simulación del comportamiento OCA del servidor de IB.
        canceladas = [
            o
            for o in protecciones
            if o.ocaGroup == target.ocaGroup and o.orderId != target.orderId
        ]

        assert stop in canceladas, (
            "Al ejecutarse el profit target, el stop-loss debe quedar cancelado por el "
            "vínculo OCA. Si no, quedaría vivo sobre una posición ya cerrada."
        )

    def test_proteccion_sin_padre_tambien_lleva_oca(self, executor: Any, ib_falso: Any) -> None:
        """La protección colocada sin bracket padre también va vinculada.

        Es el caso de un fill parcial o de una reconstrucción de protección:
        ahí no hay orden padre, así que el vínculo OCA explícito es la ÚNICA
        cosa que impide que una orden quede huérfana.
        """
        resultado = executor.asegurar_proteccion(
            simbolo="NVDA",
            cantidad=8,
            precio_entrada=121.30,
            stop_loss=114.0,
            profit_target=132.0,
        )

        assert resultado.colocada
        protecciones = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        assert len({o.ocaGroup for o in protecciones}) == 1
        assert all(o.ocaType == 1 for o in protecciones)

    def test_proteccion_sin_padre_se_transmite(self, executor: Any, ib_falso: Any) -> None:
        """Las protecciones independientes deben transmitirse ambas.

        Este test cubre un bug real y silencioso: si a una orden sin padre se le
        pone ``transmit=False`` esperando que otra la "libere", IB la retiene y
        nunca se activa. En el caso del stop-loss eso significaría una posición
        con profit target pero SIN stop.
        """
        executor.asegurar_proteccion("NVDA", 8, 121.30, 114.0, 132.0)

        protecciones = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        assert all(o.transmit for o in protecciones), (
            "Sin orden padre no existe encadenamiento de transmisión: si transmit=False, "
            "la orden se queda retenida en IB y nunca protege nada."
        )


# ===========================================================================
# TIF diferenciado
# ===========================================================================
class TestOrdenDeEnvioDelBracket:
    """IB exige que los ``orderId`` lleguen en orden CRECIENTE.

    ``ib.bracketOrder()`` preasigna los tres identificadores de golpe
    (``parent=N``, ``takeProfit=N+1``, ``stopLoss=N+2``), así que el orden de
    envío no se puede elegir: lo impone el identificador.

    Enviarlas como N, N+2, N+1 hace que IB rechace la última con
    ``Error 103: Duplicate order id``. Y si esa rechazada era la que llevaba
    ``transmit=True``, el grupo entero nunca se activa: la orden padre se queda
    en ``PendingSubmit`` y el bot no llega a comprar nada.

    Este fallo estuvo en producción y pasó 386 tests porque el doble de IB no
    modelaba el requisito. Ahora sí lo modela.
    """

    def test_las_ordenes_se_envian_con_id_creciente(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """El test que falla si alguien vuelve a reordenar las llamadas."""
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        # `intentos_de_envio` incluye también las rechazadas: si se mirara solo
        # `ordenes_colocadas`, la que llegó fuera de orden no aparecería y la
        # secuencia restante parecería correcta.
        ids = [o.orderId for o in ib_falso.intentos_de_envio]

        assert ids == sorted(ids), (
            f"Los orderId se enviaron fuera de orden: {ids}. IB rechazaría la que llega "
            f"con un identificador menor que otra ya enviada."
        )

    def test_ninguna_orden_se_rechaza_por_id_duplicado(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Comprobación directa del síntoma que veía IB."""
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert ib_falso.ordenes_rechazadas_por_id == [], (
            f"IB rechazó órdenes por identificador: {ib_falso.ordenes_rechazadas_por_id}"
        )

    def test_transmite_la_ultima_que_se_envia(self, executor: Any, ib_falso: Any) -> None:
        """La que activa el grupo tiene que ser la última en llegar.

        Si `transmit=True` va en una que se envía antes, las posteriores quedan
        sin transmitir; si va en una rechazada, no se transmite nada.
        """
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        hijas = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        assert len(hijas) == 2
        assert hijas[-1].transmit is True, "La última hija enviada debe transmitir"
        assert hijas[0].transmit is False, "Las anteriores deben quedar retenidas"

    def test_la_entrada_llega_a_llenarse(self, executor: Any, ib_falso: Any) -> None:
        """El síntoma en producción: sin el arreglo, se quedaba en PendingSubmit."""
        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.exito
        assert resultado.cantidad_ejecutada == 10

    def test_el_doble_detecta_un_envio_fuera_de_orden(self, ib_falso: Any) -> None:
        """Verifica que el propio doble modela el requisito.

        Sin esta comprobación, el resto de tests de esta clase podrían pasar
        porque el doble es permisivo, no porque el código sea correcto.
        """
        from tests.conftest import ContratoFalso

        contrato = ContratoFalso("NVDA")
        bracket = ib_falso.bracketOrder("BUY", 10, 120.0, 132.0, 114.0)

        # Envío deliberadamente fuera de orden: N, N+2, N+1.
        ib_falso.placeOrder(contrato, bracket.parent)
        ib_falso.placeOrder(contrato, bracket.stopLoss)
        trade = ib_falso.placeOrder(contrato, bracket.takeProfit)

        assert ib_falso.ordenes_rechazadas_por_id, "El doble debe rechazar el envío desordenado"
        assert trade.orderStatus.status == "Cancelled"

    def test_una_modificacion_no_se_confunde_con_duplicado(self, ib_falso: Any) -> None:
        """Reenviar con el mismo orderId es una modificación, no una orden nueva."""
        from tests.conftest import ContratoFalso, limit_order_falsa

        contrato = ContratoFalso("NVDA")
        orden = limit_order_falsa("SELL", 10, 132.0)
        ib_falso.placeOrder(contrato, orden)

        orden.totalQuantity = 5
        ib_falso.placeOrder(contrato, orden)

        assert ib_falso.ordenes_rechazadas_por_id == []


class TestTimeInForce:
    """La entrada debe ser DAY y las protecciones GTC, siempre.

    Una protección que expirara al cierre dejaría la posición desnuda ante un
    gap-down de apertura. Este bot mantiene posiciones varios días.
    """

    def test_entrada_es_day(self, executor: Any, ib_falso: Any) -> None:
        """La orden de entrada usa TIF=DAY."""
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)
        entrada = next(o for o in ib_falso.ordenes_colocadas if o.action == "BUY")
        assert entrada.tif == "DAY"

    def test_protecciones_son_gtc(self, executor: Any, ib_falso: Any) -> None:
        """Ambas órdenes de protección usan TIF=GTC."""
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        for orden in [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]:
            assert orden.tif == "GTC", (
                f"La orden de protección {orden.orderType} quedó con TIF={orden.tif}. "
                f"Debe ser GTC: si expirara al cierre, la posición pasaría la noche sin "
                f"stop-loss."
            )

    def test_protecciones_siguen_siendo_gtc_tras_fill_parcial(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Tras un fill parcial, la protección redimensionada sigue siendo GTC.

        Es el punto donde es más fácil que se cuele un DAY por accidente: las
        órdenes se reconstruyen desde cero, fuera del flujo del bracket.
        """
        ib_falso.fill_parcial = 8

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.cantidad_ejecutada == 8
        protecciones = [o for o in ib_falso.ordenes_colocadas if o.action == "SELL"]
        assert protecciones, "Un fill parcial debe recibir protección"
        assert all(o.tif == "GTC" for o in protecciones)
        assert not any(o.tif == "DAY" for o in protecciones)


# ===========================================================================
# Fills parciales
# ===========================================================================
class TestFillParcial:
    """Un fill parcial es capital real y debe quedar protegido de inmediato."""

    def test_usa_la_cantidad_realmente_ejecutada(self, executor: Any, ib_falso: Any) -> None:
        """La protección se dimensiona sobre lo ejecutado, no sobre lo pedido."""
        ib_falso.fill_parcial = 8

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.cantidad_solicitada == 10
        assert resultado.cantidad_ejecutada == 8
        assert resultado.fue_fill_parcial

        protecciones = [
            o
            for o in ib_falso.ordenes_colocadas
            if o.action == "SELL" and o.parentId == 0
        ]
        assert protecciones, "Debe colocarse protección independiente para la parte ejecutada"
        assert all(o.totalQuantity == 8 for o in protecciones), (
            "Proteger 10 acciones cuando solo se compraron 8 dejaría al bot intentando "
            "vender acciones que no tiene."
        )

    def test_alerta_al_usuario_con_la_discrepancia(
        self, executor: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Se avisa por Telegram del fill parcial con las cifras exactas."""
        ib_falso.fill_parcial = 8
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        textos = " ".join(mensaje for mensaje, _ in alertas)
        assert "8/10" in textos
        assert "NVDA" in textos

    def test_remanente_se_cancela_sin_tocar_la_proteccion(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Cancelar el remanente no debe cancelar la protección ya colocada."""
        ib_falso.fill_parcial = 8
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        protecciones_vivas = [
            o
            for o in ib_falso.ordenes_colocadas
            if o.action == "SELL" and o.parentId == 0 and o not in ib_falso.ordenes_canceladas
        ]
        assert len(protecciones_vivas) == 2, (
            "Tras cancelar el remanente deben seguir vivas las dos órdenes de protección "
            "de la parte ejecutada."
        )


# ===========================================================================
# Fallo al colocar la protección — escenario de máximo riesgo
# ===========================================================================
class TestFalloDeProteccion:
    """La entrada se ejecutó pero la protección no se pudo colocar.

    Es el peor escenario del sistema: hay capital real expuesto y CERO
    protección activa. La política confirmada por el usuario es cerrar la
    posición automáticamente tras agotar los reintentos.
    """

    def test_reintenta_el_numero_configurado_de_veces(
        self, executor: Any, ib_falso: Any, config: Any
    ) -> None:
        """Se agotan exactamente los reintentos configurados."""
        ib_falso.fallar_al_colocar_proteccion = True
        maximo = int(
            config.risk["protection_orders"]["protection_order_retry_max_attempts"]
        )

        resultado = executor.asegurar_proteccion("NVDA", 10, 120.0, 114.0, 132.0)

        assert not resultado.colocada
        assert resultado.intentos == maximo

    def test_alerta_critica_en_cada_intento_fallido(
        self, executor: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Cada fallo genera una alerta CRÍTICA, no una sola al final."""
        ib_falso.fallar_al_colocar_proteccion = True
        executor.asegurar_proteccion("NVDA", 10, 120.0, 114.0, 132.0)

        criticas = [mensaje for mensaje, critica in alertas if critica]
        assert len(criticas) >= 5, (
            "Debe alertarse en cada intento fallido, no una sola vez: la posición está "
            "desprotegida mientras tanto."
        )
        assert any("SIN stop-loss" in m or "sin red de seguridad" in m for m in criticas)

    def test_cierra_la_posicion_automaticamente(self, executor: Any, ib_falso: Any) -> None:
        """Tras agotar los reintentos, se cierra la posición con orden de mercado.

        Decisión confirmada por el usuario: se prefiere cerrar una posición
        potencialmente buena antes que dejar capital sin red de seguridad.
        """
        ib_falso.fallar_al_colocar_proteccion = True

        resultado = executor.asegurar_proteccion("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.posicion_cerrada, "La posición debía cerrarse automáticamente"
        ordenes_mercado = [o for o in ib_falso.ordenes_colocadas if o.orderType == "MKT"]
        assert len(ordenes_mercado) == 1
        assert ordenes_mercado[0].action == "SELL"
        assert ordenes_mercado[0].totalQuantity == 10

    def test_registra_el_cierre_en_la_bitacora(
        self, executor: Any, ib_falso: Any, journal: Any
    ) -> None:
        """El cierre automático queda auditado."""
        ib_falso.fallar_al_colocar_proteccion = True
        executor.asegurar_proteccion("NVDA", 10, 120.0, 114.0, 132.0)

        eventos = journal.eventos(tipos=[TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION])
        assert len(eventos) == 1
        assert eventos[0].simbolo == "NVDA"
        assert eventos[0].detalle["motivo"] == "proteccion_no_colocada"

    def test_rechazo_de_ib_tambien_cuenta_como_fallo(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Si IB acepta el envío pero marca la orden como cancelada, es un fallo.

        Un ``placeOrder`` que no lanza excepción no significa que la orden esté
        viva: IB puede aceptarla y rechazarla un instante después.
        """
        ib_falso.rechazar_ordenes_proteccion = True

        resultado = executor.asegurar_proteccion("NVDA", 10, 120.0, 114.0, 132.0)

        assert not resultado.colocada
        assert resultado.posicion_cerrada

    def test_la_posicion_queda_en_la_lista_de_desprotegidas(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Mientras no se resuelva, la posición se marca para alertas repetidas."""
        ib_falso.fallar_al_colocar_proteccion = True
        ib_falso.fill_entrada_cero = False

        # Se desactiva el cierre automático para observar el estado intermedio.
        executor.config.risk["protection_orders"]["auto_close_position_if_protection_fails"] = False
        try:
            executor.asegurar_proteccion("NVDA", 10, 120.0, 114.0, 132.0)
            assert "NVDA" in executor.posiciones_desprotegidas
            assert executor.alertar_posiciones_desprotegidas() == ["NVDA"]
        finally:
            executor.config.risk["protection_orders"][
                "auto_close_position_if_protection_fails"
            ] = True

    def test_proteccion_exitosa_limpia_la_marca(self, executor: Any) -> None:
        """Al colocarse la protección, la posición deja de estar marcada."""
        executor.posiciones_desprotegidas["NVDA"] = {
            "cantidad": 10,
            "precio_entrada": 120.0,
            "stop_loss": 114.0,
            "profit_target": 132.0,
            "intentos": 3,
        }

        resultado = executor.asegurar_proteccion("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.colocada
        assert "NVDA" not in executor.posiciones_desprotegidas


# ===========================================================================
# Circuit breaker de ENTRADA
# ===========================================================================
class TestCircuitBreaker:
    """Tres fallos consecutivos de entrada detienen los intentos.

    Ojo: esto aplica a fallos de ENTRADA, donde NO hay capital expuesto. Por
    eso la política es conservadora, a diferencia del fallo de protección.
    """

    def test_se_abre_tras_los_fallos_configurados(
        self, executor: Any, ib_falso: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tras N fallos consecutivos el circuito queda abierto."""

        def fallar(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("margen insuficiente (simulado)")

        monkeypatch.setattr(ib_falso, "bracketOrder", fallar)

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert not resultado.exito
        assert resultado.estado == EstadoEjecucion.REQUIERE_REVISION_MANUAL.value
        assert executor.circuito_abierto

    def test_circuito_abierto_rechaza_sin_intentar(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Con el circuito abierto no se envía ninguna orden nueva."""
        executor._fallos_consecutivos = 3
        ib_falso.ordenes_colocadas.clear()

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert not resultado.exito
        assert ib_falso.ordenes_colocadas == []

    def test_un_fill_exitoso_reinicia_el_contador(self, executor: Any) -> None:
        """Una entrada que sí se ejecuta limpia el circuit breaker."""
        executor._fallos_consecutivos = 2

        resultado = executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert resultado.exito
        assert executor._fallos_consecutivos == 0

    def test_marca_revision_manual_en_la_bitacora(
        self, executor: Any, ib_falso: Any, journal: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """El agotamiento de reintentos queda registrado para auditoría."""
        monkeypatch.setattr(
            ib_falso, "bracketOrder", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
        )
        executor.ejecutar_entrada_con_bracket("NVDA", 10, 120.0, 114.0, 132.0)

        assert journal.eventos(tipos=[TipoEvento.REQUIERE_REVISION_MANUAL])


# ===========================================================================
# Kill switch: cancelación de órdenes de entrada
# ===========================================================================
class TestCancelacionPorKillSwitch:
    """``/pausar`` cancela entradas pero NUNCA las protecciones."""

    def test_cancela_solo_ordenes_de_compra(self, executor: Any, ib_falso: Any) -> None:
        """Las órdenes de venta (protecciones) se dejan intactas."""
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=0, action="BUY")
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=0, action="SELL")

        canceladas = executor.cancelar_ordenes_de_entrada_working()

        assert len(canceladas) == 1
        assert all(o.action == "BUY" for o in ib_falso.ordenes_canceladas), (
            "Cancelar las protecciones al pausar dejaría el capital desnudo, que es lo "
            "contrario de lo que busca un kill switch."
        )

    def test_reporta_los_fills_parciales_para_protegerlos(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Una entrada con fill parcial se reporta para que reciba protección."""
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=5, precio=121.0)

        canceladas = executor.cancelar_ordenes_de_entrada_working()

        assert canceladas[0]["cantidad_ejecutada"] == 5
        assert canceladas[0]["cantidad_solicitada"] == 10
        assert canceladas[0]["precio_promedio"] == 121.0


# ===========================================================================
# Salvaguarda de símbolos manuales
# ===========================================================================
def test_nunca_ejecuta_un_simbolo_de_solo_sugerencia(
    executor: Any, ib_falso: Any, config: Any
) -> None:
    """Un símbolo en ``manual_suggestion_only`` no puede llegar al mercado.

    Salvaguarda dura contra un error de programación: aunque algo llegara hasta
    aquí, la orden nunca sale.

    El modo se fija aquí en vez de apoyarse en que algún símbolo del universo lo
    tenga. TTWO lo tuvo hasta el 28/09/2026 y este test dependía de ese hecho;
    cuando TTWO pasó a ejecutarse por el bot, la salvaguarda se quedó sin
    cobertura sin que nadie la hubiera tocado. El modo sigue siendo válido y
    sigue protegiendo, así que se sigue probando.
    """
    config.symbols_detail["symbols"]["TTWO"]["execution_mode"] = "manual_suggestion_only"

    with pytest.raises(PermissionError):
        executor.ejecutar_entrada_con_bracket("TTWO", 10, 150.0, 142.0, 165.0)

    assert ib_falso.ordenes_colocadas == []
