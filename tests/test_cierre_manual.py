"""Pruebas del cierre manual de posiciones (`/cerrar`).

La secuencia obligatoria es cancelar las dos patas de protección, verificar que
se fueron, y solo entonces vender. El orden inverso —vender con una pata viva—
deja una orden SELL contra una posición en cero: si se llena, la cuenta queda
CORTA. Es el escenario de `ORDER_MANAGEMENT_GUIDE.md` sección 2.

No se puede modificar una pata en su sitio: IB responde `Error 10326: OCA group
revision is not allowed` y además cancela la orden (verificado contra IBGateway
real el 14/08/2026).
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from src.timeutils import ahora_utc
from src.trading.order_executor import ResultadoProteccion
from src.trading.state_store import EstadoPausa, OrigenPausa

# Importado a nivel de módulo, ANTES de que corra ningún fixture, a propósito.
# `trade_controller` hace `from src.timeutils import ahora_utc`: una copia del
# nombre que Python resuelve una sola vez, en el primer import del proceso. Si
# ese primer import ocurriera DENTRO de un test con el reloj ya parcheado (ver
# `_fijar_hora_mercado`), `trade_controller.ahora_utc` quedaría enlazado para
# siempre a esa hora congelada —incluso después de deshacerse el parche— y
# `ConfirmacionDeCierre.expirada` dejaría de reflejar el reloj real durante el
# resto de la sesión de pytest. Importarlo aquí, en frío, evita esa carrera.
import src.trading.trade_controller  # noqa: F401


class TestCancelacionDeProtecciones:
    """Cancelar no es pedir que se cancele: es comprobar que se fue."""

    def test_cancela_las_dos_patas_y_lo_verifica(
        self, executor: Any, ib_falso: Any
    ) -> None:
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.completa
        assert sorted(resultado.canceladas) == [128, 129]
        assert resultado.supervivientes == []
        assert ib_falso.openTrades() == []

    def test_una_pata_que_sobrevive_se_reporta(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """F3: IB acepta la cancelación pero la orden sigue viva."""
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        ib_falso.cancelaciones_que_fallan = {129}

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert not resultado.completa
        assert resultado.supervivientes == [129]

    def test_sin_sesion_no_se_declara_completa(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """No haber podido MIRAR no es haber visto que no queda nada.

        `obtener_ordenes_abiertas` devuelve `[]` tanto cuando IB dice "no hay
        órdenes vivas" como cuando no hay socket con el que preguntar. Con esa
        lista vacía no hay objetivo, no hay supervivientes, y `completa` sale
        `True` con cero canceladas — que es exactamente el permiso que
        `confirmar_cierre_manual` necesita para mandar la MARKET SELL. Vender
        con una pata de protección viva (que nadie llegó a ver, y menos a
        cancelar) es la receta del corto sin límite de pérdida.
        """
        ib_falso.trades_de_la_sesion = [_trade_venta(ib_falso, "NVDA", 2147, order_id=128)]
        ib_falso.conectado = False

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert not resultado.completa
        assert resultado.canceladas == []

    def test_el_incidente_dos_patas_canceladas_y_confirmadas_no_sobreviven(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Incidente del 11/09/2026: no vendió porque clasificó demasiado pronto.

        IB contestó `Error 202: Order Canceled` a la cancelación de las órdenes
        93 y 94 de NVDA. Las dos murieron de verdad, y aun así el bot las contó
        como supervivientes, abortó la venta y restauró el bracket sobre un
        mercado ya por debajo del stop: la orden 116 se llenó al instante a
        218.87 y cerró las 2147 acciones.

        El mecanismo es `IB.cancelOrder` (ib_insync/ib.py:697-706): marca el
        trade como `PendingCancel` de forma síncrona y vuelve. `PendingCancel`
        no es terminal, así que la orden sigue en `openTrades()` hasta que IB
        confirma por el bucle de eventos. Quien relee ANTES de esa confirmación
        siempre ve supervivientes — en todas y cada una de las invocaciones
        reales, no solo en este incidente.

        Se rompe si quitas la espera de confirmación tras el bucle de
        cancelación.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.supervivientes == []
        assert resultado.completa
        assert sorted(resultado.canceladas) == [93, 94]
        assert ib_falso.openTrades() == []

    def test_si_IB_no_confirma_dentro_del_plazo_la_pata_es_superviviente(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """`PendingCancel` al vencer el plazo se cuenta VIVA. Siempre.

        Es la propiedad que no se puede romper, y la razón de que la espera
        tenga un plazo en vez de clasificar con lo que haya. Una cancelación
        pedida y no confirmada puede seguir trabajando del lado de IB: darla por
        muerta autoriza la MARKET SELL y deja la cuenta CORTA, mientras que
        darla por viva solo impide vender y manda al operador a mirar. Los dos
        errores no cuestan lo mismo.

        Se rompe si añades `PendingCancel` al conjunto de estados terminales.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93)
        ]
        ib_falso.ib_confirma_cancelaciones = False

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.supervivientes == [93]
        assert not resultado.completa
        assert [o.orderId for o in ib_falso.ordenes_canceladas] == [93]

    def test_una_pata_confirmada_y_otra_no_deja_solo_la_no_confirmada(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """El plazo se evalúa por orden, no en bloque.

        Si una sola pata sin confirmar arrastrara a las confirmadas a la lista
        de supervivientes, el operador saldría a IB a buscar órdenes que ya no
        existen; si al revés la confirmada arrastrara a la otra hacia "muerta",
        volvería el corto. Cada `orderId` responde por sí mismo.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        # IB ignora la cancelación de la 94: sigue trabajando, no llega a
        # `PendingCancel` siquiera.
        ib_falso.cancelaciones_que_fallan = {94}

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.canceladas == [93]
        assert resultado.supervivientes == [94]
        assert not resultado.completa

    def test_una_orden_que_nace_cancelada_ni_se_cancela_ni_sobrevive(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """La otra mitad del 10148: ya estaba `Cancelled` antes de empezar.

        Pedirle a IB que cancele una orden en estado terminal es lo que provoca
        el `Error 10148: OrderId 93 ... cannot be cancelled, state: Cancelled`.
        Con `openTrades()` filtrando de verdad —como hace la librería— esa orden
        ni siquiera llega al bucle, así que ni se le manda cancelar ni se la
        reporta viva. La pata 94 sigue siendo el objetivo real.
        """
        muerta = _trade_venta(ib_falso, "NVDA", 2147, order_id=93, estado="Cancelled")
        viva = _trade_venta(ib_falso, "NVDA", 2147, order_id=94)
        ib_falso.trades_de_la_sesion = [muerta, viva]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert [o.orderId for o in ib_falso.ordenes_canceladas] == [94]
        assert resultado.supervivientes == []
        assert resultado.canceladas == [94]

    def test_una_pata_que_se_llena_durante_la_espera_no_cuenta_como_cancelada(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """`Filled` es terminal, pero NO es "se fue sin hacer nada".

        `ESTADOS_TERMINALES` hereda `DoneStates`, que incluye `Filled`. Para la
        pregunta que hace `_ventas_sin_confirmar` —¿puede esta orden llenarse
        todavía?— es la definición correcta y no se toca: sacar `Filled` de ahí
        haría que una pata ya ejecutada contase VIVA para siempre y bloqueara
        el cierre sin motivo.

        Pero el llamador pregunta otra cosa: ¿es seguro vender N acciones
        ahora? Y una pata que se llenó no se canceló: VENDIÓ la posición.
        Meterla en `canceladas` la disfraza de retirada inofensiva y borra el
        único dato con el que el aborto puede nombrar la causa.

        Se rompe si `Filled` se trata como una cancelación más.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        ib_falso.patas_que_se_llenan_al_cancelar = {93}

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.ejecutadas == [93]
        assert resultado.canceladas == [94]
        assert resultado.supervivientes == []
        # Ninguna de las dos puede llenarse ya, así que la cancelación sí está
        # completa: lo que cambia es que 93 se llevó la posición por delante, y
        # eso lo tiene que resolver el llamador releyendo, no esta primitiva.
        assert resultado.completa

    def test_una_pata_llenada_a_medias_y_cancelada_consta_ejecutada(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """IB solo dice `Filled` en el fill COMPLETO. El parcial se escapaba.

        Una pata que vende 500 de sus 2147 y a continuación se cancela termina
        `Cancelled` con `filled = 500`: vendió acciones de verdad, pero por el
        estado no se distingue de la que se retiró sin tocar nada. Mirando solo
        `status == "Filled"` caía en `canceladas`, `ejecutadas` quedaba vacía y
        el aborto le decía al operador que el cambio venía "de fuera del bot" —
        mandándolo a buscar una causa externa que no existe, mientras su propia
        pata era la que había vendido.

        Se rompe si se quita el `filled > 0` de `_ventas_ejecutadas`.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93, llenadas=500),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.ejecutadas == [93]
        assert resultado.canceladas == [94]
        assert resultado.supervivientes == []
        assert resultado.completa

    def test_un_plazo_de_confirmacion_a_cero_no_desactiva_la_espera(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Un `0` en config no puede dejar `/cerrar_confirmar` inservible.

        `paso` está acotado por abajo desde el principio; `limite` no lo
        estaba. Con `cancel_confirmation_timeout_seconds: 0` el bucle no da ni
        una vuelta, nadie cede el control al bucle de eventos de ib_insync, y
        TODA pata recién cancelada se lee en `PendingCancel`: supervivientes,
        cancelación incompleta, y el comando no puede vender nunca. Falla
        cerrado —no deja la cuenta corta— pero desactiva el mandato en
        silencio, que es peor que un error ruidoso.

        Se rompe si se quita el suelo de `limite`.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93)
        ]
        executor.config.interactive_brokers["cancel_confirmation_timeout_seconds"] = 0

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.supervivientes == []
        assert resultado.canceladas == [93]
        assert resultado.completa

    def test_no_toca_las_compras(self, executor: Any, ib_falso: Any) -> None:
        """Una orden de entrada viva no es una protección."""
        compra = _trade_compra(ib_falso, "NVDA", 100, order_id=140)
        ib_falso.trades_de_la_sesion = [compra]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.canceladas == []
        assert ib_falso.openTrades() == [compra]

    def test_no_toca_otros_simbolos(self, executor: Any, ib_falso: Any) -> None:
        ajena = _trade_venta(ib_falso, "TTWO", 500, order_id=150)
        ib_falso.trades_de_la_sesion = [ajena]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.canceladas == []
        assert ib_falso.openTrades() == [ajena]


class TestFotoYConfirmacion:
    """`/cerrar` mira y arma; no toca nada."""

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Congela el reloj en horario regular para todos los tests de esta clase.

        Sin esto, `/cerrar` se rechazaría por "mercado cerrado" cada vez que la
        suite corre fuera de las 9:30-16:00 NY —la mayor parte del día— y el
        rechazo real que cada test intenta comprobar (sin posición, pausa,
        discrepancia de cuenta...) nunca llegaría a ejercitarse: se vería
        enmascarado por el rechazo de horario, que ocurre antes en
        `cerrar_posicion_manual`.

        `test_fuera_de_rth_se_rechaza_y_tranquiliza` fija su propia hora
        DESPUÉS de que corra esta fixture, así que la sobrescribe sin
        conflicto.
        """
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_sin_posicion_se_rechaza(self, controller: Any) -> None:
        resultado = controller.cerrar_posicion_manual("NVDA")

        assert not resultado.exito
        assert "posición" in resultado.mensaje.lower()

    def test_sin_conexion_se_rechaza(self, controller: Any, ib_falso: Any) -> None:
        ib_falso.conectado = False

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert not resultado.exito

    def test_pausado_manual_NO_bloquea(
        self, controller: Any, ib_falso: Any, posicion_nvda: Any
    ) -> None:
        """La pausa frena entradas, no salidas.

        Se rompe si añades PAUSADO_MANUAL a `bloquea_consultas_de_posiciones`.
        """
        controller.activar_pausa_manual(motivo="prueba", origen=OrigenPausa.USUARIO)

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert resultado.exito
        assert resultado.requiere_confirmacion

    def test_discrepancia_de_cuenta_SI_bloquea(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        controller.estado.establecer_pausa(
            EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
            origen=OrigenPausa.VALIDACION_CUENTA,
            motivo="cuenta equivocada",
        )

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert not resultado.exito

    def test_fuera_de_rth_se_rechaza_y_tranquiliza(
        self, controller: Any, posicion_nvda: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A las 22:00 no se puede cerrar, pero el stop sigue ahí."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 22, 0)

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert not resultado.exito
        assert "GTC" in resultado.mensaje

    def test_la_foto_lleva_lo_que_vas_a_aprobar(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        resultado = controller.cerrar_posicion_manual("NVDA")

        assert "2147" in resultado.mensaje
        assert "222.5" in resultado.mensaje
        assert "247.5" in resultado.mensaje
        assert "/cerrar_confirmar NVDA" in resultado.mensaje

    def test_el_precio_diferido_se_marca(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Con dato tipo 3 el P&L de la foto es orientativo y hay que decirlo."""
        ib_falso.tipo_dato_servido = 3

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert "diferido" in resultado.mensaje.lower()

    def test_precio_en_vivo_diferido_marca_la_confirmacion_como_no_en_vivo(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """`precio_en_vivo` debe venir de `dato_en_vivo`, no de un halt.

        Task 3 escribe este campo en el journal de cada cierre manual. Si
        viniera de `posicion.precio_obsoleto` (un flag de HALT, no de
        en-vivo-vs-diferido) esta cuenta -que corre en `market_data_type: 3`,
        15 min diferido- journalizaría cada cierre como "precio en vivo"
        siempre que el símbolo no esté detenido, contaminando exactamente la
        métrica que la instrumentación de dato diferido existe para aislar.
        """
        ib_falso.tipo_dato_servido = 3

        controller.cerrar_posicion_manual("NVDA")

        assert controller._confirmacion_cierre.precio_en_vivo is False

    def test_precio_en_vivo_real_marca_la_confirmacion_como_en_vivo(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Con dato en vivo real, `precio_en_vivo` debe quedar en `True`."""
        ib_falso.tipo_dato_servido = 1

        controller.cerrar_posicion_manual("NVDA")

        assert controller._confirmacion_cierre.precio_en_vivo is True

    def test_la_confirmacion_queda_armada_con_caducidad(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        controller.cerrar_posicion_manual("NVDA")

        confirmacion = controller._confirmacion_cierre
        assert confirmacion is not None
        assert confirmacion.simbolo == "NVDA"
        assert confirmacion.cantidad == 2147
        assert not confirmacion.expirada

    def test_un_cerrar_nuevo_reemplaza_la_confirmacion_anterior(
        self, controller: Any, posicion_nvda: Any, posicion_ttwo: Any
    ) -> None:
        """No debe poder haber dos liquidaciones armadas a la vez."""
        controller.cerrar_posicion_manual("NVDA")
        controller.cerrar_posicion_manual("TTWO")

        assert controller._confirmacion_cierre.simbolo == "TTWO"


class TestEjecucionDelCierre:
    """El orden importa: cancelar, verificar, vender."""

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Congela el reloj en horario regular para todos los tests de esta clase.

        `confirmar_cierre_manual` revalida llamando a `cerrar_posicion_manual`,
        que rechaza fuera de horario regular. Sin esto, estos tests fallarían
        por "mercado cerrado" en vez de por lo que cada uno quiere comprobar,
        igual que le pasaría a `TestFotoYConfirmacion` sin su propia fixture.
        Esta clase necesita la suya: la de `TestFotoYConfirmacion` está
        limitada a esa clase a propósito.
        """
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_sin_confirmacion_previa_se_rechaza(self, controller: Any) -> None:
        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito

    def test_confirmacion_expirada_se_rechaza(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        controller.cerrar_posicion_manual("NVDA")
        controller._confirmacion_cierre.expira_utc = ahora_utc() - timedelta(seconds=1)

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "caduc" in resultado.mensaje.lower()

    def test_simbolo_distinto_se_rechaza(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("TTWO")

        assert not resultado.exito

    def test_si_la_cantidad_cambio_aborta_y_descarta(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El stop pudo saltar durante los 60 s. Aprobaste otro cuadro."""
        controller.cerrar_posicion_manual("NVDA")
        ib_falso.posiciones[0].position = 1000

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert controller._confirmacion_cierre is None
        assert ib_falso.ordenes_colocadas == []

    def test_cancela_antes_de_vender(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Se rompe si inviertes las dos llamadas."""
        # `_registrar_cierre_manual` lee el precio de entrada de la foto de
        # `posiciones_ib_vistas`, no de IB en vivo: para cuando se registra el
        # cierre, la posición ya se vendió y puede haber desaparecido de IB.
        # En producción esa foto la deja `tarea_periodica` con cada ciclo; en
        # el test hace falta un ciclo explícito de reconciliación antes de
        # cerrar.
        controller.reconciliar_posiciones()
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        primera_venta = ib_falso.ordenes_colocadas[0]
        assert ib_falso.ordenes_canceladas
        assert ib_falso.momento_cancelacion < ib_falso.momento_colocacion(primera_venta)

    def test_el_cierre_se_registra_en_la_bitacora(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, journal: Any
    ) -> None:
        # Ver comentario en `test_cancela_antes_de_vender`: sin este ciclo
        # previo, la foto no tiene precio de entrada y el P&L sale `None`.
        controller.reconciliar_posiciones()
        ib_falso.precio_fill = 224.31
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        evento = [e for e in journal.eventos() if e.tipo == "cierre_manual"][-1]
        assert evento.detalle["excluir_de_metricas"] is True
        assert evento.detalle["motivo_exclusion"] == "intervencion_manual"
        assert evento.detalle["precio_salida"] == pytest.approx(224.31)

    def test_el_precio_de_salida_registrado_es_un_precio_de_verdad(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Sin `precio_fill` fijado, el precio que llega a la bitácora sigue siendo un precio.

        Todos los demás tests de esta clase dejan que el doble invente el
        precio de ejecución, y ninguno lo mira: mientras nadie compruebe qué
        número acaba en `precio_salida`, el flujo de cierre manual está ciego
        al manejo de precios salvo en el único test que lo fija a mano. Una
        MKT no lleva precio límite —en ib_insync ese campo vale `UNSET_DOUBLE`
        (1.8e308), no cero—, así que un doble que lo devolviera tal cual
        journalizaría 1.8e308 como precio de venta, desbordaría el P&L a
        infinito y mandaría un importe de 309 cifras por Telegram, todo en
        verde. Esta aserción es la que no lo permite.
        """
        controller.reconciliar_posiciones()
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        evento = [e for e in journal.eventos() if e.tipo == "cierre_manual"][-1]
        precio_salida = evento.detalle["precio_salida"]
        precio_entrada = evento.detalle["precio_entrada"]
        assert precio_entrada > 0
        assert math.isfinite(precio_salida)
        # Una venta a mercado lanzada segundos después de la foto no puede
        # ejecutarse a un precio que no se parezca al de la posición. Todo lo
        # que caiga fuera de esta horquilla es un valor centinela colado como
        # precio, no una ejecución.
        assert 0.5 * precio_entrada < precio_salida < 2.0 * precio_entrada
        assert math.isfinite(evento.detalle["pnl_usd"])

    def test_la_confirmacion_se_consume_y_no_vende_dos_veces(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """F6: un segundo /cerrar_confirmar no puede volver a vender.

        Contar órdenes no basta como red: tras el primer cierre la posición
        desaparece de IB, así que la revalidación de `cerrar_posicion_manual`
        rechazaría la segunda pasada por "no hay posición" aunque la
        confirmación siguiera armada, y el test seguiría verde con la línea
        que la consume borrada. El escenario F6 que de verdad importa es el
        contrario: la venta salió, el proceso murió y la posición SIGUE
        abierta al reiniciar. Por eso se comprueba directamente el mecanismo
        —la confirmación consumida— y que el segundo intento choca contra
        *esa* puerta y no contra la revalidación.
        """
        # Ver comentario en `test_cancela_antes_de_vender`.
        controller.reconciliar_posiciones()
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")
        ventas_tras_el_primero = len(ib_falso.ordenes_colocadas)
        assert controller._confirmacion_cierre is None

        segundo = controller.confirmar_cierre_manual("NVDA")

        assert len(ib_falso.ordenes_colocadas) == ventas_tras_el_primero
        assert not segundo.exito
        assert "no hay ningún cierre pendiente" in segundo.mensaje.lower()

    def test_limpia_niveles_recomendacion_y_foto(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        # Ver comentario en `test_cancela_antes_de_vender`.
        controller.reconciliar_posiciones()
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        assert controller.estado.leer_niveles("NVDA") is None
        assert controller.estado.obtener_recomendacion("NVDA") is None
        assert "NVDA" not in controller.estado.leer_posiciones_vistas()


class TestCarreraEntreLaCancelacionYElMercado:
    """La espera de confirmación abrió una ventana. Aquí se cierra.

    Antes de `8397d52` entre la foto de la cantidad y la MARKET SELL pasaban
    microsegundos. Ahora, como `IB.cancelOrder` sella `PendingCancel` de forma
    SÍNCRONA, la primera lectura devuelve SIEMPRE todas las patas y el bucle da
    al menos una vuelta: cada cierre normal tiene entre 0,5 y 10 segundos ahí
    dentro.

    Y el caso correlacionado es justo el del incidente del 11/09/2026: un
    `/cerrar` sobre una posición que ya cruzó su stop tiene, durante toda la
    espera, una pata máximamente llenable. Si gana el mercado a la cancelación,
    el estado pasa a `Filled` —terminal, luego no superviviente, luego
    `completa`— y vender la cantidad fotografiada antes dejaría la cuenta CORTA
    por las 2147 acciones enteras.
    """

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Ver `TestEjecucionDelCierre`: cada clase lleva la suya, a propósito."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_una_pata_que_se_llena_durante_la_espera_no_dispara_la_venta(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El incidente con el desenlace contrario: la 93 se llena, no se cancela.

        Sin la relectura posterior a la cancelación, esto manda
        `MarketOrder("SELL", 2147)` contra una posición que la propia pata
        acaba de dejar en cero: -2147 NVDA, unos 470.000 $ de corto no
        autorizado. `trade_controller.py:1269-1287` ya sabe detectarlo después
        y gritar CUENTA CORTA, pero eso es daño ya hecho: la orden está viva.

        Se rompe si quitas la relectura de `_acciones_restantes` posterior a
        `cancelar_protecciones_de`.
        """
        controller.reconciliar_posiciones()
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        ib_falso.patas_que_se_llenan_al_cancelar = {93}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _ventas_a_mercado(ib_falso) == []
        assert _acciones_en_ib(ib_falso, "NVDA") == 0
        assert not resultado.exito

    def test_el_aborto_nombra_la_pata_que_se_ejecuto(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, alertas: Any
    ) -> None:
        """"La posición cambió" no basta: el operador necesita saber POR QUÉ.

        Con la causa nombrada, entra a IB sabiendo que ya está plano y que la
        venta la hizo su propio stop. Sin nombrarla, entra a buscar un fantasma.

        Se rompe si `Filled` se mete en el mismo saco que `Cancelled`.
        """
        controller.reconciliar_posiciones()
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93)
        ]
        ib_falso.patas_que_se_llenan_al_cancelar = {93}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert "93" in resultado.mensaje
        assert "ejecut" in resultado.mensaje.lower()
        criticas = [mensaje for mensaje, critica in alertas if critica]
        assert criticas and "93" in criticas[-1]

    def test_el_aborto_no_toca_nada_del_estado(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        journal: Any,
    ) -> None:
        """No se vendió nada: no hay cierre que registrar ni niveles que olvidar.

        Es la misma disciplina que `_escalar_cierre_sin_verificar`. Borrar aquí
        dejaría a la reconciliación sin con qué reconstruir la protección si
        resultara que la posición sigue viva.
        """
        controller.reconciliar_posiciones()
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93)
        ]
        ib_falso.patas_que_se_llenan_al_cancelar = {93}
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        assert controller.estado.leer_niveles("NVDA") is not None
        assert "NVDA" in controller.estado.leer_posiciones_vistas()
        assert [e for e in journal.eventos() if e.tipo == "cierre_manual"] == []

    def test_si_no_se_puede_releer_tras_cancelar_tampoco_se_vende(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No haber podido mirar no es permiso para vender 2147 acciones.

        La discrepancia de cuenta puede saltar DENTRO de la espera de
        cancelación igual que salta después de la venta: ahí `evaluar_todas`
        devuelve `{}` y `_acciones_restantes` contesta `None`. Vender con esa
        respuesta es fiarse de una foto de hace diez segundos.
        """
        controller.reconciliar_posiciones()
        controller.cerrar_posicion_manual("NVDA")

        cancelacion_original = controller.executor.cancelar_protecciones_de

        def cancelar_y_luego_discrepancia(simbolo: str) -> Any:
            resultado = cancelacion_original(simbolo)
            controller.estado.establecer_pausa(
                EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
                origen=OrigenPausa.VALIDACION_CUENTA,
                motivo="IBGateway pasó a otra cuenta durante la cancelación",
            )
            return resultado

        monkeypatch.setattr(
            controller.executor,
            "cancelar_protecciones_de",
            cancelar_y_luego_discrepancia,
        )

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _ventas_a_mercado(ib_falso) == []
        assert not resultado.exito

    def test_una_pata_ejecutada_aborta_aunque_la_posicion_aun_diga_2147(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """La guarda no puede apoyarse SOLO en una lectura rezagada.

        `_acciones_restantes` acaba en `IB.positions()` (ib.py:429-441), que es
        una lectura pura de una cache que alimenta el callback `position`
        (wrapper.py:291-305). El `execDetails`/`orderStatus` del fill y ese
        `position` son mensajes DISTINTOS del socket, así que existe una ventana
        en la que la orden ya consta `Filled` y la cache sigue diciendo 2147.

        Y desde que `_esperar_confirmacion_de_cancelacion` sale —en cuanto una
        pata lee terminal— hasta la lectura de la cache el bucle de eventos NO
        se vuelve a bombear: `_ventas_ejecutadas`, `esta_conectado`,
        `consultas_permitidas` y `obtener_posiciones` son locales, y
        `evaluar_posicion` coge la posición ANTES de su `consultar_mercado`
        (`position_manager.py:496` precede a `:515`), devolviendo pronto cuando
        no hay posición. Nadie cede el control. Si el fill cae en los últimos
        milisegundos de una ventana de bombeo, `verificada` vale 2147, iguala a
        la foto, y sale `MarketOrder("SELL", 2147)` contra una cuenta plana: el
        desenlace del 11/09/2026, con probabilidad del orden de lag/`paso`.

        La señal determinista ya estaba calculada y se tiraba:
        `cancelacion.ejecutadas` sale del estado de orden que el propio bucle de
        espera acaba de esperar, y no puede dar falso positivo —`objetivo` se
        construye desde `openTrades()`, que excluye `Filled`, así que lo que
        conste `Filled` después se llenó DENTRO de la ventana.

        Se rompe si se quita el término `cancelacion.ejecutadas` de la guarda.
        """
        controller.reconciliar_posiciones()
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        ib_falso.patas_que_se_llenan_al_cancelar = {93}
        # El fill SÍ ocurre; lo que no ha llegado todavía es su reflejo en la
        # cache de posiciones. Es la única diferencia con el test hermano.
        ib_falso.fills_sin_reflejo_en_posiciones = {93}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _ventas_a_mercado(ib_falso) == []
        assert not resultado.exito
        # Premisa del test, comprobada DESPUÉS de la venta a propósito: sin
        # MARKET SELL de por medio, las 2147 que sigue reportando la cache son
        # las rezagadas. Si esto dejara de cumplirse, el test estaría pasando
        # por el camino del test hermano y no probaría nada.
        assert _acciones_en_ib(ib_falso, "NVDA") == 2147

    def test_un_fill_parcial_no_se_atribuye_a_una_causa_de_fuera_del_bot(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Culpar a "fuera del bot" manda al operador a perseguir un fantasma.

        La pata 93 vendió 500 acciones y luego se canceló. Sin mirar `filled`,
        `ejecutadas` sale vacía y el aviso afirma que el cambio viene de fuera,
        cuando fue la propia protección del bot la que vendió.

        Se rompe si se quita el `filled > 0` de `_ventas_ejecutadas` o el
        término `cancelacion.ejecutadas` de la guarda.
        """
        controller.reconciliar_posiciones()
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93, llenadas=500),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _ventas_a_mercado(ib_falso) == []
        assert "93" in resultado.mensaje
        assert "fuera del bot" not in resultado.mensaje
        assert not resultado.exito

    def test_con_la_cuenta_ya_corta_el_aviso_no_habla_de_lo_que_quede(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Un corto no es una posición desprotegida: es una posición en contra.

        "Lo que quede de la posición está SIN protección" describe una posición
        LARGA a la que le falta el stop. Con la cuenta corta no queda nada
        largo que proteger: hay una posición abierta en contra, y colocar una
        SELL más la agrandaría. Es el único estado en el que esa frase empuja
        justo en la dirección equivocada.
        """
        controller.reconciliar_posiciones()
        # La pata está sobredimensionada respecto a la posición: al llenarse
        # deja la cuenta CORTA por 853, que es como IB reporta un corto.
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 3000, order_id=93)
        ]
        ib_falso.patas_que_se_llenan_al_cancelar = {93}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _acciones_en_ib(ib_falso, "NVDA") == -853
        assert "CORTA" in resultado.mensaje
        assert "lo que quede de la posición está SIN protección" not in resultado.mensaje
        assert "en contra" in resultado.mensaje.lower()

    def test_con_una_pata_ejecutada_la_cancelacion_incompleta_no_recoloca(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El mismo peligro por la puerta de al lado (F3).

        Desenlace mixto: la 93 se llena y la 94 no se deja cancelar, así que la
        cancelación sale incompleta y se va por
        `_abortar_por_cancelacion_incompleta`. Ese camino recoloca el bracket
        dimensionado con la MISMA foto que esta ronda dejó de creerse: STOP SELL
        2147 + LMT SELL 2147 contra una posición que el fill puede haber puesto
        a cero. La guarda de deriva de mercado no lo detiene —los niveles
        descansan perfectamente contra el precio—, porque contesta otra
        pregunta.

        Se rompe si se quita la comprobación de `cancelacion.ejecutadas` en
        `_abortar_por_cancelacion_incompleta`.
        """
        controller.reconciliar_posiciones()
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        ib_falso.patas_que_se_llenan_al_cancelar = {93}
        ib_falso.cancelaciones_que_fallan = {94}
        # Con la cache rezagada el bracket se colocaría sin que nada lo frenase:
        # es el peor caso y el que hace este test concluyente.
        ib_falso.fills_sin_reflejo_en_posiciones = {93}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert _ventas_a_mercado(ib_falso) == []
        assert "93" in resultado.mensaje
        assert not resultado.exito

    def test_con_las_patas_canceladas_y_la_cantidad_intacta_la_venta_sale(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """La contraparte obligatoria: un arreglo que solo se niega no arregla nada.

        Dos patas, IB confirmando las dos cancelaciones y la posición
        exactamente igual que en la foto ⇒ la MARKET SELL por las 2147 sale.
        Sin este test, poner `return` al principio del aborto dejaría la suite
        verde con el comando muerto.
        """
        controller.reconciliar_posiciones()
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert [int(o.totalQuantity) for o in _ventas_a_mercado(ib_falso)] == [2147]
        assert resultado.exito


class TestCierreQueNoSePudoVerificar:
    """Quedar plano hay que verlo, no suponerlo.

    Tras la venta, `confirmar_cierre_manual` vuelve a preguntarle a IB cuántas
    acciones quedan. Esa respuesta tiene cuatro lecturas y solo una de ellas
    autoriza a dar el cierre por bueno. Confundir "he visto cero" con "no he
    podido mirar" es la misma clase de fallo que produjo el cierre falso de
    2284 acciones de NVDA del 21/08/2026 (`docs/ROADMAP.md`), y una cantidad
    negativa no es un cierre incompleto: es la cuenta puesta en CORTO, la
    catástrofe exacta que el orden cancelar → verificar → vender existe para
    evitar.
    """

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Ver `TestEjecucionDelCierre`: cada clase lleva la suya, a propósito."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_si_no_se_puede_releer_la_posicion_se_escala_y_no_se_borra_nada(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        journal: Any,
        alertas: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """La discrepancia de cuenta salta entre la venta y la relectura.

        No hace falta ninguna excepción para llegar aquí: `evaluar_todas`
        devuelve `{}` en cuanto `consultas_permitidas()` es `False`, así que
        `.get(simbolo)` sale `None` y la posición parece haber desaparecido.
        Dar eso por cerrado significa journalizar un cierre completo y borrar
        la foto y los niveles de una posición que puede seguir viva y a la que
        ya se le retiraron las protecciones.
        """
        controller.reconciliar_posiciones()
        controller.cerrar_posicion_manual("NVDA")

        venta_original = controller.executor.cerrar_posicion_a_mercado

        def venta_y_luego_discrepancia(
            simbolo: str, cantidad: int, contrato: Any = None
        ) -> Any:
            resultado = venta_original(simbolo, cantidad, contrato)
            controller.estado.establecer_pausa(
                EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
                origen=OrigenPausa.VALIDACION_CUENTA,
                motivo="IBGateway pasó a otra cuenta justo después de vender",
            )
            return resultado

        monkeypatch.setattr(
            controller.executor, "cerrar_posicion_a_mercado", venta_y_luego_discrepancia
        )

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        criticas = [mensaje for mensaje, critica in alertas if critica]
        assert criticas and "NVDA" in criticas[-1]
        # Nada de lo que sostiene la posición se borra mientras no se sepa si
        # sigue abierta: sin niveles ni foto, la reconciliación no tendría con
        # qué reconstruir la protección.
        assert controller.estado.leer_niveles("NVDA") is not None
        assert "NVDA" in controller.estado.leer_posiciones_vistas()
        assert [e for e in journal.eventos() if e.tipo == "cierre_manual"] == []

    def test_si_la_sesion_se_cae_tras_la_venta_se_escala_y_no_se_borra_nada(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        journal: Any,
        alertas: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """El socket con IBGateway se cae entre la venta y la relectura.

        Es el mismo `{}` ambiguo del 21/08/2026 por la OTRA puerta:
        `obtener_posiciones` devuelve un diccionario vacío tanto cuando IB
        contesta "no hay posiciones" como cuando no hay sesión con la que
        preguntar, y `consultas_permitidas` solo inspecciona la pausa, así que
        no ve nada. El escenario es real: `_esperar_fill` sondea hasta 60 s sin
        lanzar, así que hay un minuto entero de ventana entre el fill parcial y
        la relectura.

        Dar ese vacío por "quedaste plano" journaliza un cierre COMPLETO de las
        2147 acciones al precio del parcial, con su P&L inventado, y borra
        niveles y foto de las 947 que siguen vivas en IB y ya sin stop: sin
        niveles, `_recuperar_niveles_olvidados` no tendría con qué reconstruir
        la protección.
        """
        controller.reconciliar_posiciones()
        ib_falso.cantidad_fill_parcial = 1200
        controller.cerrar_posicion_manual("NVDA")

        venta_original = controller.executor.cerrar_posicion_a_mercado

        def venta_y_luego_caida_de_sesion(
            simbolo: str, cantidad: int, contrato: Any = None
        ) -> Any:
            resultado = venta_original(simbolo, cantidad, contrato)
            ib_falso.conectado = False
            return resultado

        monkeypatch.setattr(
            controller.executor,
            "cerrar_posicion_a_mercado",
            venta_y_luego_caida_de_sesion,
        )

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        criticas = [mensaje for mensaje, critica in alertas if critica]
        assert criticas and "NVDA" in criticas[-1]
        assert controller.estado.leer_niveles("NVDA") is not None
        assert "NVDA" in controller.estado.leer_posiciones_vistas()
        assert [e for e in journal.eventos() if e.tipo == "cierre_manual"] == []

    def test_una_excepcion_tras_cancelar_no_escapa_y_avisa_de_la_desprotegida(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        alertas: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Lo que se escapa de aquí se convierte en una mentira tranquilizadora.

        `confirmar_cierre_manual` no tiene try/except propio, así que cualquier
        fallo posterior a la cancelación —el `position_manager`, una escritura
        de `state_store`, la bitácora— sube hasta `procesar_pendientes`, que
        responde con su texto genérico: "El bot sigue operando y tus posiciones
        siguen protegidas por sus órdenes GTC en IB". Esa frase es cierta para
        todos los demás comandos y falsa exactamente para este, en el único
        instante en que el bracket ya está retirado — y encima sin ninguna
        alerta crítica.

        Se revienta la bitácora porque es el primer efecto de
        `_registrar_cierre_manual` y deja el estado a medias, que es el caso
        peor: el resto de la limpieza (niveles, recomendación, foto) ni siquiera
        llega a correr.
        """
        controller.reconciliar_posiciones()
        controller.cerrar_posicion_manual("NVDA")

        def revienta_al_escribir(*args: Any, **kwargs: Any) -> None:
            raise OSError("no queda espacio en disco para la bitácora")

        monkeypatch.setattr(controller.journal, "registrar", revienta_al_escribir)

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "SIN VERIFICAR" in resultado.mensaje
        criticas = [mensaje for mensaje, critica in alertas if critica]
        assert criticas and "NVDA" in criticas[-1]
        # Lo que sostiene la posición sigue en pie: es lo único con lo que la
        # reconciliación podría reconstruir la protección.
        assert controller.estado.leer_niveles("NVDA") is not None
        assert "NVDA" in controller.estado.leer_posiciones_vistas()

    def test_una_cuenta_en_corto_se_escala_y_no_se_borra_nada(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        journal: Any,
        alertas: Any,
    ) -> None:
        """Una pata superviviente se llena junto a la venta: la cuenta queda CORTA.

        Con `restante` negativo, `if restante > 0` es falso y el cierre se
        journalizaría como limpio, borrando el estado de una cuenta que acaba
        de quedar corta y sin ningún límite de pérdida.
        """
        controller.reconciliar_posiciones()
        ib_falso.acciones_de_pata_superviviente = 500
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "CORTA" in resultado.mensaje
        criticas = [mensaje for mensaje, critica in alertas if critica]
        assert criticas and "500" in criticas[-1]
        assert controller.estado.leer_niveles("NVDA") is not None
        assert "NVDA" in controller.estado.leer_posiciones_vistas()
        assert [e for e in journal.eventos() if e.tipo == "cierre_manual"] == []


class TestFallosDelCierre:
    """Lo que pasa con las protecciones ya canceladas.

    Todo lo de esta clase ocurre con la posición DESNUDA: el bracket ya se
    retiró y la venta no ha dejado la cuenta plana. Son los cuatro modos de
    fallo de la sección 7 del diseño, y el criterio común a los cuatro es el
    mismo: restaurar lo que se pueda, no borrar estado de una posición que
    quizá siga abierta, y decir lo que NO se sabe en vez de suponerlo.
    """

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Ver `TestEjecucionDelCierre`: cada clase lleva la suya, a propósito."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_F3_cancelacion_a_medias_no_vende_y_restaura(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Se rompe si quitas la relectura de openTrades()."""
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        ib_falso.cancelaciones_que_fallan = {129}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert not any(
            str(o.action).upper() == "SELL" and o.orderType == "MKT"
            for o in ib_falso.ordenes_colocadas
        )
        # Abortar sin más dejaría la posición protegida al alza —la pata 129
        # sigue viva— y desnuda a la baja, peor que antes de tocar nada.
        assert _stops_colocados(ib_falso) == [(2147, 222.5)]

    def test_F3_restauracion_fallida_avisa_de_la_posicion_desnuda(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Si la restauración falla de verdad, el riesgo no es la pata de más.

        El aviso de "pata duplicada" describe el estado CONTRARIO: sobra una
        orden. Cuando el bracket no se pudo recolocar y la superviviente es el
        profit target, no sobra nada: falta el stop, y la posición está desnuda
        a la baja. Las dos frases tienen que convivir, porque desde aquí no se
        sabe cuál de las dos patas sobrevivió.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        ib_falso.cancelaciones_que_fallan = {129}
        monkeypatch.setattr(
            controller.executor,
            "asegurar_proteccion",
            lambda *args, **kwargs: ResultadoProteccion(
                colocada=False, posicion_cerrada=False
            ),
        )
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "duplicada" in resultado.mensaje
        assert "DESPROTEGIDA" in resultado.mensaje
        assert "entra a ib" in resultado.mensaje.lower()

    def test_F3_si_la_sesion_cae_antes_de_cancelar_no_se_vende(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """La ventana existe: hay hasta 8 s de consulta de mercado por medio.

        `cerrar_posicion_manual` comprueba la sesión ANTES de `_precio_en_vivo`,
        y esa consulta puede tardar hasta `timeout_segundos=8.0`. Si el socket
        muere ahí, la cancelación no lee nada, no cancela nada, y sin la guarda
        se declara completa: el bot manda la MARKET SELL con las dos patas del
        bracket posiblemente vivas del lado de IB. Que se llene cualquiera de
        ellas deja la cuenta CORTA.

        La caída se inyecta en la SEGUNDA llamada a `_precio_en_vivo`: la
        primera arma la confirmación, la segunda es la revalidación de
        `confirmar_cierre_manual`, ya pasado su control de sesión. Es la única
        forma de aterrizar dentro de la ventana real.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        consultas = {"n": 0}
        original = controller._precio_en_vivo

        def cae_la_sesion_en_la_revalidacion(simbolo: str) -> bool:
            consultas["n"] += 1
            if consultas["n"] >= 2:
                ib_falso.conectado = False
            return original(simbolo)

        monkeypatch.setattr(
            controller, "_precio_en_vivo", cae_la_sesion_en_la_revalidacion
        )
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert _ventas_a_mercado(ib_falso) == []
        assert "No se pudo retirar la protección" in resultado.mensaje

    def test_F1_venta_que_no_se_llena_restaura_y_alerta(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, alertas: Any
    ) -> None:
        """Mercado halted o iliquidez: la MKT sale y no se llena.

        El flag es `fill_venta_cero` y no `fill_entrada_cero`: este último
        gobierna en el doble las órdenes de ENTRADA, y una venta a mercado
        seguiría llenándose entera con él puesto.
        """
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert any(critica for _, critica in alertas)

    def test_F1_la_restauracion_usa_los_niveles_guardados(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        niveles = controller.estado.leer_niveles("NVDA")
        assert niveles["stop_loss"] == 222.5
        # Que los niveles sigan guardados no prueba que se hayan usado: sin
        # esta segunda comprobación, una restauración que no colocara nada
        # dejaría el test en verde con las 2147 acciones desnudas.
        assert _stops_colocados(ib_falso) == [(2147, 222.5)]

    def test_F1_ib_cierra_la_posicion_no_dice_desprotegida(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        alertas: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`asegurar_proteccion` puede agotar sus reintentos y, con
        `auto_close_position_if_protection_fails`, cerrar la posición a
        mercado por su cuenta en vez de dejarla viva y sin stop. Ese cierre
        ya lo anuncia el propio executor con su propia alerta: decir aquí que
        la posición está DESPROTEGIDA sería una segunda alerta crítica, falsa,
        sobre el mismo evento (la posición ya no existe, no hay nada que
        proteger).
        """
        ib_falso.fill_venta_cero = True
        monkeypatch.setattr(
            controller.executor,
            "asegurar_proteccion",
            lambda *args, **kwargs: ResultadoProteccion(
                colocada=False, posicion_cerrada=True
            ),
        )
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "DESPROTEGIDA" not in resultado.mensaje
        assert "entra a ib" not in resultado.mensaje.lower()

    def test_F1_restauracion_realmente_fallida_si_dice_desprotegida(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        alertas: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Contraparte del test anterior: sin cierre automático de por medio,
        la posición sigue viva y sin protección de verdad, y ahí sí hace
        falta la alerta de emergencia.
        """
        ib_falso.fill_venta_cero = True
        monkeypatch.setattr(
            controller.executor,
            "asegurar_proteccion",
            lambda *args, **kwargs: ResultadoProteccion(
                colocada=False, posicion_cerrada=False
            ),
        )
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "DESPROTEGIDA" in resultado.mensaje
        assert "entra a ib" in resultado.mensaje.lower()

    def test_F1_venta_atascada_que_ya_cerro_no_recoloca_bracket(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """La cantidad PRE-venta está obsoleta: protegerla crea un corto.

        `cerrar_posicion_a_mercado` devuelve `(False, 0.0)` cuando la espera
        del fill vence, y NO cancela la orden: sigue trabajando en IB y puede
        llenarse un segundo después. Recolocar el bracket por las 2147
        acciones de la foto pondría un STP y un LMT de venta sobre una
        posición que ya no existe. Si cualquiera de los dos se llena, la
        cuenta queda CORTA y sin límite de pérdida.
        """
        ib_falso.venta_se_llena_tras_la_espera = 2147
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert _stops_colocados(ib_falso) == []
        assert _acciones_en_ib(ib_falso, "NVDA") == 0
        assert "sin confirmar" in resultado.mensaje.lower()

    def test_F1_venta_atascada_parcial_protege_lo_que_IB_reporta(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Con la venta a medias, el bracket cubre el remanente, no la foto."""
        ib_falso.venta_se_llena_tras_la_espera = 1200
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert _acciones_en_ib(ib_falso, "NVDA") == 947
        assert _stops_colocados(ib_falso) == [(947, 222.5)]

    def test_F1_la_venta_atascada_se_cancela_antes_de_proteger(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Primero se mata la venta viva, después se protege. Nunca al revés.

        Colocar el bracket con la orden de cierre todavía trabajando es lo que
        permite que se llenen las dos: el remanente se vende dos veces y la
        cuenta acaba corta. El orden importa tanto como el tamaño.
        """
        ib_falso.venta_se_llena_tras_la_espera = 1200
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        venta = _ventas_a_mercado(ib_falso)[0]
        stop = [o for o in ib_falso.ordenes_colocadas if o.orderType == "STP"][0]
        assert ib_falso.ordenes_canceladas == [venta]
        # Lo único vivo es la protección NUEVA. Hasta el 26/10/2026 esto decía
        # `openTrades() == []`, porque el doble no mostraba lo colocado; IB real
        # sí lo muestra (S1 de `verificar_supuestos_del_doble.py`), y lo que la
        # prueba quería afirmar es que la venta atascada ya no está viva.
        vivas = ib_falso.openTrades()
        assert venta.orderId not in [t.order.orderId for t in vivas]
        assert sorted(t.order.orderType for t in vivas) == ["LMT", "STP"]
        assert ib_falso.momento_cancelacion < ib_falso.momento_colocacion(stop)

    def test_F1_venta_viva_que_no_se_deja_cancelar_no_recoloca_nada(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, alertas: Any
    ) -> None:
        """Si la venta atascada sobrevive, no se pone NADA encima.

        Es el mismo criterio que impide vender con una pata de protección
        viva, en espejo: dos órdenes de venta sobre la misma posición pueden
        llenarse las dos, y la segunda vende acciones que ya no están.
        """
        ib_falso.venta_se_llena_tras_la_espera = 1200
        ib_falso.venta_atascada_no_cancelable = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        venta = _ventas_a_mercado(ib_falso)[0]
        assert not resultado.exito
        assert _stops_colocados(ib_falso) == []
        assert str(venta.orderId) in resultado.mensaje
        assert any(critica for _, critica in alertas)

    def test_F2_fill_parcial_reintenta_una_vez(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Quedaste a medias: la intención era quedar plano."""
        ib_falso.cantidad_fill_parcial = 1200
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        ventas = _ventas_a_mercado(ib_falso)
        assert len(ventas) == 2
        assert int(ventas[1].totalQuantity) == 947

    def test_F2_el_precio_registrado_promedia_los_dos_fills(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        journal: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """El P&L es el de la posición entera, no el del último trozo.

        Journalizar solo el precio del reintento le pondría el precio de las
        947 acciones finales a las 2147: con seis dólares de diferencia entre
        los dos fills son 7200 USD de P&L inventado en la bitácora.
        """
        # Ver comentario en `test_cancela_antes_de_vender`: sin este ciclo
        # previo no hay precio de entrada y el P&L saldría `None`.
        controller.reconciliar_posiciones()
        ib_falso.cantidad_fill_parcial = 1200
        precios = iter([224.0, 218.0])
        venta_original = controller.executor.cerrar_posicion_a_mercado

        def venta_con_precio_propio(
            simbolo: str, cantidad: int, contrato: Any = None
        ) -> Any:
            """Deja que el doble venda de verdad, pero con precio por intento."""
            exito, _ = venta_original(simbolo, cantidad, contrato)
            return exito, next(precios)

        monkeypatch.setattr(
            controller.executor, "cerrar_posicion_a_mercado", venta_con_precio_propio
        )
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        evento = [e for e in journal.eventos() if e.tipo == "cierre_manual"][-1]
        assert evento.detalle["precio_salida"] == pytest.approx(
            (1200 * 224.0 + 947 * 218.0) / 2147
        )

    def test_F2_si_el_reintento_falla_protege_el_remanente(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, alertas: Any
    ) -> None:
        """Un reintento, no un bucle: perseguir el mercado empeora el precio.

        Se cuentan solo las órdenes de MERCADO: la protección que se recoloca
        sobre el remanente también son órdenes SELL, y contarlas convertiría
        esta cuenta en una cuenta de cualquier cosa menos de intentos de venta.
        """
        ib_falso.cantidad_fill_parcial = 1200
        ib_falso.fill_parcial_persistente = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        ventas = _ventas_a_mercado(ib_falso)
        assert len(ventas) == 2
        assert not resultado.exito
        assert any(critica for _, critica in alertas)
        # Lo que sigue en cartera queda protegido por lo que sigue en cartera,
        # no por la cantidad que se pidió vender: un bracket por acciones que
        # ya no están sería una venta suelta contra nada.
        assert _stops_colocados(ib_falso) == [(_acciones_en_ib(ib_falso, "NVDA"), 222.5)]

    def test_F2_si_IB_cierra_el_remanente_no_dice_que_quedan_acciones(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """El recuento es de ANTES del cierre automático: repetirlo se contradice.

        "Quedan 1 en cartera" junto a "IB cerró la posición" son dos frases que
        no pueden ser ciertas a la vez, y el usuario que lea la primera irá a
        IB a buscar un remanente que ya no está.
        """
        ib_falso.cantidad_fill_parcial = 1200
        ib_falso.fill_parcial_persistente = True
        monkeypatch.setattr(
            controller.executor,
            "asegurar_proteccion",
            lambda *args, **kwargs: ResultadoProteccion(
                colocada=False, posicion_cerrada=True
            ),
        )
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert "en cartera" not in resultado.mensaje
        assert "IB cerró la posición" in resultado.mensaje
        assert "DESPROTEGIDO" not in resultado.mensaje

    def test_F2_el_parcial_verificado_cuenta_como_day_trade(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        journal: Any,
    ) -> None:
        """Un parcial verificado gastó un day trade: la capa 1 tiene que verlo.

        `day_trades_en_fechas` cuenta cualquier evento con `es_day_trade`, y es
        el contador PROPIO del bot: la capa que existe para no depender de que
        IB reporte bien `DayTradesRemaining`. Sin evento, el bot se cree con
        cuota para un cuarto day trade que ya gastó.

        Las acciones vendidas aquí NO son un cierre sin verificar: IB reportó
        el remanente, así que la resta está confirmada. El tipo es propio para
        que las consultas que buscan cierres no lo confundan con uno.

        La fecha con la que se consulta `day_trades_en_fechas` sale del propio
        evento registrado (`parciales[0].fecha_mercado`), no de un literal ni
        de la fixture `hoy_mercado`: `journal.registrar` fecha el evento con
        `ahora_utc()` sin `momento` explícito, y esa es la copia importada en
        frío en `trade_journal.py` —la misma clase de atadura que describe el
        comentario de cabecera de este archivo sobre `trade_controller`—, así
        que `_fijar_hora_mercado` (que solo parchea el atributo de
        `src.timeutils`, para que el filtro de horario de mercado vea la hora
        deseada) no la alcanza: el evento queda fechado con el reloj real, no
        con el de la clase. Eso además rompe `hoy_mercado` en esta clase: su
        fixture también resuelve `ahora_utc` en frío, pero como lo hace dentro
        del cuerpo de la función (no al importar el módulo), recoge la versión
        YA parcheada por `_fijar_hora_mercado` si esta última corre primero —
        con lo que `hoy_mercado` aquí vale la fecha de mercado *congelada* de
        la clase, no la real, y no sirve para fechar este evento. Comparar
        contra un `date(2026, 9, 9)` fijo solo coincidía el día en que se
        escribió el test; leer la fecha del propio evento lo hace válido
        cualquier día que corra la suite, sin depender de qué copia de
        `ahora_utc` ganó la carrera de parcheo.
        """
        controller.reconciliar_posiciones()
        ib_falso.cantidad_fill_parcial = 1200
        ib_falso.fill_parcial_persistente = True
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        vendidas = 2147 - _acciones_en_ib(ib_falso, "NVDA")
        parciales = [e for e in journal.eventos() if e.tipo == "cierre_parcial_manual"]
        assert len(parciales) == 1
        assert parciales[0].cantidad == vendidas
        assert parciales[0].es_day_trade is True
        assert parciales[0].detalle["excluir_de_metricas"] is True
        fecha_del_evento = date.fromisoformat(parciales[0].fecha_mercado)
        assert journal.day_trades_en_fechas([fecha_del_evento]) == 1
        # La posición sigue abierta: nada de limpiar niveles ni de contarlo
        # como cierre.
        assert [e for e in journal.eventos() if e.tipo == "cierre_manual"] == []
        assert controller.estado.leer_niveles("NVDA") is not None

    def test_F2_el_parcial_no_ensucia_las_consultas_de_cierre(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, journal: Any
    ) -> None:
        """El tipo propio existe para esto: no es un cierre, no cuenta como tal."""
        controller.reconciliar_posiciones()
        ib_falso.cantidad_fill_parcial = 1200
        ib_falso.fill_parcial_persistente = True
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        assert journal.ultimo_cierre() is None
        assert journal.cierres_recientes() == []
        assert journal.pnl_realizado_dia(date(2026, 9, 9)) == 0.0

    def test_F2_un_parcial_de_cero_acciones_no_se_journaliza(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        journal: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Con el feed de posiciones retrasado no se vendió NADA: no hay evento.

        `vendidas` se deduce restando (`cantidad_pedida - aun_quedan`), y esa
        resta da cero en cuanto IB devuelve la MISMA cantidad que antes de
        vender: el feed de posiciones puede ir por detrás de los fills. Sin
        guarda, ahí se escribe un `CIERRE_PARCIAL_MANUAL` fantasma de cero
        acciones con `es_day_trade=True`, y `day_trades_en_fechas` —la capa 1
        del PDT, la que existe precisamente para NO fiarse de lo que reporte
        IB— se gasta una cuota que nadie usó y bloquea una entrada real.

        El retraso se inyecta en `_acciones_restantes` porque es justo lo que
        modela: la relectura contesta 1200 tras la primera venta y vuelve a
        contestar 2147 tras el reintento. El doble no puede representarlo por
        sí solo —descuenta cada fill al instante, honestamente—, y ese es
        exactamente el supuesto que el bot no puede permitirse dar por bueno.
        """
        controller.reconciliar_posiciones()
        controller.cerrar_posicion_manual("NVDA")
        lecturas = iter([1200, 2147])
        monkeypatch.setattr(
            controller, "_acciones_restantes", lambda simbolo: next(lecturas)
        )

        controller.confirmar_cierre_manual("NVDA")

        assert [e for e in journal.eventos() if e.tipo == "cierre_parcial_manual"] == []
        assert journal.day_trades_en_fechas(
            [controller.position_manager.fecha_mercado_actual()]
        ) == 0

    def test_F4_sin_conexion_el_mensaje_dice_que_no_sabe(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Cuando no se puede determinar el estado, se dice."""
        controller.cerrar_posicion_manual("NVDA")
        ib_falso.lanzar_en_place_order = True

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "NO confirmado" in resultado.mensaje
        # Sin saber si la venta salió, borrar los niveles dejaría a la
        # reconciliación sin con qué reconstruir la protección.
        assert controller.estado.leer_niveles("NVDA") is not None

    def test_F4_no_afirma_haber_cancelado_protecciones_que_no_cancelo(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """La línea de "Confirmado" es la que separa lo sabido de lo supuesto.

        El aviso F4 existe para eso: la sesión se cayó y lo único que puede
        hacer es distinguir lo confirmado de lo que no lo está. Afirmar "las
        protecciones se cancelaron" sin haber cancelado ninguna orden convierte
        precisamente esa línea en la mentira del mensaje, y manda al operador a
        IB creyendo que la posición está desnuda cuando su bracket puede seguir
        entero (aquí no hay ninguna orden viva que cancelar, así que
        `canceladas` sale vacío).
        """
        controller.cerrar_posicion_manual("NVDA")
        ib_falso.lanzar_en_place_order = True

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert "Confirmado:    las protecciones se cancelaron" not in resultado.mensaje

    def test_F4_si_si_cancelo_protecciones_lo_dice_con_su_numero(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Contraparte: con patas realmente retiradas, el aviso sí lo afirma.

        Sin este test, la corrección del anterior pasaría igual borrando la
        línea entera, y el operador perdería el único dato cierto que el
        mensaje F4 puede darle.
        """
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        controller.cerrar_posicion_manual("NVDA")
        ib_falso.lanzar_en_place_order = True

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert "Confirmado" in resultado.mensaje
        assert "2" in resultado.mensaje


class TestRestauracionContraElMercado:
    """Un nivel ya rebasado no es protección: es una orden a mercado.

    Incidente del 11/09/2026. Con NVDA cotizando a ~219 y el stop guardado en
    222.50, el bot restauró el bracket "correctamente": la orden 116 salió, se
    llenó al instante a 218.87 y cerró las 2147 acciones. El mensaje decía
    "Restauración del bracket: ✅ hecha".

    `risk_manager.validar_niveles` no puede atrapar esto y no es el sitio: ahí
    se valida una PROPUESTA contra su propio precio de entrada (stop 222.50 <
    entrada 231.105 pasa sin objeción). La pregunta de aquí es otra —¿puede esta
    orden quedarse quieta con el mercado donde está AHORA?— y solo el precio
    actual la contesta.
    """

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Ver `TestEjecucionDelCierre`: cada clase lleva la suya, a propósito."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_un_stop_por_encima_del_mercado_no_se_coloca(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El caso exacto del incidente: mercado 219, stop guardado 222.50.

        Un stop de venta a 222.50 con el mercado en 219 no espera nada: dispara
        en cuanto llega. Colocarlo mientras una SELL puede seguir viva es el
        corto no intencional que todo este flujo existe para evitar, y hacerlo
        en silencio diciendo "✅ hecha" es peor que no colocarlo.
        """
        ib_falso.precio_mercado = 219.0
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert "222.5" in resultado.mensaje
        assert "219" in resultado.mensaje
        assert "NO se restauró" in resultado.mensaje
        assert "entra a ib" in resultado.mensaje.lower()
        # El motivo se dice UNA vez. Repetirlo entre la etiqueta y la frase
        # siguiente obliga a releer para comprobar que son lo mismo, y en un
        # aviso que pide entrar a IB ahora mismo eso es tiempo perdido.
        assert resultado.mensaje.count("ya está en o por debajo del stop guardado") == 1

    def test_un_target_rebasado_bloquea_TAMBIEN_el_stop_y_lo_dice(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El espejo del stop, y el bloqueo conjunto que trae consigo.

        Con el mercado en 250 y el target guardado en 247.50, esa LMT es una
        venta a mercado disfrazada. El daño es el mismo aunque el precio sea
        mejor: la posición se cierra sola sin que nadie lo haya pedido.

        El stop de 222.50, en cambio, cabía perfectamente con el mercado en 250.
        Aun así NO se coloca: el bracket es una unidad OCA, y una pata suelta
        deja huérfana a su pareja —el corto que el OCA existe para evitar—.
        Bloquear las dos es deliberado, así que el mensaje tiene que DECIRLO:
        quien lee "no se restauró" sobre un stop que sí cabía necesita saber que
        fue una decisión y no un descuido, o entrará a IB a buscar media
        protección que nadie colocó.
        """
        ib_falso.precio_mercado = 250.0
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert "247.5" in resultado.mensaje
        assert "NO se restauró" in resultado.mensaje
        assert "NINGUNA de las dos patas" in resultado.mensaje
        assert "ni siquiera la que sí cabía" in resultado.mensaje

    def test_el_mercado_justo_EN_el_stop_ya_lo_dispara(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """La igualdad es disparo, no "aún no": el límite es `>=`, no `>`.

        Un stop de venta con el mercado exactamente en su nivel no está
        esperando nada: está EN el mercado y se llena. Tratar la igualdad como
        holgura coloca la orden en el único punto donde se sabe con certeza que
        va a ejecutarse.
        """
        ib_falso.precio_mercado = 222.5  # exactamente el stop guardado
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert "NO se restauró" in resultado.mensaje

    def test_el_mercado_justo_EN_el_target_tambien_lo_dispara(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El espejo: el límite del target es `<=`, no `<`.

        Hace falta por separado porque son dos comparaciones distintas y una
        puede perder la igualdad sin que la otra se entere.
        """
        ib_falso.precio_mercado = 247.5  # exactamente el target guardado
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert "NO se restauró" in resultado.mensaje

    def test_con_dato_diferido_un_stop_dentro_del_margen_de_deriva_se_bloquea(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Esta cuenta corre con `market_data_type: 3`: el precio puede ser viejo.

        Con el mercado "en" 223.50 y el stop en 222.50, la comparación cruda
        pasa: 222.50 < 223.50. Pero ese 223.50 puede tener 15 minutos, y en 15
        minutos NVDA se mueve más que ese euro: la medición propia del proyecto
        (`interactive_brokers.entry_limit_slippage_delayed_pct`, p90 de 520
        barras de 15 min por símbolo) da 0,6 %, es decir 1,34 puntos sobre este
        precio. El stop está DENTRO de esa ventana, así que el mercado puede
        haberlo cruzado ya y la recolocación sería el incidente otra vez, solo
        que más rápido.

        Se reutiliza ese número medido a propósito: inventar aquí un margen
        nuevo sería una segunda constante de riesgo sin datos detrás.
        """
        ib_falso.precio_mercado = 223.5
        ib_falso.tipo_dato_servido = 3  # diferido ~15 min
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert "NO se restauró" in resultado.mensaje

    def test_con_dato_diferido_un_target_dentro_del_margen_de_deriva_se_bloquea(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El espejo del margen del stop, por el lado del target.

        El margen tiene dos mitades y hasta ahora solo una estaba clavada:
        mutar `umbral_target = precio if en_vivo else precio * (1.0 + margen)`
        a `precio` dejaba la suite entera en verde, porque todos los demás
        tests de dato diferido bloqueaban antes por el stop o despejaban los
        dos niveles con mucho margen. Media guarda se podía borrar en silencio.

        Con el mercado "en" 246.50 y el target en 247.50, la comparación cruda
        pasa (247.50 > 246.50). Pero ese 246.50 puede tener 15 minutos: el
        0,6 % medido del proyecto son 1,48 puntos, el umbral queda en 247.98 y
        el target está DENTRO. Recolocarlo sería una venta a mercado
        instantánea — el incidente por el otro lado del bracket.
        """
        ib_falso.precio_mercado = 246.5
        ib_falso.tipo_dato_servido = 3  # diferido ~15 min
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert "NO se restauró" in resultado.mensaje
        assert "247.50" in resultado.mensaje

    def test_el_aviso_marca_el_precio_como_diferido_cuando_no_es_en_vivo(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Un número suelto se lee como autoridad. Con dato diferido no lo es.

        La tarjeta de confirmación de `/cerrar` ya marca el precio diferido
        (`_precio_en_vivo`), y el aviso que explica por qué no se recolocó el
        bracket cita OTRO precio: si ese va desnudo, el operador compara ambos
        creyendo que los dos son de ahora mismo.
        """
        ib_falso.precio_mercado = 219.0
        ib_falso.tipo_dato_servido = 3
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == []
        assert "diferido" in resultado.mensaje

    def test_con_dato_diferido_y_niveles_holgados_si_se_restaura(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El margen de deriva no puede convertirse en "nunca se restaura".

        Esta cuenta SIEMPRE recibe dato diferido, así que una guarda que
        bloqueara por el simple hecho de no ser en vivo dejaría desprotegida
        toda posición recuperable. Con el mercado en 235 y la horquilla
        222.50/247.50, el 0,6 % de deriva (1,41 puntos) no alcanza a ninguno de
        los dos niveles.
        """
        ib_falso.precio_mercado = 235.0
        ib_falso.tipo_dato_servido = 3
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == [(2147, 222.5)]
        assert _targets_colocados(ib_falso) == [(2147, 247.5)]
        assert "NO se restauró" not in resultado.mensaje

    def test_sin_precio_no_se_coloca_nada(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """No haber podido mirar no es permiso: es la misma disciplina que
        `pudo_leer` en la cancelación.

        Sin precio no se puede afirmar que estos niveles pueden quedarse
        quietos, y colocarlos "por si acaso" es exactamente la apuesta que
        salió mal el 11/09. Se avisa y se deja la decisión al operador.
        """
        ib_falso.precio_mercado = None  # cuenta sin suscripción de datos
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert "NO se restauró" in resultado.mensaje

    def test_si_la_consulta_de_mercado_revienta_tampoco_se_coloca(
        self,
        controller: Any,
        posicion_nvda: Any,
        ib_falso: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Una excepción en la consulta es otra forma de "no lo sé".

        Sin captura explícita, el fallo subiría hasta `procesar_pendientes` con
        la posición ya desnuda y el usuario recibiría el texto genérico "tus
        posiciones siguen protegidas por sus órdenes GTC".

        El feed se rompe justo DESPUÉS de releer la posición que precede a la
        restauración, que es la ventana real: son dos consultas distintas,
        separadas por la cancelación de la venta atascada. Romperlo antes lo
        pararía todo en la revalidación, en la guarda posterior a la
        cancelación de protecciones o en la propia relectura —las tres
        consultan el mercado y las tres ya escalan por su cuenta—, y el test
        nunca llegaría a la restauración, que es lo que quiere probar. De ahí
        que se espere a que la venta haya salido para romperlo.
        """
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        acciones_original = controller._acciones_restantes

        def revienta(*args: Any, **kwargs: Any) -> Any:
            raise TimeoutError("IBGateway no contestó al reqMktData (simulado)")

        def relee_y_luego_se_rompe_el_feed(simbolo: str) -> Any:
            restantes = acciones_original(simbolo)
            if _ventas_a_mercado(ib_falso):
                monkeypatch.setattr(controller.ib, "consultar_mercado", revienta)
            return restantes

        monkeypatch.setattr(
            controller, "_acciones_restantes", relee_y_luego_se_rompe_el_feed
        )

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert _stops_colocados(ib_falso) == []
        assert "NO se restauró" in resultado.mensaje

    def test_el_aborto_por_cancelacion_incompleta_tampoco_coloca_a_ciegas(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """La guarda vive en `_restaurar_proteccion`, así que cubre a los tres.

        Este es el camino literal del incidente: la cancelación se declaró
        incompleta y el bot restauró el bracket sobre un mercado ya por debajo
        del stop. Aquí, además, la pata superviviente sigue viva: un stop que
        dispara al instante junto a ella es la receta directa del corto.
        """
        ib_falso.precio_mercado = 219.0
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        ib_falso.cancelaciones_que_fallan = {94}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert _ventas_a_mercado(ib_falso) == []
        assert _stops_colocados(ib_falso) == []
        assert _targets_colocados(ib_falso) == []
        assert "NINGUNA de las dos patas" in resultado.mensaje
        assert "duplicada" not in resultado.mensaje
        assert "entra a ib" in resultado.mensaje.lower()
        assert resultado.mensaje.count("ya está en o por debajo del stop guardado") == 1

    def test_el_aborto_por_cancelacion_incompleta_no_afirma_que_nada_protege(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """La razón de estar en esta rama es que una SELL se cree VIVA.

        Si esa superviviente es el stop, la posición SÍ está cubierta a la baja
        —por la orden que no se pudo cancelar—. Afirmar de plano "la posición
        sigue SIN protección propia" es cierto sobre el bot y falso sobre la
        cuenta, y manda al operador a colocar un stop que puede acabar duplicado
        con el que ya hay. La rama hermana (restauración fallida de verdad) ya
        cubre las dos posibilidades; esta tiene que decir lo mismo.
        """
        ib_falso.precio_mercado = 219.0
        ib_falso.trades_de_la_sesion = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=93),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=94),
        ]
        ib_falso.cancelaciones_que_fallan = {94}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert "si la orden superviviente es el stop" in resultado.mensaje.lower()
        assert "profit target" in resultado.mensaje
        assert "La posición sigue SIN protección propia" not in resultado.mensaje

    def test_con_el_mercado_entre_los_dos_niveles_si_se_restaura(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Contraparte obligatoria: la guarda no puede matar la restauración.

        Sin este test, "no coloques nunca nada" pasaría los tres anteriores y
        dejaría desnuda toda posición que se pudiera proteger de verdad.
        """
        ib_falso.precio_mercado = 235.0
        ib_falso.fill_venta_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert _stops_colocados(ib_falso) == [(2147, 222.5)]
        assert _targets_colocados(ib_falso) == [(2147, 247.5)]
        assert "NO se restauró" not in resultado.mensaje


class TestRegistroConEntradaDesconocida:
    """Sin foto de reconciliación no hay precio de entrada: no se debe inventar un P&L."""

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Ver `TestEjecucionDelCierre`: esta clase necesita su propia fixture,
        deliberadamente no comparte la de otra clase."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_sin_foto_de_reconciliacion_no_revienta_y_se_registra(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, journal: Any
    ) -> None:
        """F7: posición abierta segundos antes, o servicio recién reiniciado.

        Deliberadamente NO se llama a `controller.reconciliar_posiciones()`
        (a diferencia de los tests de `TestEjecucionDelCierre`):
        `posiciones_ib_vistas` queda vacío para NVDA, igual que le pasaría a
        una posición que la reconciliación aún no fotografió. Antes de este
        arreglo, `_registrar_cierre_manual` calculaba `pnl=None` y el
        formateo del mensaje de Telegram (`f"${pnl:,.2f}"`) reventaba con
        `TypeError` — DESPUÉS de que la venta y el registro en la bitácora ya
        hubieran ocurrido, el peor momento posible para fallar.
        """
        assert "NVDA" not in controller.estado.leer_posiciones_vistas()
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert resultado.exito
        evento = [e for e in journal.eventos() if e.tipo == "cierre_manual"][-1]
        assert evento.detalle["excluir_de_metricas"] is True
        assert evento.detalle["motivo_exclusion"] == "intervencion_manual"


class TestIntegracionConReconciliacion:
    """F7: el cierre manual no puede aparecer dos veces en la bitácora."""

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Ver `TestEjecucionDelCierre`: cada clase lleva la suya, a propósito."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_tras_un_cierre_manual_la_reconciliacion_no_registra_nada(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Se rompe si quitas la actualización de posiciones_ib_vistas.

        El ciclo de reconciliación PREVIO al cierre no es decorativo: es lo
        único que mete NVDA en `posiciones_ib_vistas`, y sin esa foto la
        limpieza de `_registrar_cierre_manual` no tendría nada que borrar —el
        test pasaría igual con esa limpieza quitada y no probaría nada. En
        producción esa foto la deja `tarea_periodica` con cada ciclo, así que
        toda posición cerrada a mano lleva ya un rato fotografiada.

        Se reconcilia dos veces después a propósito: la detección exige ver la
        reducción en DOS ciclos consecutivos (`detectar_cierres`), así que un
        solo paso nunca registraría un cierre automático y el test estaría
        verde por la razón equivocada.
        """
        controller.reconciliar_posiciones()
        controller.cerrar_posicion_manual("NVDA")
        controller.confirmar_cierre_manual("NVDA")
        ib_falso.posiciones = []

        controller.reconciliar_posiciones()
        controller.reconciliar_posiciones()

        automaticos = [
            e for e in journal.eventos()
            if e.tipo == "cierre_automatico_por_proteccion"
        ]
        manuales = [e for e in journal.eventos() if e.tipo == "cierre_manual"]
        assert automaticos == []
        assert len(manuales) == 1

    def test_tras_un_parcial_manual_la_reconciliacion_no_lo_registra_otra_vez(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Un parcial vendido a mano no puede volver como cierre por protección.

        `detectar_cierres` dispara con una REDUCCIÓN, no solo con un cierre
        total: si el parcial manual journaliza el evento pero deja la foto en
        2147 mientras IB ya reporta 947, el ciclo siguiente ve la reducción, la
        clava, el de después la confirma, y `_registrar_cierre_automatico`
        escribe un segundo evento por las MISMAS 1200 acciones — con una
        `causa` deducida ("stop_loss") que es falsa, sin
        `excluir_de_metricas`, y con su propio `es_day_trade`.

        El daño es triple: 1200 acciones contadas dos veces por
        `day_trades_en_fechas` (la capa que existe para no depender de IB, y
        que con un day trade fantasma bloquea una entrada real), un P&L que se
        cuela en el win rate por la puerta de atrás saltándose la disciplina de
        `excluir_de_metricas`, y una alerta de Telegram diciéndole al operador
        que NVDA cerró en su stop cuando la cerró él.

        Se reconcilia dos veces después a propósito, por lo mismo que en el
        test anterior: la detección exige ver la reducción en DOS ciclos
        consecutivos, así que un solo paso estaría verde por la razón
        equivocada.
        """
        controller.reconciliar_posiciones()
        ib_falso.cantidad_fill_parcial = 1200
        ib_falso.fill_parcial_persistente = True
        controller.cerrar_posicion_manual("NVDA")
        controller.confirmar_cierre_manual("NVDA")

        controller.reconciliar_posiciones()
        controller.reconciliar_posiciones()

        automaticos = [
            e for e in journal.eventos()
            if e.tipo == "cierre_automatico_por_proteccion"
        ]
        parciales = [e for e in journal.eventos() if e.tipo == "cierre_parcial_manual"]
        assert automaticos == []
        assert len(parciales) == 1
        # La foto tiene que quedar en lo que IB reporta de verdad: es lo que
        # impide la doble contabilidad, y comprobarlo aquí evita que el test
        # siga verde si la reducción se escondiera de otra forma.
        foto = controller.estado.leer_posiciones_vistas()
        assert foto["NVDA"]["cantidad"] == _acciones_en_ib(ib_falso, "NVDA")
        # El day trade lo aporta el evento manual, y SOLO él.
        fecha = date.fromisoformat(parciales[0].fecha_mercado)
        assert journal.day_trades_en_fechas([fecha]) == 1


@pytest.fixture
def bot(config: Any, controller: Any) -> Any:
    """``TradingBot`` con lo justo para ejercitar sus manejadores de comandos.

    Construir el bot entero levantaría Claude, Finnhub, IBGateway y el hilo de
    Telegram para probar cuatro funciones que solo traducen. Se arma con
    ``__new__`` y se le cablean a mano las tres piezas que los comandos de
    cierre tocan, igual que hacen `test_startup_retry` y `test_session_monitor`
    con las suyas.

    Args:
        config: Configuración cargada del proyecto temporal.
        controller: `TradeController` completamente cableado.

    Returns:
        El bot, con la tabla de comandos ya construida.
    """
    from src.main import TradingBot
    from src.notifications.telegram import TelegramNotifier

    instancia = TradingBot.__new__(TradingBot)
    instancia.config = config
    instancia.controller = controller
    instancia.telegram = TelegramNotifier(config)
    instancia._comandos = instancia._construir_manejadores()
    return instancia


class TestComandos:
    """`main.py` solo traduce: la política vive en el controller."""

    @pytest.fixture(autouse=True)
    def _mercado_abierto_por_defecto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Ver `TestEjecucionDelCierre`: cada clase lleva la suya, a propósito."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 10, 0)

    def test_cerrar_sin_simbolo_se_rechaza(self, bot: Any) -> None:
        respuesta = bot._cmd_cerrar([])

        assert "símbolo" in respuesta.lower()

    def test_cerrar_simbolo_no_vigilado_se_rechaza(self, bot: Any) -> None:
        respuesta = bot._cmd_cerrar(["AAPL"])

        assert "AAPL" in respuesta

    def test_los_comandos_estan_registrados(self, bot: Any) -> None:
        assert "cerrar" in bot._comandos
        assert "cerrar_confirmar" in bot._comandos

    def test_la_ayuda_los_menciona(self, bot: Any) -> None:
        assert "/cerrar" in bot._cmd_ayuda([])

    def test_cerrar_un_simbolo_vigilado_llega_al_controller(
        self, bot: Any, posicion_nvda: Any
    ) -> None:
        """Sin esto, los cuatro tests de arriba pasarían con un manejador que
        devolviera siempre la misma cadena y no llamara a nadie.

        De paso fija la normalización a mayúsculas: el ticker se teclea en el
        móvil, donde el autocorrector devuelve `nvda` con toda naturalidad, y
        `simbolos_habilitados()` solo conoce `NVDA`.
        """
        respuesta = bot._cmd_cerrar(["nvda"])

        assert "/cerrar_confirmar NVDA" in respuesta

    def test_confirmar_llega_al_controller_y_no_al_primer_paso(
        self, bot: Any, posicion_nvda: Any
    ) -> None:
        """Los dos comandos no pueden acabar en el mismo método del controller.

        Si `/cerrar_confirmar` llamara a `cerrar_posicion_manual`, confirmar
        volvería a armar la confirmación en vez de ejecutar el cierre: el
        segundo paso no llegaría a vender NUNCA y el fallo se leería como una
        confirmación que "no hace nada". Sin confirmación armada, solo
        `confirmar_cierre_manual` responde esto.
        """
        respuesta = bot._cmd_cerrar_confirmar(["NVDA"])

        assert "no hay ningún cierre pendiente" in respuesta.lower()


def _fijar_hora_mercado(
    monkeypatch: pytest.MonkeyPatch,
    anio: int,
    mes: int,
    dia: int,
    hora: int,
    minuto: int,
) -> None:
    """Congela el reloj para que `ahora_mercado` caiga en la hora NY dada.

    Parchea `src.timeutils.ahora_utc`, no la copia importada dentro de
    `trade_controller`: `ahora_mercado` está definida en `timeutils` y resuelve
    `ahora_utc` en el espacio de nombres de ese módulo, así que es ahí donde
    hay que fijar el reloj para que el filtro de horario de mercado vea la
    hora deseada. La caducidad de `ConfirmacionDeCierre`, que sí usa la copia
    de `trade_controller`, sigue corriendo con el reloj real y no se ve
    afectada por este parche.

    Args:
        monkeypatch: Fixture de pytest para parchear.
        anio: Año.
        mes: Mes.
        dia: Día.
        hora: Hora, en punto de 24 horas.
        minuto: Minuto.
    """
    import src.timeutils as timeutils_modulo

    momento_mercado = datetime(anio, mes, dia, hora, minuto, tzinfo=ZoneInfo("America/New_York"))
    momento_utc = momento_mercado.astimezone(timezone.utc)
    monkeypatch.setattr(timeutils_modulo, "ahora_utc", lambda: momento_utc)


def _ventas_a_mercado(ib_falso: Any) -> list:
    """Órdenes de venta a MERCADO que llegaron al doble, en orden de envío.

    Args:
        ib_falso: Doble de IB.

    Returns:
        Las ``OrdenFalsa`` con ``action="SELL"`` y ``orderType="MKT"``.
    """
    return [
        orden
        for orden in ib_falso.ordenes_colocadas
        if str(orden.action).upper() == "SELL" and orden.orderType == "MKT"
    ]


def _stops_colocados(ib_falso: Any) -> list:
    """Stops de protección colocados, como pares ``(cantidad, disparo)``.

    Es lo que permite comprobar que una restauración de bracket ocurrió DE
    VERDAD y con los niveles guardados, en vez de conformarse con que el
    método devolviera algo.

    Args:
        ib_falso: Doble de IB.

    Returns:
        Lista de tuplas ``(acciones, precio de disparo)``.
    """
    return [
        (int(orden.totalQuantity), float(orden.auxPrice))
        for orden in ib_falso.ordenes_colocadas
        if str(orden.action).upper() == "SELL" and orden.orderType == "STP"
    ]


def _targets_colocados(ib_falso: Any) -> list:
    """Profit targets colocados, como pares ``(cantidad, límite)``.

    El espejo de :func:`_stops_colocados`. Hace falta por separado porque un
    target ya rebasado se llena igual de instantáneamente que un stop, y una
    aserción que solo mirase los stops daría por buena una restauración que
    colocó media protección suicida.

    Args:
        ib_falso: Doble de IB.

    Returns:
        Lista de tuplas ``(acciones, precio límite)``.
    """
    return [
        (int(orden.totalQuantity), float(orden.lmtPrice))
        for orden in ib_falso.ordenes_colocadas
        if str(orden.action).upper() == "SELL" and orden.orderType == "LMT"
    ]


def _acciones_en_ib(ib_falso: Any, simbolo: str) -> int:
    """Acciones que el doble reporta ahora mismo en ``positions()``.

    Args:
        ib_falso: Doble de IB.
        simbolo: Ticker.

    Returns:
        Acciones en cartera; ``0`` si la posición ya no se lista.
    """
    return sum(
        int(posicion.position)
        for posicion in ib_falso.posiciones
        if posicion.contract.symbol == simbolo
    )


def _trade_venta(
    ib_falso: Any,
    simbolo: str,
    cantidad: int,
    order_id: int,
    estado: str = "Submitted",
    llenadas: int = 0,
) -> Any:
    """Construye una orden SELL viva en el doble.

    Args:
        ib_falso: Doble de IB.
        simbolo: Ticker.
        cantidad: Acciones.
        order_id: Identificador de la orden.
        estado: Estado que IB reporta para la orden. Por defecto trabajando;
            ponerlo en un estado terminal es lo que permite reproducir el
            incidente del 11/09/2026, donde IB listaba como abiertas órdenes
            que ya había dado por canceladas.
        llenadas: Acciones YA ejecutadas de esa orden. Un valor entre 0 y
            ``cantidad`` describe el fill PARCIAL, que IB nunca marca
            ``Filled`` —ese estado es solo para el fill completo— y que
            sobrevive a la cancelación: la orden acaba ``Cancelled`` con
            ``filled > 0``, habiendo vendido de verdad esas acciones.

    Returns:
        El trade falso, listo para meter en ``trades_de_la_sesion``.
    """
    return _trade(ib_falso, simbolo, cantidad, order_id, "SELL", estado, llenadas)


def _trade_compra(ib_falso: Any, simbolo: str, cantidad: int, order_id: int) -> Any:
    """Igual que :func:`_trade_venta` pero con acción BUY."""
    return _trade(ib_falso, simbolo, cantidad, order_id, "BUY")


def _trade(
    ib_falso: Any,
    simbolo: str,
    cantidad: int,
    order_id: int,
    accion: str,
    estado: str = "Submitted",
    llenadas: int = 0,
) -> Any:
    """Construye un trade falso con contrato y orden coherentes."""
    from tests.conftest import ContratoFalso, EstadoOrdenFalso, OrdenFalsa, TradeFalso

    orden = OrdenFalsa(action=accion, totalQuantity=cantidad)
    orden.orderId = order_id
    return TradeFalso(
        contract=ContratoFalso(symbol=simbolo),
        order=orden,
        estado=EstadoOrdenFalso(
            status=estado,
            filled=llenadas,
            avgFillPrice=ib_falso.precio_mercado if llenadas else 0.0,
        ),
    )
