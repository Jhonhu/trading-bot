"""Fixtures y dobles de prueba compartidos por toda la suite.

Filosofía de estos tests
------------------------
El sistema maneja dinero real, así que los tests no comprueban "que el código
corra" sino **que las protecciones se activen**. Cada test que importa de
verdad está escrito como una pregunta de riesgo: *¿qué pasaría con el capital
si esto fallara?*

Los dobles de prueba imitan a ``ib_insync`` sin necesidad de tenerlo instalado
ni de conectarse a un IBGateway. Eso permite simular escenarios que en la vida
real son difíciles o caros de provocar a propósito: un rechazo de la orden de
protección, un fill parcial, o un login en la cuenta equivocada.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from src.config import Config, load_config, reset_config_cache

RAIZ_PROYECTO = Path(__file__).resolve().parent.parent


# ===========================================================================
# Dobles de las órdenes de ib_insync
# ===========================================================================
class OrdenFalsa:
    """Imita ``ib_insync.Order`` con los campos que usa el bot.

    Attributes:
        action: ``"BUY"`` o ``"SELL"``.
        totalQuantity: Cantidad de acciones.
        orderType: ``"LMT"``, ``"STP"`` o ``"MKT"``.
        lmtPrice: Precio límite.
        auxPrice: Precio de disparo del stop.
        tif: Time In Force.
        ocaGroup: Grupo OCA.
        ocaType: Tipo de OCA.
        transmit: Si la orden se transmite al enviarla.
        parentId: Identificador de la orden padre.
        orderId: Identificador asignado.
    """

    def __init__(
        self,
        action: str = "BUY",
        totalQuantity: int = 0,
        orderType: str = "LMT",
        lmtPrice: float = 0.0,
        auxPrice: float = 0.0,
    ) -> None:
        """Construye una orden falsa SIN identificador asignado.

        Igual que en ib_insync, donde ``Order.orderId`` vale 0 por defecto y solo
        ``placeOrder`` (o ``bracketOrder``) le asigna uno real. Modelarlo así
        importa: una orden construida suelta recibe su identificador en el
        momento del envío, así que su orden es siempre creciente por
        construcción; una orden de bracket lo recibe antes, y ahí sí se puede
        enviar fuera de orden.
        """
        self.orderId = 0
        self.action = action
        self.totalQuantity = totalQuantity
        self.orderType = orderType
        self.lmtPrice = lmtPrice
        self.auxPrice = auxPrice
        self.tif = "DAY"
        self.ocaGroup = ""
        self.ocaType = 0
        self.transmit = True
        self.parentId = 0


def limit_order_falsa(action: str, cantidad: int, precio: float) -> OrdenFalsa:
    """Imita ``ib_insync.LimitOrder``.

    Args:
        action: ``"BUY"`` o ``"SELL"``.
        cantidad: Acciones.
        precio: Precio límite.

    Returns:
        La orden falsa.
    """
    return OrdenFalsa(action, cantidad, "LMT", lmtPrice=precio)


def stop_order_falsa(action: str, cantidad: int, precio: float) -> OrdenFalsa:
    """Imita ``ib_insync.StopOrder``.

    Args:
        action: ``"BUY"`` o ``"SELL"``.
        cantidad: Acciones.
        precio: Precio de disparo.

    Returns:
        La orden falsa.
    """
    return OrdenFalsa(action, cantidad, "STP", auxPrice=precio)


def market_order_falsa(action: str, cantidad: int) -> OrdenFalsa:
    """Imita ``ib_insync.MarketOrder``.

    Args:
        action: ``"BUY"`` o ``"SELL"``.
        cantidad: Acciones.

    Returns:
        La orden falsa.
    """
    return OrdenFalsa(action, cantidad, "MKT")


# Estados en los que ib_insync da una orden por terminada
# (`OrderStatus.DoneStates`, ib_insync/order.py:241). Se copia en vez de
# importarse a propósito: el doble tiene que decir lo que dice la LIBRERÍA, no
# lo que diga la constante del código bajo prueba. Si esa constante se
# equivocara, un doble que la importase se equivocaría con ella y ningún test
# podría verlo.
#
# De aquí sale la diferencia entre `trades()` y `openTrades()`
# (ib_insync/ib.py:477-484), que es justo la que el incidente del 11/09/2026
# puso a prueba.
ESTADOS_TERMINALES_IB = frozenset({"Filled", "Cancelled", "ApiCancelled"})


class EstadoOrdenFalso:
    """Imita ``ib_insync.OrderStatus``.

    Attributes:
        status: Estado textual reportado por IB.
        filled: Acciones ejecutadas.
        avgFillPrice: Precio promedio de ejecución.
    """

    def __init__(self, status: str = "Submitted", filled: int = 0, avgFillPrice: float = 0.0):
        """Inicializa el estado de una orden."""
        self.status = status
        self.filled = filled
        self.avgFillPrice = avgFillPrice


class ContratoFalso:
    """Imita ``ib_insync.Contract``.

    Attributes:
        symbol: Ticker.
        exchange: Bolsa.
        currency: Divisa.
        primaryExchange: Bolsa principal.
    """

    def __init__(self, symbol: str = "NVDA", **kwargs: Any) -> None:
        """Inicializa el contrato falso."""
        self.symbol = symbol
        self.exchange = kwargs.get("exchange", "SMART")
        self.currency = kwargs.get("currency", "USD")
        self.primaryExchange = kwargs.get("primaryExchange", "NASDAQ")


class TradeFalso:
    """Imita ``ib_insync.Trade``.

    Attributes:
        contract: Contrato asociado.
        order: Orden asociada.
        orderStatus: Estado de la orden.
    """

    def __init__(self, contract: ContratoFalso, order: OrdenFalsa, estado: EstadoOrdenFalso):
        """Inicializa el trade falso."""
        self.contract = contract
        self.order = order
        self.orderStatus = estado


class BracketFalso:
    """Imita el ``BracketOrder`` que devuelve ``ib.bracketOrder()``.

    Attributes:
        parent: Orden de entrada.
        takeProfit: Orden de profit target.
        stopLoss: Orden de stop-loss.
    """

    def __init__(self, parent: OrdenFalsa, takeProfit: OrdenFalsa, stopLoss: OrdenFalsa):
        """Inicializa el bracket falso."""
        self.parent = parent
        self.takeProfit = takeProfit
        self.stopLoss = stopLoss


@dataclass
class EjecucionFalsa:
    """Imita ``ib_insync.Execution``.

    Attributes:
        side: ``"SLD"`` para venta, ``"BOT"`` para compra, como hace IB.
        shares: Acciones ejecutadas.
        price: Precio de ejecución.
        orderId: Orden que la originó.
        time: Instante de la ejecución.
    """

    side: str
    shares: float
    price: float
    orderId: int = 0
    time: Any = None


@dataclass
class FillFalso:
    """Imita ``ib_insync.Fill``: un contrato y su ejecución.

    Attributes:
        contract: Contrato ejecutado.
        execution: Detalle de la ejecución.
    """

    contract: Any
    execution: EjecucionFalsa


class EventoFalso:
    """Imita los eventos de ``eventkit`` que expone ib_insync."""

    def __init__(self) -> None:
        """Inicializa la lista de suscriptores."""
        self.suscriptores: List[Any] = []

    def __iadd__(self, callback: Any) -> "EventoFalso":
        """Registra un suscriptor con la sintaxis ``evento += callback``."""
        self.suscriptores.append(callback)
        return self

    def __isub__(self, callback: Any) -> "EventoFalso":
        """Da de baja un suscriptor con la sintaxis ``evento -= callback``.

        Igual que ``eventkit``, dar de baja algo que no estaba suscrito no es
        un error.
        """
        if callback in self.suscriptores:
            self.suscriptores.remove(callback)
        return self

    def emitir(self, *args: Any, **kwargs: Any) -> None:
        """Dispara el evento hacia todos los suscriptores."""
        for callback in self.suscriptores:
            callback(*args, **kwargs)


class ValorCuentaFalso:
    """Imita ``ib_insync.AccountValue``.

    Attributes:
        tag: Nombre del valor.
        value: Valor como texto.
        currency: Divisa.
    """

    def __init__(self, tag: str, value: str, currency: str = "USD") -> None:
        """Inicializa el valor de cuenta."""
        self.tag = tag
        self.value = value
        self.currency = currency


class PosicionFalsa:
    """Imita ``ib_insync.Position``.

    Attributes:
        account: Cuenta.
        contract: Contrato.
        position: Acciones (positivo = largo).
        avgCost: Costo promedio.
    """

    def __init__(self, account: str, symbol: str, position: int, avgCost: float) -> None:
        """Inicializa la posición falsa."""
        self.account = account
        self.contract = ContratoFalso(symbol)
        self.position = position
        self.avgCost = avgCost


# ===========================================================================
# Doble del cliente IB
# ===========================================================================
class IBFalso:
    """Doble de ``ib_insync.IB`` con control total del comportamiento.

    Permite simular los escenarios que importan: fills parciales, rechazos de
    órdenes de protección, y cuentas distintas a la esperada.

    Attributes:
        cuentas: Cuentas que reporta ``managedAccounts()``.
        conectado: Si la conexión está viva.
        ordenes_colocadas: Historial de órdenes enviadas, para las aserciones.
        trades_de_la_sesion: Todos los trades de la sesión, como
            ``wrapper.trades`` en ib_insync. ``trades()`` los devuelve enteros y
            ``openTrades()`` filtra los terminales, igual que la librería.
        rechazar_ordenes_proteccion: Si ``True``, toda orden SELL se rechaza.
        fallar_al_colocar_proteccion: Si ``True``, ``placeOrder`` de una SELL
            lanza una excepción.
        fill_parcial: Cantidad a ejecutar en la entrada. ``None`` = completa.
    """

    # Techo por encima del cual un "precio" deja de ser un precio y pasa a ser
    # un centinela (`UNSET_DOUBLE` de ib_insync vale 1.8e308). Ninguna acción
    # de este universo cotiza cerca de este número.
    PRECIO_MAXIMO_PLAUSIBLE = 1_000_000.0
    PRECIO_POR_DEFECTO = 100.0

    def __init__(
        self,
        cuentas: Optional[List[str]] = None,
        patrimonio: float = 50_000.0,
        day_trades_restantes: int = -1,
    ) -> None:
        """Inicializa el doble con valores razonables por defecto."""
        self.cuentas = cuentas if cuentas is not None else ["DU1234567"]
        self.conectado = True
        self.patrimonio = patrimonio
        self.day_trades_restantes = day_trades_restantes

        # `ordenes_colocadas` solo recoge las ACEPTADAS. `intentos_de_envio`
        # recoge todas, incluidas las que IB rechaza: sin eso, una aserción
        # sobre el orden de los identificadores no vería precisamente la que
        # llegó fuera de orden.
        self.ordenes_colocadas: List[OrdenFalsa] = []
        self.intentos_de_envio: List[OrdenFalsa] = []
        self.ordenes_canceladas: List[OrdenFalsa] = []
        self.trades_de_la_sesion: List[TradeFalso] = []
        self.posiciones: List[PosicionFalsa] = []

        self.rechazar_ordenes_proteccion = False
        self.fallar_al_colocar_proteccion = False
        # Como IB real (S1, confirmado el 26/10/2026): ver `placeOrder`.
        self.colocadas_en_sesion = True
        self.fill_parcial: Optional[int] = None
        self.fill_entrada_cero = False
        # Igual que `fill_entrada_cero` pero del otro lado: una venta a mercado
        # que sale y NO se llena (mercado halted, iliquidez). Es el único modo
        # de dejar la posición viva con las protecciones ya canceladas, que es
        # el escenario F1 del cierre manual.
        self.fill_venta_cero = False
        # Fill parcial de una VENTA a mercado: IB llena 1200 de 2147 y para.
        # Sin esto no se puede probar el reintento único del cierre manual.
        self.cantidad_fill_parcial: Optional[int] = None
        # Si la iliquidez persiste, ninguna venta se llena entera: el reintento
        # tampoco deja la posición plana. Sin esta variante, un bucle de
        # reintentos y un reintento único serían indistinguibles.
        self.fill_parcial_persistente = False
        # Venta a mercado cuya ESPERA DE FILL expira con la orden todavía
        # trabajando: `_esperar_fill` solo sondea hasta el timeout y
        # `cerrar_posicion_a_mercado` devuelve (False, 0.0) sin cancelar nada.
        # El fill llega después, así que `positions()` SÍ cambia mientras la
        # orden sigue viva en `openTrades()`. Sin poder expresar ese estado,
        # ningún test podría distinguir "protege lo que IB reporta ahora" de
        # "protege la cantidad de antes de vender", que es la que deja un
        # bracket de más encima de una venta viva: la receta del corto.
        self.venta_se_llena_tras_la_espera: Optional[int] = None
        # ...y encima IB no la deja retirar: acepta el `cancelOrder` y la orden
        # sigue trabajando. Es el peor estado posible del cierre manual —una
        # venta viva que no se puede matar—, y el único que prohíbe colocar
        # NADA encima.
        self.venta_atascada_no_cancelable = False
        # Caída de la sesión al enviar una orden: `placeOrder` lanza y el
        # cliente pasa a desconectado, que es lo que ve el bot cuando se corta
        # el socket a mitad de una operación (F4). Tienen que ir juntas: si el
        # doble solo lanzara, el bot no podría distinguir F4 —"no sé si la
        # venta salió"— de una venta que simplemente no se llenó.
        self.lanzar_en_place_order = False
        # Precio al que se llena la entrada. `None` = al límite, que es el
        # PEOR caso. En IB real una orden límite marketable se llena al precio
        # de mercado, que suele ser mejor que el límite: el límite es un techo,
        # no el precio pactado. Poder fijarlo es lo que permite probar el
        # slippage con signo, en las dos direcciones.
        self.precio_fill: Optional[float] = None
        # Acciones que una pata de protección SUPERVIVIENTE se lleva por
        # delante a la vez que la venta a mercado. La cancelación puede
        # reportarse completa y la orden estar todavía en vuelo del lado de
        # IB: si se llena, la cuenta acaba CORTA. Sin poder expresarlo aquí,
        # ningún test podría llevar al bot a ese estado, que es exactamente la
        # catástrofe que el orden cancelar → verificar → vender existe para
        # evitar.
        self.acciones_de_pata_superviviente: int = 0
        # Ejecuciones que devolverá `fills()`. Es la caché del wrapper de
        # ib_insync: así es como el bot averigua a qué precio cerró IB una
        # posición al saltar el stop o el target.
        self.ejecuciones: List[Any] = []

        # Rechazo de negocio de IB sobre la orden de ENTRADA (margen
        # insuficiente, instrumento halted, restricción de compliance).
        #
        # Se modela como IB lo hace de verdad: placeOrder NO lanza, devuelve un
        # Trade y la orden aparece en estado 'Cancelled'. El motivo llega por
        # separado, vía errorEvent.
        self.rechazar_entrada = False
        self.estado_rechazo_entrada = "Cancelled"
        self.error_entrada: Optional[tuple] = None

        # Estado de halt que devolverá el ticker (generic tick 49 de IB):
        #   nan = el tick nunca llegó   0 = negociando
        #   1   = halted                2 = halted por volatilidad
        self.halted: float = float("nan")
        self.generic_ticks_solicitados: List[str] = []

        # Precio que devolverá `reqMktData`. ``None`` simula una cuenta sin
        # suscripción de datos: IB responde Error 10089 y no llega ningún tick.
        self.precio_mercado: Optional[float] = 120.0

        # Precio por símbolo, para los flujos que consultan varios a la vez
        # (el panorama). Lo que no esté aquí cae en `precio_mercado`.
        self.precios_por_simbolo: Dict[str, Optional[float]] = {}

        # Contratos a los que se pidió dato de mercado, en orden. Sirve para
        # comprobar que la consulta por lotes suscribe TODO antes de dormir:
        # si volviera a dormir una vez por símbolo, el bot bloquearía el hilo
        # dos minutos cada media hora.
        self.contratos_suscritos: List[Any] = []

        # Cada `sleep` que pidió el bot, en segundos. El panorama debe dormir
        # UNA vez por lote, no una vez por símbolo.
        self.esperas: List[float] = []

        # Tipo de dato que IB dice haber servido. 1 = en vivo. Ponerlo en 3
        # simula el caso real de esta cuenta: dato diferido ~15 min.
        self.tipo_dato_servido: int = 1
        self.tipos_de_dato_solicitados: List[int] = []

        self.disconnectedEvent = EventoFalso()
        self.errorEvent = EventoFalso()
        self._trades_por_orden: Dict[int, TradeFalso] = {}

        # Contador de identificadores y control del requisito de IB de que los
        # orderId lleguen en orden CRECIENTE. Ver placeOrder.
        self._siguiente_order_id = 1000
        self._mayor_order_id_enviado = 0
        self.ordenes_rechazadas_por_id: List[Dict[str, Any]] = []

        # Órdenes cuya cancelación IB IGNORA: la petición sale, IB no la aplica
        # y la orden sigue TRABAJANDO (`Submitted`, no `PendingCancel`). Modela
        # el fallo F3 del diseño: sin esto no se puede escribir el test que
        # prueba que el bot NO vende con una pata de protección superviviente.
        self.cancelaciones_que_fallan: set = set()

        # Si IB llega a CONFIRMAR las cancelaciones pedidas.
        #
        # `IB.cancelOrder` (ib_insync/ib.py:697-706) marca el trade local como
        # `PendingCancel` de forma SÍNCRONA y vuelve. `PendingCancel` no es un
        # estado terminal, así que la orden sigue apareciendo en `openTrades()`
        # hasta que llega la confirmación de IB por el bucle de eventos. Los dos
        # desenlaces son reales y tienen consecuencias opuestas:
        #
        #   True  → IB confirma y el estado pasa a `Cancelled` (el 11/09/2026:
        #           `Error 202: Order Canceled` para las órdenes 93 y 94).
        #   False → nunca llega confirmación y la orden se queda en
        #           `PendingCancel` más allá del plazo. Es la única lectura
        #           segura: puede seguir viva, así que cuenta como superviviente.
        #
        # La confirmación se aplica al ceder el control al bucle de eventos
        # (`sleep`), no al leer: leerla en la lectura haría indistinguible
        # "esperar a IB" de "clasificar al instante", que es exactamente el
        # error que causó el incidente.
        self.ib_confirma_cancelaciones = True
        self._cancelaciones_sin_confirmar: set = set()

        # Patas que, en vez de confirmar su cancelación, SE LLENAN durante la
        # espera: la carrera real entre `cancelOrder` y el mercado.
        #
        # Un stop en el precio o por debajo de él tiene las dos salidas vivas a
        # la vez, y la espera de confirmación que arregló el incidente del
        # 11/09/2026 dura entre 0,5 y 10 segundos. Si gana el mercado, el
        # estado pasa a `Filled`, que TAMBIÉN es terminal (`DoneStates`): la
        # pata no sobrevive, la cancelación sale `completa` y el llamador
        # tendría permiso para vender una cantidad que esa misma pata acaba de
        # vender. Por eso la posición se reduce aquí igual que en una venta a
        # mercado: sin eso, ningún test podría distinguir "cancelada" de
        # "ejecutada", que es la diferencia entre quedar plano y quedar CORTO.
        self.patas_que_se_llenan_al_cancelar: set = set()

        # Patas cuyo fill IB ya reporta pero que la CACHE DE POSICIONES todavía
        # no refleja. Es el desfase real, no una rareza del doble.
        #
        # `IB.positions()` (ib.py:429-441) es una lectura pura de un diccionario
        # que alimenta el callback `position` (wrapper.py:291-305), asíncrono y
        # separado del `execDetails`/`orderStatus` que trae el fill. Los dos
        # mensajes llegan por el socket en instantes distintos, así que existe
        # una ventana —de milisegundos, pero real— en la que la orden consta
        # `Filled` y `positions()` sigue devolviendo la cantidad de antes.
        #
        # Acoplar las dos señales en el doble (marcar `Filled` y descontar la
        # posición en la misma sentencia) hacía IMPOSIBLE escribir el test de
        # esa ventana: cualquier guarda que releyera la posición parecía
        # suficiente. Separarlas es lo que permite pinar que el bot no se fía de
        # una lectura rezagada cuando ya tiene la señal determinista del fill.
        self.fills_sin_reflejo_en_posiciones: set = set()

        # Reloj lógico para poder demostrar el ORDEN relativo entre llamadas,
        # no solo que ambas ocurrieron. Sin esto, un test no podría comprobar
        # que la cancelación de las protecciones sucedió ANTES de colocar la
        # venta a mercado (invertir ese orden deja una SELL contra una
        # posición ya en cero).
        self._reloj_logico = 0
        self.momento_cancelacion: Optional[int] = None
        self._momentos_colocacion: Dict[int, int] = {}

    def _nuevo_order_id(self) -> int:
        """Emula ``client.getReqId()``: identificadores estrictamente crecientes."""
        self._siguiente_order_id += 1
        return self._siguiente_order_id

    # ---------------------------------------------------------------- conexión
    def isConnected(self) -> bool:
        """Devuelve si la conexión está viva."""
        return self.conectado

    def connect(self, host: str, port: int, clientId: int = 1, timeout: int = 20) -> None:
        """Simula una conexión exitosa."""
        self.conectado = True

    def disconnect(self) -> None:
        """Simula una desconexión."""
        self.conectado = False

    def sleep(self, segundos: float) -> None:
        """Cede el control al "bucle de eventos" sin esperar de verdad.

        No duerme —en tests no interesa el tiempo real— pero sí hace lo único
        que hace correr el reloj de IB: procesar los mensajes pendientes. En
        ib_insync las confirmaciones de cancelación llegan por ahí, así que un
        flujo que no ceda nunca el control jamás las verá. Modelarlo aquí es lo
        que permite distinguir "espera a que IB confirme" de "clasifica al
        instante tras pedir la cancelación".

        Args:
            segundos: Ignorado; se acepta por compatibilidad con ``IB.sleep``.
        """
        self.esperas.append(segundos)
        if self.ib_confirma_cancelaciones:
            self._confirmar_cancelaciones_pendientes()

    def _confirmar_cancelaciones_pendientes(self) -> None:
        """Aplica lo que IB tenía en cola: confirmaciones... o fills.

        La petición de cancelación y el disparo de la pata corren en paralelo
        del lado de IB, y solo una de las dos llega primero. Ver
        ``patas_que_se_llenan_al_cancelar``.
        """
        if not self._cancelaciones_sin_confirmar:
            return
        for trade in self.trades_de_la_sesion:
            order_id = getattr(trade.order, "orderId", None)
            if order_id not in self._cancelaciones_sin_confirmar:
                continue
            if order_id in self.patas_que_se_llenan_al_cancelar:
                cantidad = int(trade.order.totalQuantity)
                trade.orderStatus = EstadoOrdenFalso(
                    "Filled",
                    cantidad,
                    self._precio_de_fill(trade.order, trade.contract.symbol),
                )
                # La pata VENDIÓ: la posición ya no está. Modelarlo es lo que
                # permite que un test compruebe que el bot relee la cantidad en
                # vez de fiarse de la foto de antes de cancelar.
                #
                # Pero el descuento es una señal SEPARADA del estado de la
                # orden, y llega más tarde: ver
                # `fills_sin_reflejo_en_posiciones`. Que las dos salieran juntas
                # de aquí era lo que impedía escribir el test de la ventana de
                # desfase.
                if order_id not in self.fills_sin_reflejo_en_posiciones:
                    self._reducir_posicion(trade.contract.symbol, cantidad)
                continue
            trade.orderStatus = EstadoOrdenFalso(
                "Cancelled",
                trade.orderStatus.filled,
                trade.orderStatus.avgFillPrice,
            )
        self._cancelaciones_sin_confirmar.clear()

    # ------------------------------------------------------------------ cuenta
    def managedAccounts(self) -> List[str]:
        """Devuelve las cuentas configuradas en el doble."""
        return list(self.cuentas)

    def accountValues(self, account: str = "") -> List[ValorCuentaFalso]:
        """Devuelve valores de cuenta coherentes con ``patrimonio``."""
        return [
            ValorCuentaFalso("NetLiquidation", str(self.patrimonio)),
            ValorCuentaFalso("AvailableFunds", str(self.patrimonio * 0.9)),
            ValorCuentaFalso("BuyingPower", str(self.patrimonio * 2)),
            ValorCuentaFalso("UnrealizedPnL", "0"),
            ValorCuentaFalso("RealizedPnL", "0"),
            ValorCuentaFalso("DayTradesRemaining", str(self.day_trades_restantes)),
        ]

    def positions(self, account: str = "") -> List[PosicionFalsa]:
        """Devuelve las posiciones configuradas en el doble."""
        return list(self.posiciones)

    def trades(self) -> List[TradeFalso]:
        """Todos los trades de la sesión, terminales incluidos.

        Espejo de ``IB.trades()`` (ib_insync/ib.py:477-479), que devuelve
        ``wrapper.trades`` sin filtrar. Es la ÚNICA lectura desde la que se
        puede comprobar que una orden llegó a un estado terminal: a través de
        ``openTrades()`` la pregunta no tiene respuesta, porque esa lista ya
        filtró por exactamente ese criterio.

        Returns:
            Todos los trades, en el orden en que se registraron.
        """
        return list(self.trades_de_la_sesion)

    def openTrades(self) -> List[TradeFalso]:
        """Los trades que NO están en estado terminal.

        Copia literal de ``IB.openTrades()`` (ib_insync/ib.py:481-484). El
        filtro importa: una orden ya `Cancelled` NUNCA sale por aquí, así que
        cualquier comprobación de estado hecha sobre esta lista es vacua.

        Returns:
            Los trades vivos, incluidos los ``PendingCancel``.
        """
        return [
            trade
            for trade in self.trades_de_la_sesion
            if trade.orderStatus.status not in ESTADOS_TERMINALES_IB
        ]

    # --------------------------------------------------------------- contratos
    def qualifyContracts(self, contrato: Any) -> List[Any]:
        """Devuelve el contrato tal cual, como si IB lo hubiera validado.

        Sin conexión LANZA, como ib_insync (`client.send` → `ConnectionError('Not
        connected')`): confirmado contra la cuenta paper el 26/10/2026, supuesto
        S4 de `scripts/verificar_supuestos_del_doble.py`. Hasta ese día el doble
        lo devolvía igual, y una prueba de `asegurar_proteccion` no veía el
        defecto de calificar el contrato fuera del `try`.
        """
        if not self.conectado:
            raise ConnectionError("Not connected")
        return [contrato]

    # ---------------------------------------------------------------- órdenes
    def bracketOrder(
        self,
        action: str,
        quantity: int,
        limitPrice: float,
        takeProfitPrice: float,
        stopLossPrice: float,
        **kwargs: Any,
    ) -> BracketFalso:
        """Construye un bracket igual que ib_insync: padre + dos hijas.

        Reproduce el comportamiento real: el padre no transmite, y las hijas
        llevan su ``parentId``.
        """
        # Mismo orden de asignación que ib_insync (ib.py:596-612):
        #   parent = N, takeProfit = N+1, stopLoss = N+2
        # Es la razón de que el orden de ENVÍO no sea libre.
        padre = OrdenFalsa(action, quantity, "LMT", lmtPrice=limitPrice)
        padre.orderId = self._nuevo_order_id()
        padre.transmit = False

        contraria = "SELL" if action == "BUY" else "BUY"
        target = OrdenFalsa(contraria, quantity, "LMT", lmtPrice=takeProfitPrice)
        target.orderId = self._nuevo_order_id()
        target.parentId = padre.orderId
        target.transmit = False

        stop = OrdenFalsa(contraria, quantity, "STP", auxPrice=stopLossPrice)
        stop.orderId = self._nuevo_order_id()
        stop.parentId = padre.orderId
        stop.transmit = True

        return BracketFalso(padre, target, stop)

    def fills(self) -> List[Any]:
        """Devuelve las ejecuciones registradas.

        Returns:
            Lista de ``FillFalso``.
        """
        return list(self.ejecuciones)

    def _precio_de_fill(self, orden: OrdenFalsa, simbolo: Optional[str] = None) -> float:
        """Precio al que se ejecuta una orden.

        Un precio límite solo vale como precio de ejecución si es un precio.
        Una orden de mercado no lleva ninguno, y en ib_insync ese campo no
        viene a cero sino a ``UNSET_DOUBLE`` (``sys.float_info.max``), que es
        *truthy*: devolverlo tal cual metería 1.8e308 en la bitácora como
        precio de venta, desbordaría el P&L a infinito y mandaría un importe
        de 309 cifras por Telegram, con toda la suite en verde. De ahí que se
        exija una magnitud plausible antes de aceptarlo.

        Para una orden sin precio límite utilizable se usa el coste medio de
        la posición que se está tocando. Un número fijo también "no revienta",
        pero produce un P&L absurdo —vender NVDA a $100 son $281k de pérdida
        inventada— que nadie mira y que enmascara justo lo que estos tests
        vigilan.

        Args:
            orden: Orden enviada.
            simbolo: Ticker de la orden, si el llamador lo conoce.

        Returns:
            ``precio_fill`` si el test lo fijó; si no, el precio límite cuando
            es utilizable, el coste medio de la posición cuando no lo es, y
            como último recurso el precio por defecto del doble.
        """
        if self.precio_fill is not None:
            return float(self.precio_fill)

        limite = float(getattr(orden, "lmtPrice", 0.0) or 0.0)
        if 0.0 < limite < self.PRECIO_MAXIMO_PLAUSIBLE:
            return limite

        if simbolo is not None:
            for posicion in self.posiciones:
                if posicion.contract.symbol == simbolo and posicion.avgCost:
                    return float(posicion.avgCost)
        return self.PRECIO_POR_DEFECTO

    def momento_colocacion(self, orden: OrdenFalsa) -> Optional[int]:
        """Marca del reloj lógico en que se envió ``orden`` a ``placeOrder``.

        Args:
            orden: Orden ya enviada.

        Returns:
            La marca, o ``None`` si esta orden nunca pasó por ``placeOrder``.
        """
        return self._momentos_colocacion.get(id(orden))

    def _llenado_de_venta(self, orden: OrdenFalsa) -> int:
        """Cuántas acciones absorbe el mercado de una venta a mercado.

        Modela los tres comportamientos que el cierre manual tiene que saber
        distinguir: la venta que se llena entera, la que sale y no se llena en
        absoluto (F1) y la que se llena a medias (F2).

        Args:
            orden: Orden de venta enviada.

        Returns:
            Acciones ejecutadas, entre ``0`` y las pedidas.
        """
        pedidas = int(orden.totalQuantity)
        if self.fill_venta_cero:
            return 0
        if self.cantidad_fill_parcial is None:
            return pedidas

        llenado = min(int(self.cantidad_fill_parcial), pedidas)
        if not self.fill_parcial_persistente:
            # Un único fill parcial: el siguiente intento se llena entero.
            self.cantidad_fill_parcial = None
            return llenado

        # Mientras la iliquidez persista, el libro no absorbe la orden entera.
        # Se deja una acción sin vender en vez de llenar cero para que un
        # llamador que reintentara en BUCLE acabe terminando —y falle su
        # aserción— en vez de colgar la suite pidiendo siempre lo mismo.
        if llenado >= pedidas > 1:
            return pedidas - 1
        return llenado

    def placeOrder(self, contrato: Any, orden: OrdenFalsa) -> TradeFalso:
        """Simula el envío de una orden a IB.

        Modela el requisito de ``orderId`` CRECIENTE
        ------------------------------------------
        IB rechaza con ``Error 103: Duplicate order id`` toda orden nueva cuyo
        identificador no sea mayor que el de la última enviada por ese cliente.

        Este doble no lo modelaba, y por eso un fallo real —enviar las hijas de
        un bracket en el orden N, N+2, N+1— pasó 386 tests en verde mientras en
        producción impedía ejecutar cualquier entrada. Modelarlo aquí es lo que
        hace que el fallo no pueda repetirse en silencio.

        Como en ib_insync, una orden con ``orderId == 0`` recibe el suyo en este
        momento (y por tanto siempre es creciente), y reenviar una ya conocida
        es una modificación, no una orden nueva.
        """
        if self.lanzar_en_place_order:
            # Se corta antes de registrar nada: una orden que no llegó a IB no
            # está enviada, y el cliente queda desconectado como en una caída
            # real de la sesión.
            self.conectado = False
            raise ConnectionError("Se perdió la conexión con IBGateway (simulado)")

        es_modificacion = orden.orderId in self._trades_por_orden
        venta_atascada = False

        if orden.orderId == 0:
            orden.orderId = self._nuevo_order_id()

        self.intentos_de_envio.append(orden)
        self._reloj_logico += 1
        self._momentos_colocacion[id(orden)] = self._reloj_logico

        if not es_modificacion:
            if orden.orderId <= self._mayor_order_id_enviado:
                self.ordenes_rechazadas_por_id.append(
                    {
                        "orderId": orden.orderId,
                        "mayor_enviado": self._mayor_order_id_enviado,
                        "tipo": orden.orderType,
                        "action": orden.action,
                    }
                )
                trade = TradeFalso(
                    contrato,
                    orden,
                    EstadoOrdenFalso("Cancelled", 0, 0.0),
                )
                self.errorEvent.emitir(
                    orden.orderId, 103, "Duplicate order id", contrato
                )
                self._trades_por_orden[orden.orderId] = trade
                return trade
            self._mayor_order_id_enviado = orden.orderId

        es_proteccion = orden.action == "SELL" and orden.orderType in ("STP", "LMT")

        if es_proteccion and self.fallar_al_colocar_proteccion:
            raise RuntimeError("IB rechazó la orden de protección (simulado)")

        self.ordenes_colocadas.append(orden)

        if es_proteccion and self.rechazar_ordenes_proteccion:
            estado = EstadoOrdenFalso("Cancelled", 0, 0.0)
        elif orden.action == "BUY" and self.rechazar_entrada:
            # Rechazo de negocio: la orden queda muerta y el motivo se emite por
            # errorEvent, igual que hace IB.
            estado = EstadoOrdenFalso(self.estado_rechazo_entrada, 0, 0.0)
            if self.error_entrada is not None:
                codigo, texto = self.error_entrada
                self.errorEvent.emitir(orden.orderId, codigo, texto, contrato)
        elif orden.action == "BUY":
            if self.fill_entrada_cero:
                estado = EstadoOrdenFalso("Submitted", 0, 0.0)
            elif self.fill_parcial is not None:
                estado = EstadoOrdenFalso(
                    "Submitted",
                    self.fill_parcial,
                    self._precio_de_fill(orden, contrato.symbol),
                )
            else:
                estado = EstadoOrdenFalso(
                    "Filled",
                    int(orden.totalQuantity),
                    self._precio_de_fill(orden, contrato.symbol),
                )
        elif orden.orderType == "MKT":
            pedidas = int(orden.totalQuantity)
            venta_atascada = (
                orden.action == "SELL" and self.venta_se_llena_tras_la_espera is not None
            )
            if venta_atascada:
                # La espera vence viendo CERO llenado —es lo único que el
                # executor llega a mirar—, pero el fill sí ocurre después y la
                # orden se queda trabajando en IB.
                llenado = min(int(self.venta_se_llena_tras_la_espera), pedidas)
                estado = EstadoOrdenFalso("Submitted", 0, 0.0)
            else:
                llenado = self._llenado_de_venta(orden) if orden.action == "SELL" else pedidas
                precio_venta = (
                    self._precio_de_fill(orden, contrato.symbol) if llenado > 0 else 0.0
                )
                estado = EstadoOrdenFalso(
                    "Filled" if llenado >= pedidas else "Submitted", llenado, precio_venta
                )
            if orden.action == "SELL":
                # Honesto igual que `cancelOrder`: sin esto, `positions()`
                # seguiría reportando la cantidad de ANTES de vender, y
                # `_acciones_restantes` no podría comprobar de verdad que
                # pregunta a IB en vez de fiarse del resultado de la venta.
                # Se descuenta lo LLENADO, no lo pedido: un fill parcial deja
                # remanente en cartera, y descontar la orden entera lo
                # esconderría. Las dos ventas se aplican de una sola vez porque
                # una posición que toca cero deja de listarse: en dos pasos, la
                # pata superviviente no encontraría nada que vender y el corto
                # no llegaría a existir.
                self._reducir_posicion(
                    contrato.symbol,
                    llenado + int(self.acciones_de_pata_superviviente),
                )
        else:
            estado = EstadoOrdenFalso("Submitted", 0, 0.0)

        # ── Gating de `transmit` ──────────────────────────────────────────
        # Una orden con transmit=False queda RETENIDA en IB: no trabaja hasta
        # que llega la que transmite y libera el grupo. Modelarlo importa porque
        # es lo que convirtió el fallo de orderId en el síntoma real: la orden
        # que llevaba transmit=True fue rechazada, nadie liberó el grupo, y la
        # orden padre se quedó en PendingSubmit indefinidamente sin llenarse.
        if orden.action == "BUY" and not orden.transmit:
            estado = EstadoOrdenFalso("PendingSubmit", 0, 0.0)

        trade = TradeFalso(contrato, orden, estado)
        self._trades_por_orden[orden.orderId] = trade

        # En IB real, lo que este cliente coloca aparece en `openTrades()`:
        # CONFIRMADO contra la cuenta paper el 26/10/2026
        # (`scripts/verificar_supuestos_del_doble.py`, supuesto S1). Por eso es
        # el defecto desde ese día. Al activarlo solo cambió una prueba de 1383,
        # y por un supuesto suyo, no por un defecto del bot. Se puede apagar
        # (`colocadas_en_sesion = False`) en una prueba que construya la sesión
        # a mano y necesite controlarla entera.
        if self.colocadas_en_sesion and trade not in self.trades_de_la_sesion:
            self.trades_de_la_sesion.append(trade)

        if venta_atascada:
            # Sigue en `openTrades()`: nadie la canceló, y ahí es donde tiene
            # que encontrarla quien pretenda colocar otra venta sobre el mismo
            # símbolo sin dejar la cuenta corta.
            self.trades_de_la_sesion.append(trade)
            if self.venta_atascada_no_cancelable:
                self.cancelaciones_que_fallan.add(orden.orderId)

        if orden.transmit and getattr(orden, "parentId", 0):
            self._liberar_grupo(orden.parentId)

        return trade

    def _reducir_posicion(self, simbolo: str, cantidad: int) -> None:
        """Refleja en ``positions()`` el efecto de una venta a mercado llenada.

        IB real actualiza la posición en cuanto la venta se ejecuta. Sin
        modelarlo, una posición cerrada seguiría apareciendo con su cantidad
        original y ningún test podría distinguir "el bot pregunta a IB si
        quedó plano" de "el bot se fía del resultado de la venta".

        Vender más acciones de las que hay deja la posición NEGATIVA, no en
        cero: así es como IB reporta una cuenta corta. Recortar con
        ``max(0, ...)`` haría el doble incapaz de representar un corto, y con
        ello ningún test podría comprobar que el bot lo detecta.

        Args:
            simbolo: Ticker vendido.
            cantidad: Acciones ejecutadas en la venta.
        """
        for posicion in self.posiciones:
            if posicion.contract.symbol == simbolo:
                posicion.position = posicion.position - cantidad
        # Igual que IB real: una posición en cero deja de listarse; una
        # negativa sí se lista, porque es una posición corta abierta.
        self.posiciones = [p for p in self.posiciones if p.position != 0]

    def _liberar_grupo(self, parent_id: int) -> None:
        """Activa una orden padre retenida cuando su grupo se transmite.

        Args:
            parent_id: Identificador de la orden padre a liberar.
        """
        trade_padre = self._trades_por_orden.get(parent_id)
        if trade_padre is None or trade_padre.orderStatus.status != "PendingSubmit":
            return

        orden = trade_padre.order
        if self.rechazar_entrada:
            trade_padre.orderStatus = EstadoOrdenFalso(self.estado_rechazo_entrada, 0, 0.0)
            if self.error_entrada is not None:
                codigo, texto = self.error_entrada
                self.errorEvent.emitir(orden.orderId, codigo, texto, trade_padre.contract)
        elif self.fill_entrada_cero:
            trade_padre.orderStatus = EstadoOrdenFalso("Submitted", 0, 0.0)
        elif self.fill_parcial is not None:
            trade_padre.orderStatus = EstadoOrdenFalso(
                "Submitted",
                self.fill_parcial,
                self._precio_de_fill(orden, trade_padre.contract.symbol),
            )
        else:
            trade_padre.orderStatus = EstadoOrdenFalso(
                "Filled",
                int(orden.totalQuantity),
                self._precio_de_fill(orden, trade_padre.contract.symbol),
            )

    def cancelOrder(self, orden: OrdenFalsa) -> None:
        """Pide la cancelación y marca el trade ``PendingCancel``, como IB.

        Copia el comportamiento de ``IB.cancelOrder`` (ib_insync/ib.py:697-706):
        la petición sale al socket y el trade local pasa a ``PendingCancel`` de
        forma SÍNCRONA, antes de volver. Ese estado NO es terminal, así que la
        orden sigue apareciendo en ``openTrades()``.

        La orden solo llega a ``Cancelled`` cuando IB lo confirma, y eso ocurre
        al ceder el control al bucle de eventos (ver :meth:`sleep`). Modelarlo
        al revés —desaparecer de las abiertas en el acto— era lo que hacía que
        los tests certificaran un flujo que en producción no podía funcionar:
        el 11/09/2026 el bot clasificó las patas mientras seguían en
        ``PendingCancel``, las contó como supervivientes y no vendió.

        Args:
            orden: Orden a cancelar.
        """
        self.ordenes_canceladas.append(orden)
        self._reloj_logico += 1
        self.momento_cancelacion = self._reloj_logico
        order_id = getattr(orden, "orderId", None)
        if order_id in self.cancelaciones_que_fallan:
            # IB ignora la petición: la orden se queda TRABAJANDO, no en
            # `PendingCancel`. Es el peor caso y el que prohíbe vender.
            return

        trade = next((t for t in self.trades_de_la_sesion if t.order is orden), None)
        if trade is None or trade.orderStatus.status in ESTADOS_TERMINALES_IB:
            # `IB.cancelOrder` no toca un trade ya terminado (`isDone()`): es
            # lo que provoca el `Error 10148` cuando alguien lo intenta.
            return

        trade.orderStatus = EstadoOrdenFalso(
            "PendingCancel", trade.orderStatus.filled, trade.orderStatus.avgFillPrice
        )
        self._cancelaciones_sin_confirmar.add(order_id)

    # -------------------------------------------------------------------- datos
    def reqMktData(self, contrato: Any, *args: Any, **kwargs: Any) -> Any:
        """Devuelve un ticker falso con precio y estado de halt configurables.

        El primer argumento posicional es ``genericTickList``. Se registra para
        que un test pueda comprobar que el bot pide el tick 49: si no lo pidiera,
        ``ticker.halted`` sería ``nan`` para siempre y la detección de halt no
        funcionaría nunca en producción.
        """
        self.generic_ticks_solicitados.append(args[0] if args else kwargs.get("genericTickList", ""))
        self.contratos_suscritos.append(contrato)
        halted = self.halted
        # `precio_mercado` es un único número global, que basta para los flujos
        # de un solo símbolo. El panorama mira los 16 a la vez, así que necesita
        # poder darle un precio distinto a cada uno; si el test no lo declara,
        # se sigue usando el global de siempre.
        simbolo = getattr(contrato, "symbol", "")
        precio = self.precios_por_simbolo.get(simbolo, self.precio_mercado)
        tipo = self.tipo_dato_servido

        class TickerFalso:
            # ``Ticker`` de ib_insync nace con marketDataType = 1. Modelarlo
            # importa: de este campo depende que el ejecutor deje pasar una
            # orden real.
            marketDataType = tipo

            def __init__(self) -> None:
                self.last = precio
                self.close = precio if precio is None else precio - 1.0

            def marketPrice(self) -> float:
                return self.last

        ticker = TickerFalso()
        ticker.halted = halted
        return ticker

    def cancelMktData(self, contrato: Any) -> None:
        """No hace nada."""
        return None

    def reqMarketDataType(self, tipo: int) -> None:
        """Registra el tipo de dato de mercado solicitado.

        IB **no** entrega dato diferido si no se le pide: sin esta llamada, una
        cuenta sin suscripción se queda sin precio (Error 10089).

        Args:
            tipo: 1 en vivo, 2 congelado, 3 diferido, 4 diferido y congelado.
        """
        self.tipos_de_dato_solicitados.append(int(tipo))

    def reqHistoricalData(self, *args: Any, **kwargs: Any) -> List[Any]:
        """Devuelve una lista vacía; los tests que necesitan velas las inyectan."""
        return []

    # --------------------------------------------------------------- helpers
    def agregar_orden_working(
        self,
        simbolo: str,
        cantidad: int,
        ejecutadas: int = 0,
        precio: float = 121.0,
        action: str = "BUY",
    ) -> TradeFalso:
        """Añade una orden viva al doble, para probar el kill switch.

        Args:
            simbolo: Ticker.
            cantidad: Acciones solicitadas.
            ejecutadas: Acciones ya ejecutadas (para simular fill parcial).
            precio: Precio promedio de ejecución.
            action: ``"BUY"`` o ``"SELL"``.

        Returns:
            El trade añadido.
        """
        orden = OrdenFalsa(action, cantidad, "LMT", lmtPrice=precio)
        trade = TradeFalso(
            ContratoFalso(simbolo), orden, EstadoOrdenFalso("Submitted", ejecutadas, precio)
        )
        self.trades_de_la_sesion.append(trade)
        return trade


# ===========================================================================
# Fixtures
# ===========================================================================
# Precio de mercado compartido por `posicion_nvda` (222.50 / 247.50) y
# `posicion_ttwo` (239.50 / 262.50). Cae en la INTERSECCIÓN de las dos
# horquillas porque `IBFalso.precio_mercado` es un único número global: con un
# precio por fixture, la que corriera segunda dejaría a la otra cotizando fuera
# de sus niveles, que es el mundo imposible del 11/09/2026 —una posición
# "protegida" por un stop que ya habría saltado—.
PRECIO_ENTRE_NIVELES = 243.0
@pytest.fixture(autouse=True)
def _limpiar_cache_config() -> Any:
    """Evita que la configuración cacheada se filtre entre tests."""
    reset_config_cache()
    yield
    reset_config_cache()


@pytest.fixture(autouse=True)
def _sin_esperas_reales(monkeypatch: pytest.MonkeyPatch) -> None:
    """Anula ``time.sleep`` para que los reintentos no ralenticen la suite.

    Varios flujos esperan de verdad antes de reintentar (5 s entre intentos de
    protección, backoff creciente en las llamadas a Claude). Eso es correcto en
    producción y absurdo en un test: convertiría una suite de segundos en una
    de minutos, y una suite lenta es una suite que nadie ejecuta.
    """
    import time

    monkeypatch.setattr(time, "sleep", lambda segundos: None)


@pytest.fixture(autouse=True)
def _parchear_clases_de_ib(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sustituye las clases de ib_insync por dobles en todos los tests.

    Los módulos del bot importan ``Stock``, ``StopOrder``, ``LimitOrder`` y
    ``MarketOrder`` de ib_insync dentro de un ``try/except ImportError``. Si la
    librería no está instalada, esos nombres valen ``None``. Este parche los
    reemplaza por dobles para que la suite corra sin ib_insync ni IBGateway.
    """
    import src.broker.ib_integration as modulo_broker
    import src.trading.order_executor as modulo_executor

    monkeypatch.setattr(modulo_broker, "Stock", ContratoFalso, raising=False)
    monkeypatch.setattr(modulo_executor, "StopOrder", stop_order_falsa, raising=False)
    monkeypatch.setattr(modulo_executor, "LimitOrder", limit_order_falsa, raising=False)
    monkeypatch.setattr(modulo_executor, "MarketOrder", market_order_falsa, raising=False)


