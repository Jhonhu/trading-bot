"""Conexión con Interactive Brokers vía ib-insync, con validación de cuenta.

Este módulo es la única puerta del sistema hacia IBGateway. Encapsula:

* la conexión al puerto **4001** (imagen Docker de IBGateway, no TWS),
* la **validación cruzada de cuenta**, que se ejecuta en DOS momentos
  distintos: al arrancar el proceso y en cada reconexión detectada,
* la consulta de posiciones, valores de cuenta, precios e histórico.

Sobre la validación de cuenta
-----------------------------
El escenario que previene es concreto y ha pasado en producción a mucha gente:
alguien cambia ``docker-compose.yml`` a la cuenta live pero se olvida de
actualizar el ``.env`` del bot (o al revés), y el bot empieza a mandar órdenes
calculadas para una cuenta sobre otra distinta.

El segundo momento —validar en cada reconexión— es el más importante en la
práctica. ``trading-bot.service`` corre semanas sin reiniciarse; el error humano
más probable es loguearse a la cuenta equivocada durante la reconexión manual
por VNC un domingo, sin que el proceso Python se haya reiniciado nunca.

Alcance: esta validación pertenece EXCLUSIVAMENTE a ``trading-bot.service``.
``health_check.py`` se mantiene deliberadamente simple y no sabe nada de
cuentas (solo docker + socket TCP).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from src.config import Config
from src.logger_config import get_logger
from src.timeutils import a_iso_utc, ahora_utc

logger = get_logger(__name__)

try:  # pragma: no cover - en tests se inyecta un doble de prueba
    from ib_insync import IB, Contract, Stock, Trade, util
except ImportError:  # pragma: no cover
    IB = None  # type: ignore[assignment]
    Contract = Any  # type: ignore[misc,assignment]
    Stock = None  # type: ignore[assignment]
    Trade = Any  # type: ignore[misc,assignment]
    util = None  # type: ignore[assignment]
    logger.warning(
        "ib_insync no está instalado. El módulo se puede importar para tests, "
        "pero no podrá conectarse a IBGateway."
    )


# El estado de halt llega como **tickType 49 recibido**, NO como un generic tick
# que se pueda solicitar.
#
# Verificado contra IBGateway: pedir "49" en el genericTickList hace que IB
# rechace la petición entera con
#
#   Error 321: Incorrect generic tick list of 49.
#   Legal ones for (STK) are: 100, 101, 105, 106, 165, 221/220, 225, 232/221,
#   233, 236, 258/47, 292, 293, 294, 295, 318, 375, 411, 456/59, 460, 577,
#   586, 587, 588, 595, 614, 619, 623
#
# y a continuación mate la suscripción con "Can't find EId". Consecuencia real
# en producción: `consultar_mercado` dejaba de obtener precio. Es decir, pedirlo
# no solo no aportaba el dato de halt: degradaba el resto.
#
# OJO con una creencia falsa que costó tiempo: sin precio el ciclo de análisis
# **no** se aborta. Los indicadores técnicos se calculan con datos HISTÓRICOS,
# que llegan por otra vía, así que el ciclo termina y produce recomendación con
# el cierre anterior como referencia. Quien impide ejecutar con ese precio es
# `_bloqueo_por_precio_no_fiable` en el ejecutor, no este módulo.
#
# Se solicita la suscripción estándar (lista vacía) y se lee `ticker.halted` si
# IB lo envía. Ver docs/ROADMAP.md para la limitación que esto implica.
GENERIC_TICKS_MERCADO = ""


# Códigos de CONECTIVIDAD de IB, con el nivel de registro que les corresponde.
#
# Estos códigos llegan por el mismo canal que los errores reales, pero no son
# fallos del bot: Interactive Brokers reinicia sus servidores todas las noches
# y avisa por aquí. Medido sobre el log de producción, esto suponía entre 4 y 8
# líneas de ERROR al día que no requerían ninguna acción — incluido el 1102,
# que literalmente significa "conectividad RESTAURADA" y se registraba como
# error. Si el canal de ERROR se llena de sucesos normales, deja de servir para
# detectar los que no lo son.
#
# Solo cambia el nivel: todos se siguen guardando en ``ultimos_errores``.
NIVEL_POR_CODIGO_DE_CONECTIVIDAD: Dict[int, int] = {
    # Conectividad entre IBKR e IBGateway.
    1100: logging.WARNING,  # perdida
    1101: logging.WARNING,  # restaurada, SUSCRIPCIONES DE DATOS PERDIDAS
    1102: logging.INFO,     # restaurada, suscripciones intactas
    2110: logging.WARNING,  # conexión IBGateway<->servidor rota
    # Granjas de datos caídas. Sus contrapartes "OK" (2104/2106/2158) ya se
    # descartan como informativas.
    2103: logging.WARNING,  # datos de mercado
    2105: logging.WARNING,  # datos históricos
    2157: logging.WARNING,  # datos de seguridad
}
# Nota sobre el 1101: perder las suscripciones no deja al bot ciego, porque
# `consultar_mercado` pide `reqMktData` de nuevo en cada consulta en lugar de
# mantener una suscripción viva. Por eso es un aviso y no un error.


# Tipos de dato de mercado de IB (`reqMarketDataType`).
#
# Por qué hay que pedirlo explícitamente: una cuenta SIN suscripción de tiempo
# real no recibe **ningún** precio si no se pide otro tipo. IB responde
#
#   Error 10089: Requested market data requires additional subscription for API.
#                ... Delayed market data is available.
#
# es decir, ofrece el dato diferido pero **no lo entrega solo**. Medido en
# producción: el ciclo de pre-market del lunes corrió entero sin un solo precio
# por esta causa, y `ticker.halted` salía `nan` no porque IB no mande el tick 49
# sino porque no había ningún dato de mercado que lo transportara.
TIPO_DATO_EN_VIVO = 1
TIPO_DATO_CONGELADO = 2
TIPO_DATO_DIFERIDO = 3
TIPO_DATO_DIFERIDO_CONGELADO = 4

NOMBRE_TIPO_DATO: Dict[int, str] = {
    TIPO_DATO_EN_VIVO: "en vivo",
    TIPO_DATO_CONGELADO: "congelado",
    TIPO_DATO_DIFERIDO: "diferido (~15 min de retraso)",
    TIPO_DATO_DIFERIDO_CONGELADO: "diferido y congelado",
}


@dataclass
class EstadoMercado:
    """Precio y estado de negociación de un símbolo en un instante.

    Sobre los valores de ``halted_crudo`` (tick 49 de IB):

    * ``0``    → negociándose con normalidad
    * ``1``    → halted
    * ``2``    → halted por volatilidad
    * ``-1``   → IB indica que el dato no está disponible
    * ``nan``  → el tick nunca llegó

    Los dos últimos se tratan como **desconocido**, y desconocido **no bloquea**.
    Bloquear ante la ausencia del dato sería un kill switch permanente: el tick
    49 falta con frecuencia en datos retrasados y en cuentas paper, así que el
    bot dejaría de operar del todo por un problema de suscripción de datos.

    Attributes:
        simbolo: Ticker.
        precio: Último precio fiable, o ``None`` si no llegó ninguno.
        halted_crudo: Valor del tick 49 tal como lo entregó IB.
        error: Descripción del fallo, si la consulta no se pudo completar.
    """

    simbolo: str
    precio: Optional[float] = None
    halted_crudo: float = float("nan")
    error: str = ""
    tipo_dato: int = 0  # 0 = IB no lo informó

    @property
    def dato_en_vivo(self) -> bool:
        """``True`` solo si IB confirmó que el dato es de tiempo real.

        Un tipo desconocido (``0``) **no** cuenta como en vivo, y la asimetría
        es deliberada: de este valor depende que se pueda fijar el precio límite
        de una orden con dinero, así que la pregunta es "¿consta que es en
        vivo?" y no "¿consta que no lo es?". ``Ticker`` de ib_insync nace con
        ``marketDataType = 1``, de modo que en un flujo real el ``0`` solo
        aparece si el objeto no es un ticker de verdad.
        """
        return self.tipo_dato == TIPO_DATO_EN_VIVO

    @property
    def descripcion_tipo_dato(self) -> str:
        """Texto legible del tipo de dato recibido."""
        return NOMBRE_TIPO_DATO.get(self.tipo_dato, "tipo desconocido")

    @property
    def halted_conocido(self) -> bool:
        """``True`` si IB entregó un estado de halt interpretable."""
        return self.halted_crudo == self.halted_crudo and self.halted_crudo >= 0

    @property
    def esta_halted(self) -> bool:
        """``True`` solo si IB confirma que el instrumento está halted."""
        return self.halted_conocido and self.halted_crudo >= 1

    @property
    def motivo_halt(self) -> str:
        """Descripción legible del estado de halt."""
        if not self.halted_conocido:
            return "estado de halt no disponible"
        if self.halted_crudo >= 2:
            return "instrumento halted por volatilidad"
        if self.halted_crudo >= 1:
            return "instrumento halted"
        return "negociándose con normalidad"

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el estado para la bitácora.

        Returns:
            Diccionario con el detalle del estado de mercado.
        """
        return {
            "simbolo": self.simbolo,
            "precio": round(self.precio, 2) if self.precio else None,
            "halted_crudo": None if self.halted_crudo != self.halted_crudo else self.halted_crudo,
            "halted_conocido": self.halted_conocido,
            "esta_halted": self.esta_halted,
            "motivo": self.motivo_halt,
            "tipo_dato": self.tipo_dato,
            "tipo_dato_nombre": self.descripcion_tipo_dato,
            "dato_en_vivo": self.dato_en_vivo,
            "error": self.error,
        }


