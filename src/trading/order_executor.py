"""Ejecución de órdenes: brackets con OCA, TIF diferenciado y protección.

Este es el módulo con mayor riesgo real de capital de todo el sistema. Tres
cosas se hacen aquí y ninguna es negociable.

1. Vínculo OCA entre las órdenes de protección
----------------------------------------------
El stop-loss y el profit target de una misma posición SIEMPRE comparten un
``ocaGroup`` con ``ocaType=1``. Cuando una se ejecuta, IB cancela la otra del
lado del servidor, sin que el bot tenga que estar vivo para hacerlo.

El riesgo concreto de omitirlo no es exótico, es el caso más común y deseable:
el profit target se ejecuta, la posición se cierra, y el stop-loss queda
huérfano y vivo en IB. Si el precio retrocede y lo toca, IB vende acciones que
ya no existen en la cuenta — abriendo una posición **corta** no intencional,
con capital real expuesto en la dirección contraria al análisis original.

Nota técnica: IB también vincula las hijas de un bracket a través del
``parentId``. Aquí se asigna además el ``ocaGroup`` de forma explícita por dos
razones: (a) queda verificable en un test, y (b) hay casos en que las órdenes
de protección se colocan **sin** orden padre (protección de un fill parcial,
reconstrucción tras un fallo), y ahí el vínculo por ``parentId`` no existe.

2. TIF diferenciado
-------------------
* Entrada (orden padre): ``DAY``. Si no se llena al cierre, el remanente se
  cancela. No hay riesgo: si no se llenó, no hay capital expuesto.
* Protecciones (hijas): ``GTC``. Nunca expiran. Este bot mantiene posiciones
  varios días; una protección que caducara cada noche dejaría la posición
  desnuda ante un gap-down de apertura.

3. Dos mecanismos de fallo, deliberadamente separados
-----------------------------------------------------
* **Circuit breaker de ENTRADA** (3 intentos): la orden de entrada no se pudo
  ejecutar. Consecuencia: no hay capital expuesto. Reintentos conservadores.
* **Fallo de PROTECCIÓN** (5 intentos, cada 5 s, + cierre automático): la
  entrada SÍ se ejecutó y la protección no se pudo colocar. Consecuencia:
  capital real vivo sin red de seguridad. Reintentos agresivos, alertas
  críticas repetidas y, si aun así falla, cierre automático de la posición.

Los dos no comparten código a propósito: confundirlos llevaría a aplicar la
política conservadora al caso grave.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from src.broker.ib_integration import IBIntegration
from src.compliance.trade_journal import TipoEvento, TradeJournal
from src.logger_config import get_logger
from src.timeutils import ahora_utc

logger = get_logger(__name__)

try:  # pragma: no cover - en tests se inyecta un doble de prueba
    from ib_insync import LimitOrder, MarketOrder, Order, StopOrder
except ImportError:  # pragma: no cover
    LimitOrder = None  # type: ignore[assignment]
    MarketOrder = None  # type: ignore[assignment]
    Order = None  # type: ignore[assignment]
    StopOrder = None  # type: ignore[assignment]

try:  # pragma: no cover - la librería puede no estar instalada
    from ib_insync.order import OrderStatus as _OrderStatusIB
except ImportError:  # pragma: no cover
    _OrderStatusIB = None  # type: ignore[assignment]

# Estados en los que una orden ya NO puede llenarse.
#
# Se toma `OrderStatus.DoneStates` de ib_insync —{'Filled', 'Cancelled',
# 'ApiCancelled'}— en vez de escribir la lista a mano: es la definición que usa
# la propia librería para `Trade.isDone()`, así que si IB añade un estado
# terminal, este filtro lo hereda al actualizar la dependencia en lugar de
# quedarse silenciosamente corto.
#
# Solo tiene sentido aplicarla sobre `IB.trades()`. Sobre `openTrades()` sería
# vacua: esa lista ya está filtrada por este mismo conjunto
# (ib_insync/ib.py:481-484), así que ninguna orden terminal puede llegar a
# evaluarse ahí.
#
# Deliberadamente NO se usa el complemento de `ActiveStates`, y ni `Inactive` ni
# `PendingCancel` se incluyen. La pregunta que contesta esta constante gobierna
# si se manda o no una venta a mercado: dar por muerta una orden que todavía
# puede llenarse deja la cuenta CORTA, mientras que dar por viva una que ya
# murió solo impide vender y manda al usuario a mirar. Los dos errores no
# cuestan lo mismo, así que solo cuenta como terminal lo que IB declara terminal
# sin ambigüedad. `Inactive` es una orden que IB puede reactivar, y
# `PendingCancel` es una cancelación PEDIDA y no confirmada: el arreglo del
# incidente del 11/09/2026 es esperar a que salga de ese estado, no reclasificarlo.
ESTADOS_TERMINALES = frozenset(
    getattr(_OrderStatusIB, "DoneStates", None) or {"Filled", "Cancelled", "ApiCancelled"}
)


# Estados con los que IB indica que una orden ya no está trabajando.
#
# ``Inactive`` es el más ambiguo de los tres: IB lo usa tanto para un rechazo
# como para una orden que no puede trabajar ahora mismo (por ejemplo, fuera del
# horario regular). Se trata como rechazo porque en ambos casos la orden no va a
# ejecutarse, y el mensaje de error que IB adjunta aclara cuál de los dos es.
ESTADOS_DE_RECHAZO = ("Cancelled", "ApiCancelled", "Inactive")


class RechazoDeEntrada(RuntimeError):
    """IB rechazó la orden de entrada sin ejecutar ni una acción.

    Se modela como excepción a propósito: así entra por el mismo camino que un
    fallo de transporte en el bucle de reintentos de
    :meth:`OrderExecutor.ejecutar_entrada_con_bracket`, se reintenta el número
    de veces configurado y, al agotarse, abre el circuit breaker.

    Antes estos rechazos salían por la rama "no llenada" y no contaban para
    nada, aunque son exactamente el escenario que el circuit breaker debe
    frenar: un margen insuficiente no se arregla solo, y volver a intentarlo con
    otro símbolo daría el mismo error.

    Attributes:
        simbolo: Ticker.
        estado_ib: Estado con el que IB dejó la orden.
        motivo_ib: Texto de error de IB, si lo reportó.
    """

    def __init__(self, simbolo: str, estado_ib: str, motivo_ib: Optional[str]) -> None:
        """Construye la excepción con el detalle que IB haya dado."""
        self.simbolo = simbolo
        self.estado_ib = estado_ib
        self.motivo_ib = motivo_ib
        detalle = motivo_ib or "IB no reportó un motivo concreto"
        super().__init__(
            f"IB rechazó la orden de entrada de {simbolo} (estado: {estado_ib}). {detalle}"
        )


@dataclass
class ResultadoEspera:
    """Resultado de esperar el fill de una orden.

    Attributes:
        cantidad_ejecutada: Acciones realmente ejecutadas.
        precio_promedio: Precio promedio de ejecución.
        estado_final: Estado con el que IB dejó la orden.
        rechazada: ``True`` si IB la dio por muerta SIN ejecutar nada.
        expiro_espera: ``True`` si se agotó el tiempo con la orden todavía viva.
        motivo_ib: Texto de error de IB asociado a la orden, si lo hubo.
    """

    cantidad_ejecutada: int
    precio_promedio: float
    estado_final: str = "desconocido"
    rechazada: bool = False
    expiro_espera: bool = False
    motivo_ib: Optional[str] = None


class EstadoEjecucion(str, Enum):
    """Resultado global de un intento de ejecución."""

    COMPLETADA = "completada"
    PARCIAL = "parcial"
    NO_LLENADA = "no_llenada"
    FALLIDA = "fallida"
    REQUIERE_REVISION_MANUAL = "requiere_revision_manual"
    CERRADA_POR_FALLO_PROTECCION = "cerrada_por_fallo_proteccion"
    BLOQUEADA_POR_HALT = "bloqueada_por_halt"
    BLOQUEADA_SIN_PRECIO_EN_VIVO = "bloqueada_sin_precio_en_vivo"


@dataclass
class ResultadoProteccion:
    """Resultado de intentar colocar las órdenes de protección.

    Attributes:
        colocada: ``True`` si stop-loss y profit target quedaron activos.
        oca_group: Identificador del grupo OCA compartido por ambas.
        intentos: Cuántos intentos se necesitaron.
        posicion_cerrada: ``True`` si se cerró la posición tras agotarlos.
        mensaje: Explicación legible.
        id_stop: Identificador de la orden de stop-loss en IB.
        id_target: Identificador de la orden de profit target en IB.
    """

    colocada: bool
    oca_group: str = ""
    intentos: int = 0
    posicion_cerrada: bool = False
    mensaje: str = ""
    id_stop: Optional[int] = None
    id_target: Optional[int] = None


@dataclass
class ResultadoEjecucion:
    """Resultado completo de ejecutar una entrada con su bracket.

    Attributes:
        exito: ``True`` si hay posición abierta y protegida.
        estado: Estado global de la ejecución.
        simbolo: Ticker.
        cantidad_solicitada: Acciones pedidas.
        cantidad_ejecutada: Acciones realmente compradas.
        precio_promedio: Precio promedio de ejecución.
        orden_padre_id: ``orderId`` de la orden de entrada en IB.
        proteccion: Resultado de la colocación de protección.
        intentos_entrada: Intentos consumidos por el circuit breaker.
        mensaje: Explicación legible del resultado.
        advertencias: Avisos que no invalidan la operación.
    """

    exito: bool
    estado: str
    simbolo: str
    cantidad_solicitada: int
    cantidad_ejecutada: int = 0
    precio_promedio: float = 0.0
    orden_padre_id: Optional[int] = None
    proteccion: Optional[ResultadoProteccion] = None
    intentos_entrada: int = 0
    mensaje: str = ""
    advertencias: List[str] = field(default_factory=list)

    @property
    def fue_fill_parcial(self) -> bool:
        """``True`` si se ejecutó una cantidad menor a la solicitada."""
        return 0 < self.cantidad_ejecutada < self.cantidad_solicitada


@dataclass
class ResultadoCancelacion:
    """Qué pasó al intentar retirar órdenes de venta de un símbolo.

    Attributes:
        canceladas: ``orderId`` de las órdenes que murieron POR LA CANCELACIÓN
            y ya no pueden llenarse.
        supervivientes: ``orderId`` de las que siguen vivas pese al intento.
        ejecutadas: ``orderId`` de las que, en lugar de cancelarse, SE
            LLENARON durante el intento. Van aparte de `canceladas` porque no
            son lo mismo ni de lejos: una pata cancelada se retiró sin hacer
            nada, y una pata ejecutada VENDIÓ LA POSICIÓN. Las dos dejan la
            cancelación `completa` —ninguna puede llenarse ya—, pero solo la
            segunda invalida la cantidad que el llamador tenía fotografiada, y
            sin este campo el aborto no podría nombrar la causa: el operador
            leería "la posición cambió" y saldría a IB a buscar un fantasma.
        pudo_leer: Si se llegó a CONSULTAR el estado de las órdenes. Una lista
            de supervivientes vacía significa cosas opuestas según este campo:
            "he mirado y no queda ninguna viva" o "no he podido mirar". El
            llamador convierte un `completa` en permiso para mandar una venta a
            mercado, así que los dos casos no pueden compartir respuesta.
    """

    canceladas: List[int]
    supervivientes: List[int]
    pudo_leer: bool = True
    ejecutadas: List[int] = field(default_factory=list)

    @property
    def completa(self) -> bool:
        """``True`` solo si se pudo comprobar y no quedó ninguna venta viva.

        Una pata ejecutada NO la hace incompleta: ya no puede llenarse, que es
        justo lo que esta propiedad contesta. Lo que su fill invalida es la
        cantidad a vender, y de eso responde el llamador releyendo la posición
        —no esta primitiva, que no sabe cuántas acciones creía tener nadie.
        """
        return self.pudo_leer and not self.supervivientes


class OrderExecutor:
    """Coloca y administra las órdenes del bot en Interactive Brokers.

    Attributes:
        ib: Cliente de Interactive Brokers.
        config: Configuración global.
        journal: Bitácora de operaciones.
    """

    def __init__(
        self,
        ib: IBIntegration,
        config: Any,
        journal: TradeJournal,
        enviar_alerta: Optional[Callable[[str, bool], None]] = None,
    ) -> None:
        """Inicializa el ejecutor.

        Args:
            ib: Cliente de Interactive Brokers.
            config: Configuración global (:class:`src.config.Config`).
            journal: Bitácora de operaciones.
            enviar_alerta: Callback ``(mensaje, es_critica)`` para notificar por
                Telegram. Si es ``None``, solo se loguea.
        """
        self.ib = ib
        self.config = config
        self.journal = journal
        self._enviar_alerta = enviar_alerta or (lambda mensaje, critica: None)

        # Circuit breaker de ENTRADA: cuenta fallos consecutivos globales.
        self._fallos_consecutivos: int = 0

        # Posiciones detectadas sin protección activa, para la alerta repetida.
        self.posiciones_desprotegidas: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------- config
    @property
    def _config_broker(self) -> Dict[str, Any]:
        """Sección ``interactive_brokers`` de config.yaml."""
        return self.config.interactive_brokers

    @property
    def _config_proteccion(self) -> Dict[str, Any]:
        """Sección ``protection_orders`` de risk_config.yaml."""
        return self.config.risk.get("protection_orders", {})

    @property
    def _config_entrada(self) -> Dict[str, Any]:
        """Sección ``order_execution`` de risk_config.yaml."""
        return self.config.risk.get("order_execution", {})

    @property
    def max_fallos_entrada(self) -> int:
        """Número de fallos consecutivos de entrada que abren el circuito."""
        return int(self._config_entrada.get("order_executor_max_consecutive_failures", 3))

    @property
    def circuito_abierto(self) -> bool:
        """``True`` si el circuit breaker de entrada está disparado."""
        return self._fallos_consecutivos >= self.max_fallos_entrada

    def reiniciar_circuit_breaker(self) -> None:
        """Reinicia el contador de fallos consecutivos de entrada."""
        if self._fallos_consecutivos:
            logger.info(
                "Circuit breaker de entrada reiniciado (llevaba %s fallo(s)).",
                self._fallos_consecutivos,
            )
        self._fallos_consecutivos = 0

    # ------------------------------------------------------- grupo OCA
    @staticmethod
    def _generar_oca_group(simbolo: str) -> str:
        """Genera un identificador único de grupo OCA.

        Args:
            simbolo: Ticker.

        Returns:
            Cadena única, por ejemplo ``"OCA-NVDA-20260727153012"``.
        """
        return f"OCA-{simbolo}-{ahora_utc().strftime('%Y%m%d%H%M%S%f')[:20]}"

    @staticmethod
    def _hijas_en_orden_de_envio(*ordenes: Any) -> List[Any]:
        """Ordena las órdenes hijas por ``orderId`` ascendente.

        IB exige que los identificadores de orden lleguen en orden creciente. Si
        se envía una con un ``orderId`` menor que otra ya enviada, la rechaza con
        ``Error 103: Duplicate order id``.

        ``ib.bracketOrder()`` preasigna los tres identificadores de golpe
        (``parent=N``, ``takeProfit=N+1``, ``stopLoss=N+2``), así que el orden de
        envío NO puede elegirse libremente: lo impone el identificador.

        Se deriva del ``orderId`` en vez de fijarlo a mano para que siga siendo
        correcto aunque una versión futura de ib_insync cambie el orden en que
        los asigna.

        Args:
            *ordenes: Órdenes hijas a ordenar.

        Returns:
            Las mismas órdenes, de menor a mayor ``orderId``.
        """
        return sorted(ordenes, key=lambda orden: int(getattr(orden, "orderId", 0) or 0))

    def _aplicar_oca(
        self,
        orden_stop: Any,
        orden_target: Any,
        oca_group: str,
        es_bracket_con_padre: bool,
    ) -> None:
        """Vincula dos órdenes de protección con el mismo grupo OCA.

        Se usa ``ocaType=1`` ("cancel all remaining orders with block"), que es
        la variante que cancela la orden hermana de inmediato al ejecutarse una
        de las dos. Las variantes 2 y 3 reducen tamaño en lugar de cancelar, y
        no sirven para este caso.

        Sobre el flag ``transmit`` (punto delicado y con consecuencias reales)
        ------------------------------------------------------------------
        ``transmit=False`` significa "no envíes esta orden todavía". El
        encadenamiento en que una orden posterior libera a las anteriores SOLO
        funciona dentro de una relación padre/hijo (``parentId``): IB retiene a
        los hijos hasta que llega el que transmite.

        Dos órdenes OCA **sin padre** no tienen ese encadenamiento. Si se
        enviaran con ``transmit=False``, se quedarían retenidas y nunca se
        activarían. En el caso del stop-loss eso significaría una posición viva
        con profit target pero SIN stop — exactamente el escenario que todo
        este módulo existe para evitar.

        Por eso el comportamiento se bifurca según el contexto.

        Args:
            orden_stop: Orden de stop-loss.
            orden_target: Orden de profit target.
            oca_group: Identificador compartido del grupo.
            es_bracket_con_padre: ``True`` cuando ambas órdenes son hijas de una
                orden de entrada (tienen ``parentId``). ``False`` cuando se
                colocan de forma independiente (fill parcial, reconstrucción de
                protección, o protección de un fill interrumpido por /pausar).
        """
        tif_salida = str(self._config_broker.get("order_time_in_force_exit", "GTC"))

        for orden in (orden_stop, orden_target):
            orden.ocaGroup = oca_group
            orden.ocaType = 1
            orden.tif = tif_salida

        if es_bracket_con_padre:
            # Hijas de un bracket: se retienen hasta que la última transmite,
            # y así el grupo entero llega a IB de una sola vez.
            #
            # "La última" se determina por orderId, no por una posición fija.
            # IB exige que los orderId lleguen en orden CRECIENTE, así que el
            # orden de envío lo dicta el identificador, y la que transmite tiene
            # que ser precisamente la última en enviarse.
            #
            # Fijarlo a mano fue el origen de un fallo real: se ponía
            # transmit=True en el profit target mientras se enviaba en tercer
            # lugar el que tenía el orderId menor. IB rechazaba esa última con
            # "Error 103: Duplicate order id" y, al ser la que debía transmitir,
            # el grupo entero se quedaba sin activar: la orden padre se quedaba
            # en PendingSubmit para siempre y el bot no llegaba a comprar nada.
            for orden in self._hijas_en_orden_de_envio(orden_stop, orden_target)[:-1]:
                orden.transmit = False
            self._hijas_en_orden_de_envio(orden_stop, orden_target)[-1].transmit = True
        else:
            # Órdenes independientes: cada una debe transmitirse por sí misma.
            # El stop va primero a propósito (ver orden de placeOrder en
            # asegurar_proteccion): si algo falla a mitad, es preferible tener
            # el stop vivo sin target que al revés.
            orden_stop.transmit = True
            orden_target.transmit = True

    # ------------------------------------------------------------- entrada
    def ejecutar_entrada_con_bracket(
        self,
        simbolo: str,
        cantidad: int,
        precio_referencia: float,
        stop_loss: float,
        profit_target: float,
    ) -> ResultadoEjecucion:
        """Ejecuta una entrada larga con su bracket de protección.

        Args:
            simbolo: Ticker.
            cantidad: Acciones a comprar, ya calculadas por el risk manager.
            precio_referencia: Precio con el que se dimensionó la operación.
            stop_loss: Nivel de stop ya validado.
            profit_target: Nivel de target ya validado.

        Returns:
            El resultado completo de la ejecución.

        Raises:
            PermissionError: Si el símbolo está en modo ``manual_suggestion_only``.
                Es una salvaguarda dura: el bot nunca debe poder mandar una
                orden de TTWO a ningún broker, ni por error de programación.
        """
        if not self.config.puede_ejecutar_via_ib(simbolo):
            # Se registra antes de lanzar: llegar aquí significa que algo intentó
            # operar un símbolo de solo sugerencia, y eso es un fallo de lógica
            # que debe quedar auditado aunque la salvaguarda lo detenga.
            self.journal.registrar(
                TipoEvento.ENTRADA_FALLIDA,
                simbolo=simbolo,
                cantidad=cantidad,
                precio=precio_referencia,
                detalle={
                    "motivo": "símbolo en modo solo sugerencia",
                    "origen": "salvaguarda_execution_mode",
                    "execution_mode": self.config.execution_mode(simbolo),
                    "capital_expuesto": False,
                },
            )
            raise PermissionError(
                f"{simbolo} está declarado como '{self.config.execution_mode(simbolo)}'. "
                f"El bot no tiene permitido enviar órdenes de este símbolo a ningún broker."
            )

        if self.circuito_abierto:
            mensaje = (
                f"Circuit breaker abierto: {self._fallos_consecutivos} fallo(s) consecutivo(s) de "
                f"entrada. No se intentará ejecutar {simbolo}.\n\n"
                f"Revisa la causa del fallo anterior y reinicia el breaker con /reanudar."
            )
            logger.error(mensaje)
            self.journal.registrar(
                TipoEvento.ENTRADA_FALLIDA,
                simbolo=simbolo,
                cantidad=cantidad,
                precio=precio_referencia,
                detalle={
                    "motivo": "circuit breaker de entrada abierto",
                    "origen": "circuito_abierto",
                    "fallos_consecutivos": self._fallos_consecutivos,
                    "capital_expuesto": False,
                },
            )
            return ResultadoEjecucion(
                exito=False,
                estado=EstadoEjecucion.REQUIERE_REVISION_MANUAL.value,
                simbolo=simbolo,
                cantidad_solicitada=cantidad,
                mensaje=mensaje,
            )

        # ── Comprobación preventiva de halt ───────────────────────────────────
        # Va ANTES del bucle de reintentos, y a propósito no consume ninguno.
        #
        # Un halt no es un fallo del bot ni de la cuenta: es una decisión del
        # mercado, exógena, transitoria y que ninguna acción del usuario puede
        # resolver. Gastar los 3 reintentos de orden en ella sería absurdo, y
        # abrir el circuit breaker bloquearía las entradas mucho después de que
        # el halt se hubiera levantado.
        #
        # El halt se pregunta aquí y no solo en el ciclo de análisis porque entre
        # la recomendación y el /execute pueden pasar hasta 2 horas: un
        # instrumento que se negociaba con normalidad al generarse la
        # recomendación puede estar halted cuando el usuario la aprueba.
        estado_mercado = self.ib.consultar_mercado(simbolo)
        if estado_mercado.esta_halted:
            return self._resultado_bloqueado_por_halt(simbolo, cantidad, estado_mercado)

        # El precio se comprueba AQUÍ y no solo al dimensionar porque el precio
        # con el que se dimensionó puede venir del histórico (cierre anterior),
        # que es lo que pasa cuando la cuenta no tiene datos de mercado. Enviar
        # una orden límite con margen de 0,3 % sobre un precio de hace días es
        # una forma silenciosa de comprar mal.
        bloqueo = self._bloqueo_por_precio_no_fiable(simbolo, cantidad, estado_mercado)
        if bloqueo is not None:
            return bloqueo

        max_intentos = self.max_fallos_entrada
        intervalo = float(self._config_entrada.get("order_executor_retry_interval_seconds", 15))
        ultimo_error = ""
        hubo_rechazo_de_ib = False

        for intento in range(1, max_intentos + 1):
            logger.info(
                "Ejecutando entrada de %s: %s acciones (intento %s/%s)",
                simbolo,
                cantidad,
                intento,
                max_intentos,
            )
            try:
                resultado = self._intentar_entrada(
                    simbolo,
                    cantidad,
                    precio_referencia,
                    stop_loss,
                    profit_target,
                    intento,
                    estado_mercado,
                )
            except RechazoDeEntrada as rechazo:
                # IB dio la orden por muerta sin ejecutar nada: margen
                # insuficiente, instrumento halted, restricción de compliance.
                # Cuenta como fallo de entrada, igual que un error de transporte.
                hubo_rechazo_de_ib = True
                ultimo_error = str(rechazo)
                logger.error(
                    "Intento %s de entrada en %s RECHAZADO por IB: %s",
                    intento,
                    simbolo,
                    rechazo,
                )
                if intento < max_intentos:
                    self.ib.dormir(intervalo)
                continue
            except Exception as error:  # el broker puede lanzar tipos variados
                ultimo_error = str(error)
                logger.error("Intento %s de entrada en %s falló: %s", intento, simbolo, error)
                if intento < max_intentos:
                    self.ib.dormir(intervalo)
                continue

            if resultado.cantidad_ejecutada > 0:
                # Hubo fill (total o parcial): el circuit breaker se reinicia
                # porque la entrada SÍ funcionó. Lo que pase después con la
                # protección se maneja por su propia vía, y un fallo posterior
                # al fill nunca llega aquí como excepción (ver
                # _resultado_tras_fallo_con_capital_expuesto).
                self.reiniciar_circuit_breaker()
                return resultado

            # Sin fill y sin excepción: la orden se envió pero no se llenó.
            # No cuenta como fallo del circuit breaker (no hubo rechazo), pero
            # tampoco tiene sentido reintentar en el mismo instante.
            ultimo_error = resultado.mensaje
            return resultado

        # Se agotaron los intentos. El circuit breaker se abre de inmediato, no
        # se incrementa en uno.
        #
        # Aquí NO hay capital expuesto: la entrada nunca llegó a ejecutarse (un
        # fallo posterior a un fill sale por otra vía y no llega a este punto).
        # El costo de pararse es una oportunidad perdida, no una pérdida — y eso
        # justifica ser conservador.
        #
        # ⚠️ ALCANCE: el breaker es GLOBAL, y los errores que lo abren NO son
        # todos del mismo alcance:
        #
        #   · alcance de CUENTA  → conexión caída, margen insuficiente, fallo
        #     del bucle de eventos. Otro símbolo fallaría igual ahora mismo.
        #   · alcance de SÍMBOLO → instrumento halted, contrato no reconocido,
        #     símbolo no declarado. No dicen nada sobre los demás símbolos.
        #
        # Hoy el daño colateral es nulo porque NVDA es el único símbolo que
        # ejecuta vía IB: "breaker global" y "breaker de NVDA" son lo mismo. En
        # cuanto haya varios símbolos ejecutables (Fase 2 del roadmap), un error
        # de alcance de símbolo bloquearía entradas sanas y hará falta un diseño
        # híbrido: cuenta → breaker global, símbolo → breaker por símbolo.
        #
        # Ver docs/ROADMAP.md, deuda técnica.
        self._fallos_consecutivos = max(self._fallos_consecutivos + 1, max_intentos)

        clase = "RECHAZO de IB" if hubo_rechazo_de_ib else "error de conexión o de contrato"
        mensaje = (
            f"❌ La entrada de {simbolo} falló {max_intentos} veces consecutivas "
            f"({clase}).\n\n"
            f"Último error: {ultimo_error}\n\n"
            f"No hay capital expuesto: la entrada nunca llegó a ejecutarse. "
            f"La operación queda marcada como 'requiere_revision_manual'.\n\n"
            f"El circuit breaker está ABIERTO: no se intentará ninguna entrada nueva vía IB "
            f"hasta que lo reinicies con /reanudar."
        )
        logger.error(mensaje)
        self.journal.registrar(
            TipoEvento.ENTRADA_FALLIDA,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=precio_referencia,
            detalle={
                "intentos": max_intentos,
                "ultimo_error": ultimo_error,
                "rechazo_de_ib": hubo_rechazo_de_ib,
            },
        )
        self.journal.registrar(
            TipoEvento.REQUIERE_REVISION_MANUAL,
            simbolo=simbolo,
            detalle={
                "origen": "circuit_breaker_entrada",
                "error": ultimo_error,
                "rechazo_de_ib": hubo_rechazo_de_ib,
                "capital_expuesto": False,
            },
        )
        self._enviar_alerta(mensaje, True)

        return ResultadoEjecucion(
            exito=False,
            estado=EstadoEjecucion.REQUIERE_REVISION_MANUAL.value,
            simbolo=simbolo,
            cantidad_solicitada=cantidad,
            intentos_entrada=max_intentos,
            mensaje=mensaje,
        )

    def _margen_de_entrada(self, estado_mercado: Any) -> float:
        """Elige el margen de la orden límite según la calidad del precio.

        No es un ajuste permanente: se decide en cada entrada a partir de lo
        que IB haya servido. En cuanto vuelva el dato en vivo, el bot usa el
        margen estrecho otra vez sin que nadie toque la configuración.

        Args:
            estado_mercado: ``EstadoMercado`` de la consulta previa, o ``None``.

        Returns:
            El margen a aplicar, en tanto por uno.
        """
        estrecho = float(self._config_broker.get("entry_limit_slippage_pct", 0.003))
        if estado_mercado is not None and getattr(estado_mercado, "dato_en_vivo", False):
            return estrecho

        # Sin estado de mercado se asume lo peor: un `None` aquí significa que
        # no se pudo comprobar la calidad del dato, no que sea buena.
        amplio = float(self._config_broker.get("entry_limit_slippage_delayed_pct", 0.006))
        logger.warning(
            "Precio de referencia NO en vivo: se amplía el margen del límite de %.2f%% "
            "a %.2f%% para cubrir la deriva del dato diferido.",
            estrecho * 100,
            amplio * 100,
        )
        return amplio

    @staticmethod
    def _slippage_realizado(precio_referencia: float, precio_fill: float) -> Dict[str, Any]:
        """Compara el precio con el que se dimensionó y el que se pagó.

        El signo importa y por eso no se guarda en valor absoluto: positivo es
        haber comprado **más caro** que la referencia, que es el caso que
        infla el riesgo real por encima del 2 % previsto.

        Args:
            precio_referencia: Precio usado para dimensionar la operación.
            precio_fill: Precio medio realmente ejecutado.

        Returns:
            Diccionario con el desvío absoluto y porcentual.
        """
        try:
            referencia = float(precio_referencia)
            fill = float(precio_fill)
        except (TypeError, ValueError):
            return {"slippage_absoluto": None, "slippage_pct": None}

        if referencia <= 0 or fill <= 0:
            return {"slippage_absoluto": None, "slippage_pct": None}

        return {
            "slippage_absoluto": round(fill - referencia, 4),
            "slippage_pct": round((fill - referencia) / referencia * 100, 4),
        }

    def _procedencia_del_precio(
        self,
        estado_mercado: Any,
        precio_referencia: float,
        margen: float,
    ) -> Dict[str, Any]:
        """Describe de dónde salió el precio, para poder auditarlo después.

        Existe para que la validación de 30 días no quede contaminada: mientras
        ``allow_execution_with_delayed_price`` esté activo, las entradas hechas
        con dato diferido son estadísticamente distintas de las hechas con dato
        en vivo, y mezclarlas falsearía tanto el slippage como el win rate.
        ``excluir_de_metricas`` es la marca que permite separarlas.

        Args:
            estado_mercado: ``EstadoMercado`` de la consulta previa, o ``None``.
            precio_referencia: Precio con el que se dimensionó la operación.
            margen: Margen aplicado al construir el límite.

        Returns:
            Diccionario listo para incrustar en el detalle de la bitácora.
        """
        en_vivo = bool(estado_mercado is not None and getattr(estado_mercado, "dato_en_vivo", False))
        tipo = int(getattr(estado_mercado, "tipo_dato", 0) or 0) if estado_mercado else 0
        precio_mercado = getattr(estado_mercado, "precio", None) if estado_mercado else None

        detalle: Dict[str, Any] = {
            "precio_en_vivo": en_vivo,
            "tipo_dato_ib": tipo,
            "tipo_dato_nombre": (
                getattr(estado_mercado, "descripcion_tipo_dato", "sin estado de mercado")
                if estado_mercado
                else "sin estado de mercado"
            ),
            "precio_referencia": round(float(precio_referencia), 4),
            "precio_mercado_consultado": (
                round(float(precio_mercado), 4) if precio_mercado is not None else None
            ),
            "margen_limite_aplicado_pct": round(margen * 100, 4),
            # La marca que consume el informe de rendimiento.
            "excluir_de_metricas": not en_vivo,
        }

        if not en_vivo:
            # Antigüedad NOMINAL: IB no expone la marca de tiempo real del dato
            # diferido, así que esto es lo que IB dice que tarda, no algo medido.
            # Se nombra como estimación para que nadie lo lea como un hecho.
            detalle["antiguedad_estimada_segundos"] = int(
                self._config_broker.get("delayed_data_lag_seconds", 900)
            )
            detalle["antiguedad_es_estimada"] = True

        if precio_mercado:
            detalle["desfase_referencia_vs_mercado_pct"] = round(
                (float(precio_referencia) - float(precio_mercado)) / float(precio_mercado) * 100,
                4,
            )

        return detalle

    def _intentar_entrada(
        self,
        simbolo: str,
        cantidad: int,
        precio_referencia: float,
        stop_loss: float,
        profit_target: float,
        intento: int,
        estado_mercado: Any = None,
    ) -> ResultadoEjecucion:
        """Coloca un bracket y espera el fill de la orden padre.

        Args:
            simbolo: Ticker.
            cantidad: Acciones a comprar.
            precio_referencia: Precio de referencia.
            stop_loss: Nivel de stop.
            profit_target: Nivel de target.
            intento: Número de intento, para el log.
            estado_mercado: ``EstadoMercado`` de la consulta previa. Determina
                el margen del límite y la procedencia que se anota en la
                bitácora. ``None`` se trata como dato no en vivo.

        Returns:
            El resultado de este intento.
        """
        contrato = self.ib.crear_contrato(simbolo)
        margen = self._margen_de_entrada(estado_mercado)
        precio_limite = round(precio_referencia * (1 + margen), 2)
        procedencia = self._procedencia_del_precio(estado_mercado, precio_referencia, margen)
        oca_group = self._generar_oca_group(simbolo)

        bracket = self.ib.ib.bracketOrder(
            action="BUY",
            quantity=cantidad,
            limitPrice=precio_limite,
            takeProfitPrice=round(profit_target, 2),
            stopLossPrice=round(stop_loss, 2),
        )

        # TIF diferenciado: la entrada muere al cierre, las protecciones no.
        bracket.parent.tif = str(self._config_broker.get("order_time_in_force_entry", "DAY"))
        bracket.parent.transmit = False

        # Vínculo OCA explícito entre las dos hijas. Son hijas de la orden
        # padre (ib_insync ya les asignó parentId), así que se encadenan.
        self._aplicar_oca(
            bracket.stopLoss, bracket.takeProfit, oca_group, es_bracket_con_padre=True
        )

        # Envío en orden ASCENDENTE de orderId. La orden padre siempre lleva el
        # menor (ib_insync se lo asigna primero); las hijas van detrás en el
        # orden que dicte su identificador, no en uno elegido por nosotros.
        # Ver _hijas_en_orden_de_envio para el porqué.
        trade_padre = self.ib.ib.placeOrder(contrato, bracket.parent)
        for hija in self._hijas_en_orden_de_envio(bracket.stopLoss, bracket.takeProfit):
            self.ib.ib.placeOrder(contrato, hija)

        logger.info(
            "Bracket enviado para %s: entrada LMT %.2f (TIF=%s), stop %.2f y target %.2f "
            "(TIF=%s, ocaGroup=%s)",
            simbolo,
            precio_limite,
            bracket.parent.tif,
            stop_loss,
            profit_target,
            bracket.stopLoss.tif,
            oca_group,
        )

        espera = self._esperar_fill(trade_padre, cantidad)
        ejecutada = espera.cantidad_ejecutada
        precio_promedio = espera.precio_promedio

        proteccion = ResultadoProteccion(
            colocada=True,
            oca_group=oca_group,
            intentos=1,
            mensaje="Protección enviada junto con el bracket.",
            id_stop=getattr(bracket.stopLoss, "orderId", None),
            id_target=getattr(bracket.takeProfit, "orderId", None),
        )

        # --- Rechazada por IB sin ejecutar nada -------------------------------
        # Se limpian las hijas ANTES de lanzar: si no, cada reintento dejaría un
        # par de órdenes de protección huérfanas vivas en IB.
        if espera.rechazada:
            self._cancelar_ordenes_de_proteccion_huerfanas(bracket)
            self.ib.olvidar_error_de_orden(getattr(bracket.parent, "orderId", None))
            raise RechazoDeEntrada(simbolo, espera.estado_final, espera.motivo_ib)

        # --- Sin fill, pero la orden sigue viva -------------------------------
        if ejecutada == 0:
            mensaje = (
                f"La orden de entrada de {simbolo} no se llenó dentro del tiempo de espera "
                f"(estado en IB: {espera.estado_final}). **Se acaba de enviar la cancelación "
                f"a IB**, junto con la de sus dos órdenes de protección. No hay capital "
                f"expuesto.\n\n"
                f"No es un error: una orden límite que el mercado no alcanzó no tiene nada "
                f"que corregir, así que no se reintenta ni cuenta para el circuit breaker.\n\n"
                f"_Nota: la cancelación en IB es asíncrona. En el instante entre la petición "
                f"y su procesamiento la orden todavía puede llenarse. Si eso ocurriera, el "
                f"bot lo detecta en menos de un minuto y coloca la protección sobre la "
                f"cantidad que realmente se haya ejecutado._"
            )
            logger.warning(mensaje)

            # Se registra en la bitácora, no solo en el log.
            #
            # Esta rama fue durante semanas un punto ciego real: cuatro entradas
            # aprobadas por el usuario terminaron aquí sin dejar ningún rastro
            # auditable. Desde la bitácora el historial decía "recomendación
            # aprobada" y después nada, así que el fallo pasó inadvertido.
            # Todo resultado de un /execute aprobado tiene que quedar escrito.
            self.journal.registrar(
                TipoEvento.ENTRADA_NO_LLENADA,
                simbolo=simbolo,
                cantidad=cantidad,
                precio=precio_limite,
                # La procedencia también aquí: un límite que no se llena es
                # justo el síntoma que se espera cuando el precio va con
                # retraso, y sin este dato no se podría demostrar.
                detalle={
                    "motivo": "el mercado no alcanzó el precio límite",
                    "estado_ib": espera.estado_final,
                    "precio_limite": precio_limite,
                    "espera_agotada": espera.expiro_espera,
                    "capital_expuesto": False,
                    "reintentos_consumidos": 0,
                    **procedencia,
                },
            )

            self._cancelar_trade(trade_padre, motivo="sin_fill")
            self._cancelar_ordenes_de_proteccion_huerfanas(bracket)
            return ResultadoEjecucion(
                exito=False,
                estado=EstadoEjecucion.NO_LLENADA.value,
                simbolo=simbolo,
                cantidad_solicitada=cantidad,
                orden_padre_id=getattr(bracket.parent, "orderId", None),
                intentos_entrada=intento,
                mensaje=mensaje,
            )

        # ═══════════════════════════════════════════════════════════════════
        # A PARTIR DE AQUÍ HAY CAPITAL EXPUESTO.
        #
        # Ninguna excepción puede escapar de este bloque. Si escapara, subiría
        # al bucle de reintentos, que la trataría como un fallo de ENTRADA y le
        # diría al usuario "no hay capital expuesto" — una afirmación falsa
        # sobre dinero real, y encima reintentaría la compra sobre una posición
        # que ya existe.
        # ═══════════════════════════════════════════════════════════════════

        # --- Fill parcial ----------------------------------------------------
        if ejecutada < cantidad:
            try:
                return self._manejar_fill_parcial(
                    simbolo=simbolo,
                    contrato=contrato,
                    bracket=bracket,
                    trade_padre=trade_padre,
                    cantidad_solicitada=cantidad,
                    cantidad_ejecutada=ejecutada,
                    precio_promedio=precio_promedio,
                    stop_loss=stop_loss,
                    profit_target=profit_target,
                    oca_group=oca_group,
                    intento=intento,
                )
            except Exception as error:
                return self._resultado_tras_fallo_con_capital_expuesto(
                    simbolo=simbolo,
                    cantidad_solicitada=cantidad,
                    cantidad_ejecutada=ejecutada,
                    precio_promedio=precio_promedio,
                    stop_loss=stop_loss,
                    profit_target=profit_target,
                    orden_padre_id=getattr(bracket.parent, "orderId", None),
                    intento=intento,
                    error=error,
                )

        # --- Fill completo ---------------------------------------------------
        try:
            self.journal.registrar(
                TipoEvento.ENTRADA_EJECUTADA,
                simbolo=simbolo,
                cantidad=ejecutada,
                precio=precio_promedio,
                detalle={
                    "stop_loss": stop_loss,
                    "profit_target": profit_target,
                    "oca_group": oca_group,
                    "tif_entrada": bracket.parent.tif,
                    "tif_proteccion": bracket.stopLoss.tif,
                    # Precio pedido vs precio pagado, para medir el slippage
                    # con datos propios en lugar de con percentiles históricos.
                    "precio_limite": precio_limite,
                    "precio_fill": round(float(precio_promedio), 4),
                    **self._slippage_realizado(precio_referencia, precio_promedio),
                    **procedencia,
                },
            )
            self.journal.registrar(
                TipoEvento.PROTECCION_COLOCADA,
                simbolo=simbolo,
                cantidad=ejecutada,
                detalle={
                    "oca_group": oca_group,
                    "stop_loss": stop_loss,
                    "profit_target": profit_target,
                },
            )

            mensaje = (
                f"Entrada completa en {simbolo}: {ejecutada} acciones a ${precio_promedio:.2f}. "
                f"Protección activa (stop ${stop_loss:.2f} / target ${profit_target:.2f}, "
                f"TIF=GTC, vinculadas por OCA)."
            )
            logger.info(mensaje)

            return ResultadoEjecucion(
                exito=True,
                estado=EstadoEjecucion.COMPLETADA.value,
                simbolo=simbolo,
                cantidad_solicitada=cantidad,
                cantidad_ejecutada=ejecutada,
                precio_promedio=precio_promedio,
                orden_padre_id=getattr(bracket.parent, "orderId", None),
                proteccion=proteccion,
                intentos_entrada=intento,
                mensaje=mensaje,
            )
        except Exception as error:
            # Mismo razonamiento que en el fill parcial: la posición ya existe.
            # Un fallo al registrar en la bitácora o al construir el mensaje no
            # puede convertirse en un "fallo de entrada".
            return self._resultado_tras_fallo_con_capital_expuesto(
                simbolo=simbolo,
                cantidad_solicitada=cantidad,
                cantidad_ejecutada=ejecutada,
                precio_promedio=precio_promedio,
                stop_loss=stop_loss,
                profit_target=profit_target,
                orden_padre_id=getattr(bracket.parent, "orderId", None),
                intento=intento,
                error=error,
                proteccion=proteccion,
            )

    def _bloqueo_por_precio_no_fiable(
        self,
        simbolo: str,
        cantidad: int,
        estado_mercado: Any,
    ) -> Optional[ResultadoEjecucion]:
        """Bloquea la entrada si el precio de mercado no es de fiar.

        Dos situaciones distintas, ambas descubiertas en producción:

        1. **No hay precio en absoluto.** La cuenta no tiene suscripción de
           datos (``Error 10089``). El ciclo de análisis **no se detiene** por
           esto: los indicadores técnicos se calculan con datos históricos, que
           sí llegan, así que la recomendación se genera con el cierre anterior
           como referencia. Es correcto para un símbolo de solo sugerencia —lo
           coloca una persona, viendo el precio en pantalla— pero mandar una
           orden límite real con esa referencia no lo es.
        2. **Hay precio pero es diferido o congelado.** ~15 minutos de retraso
           frente a un margen de orden límite del 0,3 %. NVDA se mueve más que
           eso en 15 minutos con frecuencia.

        El bloqueo es **configurable pero cerrado por omisión**
        (``allow_execution_with_delayed_price``). La salida correcta no es
        aflojar el bloqueo, es contratar los datos de mercado en IB.

        Args:
            simbolo: Ticker.
            cantidad: Acciones que se iban a comprar.
            estado_mercado: ``EstadoMercado`` de la consulta previa a la orden.

        Returns:
            El resultado del bloqueo, o ``None`` si el precio es utilizable.
        """
        permitir_diferido = bool(
            self._config_entrada.get("allow_execution_with_delayed_price", False)
        )

        if estado_mercado.precio is None:
            motivo = (
                "Interactive Brokers no entregó ningún precio para el símbolo. "
                "Lo más probable es que la cuenta no tenga suscripción de datos de "
                "mercado (Error 10089)."
            )
        elif not estado_mercado.dato_en_vivo and not permitir_diferido:
            motivo = (
                f"El único precio disponible es {estado_mercado.descripcion_tipo_dato}, "
                f"y con él no se puede fijar un precio límite con garantías."
            )
        else:
            return None

        mensaje = (
            f"⏸ Entrada de {simbolo} NO enviada: sin precio de mercado fiable.\n\n"
            f"{motivo}\n\n"
            f"No se envió ninguna orden y **no hay capital expuesto**. Tampoco se "
            f"consumió ningún reintento ni se abrió el circuit breaker.\n\n"
            f"Ojo con esto: la recomendación se pudo generar igualmente porque los "
            f"indicadores técnicos usan datos HISTÓRICOS, que sí llegan. Es decir, "
            f"sus niveles están anclados al cierre anterior, no al mercado de ahora.\n\n"
            f"Cómo se arregla, en orden de preferencia:\n"
            f"1. Contratar la suscripción de datos de mercado en IB (lo correcto).\n"
            f"2. Poner `market_data_type: 3` para al menos recibir dato diferido.\n"
            f"3. Solo con conocimiento de causa: "
            f"`allow_execution_with_delayed_price: true`."
        )

        logger.error(
            "Entrada de %s bloqueada por precio no fiable: precio=%s, tipo=%s (%s)",
            simbolo,
            estado_mercado.precio,
            estado_mercado.tipo_dato,
            estado_mercado.descripcion_tipo_dato,
        )

        self.journal.registrar(
            TipoEvento.BLOQUEO_SIN_PRECIO_EN_VIVO,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=estado_mercado.precio or 0.0,
            detalle={
                # `motivo_bloqueo` y no `motivo`: `como_detalle()` ya trae un
                # `motivo` propio (el estado de halt) y lo pisaría al expandirse.
                "motivo_bloqueo": motivo,
                "origen": "comprobacion_preventiva_pre_orden",
                "reintentos_consumidos": 0,
                "circuit_breaker_afectado": False,
                "permitir_diferido": permitir_diferido,
                **estado_mercado.como_detalle(),
            },
        )

        # critica=True, a diferencia del halt: un halt se resuelve solo y no
        # pide nada al usuario, mientras que esto NO se arregla esperando —
        # requiere una decisión suya (contratar datos o aflojar el ajuste) y
        # mientras no la tome el bot no podrá ejecutar ninguna entrada.
        self._enviar_alerta(mensaje, True)

        return ResultadoEjecucion(
            exito=False,
            estado=EstadoEjecucion.BLOQUEADA_SIN_PRECIO_EN_VIVO.value,
            simbolo=simbolo,
            cantidad_solicitada=cantidad,
            intentos_entrada=0,
            mensaje=mensaje,
        )

    def _resultado_bloqueado_por_halt(
        self,
        simbolo: str,
        cantidad: int,
        estado_mercado: Any,
    ) -> ResultadoEjecucion:
        """Construye el resultado de una entrada bloqueada por un halt.

        Decisión de severidad (documentada a propósito, porque no es obvia)
        ------------------------------------------------------------------
        Un halt se registra en la bitácora **con el mismo detalle que un rechazo
        de IB**, pero se notifica con **menor severidad**. Las tres razones:

        1. **No requiere ninguna acción del usuario.** Un margen insuficiente o
           un contrato mal configurado se arreglan; un halt se espera. Marcarlo
           como crítico entrenaría al usuario a ignorar las alertas críticas,
           que es exactamente lo que no se quiere el día que llegue una de
           verdad (una posición sin protección).
        2. **Es transitorio y se reintenta solo.** El siguiente ciclo del
           planificador volverá a evaluar el símbolo sin que nadie intervenga.
        3. **No hay capital expuesto ni riesgo latente.** Se detecta antes de
           enviar nada.

        Sí se notifica —no se silencia— porque el usuario necesita saber por qué
        no llegó recomendación o por qué su ``/execute`` no hizo nada. El
        silencio le haría pensar que el bot está roto, que es peor que un aviso
        de más.

        Args:
            simbolo: Ticker.
            cantidad: Acciones que se iban a comprar.
            estado_mercado: ``EstadoMercado`` con el detalle del halt.

        Returns:
            Un resultado que indica el bloqueo, con ``intentos_entrada`` en cero
            para dejar constancia de que no se consumió ningún reintento.
        """
        mensaje = (
            f"⏸ Entrada de {simbolo} NO enviada: {estado_mercado.motivo_halt}.\n\n"
            f"Interactive Brokers reporta el instrumento detenido, así que no se calculó "
            f"tamaño de posición ni se envió ninguna orden. No hay capital expuesto.\n\n"
            f"Un halt es transitorio y ajeno al bot: no hace falta que hagas nada. El "
            f"próximo ciclo de análisis reevaluará {simbolo} automáticamente. Tampoco se "
            f"consumió ninguno de los reintentos de orden ni se abrió el circuit breaker."
        )

        logger.warning(
            "Entrada de %s bloqueada preventivamente: %s (tick 49 = %s)",
            simbolo,
            estado_mercado.motivo_halt,
            estado_mercado.halted_crudo,
        )

        self.journal.registrar(
            TipoEvento.BLOQUEO_INSTRUMENTO_HALTED,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=estado_mercado.precio or 0.0,
            detalle={
                "motivo": "instrumento halted",
                "origen": "comprobacion_preventiva_pre_orden",
                "reintentos_consumidos": 0,
                "circuit_breaker_afectado": False,
                **estado_mercado.como_detalle(),
            },
        )

        # critica=False: ver la decisión de severidad en el docstring.
        self._enviar_alerta(mensaje, False)

        return ResultadoEjecucion(
            exito=False,
            estado=EstadoEjecucion.BLOQUEADA_POR_HALT.value,
            simbolo=simbolo,
            cantidad_solicitada=cantidad,
            intentos_entrada=0,
            mensaje=mensaje,
        )

    def _resultado_tras_fallo_con_capital_expuesto(
        self,
        simbolo: str,
        cantidad_solicitada: int,
        cantidad_ejecutada: int,
        precio_promedio: float,
        stop_loss: float,
        profit_target: float,
        orden_padre_id: Optional[int],
        intento: int,
        error: Exception,
        proteccion: Optional[ResultadoProteccion] = None,
    ) -> ResultadoEjecucion:
        """Construye el resultado de un fallo posterior a un fill confirmado.

        Existe para sostener una invariante: **una excepción que ocurre después
        de que la entrada se ejecutó nunca debe presentarse como un fallo de
        entrada.** Si se propagara al bucle de reintentos, el usuario recibiría
        el mensaje "no hay capital expuesto" siendo falso, y el bot reintentaría
        la compra sobre una posición que ya existe — apilando exposición justo
        en el momento en que algo ya está yendo mal.

        Args:
            simbolo: Ticker.
            cantidad_solicitada: Acciones pedidas.
            cantidad_ejecutada: Acciones realmente compradas.
            precio_promedio: Precio promedio de ejecución.
            stop_loss: Nivel de stop previsto.
            profit_target: Nivel de target previsto.
            orden_padre_id: ``orderId`` de la entrada.
            intento: Número de intento en curso.
            error: La excepción que se capturó.
            proteccion: Resultado de protección, si se llegó a conocer.

        Returns:
            Un resultado que refleja que hay posición abierta y que requiere
            revisión manual.
        """
        # La posición se marca como desprotegida para que la tarea periódica
        # siga alertando hasta que alguien la atienda. Es deliberado ser
        # pesimista: no se sabe en qué punto falló, así que no se puede asumir
        # que la protección quedó activa.
        self.posiciones_desprotegidas[simbolo] = {
            "cantidad": cantidad_ejecutada,
            "precio_entrada": precio_promedio,
            "stop_loss": stop_loss,
            "profit_target": profit_target,
            "intentos": intento,
        }

        mensaje = (
            f"🚨 CRÍTICO: la entrada de {simbolo} SÍ se ejecutó "
            f"({cantidad_ejecutada}/{cantidad_solicitada} acciones a ${precio_promedio:.2f}) "
            f"pero falló el procesamiento posterior: {error}\n\n"
            f"HAY CAPITAL EXPUESTO. No se puede confirmar que las órdenes de protección "
            f"quedaran activas. Entra a IB AHORA y verifica que existan el stop-loss en "
            f"${stop_loss:.2f} y el profit target en ${profit_target:.2f} sobre "
            f"{cantidad_ejecutada} acciones. Si no están, colócalos a mano o cierra la "
            f"posición.\n\n"
            f"El bot NO reintentará esta entrada: hacerlo apilaría exposición sobre una "
            f"posición que ya existe."
        )

        logger.critical(
            "Fallo posterior a un fill confirmado en %s (%s acciones a %.2f): %s",
            simbolo,
            cantidad_ejecutada,
            precio_promedio,
            error,
            exc_info=True,
        )

        try:
            self.journal.registrar(
                TipoEvento.REQUIERE_REVISION_MANUAL,
                simbolo=simbolo,
                cantidad=cantidad_ejecutada,
                precio=precio_promedio,
                detalle={
                    "origen": "fallo_posterior_a_fill",
                    "error": str(error),
                    "capital_expuesto": True,
                    "stop_loss": stop_loss,
                    "profit_target": profit_target,
                },
            )
        except Exception:
            # Si ni la bitácora responde, al menos la alerta debe salir.
            logger.critical("Tampoco se pudo escribir en la bitácora.")

        self._enviar_alerta(mensaje, True)

        return ResultadoEjecucion(
            exito=False,
            estado=EstadoEjecucion.REQUIERE_REVISION_MANUAL.value,
            simbolo=simbolo,
            cantidad_solicitada=cantidad_solicitada,
            cantidad_ejecutada=cantidad_ejecutada,
            precio_promedio=precio_promedio,
            orden_padre_id=orden_padre_id,
            proteccion=proteccion,
            intentos_entrada=intento,
            mensaje=mensaje,
            advertencias=["Fallo posterior a un fill confirmado: hay capital expuesto."],
        )

    def _manejar_fill_parcial(
        self,
        simbolo: str,
        contrato: Any,
        bracket: Any,
        trade_padre: Any,
        cantidad_solicitada: int,
        cantidad_ejecutada: int,
        precio_promedio: float,
        stop_loss: float,
        profit_target: float,
        oca_group: str,
        intento: int,
    ) -> ResultadoEjecucion:
        """Ajusta la protección a la cantidad realmente ejecutada.

        Cuando la entrada se llena parcialmente, las órdenes hijas del bracket
        siguen dimensionadas para la cantidad original. Hay que reemplazarlas
        por otras del tamaño real, y hacerlo de inmediato: la parte ejecutada
        es capital vivo y no debe quedar sin bracket ni temporalmente.

        Args:
            simbolo: Ticker.
            contrato: Contrato de IB.
            bracket: Bracket original enviado.
            trade_padre: Trade de la orden de entrada.
            cantidad_solicitada: Acciones pedidas.
            cantidad_ejecutada: Acciones realmente compradas.
            precio_promedio: Precio promedio de ejecución.
            stop_loss: Nivel de stop.
            profit_target: Nivel de target.
            oca_group: Grupo OCA del bracket original.
            intento: Número de intento.

        Returns:
            El resultado de la ejecución parcial.
        """
        aviso = (
            f"Orden parcialmente llenada: {cantidad_ejecutada}/{cantidad_solicitada} acciones "
            f"{simbolo} a ${precio_promedio:.2f}. Todos los cálculos siguientes (stop, target, "
            f"P&L) usarán {cantidad_ejecutada} acciones, no {cantidad_solicitada}."
        )
        logger.warning(aviso)
        self._enviar_alerta(aviso, False)

        self.journal.registrar(
            TipoEvento.ENTRADA_PARCIAL,
            simbolo=simbolo,
            cantidad=cantidad_ejecutada,
            precio=precio_promedio,
            detalle={
                "cantidad_solicitada": cantidad_solicitada,
                "cantidad_ejecutada": cantidad_ejecutada,
                "oca_group": oca_group,
            },
        )

        # Se retiran las hijas dimensionadas para la cantidad original y se
        # colocan nuevas por la cantidad real, con su propio grupo OCA.
        self._cancelar_ordenes_de_proteccion_huerfanas(bracket)

        proteccion = self.asegurar_proteccion(
            simbolo=simbolo,
            cantidad=cantidad_ejecutada,
            precio_entrada=precio_promedio,
            stop_loss=stop_loss,
            profit_target=profit_target,
            contrato=contrato,
        )

        # El remanente no llenado de la orden padre se cancela. Esto NUNCA
        # afecta a la protección ya colocada sobre la parte ejecutada.
        self._cancelar_trade(trade_padre, motivo="remanente_fill_parcial")

        if proteccion.posicion_cerrada:
            estado = EstadoEjecucion.CERRADA_POR_FALLO_PROTECCION.value
            exito = False
        elif proteccion.colocada:
            estado = EstadoEjecucion.PARCIAL.value
            exito = True
        else:
            estado = EstadoEjecucion.REQUIERE_REVISION_MANUAL.value
            exito = False

        return ResultadoEjecucion(
            exito=exito,
            estado=estado,
            simbolo=simbolo,
            cantidad_solicitada=cantidad_solicitada,
            cantidad_ejecutada=cantidad_ejecutada,
            precio_promedio=precio_promedio,
            orden_padre_id=getattr(bracket.parent, "orderId", None),
            proteccion=proteccion,
            intentos_entrada=intento,
            mensaje=f"{aviso} {proteccion.mensaje}",
            advertencias=[aviso],
        )

    # --------------------------------------------------------- protección
    def asegurar_proteccion(
        self,
        simbolo: str,
        cantidad: int,
        precio_entrada: float,
        stop_loss: float,
        profit_target: float,
        contrato: Optional[Any] = None,
        encima_de_ventas_vivas: bool = False,
    ) -> ResultadoProteccion:
        """Coloca (o reconstruye) el bracket de protección de una posición.

        Se usa en tres situaciones:

        * tras un **fill parcial**, para redimensionar la protección,
        * cuando ``/pausar`` cancela una orden que ya tenía fill parcial,
        * al detectar una posición abierta **sin** protección activa.

        Aplica la política agresiva de reintentos y, si se agotan, cierra la
        posición automáticamente (``auto_close_position_if_protection_fails``,
        confirmado por el usuario).

        Args:
            simbolo: Ticker.
            cantidad: Acciones a proteger (la cantidad REAL en cartera).
            precio_entrada: Precio promedio de entrada.
            stop_loss: Nivel de stop.
            profit_target: Nivel de target.
            contrato: Contrato de IB ya calificado, si se tiene.
            encima_de_ventas_vivas: Colocar el par aunque queden ventas vivas
                que no se dejaron retirar. SOLO para restaurar tras un cierre
                manual abortado, donde es una decisión ya tomada: la pata
                superviviente puede ser el target, y sin bracket la posición
                quedaría desnuda a la baja; se avisa de la pata duplicada. En
                cualquier otro caso, ``False``: no se envía nada encima de una
                venta viva.

        Returns:
            El resultado del intento de protección.
        """
        max_intentos =int(self._config_proteccion.get("protection_order_retry_max_attempts", 5))
        intervalo = float(self._config_proteccion.get("protection_order_retry_interval_seconds", 5))
        cerrar_si_falla = bool(
            self._config_proteccion.get("auto_close_position_if_protection_fails", True)
        )

        ultimo_error = ""

        for intento in range(1, max_intentos + 1):
            # --- Antes de enviar nada: ¿hay conexión, y qué hay YA en IB? -----
            #
            # Hasta el 26/10/2026 cada intento enviaba un par nuevo sin mirar.
            # Si el anterior había fallado DESPUÉS de enviar el stop —la
            # conexión cae entre los dos envíos, o falla algo posterior como la
            # bitácora—, el stop viejo seguía vivo y el par nuevo se ponía
            # encima: dos ventas por las mismas acciones, y la cuenta CORTA si
            # el precio caía. Y sin conexión, los cinco intentos se agotaban en
            # ~25 s —IB tarda ~45-50 s en volver— y terminaban en un cierre a
            # mercado por una simple desconexión.
            if not self.ib.esta_conectado:
                return self._proteccion_pendiente_de_conexion(
                    simbolo, cantidad, precio_entrada, stop_loss, profit_target, intento - 1
                )
            existente = self._proteccion_en_ib(simbolo, cantidad)
            if existente is None:
                return self._proteccion_pendiente_de_conexion(
                    simbolo, cantidad, precio_entrada, stop_loss, profit_target, intento - 1
                )
            oca_completo, hay_otras_ventas = existente
            if oca_completo is not None:
                mensaje = (
                    f"Protección de {simbolo} ya activa en IB ({cantidad} acciones, "
                    f"ocaGroup={oca_completo}): no se envía otra."
                )
                logger.info(mensaje)
                self.posiciones_desprotegidas.pop(simbolo, None)
                return ResultadoProteccion(
                    colocada=True, oca_group=oca_completo, intentos=intento, mensaje=mensaje
                )
            if hay_otras_ventas and not encima_de_ventas_vivas:
                limpieza = self.cancelar_ventas_vivas_de(simbolo)
                if not limpieza.completa or limpieza.ejecutadas:
                    return self._proteccion_requiere_revision(
                        simbolo, cantidad, limpieza, intento - 1
                    )

            oca_group = self._generar_oca_group(simbolo)
            try:
                if contrato is None:
                    contrato = self.ib.crear_contrato(simbolo)
                orden_stop = StopOrder("SELL", cantidad, round(stop_loss, 2))
                orden_target = LimitOrder("SELL", cantidad, round(profit_target, 2))
                # Sin orden padre: ambas se transmiten por sí mismas.
                self._aplicar_oca(
                    orden_stop, orden_target, oca_group, es_bracket_con_padre=False
                )

                # El stop primero: si el proceso se interrumpiera entre las dos
                # llamadas, es preferible quedar con stop y sin target que al
                # revés. El vínculo OCA se completa al llegar la segunda.
                trade_stop = self.ib.ib.placeOrder(contrato, orden_stop)
                trade_target = self.ib.ib.placeOrder(contrato, orden_target)
                self.ib.dormir(1)

                if self._orden_rechazada(trade_stop) or self._orden_rechazada(trade_target):
                    # Si una de las dos quedó viva, se retira antes de reintentar:
                    # dejarla suelta sin su hermana rompería el vínculo OCA.
                    self._retirar_proteccion_incompleta(trade_stop, trade_target)
                    raise RuntimeError(
                        f"IB rechazó una de las órdenes de protección "
                        f"(stop: {self._estado_orden(trade_stop)}, "
                        f"target: {self._estado_orden(trade_target)})"
                    )

                mensaje = (
                    f"Protección activa en {simbolo}: {cantidad} acciones, stop "
                    f"${stop_loss:.2f} / target ${profit_target:.2f}, TIF=GTC, ocaGroup="
                    f"{oca_group} (intento {intento}/{max_intentos})."
                )
                logger.info(mensaje)
                self.journal.registrar(
                    TipoEvento.PROTECCION_COLOCADA,
                    simbolo=simbolo,
                    cantidad=cantidad,
                    precio=precio_entrada,
                    detalle={
                        "oca_group": oca_group,
                        "stop_loss": stop_loss,
                        "profit_target": profit_target,
                        "intentos": intento,
                    },
                )
                self.posiciones_desprotegidas.pop(simbolo, None)

                return ResultadoProteccion(
                    colocada=True,
                    oca_group=oca_group,
                    intentos=intento,
                    mensaje=mensaje,
                    id_stop=getattr(orden_stop, "orderId", None),
                    id_target=getattr(orden_target, "orderId", None),
                )

            except Exception as error:  # el broker puede lanzar tipos variados
                ultimo_error = str(error)
                logger.critical(
                    "FALLO AL COLOCAR PROTECCIÓN de %s (intento %s/%s): %s. "
                    "Hay %s acciones expuestas SIN red de seguridad.",
                    simbolo,
                    intento,
                    max_intentos,
                    error,
                    cantidad,
                )
                self.posiciones_desprotegidas[simbolo] = {
                    "cantidad": cantidad,
                    "precio_entrada": precio_entrada,
                    "stop_loss": stop_loss,
                    "profit_target": profit_target,
                    "intentos": intento,
                }
                self._enviar_alerta(
                    f"🚨 CRÍTICO: no se pudo colocar la protección de {simbolo} "
                    f"({cantidad} acciones a ${precio_entrada:.2f}). Intento "
                    f"{intento}/{max_intentos}. La posición está VIVA y SIN stop-loss. "
                    f"Error: {error}",
                    True,
                )
                if intento < max_intentos:
                    self.ib.dormir(intervalo)

        # --- Se agotaron los reintentos --------------------------------------
        self.journal.registrar(
            TipoEvento.PROTECCION_FALLIDA,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=precio_entrada,
            detalle={"intentos": max_intentos, "ultimo_error": ultimo_error},
        )

        if not cerrar_si_falla:
            mensaje = (
                f"No se pudo colocar la protección de {simbolo} tras {max_intentos} intentos y "
                f"el cierre automático está desactivado. La posición sigue abierta y "
                f"DESPROTEGIDA. Coloca el stop-loss manualmente desde IB de inmediato."
            )
            logger.critical(mensaje)
            self._enviar_alerta(f"🚨 {mensaje}", True)
            return ResultadoProteccion(
                colocada=False,
                intentos=max_intentos,
                mensaje=mensaje,
            )

        # Cierre automático: decisión confirmada por el usuario. Se acepta el
        # trade-off de cerrar una posición potencialmente buena por un error
        # transitorio de la API, antes que dejar capital sin red de seguridad.
        #
        # Pero NO por una desconexión (26/10/2026), y NO encima de una venta
        # viva: el último intento pudo dejar un stop enviado, y una venta a
        # mercado encima de él dejaría la cuenta corta si los dos se llenan.
        if not self.ib.esta_conectado:
            return self._proteccion_pendiente_de_conexion(
                simbolo, cantidad, precio_entrada, stop_loss, profit_target, max_intentos
            )
        limpieza = self.cancelar_ventas_vivas_de(simbolo)
        if not limpieza.completa or limpieza.ejecutadas:
            return self._proteccion_requiere_revision(simbolo, cantidad, limpieza, max_intentos)

        logger.critical(
            "Cerrando automáticamente la posición de %s tras %s intentos fallidos de "
            "colocar la protección.",
            simbolo,
            max_intentos,
        )
        cerrada, precio_cierre = self.cerrar_posicion_a_mercado(simbolo, cantidad, contrato)

        if cerrada:
            pnl = (precio_cierre - precio_entrada) * cantidad
            mensaje = (
                f"Posición de {simbolo} CERRADA automáticamente a ${precio_cierre:.2f} tras "
                f"{max_intentos} intentos fallidos de colocar la protección. P&L: ${pnl:,.2f}. "
                f"Se prefirió cerrar antes que dejar {cantidad} acciones sin stop-loss."
            )
            self.journal.registrar(
                TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION,
                simbolo=simbolo,
                cantidad=cantidad,
                precio=precio_cierre,
                pnl_realizado=pnl,
                detalle={"motivo": "proteccion_no_colocada", "intentos": max_intentos},
            )
            self.posiciones_desprotegidas.pop(simbolo, None)
        else:
            mensaje = (
                f"🚨 MÁXIMA GRAVEDAD: no se pudo colocar la protección de {simbolo} NI cerrar "
                f"la posición automáticamente. Hay {cantidad} acciones vivas sin ninguna red "
                f"de seguridad. Entra a IB AHORA y cierra o protege la posición a mano."
            )
            self.journal.registrar(
                TipoEvento.REQUIERE_REVISION_MANUAL,
                simbolo=simbolo,
                cantidad=cantidad,
                detalle={"origen": "proteccion_y_cierre_fallidos"},
            )

        logger.critical(mensaje)
        self._enviar_alerta(mensaje, True)

        return ResultadoProteccion(
            colocada=False,
            intentos=max_intentos,
            posicion_cerrada=cerrada,
            mensaje=mensaje,
        )

    def _proteccion_en_ib(
        self, simbolo: str, cantidad: int
    ) -> Optional[Tuple[Optional[str], bool]]:
        """Qué ventas de un símbolo siguen vivas en IB.

        ``PendingCancel`` cuenta VIVA, como en todo este módulo: dar por muerta
        una orden que aún puede llenarse y enviar otra encima deja la cuenta
        corta (ver :data:`ESTADOS_TERMINALES`).

        Args:
            simbolo: Ticker.
            cantidad: Acciones que la protección tiene que cubrir.

        Returns:
            ``None`` si no se pudo preguntar. Si no, ``(oca, hay_otras)``:
            ``oca`` es el grupo de una protección COMPLETA —un stop y un target
            del mismo grupo, cada uno por ``cantidad``, y ninguna venta más— o
            ``None``; ``hay_otras`` es ``True`` si hay ventas vivas que no forman
            esa protección y hay que retirarlas antes de enviar un par nuevo.
        """
        ordenes = self.ib.obtener_ordenes_abiertas()
        if ordenes is None:
            return None
        ventas = [
            t.order
            for t in ordenes
            if t.contract.symbol == simbolo and str(t.order.action).upper() == "SELL"
        ]
        if not ventas:
            return None, False

        stops = [o for o in ventas if str(getattr(o, "orderType", "")).upper() in ("STP", "STP LMT")]
        targets = [o for o in ventas if str(getattr(o, "orderType", "")).upper() == "LMT"]
        if len(ventas) == 2 and len(stops) == 1 and len(targets) == 1:
            stop, target = stops[0], targets[0]
            oca = str(getattr(stop, "ocaGroup", "") or "")
            if (
                oca
                and oca == str(getattr(target, "ocaGroup", "") or "")
                and int(getattr(stop, "totalQuantity", 0) or 0) == cantidad
                and int(getattr(target, "totalQuantity", 0) or 0) == cantidad
            ):
                return oca, False
        return None, True

    def _proteccion_pendiente_de_conexion(
        self,
        simbolo: str,
        cantidad: int,
        precio_entrada: float,
        stop_loss: float,
        profit_target: float,
        intentos: int,
    ) -> ResultadoProteccion:
        """Sin conexión no se puede proteger, ni cerrar, ni saber qué hay en IB.

        NO es un fallo de protección y NO cierra la posición (decisión del
        usuario, 26/10/2026): el cierre fallaría igual sin conexión, y si la
        conexión volviera justo entonces vendería una posición sana por una
        desconexión. Se anota como desprotegida —lo que mantiene la alerta
        repetida— y la tarea periódica reconstruye la protección al volver la
        conexión, mirando antes las órdenes reales de IB.
        """
        mensaje = (
            f"🔌 No se pudo proteger {simbolo} ahora: sin conexión con IBGateway (o IB no "
            f"contestó qué órdenes tiene). NO se cierra la posición. La protección se "
            f"reconstruirá al volver la conexión; si había órdenes vivas en IB, siguen ahí."
        )
        logger.critical(mensaje)
        self.posiciones_desprotegidas[simbolo] = {
            "cantidad": cantidad,
            "precio_entrada": precio_entrada,
            "stop_loss": stop_loss,
            "profit_target": profit_target,
            "intentos": intentos,
        }
        self.journal.registrar(
            TipoEvento.PROTECCION_FALLIDA,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=precio_entrada,
            detalle={"intentos": intentos, "motivo": "sin_conexion"},
        )
        self._enviar_alerta(mensaje, True)
        return ResultadoProteccion(colocada=False, intentos=intentos, mensaje=mensaje)

    def _proteccion_requiere_revision(
        self, simbolo: str, cantidad: int, limpieza: Any, intentos: int
    ) -> ResultadoProteccion:
        """Quedaron ventas vivas que no se pudieron retirar, o una se llenó.

        No se envía protección nueva NI se cierra a mercado: cualquiera de las
        dos pondría otra venta encima de una que todavía puede llenarse, y la
        cuenta quedaría corta. Lo decide una persona mirando IB.
        """
        mensaje = (
            f"🚨 {simbolo}: hay órdenes de venta vivas que no forman una protección "
            f"completa y no se pudieron retirar (sobreviven: {limpieza.supervivientes}, "
            f"ejecutadas: {limpieza.ejecutadas}, se pudo leer: {limpieza.pudo_leer}). NO se "
            f"envía protección nueva ni se cierra: vender encima podría dejar la cuenta "
            f"corta. Revisa en IB las órdenes de {simbolo} ({cantidad} acciones)."
        )
        logger.critical(mensaje)
        self.journal.registrar(
            TipoEvento.REQUIERE_REVISION_MANUAL,
            simbolo=simbolo,
            cantidad=cantidad,
            detalle={"origen": "proteccion_con_ventas_vivas", "intentos": intentos},
        )
        self._enviar_alerta(mensaje, True)
        return ResultadoProteccion(colocada=False, intentos=intentos, mensaje=mensaje)

    def alertar_posiciones_desprotegidas(self) -> List[str]:
        """Reenvía la alerta crítica de cada posición que siga desprotegida.

        Pensado para llamarse periódicamente desde el bucle principal, para que
        la alerta se repita cada pocos minutos en vez de enviarse una sola vez.

        Returns:
            Lista de símbolos por los que se alertó en esta pasada.
        """
        alertados: List[str] = []
        for simbolo, datos in list(self.posiciones_desprotegidas.items()):
            mensaje = (
                f"🚨 RECORDATORIO CRÍTICO: {simbolo} sigue con {datos['cantidad']} acciones "
                f"SIN protección activa (entrada ${datos['precio_entrada']:.2f}). Coloca el "
                f"stop-loss manualmente desde IB o cierra la posición."
            )
            self._enviar_alerta(mensaje, True)
            alertados.append(simbolo)
        return alertados

    def marcar_posicion_atendida(self, simbolo: str) -> bool:
        """Deja de alertar por una posición desprotegida ya atendida a mano.

        Args:
            simbolo: Ticker.

        Returns:
            ``True`` si había una alerta activa que se retiró.
        """
        return self.posiciones_desprotegidas.pop(simbolo, None) is not None

    # ------------------------------------------------------------- cierres
    def cerrar_posicion_a_mercado(
        self,
        simbolo: str,
        cantidad: int,
        contrato: Optional[Any] = None,
    ) -> tuple[bool, float]:
        """Cierra una posición larga con una orden de mercado.

        Args:
            simbolo: Ticker.
            cantidad: Acciones a vender.
            contrato: Contrato de IB ya calificado, si se tiene.

        Returns:
            Tupla ``(exito, precio_de_cierre)``.
        """
        try:
            contrato = contrato if contrato is not None else self.ib.crear_contrato(simbolo)
            orden = MarketOrder("SELL", cantidad)
            orden.tif = "DAY"
            trade = self.ib.ib.placeOrder(contrato, orden)

            timeout = float(self._config_broker.get("order_fill_timeout_seconds", 60))
            espera = self._esperar_fill(trade, cantidad, timeout_segundos=timeout)
            ejecutada, precio = espera.cantidad_ejecutada, espera.precio_promedio

            if ejecutada <= 0:
                logger.critical(
                    "La orden de cierre a mercado de %s no se llenó (estado: %s, motivo: %s). "
                    "La posición sigue viva.",
                    simbolo,
                    espera.estado_final,
                    espera.motivo_ib or "no reportado",
                )
                return False, 0.0

            logger.info("Posición de %s cerrada: %s acciones a $%.2f", simbolo, ejecutada, precio)
            return True, precio

        except Exception as error:
            logger.critical("No se pudo cerrar la posición de %s a mercado: %s", simbolo, error)
            return False, 0.0

    # -------------------------------------------- cancelación (kill switch)
    def cancelar_ordenes_de_entrada_working(self) -> List[Dict[str, Any]]:
        """Cancela toda orden de ENTRADA aún viva. Usado por ``/pausar``.

        Solo se cancelan órdenes de compra (entradas). Las órdenes de venta
        —stop-loss y profit target— se dejan intactas a propósito: son la
        protección de posiciones ya abiertas y cancelarlas al pausar dejaría
        capital desnudo, que es justo lo contrario de lo que busca un kill
        switch.

        Returns:
            Lista de diccionarios describiendo cada cancelación. Los que traen
            ``cantidad_ejecutada > 0`` corresponden a fills parciales que
            necesitan protección inmediata; el llamador debe encargarse de
            colocársela con :meth:`asegurar_proteccion`.
        """
        canceladas: List[Dict[str, Any]] = []

        ordenes = self.ib.obtener_ordenes_abiertas()
        if ordenes is None:
            # Sin respuesta de IB no hay nada que se pueda cancelar ahora; la
            # siguiente pasada lo intentará con conexión.
            logger.warning(
                "No se pudieron consultar las órdenes de IB: la limpieza de compras "
                "working se salta en esta pasada."
            )
            return canceladas

        for trade in ordenes:
            orden = trade.order
            if str(orden.action).upper() != "BUY":
                continue

            simbolo = trade.contract.symbol
            ejecutada = int(getattr(trade.orderStatus, "filled", 0) or 0)
            precio_promedio = float(getattr(trade.orderStatus, "avgFillPrice", 0.0) or 0.0)

            try:
                self.ib.ib.cancelOrder(orden)
                logger.info(
                    "Orden de entrada cancelada por kill switch: %s, %s acciones solicitadas, "
                    "%s ya ejecutadas.",
                    simbolo,
                    orden.totalQuantity,
                    ejecutada,
                )
            except Exception as error:
                logger.error("No se pudo cancelar la orden de entrada de %s: %s", simbolo, error)
                continue

            registro = {
                "simbolo": simbolo,
                "cantidad_solicitada": int(orden.totalQuantity),
                "cantidad_ejecutada": ejecutada,
                "precio_promedio": precio_promedio,
                "order_id": getattr(orden, "orderId", None),
            }
            canceladas.append(registro)

            self.journal.registrar(
                TipoEvento.ORDEN_CANCELADA,
                simbolo=simbolo,
                cantidad=int(orden.totalQuantity),
                detalle={**registro, "motivo": "kill_switch_pausar"},
            )

        return canceladas

    def cancelar_remanentes_de_entrada(self) -> List[str]:
        """Cancela los remanentes de órdenes de entrada al cierre de mercado.

        IB cancela por su cuenta las órdenes TIF=DAY al cierre, pero hacerlo
        explícitamente deja constancia en la bitácora y permite notificar el
        estado final de la posición.

        Returns:
            Lista de símbolos cuyos remanentes se cancelaron.
        """
        cancelados: List[str] = []
        ordenes = self.ib.obtener_ordenes_abiertas()
        if ordenes is None:
            logger.warning(
                "No se pudieron consultar las órdenes de IB: la cancelación de "
                "remanentes de entrada se salta en esta pasada."
            )
            return cancelados
        for trade in ordenes:
            orden = trade.order
            if str(orden.action).upper() != "BUY":
                continue
            if str(getattr(orden, "tif", "")).upper() != "DAY":
                continue

            try:
                self.ib.ib.cancelOrder(orden)
                cancelados.append(trade.contract.symbol)
                logger.info(
                    "Remanente de entrada cancelado al cierre: %s", trade.contract.symbol
                )
            except Exception as error:
                logger.error(
                    "No se pudo cancelar el remanente de %s: %s", trade.contract.symbol, error
                )
        return cancelados

    def cancelar_protecciones_de(self, simbolo: str) -> ResultadoCancelacion:
        """Retira las órdenes de protección de un símbolo y lo COMPRUEBA.

        Se llama ANTES de vender, y en ese punto del flujo toda orden de venta
        viva del símbolo es por construcción una pata del bracket: la
        operación es exactamente :meth:`cancelar_ventas_vivas_de`. El nombre
        propio se conserva porque quien lee la llamada necesita saber QUÉ se
        está retirando, no solo qué acción tienen las órdenes.

        Args:
            simbolo: Ticker cuyas protecciones hay que retirar.

        Returns:
            Qué se canceló y qué sobrevivió.
        """
        return self.cancelar_ventas_vivas_de(simbolo)

    def cancelar_ventas_vivas_de(self, simbolo: str) -> ResultadoCancelacion:
        """Cancela TODA orden de venta viva de un símbolo y lo COMPRUEBA.

        No basta con llamar a ``cancelOrder``: IB puede aceptar la petición y
        dejar la orden viva. Cualquier SELL superviviente puede llenarse
        después contra una posición ya reducida o en cero, y ahí la cuenta
        acaba CORTA. Da igual de qué orden se trate: una pata de protección
        que sobrevivió a su cancelación, o una orden de cierre cuya espera de
        fill venció sin que nadie la retirara. Por eso se relee el estado en
        vez de creerse la llamada.

        Y no basta con releer: hay que poder AFIRMAR que se releyó. Sin sesión
        no habría objetivo, ni supervivientes, ni cancelaciones — y el
        resultado saldría ``completa``, que es el permiso exacto que
        ``confirmar_cierre_manual`` necesita para mandar la MARKET SELL con el
        bracket quizá entero al otro lado. Por eso la guarda de conexión de
        arriba Y la de ``None`` de abajo.

        Esta guarda vivió primero solo aquí, con el argumento de que el riesgo
        lo corría solo este flujo. Era falso: el 21 y el 23/10/2026 la tarea
        periódica leyó la misma lista vacía por desconexión como "MSFT perdió
        su protección" e intentó colocarle un segundo bracket. Desde el
        24/10/2026 ``obtener_ordenes_abiertas`` devuelve ``None`` cuando no
        pudo preguntar, y cada llamador lo maneja.

        Args:
            simbolo: Ticker cuyas órdenes de venta hay que retirar.

        Returns:
            Qué se canceló y qué sobrevivió, y si se pudo llegar a mirar.
        """
        if not self.ib.esta_conectado:
            logger.critical(
                "No se pudo comprobar si quedan ventas vivas de %s: sin sesión con "
                "IBGateway. La cancelación NO se puede dar por completa.",
                simbolo,
            )
            return ResultadoCancelacion(
                canceladas=[], supervivientes=[], pudo_leer=False
            )

        # `obtener_ordenes_abiertas` (`openTrades()`) ya excluye los estados
        # terminales, así que aquí no hace falta —ni se puede— volver a
        # filtrarlos: una orden ya `Cancelled` nunca llega a este bucle, y con
        # ello tampoco el `Error 10148: ... cannot be cancelled, state:
        # Cancelled` que produciría mandarle un `cancelOrder`.
        objetivo: Dict[int, Any] = {}
        ordenes = self.ib.obtener_ordenes_abiertas()
        if ordenes is None:
            # NO se puede afirmar que no haya ventas vivas: devolverlo como "nada
            # que cancelar" dejaría al cierre manual vender encima de un stop
            # que sigue en IB. Se trata como la desconexión que es: la sesión
            # pudo caer entre la guarda de arriba y esta consulta.
            logger.critical(
                "No se pudieron consultar las ventas vivas de %s en IB. La "
                "cancelación NO se puede dar por completa.",
                simbolo,
            )
            return ResultadoCancelacion(
                canceladas=[], supervivientes=[], pudo_leer=False
            )
        for trade in ordenes:
            orden = trade.order
            if str(orden.action).upper() != "SELL":
                continue
            if trade.contract.symbol != simbolo:
                continue
            objetivo[int(getattr(orden, "orderId", 0) or 0)] = orden

        for order_id, orden in objetivo.items():
            try:
                self.ib.ib.cancelOrder(orden)
            except Exception as error:
                logger.error(
                    "No se pudo cancelar la orden de venta %s de %s: %s",
                    order_id,
                    simbolo,
                    error,
                )

        # La sesión se puede caer entre los `cancelOrder` y la relectura: ahí
        # las peticiones se mandaron pero nadie sabe si prendieron, y una lista
        # vacía volvería a leerse como "no queda ninguna viva". Se comprueba
        # otra vez, con las canceladas conocidas puestas a cero: sin relectura
        # no hay ni una sola orden de la que se pueda afirmar que se fue.
        if not self.ib.esta_conectado:
            logger.critical(
                "La sesión con IBGateway se cayó mientras se cancelaban las ventas "
                "vivas de %s: no se puede comprobar cuáles se retiraron.",
                simbolo,
            )
            return ResultadoCancelacion(
                canceladas=[], supervivientes=sorted(objetivo), pudo_leer=False
            )

        supervivientes = self._esperar_confirmacion_de_cancelacion(simbolo, set(objetivo))

        # La espera puede durar segundos, y la sesión se puede caer dentro de
        # ella. Sin este segundo control, `obtener_ordenes_de_la_sesion`
        # devolvería `[]` por falta de socket, ninguna orden constaría viva y la
        # cancelación saldría `completa`: el permiso exacto para mandar la
        # MARKET SELL sin haber visto nada.
        if not self.ib.esta_conectado:
            logger.critical(
                "La sesión con IBGateway se cayó mientras se esperaba la confirmación "
                "de las cancelaciones de %s: no se puede comprobar cuáles se retiraron.",
                simbolo,
            )
            return ResultadoCancelacion(
                canceladas=[], supervivientes=sorted(objetivo), pudo_leer=False
            )

        # Una pata que se LLENÓ durante la espera no se canceló: vendió la
        # posición. `Filled` es terminal, así que sale de `supervivientes` sin
        # hacer ruido y la cancelación queda `completa` — correcto para "¿puede
        # llenarse todavía?", y catastrófico si el llamador lo lee como "no ha
        # pasado nada". Se separa aquí para que el aborto de
        # `confirmar_cierre_manual` pueda decir QUÉ pasó.
        ejecutadas = self._ventas_ejecutadas(set(objetivo))
        canceladas = sorted(set(objetivo) - set(supervivientes) - set(ejecutadas))

        if ejecutadas:
            logger.critical(
                "Una pata de protección de %s se EJECUTÓ mientras se cancelaba: %s. "
                "La posición ya no es la fotografiada: cualquier venta calculada "
                "sobre ella dejaría la cuenta CORTA.",
                simbolo,
                ejecutadas,
            )

        if supervivientes:
            logger.critical(
                "Quedaron órdenes de venta vivas de %s tras el intento de cancelación: "
                "%s. NO se puede colocar ninguna venta más: una SELL superviviente "
                "dejaría la cuenta corta.",
                simbolo,
                supervivientes,
            )

        return ResultadoCancelacion(
            canceladas=canceladas,
            supervivientes=supervivientes,
            ejecutadas=ejecutadas,
        )

    def _esperar_confirmacion_de_cancelacion(
        self, simbolo: str, objetivo: Set[int]
    ) -> List[int]:
        """Espera a que IB confirme cada cancelación, y devuelve las que no.

        `IB.cancelOrder` (ib_insync/ib.py:697-706) manda la petición al socket y
        marca el trade local como ``PendingCancel`` de forma SÍNCRONA, antes de
        volver. La confirmación de IB llega después, por el bucle de eventos.
        Clasificar justo al salir del bucle de cancelación lee, por tanto, el
        sello local y no la respuesta de IB: ``PendingCancel`` no es terminal, así
        que TODAS las patas canceladas salen como supervivientes y
        ``/cerrar_confirmar`` no puede vender nunca. Eso es lo que pasó el
        11/09/2026 con las órdenes 93 y 94 de NVDA, y lo que habría pasado en
        cualquier otra invocación.

        Se lee ``obtener_ordenes_de_la_sesion`` (``IB.trades()``) y no
        ``openTrades()``: esta última ya filtró por estado terminal, así que
        preguntarle el estado a lo que devuelve no puede contestar nada.

        Se cede el control con ``ib.dormir`` en cada vuelta —no es un sondeo en
        vacío—: ``IB.sleep`` corre el bucle de eventos de ib_insync, que es lo
        único que hace llegar las confirmaciones. Un bucle que no cediera el
        control no vería ninguna por muchas vueltas que diera.

        Y hay plazo en vez de espera indefinida porque este flujo tiene a un
        humano esperando delante de Telegram con una posición abierta: IB puede
        no contestar nunca (el 21/08/2026 una espera sin techo dejó al bot 11
        horas bloqueado con capital fuera). Vencido el plazo, lo que siga en
        ``PendingCancel`` cuenta VIVO — no vender es recuperable; vender con una
        pata capaz de llenarse deja la cuenta CORTA.

        Args:
            simbolo: Ticker, solo para el registro.
            objetivo: ``orderId`` de las órdenes a las que se pidió cancelación.

        Returns:
            Los ``orderId`` que NO se pudo confirmar que murieran, ordenados.
        """
        if not objetivo:
            return []

        limite = float(
            self._config_broker.get("cancel_confirmation_timeout_seconds", 10)
        )
        paso = float(self._config_broker.get("cancel_confirmation_poll_seconds", 0.5))
        paso = max(paso, 0.05)
        # Suelo para el plazo por la misma razón que lo tiene `paso`, y con más
        # motivo: con `limite <= 0` el bucle no da NI UNA vuelta, nadie cede el
        # control al bucle de eventos de ib_insync y ninguna confirmación llega
        # jamás. Toda pata recién cancelada se leería en `PendingCancel` —el
        # sello síncrono de `IB.cancelOrder`— y `/cerrar_confirmar` no podría
        # vender NUNCA. Falla cerrado, así que no deja la cuenta corta, pero
        # desactivar el mandato en silencio desde un número de config no es un
        # desenlace que nadie vaya a diagnosticar en mitad de un incidente.
        limite = max(limite, paso)

        vivas = self._ventas_sin_confirmar(objetivo)
        transcurrido = 0.0
        while vivas and transcurrido < limite:
            self.ib.dormir(paso)
            transcurrido += paso
            if not self.ib.esta_conectado:
                break
            vivas = self._ventas_sin_confirmar(objetivo)

        if vivas:
            logger.warning(
                "IB no confirmó la cancelación de %s de %s en %.1f s: se cuentan VIVAS.",
                sorted(vivas),
                simbolo,
                transcurrido,
            )
        return sorted(vivas)

    def _ventas_sin_confirmar(self, objetivo: Set[int]) -> Set[int]:
        """Cuáles de ``objetivo`` no constan todavía en estado terminal.

        La duda se resuelve SIEMPRE hacia "sigue viva". Una orden que no
        aparece en ``IB.trades()``, un ``Trade`` sin ``orderStatus`` o un
        ``status`` vacío porque el dato aún no llegó NO son prueba de muerte, y
        tratarlos como tal autorizaría la venta a mercado con una pata capaz de
        llenarse.

        Args:
            objetivo: ``orderId`` de las órdenes a comprobar.

        Returns:
            El subconjunto del que no se puede afirmar que esté muerto.
        """
        sesion = self.ib.obtener_ordenes_de_la_sesion()
        if sesion is None:
            # Sin respuesta de IB no consta ninguna muerta: todas VIVAS.
            return set(objetivo)
        estados: Dict[int, str] = {}
        for trade in sesion:
            orden = getattr(trade, "order", None)
            order_id = int(getattr(orden, "orderId", 0) or 0)
            estado = getattr(trade, "orderStatus", None)
            estados[order_id] = str(getattr(estado, "status", "") or "")
        return {
            order_id
            for order_id in objetivo
            if estados.get(order_id, "") not in ESTADOS_TERMINALES
        }

    def _ventas_ejecutadas(self, objetivo: Set[int]) -> List[int]:
        """Cuáles de ``objetivo`` acabaron LLENAS en vez de canceladas.

        La carrera es real y es la del incidente: un ``/cerrar`` sobre una
        posición que ya cruzó su stop deja esa pata máximamente llenable
        durante toda la espera de confirmación, que dura entre ``paso`` y
        ``cancel_confirmation_timeout_seconds``. Si gana el mercado a la
        cancelación, la pata vende la posición entera.

        La duda se resuelve al revés que en :meth:`_ventas_sin_confirmar`, y a
        propósito: allí lo que no consta muerto cuenta VIVO; aquí cuenta
        ejecutado todo lo que haya vendido aunque sea una acción. Las dos reglas
        empujan hacia el mismo lado —no vender sin haberlo verificado—, porque
        esta lista solo sirve para EXPLICAR un aborto, nunca para autorizar una
        venta.

        **El estado no basta: hay que mirar `filled`.** IB reserva ``Filled``
        para el fill COMPLETO. Una pata que vende una parte y se cancela a
        continuación termina ``Cancelled`` con ``filled > 0``: vendió acciones
        de verdad, pero por el estado es indistinguible de la que se retiró sin
        tocar nada. Mirando solo el estado caía en ``canceladas`` y el aborto de
        `confirmar_cierre_manual` le decía al operador que el cambio venía "de
        fuera del bot" —a buscar una causa externa que no existe, mientras su
        propia protección era la que había vendido—.

        Args:
            objetivo: ``orderId`` de las órdenes a comprobar.

        Returns:
            El subconjunto que IB reporta ejecutado, entero o en parte,
            ordenado.
        """
        ejecutadas: List[int] = []
        # Sin respuesta de IB no consta ninguna ejecutada. Es seguro porque esta
        # lista solo EXPLICA un aborto: quien decide si se vende es
        # `_ventas_sin_confirmar`, que ante la misma falta de dato cuenta todo vivo.
        for trade in self.ib.obtener_ordenes_de_la_sesion() or []:
            orden = getattr(trade, "order", None)
            order_id = int(getattr(orden, "orderId", 0) or 0)
            if order_id not in objetivo:
                continue
            estado = getattr(trade, "orderStatus", None)
            if str(getattr(estado, "status", "") or "") == "Filled":
                ejecutadas.append(order_id)
                continue
            # `filled` puede llegar ausente o ilegible —el dato aún no vino, o
            # el doble/IB manda algo que no es número—. Se atrapa explícito y
            # se lee como "nada vendido": lo contrario metería en `ejecutadas`
            # patas de las que no consta ni una acción, y el aviso nombraría
            # como culpable a una orden que no hizo nada.
            try:
                llenadas = float(getattr(estado, "filled", 0) or 0)
            except (TypeError, ValueError):
                llenadas = 0.0
            if llenadas > 0:
                ejecutadas.append(order_id)
        return sorted(set(ejecutadas))

    # ----------------------------------------------------------- auxiliares
    def _esperar_fill(
        self,
        trade: Any,
        cantidad_objetivo: int,
        timeout_segundos: Optional[float] = None,
    ) -> ResultadoEspera:
        """Espera a que una orden se llene, y distingue POR QUÉ dejó de esperar.

        Devolver solo ``(cantidad, precio)`` no bastaba: el llamador no podía
        diferenciar dos situaciones con consecuencias opuestas.

        * **La orden sigue viva pero no se ha llenado.** No hay nada que
          corregir: es una orden límite que el mercado todavía no alcanzó.
          Reintentar no sirve de nada.
        * **IB la rechazó.** Margen insuficiente, instrumento halted,
          restricción de compliance. Hay un problema real que hay que contar
          para el circuit breaker y reportar al usuario.

        Antes ambos casos salían por la misma rama y se trataban como "no
        llenada", así que un rechazo por margen insuficiente no incrementaba
        nada — precisamente el caso que el circuit breaker existe para frenar.

        Args:
            trade: Objeto ``Trade`` de ib_insync.
            cantidad_objetivo: Acciones esperadas.
            timeout_segundos: Tiempo máximo de espera.

        Returns:
            El resultado de la espera, con el motivo de la salida.
        """
        timeout = timeout_segundos or float(
            self._config_broker.get("order_fill_timeout_seconds", 60)
        )
        paso = float(self._config_broker.get("order_fill_poll_seconds", 2))
        transcurrido = 0.0

        def _leer() -> tuple[int, float, str]:
            """Lee el estado actual de la orden de forma defensiva."""
            estado = getattr(trade, "orderStatus", None)
            if estado is None:
                return 0, 0.0, "desconocido"
            return (
                int(getattr(estado, "filled", 0) or 0),
                float(getattr(estado, "avgFillPrice", 0.0) or 0.0),
                str(getattr(estado, "status", "desconocido")),
            )

        while transcurrido < timeout:
            self.ib.dormir(paso)
            transcurrido += paso

            ejecutada, precio, estado_texto = _leer()

            if ejecutada >= cantidad_objetivo:
                return ResultadoEspera(ejecutada, precio, estado_texto, rechazada=False)

            if estado_texto in ESTADOS_DE_RECHAZO:
                # IB dio la orden por muerta. Si además hubo un fill parcial, esa
                # parte es capital real y se trata aparte: el rechazo aplica al
                # remanente, no a lo ya ejecutado.
                return ResultadoEspera(
                    cantidad_ejecutada=ejecutada,
                    precio_promedio=precio,
                    estado_final=estado_texto,
                    rechazada=(ejecutada == 0),
                    motivo_ib=self.ib.error_de_orden(getattr(trade.order, "orderId", None)),
                )

        ejecutada, precio, estado_texto = _leer()
        return ResultadoEspera(
            cantidad_ejecutada=ejecutada,
            precio_promedio=precio,
            estado_final=estado_texto,
            rechazada=False,
            expiro_espera=True,
        )

    @staticmethod
    def _estado_orden(trade: Any) -> str:
        """Devuelve el estado textual de una orden.

        Args:
            trade: Objeto ``Trade`` de ib_insync.

        Returns:
            El estado, o ``"desconocido"``.
        """
        estado = getattr(trade, "orderStatus", None)
        return str(getattr(estado, "status", "desconocido")) if estado else "desconocido"

    @classmethod
    def _orden_rechazada(cls, trade: Any) -> bool:
        """Indica si IB rechazó una orden.

        Args:
            trade: Objeto ``Trade`` de ib_insync.

        Returns:
            ``True`` si el estado indica rechazo o inactividad.
        """
        return cls._estado_orden(trade) in ("Cancelled", "ApiCancelled", "Inactive")

    def _cancelar_trade(self, trade: Any, motivo: str) -> None:
        """Cancela una orden individual, registrando el motivo.

        Args:
            trade: Objeto ``Trade`` de ib_insync.
            motivo: Por qué se cancela, para la bitácora.
        """
        try:
            self.ib.ib.cancelOrder(trade.order)
            logger.info(
                "Orden cancelada (%s): %s", motivo, getattr(trade.order, "orderId", "?")
            )
        except Exception as error:
            logger.error("No se pudo cancelar la orden (%s): %s", motivo, error)

    def _retirar_proteccion_incompleta(self, trade_stop: Any, trade_target: Any) -> None:
        """Cancela la parte que sí quedó viva de un par de protección fallido.

        Si el stop se colocó pero el target fue rechazado (o al revés), la orden
        superviviente queda sin su hermana de OCA. Se retira antes de reintentar
        para no acumular órdenes sueltas que luego se ejecutarían sin cancelar
        nada.

        Args:
            trade_stop: Trade de la orden de stop-loss.
            trade_target: Trade de la orden de profit target.
        """
        for trade in (trade_stop, trade_target):
            if trade is None or self._orden_rechazada(trade):
                continue
            try:
                self.ib.ib.cancelOrder(trade.order)
            except Exception as error:
                logger.error(
                    "No se pudo retirar la orden de protección incompleta %s: %s",
                    getattr(trade.order, "orderId", "?"),
                    error,
                )

    def _cancelar_ordenes_de_proteccion_huerfanas(self, bracket: Any) -> None:
        """Cancela las hijas de un bracket que quedaron mal dimensionadas.

        Args:
            bracket: Bracket original devuelto por ``ib.bracketOrder``.
        """
        for orden in (bracket.stopLoss, bracket.takeProfit):
            try:
                self.ib.ib.cancelOrder(orden)
            except Exception as error:
                logger.warning(
                    "No se pudo cancelar la orden hija %s: %s",
                    getattr(orden, "orderId", "?"),
                    error,
                )