@pytest.fixture
def entorno_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Define las variables de entorno mínimas para cargar la configuración."""
    valores = {
        "TRADING_MODE": "paper",
        "IB_PAPER_USERNAME": "usuario_paper",
        "IB_PAPER_ACCOUNT": "DU1234567",
        "IB_LIVE_USERNAME": "",
        "IB_LIVE_ACCOUNT": "DU9999999",
        "MARKET_TIMEZONE": "America/New_York",
        "USER_TIMEZONE": "Etc/GMT+6",
        "ANTHROPIC_API_KEY": "clave-anthropic-de-prueba",
        "FINNHUB_API_KEY": "finnhub-test",
        "TELEGRAM_BOT_TOKEN": "123:TEST",
        "TELEGRAM_CHAT_ID": "987654321",
        "LOG_LEVEL": "WARNING",
    }
    for clave, valor in valores.items():
        monkeypatch.setenv(clave, valor)


@pytest.fixture
def proyecto_temporal(tmp_path: Path, entorno_env: None) -> Path:
    """Crea una copia del proyecto en un directorio temporal.

    Se copian los YAML reales, no versiones simplificadas: así los tests
    validan la configuración que realmente se va a desplegar, y un error en
    config.yaml se detecta aquí y no en producción.

    Args:
        tmp_path: Directorio temporal de pytest.
        entorno_env: Fixture que define las variables de entorno.

    Returns:
        Ruta al proyecto temporal.
    """
    shutil.copy(RAIZ_PROYECTO / "config.yaml", tmp_path / "config.yaml")
    (tmp_path / "config").mkdir()
    shutil.copy(RAIZ_PROYECTO / "config" / "risk_config.yaml", tmp_path / "config" / "risk_config.yaml")
    shutil.copy(
        RAIZ_PROYECTO / "config" / "symbols_config.yaml", tmp_path / "config" / "symbols_config.yaml"
    )
    (tmp_path / "state").mkdir()
    (tmp_path / "logs").mkdir()
    return tmp_path


@pytest.fixture
def config(proyecto_temporal: Path) -> Config:
    """Configuración cargada desde el proyecto temporal.

    Args:
        proyecto_temporal: Ruta al proyecto temporal.

    Returns:
        Configuración validada.
    """
    return load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)


@pytest.fixture
def hoy_mercado(config: Config) -> Any:
    """Fecha de HOY en zona de mercado.

    Los eventos del journal se agrupan por fecha de mercado (New York), que no
    siempre coincide con la fecha local del sistema. Usar ``date.today()`` en un
    test haría que fallara de madrugada, que es exactamente el tipo de fallo
    intermitente que erosiona la confianza en una suite.
    """
    from src.timeutils import ahora_utc

    return ahora_utc().astimezone(config.market_timezone).date()


@pytest.fixture
def ib_falso() -> IBFalso:
    """Doble del cliente IB, con la cuenta paper esperada."""
    return IBFalso(cuentas=["DU1234567"])


@pytest.fixture
def ib(config: Config, ib_falso: IBFalso) -> Any:
    """``IBIntegration`` conectado al doble.

    Args:
        config: Configuración.
        ib_falso: Doble del cliente.

    Returns:
        Instancia de ``IBIntegration`` lista para usar.
    """
    from src.broker.ib_integration import IBIntegration

    integracion = IBIntegration(config, ib_cliente=ib_falso)
    integracion.cuenta_conectada = "DU1234567"
    return integracion


@pytest.fixture
def journal(config: Config) -> Any:
    """Bitácora de operaciones apuntando al directorio temporal."""
    from src.compliance.trade_journal import TradeJournal

    return TradeJournal(config.state_path("trade_journal"), config.market_timezone)


@pytest.fixture
def estado(config: Config) -> Any:
    """Almacén de estado de trading apuntando al directorio temporal."""
    from src.trading.state_store import TradingStateStore

    return TradingStateStore(config.state_path("trading_state"))


@pytest.fixture
def risk_manager(config: Config, journal: Any) -> Any:
    """Gestor de riesgo listo para usar."""
    from src.risk.risk_manager import RiskManager

    return RiskManager(
        config_riesgo=config.risk,
        config_ia=config.claude_api,
        journal=journal,
        ruta_gasto=config.state_path("api_spend"),
        config_broker=config.interactive_brokers,
    )


@pytest.fixture
def alertas() -> List[tuple]:
    """Lista donde se acumulan las alertas enviadas, para las aserciones."""
    return []


@pytest.fixture
def executor(config: Config, ib: Any, journal: Any, alertas: List[tuple]) -> Any:
    """Ejecutor de órdenes que registra las alertas en vez de enviarlas."""
    from src.trading.order_executor import OrderExecutor

    return OrderExecutor(
        ib=ib,
        config=config,
        journal=journal,
        enviar_alerta=lambda mensaje, critica: alertas.append((mensaje, critica)),
    )


@pytest.fixture
def position_manager(config: Config, ib: Any, estado: Any) -> Any:
    """Gestor de posiciones listo para usar."""
    from src.trading.position_manager import PositionManager

    return PositionManager(ib, estado, config)


class EstrategiaStub:
    """Estrategia mínima para los tests que no ejercitan el análisis.

    ``TradeController`` recibe la estrategia por inyección y solo la usa en los
    ciclos de análisis. Los tests de pausas, aprobación y validación de cuenta
    no llegan hasta ahí, así que un stub evita arrastrar Claude y Finnhub.

    Attributes:
        llamadas: Registro de los ciclos solicitados, por si algún test quiere
            comprobar que NO se llamó.
        resultado: Lo que devolverá ``ejecutar_ciclo_de_entrada``.
    """

    def __init__(self) -> None:
        """Inicializa el stub sin resultado predefinido."""
        self.llamadas: List[tuple] = []
        self.resultado: Any = None

    def ejecutar_ciclo_de_entrada(
        self, simbolo: str, ciclo: str, resumen_cuenta: Any, fecha: Any
    ) -> Any:
        """Registra la llamada y devuelve el resultado configurado."""
        from src.trading.strategy import ResultadoEstrategia

        self.llamadas.append((simbolo, ciclo))
        return self.resultado or ResultadoEstrategia(simbolo=simbolo)


@pytest.fixture
def estrategia_stub() -> EstrategiaStub:
    """Estrategia mínima inyectable en ``TradeController``."""
    return EstrategiaStub()


@pytest.fixture
def controller(
    config: Any,
    ib: Any,
    estado: Any,
    estrategia_stub: EstrategiaStub,
    executor: Any,
    position_manager: Any,
    risk_manager: Any,
    journal: Any,
    alertas: List[tuple],
) -> Any:
    """``TradeController`` completamente cableado, con estrategia stub."""
    from src.risk.pdt_checker import PDTChecker
    from src.trading.trade_controller import TradeController

    return TradeController(
        config=config,
        ib=ib,
        estado=estado,
        strategy=estrategia_stub,
        executor=executor,
        position_manager=position_manager,
        risk_manager=risk_manager,
        pdt_checker=PDTChecker(journal, config.risk.get("pdt", {})),
        journal=journal,
        enviar_alerta=lambda mensaje, critica: alertas.append((mensaje, critica)),
    )


@pytest.fixture
def recomendacion_nvda() -> Any:
    """Recomendación de entrada vigente y ejecutable para NVDA."""
    from src.trading.state_store import (
        AccionRecomendada,
        Recomendacion,
        TipoRecomendacion,
    )

    return Recomendacion.crear(
        simbolo="NVDA",
        tipo=TipoRecomendacion.NUEVA_ENTRADA,
        accion=AccionRecomendada.COMPRAR,
        cantidad=10,
        precio_referencia=120.0,
        stop_loss=114.0,
        # Ratio 4.0: (144-120)/(120-114). Es el mínimo que exige
        # min_risk_reward_ratio, así que unos niveles con ratio menor harían
        # fallar `validar_niveles` en todo test que apruebe una recomendación.
        profit_target=144.0,
        confianza=0.8,
        razonamiento="Confluencia de 4 indicadores alcistas.",
        ciclo="viernes_preanalisis",
        horas_validez=2,
        ejecutable=True,
        indicadores_a_favor=4,
    )


@pytest.fixture
def posicion_nvda(ib_falso: IBFalso, position_manager: Any) -> PosicionFalsa:
    """Posición NVDA abierta en IB con sus niveles de protección ya conocidos.

    Deja el doble y el almacén de estado en el punto de partida que necesitan
    los tests de `/cerrar`: una posición real cuya protección hay que retirar
    antes de vender.

    El precio de mercado se fija DENTRO de la horquilla stop/target a
    propósito. El 120.0 por defecto del doble describe un mundo imposible para
    esta posición: con el mercado 46 % por debajo del stop de 222.5, ese stop ya
    habría saltado, y cualquier intento de recolocarlo sería una venta a mercado
    inmediata (el incidente del 11/09/2026). Una posición protegida es, por
    definición, una que cotiza entre sus dos niveles.

    El valor sale de :data:`PRECIO_ENTRE_NIVELES`, común con `posicion_ttwo`:
    `precio_mercado` es un único número global del doble, así que un test que
    pida las dos posiciones a la vez solo puede tener las dos coherentes si el
    precio cae en la intersección de las dos horquillas.
    """
    posicion = PosicionFalsa("DU1234567", "NVDA", 2147, 231.105003)
    # Se añade, no se reemplaza: un test puede pedir esta fixture junto con
    # `posicion_ttwo` y ambas posiciones deben seguir vivas a la vez.
    ib_falso.posiciones.append(posicion)
    ib_falso.precio_mercado = PRECIO_ENTRE_NIVELES
    position_manager.registrar_niveles("NVDA", 222.5, 247.5)
    return posicion


@pytest.fixture
def posicion_ttwo(ib_falso: IBFalso, position_manager: Any) -> PosicionFalsa:
    """Igual que :func:`posicion_nvda` pero para TTWO, con otro símbolo vivo.

    Fija el precio por la misma razón y con el mismo valor: heredar el 120.0 por
    defecto del doble —o el que dejara `posicion_nvda`, según el orden de las
    fixtures— dejaba a TTWO cotizando muy por debajo de su stop de 239.50, es
    decir en el mundo que el docstring de `posicion_nvda` condena. Una posición
    que no puede estar protegida no sirve para probar nada sobre su protección.
    """
    posicion = PosicionFalsa("DU1234567", "TTWO", 2030, 246.95)
    ib_falso.posiciones.append(posicion)
    ib_falso.precio_mercado = PRECIO_ENTRE_NIVELES
    position_manager.registrar_niveles("TTWO", 239.5, 262.5)
    return posicion


@pytest.fixture
def resumen_cuenta() -> Any:
    """Resumen de cuenta con cifras cómodas para el cálculo de riesgo."""
    from src.broker.ib_integration import ResumenCuenta

    return ResumenCuenta(
        cuenta="DU1234567",
        patrimonio_liquido=50_000.0,
        efectivo_disponible=45_000.0,
        poder_compra=100_000.0,
        pnl_no_realizado=0.0,
        pnl_realizado_dia=0.0,
        day_trades_restantes=-1,
    )