class MomentoValidacion(str, Enum):
    """En qué momento se está validando la cuenta.

    La distinción importa porque la reacción ante una discrepancia es distinta:
    al arrancar el bot se rehúsa a iniciar; en una reconexión se auto-pausa,
    porque matar el proceso en medio de una operación continua sería peor.
    """

    ARRANQUE = "arranque"
    RECONEXION = "reconexion"


@dataclass
class ResultadoValidacionCuenta:
    """Resultado de comparar la cuenta conectada contra la esperada.

    Attributes:
        coincide: ``True`` si la cuenta conectada es la esperada.
        cuenta_esperada: Número de cuenta según ``TRADING_MODE`` y ``.env``.
        cuenta_conectada: Número de cuenta que reporta IBGateway.
        momento: Si la validación fue al arrancar o al reconectar.
        trading_mode: Modo activo cuando se hizo la validación.
        mensaje: Explicación legible del resultado.
        verificado_utc: Cuándo se hizo la comprobación.
    """

    coincide: bool
    cuenta_esperada: str
    cuenta_conectada: str
    momento: str
    trading_mode: str
    mensaje: str
    verificado_utc: str = field(default_factory=lambda: a_iso_utc(ahora_utc()))

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el resultado con las cuentas enmascaradas.

        Returns:
            Diccionario apto para guardar en ``trading_state.json`` o para
            incluir en un mensaje de Telegram, sin exponer números completos.
        """
        return {
            "cuenta_esperada": enmascarar_cuenta(self.cuenta_esperada),
            "cuenta_conectada": enmascarar_cuenta(self.cuenta_conectada),
            "momento": self.momento,
            "trading_mode": self.trading_mode,
            "verificado_utc": self.verificado_utc,
        }


@dataclass
class PosicionIB:
    """Una posición abierta según Interactive Brokers.

    Attributes:
        simbolo: Ticker.
        cantidad: Acciones. Positivo = largo, negativo = corto.
        precio_promedio: Costo promedio de entrada.
        cuenta: Cuenta a la que pertenece la posición.
    """

    simbolo: str
    cantidad: int
    precio_promedio: float
    cuenta: str

    @property
    def es_larga(self) -> bool:
        """``True`` si la posición es larga (comprada)."""
        return self.cantidad > 0

    @property
    def valor_coste(self) -> float:
        """Capital comprometido al precio de entrada."""
        return abs(self.cantidad) * self.precio_promedio


@dataclass
class ResumenCuenta:
    """Cifras clave de la cuenta, necesarias para el cálculo de riesgo.

    Attributes:
        cuenta: Número de cuenta.
        patrimonio_liquido: ``NetLiquidation``. Base de todos los porcentajes
            de riesgo.
        efectivo_disponible: ``AvailableFunds``.
        poder_compra: ``BuyingPower``.
        pnl_no_realizado: ``UnrealizedPnL``.
        pnl_realizado_dia: ``RealizedPnL`` del día.
        day_trades_restantes: ``DayTradesRemaining`` reportado por IB. Vale
            ``-1`` cuando IB indica "sin límite" (cuentas sobre $25,000).
        moneda: Divisa base de la cuenta.
    """

    cuenta: str
    patrimonio_liquido: float
    efectivo_disponible: float
    poder_compra: float
    pnl_no_realizado: float
    pnl_realizado_dia: float
    day_trades_restantes: int
    moneda: str = "USD"


def enmascarar_cuenta(numero: str) -> str:
    """Enmascara un número de cuenta para poder loguearlo sin exponerlo.

    Args:
        numero: Número de cuenta completo.

    Returns:
        Versión enmascarada, por ejemplo ``"DU***567"``. Si la cadena está
        vacía, devuelve ``"(vacía)"``.
    """
    limpio = (numero or "").strip()
    if not limpio:
        return "(vacía)"
    if len(limpio) <= 4:
        return "*" * len(limpio)
    return f"{limpio[:2]}***{limpio[-3:]}"


class IBIntegration:
    """Cliente de Interactive Brokers con validación de cuenta integrada.

    Attributes:
        config: Configuración global del bot.
        ib: Instancia de ``ib_insync.IB``.
        cuenta_conectada: Último número de cuenta detectado en IBGateway.
        ultima_validacion: Resultado de la última validación de cuenta.
    """

    def __init__(self, config: Config, ib_cliente: Optional[Any] = None) -> None:
        """Inicializa el cliente.

        Args:
            config: Configuración global.
            ib_cliente: Instancia de ``IB`` ya creada. Solo se pasa en tests,
                para inyectar un doble de prueba.
        """
        self.config = config
        self.ib = ib_cliente if ib_cliente is not None else (IB() if IB else None)
        self.cuenta_conectada: str = ""
        self.ultima_validacion: Optional[ResultadoValidacionCuenta] = None

        # Bandera interna: se pone en True al detectar que la conexión se cayó,
        # para saber que la siguiente conexión exitosa es una RECONEXIÓN y hay
        # que revalidar la cuenta.
        self._hubo_desconexion: bool = False
        self._callbacks_discrepancia: List[Callable[[ResultadoValidacionCuenta], None]] = []
        self._callbacks_reconexion: List[Callable[[], None]] = []
        self._eventos_registrados: bool = False

        # Últimos errores de IB, indexados por el identificador de la petición
        # (que para una orden es su orderId).
        #
        # Existen porque IB comunica los rechazos de negocio —margen
        # insuficiente, instrumento halted, restricción de compliance— de forma
        # ASÍNCRONA por errorEvent, no lanzando una excepción en placeOrder. Sin
        # guardarlos, el ejecutor solo vería que la orden quedó en 'Cancelled' y
        # no podría decirle al usuario POR QUÉ, que es justo el dato que
        # necesita para actuar.
        self.errores_por_orden: Dict[int, tuple[int, str]] = {}
        self.ultimos_errores: List[Dict[str, Any]] = []

        # Los eventos se suscriben ya en el constructor, no al conectar. Si se
        # esperara a conectar(), habría una ventana en la que los errores de IB
        # no se estarían observando — y el primero que llega suele ser el que
        # explica por qué la conexión no se completó.
        self._registrar_eventos()

    # ------------------------------------------------------------- conexión
    @property
    def esta_conectado(self) -> bool:
        """``True`` si hay una conexión viva con IBGateway."""
        if self.ib is None:
            return False
        try:
            return bool(self.ib.isConnected())
        except Exception:  # pragma: no cover - ib_insync puede lanzar en estados raros
            return False

    def registrar_callback_discrepancia(
        self, callback: Callable[[ResultadoValidacionCuenta], None]
    ) -> None:
        """Registra una función a llamar cuando se detecte discrepancia de cuenta.

        Args:
            callback: Recibe el :class:`ResultadoValidacionCuenta` fallido.
                Normalmente lo usa ``TradeController`` para entrar en
                ``pausado_por_discrepancia_cuenta``.
        """
        self._callbacks_discrepancia.append(callback)

    def registrar_callback_reconexion(self, callback: Callable[[], None]) -> None:
        """Registra una función a llamar tras una reconexión validada con éxito.

        Args:
            callback: Función sin argumentos.
        """
        self._callbacks_reconexion.append(callback)

    def _registrar_eventos(self) -> None:
        """Suscribe los manejadores de eventos de ib_insync una sola vez."""
        if self._eventos_registrados or self.ib is None:
            return
        try:
            self.ib.disconnectedEvent += self._al_desconectar
            self.ib.errorEvent += self._al_error
            self._eventos_registrados = True
        except AttributeError:  # pragma: no cover - dobles de prueba sin eventos
            logger.debug("El cliente IB inyectado no expone eventos; se omite la suscripción.")

    def _al_desconectar(self) -> None:
        """Manejador del evento de desconexión de ib_insync."""
        self._hubo_desconexion = True
        logger.warning(
            "IBGateway se desconectó. La próxima conexión exitosa se tratará como "
            "RECONEXIÓN y disparará una nueva validación de cuenta."
        )

    def _al_error(self, req_id: int, codigo: int, mensaje: str, contrato: Any = None) -> None:
        """Manejador del evento de error de ib_insync.

        El nivel de registro se elige según el código: los avisos de
        conectividad no son fallos del bot y no deben ensuciar el canal de
        ERROR (ver :data:`NIVEL_POR_CODIGO_DE_CONECTIVIDAD`). Todos se guardan
        igual en ``ultimos_errores``, así que la trazabilidad no se pierde.

        Args:
            req_id: Identificador de la petición que falló.
            codigo: Código de error de IB.
            mensaje: Descripción del error.
            contrato: Contrato asociado, si aplica.
        """
        # Códigos informativos habituales de IB que no son errores reales.
        #
        # 10167 ("Requested market data is not subscribed. Displaying delayed
        # market data") merece una nota: no es un fallo, es la CONFIRMACIÓN de
        # que el respaldo funcionó — IB dice que está sirviendo el dato
        # diferido. Llega en cada `reqMktData`, así que con una posición
        # abierta se convierte en un aviso por minuto: 1829 líneas de ERROR en
        # 26 horas, medidas en producción. Además, dejarlo pasar por
        # `ultimos_errores` habría vaciado de ahí los errores de verdad, que
        # solo guarda los 50 últimos.
        #
        # Que el dato sea diferido no se pierde: viaja en `EstadoMercado.
        # tipo_dato` y queda escrito en la bitácora de cada operación.
        informativos = {2104, 2106, 2107, 2108, 2119, 2158, 10167}
        if codigo in informativos:
            logger.debug("IB info %s: %s", codigo, mensaje)
            return

        nivel = NIVEL_POR_CODIGO_DE_CONECTIVIDAD.get(int(codigo), logging.ERROR)
        etiqueta = "error" if nivel >= logging.ERROR else "aviso"
        logger.log(nivel, "IB %s %s (reqId=%s): %s", etiqueta, codigo, req_id, mensaje)

        # Se guarda para que el ejecutor pueda explicar un rechazo. Los rechazos
        # de negocio llegan por aquí, no como excepción de placeOrder.
        if req_id and req_id > 0:
            self.errores_por_orden[int(req_id)] = (int(codigo), str(mensaje))

        self.ultimos_errores.append(
            {
                "req_id": req_id,
                "codigo": codigo,
                "mensaje": str(mensaje),
                "momento_utc": a_iso_utc(ahora_utc()),
            }
        )
        # Se conservan los últimos 50: suficiente para diagnosticar un incidente
        # sin que la lista crezca sin control en un proceso de semanas.
        if len(self.ultimos_errores) > 50:
            del self.ultimos_errores[:-50]

    def error_de_orden(self, order_id: Optional[int]) -> Optional[str]:
        """Devuelve el último error que IB reportó para una orden concreta.

        Args:
            order_id: ``orderId`` de la orden. Puede ser ``None``.

        Returns:
            Texto ``"código - mensaje"``, o ``None`` si IB no reportó nada para
            esa orden.
        """
        if order_id is None:
            return None
        entrada = self.errores_por_orden.get(int(order_id))
        if entrada is None:
            return None
        codigo, mensaje = entrada
        return f"IB {codigo} - {mensaje}"

    def olvidar_error_de_orden(self, order_id: Optional[int]) -> None:
        """Descarta el error guardado de una orden ya resuelta.

        Args:
            order_id: ``orderId`` de la orden.
        """
        if order_id is not None:
            self.errores_por_orden.pop(int(order_id), None)

    def conectar(self, es_reconexion: Optional[bool] = None) -> ResultadoValidacionCuenta:
        """Conecta con IBGateway y valida la cuenta.

        Args:
            es_reconexion: Fuerza el momento de validación. Si es ``None``, se
                deduce de si hubo una desconexión previa.

        Returns:
            El resultado de la validación de cuenta.

        Raises:
            ConnectionError: Si no se logra establecer la conexión TCP con
                IBGateway.
            RuntimeError: Si ib_insync no está instalado.
        """
        if self.ib is None:
            raise RuntimeError(
                "ib_insync no está disponible. Instala las dependencias con "
                "'pip install -r requirements.txt'."
            )

        self._registrar_eventos()

        reconexion = self._hubo_desconexion if es_reconexion is None else es_reconexion
        momento = MomentoValidacion.RECONEXION if reconexion else MomentoValidacion.ARRANQUE

        broker_cfg = self.config.interactive_brokers
        host = str(broker_cfg["host"])
        puerto = int(broker_cfg["port"])
        client_id = int(broker_cfg.get("client_id", 1))
        timeout = int(broker_cfg.get("connect_timeout_seconds", 20))

        if not self.esta_conectado:
            logger.info(
                "Conectando a IBGateway en %s:%s (clientId=%s, modo=%s)...",
                host,
                puerto,
                client_id,
                self.config.trading_mode,
            )
            try:
                self.ib.connect(host, puerto, clientId=client_id, timeout=timeout)
            except Exception as error:  # ib_insync lanza tipos variados
                # ib_insync lanza TimeoutError con mensaje vacío cuando el
                # socket TCP abre pero el handshake de API nunca completa. Sin
                # el nombre del tipo, el aviso queda como "Detalle: " y no dice
                # nada.
                detalle = str(error).strip() or type(error).__name__
                raise ConnectionError(
                    f"No se pudo establecer la sesión de API con IBGateway en "
                    f"{host}:{puerto}. Detalle: {detalle}.\n\n"
                    f"Dos causas posibles y MUY distintas:\n"
                    f"1. IBGateway no corre o no tiene sesión iniciada. Revisa que el "
                    f"container '{self.config.docker_container_name}' esté 'Up' y que "
                    f"la sesión esté logueada (VNC puerto 5900).\n"
                    f"2. IBGateway está bien, pero perdió el enlace con IBKR (reinicio "
                    f"nocturno o de fin de semana de Interactive Brokers). Ahí el socket "
                    f"abre y el handshake caduca. Se resuelve solo cuando IBKR vuelve; "
                    f"no hay nada que tocar. Se reconoce por los avisos 1100/2103/2110 "
                    f"en el log."
                ) from error

        logger.info("Conexión con IBGateway establecida.")
        self._solicitar_tipo_de_dato_de_mercado()
        resultado = self.validar_cuenta(momento)

        if resultado.coincide:
            self._hubo_desconexion = False
            if momento is MomentoValidacion.RECONEXION:
                for callback in self._callbacks_reconexion:
                    callback()

        return resultado

    def asegurar_conexion(self) -> Optional[ResultadoValidacionCuenta]:
        """Verifica la conexión y reconecta si hace falta.

        Pensado para llamarse en cada iteración del bucle principal. Es barato
        cuando todo está bien (una sola comprobación booleana).

        Returns:
            El resultado de la validación si hubo que reconectar, o ``None`` si
            la conexión ya estaba viva.
        """
        if self.esta_conectado and not self._hubo_desconexion:
            return None

        try:
            return self.conectar()
        except ConnectionError as error:
            logger.error("Reintento de conexión fallido: %s", error)
            return None

    def _con_limite_de_tiempo(
        self,
        metodo: str,
        segundos: float,
        descripcion: str,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """Llama a un método de ib_insync que espera respuesta de IB, con límite.

        Por qué existe
        --------------
        Los métodos síncronos de ``ib_insync`` que esperan una respuesta del
        servidor **no tienen timeout**: internamente corren el bucle de eventos
        hasta que el futuro se resuelve. Si IB nunca contesta —socket medio
        muerto, servidor en mantenimiento— el hilo principal se queda ahí para
        siempre.

        Eso pasó el 21/08/2026: el bucle principal se bloqueó **11 horas** con
        una posición abierta. La pista quedó en los identificadores de petición
        del log, que saltaron de 1360 a 1362: el 1361 se consumió en una
        petición que nunca obtuvo respuesta.

        Cómo funciona
        -------------
        Se usa la variante ``…Async`` del método envuelta en
        ``asyncio.wait_for``. Si esa variante no existe —dobles de prueba, o
        ``ib_insync`` ausente— se cae al método síncrono de siempre, para no
        obligar a cada doble a implementar la API asíncrona completa.

        Args:
            metodo: Nombre del método síncrono, por ejemplo ``"qualifyContracts"``.
            segundos: Límite de espera.
            descripcion: Texto para el mensaje de error, en infinitivo.
            *args: Argumentos posicionales del método.
            **kwargs: Argumentos con nombre del método.

        Returns:
            Lo que devuelva el método.

        Raises:
            TimeoutError: Si IB no responde dentro del límite.
        """
        sincrono = getattr(self.ib, metodo, None)
        asincrono = getattr(self.ib, f"{metodo}Async", None)

        if asincrono is None or util is None:
            # Sin variante asíncrona no hay forma de acotar la espera. Se avisa
            # en depuración y no en warning: es el camino normal en las pruebas.
            logger.debug("Sin variante asíncrona de %s; se llama sin límite de tiempo.", metodo)
            return sincrono(*args, **kwargs)

        try:
            return util.run(asyncio.wait_for(asincrono(*args, **kwargs), timeout=segundos))
        except asyncio.TimeoutError as error:
            raise TimeoutError(
                f"IB no respondió a {descripcion} en {segundos:.0f}s. La petición se "
                f"canceló para no dejar el bucle principal bloqueado."
            ) from error

    @property
    def _timeout_peticion(self) -> float:
        """Segundos de espera para una petición normal a IB."""
        return float(self.config.interactive_brokers.get("request_timeout_seconds", 30))

    @property
    def _timeout_historico(self) -> float:
        """Segundos de espera para una descarga de histórico."""
        return float(self.config.interactive_brokers.get("historical_data_timeout_seconds", 60))

    def ventas_ejecutadas(self, simbolo: str) -> List[Dict[str, Any]]:
        """Devuelve las ventas ya ejecutadas de un símbolo en esta sesión.

        Sirve para averiguar a qué precio salió una posición que cerró IB por
        su cuenta al saltar el stop o el target. Lee de ``fills()``, que es la
        caché del wrapper y **no bloquea**.

        Limitación conocida y deliberada: ``fills()`` cubre la sesión de API
        actual. Si el bot se reinició después del cierre, aquí no habrá nada y
        el cierre se registrará con precio desconocido en lugar de inventado.

        Args:
            simbolo: Ticker.

        Returns:
            Lista de ``{cantidad, precio, order_id, momento}``, de la más
            antigua a la más reciente.
        """
        if self.ib is None:
            return []

        try:
            fills = list(self.ib.fills())
        except Exception as error:  # pragma: no cover - defensivo
            logger.error("No se pudieron leer las ejecuciones de %s: %s", simbolo, error)
            return []

        ventas: List[Dict[str, Any]] = []
        for fill in fills:
            contrato = getattr(fill, "contract", None)
            ejecucion = getattr(fill, "execution", None)
            if contrato is None or ejecucion is None:
                continue
            if getattr(contrato, "symbol", "") != simbolo:
                continue
            if str(getattr(ejecucion, "side", "")).upper() not in ("SLD", "SELL"):
                continue

            ventas.append(
                {
                    "cantidad": float(getattr(ejecucion, "shares", 0) or 0),
                    "precio": float(getattr(ejecucion, "price", 0) or 0),
                    "order_id": int(getattr(ejecucion, "orderId", 0) or 0),
                    "momento": getattr(ejecucion, "time", None),
                }
            )

        return ventas

    def _solicitar_tipo_de_dato_de_mercado(self) -> None:
        """Pide a IB el tipo de dato de mercado configurado.

        Se llama en cada conexión porque el ajuste vive en la sesión de API, no
        en la cuenta: una reconexión vuelve al valor por omisión (en vivo) y,
        sin suscripción de pago, eso significa quedarse sin precio otra vez.

        No lanza si falla: quedarse con el tipo por omisión degrada la calidad
        del dato, pero abortar la conexión por esto dejaría al bot sin poder
        vigilar las posiciones abiertas, que es mucho peor.
        """
        tipo = int(self.config.interactive_brokers.get("market_data_type", TIPO_DATO_DIFERIDO))
        if self.ib is None:
            return

        try:
            self.ib.reqMarketDataType(tipo)
        except Exception as error:  # pragma: no cover - dobles sin el método
            logger.warning(
                "No se pudo fijar el tipo de dato de mercado a %s (%s): %s",
                tipo,
                NOMBRE_TIPO_DATO.get(tipo, "desconocido"),
                error,
            )
            return

        logger.info(
            "Tipo de dato de mercado solicitado: %s (%s).",
            tipo,
            NOMBRE_TIPO_DATO.get(tipo, "desconocido"),
        )

    def _desregistrar_eventos(self) -> None:
        """Da de baja los manejadores antes de soltar la conexión.

        ``eventkit`` guarda una referencia **débil** a la instancia dueña del
        método. Si el objeto se está destruyendo cuando el evento se emite, el
        weakref ya está muerto y eventkit invoca la función suelta, sin
        ``self``::

            TypeError: IBIntegration._al_desconectar() missing 1 required
            positional argument: 'self'

        Aparecía con traceback en cada apagado del bot. Dando de baja los
        manejadores antes de cerrar, el evento no llega a emitirse contra un
        objeto a medio destruir.
        """
        if not self._eventos_registrados or self.ib is None:
            return

        try:
            self.ib.disconnectedEvent -= self._al_desconectar
            self.ib.errorEvent -= self._al_error
        except (AttributeError, ValueError):  # pragma: no cover - dobles sin eventos
            logger.debug("No se pudieron dar de baja los manejadores de eventos.")
        finally:
            # La bandera se limpia pase lo que pase: `conectar` los vuelve a
            # suscribir, y dejarla en True dejaría al bot sin manejadores tras
            # una reconexión.
            self._eventos_registrados = False

    def desconectar(self) -> None:
        """Cierra la conexión con IBGateway de forma ordenada."""
        self._desregistrar_eventos()

        if self.ib is not None and self.esta_conectado:
            logger.info("Cerrando conexión con IBGateway.")
            self.ib.disconnect()

        # Se marca a mano porque el manejador de desconexión ya está dado de
        # baja y no va a marcarlo él. Una reconexión posterior tiene que
        # seguir tratándose como RECONEXIÓN y revalidar la cuenta.
        self._hubo_desconexion = True

    # ---------------------------------------------------- validación cuenta
    def obtener_cuentas_gestionadas(self) -> List[str]:
        """Devuelve las cuentas que reporta IBGateway para la sesión actual.

        Returns:
            Lista de números de cuenta. Normalmente tiene un solo elemento.
        """
        if self.ib is None:
            return []
        try:
            cuentas = list(self.ib.managedAccounts() or [])
        except Exception as error:  # pragma: no cover - defensivo
            logger.error("No se pudieron obtener las cuentas gestionadas: %s", error)
            return []
        return [str(cuenta).strip() for cuenta in cuentas if str(cuenta).strip()]

    def validar_cuenta(self, momento: MomentoValidacion) -> ResultadoValidacionCuenta:
        """Compara la cuenta realmente conectada contra la esperada.

        Args:
            momento: Si la validación es de arranque o de reconexión.

        Returns:
            Resultado de la validación. El llamador decide qué hacer con él:
            ``main.py`` aborta el arranque, ``TradeController`` auto-pausa.
        """
        esperada = self.config.expected_account_number
        cuentas = self.obtener_cuentas_gestionadas()
        conectada = cuentas[0] if cuentas else ""
        self.cuenta_conectada = conectada

        if not conectada:
            resultado = ResultadoValidacionCuenta(
                coincide=False,
                cuenta_esperada=esperada,
                cuenta_conectada="",
                momento=momento.value,
                trading_mode=self.config.trading_mode,
                mensaje=(
                    "IBGateway no reportó ninguna cuenta gestionada. Lo más probable es "
                    "que la sesión no esté logueada: entra por VNC (puerto 5900) y "
                    "completa el login con 2FA."
                ),
            )
        elif len(cuentas) > 1:
            # Varias cuentas en la misma sesión: la validación deja de ser
            # inequívoca, así que se trata como discrepancia por precaución.
            coincide = esperada in cuentas
            resultado = ResultadoValidacionCuenta(
                coincide=False,
                cuenta_esperada=esperada,
                cuenta_conectada=", ".join(enmascarar_cuenta(c) for c in cuentas),
                momento=momento.value,
                trading_mode=self.config.trading_mode,
                mensaje=(
                    f"IBGateway reporta {len(cuentas)} cuentas en la misma sesión. "
                    f"La cuenta esperada {'SÍ' if coincide else 'NO'} está entre ellas, pero "
                    f"con varias cuentas no se puede garantizar sobre cuál se ejecutarían "
                    f"las órdenes. Se trata como discrepancia por precaución."
                ),
            )
        elif conectada == esperada:
            resultado = ResultadoValidacionCuenta(
                coincide=True,
                cuenta_esperada=esperada,
                cuenta_conectada=conectada,
                momento=momento.value,
                trading_mode=self.config.trading_mode,
                mensaje=(
                    f"Cuenta validada correctamente en modo '{self.config.trading_mode}' "
                    f"({enmascarar_cuenta(conectada)})."
                ),
            )
        else:
            resultado = ResultadoValidacionCuenta(
                coincide=False,
                cuenta_esperada=esperada,
                cuenta_conectada=conectada,
                momento=momento.value,
                trading_mode=self.config.trading_mode,
                mensaje=(
                    f"DISCREPANCIA DE CUENTA en {momento.value}: se esperaba "
                    f"{enmascarar_cuenta(esperada)} (TRADING_MODE="
                    f"{self.config.trading_mode}) pero IBGateway está conectado a "
                    f"{enmascarar_cuenta(conectada)}. Probable causa: docker-compose.yml "
                    f"y .env apuntan a cuentas distintas, o se hizo login manual en la "
                    f"cuenta equivocada durante la reconexión por VNC."
                ),
            )

        self.ultima_validacion = resultado

        if resultado.coincide:
            logger.info(resultado.mensaje)
        else:
            logger.critical(resultado.mensaje)
            for callback in self._callbacks_discrepancia:
                callback(resultado)

        return resultado

    # --------------------------------------------------------------- cuenta
    def obtener_resumen_cuenta(self) -> Optional[ResumenCuenta]:
        """Consulta las cifras clave de la cuenta conectada.

        Returns:
            El resumen, o ``None`` si no hay conexión o IB no respondió.
        """
        if not self.esta_conectado:
            logger.warning("Se pidió el resumen de cuenta sin conexión activa.")
            return None

        try:
            valores = self.ib.accountValues(account=self.cuenta_conectada or "")
        except Exception as error:
            logger.error("No se pudieron obtener los valores de cuenta: %s", error)
            return None

        def _valor(clave: str, por_defecto: float = 0.0) -> float:
            """Extrae un valor numérico de la respuesta de IB."""
            for entrada in valores:
                if entrada.tag == clave and entrada.currency in ("USD", "", "BASE"):
                    try:
                        return float(entrada.value)
                    except (TypeError, ValueError):
                        return por_defecto
            return por_defecto

        def _entero(clave: str, por_defecto: int = -1) -> int:
            """Extrae un valor entero de la respuesta de IB."""
            for entrada in valores:
                if entrada.tag == clave:
                    try:
                        return int(float(entrada.value))
                    except (TypeError, ValueError):
                        return por_defecto
            return por_defecto

        patrimonio = _valor("NetLiquidation")
        if patrimonio <= 0:
            logger.error(
                "IB reportó NetLiquidation=%s. Sin patrimonio líquido válido no se puede "
                "calcular el tamaño de posición, así que no se operará.",
                patrimonio,
            )
            return None

        return ResumenCuenta(
            cuenta=self.cuenta_conectada,
            patrimonio_liquido=patrimonio,
            efectivo_disponible=_valor("AvailableFunds"),
            poder_compra=_valor("BuyingPower"),
            pnl_no_realizado=_valor("UnrealizedPnL"),
            pnl_realizado_dia=_valor("RealizedPnL"),
            day_trades_restantes=_entero("DayTradesRemaining", -1),
        )

    # ------------------------------------------------------------ posiciones
    def obtener_posiciones(self) -> Optional[Dict[str, PosicionIB]]:
        """Consulta las posiciones abiertas en IB.

        IMPORTANTE: el llamador debe verificar ANTES que el bot no esté en
        estado ``pausado_por_discrepancia_cuenta``. En ese estado los datos
        vendrían de la cuenta equivocada, y actuar sobre ellos sería peor que
        no tener datos. Esa verificación vive en ``PositionManager``, no aquí,
        para que este módulo siga siendo una capa de transporte pura.

        **Devuelve ``None`` cuando no se pudo preguntar, nunca ``{}``.** Hasta
        el 13/10/2026 los dos casos devolvían un diccionario vacío, que afirma
        "observé cero posiciones" — y esa afirmación es justo la que no se puede
        hacer sin respuesta de IB. La ambigüedad ya produjo un falso cierre en
        producción (NVDA, 21/08/2026, durante el reinicio diario de la pasarela)
        y se tapó con guardas de ``esta_conectado`` en los dos caminos críticos.
        Quedaba un hueco que esas guardas no cubren: la rama de excepción se
        toma **con la sesión viva**, así que el llamador veía ``{}`` sin que
        nada en el estado de conexión lo delatara.

        Returns:
            Diccionario ``{simbolo: PosicionIB}`` con las posiciones distintas
            de cero, o ``None`` si no hay sesión o IB no contestó. Un
            diccionario **vacío** ahora significa de verdad "IB contestó: no
            hay ninguna".
        """
        if not self.esta_conectado:
            logger.warning("Se pidieron posiciones sin conexión activa.")
            return None

        try:
            posiciones = self.ib.positions(account=self.cuenta_conectada or "")
        except Exception as error:
            logger.error("No se pudieron obtener las posiciones: %s", error)
            return None

        resultado: Dict[str, PosicionIB] = {}
        for posicion in posiciones:
            cantidad = int(posicion.position)
            if cantidad == 0:
                continue
            simbolo = posicion.contract.symbol
            resultado[simbolo] = PosicionIB(
                simbolo=simbolo,
                cantidad=cantidad,
                precio_promedio=float(posicion.avgCost or 0.0),
                cuenta=str(posicion.account),
            )
        return resultado

    def obtener_ordenes_abiertas(self) -> Optional[List[Any]]:
        """Devuelve las órdenes que siguen vivas en IB, o ``None`` si no pudo preguntar.

        **``None`` y ``[]`` son dos respuestas distintas desde el 24/10/2026**, y
        confundirlas casi coloca un bracket duplicado. Hasta entonces esto
        devolvía ``[]`` sin conexión, y ``[]`` afirma "IB dice que no hay
        órdenes". El 21 y el 23/10, a las 19:45:00 NY —el autorreinicio diario de
        IBGateway—, la tarea periódica leyó la posición de MSFT y, en el mismo
        segundo, una lista de órdenes vacía por la desconexión: concluyó que MSFT
        había **perdido su protección** e intentó colocarle un bracket nuevo. Le
        salvó que para entonces la conexión ya había caído del todo. Si la
        reconexión hubiera ganado la carrera —posiciones visibles, órdenes
        todavía sin sincronizar— habría enviado un segundo bracket encima del que
        seguía vivo en IB, con dos ventas por las mismas acciones.

        Es el defecto del 13/10/2026 con las posiciones (*"'No pude preguntar' se
        leía como 'no hay nada'"*), que se arregló allí y se quedó vivo aquí.

        ``IB.openTrades()`` YA filtra por estado: devuelve los trades cuyo
        ``orderStatus.status`` no está en ``OrderStatus.DoneStates``
        (ib_insync/ib.py:481-484). Por eso sirve para saber QUÉ órdenes hay que
        cancelar, pero no para comprobar si una cancelación prendió: preguntarle
        el estado a algo que ya se filtró por ese mismo estado no puede contestar
        nada. Para eso está :meth:`obtener_ordenes_de_la_sesion`.

        Returns:
            Lista de objetos ``Trade`` de ib_insync, ninguno terminal. ``None``
            sin conexión o si la consulta lanza: NO se sabe qué órdenes hay, y
            cada llamador decide qué significa eso en su caso.
        """
        if not self.esta_conectado:
            return None
        try:
            return list(self.ib.openTrades())
        except Exception as error:
            logger.error("No se pudieron obtener las órdenes abiertas: %s", error)
            return None

    def obtener_ordenes_de_la_sesion(self) -> Optional[List[Any]]:
        """Devuelve TODOS los trades de la sesión, terminales incluidos.

        Espejo de ``IB.trades()`` (ib_insync/ib.py:477-479), que entrega
        ``wrapper.trades`` sin filtrar. Es la única lectura desde la que se
        puede afirmar que una orden alcanzó un estado terminal, y por tanto la
        única que sirve para confirmar una cancelación.

        ``None`` y ``[]`` son respuestas distintas desde el 26/10/2026, como en
        :meth:`obtener_ordenes_abiertas` y :meth:`obtener_posiciones`. Aquí la
        confusión no dañaba —sus dos llamadores ya trataban "sin dato" como
        "sigue viva"—, pero funcionaba por coincidencia y un llamador nuevo
        podía leer ``[]`` como "no hay ninguna orden".

        Returns:
            Lista de objetos ``Trade`` de ib_insync, o ``None`` si no hay sesión
            o la consulta lanza.
        """
        if not self.esta_conectado:
            return None
        try:
            return list(self.ib.trades())
        except Exception as error:
            logger.error("No se pudieron obtener las órdenes de la sesión: %s", error)
            return None

    # ------------------------------------------------------------ contratos
    def crear_contrato(self, simbolo: str, permitir_no_declarado: bool = False) -> Any:
        """Construye el contrato de IB para un símbolo, ya calificado.

        Args:
            simbolo: Ticker declarado en symbols_config.yaml.
            permitir_no_declarado: Si ``True``, un símbolo ausente de
                ``symbols_config.yaml`` no es un error y se arma el contrato con
                los valores estándar (SMART / USD / NASDAQ), dejando que
                ``qualifyContracts`` de IB decida si existe.

                El valor por defecto es ``False`` **a propósito**: todas las
                rutas que envían órdenes lo dejan como está y siguen exigiendo
                que el símbolo esté declarado. Solo las consultas manuales de
                Telegram pasan ``True``, y esas no pueden producir ninguna
                orden. Un flag explícito hace imposible ensanchar el camino de
                ejecución por descuido.

        Returns:
            Contrato listo para usar en órdenes y peticiones de datos.

        Raises:
            ValueError: Si IB no puede calificar el contrato (símbolo mal
                escrito, exchange incorrecto...).
            ConfigError: Si el símbolo no está declarado y
                ``permitir_no_declarado`` es ``False``.
        """
        if permitir_no_declarado:
            try:
                detalle = self.config.symbol_config(simbolo)
            except Exception:
                detalle = {}
        else:
            detalle = self.config.symbol_config(simbolo)

        contrato = Stock(
            symbol=simbolo,
            exchange=str(detalle.get("exchange", "SMART")),
            currency=str(detalle.get("currency", "USD")),
            primaryExchange=str(detalle.get("primary_exchange", "NASDAQ")),
        )

        try:
            # Con límite de tiempo: esta es la llamada que dejó el bucle
            # principal bloqueado 11 horas el 21/08/2026.
            calificados = self._con_limite_de_tiempo(
                "qualifyContracts",
                self._timeout_peticion,
                f"calificar el contrato de {simbolo}",
                contrato,
            )
        except Exception as error:
            raise ValueError(f"No se pudo calificar el contrato de {simbolo}: {error}") from error

        if not calificados:
            raise ValueError(
                f"IB no reconoció el contrato de {simbolo}. Revisa exchange y "
                f"primary_exchange en config/symbols_config.yaml."
            )
        return calificados[0]

    # ----------------------------------------------------------- datos
    def consultar_mercado(
        self,
        simbolo: str,
        timeout_segundos: float = 8.0,
        permitir_no_declarado: bool = False,
    ) -> EstadoMercado:
        """Consulta precio y estado de negociación (halt) de un símbolo.

        El estado de halt llega, cuando llega, como ``tickType`` 49 dentro de la
        suscripción estándar. **No** se puede solicitar: pedirlo en el
        ``genericTickList`` hace que IB rechace la petición completa y deje al
        bot sin precio (ver :data:`GENERIC_TICKS_MERCADO`).

        Ojo con la diferencia de canal: un halt **no** llega como código de
        error, llega como dato de mercado. Por eso no se puede detectar
        inspeccionando el rechazo de una orden.

        Limitación conocida: si IB no envía el tick 49, ``halted`` queda en
        ``nan`` y se interpreta como "desconocido", que **no bloquea**. La
        detección preventiva de halt es por tanto de mejor esfuerzo, no una
        garantía.

        Args:
            simbolo: Ticker.
            timeout_segundos: Cuánto esperar a que lleguen los ticks.
            permitir_no_declarado: Admite un símbolo ausente de
                symbols_config.yaml. Solo lo usan las consultas manuales de
                Telegram; ver :meth:`crear_contrato`.

        Returns:
            El estado de mercado. Si algo falla, viene con ``precio=None`` y
            ``halted`` en desconocido.
        """
        if not self.esta_conectado:
            return EstadoMercado(simbolo=simbolo, error="Sin conexión con IBGateway")

        contrato = None
        try:
            contrato = self.crear_contrato(simbolo, permitir_no_declarado)
            # Suscripción estándar. El tick 49 (halt) llega dentro de ella si IB
            # lo envía; pedirlo explícitamente invalida toda la petición.
            ticker = self.ib.reqMktData(contrato, GENERIC_TICKS_MERCADO, False, False)
            self.ib.sleep(timeout_segundos)
            return self._estado_desde_ticker(simbolo, ticker, timeout_segundos)

        except Exception as error:
            # Se capturan todos los tipos: ib_insync propaga excepciones muy
            # variadas y un fallo de datos nunca debe tumbar el proceso. El
            # llamador recibe precio None y aborta el análisis por su cuenta.
            logger.error("Fallo al consultar el mercado de %s: %s", simbolo, error)
            return EstadoMercado(simbolo=simbolo, error=str(error))
        finally:
            if contrato is not None:
                try:
                    self.ib.cancelMktData(contrato)
                except Exception:
                    # Cancelar la suscripción es limpieza, no lógica: si falla,
                    # se pierde una suscripción, no una decisión.
                    logger.debug("No se pudo cancelar la suscripción de %s", simbolo)

    def _estado_desde_ticker(
        self, simbolo: str, ticker: Any, timeout_segundos: float
    ) -> EstadoMercado:
        """Convierte un ``Ticker`` de ib_insync en un :class:`EstadoMercado`.

        Extraído para que la consulta de un símbolo y la de un lote produzcan
        exactamente el mismo objeto. Si cada una interpretara el ticker por su
        cuenta, el panorama y el ciclo de entrada podrían leer precios distintos
        del mismo dato — la clase de deriva silenciosa más difícil de detectar,
        porque ninguna de las dos parecería equivocada por separado.

        Args:
            simbolo: Ticker.
            ticker: Objeto ``Ticker`` ya suscrito y con tiempo de recibir datos.
            timeout_segundos: Cuánto se esperó, solo para el mensaje de error.

        Returns:
            El estado de mercado interpretado.
        """
        estado = EstadoMercado(
            simbolo=simbolo,
            halted_crudo=self._leer_halted(ticker),
            # IB informa el tipo realmente servido, que puede no ser el
            # solicitado: con suscripción de pago devuelve "en vivo" aunque
            # se pida diferido.
            tipo_dato=int(getattr(ticker, "marketDataType", 0) or 0),
        )

        for candidato in (ticker.last, ticker.close, ticker.marketPrice()):
            if candidato is not None and candidato == candidato and candidato > 0:
                # (candidato == candidato) descarta NaN, que es lo que IB
                # devuelve cuando todavía no llegó el dato.
                estado.precio = float(candidato)
                break

        if estado.precio is None:
            estado.error = f"No llegó ningún precio válido en {timeout_segundos:.1f}s"
            logger.error("No llegó precio válido para %s: %s", simbolo, estado.error)

        if estado.esta_halted:
            logger.warning(
                "%s está HALTED (tick 49 = %s). No se debe dimensionar ni operar.",
                simbolo,
                estado.halted_crudo,
            )
        elif not estado.halted_conocido:
            # Muy común en datos retrasados y en paper: el tick 49 no llega.
            logger.info(
                "Estado de halt de %s no disponible (tick 49 ausente). Se asume "
                "negociable: bloquear ante la ausencia del dato equivaldría a un kill "
                "switch permanente.",
                simbolo,
            )

        return estado

    def consultar_mercado_varios(
        self, simbolos: Sequence[str], timeout_segundos: float = 8.0
    ) -> Dict[str, EstadoMercado]:
        """Consulta precio y halt de varios símbolos con una sola espera.

        Existe por una razón de tiempo, no de comodidad.
        :meth:`consultar_mercado` duerme el timeout COMPLETO siempre —no espera
        a que lleguen los datos, espera el reloj—, así que llamarla en bucle
        para 16 símbolos bloquea el hilo 128 segundos. El bucle de tareas del
        bot es de un solo hilo y la tarea periódica de seguridad corre cada
        minuto: dos minutos de bloqueo cada media hora se comerían dos de esas
        pasadas de seguridad.

        Aquí se suscriben todos los contratos primero y se duerme UNA vez, así
        que el coste de 16 símbolos es el mismo que el de uno.

        No consume peticiones históricas: son suscripciones de datos de mercado,
        que es otro cupo distinto del de ``reqHistoricalData``.

        Args:
            simbolos: Tickers a consultar.
            timeout_segundos: Cuánto esperar a que lleguen los ticks, una vez
                para todo el lote.

        Returns:
            Diccionario ``símbolo → EstadoMercado``. Los símbolos cuyo contrato
            no se pudo crear vienen con ``precio=None`` y el error explicado,
            nunca ausentes: el llamador debe poder distinguir "no se pudo" de
            "no se pidió".
        """
        resultados: Dict[str, EstadoMercado] = {}
        if not simbolos:
            return resultados

        if not self.esta_conectado:
            return {
                simbolo: EstadoMercado(simbolo=simbolo, error="Sin conexión con IBGateway")
                for simbolo in simbolos
            }

        suscripciones: List[Tuple[str, Any, Any]] = []
        try:
            for simbolo in simbolos:
                try:
                    contrato = self.crear_contrato(simbolo)
                    ticker = self.ib.reqMktData(contrato, GENERIC_TICKS_MERCADO, False, False)
                    suscripciones.append((simbolo, contrato, ticker))
                except Exception as error:
                    # Un símbolo que falla no debe dejar sin precio a los otros
                    # quince: el panorama es informativo y vale incompleto.
                    logger.error("No se pudo suscribir a %s: %s", simbolo, error)
                    resultados[simbolo] = EstadoMercado(simbolo=simbolo, error=str(error))

            if suscripciones:
                self.ib.sleep(timeout_segundos)

            for simbolo, _, ticker in suscripciones:
                try:
                    resultados[simbolo] = self._estado_desde_ticker(
                        simbolo, ticker, timeout_segundos
                    )
                except Exception as error:
                    logger.error("Fallo al leer el ticker de %s: %s", simbolo, error)
                    resultados[simbolo] = EstadoMercado(simbolo=simbolo, error=str(error))

            return resultados

        finally:
            for simbolo, contrato, _ in suscripciones:
                try:
                    self.ib.cancelMktData(contrato)
                except Exception:
                    # Cancelar es limpieza, no lógica. Se registra y se sigue:
                    # dejar suscripciones vivas consume líneas de datos de IB,
                    # pero abortar aquí dejaría las demás sin cancelar.
                    logger.debug("No se pudo cancelar la suscripción de %s", simbolo)

    @staticmethod
    def _leer_halted(ticker: Any) -> float:
        """Extrae el valor de halt del ticker de forma defensiva.

        Args:
            ticker: Objeto ``Ticker`` de ib_insync.

        Returns:
            El valor crudo del tick 49, o ``nan`` si no llegó.
        """
        valor = getattr(ticker, "halted", float("nan"))
        try:
            return float(valor)
        except (TypeError, ValueError):
            return float("nan")

    def obtener_precio_actual(self, simbolo: str, timeout_segundos: float = 8.0) -> Optional[float]:
        """Obtiene el precio actual de un símbolo.

        Prefiere el último precio negociado; si el mercado está cerrado usa el
        cierre previo. Nunca inventa un precio: si no hay dato fiable devuelve
        ``None`` y el llamador debe abortar el análisis.

        Se conserva por comodidad para los llamadores a los que solo les importa
        el precio (monitoreo, informes). **Quien vaya a dimensionar o enviar una
        orden debe usar** :meth:`consultar_mercado`, que además trae el estado de
        halt.

        Args:
            simbolo: Ticker.
            timeout_segundos: Cuánto esperar a que llegue el tick.

        Returns:
            El precio, o ``None`` si no se pudo obtener.
        """
        return self.consultar_mercado(simbolo, timeout_segundos).precio

    def obtener_historico(
        self,
        simbolo: str,
        duracion: Optional[str] = None,
        tamano_vela: Optional[str] = None,
        permitir_no_declarado: bool = False,
    ) -> Optional[pd.DataFrame]:
        """Descarga velas históricas para calcular indicadores técnicos.

        Args:
            simbolo: Ticker.
            duracion: Ventana histórica, por ejemplo ``"6 M"``. Por defecto, la
                declarada en symbols_config.yaml.
            tamano_vela: Tamaño de vela, por ejemplo ``"1 day"``.
            permitir_no_declarado: Admite un símbolo ausente de
                symbols_config.yaml. Solo lo usan las consultas manuales de
                Telegram; ver :meth:`crear_contrato`.

        Returns:
            ``DataFrame`` con columnas ``date, open, high, low, close, volume``,
            o ``None`` si no se pudo obtener.
        """
        if not self.esta_conectado:
            return None

        try:
            detalle = self.config.symbol_config(simbolo).get("historial", {})
        except Exception:
            if not permitir_no_declarado:
                raise
            detalle = {}
        duracion = duracion or str(detalle.get("duracion", "6 M"))
        tamano_vela = tamano_vela or str(detalle.get("tamano_vela", "1 day"))

        try:
            contrato = self.crear_contrato(simbolo, permitir_no_declarado)
            velas = self._con_limite_de_tiempo(
                "reqHistoricalData",
                self._timeout_historico,
                f"el histórico de {simbolo}",
                contrato,
                endDateTime="",
                durationStr=duracion,
                barSizeSetting=tamano_vela,
                whatToShow="TRADES",
                useRTH=True,
                formatDate=1,
            )
        except Exception as error:
            logger.error("Fallo al descargar histórico de %s: %s", simbolo, error)
            return None

        if not velas:
            logger.error("IB devolvió un histórico vacío para %s", simbolo)
            return None

        marco = util.df(velas)
        if marco is None or marco.empty:
            logger.error("El histórico de %s no se pudo convertir a DataFrame", simbolo)
            return None

        return marco

    # ------------------------------------------------------------ utilidades
    def dormir(self, segundos: float) -> None:
        """Cede el control al bucle de eventos de ib_insync.

        Es el equivalente correcto de ``time.sleep`` cuando hay una conexión de
        ib_insync viva: un ``time.sleep`` normal bloquearía el bucle de eventos
        y el cliente dejaría de procesar mensajes de IB (incluidos los avisos
        de fill de una orden).

        Args:
            segundos: Cuánto ceder el control.
        """
        if self.ib is not None:
            self.ib.sleep(segundos)

    def ahora(self) -> datetime:
        """Momento actual en UTC.

        Returns:
            ``datetime`` consciente de zona.
        """
        return ahora_utc()
