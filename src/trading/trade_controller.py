"""Orquestador: flujo de aprobación, pausas y ejecución.

Este módulo es el cerebro operativo. Concentra tres cosas que en otros diseños
se dispersan y acaban divergiendo:

**1. Una sola implementación de la pausa.**
:meth:`TradeController.activar_pausa_manual` es la ÚNICA función que activa el
estado ``pausado_manual``. La llaman tanto el comando ``/pausar`` de Telegram
como ``risk_manager`` al tocar un límite de riesgo. No hay dos caminos: el
comportamiento resultante es idéntico venga de donde venga la pausa.

**2. La expiración de recomendaciones.**
Una recomendación vive 2 horas. Pasado ese tiempo, ``/execute`` la rechaza y
explica por qué, comparando el precio de referencia original con el actual.

**3. Revalidación en el momento de ejecutar.**
Al recibir ``/execute`` sobre una recomendación vigente, se vuelven a correr
``risk_manager`` y ``pdt_checker`` con el estado **actual** de la cuenta, no
con el de cuando se generó. Entre la recomendación y la aprobación pueden
haber pasado dos horas y haberse tocado el límite diario por otro trade.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from src.broker.ib_integration import (
    IBIntegration,
    MomentoValidacion,
    ResultadoValidacionCuenta,
)
from src.compliance.trade_journal import TipoEvento, TradeJournal
from src.logger_config import get_logger
from src.risk.pdt_checker import PDTChecker
from src.risk.risk_manager import RiskManager
from src.timeutils import (
    ahora_mercado,
    ahora_utc,
    desde_iso_utc,
    formatear_duracion,
    mercado_abierto,
)
from src.trading.order_executor import (
    OrderExecutor,
    ResultadoCancelacion,
    ResultadoEjecucion,
)
from src.trading.position_manager import PositionManager
from src.trading.reconciliacion import (
    CierreDetectado,
    PosicionVista,
    calcular_pnl,
    clasificar_salida,
    detectar_cierres,
)
from src.trading.state_store import (
    EstadoPausa,
    OrigenPausa,
    Recomendacion,
    TipoRecomendacion,
    TradingStateStore,
)
from src.trading.strategy import Ciclo, ResultadoEstrategia, SwingTradingStrategy

logger = get_logger(__name__)


@dataclass
class ResultadoAprobacion:
    """Resultado de procesar un comando ``/execute``.

    Attributes:
        aceptada: ``True`` si la orden llegó a enviarse a IB.
        mensaje: Explicación para el usuario, lista para Telegram.
        ejecucion: Resultado de la ejecución, si la hubo.
        motivo_rechazo: Código corto del rechazo, para tests y logs.
    """

    aceptada: bool
    mensaje: str
    ejecucion: Optional[ResultadoEjecucion] = None
    motivo_rechazo: str = ""


@dataclass
class ResultadoPausa:
    """Resultado de activar el kill switch.

    Attributes:
        activada: ``True`` si el estado quedó en pausa.
        ordenes_canceladas: Órdenes de entrada que se cancelaron.
        fills_parciales_protegidos: Fills parciales que recibieron su bracket.
        mensaje: Explicación para el usuario.
    """

    activada: bool
    ordenes_canceladas: List[Dict[str, Any]] = field(default_factory=list)
    fills_parciales_protegidos: List[str] = field(default_factory=list)
    mensaje: str = ""


@dataclass
class ConfirmacionDeCierre:
    """Autorización armada por ``/cerrar``, a la espera de confirmación.

    Vive en memoria, NO en el state store. Una autorización para liquidar que
    sobrevive a un reinicio es un peligro, no una prestación: los 60 s de
    validez son más cortos que un `systemctl restart`, así que persistirla solo
    permitiría ejecutar una confirmación que ya no significa lo que significaba.

    Attributes:
        simbolo: Ticker a cerrar.
        cantidad: Acciones vistas al armar la confirmación.
        precio_referencia: Precio mostrado en la foto.
        precio_en_vivo: Si ese precio venía de dato en vivo.
        expira_utc: Instante a partir del cual deja de valer.
    """

    simbolo: str
    cantidad: int
    precio_referencia: float
    precio_en_vivo: bool
    expira_utc: datetime

    @property
    def expirada(self) -> bool:
        """``True`` si ya pasó su ventana de validez."""
        return ahora_utc() >= self.expira_utc


@dataclass
class ResultadoCierreManual:
    """Resultado de un paso del cierre manual.

    Attributes:
        exito: Si el paso hizo lo que se pedía.
        mensaje: Texto listo para Telegram.
        requiere_confirmacion: ``True`` cuando falta el segundo paso.
    """

    exito: bool
    mensaje: str
    requiere_confirmacion: bool = False


@dataclass
class ResultadoRestauracion:
    """Resultado de intentar recolocar el bracket tras un cierre manual roto.

    No es un simple ``bool``. ``OrderExecutor.asegurar_proteccion`` agota sus
    reintentos de dos formas que NO son el mismo desenlace: puede dejar la
    posición viva y de verdad sin stop, o —con
    ``auto_close_position_if_protection_fails`` activo— cerrarla a mercado
    por su cuenta. Colapsar ambas en un ``bool`` producía el aviso "la
    posición está DESPROTEGIDA, entra a IB AHORA" sobre una posición que IB
    ya había cerrado: una emergencia falsa junto a la alerta real que manda
    el propio executor sobre ese mismo cierre.

    Y hay un cuarto desenlace, que el incidente del 11/09/2026 obligó a
    modelar: no se intentó colocar NADA, a propósito, porque los niveles
    guardados ya no pueden descansar contra el mercado actual. No es un fallo
    —nada se rompió— ni un éxito —la posición sigue sin bracket—, y colapsarlo
    en cualquiera de los dos miente en la dirección peligrosa: "✅ hecha" sobre
    un stop que se llenó al instante, o "❌ FALLÓ" sobre una decisión que el bot
    tomó a conciencia y que el operador necesita entender para actuar.

    Attributes:
        colocada: ``True`` si el stop y el target quedaron activos.
        posicion_cerrada: ``True`` si, al no poder colocar la protección, el
            executor cerró la posición a mercado por su cuenta. Si es
            ``True`` no hay nada desprotegido: la posición ya no existe.
        bloqueada_por_mercado: ``True`` si no se colocó nada porque los niveles
            guardados dispararían de inmediato contra el precio actual, o
            porque ese precio no se pudo determinar. La posición sigue viva y
            sin protección, y hace falta una decisión humana.
        motivo_bloqueo: Explicación en una frase de por qué no se colocó nada.
            Viaja hasta el mensaje de Telegram: sin el número concreto, el
            operador no sabe si el problema es el nivel o el feed.
    """

    colocada: bool
    posicion_cerrada: bool = False
    bloqueada_por_mercado: bool = False
    motivo_bloqueo: str = ""


class TradeController:
    """Orquesta el flujo completo de análisis, aprobación y ejecución.

    Attributes:
        config: Configuración global.
        ib: Cliente de Interactive Brokers.
        estado: Almacén de estado de trading.
        strategy: Estrategia de swing trading.
        executor: Ejecutor de órdenes.
        position_manager: Gestor de posiciones.
        risk_manager: Gestor de riesgo.
        pdt_checker: Verificador de PDT.
        journal: Bitácora de operaciones.
    """

    def __init__(
        self,
        config: Any,
        ib: IBIntegration,
        estado: TradingStateStore,
        strategy: SwingTradingStrategy,
        executor: OrderExecutor,
        position_manager: PositionManager,
        risk_manager: RiskManager,
        pdt_checker: PDTChecker,
        journal: TradeJournal,
        enviar_alerta: Optional[Callable[[str, bool], None]] = None,
    ) -> None:
        """Inicializa el orquestador y cablea la unificación de la pausa.

        Args:
            config: Configuración global.
            ib: Cliente de Interactive Brokers.
            estado: Almacén de estado de trading.
            strategy: Estrategia de swing trading.
            executor: Ejecutor de órdenes.
            position_manager: Gestor de posiciones.
            risk_manager: Gestor de riesgo.
            pdt_checker: Verificador de PDT.
            journal: Bitácora de operaciones.
            enviar_alerta: Callback ``(mensaje, es_critica)`` para Telegram.
        """
        self.config = config
        self.ib = ib
        self.estado = estado
        self.strategy = strategy
        self.executor = executor
        self.position_manager = position_manager
        self.risk_manager = risk_manager
        self.pdt_checker = pdt_checker
        self.journal = journal
        self._enviar_alerta = enviar_alerta or (lambda mensaje, critica: None)

        # Cantidades observadas en la pasada anterior de la reconciliación. Un
        # cierre necesita verse dos veces seguidas para darse por bueno: ver
        # `detectar_cierres` y el falso positivo del 21/08/2026.
        self._cierres_por_confirmar: Optional[Dict[str, float]] = None

        # Una sola confirmación armada a la vez: no debe poder haber dos
        # liquidaciones pendientes de un `sí`.
        self._confirmacion_cierre: Optional[ConfirmacionDeCierre] = None

        # ⭐ UNIFICACIÓN DE LA PAUSA. risk_manager no implementa su propia
        # lógica: recibe aquí exactamente la misma función que ejecuta /pausar.
        self.risk_manager.registrar_activador_de_pausa(
            lambda motivo, detalle: self.activar_pausa_manual(
                motivo=motivo, origen=OrigenPausa.LIMITE_RIESGO, detalle=detalle
            )
        )

        # Auto-pausa por discrepancia de cuenta detectada en una reconexión.
        self.ib.registrar_callback_discrepancia(self._al_detectar_discrepancia)

    # ================================================================== PAUSAS
    def activar_pausa_manual(
        self,
        motivo: str,
        origen: OrigenPausa = OrigenPausa.USUARIO,
        detalle: Optional[Dict[str, Any]] = None,
    ) -> ResultadoPausa:
        """Activa el estado ``pausado_manual`` (kill switch).

        Es la ÚNICA implementación de esta pausa. Hace, en este orden:

        1. Persiste el estado ``pausado_manual``.
        2. Cancela toda orden de ENTRADA todavía viva.
        3. Si alguna cancelada tenía **fill parcial**, le coloca de inmediato
           su bracket de protección (stop + target, TIF=GTC, vinculados por
           OCA). Una posición real nunca queda desnuda por haber sido
           interrumpida con el kill switch.
        4. Deja intacto el monitoreo de las posiciones ya confirmadas.

        Args:
            motivo: Texto legible que se le muestra al usuario.
            origen: Quién lo disparó. No cambia el comportamiento, solo el
                mensaje: ``USUARIO`` y ``LIMITE_RIESGO`` producen la misma
                pausa con los mismos efectos.
            detalle: Datos extra para el estado persistido.

        Returns:
            El resultado, con las órdenes canceladas y los fills protegidos.
        """
        logger.warning("Activando pausado_manual (origen=%s): %s", origen.value, motivo)

        self.estado.establecer_pausa(
            EstadoPausa.PAUSADO_MANUAL, origen, motivo, detalle or {}
        )
        self.journal.registrar(
            TipoEvento.PAUSA_ACTIVADA,
            detalle={"tipo": EstadoPausa.PAUSADO_MANUAL.value, "origen": origen.value, "motivo": motivo},
        )

        resultado = ResultadoPausa(activada=True)

        # --- Cancelar órdenes de entrada working ------------------------------
        try:
            resultado.ordenes_canceladas = self.executor.cancelar_ordenes_de_entrada_working()
        except Exception as error:
            logger.error("Fallo al cancelar órdenes de entrada durante la pausa: %s", error)

        # --- Proteger fills parciales interrumpidos -----------------------------
        for cancelada in resultado.ordenes_canceladas:
            if cancelada.get("cantidad_ejecutada", 0) <= 0:
                continue

            simbolo = cancelada["simbolo"]

            # Dos fuentes para los niveles, por orden de fiabilidad:
            # 1. Los registrados justo antes de enviar la orden (caso normal:
            #    la orden venía de un /execute, cuya recomendación ya se
            #    consumió y por tanto ya no está en el estado).
            # 2. Una recomendación todavía pendiente, si la hubiera.
            niveles = self.position_manager.niveles_conocidos(simbolo)
            recomendacion = self.estado.obtener_recomendacion(simbolo)

            # Una recomendación vencida lleva un stop calculado para un mercado
            # que ya no existe. Colocarlo no es "proteger a medias": un stop que
            # el precio ya rebasó se ejecuta al instante y cierra la posición
            # solo. Es el mecanismo exacto del incidente del 11/09/2026. Se
            # prefiere avisar y que lo coloque una persona.
            if recomendacion is not None and recomendacion.esta_expirada():
                logger.warning(
                    "La recomendación pendiente de %s está vencida: sus niveles NO se usarán "
                    "para proteger el fill parcial.",
                    simbolo,
                )
                recomendacion = None

            if niveles:
                stop = niveles.get("stop_loss")
                target = niveles.get("profit_target")
            else:
                stop = recomendacion.stop_loss if recomendacion else None
                target = recomendacion.profit_target if recomendacion else None

            if not stop or not target:
                mensaje = (
                    f"🚨 {simbolo} quedó con un fill parcial de "
                    f"{cancelada['cantidad_ejecutada']} acciones al activar /pausar, pero no se "
                    f"encontraron los niveles de stop/target de la recomendación original. NO se "
                    f"pudo colocar la protección automáticamente. Colócala a mano en IB ahora."
                )
                logger.critical(mensaje)
                self._enviar_alerta(mensaje, True)
                continue

            # El precio de entrada real es el promedio de fill. Si IB no lo
            # reportó, se cae al precio de referencia de la recomendación y,
            # en última instancia, al punto medio entre stop y target: solo se
            # usa para calcular el P&L informado, nunca para los niveles de
            # protección, que ya vienen fijados.
            precio_entrada = (
                cancelada["precio_promedio"]
                or (recomendacion.precio_referencia if recomendacion else 0.0)
                or (stop + target) / 2
            )

            proteccion = self.executor.asegurar_proteccion(
                simbolo=simbolo,
                cantidad=cancelada["cantidad_ejecutada"],
                precio_entrada=precio_entrada,
                stop_loss=stop,
                profit_target=target,
            )
            if proteccion.colocada:
                resultado.fills_parciales_protegidos.append(simbolo)
                self.position_manager.registrar_niveles(simbolo, stop, target)

        partes = [motivo]
        if resultado.ordenes_canceladas:
            partes.append(
                f"Se cancelaron {len(resultado.ordenes_canceladas)} orden(es) de entrada en curso: "
                + ", ".join(
                    f"{c['simbolo']} ({c['cantidad_ejecutada']}/{c['cantidad_solicitada']} ejecutadas)"
                    for c in resultado.ordenes_canceladas
                )
                + "."
            )
        if resultado.fills_parciales_protegidos:
            partes.append(
                "Los fills parciales de "
                + ", ".join(resultado.fills_parciales_protegidos)
                + " ya tienen su bracket de protección GTC con vínculo OCA."
            )
        partes.append(
            "El monitoreo y la protección de las posiciones ya abiertas siguen activos con "
            "normalidad. Usa /reanudar para volver a operar."
        )

        resultado.mensaje = " ".join(partes)
        self._enviar_alerta(resultado.mensaje, origen is OrigenPausa.LIMITE_RIESGO)
        return resultado

    def _al_detectar_discrepancia(self, validacion: ResultadoValidacionCuenta) -> None:
        """Reacciona a una discrepancia de cuenta detectada en una reconexión.

        Al arrancar, ``main.py`` aborta el proceso y este callback no llega a
        importar. En una reconexión sí: matar el proceso en medio de una
        operación continua sería peor que auto-pausarse.

        Args:
            validacion: Resultado fallido de la validación de cuenta.
        """
        if validacion.momento != "reconexion":
            # En el arranque, la decisión la toma main.py (no arrancar).
            return

        motivo = (
            f"{validacion.mensaje} El bot entró en estado "
            f"'pausado_por_discrepancia_cuenta': se suspende TODA consulta de posiciones, no "
            f"solo las entradas nuevas, porque los datos vendrían de la cuenta equivocada. "
            f"IMPORTANTE: el capital NO está desprotegido — las órdenes GTC con vínculo OCA ya "
            f"colocadas siguen activas del lado de IB sin depender del bot. Corrige la cuenta "
            f"conectada por VNC y usa /reanudar."
        )

        self.estado.establecer_pausa(
            EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
            OrigenPausa.VALIDACION_CUENTA,
            motivo,
            validacion.como_detalle(),
        )
        self.journal.registrar(
            TipoEvento.PAUSA_ACTIVADA,
            detalle={
                "tipo": EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA.value,
                **validacion.como_detalle(),
            },
        )
        self._enviar_alerta(f"🚨 {motivo}", True)

    def reanudar(self) -> str:
        """Levanta cualquier tipo de pausa y vuelve a operación normal.

        El usuario es responsable de haber verificado que la causa de la pausa
        ya se resolvió. El bot no puede comprobarlo por él: si la pausa fue por
        discrepancia de cuenta, solo el usuario sabe si ya se logueó en la
        cuenta correcta.

        Returns:
            Mensaje para el usuario.
        """
        # El circuit breaker se reinicia SIEMPRE y ANTES de cualquier salida
        # temprana.
        #
        # El breaker se abre sin activar ninguna pausa, así que si esta
        # comprobación se hiciera después del `return` de "no había pausa
        # activa", /reanudar nunca lo limpiaría. Y como vive en memoria, el
        # único modo de recuperarlo sería reiniciar el servicio: el bot quedaría
        # sin poder ejecutar entradas y sin que ningún comando lo arreglara.
        breaker_estaba_abierto = self.executor.circuito_abierto
        self.executor.reiniciar_circuit_breaker()

        pausa = self.estado.obtener_pausa()

        if not pausa.esta_pausado:
            if breaker_estaba_abierto:
                self.journal.registrar(
                    TipoEvento.PAUSA_LEVANTADA,
                    detalle={"estado_anterior": "activo", "circuit_breaker": "reiniciado"},
                )
                return (
                    "No había ninguna pausa activa, pero el circuit breaker de entrada SÍ "
                    "estaba abierto y se ha reiniciado. El bot ya puede volver a intentar "
                    "entradas vía IB.\n\n"
                    "Asegúrate de haber resuelto la causa del fallo anterior (margen, "
                    "conexión, o configuración del contrato); si no, volverá a abrirse."
                )
            return "El bot ya estaba en operación normal; no había ninguna pausa activa."

        anterior = pausa.estado
        self.estado.reanudar()
        self.journal.registrar(
            TipoEvento.PAUSA_LEVANTADA,
            detalle={
                "estado_anterior": anterior,
                "circuit_breaker": "reiniciado" if breaker_estaba_abierto else "no estaba abierto",
            },
        )

        if anterior == EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA.value:
            # Tras una discrepancia conviene revalidar de inmediato: si el
            # usuario se equivocó al reconectar, la pausa vuelve sola.
            validacion = self.ib.validar_cuenta(MomentoValidacion.RECONEXION)
            if not validacion.coincide:
                return (
                    "Se intentó reanudar, pero la cuenta conectada SIGUE sin coincidir con la "
                    f"esperada. {validacion.mensaje} El bot vuelve a pausarse por discrepancia."
                )
            return (
                "Discrepancia resuelta: la cuenta conectada ahora coincide con la esperada. "
                "Operación reanudada, incluyendo las consultas de posiciones."
            )

        return (
            f"Operación reanudada (estado anterior: {anterior}). Se vuelven a considerar "
            f"entradas nuevas y /execute queda habilitado."
        )

    # ============================================================ RECOMENDACIONES
    def procesar_ciclo(
        self,
        ciclo: str,
        fecha_mercado: Optional[date] = None,
    ) -> List[ResultadoEstrategia]:
        """Corre un ciclo de análisis sobre todos los símbolos habilitados.

        Args:
            ciclo: Nombre del ciclo (:class:`src.trading.strategy.Ciclo`).
            fecha_mercado: Día de mercado. Por defecto, hoy en zona de mercado.

        Returns:
            Lista de resultados, uno por símbolo.
        """
        fecha = fecha_mercado or ahora_utc().astimezone(self.config.market_timezone).date()
        pausa = self.estado.obtener_pausa()

        if pausa.bloquea_consultas_de_posiciones:
            logger.warning("Ciclo '%s' omitido: %s", ciclo, pausa.motivo)
            return []

        resumen_cuenta = self.ib.obtener_resumen_cuenta()

        # Evaluar límites ANTES de analizar: si ya se tocó uno, la pausa se
        # activa aquí y el ciclo no llega a generar recomendaciones.
        if resumen_cuenta is not None:
            self.risk_manager.aplicar_limites(resumen_cuenta, fecha)
            pausa = self.estado.obtener_pausa()

        resultados: List[ResultadoEstrategia] = []

        for simbolo in self.config.simbolos_habilitados():
            if pausa.bloquea_nuevas_entradas and not self.position_manager.hay_posicion_abierta(
                simbolo
            ):
                logger.info(
                    "%s omitido en el ciclo '%s': el bot está en pausa y no hay posición "
                    "abierta que informar.",
                    simbolo,
                    ciclo,
                )
                continue

            try:
                resultado = self.strategy.ejecutar_ciclo_de_entrada(
                    simbolo, ciclo, resumen_cuenta, fecha
                )
            except Exception as error:
                logger.exception("Error inesperado al analizar %s: %s", simbolo, error)
                self._enviar_alerta(
                    f"Error inesperado al analizar {simbolo}: {error}. El ciclo continúa con "
                    f"los demás símbolos.",
                    True,
                )
                continue

            resultados.append(resultado)

            if resultado.recomendacion is not None:
                self._guardar_y_registrar_recomendacion(simbolo, resultado.recomendacion, ciclo)

        return resultados

    def _guardar_y_registrar_recomendacion(
        self, simbolo: str, recomendacion: Recomendacion, ciclo: str
    ) -> None:
        """Persiste una recomendación recién nacida y la anota en la bitácora.

        Las dos cosas van juntas siempre. Cuando no lo hacían —``/reanalizar``
        guardaba sin registrar— el reporte de cumplimiento contaba aprobaciones
        de recomendaciones que, según la bitácora, nunca se habían generado.

        Args:
            simbolo: Ticker.
            recomendacion: La recomendación a guardar.
            ciclo: Ciclo que la produjo, para poder distinguir después las
                pedidas a mano de las de los ciclos programados.
        """
        self.estado.guardar_recomendacion(recomendacion)
        self.journal.registrar(
            TipoEvento.RECOMENDACION_GENERADA,
            simbolo=simbolo,
            cantidad=recomendacion.cantidad,
            precio=recomendacion.precio_referencia,
            detalle={
                "tipo": recomendacion.tipo,
                "accion": recomendacion.accion,
                "ciclo": ciclo,
                "ejecutable": recomendacion.ejecutable,
            },
        )

    def reanalizar(self, simbolo: str) -> tuple[bool, str, Optional[ResultadoEstrategia]]:
        """Fuerza un análisis inmediato de un símbolo, con throttle.

        Args:
            simbolo: Ticker.

        Returns:
            Tupla ``(permitido, mensaje, resultado)``.
        """
        minutos = int(
            self.config.risk.get("recommendations", {}).get("reanalyze_throttle_minutes", 5)
        )
        permitido, faltan = self.estado.puede_reanalizar(simbolo, minutos)

        if not permitido:
            return (
                False,
                (
                    f"Ya se reanalizó {simbolo} hace poco. Para no gastar presupuesto de Claude "
                    f"en reintentos seguidos, hay que esperar {minutos} minutos entre solicitudes. "
                    f"Faltan {faltan} minuto(s)."
                ),
                None,
            )

        pausa = self.estado.obtener_pausa()
        if pausa.bloquea_consultas_de_posiciones:
            return False, pausa.motivo, None

        self.estado.registrar_reanalisis(simbolo)
        fecha = ahora_utc().astimezone(self.config.market_timezone).date()
        resumen_cuenta = self.ib.obtener_resumen_cuenta()

        try:
            resultado = self.strategy.ejecutar_ciclo_de_entrada(
                simbolo, Ciclo.REANALISIS, resumen_cuenta, fecha
            )
        except Exception as error:
            logger.exception("Error al reanalizar %s: %s", simbolo, error)
            return False, f"Error al reanalizar {simbolo}: {error}", None

        if resultado.recomendacion is not None:
            self._guardar_y_registrar_recomendacion(
                simbolo, resultado.recomendacion, Ciclo.REANALISIS
            )

        return True, f"Reanálisis de {simbolo} completado.", resultado

    # ================================================================= APROBACIÓN
    def ejecutar_recomendacion(self, simbolo: str) -> ResultadoAprobacion:
        """Procesa un ``/execute`` para un símbolo.

        Las cinco puertas que debe pasar, en orden:

        1. Existe una recomendación pendiente para ese símbolo.
        2. El bot NO está en ningún estado de pausa.
        3. La recomendación es de tipo ``nueva_entrada`` y es ejecutable.
        4. La recomendación NO ha expirado.
        5. Riesgo y PDT se revalidan con el estado ACTUAL de la cuenta.

        Args:
            simbolo: Ticker.

        Returns:
            El resultado de la aprobación.
        """
        simbolo = simbolo.strip().upper()
        recomendacion = self.estado.obtener_recomendacion(simbolo)

        # --- Puerta 1: existe recomendación ------------------------------------
        if recomendacion is None:
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="sin_recomendacion",
                mensaje=(
                    f"No hay ninguna recomendación pendiente para {simbolo}. Si quieres una "
                    f"nueva, usa /reanalizar {simbolo}."
                ),
            )

        # --- Puerta 2: no hay pausa activa --------------------------------------
        pausa = self.estado.obtener_pausa()
        if pausa.esta_pausado:
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="pausado",
                mensaje=(
                    f"El bot está en estado '{pausa.estado}' y no ejecutará ninguna entrada, "
                    f"aunque la recomendación siga vigente y se haya generado antes de la pausa. "
                    f"Motivo: {pausa.motivo} Usa /reanudar primero."
                ),
            )

        # --- Puerta 3: tipo y ejecutabilidad -------------------------------------
        if recomendacion.tipo != TipoRecomendacion.NUEVA_ENTRADA.value:
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="tipo_no_ejecutable",
                mensaje=(
                    f"La recomendación pendiente de {simbolo} es de tipo "
                    f"'{recomendacion.tipo}' (informe de una posición ya abierta), no una "
                    f"entrada nueva. Ejecutarla apilaría exposición sobre la posición "
                    f"existente y rompería el límite de riesgo por operación."
                ),
            )

        if not recomendacion.ejecutable:
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="simbolo_manual",
                mensaje=(
                    f"{simbolo} está configurado como '{self.config.execution_mode(simbolo)}'. "
                    f"El bot no puede ejecutarlo: colócalo tú en el broker secundario y regístralo después con "
                    f"/ttwo_abierta para que no se sugiera una entrada encima."
                ),
            )

        # --- Puerta 4: vigencia ----------------------------------------------------
        if recomendacion.esta_expirada():
            precio_actual = self.ib.obtener_precio_actual(simbolo)
            generada = desde_iso_utc(recomendacion.generada_utc)
            antiguedad = (
                formatear_duracion(ahora_utc() - generada) if generada else "tiempo desconocido"
            )

            if precio_actual:
                variacion = (
                    (precio_actual - recomendacion.precio_referencia)
                    / recomendacion.precio_referencia
                    * 100
                )
                comparacion = (
                    f"Precio de referencia original: ${recomendacion.precio_referencia:.2f}. "
                    f"Precio ahora: ${precio_actual:.2f} ({variacion:+.2f}%)."
                )
            else:
                comparacion = (
                    f"Precio de referencia original: ${recomendacion.precio_referencia:.2f}. "
                    f"No se pudo obtener el precio actual para comparar."
                )

            # `sin_respuesta: False` distingue este hecho del que escribe el
            # barrido: aquí SÍ respondiste, solo que tarde. Mezclar ambos haría
            # que el reporte publicara "expiradas sin respuesta" contando
            # justamente las que sí contestaste.
            self.journal.registrar(
                TipoEvento.RECOMENDACION_EXPIRADA,
                simbolo=simbolo,
                precio=recomendacion.precio_referencia,
                detalle={
                    "id_recomendacion": recomendacion.id,
                    "ejecutable": recomendacion.ejecutable,
                    "antiguedad": antiguedad,
                    "sin_respuesta": False,
                },
            )
            self.estado.marcar_expiracion_registrada(simbolo)

            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="expirada",
                mensaje=(
                    f"La recomendación de {simbolo} EXPIRÓ (se generó hace {antiguedad}; la "
                    f"validez de una recomendación del ciclo '{recomendacion.ciclo}' es de "
                    f"{recomendacion.horas_de_validez:g}"
                    f" horas). {comparacion} El tamaño de la posición se calculó con el precio "
                    f"original, así que ejecutarla ahora usaría cifras desactualizadas. "
                    f"Si quieres una recomendación nueva, usa /reanalizar {simbolo}."
                ),
            )

        # --- Puerta 5: revalidación con el estado ACTUAL ----------------------------
        fecha = ahora_utc().astimezone(self.config.market_timezone).date()
        resumen_cuenta = self.ib.obtener_resumen_cuenta()

        if resumen_cuenta is None:
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="sin_datos_cuenta",
                mensaje=(
                    "No se pudo consultar el estado actual de la cuenta en IB. No se ejecuta "
                    "nada sin poder revalidar el riesgo con datos frescos."
                ),
            )

        # Los límites pueden haberse tocado mientras esperabas para aprobar.
        limites = self.risk_manager.aplicar_limites(resumen_cuenta, fecha)
        if limites.algun_limite_tocado:
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="limite_riesgo",
                mensaje=(
                    "Se alcanzó un límite de riesgo mientras la recomendación esperaba tu "
                    "aprobación. El bot acaba de entrar en pausa automáticamente y no ejecutará "
                    "la entrada. Revisa el mensaje de la pausa y usa /reanudar si decides "
                    "continuar."
                ),
            )

        pdt = self.pdt_checker.verificar(fecha, resumen_cuenta)
        if not pdt.permitido:
            # La revalidación al ejecutar tiene que dejar el mismo rastro que el
            # bloqueo durante el ciclo de análisis. Si no, una operación
            # rechazada aquí sería invisible en la auditoría.
            self.journal.registrar(
                TipoEvento.BLOQUEO_PDT,
                simbolo=simbolo,
                detalle={**pdt.como_detalle(), "origen": "revalidacion_en_execute"},
            )
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="pdt",
                mensaje=f"Bloqueado por la verificación PDT actual: {pdt.motivo}",
            )

        riesgo = self.risk_manager.calcular_tamano_posicion(
            simbolo=simbolo,
            precio_entrada=recomendacion.precio_referencia,
            stop_loss=recomendacion.stop_loss,
            profit_target=recomendacion.profit_target,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib=self.position_manager.obtener_posiciones_ib(),
            posiciones_manuales=self.position_manager.obtener_posiciones_manuales(),
        )

        if not riesgo.permitido:
            self.journal.registrar(
                TipoEvento.BLOQUEO_RIESGO,
                simbolo=simbolo,
                detalle={**riesgo.como_detalle(), "origen": "revalidacion_en_execute"},
            )
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="riesgo",
                mensaje=(
                    f"La revalidación de riesgo con el estado actual de la cuenta rechazó la "
                    f"operación: {riesgo.motivo}"
                ),
            )

        # Si el patrimonio cambió, la cantidad recalculada manda sobre la
        # guardada en la recomendación: el 2% se mide sobre el capital de AHORA.
        cantidad = riesgo.cantidad
        aviso_cantidad = ""
        if cantidad != recomendacion.cantidad:
            aviso_cantidad = (
                f" Nota: la cantidad se recalculó de {recomendacion.cantidad} a {cantidad} "
                f"acciones porque el patrimonio de la cuenta cambió desde que se generó la "
                f"recomendación."
            )

        # --- Ejecución ----------------------------------------------------------------
        self.journal.registrar(
            TipoEvento.RECOMENDACION_APROBADA,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=recomendacion.precio_referencia,
            detalle={"id_recomendacion": recomendacion.id},
        )

        # Los niveles se registran ANTES de enviar la orden, no después.
        # Motivo: si el usuario ejecuta /pausar mientras la orden está working
        # y ya tiene un fill parcial, el kill switch necesita conocer el stop y
        # el target para colocarle su bracket de inmediato. Si se registraran
        # después, ese fill parcial quedaría sin protección justo en el momento
        # en que el usuario está intentando frenar el sistema.
        self.position_manager.registrar_niveles(
            simbolo, float(recomendacion.stop_loss or 0.0), float(recomendacion.profit_target or 0.0)
        )

        try:
            ejecucion = self.executor.ejecutar_entrada_con_bracket(
                simbolo=simbolo,
                cantidad=cantidad,
                precio_referencia=recomendacion.precio_referencia,
                stop_loss=float(recomendacion.stop_loss or 0.0),
                profit_target=float(recomendacion.profit_target or 0.0),
            )
        except PermissionError as error:
            # Ya se registró RECOMENDACION_APROBADA: si esta rama no escribiera
            # nada, la bitácora quedaría con una aprobación sin desenlace.
            self.journal.registrar(
                TipoEvento.ENTRADA_FALLIDA,
                simbolo=simbolo,
                cantidad=cantidad,
                precio=recomendacion.precio_referencia,
                detalle={
                    "motivo": "símbolo no ejecutable vía IB",
                    "origen": "permission_error_en_execute",
                    "error": str(error),
                    "capital_expuesto": False,
                },
            )
            return ResultadoAprobacion(
                aceptada=False, motivo_rechazo="simbolo_manual", mensaje=str(error)
            )
        except Exception as error:
            logger.exception("Error inesperado al ejecutar %s: %s", simbolo, error)
            # Mismo motivo: una aprobación nunca puede quedarse sin desenlace
            # registrado. Y aquí, además, no se sabe si llegó a enviarse algo.
            self.journal.registrar(
                TipoEvento.REQUIERE_REVISION_MANUAL,
                simbolo=simbolo,
                cantidad=cantidad,
                precio=recomendacion.precio_referencia,
                detalle={
                    "motivo": "error inesperado durante la ejecución",
                    "origen": "excepcion_en_execute",
                    "error": str(error),
                    "capital_expuesto": "desconocido",
                },
            )
            return ResultadoAprobacion(
                aceptada=False,
                motivo_rechazo="error_ejecucion",
                mensaje=(
                    f"Error inesperado al ejecutar {simbolo}: {error}\n\n"
                    f"No se puede confirmar si llegó a enviarse alguna orden. Revisa la "
                    f"posición y las órdenes abiertas de {simbolo} en IB."
                ),
            )

        # La recomendación se consume tanto si la entrada funcionó como si no:
        # en cualquiera de los dos casos, las condiciones ya no son las que la
        # generaron y dejarla viva permitiría un segundo /execute.
        self.estado.eliminar_recomendacion(simbolo)

        # Los niveles se CONSERVAN aunque no se haya ejecutado nada.
        #
        # Antes se descartaban aquí, con el razonamiento de que "no hay posición
        # que proteger y dejarlos haría creer al monitoreo que existe una
        # posición desprotegida". Ese razonamiento era incorrecto:
        # `posiciones_sin_proteccion()` itera sobre `evaluar_todas()`, que solo
        # devuelve posiciones que existen de verdad en IB. Unos niveles guardados
        # no crean una posición fantasma.
        #
        # Y descartarlos sí tenía un coste real: si la orden se llena en la
        # ventana de carrera entre el timeout y el cancel que procesa IB, queda
        # una posición viva sin protección. Con los niveles disponibles,
        # `tarea_periodica` reconstruye el bracket sola en menos de un minuto;
        # sin ellos, solo puede alertar y esperar intervención manual.
        #
        # El riesgo de conservar niveles obsoletos se cubre validándolos contra
        # la posición real antes de colocar nada (ver `tarea_periodica`).

        return ResultadoAprobacion(
            aceptada=ejecucion.exito,
            ejecucion=ejecucion,
            mensaje=ejecucion.mensaje + aviso_cantidad,
            motivo_rechazo="" if ejecucion.exito else ejecucion.estado,
        )

    def rechazar_recomendacion(self, simbolo: str) -> str:
        """Procesa un ``/skip``: descarta la recomendación pendiente.

        Args:
            simbolo: Ticker.

        Returns:
            Mensaje para el usuario.
        """
        simbolo = simbolo.strip().upper()
        recomendacion = self.estado.obtener_recomendacion(simbolo)

        if recomendacion is None:
            return f"No hay ninguna recomendación pendiente para {simbolo}."

        self.estado.eliminar_recomendacion(simbolo)
        self.journal.registrar(
            TipoEvento.RECOMENDACION_RECHAZADA,
            simbolo=simbolo,
            cantidad=recomendacion.cantidad,
            precio=recomendacion.precio_referencia,
            detalle={"id_recomendacion": recomendacion.id},
        )

        return (
            f"Recomendación de {simbolo} descartada. No se ejecutará nada. El próximo ciclo de "
            f"análisis generará una nueva si las condiciones lo justifican."
        )

    # ================================================================ CIERRE MANUAL
    def cerrar_posicion_manual(self, simbolo: str) -> ResultadoCierreManual:
        """Construye la foto de un cierre y arma su confirmación.

        No manda ninguna orden ni cancela nada. Solo mira.

        Args:
            simbolo: Ticker a cerrar.

        Returns:
            La foto para aprobar, o el motivo del rechazo.
        """
        if not self.ib.esta_conectado:
            return ResultadoCierreManual(
                False, "❌ Sin sesión con IBGateway. No puedo consultar ni operar."
            )

        # Solo bloquea `pausado_por_discrepancia_cuenta`: ahí las posiciones
        # que se leerían podrían ser de otra cuenta. `pausado_manual` frena
        # entradas, no salidas, y por eso NO debe pasar por aquí.
        permitidas, motivo = self.position_manager.consultas_permitidas()
        if not permitidas:
            return ResultadoCierreManual(False, f"❌ {motivo}")

        momento = ahora_mercado(self.config.market_timezone)
        if not mercado_abierto(momento):
            return ResultadoCierreManual(
                False,
                "❌ El mercado está cerrado; una orden de mercado no se ejecutaría.\n\n"
                "Tu stop-loss y tu profit target son órdenes *GTC* y siguen vivos en "
                "los servidores de IB: la posición está protegida ahora mismo.\n\n"
                "El mercado regular abre a las 09:30 NY.",
            )

        posicion = self.position_manager.evaluar_todas().get(simbolo)
        if posicion is None or posicion.origen != "ib" or posicion.cantidad <= 0:
            return ResultadoCierreManual(
                False, f"❌ No hay posición abierta de {simbolo} en IB."
            )

        niveles = self.position_manager.niveles_conocidos(simbolo) or {}
        segundos = int(self.config.telegram.get("close_confirmation_seconds", 60))

        # Una sola consulta de mercado alimenta tanto la confirmación armada
        # como la foto. `posicion.precio_obsoleto` es un flag de HALT (ver
        # `PositionManager.precio_obsoleto`): dice si el símbolo está
        # detenido, no si el dato es en vivo o diferido. `dato_en_vivo` de
        # `consultar_mercado` es la única fuente real de esa distinción, y
        # consultarlo una segunda vez arriesgaría que la confirmación firmada
        # y la foto mostrada no coincidieran si el feed cambiara de tipo
        # entre una llamada y la otra.
        en_vivo = self._precio_en_vivo(simbolo)

        self._confirmacion_cierre = ConfirmacionDeCierre(
            simbolo=simbolo,
            cantidad=int(posicion.cantidad),
            precio_referencia=float(posicion.precio_actual or 0.0),
            precio_en_vivo=en_vivo,
            expira_utc=ahora_utc() + timedelta(seconds=segundos),
        )

        return ResultadoCierreManual(
            True,
            self._mensaje_de_confirmacion(posicion, niveles, segundos, en_vivo),
            requiere_confirmacion=True,
        )

    def _precio_en_vivo(self, simbolo: str) -> bool:
        """Consulta si el dato de mercado actual de ``simbolo`` es en vivo.

        Args:
            simbolo: Ticker a consultar.

        Returns:
            ``True`` solo si IB confirmó dato de tiempo real.
        """
        try:
            estado_mercado = self.ib.consultar_mercado(simbolo, timeout_segundos=8.0)
            return estado_mercado.dato_en_vivo if estado_mercado is not None else False
        except Exception as error:
            # Una foto sin poder confirmar si el dato es en vivo se trata como
            # NO en vivo: es la lectura conservadora, y de las dos formas de
            # fallar (asumir en vivo lo que no lo es, o marcar como diferido
            # lo que sí es en vivo) esta es la que no puede ocultarle nada al
            # usuario a la hora de aprobar una liquidación.
            logger.error(
                "No se pudo consultar el mercado de %s para la foto de cierre: %s",
                simbolo,
                error,
            )
            return False

    def _mensaje_de_confirmacion(
        self, posicion: Any, niveles: Dict[str, float], segundos: int, en_vivo: bool
    ) -> str:
        """Redacta la foto que el usuario tiene que aprobar.

        Args:
            posicion: Estado de la posición leído de IB.
            niveles: Stop y target conocidos.
            segundos: Validez de la confirmación.
            en_vivo: Si el precio mostrado viene de dato de mercado en vivo,
                ya resuelto por la única consulta que hace
                `cerrar_posicion_manual` (no se vuelve a consultar aquí para
                que la foto y la confirmación armada nunca puedan divergir).

        Returns:
            Mensaje para Telegram.
        """
        marca = "" if en_vivo else "   ⚠️ diferido ~15 min"

        return (
            f"🔴 *Confirmar cierre de {posicion.simbolo}*\n\n"
            f"Cantidad  {int(posicion.cantidad)} acciones\n"
            f"Entrada   ${posicion.precio_entrada:.2f}\n"
            f"Precio    ${posicion.precio_actual:.2f}{marca}\n"
            f"P&L est.  ${posicion.pnl_no_realizado:,.2f} "
            f"({posicion.pnl_no_realizado_pct:.2f}%)\n\n"
            f"Se cancelarán primero:\n"
            f"  STOP  SELL {int(posicion.cantidad)} @ {niveles.get('stop_loss', '?')}\n"
            f"  LMT   SELL {int(posicion.cantidad)} @ {niveles.get('profit_target', '?')}\n\n"
            f"Luego: MARKET SELL {int(posicion.cantidad)}, TIF DAY.\n"
            f"El precio de ejecución puede diferir del mostrado.\n\n"
            f"`/cerrar_confirmar {posicion.simbolo}`   (válido {segundos} s)"
        )

    def confirmar_cierre_manual(self, simbolo: str) -> ResultadoCierreManual:
        """Ejecuta el cierre que ``/cerrar`` dejó armado.

        Secuencia obligatoria: cancelar las protecciones, COMPROBAR que se
        fueron, y solo entonces vender. Al revés, una SELL superviviente contra
        una posición en cero dejaría la cuenta corta.

        Args:
            simbolo: Ticker a cerrar.

        Returns:
            El resultado del cierre.
        """
        confirmacion = self._confirmacion_cierre
        if confirmacion is None or confirmacion.simbolo != simbolo:
            return ResultadoCierreManual(
                False, f"❌ No hay ningún cierre pendiente de confirmar para {simbolo}."
            )
        if confirmacion.expirada:
            self._confirmacion_cierre = None
            return ResultadoCierreManual(
                False, f"❌ La confirmación caducó. Vuelve a empezar con `/cerrar {simbolo}`."
            )

        revalidacion = self.cerrar_posicion_manual(simbolo)
        if not revalidacion.exito:
            self._confirmacion_cierre = None
            return revalidacion

        # PRIMERA relectura de la cantidad, de las dos que tiene este método.
        # Esta guarda la ventana de la CONFIRMACIÓN HUMANA: los hasta 60 s que
        # pasan entre el `/cerrar` que pintó el cuadro y el
        # `/cerrar_confirmar` que lo aprueba. `cerrar_posicion_manual` acaba de
        # rearmar la confirmación con la foto de AHORA. Si la cantidad cambió,
        # el cuadro que aprobaste ya no existe.
        actual = self._confirmacion_cierre
        if actual is None or actual.cantidad != confirmacion.cantidad:
            self._confirmacion_cierre = None
            return ResultadoCierreManual(
                False,
                f"⚠️ La posición de {simbolo} cambió mientras confirmabas "
                f"({confirmacion.cantidad} → {actual.cantidad if actual else 0} acciones).\n\n"
                f"No se ha tocado nada. Vuelve a empezar con `/cerrar {simbolo}`.",
            )

        cantidad = actual.cantidad
        # Se consume ANTES de mandar nada: si el proceso muere en mitad, se
        # pierde la confirmación y hay que repetir. Al revés, un reintento
        # podría vender dos veces.
        self._confirmacion_cierre = None

        cancelacion = self.executor.cancelar_protecciones_de(simbolo)
        if not cancelacion.completa:
            return self._abortar_por_cancelacion_incompleta(simbolo, cantidad, cancelacion)

        # SEGUNDA relectura de la cantidad, y no duplica la de arriba: cada una
        # guarda una ventana distinta. Aquélla guarda los 60 s de la
        # confirmación humana; ésta guarda la ESPERA DE CANCELACIÓN, que antes
        # del arreglo del incidente del 11/09/2026 duraba microsegundos y ahora
        # dura entre 0,5 y 10 segundos en TODO cierre normal: `IB.cancelOrder`
        # sella `PendingCancel` de forma síncrona, así que la primera lectura
        # devuelve siempre todas las patas y el bucle de confirmación da al
        # menos una vuelta.
        #
        # Esa ventana es la peor posible justo en el caso correlacionado —un
        # `/cerrar` sobre una posición que ya cruzó su stop tiene esa pata
        # máximamente llenable durante toda la espera—. Si se llena en vez de
        # cancelarse, su estado es `Filled`: terminal, luego no superviviente,
        # luego `completa`. Vender entonces la `cantidad` fotografiada sería
        # vender acciones que esa misma pata acaba de vender, y la cuenta
        # quedaría CORTA por la posición entera. `trade_controller.py` ya sabe
        # detectar el corto después (ver `_registrar_cierre_manual`), pero para
        # entonces la orden está viva: esto es lo que impide mandarla.
        #
        # Se aborta ante CUALQUIER discrepancia, no solo ante una pata llena:
        # `None` (no se pudo mirar) y cualquier lectura no positiva incluidas.
        # No se vende una cantidad que nadie acaba de verificar.
        #
        # El ORDEN de los términos importa, y no es estilo. `ejecutadas` es la
        # señal DETERMINISTA: sale del estado de orden que el bucle de espera
        # acaba de esperar, y no puede dar falso positivo —`objetivo` se
        # construye desde `openTrades()`, que ya excluye `Filled`, así que una
        # pata que conste ejecutada DESPUÉS se llenó dentro de esta ventana—.
        # `verificada`, en cambio, es una lectura REZAGADA: `_acciones_restantes`
        # termina en `IB.positions()` (ib.py:429-441), una lectura pura de la
        # cache que alimenta el callback `position` (wrapper.py:291-305),
        # asíncrono y distinto del `execDetails`/`orderStatus` que trae el fill.
        # Entre que `_esperar_confirmacion_de_cancelacion` sale —en cuanto una
        # pata lee terminal— y esta lectura, NADIE vuelve a bombear el bucle de
        # eventos: `_ventas_ejecutadas`, `esta_conectado`, `consultas_permitidas`
        # y `obtener_posiciones` son locales, y `evaluar_posicion` coge la
        # posición antes de su `consultar_mercado`. Un fill que caiga en los
        # últimos milisegundos de una ventana de bombeo deja la cache diciendo
        # 2147: iguala a la foto, la guarda pasa, y sale MARKET SELL 2147 contra
        # una cuenta plana. Es el desenlace del 11/09/2026, con probabilidad del
        # orden de lag/`paso`, no una en un millón. Por eso una pata ejecutada
        # aborta POR SÍ SOLA, sin preguntarle a la cache.
        verificada = self._acciones_restantes(simbolo)
        if (
            cancelacion.ejecutadas
            or verificada is None
            or verificada <= 0
            or verificada != cantidad
        ):
            return self._abortar_por_cambio_tras_cancelar(
                simbolo, cantidad, verificada, cancelacion
            )

        # A partir de aquí el bracket YA está retirado, y una excepción que se
        # escape de este método sube hasta `procesar_pendientes`, que responde
        # con su texto genérico: "tus posiciones siguen protegidas por sus
        # órdenes GTC en IB". Es cierto para todos los demás comandos y falso
        # exactamente para este, en el único momento en que importa, y sin
        # alerta crítica de por medio. Se atrapa aquí para que ese instante
        # salga por el camino que sabe describirlo.
        try:
            exito, precio = self.executor.cerrar_posicion_a_mercado(simbolo, cantidad)
            if not exito:
                return self._recuperar_de_venta_fallida(simbolo, cantidad, cancelacion)

            # `cerrar_posicion_a_mercado` devuelve `True` con un fill parcial:
            # para saber si quedaste plano hay que preguntárselo a IB, no a la
            # llamada. La respuesta tiene CUATRO lecturas y solo una autoriza a
            # dar el cierre por bueno; las otras tres no pueden compartir
            # camino con ella.
            restante = self._acciones_restantes(simbolo)
            if restante is None or restante < 0:
                return self._escalar_cierre_sin_verificar(
                    simbolo, cantidad, precio, cancelacion, restante
                )
            if restante > 0:
                return self._reintentar_remanente(
                    simbolo, cantidad, restante, precio, cancelacion
                )

            return self._registrar_cierre_manual(simbolo, cantidad, precio, cancelacion)
        except Exception as error:
            # `precio_salida=None` y `restante=None` no son un empobrecimiento
            # del aviso: son la verdad. Con el flujo roto a mitad no se sabe ni
            # si la venta se ejecutó ni cuántas acciones quedan, y
            # `_escalar_cierre_sin_verificar` está escrito justo para eso —no
            # journaliza el cierre, no borra niveles ni foto, y manda la alerta
            # crítica.
            logger.critical(
                "El cierre manual de %s falló con las protecciones ya canceladas: %s",
                simbolo,
                error,
            )
            return self._escalar_cierre_sin_verificar(
                simbolo, cantidad, None, cancelacion, None
            )

    def _acciones_restantes(self, simbolo: str) -> Optional[int]:
        """Pregunta a IB cuántas acciones quedan tras la venta.

        ``None`` significa "no se pudo averiguar" y NUNCA debe confundirse con
        cero. Devolver cero sin haber podido mirar es exactamente lo que
        produjo el cierre falso de 2284 acciones de NVDA del 21/08/2026
        (`docs/ROADMAP.md`): un diccionario vacío que significaba a la vez "he
        visto que no hay posición" y "no he podido preguntar". Aquí los dos
        casos se separan antes de responder, porque el llamador borra estado
        de una posición cuyas protecciones ya retiró.

        Args:
            simbolo: Ticker.

        Returns:
            Acciones aún en cartera: ``0`` si la posición se cerró entera, un
            número negativo si la cuenta quedó CORTA, o ``None`` si no se pudo
            determinar.
        """
        try:
            posiciones = self.position_manager.evaluar_todas()
        except Exception as error:
            logger.error("No se pudo releer la posición de %s: %s", simbolo, error)
            return None

        posicion = posiciones.get(simbolo)
        if posicion is not None:
            return int(posicion.cantidad)

        # MISMA GUARDA CRÍTICA QUE `reconciliar_posiciones`. Sin sesión,
        # `obtener_posiciones` devuelve un diccionario vacío exactamente igual
        # que si IB hubiera contestado "no hay posiciones", y ninguna excepción
        # llega hasta aquí para delatarlo. Es la puerta por la que se coló el
        # falso cierre del 21/08/2026, y aquí es peor: el llamador retira las
        # protecciones ANTES de vender, así que el remanente de un fill parcial
        # se quedaría vivo, sin stop y sin niveles con los que reconstruirlo.
        if not self.ib.esta_conectado:
            logger.error(
                "No se pudo verificar si %s quedó plano: sin sesión con IBGateway.",
                simbolo,
            )
            return None

        # Ausente del resultado tampoco equivale a cerrada: `evaluar_todas`
        # devuelve un diccionario vacío en cuanto las consultas están
        # suspendidas (una discrepancia de cuenta que salte entre la venta y
        # esta relectura basta), y ahí la posición podría seguir abierta y ya
        # sin protección.
        permitidas, motivo = self.position_manager.consultas_permitidas()
        if not permitidas:
            logger.error(
                "No se pudo verificar si %s quedó plano: las consultas de posiciones "
                "están suspendidas. %s",
                simbolo,
                motivo,
            )
            return None
        return 0

    def _abortar_por_cambio_tras_cancelar(
        self,
        simbolo: str,
        cantidad: int,
        verificada: Optional[int],
        cancelacion: ResultadoCancelacion,
    ) -> ResultadoCierreManual:
        """Avisa de que la posición cambió durante la cancelación. Sin vender.

        Se llega aquí con el bracket ya retirado y la venta TODAVÍA SIN MANDAR,
        que es exactamente el punto en el que este aborto vale algo: la orden
        que no se manda no puede dejar la cuenta corta.

        No se toca nada del estado —ni bitácora, ni niveles, ni foto de
        posiciones vistas—, la misma disciplina que
        :meth:`_escalar_cierre_sin_verificar`: si resultara que queda posición
        viva, la reconciliación necesita esos niveles para reconstruir la
        protección. Y no se recoloca bracket por la razón contraria pero
        simétrica: sin una cantidad verificada, cualquier número que se
        protegiera sería inventado.

        La causa se nombra cuando se conoce. "La posición cambió" manda al
        operador a IB sin saber qué busca; "una pata de protección se ejecutó
        durante la cancelación" le dice que ya está plano y que la venta la
        hizo su propio stop. Por eso ``ResultadoCancelacion`` separa
        ``ejecutadas`` de ``canceladas``.

        Args:
            simbolo: Ticker que se intentó cerrar.
            cantidad: Acciones que el operador aprobó vender.
            verificada: Acciones leídas tras la cancelación: ``None`` si no se
                pudo determinar, negativo si la cuenta ya está CORTA.
            cancelacion: Qué se retiró y qué se ejecutó al retirarlo.

        Returns:
            Un resultado fallido, con la alerta crítica ya enviada.
        """
        logger.critical(
            "Cierre manual de %s ABORTADO: la posición cambió entre la cancelación de "
            "las protecciones y la venta (aprobadas %s acciones, leídas %s). Patas "
            "ejecutadas durante la cancelación: %s. NO se envió ninguna venta.",
            simbolo,
            cantidad,
            verificada,
            cancelacion.ejecutadas or "ninguna",
        )

        if verificada is None:
            lectura = "no se pudo determinar cuántas acciones quedan"
        elif verificada < 0:
            lectura = f"la cuenta ya está CORTA por {abs(verificada)} acciones"
        elif verificada == 0:
            lectura = "IB ya no reporta posición (0 acciones)"
        else:
            lectura = f"IB reporta {verificada} acciones"

        if cancelacion.ejecutadas:
            causa = (
                f"Causa: una pata de protección se EJECUTÓ durante la cancelación "
                f"(orden {', '.join(str(o) for o in cancelacion.ejecutadas)}). No se "
                f"canceló: vendió la posición."
            )
        else:
            causa = (
                "Causa: no se puede determinar desde aquí. Ninguna pata consta "
                "ejecutada, así que el cambio viene de fuera del bot."
            )

        if verificada == 0:
            situacion = (
                "Las protecciones ya se habían retirado, pero con la posición en cero "
                "no queda nada que proteger."
            )
        elif verificada is not None and verificada < 0:
            # `is not None` explícito y no un `verificada < 0` a secas: aquí
            # `None` significa "no se pudo mirar", y compararlo reventaría en el
            # camino de aviso, justo donde un fallo se come el mensaje entero.
            # Sin lectura no hay caso especial que contar: cae en el genérico.
            #
            # Un corto es el único estado en el que "lo que quede de la posición
            # está SIN protección" empuja en la dirección equivocada: esa frase
            # describe una posición LARGA a la que le falta el stop, y lo que
            # hay aquí es una posición ABIERTA EN CONTRA. Leyéndola, el operador
            # corre a poner un stop de venta — que agranda el corto en vez de
            # cerrarlo. Lo que cierra un corto es una COMPRA.
            situacion = (
                "Las protecciones ya se habían retirado, pero eso ya no es lo grave: "
                "la cuenta está CORTA, es decir con una posición ABIERTA EN CONTRA y "
                "sin límite de pérdida mientras el precio suba. NO se recoloca ningún "
                "bracket: una orden de VENTA más agrandaría el corto. Lo que lo cierra "
                "es una COMPRA, y esa decisión es tuya."
            )
        else:
            situacion = (
                "Las protecciones YA estaban retiradas cuando se detectó, así que lo "
                "que quede de la posición está SIN protección. NO se recoloca ningún "
                "bracket: sin cantidad verificada sería un número inventado, y un "
                "bracket por encima de la posición real deja la cuenta CORTA."
            )

        mensaje = (
            f"🚨 *CIERRE MANUAL ABORTADO — {simbolo}*\n\n"
            f"NO se ha vendido nada.\n\n"
            f"Aprobaste cerrar {cantidad} acciones, pero al releer justo antes de "
            f"mandar la venta, {lectura}.\n"
            f"{causa}\n\n"
            f"{situacion}\n\n"
            f"No se ha registrado ningún cierre ni se han borrado los niveles "
            f"guardados.\n\n"
            f"Entra a IB AHORA y comprueba la posición y las órdenes de {simbolo}."
        )
        self._enviar_alerta(mensaje, True)
        return ResultadoCierreManual(False, mensaje)

    def _escalar_cierre_sin_verificar(
        self,
        simbolo: str,
        cantidad: int,
        precio_salida: Optional[float],
        cancelacion: ResultadoCancelacion,
        restante: Optional[int],
    ) -> ResultadoCierreManual:
        """Avisa de un cierre que NO se pudo dar por bueno y no toca el estado.

        Se llega aquí con la venta ya enviada y las protecciones ya retiradas,
        pero sin poder afirmar que la posición quedó plana. Registrar el
        cierre y borrar la foto y los niveles aquí sería repetir el fallo del
        21/08/2026 con el agravante de que esta vez el capital está desnudo:
        la reconciliación se quedaría sin nada con que reconstruir la
        protección. Por eso este camino no escribe en la bitácora de cierres ni
        limpia nada; solo avisa y devuelve un fallo.

        Args:
            simbolo: Ticker que se intentó cerrar.
            cantidad: Acciones que se mandaron vender.
            precio_salida: Precio medio reportado por la venta, o ``None`` si
                el executor NO llegó a confirmar la ejecución. Los dos casos
                se redactan distinto: afirmar un precio de ejecución que nadie
                confirmó sería inventarse el único dato que aquí importa.
            cancelacion: Qué protecciones se retiraron antes de vender.
            restante: Acciones leídas tras la venta: negativo si la cuenta
                quedó CORTA, ``None`` si no se pudo determinar.

        Returns:
            Un resultado fallido con el aviso ya enviado.
        """
        protecciones = len(cancelacion.canceladas)
        if precio_salida is None:
            envio = (
                f"  • Se envió MARKET SELL {cantidad}, pero el executor NO confirmó "
                f"su ejecución."
            )
        else:
            envio = (
                f"  • Se envió MARKET SELL {cantidad} y IB la dio por ejecutada "
                f"a ${precio_salida:.2f}."
            )
        hecho = (
            f"Lo que SÍ se sabe:\n"
            f"  • Se cancelaron {protecciones} órdenes de protección de {simbolo}.\n"
            f"{envio}"
        )

        if restante is not None and restante < 0:
            # Un corto es peor que una duda: hay una posición abierta contra
            # ti, sin límite de pérdida, y sigue creciendo mientras el precio
            # suba. El aviso tiene que leerse más alarmante que el de una
            # verificación imposible, porque lo es.
            corto = abs(restante)
            logger.critical(
                "CUENTA CORTA tras el cierre manual de %s: %s acciones en corto.",
                simbolo,
                corto,
            )
            mensaje = (
                f"🚨🚨 *CUENTA CORTA EN {simbolo} — {corto} ACCIONES*\n\n"
                f"Tras el cierre manual, IB reporta una posición de {-corto} acciones: "
                f"la cuenta está VENDIDA EN CORTO, no plana.\n\n"
                f"{hecho}\n"
                f"  • IB reporta ahora {-corto} acciones de {simbolo}.\n\n"
                f"Causa casi segura: una pata de protección que la cancelación dio por "
                f"retirada seguía en vuelo y se llenó junto a la venta a mercado.\n\n"
                f"Un corto no tiene límite de pérdida y no hay ninguna orden "
                f"protegiéndolo.\n\n"
                f"*Qué hacer AHORA:* entra a IB y compra {corto} acciones de {simbolo} "
                f"para volver a plano.\n\n"
                f"El bot NO ha registrado el cierre ni ha borrado los niveles ni la foto "
                f"de {simbolo}: el estado se deja intacto a propósito porque esta "
                f"posición no está cerrada."
            )
        else:
            logger.critical(
                "No se pudo verificar si %s quedó plano tras el cierre manual. "
                "No se registra el cierre ni se limpia el estado.",
                simbolo,
            )
            mensaje = (
                f"🚨 *{simbolo}: cierre SIN VERIFICAR*\n\n"
                f"La venta salió, pero el bot no ha podido releer la posición en IB, "
                f"así que no puede afirmar que hayas quedado plano.\n\n"
                f"{hecho}\n"
                f"  • NO se sabe cuántas acciones de {simbolo} quedan abiertas.\n\n"
                f"Si queda alguna, está SIN protección: el stop-loss y el profit target "
                f"ya se cancelaron.\n\n"
                f"*Qué hacer ahora:* mira la posición de {simbolo} en IB. Si sigue "
                f"abierta, ciérrala a mano o vuelve a colocarle el stop-loss.\n\n"
                f"El bot NO ha registrado el cierre ni ha borrado los niveles ni la foto "
                f"de {simbolo}: sin saber si la posición existe, borrarlos dejaría a la "
                f"reconciliación sin con qué reconstruir la protección."
            )

        self._enviar_alerta(mensaje, True)
        return ResultadoCierreManual(False, mensaje)

    def _reintentar_remanente(
        self,
        simbolo: str,
        cantidad_pedida: int,
        restante: int,
        precio_primer_fill: float,
        cancelacion: ResultadoCancelacion,
    ) -> ResultadoCierreManual:
        """Vuelve a intentar cerrar lo que quedó de un fill parcial (F2).

        UN solo reintento, no un bucle: perseguir un mercado en caída con
        órdenes de mercado sucesivas empeora el precio en cada vuelta, y el
        remanente que no se llena dos veces seguidas casi nunca se llena a la
        tercera. Si el segundo intento tampoco deja la posición plana, se
        protege lo que quede y se avisa.

        Args:
            simbolo: Ticker.
            cantidad_pedida: Acciones que se pidió vender.
            restante: Acciones que seguían en cartera tras el primer intento.
            precio_primer_fill: Precio medio del primer fill.
            cancelacion: Qué protecciones se retiraron.

        Returns:
            El resultado del cierre.
        """
        logger.warning(
            "Fill parcial al cerrar %s: quedan %s de %s acciones. Un solo reintento.",
            simbolo,
            restante,
            cantidad_pedida,
        )
        _, precio_reintento = self.executor.cerrar_posicion_a_mercado(simbolo, restante)

        # Igual que tras el primer intento: lo que decide es lo que IB reporta,
        # no lo que devolvió la llamada. El `exito` del reintento no se mira a
        # propósito —una venta cuya espera expiró puede haberse llenado un
        # segundo después, y una que dice haberse llenado puede no haber
        # dejado la cuenta plana—, y las mismas cuatro lecturas de
        # `_acciones_restantes` valen aquí.
        aun_quedan = self._acciones_restantes(simbolo)
        if aun_quedan is None or aun_quedan < 0:
            return self._escalar_cierre_sin_verificar(
                simbolo,
                cantidad_pedida,
                precio_reintento or precio_primer_fill,
                cancelacion,
                aun_quedan,
            )

        vendidas_primero = cantidad_pedida - restante
        vendidas_despues = restante - aun_quedan

        if aun_quedan == 0:
            # El precio que se journaliza es el de la posición ENTERA, no el
            # del último trozo: ponerle a las 2147 acciones el precio de las
            # 947 finales inventaría todo el P&L de las 1200 primeras.
            precio_medio = self._precio_medio_ponderado(
                vendidas_primero, precio_primer_fill, restante, precio_reintento
            )
            return self._registrar_cierre_manual(
                simbolo, cantidad_pedida, precio_medio, cancelacion
            )

        vendidas_totales = vendidas_primero + vendidas_despues

        # Estas acciones están VERIFICADAS vendidas: IB acaba de reportar el
        # remanente, así que la resta no es una suposición. La regla de Task 3
        # —no journalizar un cierre que no se pudo verificar— gobierna
        # `_escalar_cierre_sin_verificar`, donde la cantidad es desconocida; no
        # este caso. Se registra ANTES de tocar la protección para que el
        # evento refleje el estado leído, no lo que la restauración provoque
        # después.
        #
        # Cero acciones vendidas NO es un parcial: es el feed de posiciones
        # yendo por detrás de los fills. Journalizarlo escribiría un evento
        # fantasma con `es_day_trade`, y `day_trades_en_fechas` —la capa que
        # existe para no depender de lo que reporte IB— gastaría una cuota que
        # nadie usó, bloqueando una entrada real.
        if vendidas_totales > 0:
            self._registrar_cierre_parcial_manual(
                simbolo,
                vendidas_totales,
                aun_quedan,
                self._precio_medio_ponderado(
                    vendidas_primero, precio_primer_fill, vendidas_despues, precio_reintento
                ),
                cancelacion,
            )
            # La foto tiene que bajar con el evento, no después. La
            # reconciliación dispara con una REDUCCIÓN, no solo con un cierre
            # total: dejarla en la cantidad de antes hace que dos ciclos
            # después `_registrar_cierre_automatico` escriba estas mismas
            # acciones OTRA VEZ, con una causa deducida falsa ("stop_loss"),
            # sin `excluir_de_metricas` y con un segundo `es_day_trade`. El
            # remanente está tan verificado como el evento que se acaba de
            # escribir: sale de la misma lectura de IB.
            foto = self.estado.leer_posiciones_vistas()
            if simbolo in foto:
                foto[simbolo] = {**foto[simbolo], "cantidad": float(aun_quedan)}
                self.estado.guardar_posiciones_vistas(foto)

        # Se protege lo que IB dice que sigue vivo, nunca la cantidad que se
        # pidió vender: un bracket por acciones que ya no están en cartera son
        # órdenes de venta contra nada, la forma exacta de acabar CORTO.
        restauracion = self._restaurar_proteccion(simbolo, aun_quedan)
        lineas = [
            f"⚠️ *Cierre parcial de {simbolo}*",
            "",
            f"Vendidas {vendidas_totales} de {cantidad_pedida} acciones.",
        ]
        if not restauracion.posicion_cerrada:
            # El recuento es de ANTES de la restauración. Si el executor acabó
            # cerrando la posición él mismo, "quedan N en cartera" contradice
            # la línea final y manda al usuario a buscar un remanente que ya
            # no existe.
            lineas.append(f"Quedan {aun_quedan} en cartera tras dos intentos.")
        lineas += [
            f"Protección del remanente: {self._etiqueta_de_restauracion(restauracion)}",
            "",
            self._ultima_linea_de_restauracion(
                restauracion, "El remanente está DESPROTEGIDO. Entra a IB AHORA."
            ),
        ]
        mensaje = "\n".join(lineas)
        self._enviar_alerta(mensaje, True)
        return ResultadoCierreManual(False, mensaje)

    def _abortar_por_cancelacion_incompleta(
        self, simbolo: str, cantidad: int, cancelacion: ResultadoCancelacion
    ) -> ResultadoCierreManual:
        """Restaura el bracket cuando solo se pudo cancelar una pata (F3).

        Abortar sin más dejaría la posición protegida al alza y desnuda a la
        baja: peor que como estaba antes de tocar nada. Restaurar el bracket
        completo puede dejar una pata duplicada junto a la superviviente —por
        eso el aviso las nombra y pide verificar en IB—, pero un stop de más
        se cancela con un clic y un stop de menos se paga con la cuenta.

        La excepción es que una pata conste EJECUTADA: ver el cuerpo.

        Args:
            simbolo: Ticker afectado.
            cantidad: Acciones en cartera.
            cancelacion: Qué se canceló, qué sobrevivió y qué se ejecutó.

        Returns:
            El resultado, siempre fallido.
        """
        # Una lista de supervivientes vacía sin haber podido leer no es "no
        # sobrevivió ninguna": nombrar `[]` ahí sería afirmar justo lo que no
        # se sabe. Las dos redacciones llevan al mismo sitio —no se vende— pero
        # mandan al usuario a IB a buscar cosas distintas.
        if not cancelacion.pudo_leer:
            estado = (
                "No se pudo ni comprobar cuáles siguen vivas: la sesión con IBGateway "
                "se cayó durante la cancelación."
            )
        else:
            estado = f"Sobrevivieron las órdenes {cancelacion.supervivientes}."

        if cancelacion.ejecutadas:
            # El mismo peligro que la guarda posterior a la cancelación, por la
            # puerta de al lado. `cantidad` es la foto de ANTES de cancelar, y
            # una pata ejecutada la invalida: recolocar STOP SELL 2147 + LMT
            # SELL 2147 sobre una posición que ese fill puede haber dejado en
            # cero es exactamente el corto que este flujo existe para evitar.
            # La guarda de deriva de mercado no lo frena —con los niveles
            # descansando contra el precio, deja colocar—: contesta "¿puede esta
            # orden quedarse quieta?", no "¿existen todavía estas acciones?".
            #
            # Y no se relee para recolocar por el número nuevo: no se sabe si el
            # fill ya está reflejado (la cache de `positions()` es asíncrona),
            # y encima hay una SELL superviviente por ahí. Cualquier bracket que
            # se colocara aquí sería un número inventado encima de otra venta.
            ejecutadas = ", ".join(str(o) for o in cancelacion.ejecutadas)
            mensaje = (
                f"🚨 *No se pudo retirar la protección de {simbolo}*\n\n"
                f"{estado}\n"
                f"Y una pata de protección se EJECUTÓ durante la cancelación "
                f"(orden {ejecutadas}): no se canceló, VENDIÓ.\n"
                f"NO se ha vendido nada más: hacerlo con una pata viva dejaría la "
                f"cuenta CORTA.\n\n"
                f"NO se recoloca el bracket. Las {cantidad} acciones de la foto ya no "
                f"son las que hay: protegerlas por ese número pondría órdenes de venta "
                f"por acciones que quizá ya vendió esa pata, encima de otra que sigue "
                f"viva.\n\n"
                f"La posición cambió y necesita atención MANUAL AHORA. Entra a IB, "
                f"mira cuántas acciones de {simbolo} quedan de verdad y qué órdenes "
                f"siguen vivas, y decide tú desde ahí.\n\n"
                f"No se ha registrado ningún cierre ni se han borrado los niveles "
                f"guardados."
            )
            logger.critical(
                "Cierre manual de %s ABORTADO con la cancelación incompleta Y una pata "
                "ejecutada (%s): NO se recoloca bracket sobre las %s acciones "
                "fotografiadas. Supervivientes: %s.",
                simbolo,
                cancelacion.ejecutadas,
                cantidad,
                cancelacion.supervivientes,
            )
            self._enviar_alerta(mensaje, True)
            return ResultadoCierreManual(False, mensaje)

        restauracion = self._restaurar_proteccion(simbolo, cantidad)
        mensaje = (
            f"🚨 *No se pudo retirar la protección de {simbolo}*\n\n"
            f"{estado}\n"
            f"NO se ha vendido nada: hacerlo con una pata viva dejaría la cuenta CORTA.\n\n"
            f"Restauración del bracket: {self._etiqueta_de_restauracion(restauracion)}"
        )
        if restauracion.bloqueada_por_mercado:
            # La pata duplicada es un riesgo de la restauración que SÍ ocurre.
            # Aquí no se colocó nada, así que mandar a buscarla desviaría la
            # atención de lo único que importa: los niveles guardados ya no
            # sirven —el mercado los pasó— y nadie más va a decidir por el
            # operador a qué precio sale.
            #
            # El motivo NO se repite: ya va en la etiqueta de la línea anterior.
            #
            # Y no se afirma que no quede nada protegiendo. La razón de estar en
            # esta rama es que una SELL se cree VIVA: si esa superviviente es el
            # stop, la cuenta SIGUE cubierta a la baja aunque el bot no haya
            # colocado nada. Decir de plano "sin protección" es cierto sobre el
            # bot y falso sobre la cuenta, y empuja a colocar un stop que puede
            # acabar duplicado con el que ya hay. Desde aquí no se sabe cuál
            # sobrevivió, así que se nombran las dos posibilidades — igual que
            # hace la rama hermana de más abajo.
            mensaje += (
                "\n\nNO se colocó NINGUNA de las dos patas, ni siquiera la que sí "
                "cabía: el bracket es una unidad OCA y una pata suelta se queda "
                "sin quien la cancele al llenarse la otra. Encima habría sido una "
                "venta inmediata a mercado junto a una pata que quizá siga viva: "
                "justo el corto que este flujo existe para evitar.\n\n"
                "El bot no dejó protección propia. Si la orden superviviente es "
                "el stop, la posición sigue cubierta a la baja por ella; si es el "
                "profit target, está DESPROTEGIDA a la baja. Desde aquí no se "
                "sabe cuál de las dos sobrevivió.\n\n"
                "Necesita atención MANUAL AHORA. Entra a IB."
            )
            self._enviar_alerta(mensaje, True)
            return ResultadoCierreManual(False, mensaje)

        mensaje += "\nVerifica en IB: puede haber quedado una pata duplicada."
        if not restauracion.colocada and not restauracion.posicion_cerrada:
            # La pata duplicada es el riesgo cuando la restauración funciona.
            # Cuando falla de verdad, el riesgo es el CONTRARIO y mucho peor:
            # si la superviviente resultó ser el profit target, no hay nada
            # cubriendo la caída. Desde aquí no se sabe cuál sobrevivió, así
            # que se avisa de las dos posibilidades en vez de elegir una.
            mensaje += (
                "\n\nY si la superviviente es el profit target, la posición está "
                "DESPROTEGIDA a la baja. Entra a IB AHORA."
            )
        self._enviar_alerta(mensaje, True)
        return ResultadoCierreManual(False, mensaje)

    def _recuperar_de_venta_fallida(
        self, simbolo: str, cantidad: int, cancelacion: ResultadoCancelacion
    ) -> ResultadoCierreManual:
        """Reacciona a una orden de cierre que no se llenó (F1 y F4).

        La posición está SIN protección en este punto, y ``cantidad`` es la
        foto de ANTES de vender: para cuando se llega aquí puede estar
        obsoleta. Los dos caminos por los que ``cerrar_posicion_a_mercado``
        devuelve fallo dejan además la venta VIVA en IB: la espera del fill
        solo sondea hasta el timeout y no cancela nada, y la excepción puede
        saltar después de un fill parcial o completo. Recolocar el bracket por
        ``cantidad`` sobre esa incertidumbre pondría órdenes de venta por
        acciones que quizá ya no están, encima de otra venta todavía
        trabajando: es la receta exacta del corto sin límite de pérdida que
        documenta `position_manager`. Y si la posición llegó a cero, ni
        siquiera la reconciliación lo detectaría —`proteccion_sobredimensionada`
        se corta en `cantidad <= 0`—, así que aquí no hay red debajo.

        Por eso, con sesión: primero se mata la venta atascada, luego se relee
        la posición, y solo entonces se protege lo que IB reporte.

        Sin sesión (F4) no se puede ni cancelar, ni releer, ni restaurar: ahí
        ni siquiera se sabe si la venta llegó a ejecutarse, y el mensaje separa
        expresamente lo confirmado de lo que no lo está en vez de adivinar.

        Args:
            simbolo: Ticker afectado.
            cantidad: Acciones que había en cartera ANTES de intentar vender.
            cancelacion: Qué protecciones se retiraron antes de vender.

        Returns:
            El resultado, siempre fallido.
        """
        if not self.ib.esta_conectado:
            logger.critical(
                "Cierre manual de %s en estado indeterminado: la sesión con IB se cayó "
                "con las protecciones ya canceladas.",
                simbolo,
            )
            # La línea de "Confirmado" es lo único que este aviso puede
            # ofrecer como cierto, así que tiene que salir de lo que se
            # canceló DE VERDAD. Afirmarla siempre la convierte en la mentira
            # del mensaje justo cuando `cancelar_protecciones_de` no retiró
            # nada, y manda al operador a IB creyendo desnuda una posición cuyo
            # bracket puede seguir entero.
            if cancelacion.canceladas:
                linea_protecciones = (
                    f"Confirmado:    se cancelaron {len(cancelacion.canceladas)} "
                    f"órdenes de protección"
                )
            else:
                linea_protecciones = (
                    "NO confirmado: si quedaban protecciones y si se cancelaron "
                    "(no se retiró ninguna orden)"
                )
            mensaje = (
                f"🚨 *CIERRE MANUAL EN ESTADO INDETERMINADO — {simbolo}*\n\n"
                f"{linea_protecciones}\n"
                f"NO confirmado: si la venta se ejecutó\n"
                f"Sesión con IB: caída\n\n"
                f"Entra a IB AHORA y verifica posición y órdenes."
            )
            self._enviar_alerta(mensaje, True)
            return ResultadoCierreManual(False, mensaje)

        # Las patas de protección ya se retiraron antes de vender, así que la
        # única SELL que puede seguir viva es la orden de cierre atascada.
        venta = self.executor.cancelar_ventas_vivas_de(simbolo)
        if not venta.completa:
            logger.critical(
                "La orden de cierre manual de %s no se llenó y tampoco se pudo "
                "cancelar: siguen vivas %s. No se recoloca ninguna protección.",
                simbolo,
                venta.supervivientes,
            )
            mensaje = (
                f"🚨 *La orden de cierre de {simbolo} sigue VIVA en IB*\n\n"
                f"No se llenó, y el intento de cancelarla dejó vivas "
                f"{venta.supervivientes}.\n\n"
                f"NO se ha recolocado la protección: un bracket encima de una venta "
                f"que sigue trabajando puede llenarse dos veces y dejar la cuenta "
                f"CORTA.\n\n"
                f"Entra a IB AHORA, cancela esa orden y decide si cerrar la posición "
                f"o volver a protegerla."
            )
            self._enviar_alerta(mensaje, True)
            return ResultadoCierreManual(False, mensaje)

        # Con la venta ya muerta, la lectura de IB no se puede quedar obsoleta
        # entre esta línea y el bracket que se coloque después.
        restantes = self._acciones_restantes(simbolo)
        if restantes is None or restantes < 0:
            # Sin saber cuántas acciones quedan, cualquier cantidad que se
            # protegiera sería un número inventado. El precio va como `None`
            # porque el executor no confirmó ninguna ejecución.
            return self._escalar_cierre_sin_verificar(
                simbolo, cantidad, None, cancelacion, restantes
            )

        if restantes == 0:
            logger.critical(
                "La venta de cierre de %s no fue confirmada por el executor, pero IB "
                "ya no reporta posición. No se recoloca protección ni se registra el "
                "cierre.",
                simbolo,
            )
            mensaje = (
                f"⚠️ *Venta de {simbolo} aparentemente ejecutada, pero SIN confirmar*\n\n"
                f"El executor no confirmó el fill —la espera venció—, pero IB ya no "
                f"reporta posición de {simbolo}.\n\n"
                f"NO se ha recolocado ninguna protección: un bracket sobre una posición "
                f"en cero son órdenes de venta contra nada, y eso deja la cuenta CORTA.\n\n"
                f"Tampoco se ha registrado el cierre ni se han borrado los niveles: no "
                f"hay precio de ejecución confirmado con el que registrarlo. La "
                f"reconciliación lo recogerá en su próxima pasada.\n\n"
                f"Verifica en IB."
            )
            self._enviar_alerta(mensaje, True)
            return ResultadoCierreManual(False, mensaje)

        # Se protege lo que IB reporta AHORA, nunca la foto previa a la venta.
        restauracion = self._restaurar_proteccion(simbolo, restantes)
        logger.critical(
            "La orden de cierre manual de %s no se llenó. Quedan %s acciones. "
            "Restauración de la protección: %s.",
            simbolo,
            restantes,
            self._etiqueta_de_restauracion(restauracion),
        )
        mensaje = (
            f"🚨 *La orden de cierre de {simbolo} no se llenó*\n\n"
            f"Las protecciones ya estaban canceladas.\n"
            f"IB reporta {restantes} acciones en cartera.\n"
            f"Restauración del bracket: {self._etiqueta_de_restauracion(restauracion)}\n\n"
            f"{self._ultima_linea_de_restauracion(restauracion, 'La posición está DESPROTEGIDA. Entra a IB AHORA.')}"
        )
        self._enviar_alerta(mensaje, True)
        return ResultadoCierreManual(False, mensaje)

    def _restaurar_proteccion(self, simbolo: str, cantidad: int) -> ResultadoRestauracion:
        """Recoloca el bracket con los niveles guardados.

        No borra ni toca nada del estado: se llama desde caminos en los que la
        posición puede seguir abierta, y los niveles son justamente lo único
        con lo que la reconciliación podría reconstruir la protección si este
        intento fallara.

        Antes de colocar nada se comprueba que los niveles guardados pueden
        DESCANSAR contra el mercado de ahora mismo. Es una pregunta distinta de
        la que contesta `risk_manager.validar_niveles`, que valida una
        propuesta contra su propio precio de entrada y por eso daría por buenos
        los niveles del 11/09/2026 (stop 222.50 bajo una entrada de 231.105) con
        el mercado ya en 219. La guarda vive aquí, en la función que coloca las
        órdenes, para que la cubran sus tres llamadores sin que ninguno tenga
        que acordarse.

        Args:
            simbolo: Ticker.
            cantidad: Acciones a proteger, tal como las reporta IB.

        Returns:
            Los datos que distinguen si la protección quedó puesta y, si no,
            si fue porque el executor cerró la posición por su cuenta al
            agotar los reintentos o porque no se debía colocar nada (ver
            `ResultadoRestauracion`).
        """
        niveles = self.position_manager.niveles_conocidos(simbolo)
        if not niveles:
            logger.critical(
                "No hay niveles guardados para restaurar la protección de %s.", simbolo
            )
            return ResultadoRestauracion(colocada=False)

        stop_loss = float(niveles["stop_loss"])
        profit_target = float(niveles["profit_target"])
        bloqueo = self._motivo_para_no_recolocar(simbolo, stop_loss, profit_target)
        if bloqueo:
            logger.critical(
                "NO se recoloca el bracket de %s (stop %.2f / target %.2f): %s. "
                "Colocarlo sería una venta inmediata a mercado, no una protección.",
                simbolo,
                stop_loss,
                profit_target,
                bloqueo,
            )
            return ResultadoRestauracion(
                colocada=False, bloqueada_por_mercado=True, motivo_bloqueo=bloqueo
            )

        # El precio de entrada solo alimenta el registro y el P&L informado de
        # `asegurar_proteccion`; los niveles que protegen de verdad son los
        # guardados, así que una foto ausente no impide restaurar.
        foto = self.estado.leer_posiciones_vistas().get(simbolo, {})
        try:
            # `encima_de_ventas_vivas`: aquí venimos de un cierre manual que no
            # pudo retirar todas sus patas. Si la superviviente es el target,
            # no poner bracket deja la posición desnuda a la baja; se acepta la
            # pata duplicada y se avisa de ella (decisión previa, fijada por
            # `test_F3_cancelacion_a_medias_no_vende_y_restaura`). Desde el
            # 26/10/2026 los demás llamadores NO envían nada encima de una venta
            # viva, y este permiso es la excepción declarada.
            resultado = self.executor.asegurar_proteccion(
                simbolo,
                cantidad,
                float(foto.get("precio_entrada", 0.0)),
                stop_loss,
                profit_target,
                encima_de_ventas_vivas=True,
            )
        except Exception as error:
            logger.critical("Fallo al restaurar la protección de %s: %s", simbolo, error)
            return ResultadoRestauracion(colocada=False)
        return ResultadoRestauracion(
            colocada=bool(resultado.colocada),
            posicion_cerrada=bool(resultado.posicion_cerrada),
        )

    def _motivo_para_no_recolocar(
        self, simbolo: str, stop_loss: float, profit_target: float
    ) -> str:
        """Explica por qué estos niveles NO pueden colocarse ahora, si es el caso.

        Una orden de protección solo protege si puede quedarse quieta esperando.
        Un stop de venta en o por encima del precio actual dispara al llegar, y
        un profit target en o por debajo se llena igual: las dos son ventas a
        mercado disfrazadas de red de seguridad. El 11/09/2026 esa distinción
        costó una posición entera de NVDA —stop 222.50 recolocado con el mercado
        en 219, llenado a 218.87 segundos después— y el aviso al usuario decía
        "Restauración del bracket: ✅ hecha".

        La igualdad cuenta como disparo (``>=`` y ``<=``) a propósito: con el
        precio exactamente en el nivel, la orden está en el mercado y se llena.

        **Precio diferido.** Esta cuenta corre con ``market_data_type: 3``, así
        que el precio que devuelve IB puede tener 15 minutos. Comparar contra él
        como si fuera la última palabra deja pasar exactamente el caso del
        incidente, solo que más rápido: un movimiento que cruzó el nivel dentro
        de esa ventana no se ve, la guarda aprueba y el bracket entra. Cuando el
        dato NO es en vivo se exige además el margen de deriva ya medido para
        este proyecto —``interactive_brokers.entry_limit_slippage_delayed_pct``,
        0,6 %, que config.yaml documenta como el p90 de los movimientos de 15
        min sobre 520 barras por símbolo—. Se reutiliza ese número medido en vez
        de inventar otro: sería una segunda constante de riesgo sin datos
        detrás, y las dos acabarían divergiendo.

        El margen se aplica en la dirección que perjudica a cada pata: el precio
        real puede estar hasta un 0,6 % POR DEBAJO del cotizado (y entonces el
        stop ya estaría tocado) o hasta un 0,6 % POR ENCIMA (y entonces lo
        estaría el target).

        Sin precio no se contesta que sí. Es la misma disciplina que `pudo_leer`
        en la cancelación: no haber podido mirar no es haber visto que se puede.

        Args:
            simbolo: Ticker a consultar.
            stop_loss: Nivel de stop guardado.
            profit_target: Nivel de target guardado.

        Returns:
            La frase que explica el bloqueo, o cadena vacía si los niveles
            pueden descansar donde están. Cuando el precio citado no es en vivo,
            la frase lleva SIEMPRE la marca de dato diferido.
        """
        try:
            estado_mercado = self.ib.consultar_mercado(simbolo)
        except Exception as error:
            logger.error(
                "No se pudo consultar el mercado de %s para validar los niveles "
                "antes de recolocar el bracket: %s",
                simbolo,
                error,
            )
            return (
                f"no se pudo consultar el precio actual de {simbolo} "
                f"({error})"
            )

        precio = getattr(estado_mercado, "precio", None) if estado_mercado else None
        if precio is None or not float(precio) > 0:
            detalle = getattr(estado_mercado, "error", "") if estado_mercado else ""
            return (
                f"no se pudo determinar el precio actual de {simbolo}"
                + (f" ({detalle})" if detalle else "")
            )

        precio = float(precio)
        en_vivo = bool(getattr(estado_mercado, "dato_en_vivo", False))
        margen = float(
            self.config.interactive_brokers.get("entry_limit_slippage_delayed_pct", 0.006)
        )
        # Un precio suelto se lee como autoridad. Si no lo es, hay que decirlo
        # en la misma frase, y con la misma marca que ya usa la tarjeta de
        # confirmación de `/cerrar` (`_mensaje_de_confirmacion`): dos marcas
        # distintas para el mismo hecho obligan al operador a deducir que son lo
        # mismo.
        marca = "" if en_vivo else " ⚠️ diferido ~15 min"
        umbral_stop = precio if en_vivo else precio * (1.0 - margen)
        umbral_target = precio if en_vivo else precio * (1.0 + margen)

        if stop_loss >= umbral_stop:
            if en_vivo:
                return (
                    f"el mercado ({precio:.2f}) ya está en o por debajo del stop "
                    f"guardado ({stop_loss:.2f})"
                )
            return (
                f"el mercado ({precio:.2f}{marca}) puede haber cruzado ya el stop "
                f"guardado ({stop_loss:.2f}): con dato diferido se descuenta un "
                f"{margen:.1%} de deriva y el umbral queda en {umbral_stop:.2f}"
            )
        if profit_target <= umbral_target:
            if en_vivo:
                return (
                    f"el mercado ({precio:.2f}) ya está en o por encima del target "
                    f"guardado ({profit_target:.2f})"
                )
            return (
                f"el mercado ({precio:.2f}{marca}) puede haber cruzado ya el target "
                f"guardado ({profit_target:.2f}): con dato diferido se suma un "
                f"{margen:.1%} de deriva y el umbral queda en {umbral_target:.2f}"
            )
        return ""

    def _ultima_linea_de_restauracion(
        self, restauracion: ResultadoRestauracion, aviso_desprotegida: str
    ) -> str:
        """Traduce un `ResultadoRestauracion` a la última línea del aviso.

        Cuatro desenlaces, cuatro frases: éxito manda a verificar; un cierre
        automático del executor NO es una posición desprotegida —ya está
        cerrada, y el executor manda su propia alerta sobre ese cierre—, así
        que solo los desenlaces realmente naked justifican la urgencia de
        "entra a IB AHORA". Repetir esa urgencia sobre el caso de cierre
        automático sería una segunda alerta crítica, contradictoria y falsa,
        sobre el mismo evento.

        El bloqueo por mercado sí es naked, y encima es el único desenlace en
        que la decisión la tomó el bot: hay que decir qué no se hizo y por qué,
        o el operador leerá "FALLÓ" y supondrá un problema técnico transitorio
        en vez de un nivel que ya no sirve.

        El MOTIVO del bloqueo no se repite aquí: ya viaja en la etiqueta
        (`_etiqueta_de_restauracion`), que es la línea inmediatamente anterior en
        los tres avisos. Decirlo dos veces obliga a releer para comprobar que son
        la misma frase, y este mensaje se lee con prisa.

        Args:
            restauracion: Resultado de `_restaurar_proteccion`.
            aviso_desprotegida: Frase a usar en los desenlaces realmente
                naked. Varía entre llamadores porque nombra lo expuesto
                ("La posición...", "El remanente..."), con su propio género.

        Returns:
            Texto listo para la última línea del mensaje.
        """
        if restauracion.colocada:
            return "Verifica en IB."
        if restauracion.posicion_cerrada:
            return (
                "La protección no se pudo recolocar, pero IB cerró la posición "
                "a mercado por su cuenta al agotar los reintentos: no queda nada "
                "expuesto. El executor ya mandó su propio aviso sobre ese cierre."
            )
        if restauracion.bloqueada_por_mercado:
            # El bloqueo es CONJUNTO aunque solo un nivel esté rebasado, y hay
            # que decirlo: el bracket es una unidad OCA, y colocar la pata que sí
            # cabía la dejaría sin pareja que la cancele al llenarse — el stop
            # huérfano que abre un corto no intencional, justo lo que el OCA
            # existe para evitar. Sin esta frase, quien lee "no se restauró"
            # sobre un stop que cabía perfectamente lo toma por un descuido y
            # entra a IB a buscar media protección que nadie colocó.
            return (
                "Esas órdenes se habrían llenado al instante: serían una venta a "
                "mercado, no una protección. NO se colocó NINGUNA de las dos "
                "patas, ni siquiera la que sí cabía — el bracket es una unidad "
                "OCA y una pata suelta se queda sin quien la cancele al llenarse "
                f"la otra. {aviso_desprotegida} Decide tú a qué precio sales."
            )
        return aviso_desprotegida

    @staticmethod
    def _etiqueta_de_restauracion(restauracion: ResultadoRestauracion) -> str:
        """Etiqueta de estado de una restauración, la misma en los tres avisos.

        Cuatro desenlaces, cuatro etiquetas. Compartirla entre los tres
        llamadores evita que un mismo desenlace se lea distinto según por dónde
        se llegó: el cierre automático del executor no es una restauración
        "hecha" —no hay bracket que verificar— ni un "FALLÓ" a secas —no hay
        nada expuesto—, y esconderlo tras cualquiera de los dos manda al
        usuario a IB con la idea equivocada de lo que va a encontrar.

        El bloqueo por mercado lleva su motivo dentro de la etiqueta porque es
        la línea que el operador lee primero. El 11/09/2026 esa línea decía
        "✅ hecha" mientras el stop recolocado se llenaba y cerraba la
        posición: aquí es donde más caro sale mentir.

        Args:
            restauracion: Resultado de `_restaurar_proteccion`.

        Returns:
            Texto corto para la línea de estado del aviso.
        """
        if restauracion.colocada:
            return "✅ hecha"
        if restauracion.posicion_cerrada:
            return "❌ FALLÓ — IB cerró la posición automáticamente"
        if restauracion.bloqueada_por_mercado:
            return f"⛔ NO se restauró — {restauracion.motivo_bloqueo}"
        return "❌ FALLÓ"

    @staticmethod
    def _precio_medio_ponderado(
        cantidad_primera: int,
        precio_primero: float,
        cantidad_segunda: int,
        precio_segundo: float,
    ) -> float:
        """Precio medio de dos fills, ponderado por acciones.

        Ponerle a toda la venta el precio del último trozo inventaría el P&L
        de los anteriores: con seis dólares de diferencia entre dos fills de
        1200 y 947 acciones son más de 7000 USD de P&L falso en la bitácora.

        Args:
            cantidad_primera: Acciones del primer fill.
            precio_primero: Precio medio del primer fill.
            cantidad_segunda: Acciones del segundo fill.
            precio_segundo: Precio medio del segundo fill.

        Returns:
            El precio medio ponderado. Un precio en cero significa "no se
            conoce", no "se vendió gratis": en ese caso se devuelve el otro,
            porque promediar contra un cero desconocido partiría el precio por
            la mitad.
        """
        if precio_segundo <= 0:
            return precio_primero
        if precio_primero <= 0:
            return precio_segundo
        total = cantidad_primera + cantidad_segunda
        if total <= 0:
            return precio_primero
        return (
            cantidad_primera * precio_primero + cantidad_segunda * precio_segundo
        ) / total

    def _registrar_cierre_parcial_manual(
        self,
        simbolo: str,
        vendidas: int,
        restantes: int,
        precio_salida: float,
        cancelacion: ResultadoCancelacion,
    ) -> None:
        """Anota las acciones que SÍ se vendieron de un cierre manual parcial.

        No es un cierre y no se comporta como uno: la posición sigue abierta,
        así que este método NO limpia niveles, ni la foto, ni la
        recomendación. El tipo de evento es propio para que las consultas que
        buscan cierres (P&L del día y del mes, últimos cierres, pérdidas
        consecutivas) no lo cuenten como tal.

        Existe por la **capa 1 de la protección PDT**: `day_trades_en_fechas`
        cuenta cualquier evento con `es_day_trade`, y una venta parcial
        verificada consume una operación intradía exactamente igual que una
        entera. Sin este evento, el contador propio del bot dejaría pasar un
        cuarto day trade con la cuota ya gastada y la única red que quedaría
        sería el `DayTradesRemaining` de IB — justo la dependencia que la capa
        1 existe para eliminar.

        Args:
            simbolo: Ticker.
            vendidas: Acciones VERIFICADAS vendidas, deducidas del remanente
                que IB acaba de reportar.
            restantes: Acciones que siguen en cartera.
            precio_salida: Precio medio de lo vendido.
            cancelacion: Qué protecciones se retiraron antes de vender.
        """
        foto = self.estado.leer_posiciones_vistas().get(simbolo, {})
        precio_entrada = float(foto.get("precio_entrada", 0.0))
        fecha_apertura = foto.get("fecha_apertura")
        fecha_hoy = self.position_manager.fecha_mercado_actual()
        es_day_trade = bool(fecha_apertura) and fecha_apertura == fecha_hoy.isoformat()

        pnl = calcular_pnl(precio_entrada, precio_salida, vendidas)

        self.journal.registrar(
            TipoEvento.CIERRE_PARCIAL_MANUAL,
            simbolo=simbolo,
            cantidad=vendidas,
            precio=float(precio_salida),
            pnl_realizado=float(pnl or 0.0),
            es_day_trade=es_day_trade,
            detalle={
                "origen": "comando_telegram",
                "precio_entrada": precio_entrada,
                "precio_salida": precio_salida,
                "pnl_usd": pnl,
                "acciones_restantes": restantes,
                "fecha_apertura": fecha_apertura,
                "protecciones_canceladas": cancelacion.canceladas,
                # Misma razón que en un cierre manual entero: es una decisión
                # humana, no de la estrategia, y meterla en el win rate mediría
                # el temple del operador.
                "excluir_de_metricas": True,
                "motivo_exclusion": "intervencion_manual",
                "precio_entrada_desconocido": pnl is None,
            },
        )

    def _registrar_cierre_manual(
        self,
        simbolo: str,
        cantidad: int,
        precio_salida: float,
        cancelacion: ResultadoCancelacion,
    ) -> ResultadoCierreManual:
        """Deja constancia del cierre, limpia el estado y avisa.

        Nunca debe reventar por un dato de visualización que falte: para
        cuando se llama a este método la venta ya se ejecutó y hay que
        informar de ella sí o sí. Si no hay foto de reconciliación con el
        precio de entrada, el P&L se registra y se muestra como desconocido
        en vez de forzar un formato numérico sobre ``None``.

        Args:
            simbolo: Ticker cerrado.
            cantidad: Acciones vendidas.
            precio_salida: Precio medio de la venta.
            cancelacion: Qué protecciones se retiraron.

        Returns:
            El resultado, ya con el mensaje para el usuario.
        """
        foto = self.estado.leer_posiciones_vistas().get(simbolo, {})
        precio_entrada = float(foto.get("precio_entrada", 0.0))
        fecha_apertura = foto.get("fecha_apertura")
        niveles = self.position_manager.niveles_conocidos(simbolo) or {}

        pnl = calcular_pnl(precio_entrada, precio_salida, cantidad)
        pnl_pct = ((precio_salida / precio_entrada) - 1) * 100 if precio_entrada else 0.0
        # Sin foto de reconciliación (posición abierta segundos antes, o el
        # servicio recién reiniciado sin haber corrido aún un ciclo de
        # `tarea_periodica`) no hay precio de entrada real, y `calcular_pnl`
        # devuelve `None` a propósito en vez de inventar un P&L. La venta y el
        # registro en la bitácora ya ocurrieron a estas alturas: hay que
        # dejar constancia honesta del hueco, no reventar por un valor que
        # falta al construir el aviso — el mismo criterio que ya sigue
        # `_registrar_cierre_automatico` con `precio_desconocido`.
        precio_entrada_desconocido = pnl is None

        fecha_hoy = self.position_manager.fecha_mercado_actual()
        es_day_trade = bool(fecha_apertura) and fecha_apertura == fecha_hoy.isoformat()

        self.journal.registrar(
            TipoEvento.CIERRE_MANUAL,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=float(precio_salida),
            pnl_realizado=float(pnl or 0.0),
            es_day_trade=es_day_trade,
            detalle={
                "origen": "comando_telegram",
                "precio_entrada": precio_entrada,
                "precio_salida": precio_salida,
                "pnl_usd": pnl,
                "pnl_pct": round(pnl_pct, 2),
                "stop_loss_conocido": niveles.get("stop_loss"),
                "profit_target_conocido": niveles.get("profit_target"),
                "fecha_apertura": fecha_apertura,
                "protecciones_canceladas": cancelacion.canceladas,
                # Un cierre manual es una decisión humana, no de la estrategia.
                # Meterlo en el win rate mediría el temple del operador. Esta
                # exclusión NO depende de si se conoce el precio de entrada:
                # un cierre manual se excluye siempre, por el motivo que sea.
                "excluir_de_metricas": True,
                "motivo_exclusion": "intervencion_manual",
                "precio_entrada_desconocido": precio_entrada_desconocido,
            },
        )

        # Limpieza en la MISMA operación: sin esto la reconciliación vería
        # desaparecer la posición y registraría un segundo cierre, con una causa
        # deducida que sería falsa.
        self.position_manager.olvidar_niveles(simbolo)
        self.estado.eliminar_recomendacion(simbolo)
        foto_nueva = self.estado.leer_posiciones_vistas()
        foto_nueva.pop(simbolo, None)
        self.estado.guardar_posiciones_vistas(foto_nueva)

        # El aviso no puede reventar por un dato que falta: la venta y el
        # registro en la bitácora ya son un hecho consumado, y un traceback
        # aquí le negaría al usuario la confirmación de un cierre que
        # realmente ocurrió — el peor reporte posible para este comando.
        entrada_texto = "n/d" if precio_entrada_desconocido else f"${precio_entrada:.2f}"
        pnl_texto = "n/d" if pnl is None else f"${pnl:,.2f} ({pnl_pct:.2f}%)"

        mensaje = (
            f"✅ *Posición cerrada a petición tuya — {simbolo}*\n\n"
            f"Vendidas  {cantidad} acciones a ${precio_salida:.2f}\n"
            f"Entrada   {entrada_texto}\n"
            f"P&L       {pnl_texto}\n\n"
            f"Canceladas: {len(cancelacion.canceladas)} órdenes de protección.\n"
            f"Excluida de métricas de estrategia (cierre manual)."
        )
        self._enviar_alerta(mensaje, False)
        return ResultadoCierreManual(True, mensaje)

    # ================================================================== MONITOREO
    @staticmethod
    def _intervalo_backoff(transcurrido: timedelta, intervalo_base: int) -> int:
        """Intervalo entre repeticiones de una alerta según su antigüedad.

        Insistente al principio —todavía no te has enterado— y espaciado
        después, cuando ya lo sabes y estás resolviéndolo. Nunca llega a cero
        repeticiones: la última franja sigue avisando cada media hora mientras
        haya capital sin proteger.

        Con estos tramos, una sesión completa de mercado con el problema sin
        resolver produce del orden de 25 avisos en vez de 390.

        Args:
            transcurrido: Tiempo desde la primera detección.
            intervalo_base: Intervalo configurado, usado en el primer tramo.

        Returns:
            Minutos que deben pasar antes de repetir el aviso.
        """
        minutos = transcurrido.total_seconds() / 60

        if minutos < 5:
            return intervalo_base
        if minutos < 30:
            return max(intervalo_base, 5)
        if minutos < 120:
            return max(intervalo_base, 15)
        return max(intervalo_base, 30)

    def _alertar_sin_niveles(
        self,
        posicion: Any,
        intervalo_minutos: int,
        acciones: Dict[str, Any],
        detalle_extra: str = "",
    ) -> None:
        """Alerta de una posición desprotegida que el bot no puede reconstruir.

        Deduplicación con repetición escalonada, no silenciamiento
        ----------------------------------------------------------
        ``tarea_periodica`` corre **cada minuto**. Sin control, esta alerta
        saldría 390 veces en una sesión, idéntica — y una alerta crítica que se
        repite cada minuto deja de leerse, que es justo lo que no conviene el
        día que llegue otra de verdad.

        Pero tampoco se puede avisar una sola vez: **hay capital expuesto sin
        stop-loss**, y la situación exige acción manual. Silenciarla tras el
        primer aviso sería peor que el ruido.

        La solución es un **backoff escalonado**: insistente al principio,
        cuando aún no te has enterado, y espaciado después, cuando ya lo sabes y
        estás resolviéndolo. Nunca llega a callar del todo.

        El intervalo se deriva del tiempo transcurrido desde la primera
        detección, así que no hace falta guardar un contador de avisos: basta
        con el instante inicial, que ya se persiste.

        Args:
            posicion: Estado de la posición desprotegida.
            intervalo_minutos: Intervalo base configurado, usado en el primer
                tramo del backoff.
            acciones: Diccionario de acciones de la pasada, que se anota.
            detalle_extra: Texto adicional sobre por qué no se pudo reconstruir.
        """
        clave_throttle = f"sin_niveles:{posicion.simbolo}"
        clave_desde = f"sin_niveles_desde:{posicion.simbolo}"

        primera_deteccion = self.estado.obtener_alerta_repetida(clave_desde)
        if primera_deteccion is None:
            self.estado.registrar_alerta_repetida(clave_desde)
            primera_deteccion = ahora_utc()

        transcurrido = ahora_utc() - primera_deteccion
        intervalo_actual = self._intervalo_backoff(transcurrido, intervalo_minutos)

        ultima = self.estado.obtener_alerta_repetida(clave_throttle)
        if ultima is not None and (ahora_utc() - ultima).total_seconds() < intervalo_actual * 60:
            return
        antiguedad = (
            f"Lleva {formatear_duracion(transcurrido)} sin protección."
            if transcurrido.total_seconds() >= 60
            else "Detectado ahora mismo."
        )

        logger.critical(
            "%s abierta y sin protección, sin niveles utilizables. Intervención manual "
            "necesaria. %s",
            posicion.simbolo,
            antiguedad,
        )

        self._enviar_alerta(
            f"🚨 *{posicion.simbolo}: {posicion.cantidad} acciones SIN protección*\n\n"
            f"Hay una posición abierta en IB y el bot no ha podido colocarle stop-loss ni "
            f"profit target. {antiguedad}\n\n"
            f"{detalle_extra}\n\n"
            f"Causas posibles: la orden de entrada se llenó justo después de que el bot la "
            f"diera por no ejecutada, la posición se abrió a mano fuera del bot, o el "
            f"servicio se reinició perdiendo los niveles en memoria.\n\n"
            f"*Qué hacer ahora:* entra a IB y coloca el stop-loss a mano, o cierra la "
            f"posición. El bot seguirá avisando (cada vez más espaciado) hasta que la "
            f"posición tenga protección o deje de existir.".replace("\n\n\n\n", "\n\n"),
            True,
        )

        self.estado.registrar_alerta_repetida(clave_throttle)
        acciones.setdefault("alertas_repetidas", []).append(clave_throttle)

    def _alertar_proteccion_descuadrada(
        self,
        posicion: Any,
        intervalo_minutos: int,
        acciones: Dict[str, Any],
    ) -> None:
        """Alerta de una posición cuya protección no cuadra con su tamaño.

        Usa el mismo backoff escalonado que el resto de alertas persistentes:
        insistente al principio, espaciado después, nunca en silencio.

        Args:
            posicion: Estado de la posición descuadrada.
            intervalo_minutos: Intervalo base del backoff.
            acciones: Diccionario de acciones de la pasada, que se anota.
        """
        clave_throttle = f"proteccion_descuadrada:{posicion.simbolo}"
        clave_desde = f"proteccion_descuadrada_desde:{posicion.simbolo}"

        primera = self.estado.obtener_alerta_repetida(clave_desde)
        if primera is None:
            self.estado.registrar_alerta_repetida(clave_desde)
            primera = ahora_utc()

        intervalo_actual = self._intervalo_backoff(ahora_utc() - primera, intervalo_minutos)
        ultima = self.estado.obtener_alerta_repetida(clave_throttle)
        if ultima is not None and (ahora_utc() - ultima).total_seconds() < intervalo_actual * 60:
            return

        stop = posicion.cantidad_protegida_stop
        target = posicion.cantidad_protegida_target

        if posicion.proteccion_sobredimensionada:
            cabecera = (
                f"🚨 *{posicion.simbolo}: la protección cubre MÁS acciones de las que tienes*"
            )
            riesgo = (
                f"Si el stop se dispara, IB intentaría vender "
                f"{max(stop, target)} acciones teniendo solo {posicion.cantidad}. Las "
                f"{max(stop, target) - posicion.cantidad} que faltan se venderían en corto: "
                f"una posición CORTA no intencional, sin ningún límite de pérdida."
            )
        else:
            cubierta = min(stop, target)
            cabecera = f"⚠️ *{posicion.simbolo}: protección incompleta*"
            riesgo = (
                f"Solo {cubierta} de {posicion.cantidad} acciones tienen red de seguridad. "
                f"Las {posicion.cantidad - cubierta} restantes están sin stop-loss."
            )

        self._enviar_alerta(
            f"{cabecera}\n\n"
            f"Posición real: {posicion.cantidad} acciones\n"
            f"Stop-loss cubre: {stop}\n"
            f"Profit target cubre: {target}\n\n"
            f"{riesgo}\n\n"
            f"Causa habitual: un fill parcial dejó vivas las órdenes hijas originales, "
            f"dimensionadas para la cantidad completa.\n\n"
            f"*El bot NO va a corregirlo solo*: colocar otro bracket dejaría dos juegos de "
            f"órdenes vivas, y cancelar el actual dejaría la posición desnuda mientras tanto. "
            f"Entra a IB, cancela las órdenes de protección de {posicion.simbolo} y vuelve a "
            f"colocarlas por {posicion.cantidad} acciones.",
            True,
        )

        self.estado.registrar_alerta_repetida(clave_throttle)
        acciones.setdefault("alertas_repetidas", []).append(clave_throttle)

    def reconciliar_posiciones(self) -> List[str]:
        """Detecta y registra las posiciones que cerró IB por su cuenta.

        Cuando salta el stop-loss o el profit target, **quien cierra es IB**.
        El bot solo se entera si compara la foto de posiciones de un ciclo con
        la del anterior, que es lo que se hace aquí.

        Hasta que esto existió, ningún cierre ejecutado por IB llegaba a la
        bitácora: el win rate y el P&L del informe no los veían, y el contador
        de PDT tampoco.

        Returns:
            Los símbolos cuyos cierres se registraron en esta pasada.
        """
        permitidas, motivo = self.position_manager.consultas_permitidas()
        if not permitidas:
            # Con una discrepancia de cuenta activa no se consulta nada: las
            # posiciones que se verían podrían ser de otra cuenta.
            logger.debug("Reconciliación omitida: %s", motivo)
            return []

        # GUARDA CRÍTICA. Sin conexión, `obtener_posiciones_ib` devuelve un
        # diccionario vacío igual que si IB dijera "no hay posiciones", y esa
        # ambigüedad ya produjo un falso cierre en producción: el 21/08/2026 a
        # las 19:45:28 NY, durante el reinicio diario de IBGateway, el bot
        # registró y notificó el cierre de 2284 acciones de NVDA que seguían
        # abiertas. "No pude preguntar" nunca es "no hay nada".
        if not self.ib.esta_conectado:
            logger.debug("Reconciliación omitida: sin sesión con IBGateway.")
            # `None`, no `{}`: un diccionario vacío significaría "observé cero
            # posiciones", que es justo la afirmación que no se puede hacer.
            self._cierres_por_confirmar = None
            return []

        try:
            posiciones_ib = self.position_manager.obtener_posiciones_ib()
        except Exception as error:  # pragma: no cover - defensivo
            logger.error("No se pudieron leer las posiciones para reconciliar: %s", error)
            return []

        if posiciones_ib is None:
            # Mismo estado epistémico que la guarda de arriba, y por eso el
            # mismo tratamiento: `None` en `_cierres_por_confirmar`, porque un
            # diccionario vacío significaría "observé cero posiciones" y es
            # exactamente la afirmación que produjo el falso cierre de NVDA.
            logger.warning("Reconciliación omitida: IB no devolvió posiciones.")
            self._cierres_por_confirmar = None
            return []

        actuales = {simbolo: float(p.cantidad) for simbolo, p in posiciones_ib.items()}
        previas = {
            simbolo: PosicionVista(
                simbolo=simbolo,
                cantidad=float(datos.get("cantidad", 0) or 0),
                precio_entrada=float(datos.get("precio_entrada", 0) or 0),
                fecha_apertura=str(datos.get("fecha_apertura", "")),
            )
            for simbolo, datos in self.estado.leer_posiciones_vistas().items()
        }

        # Primer ciclo tras arrancar o tras una caída de sesión. Es el momento
        # de revisar las fechas de apertura contra la bitácora: hacerlo en cada
        # pasada obligaría a releer la bitácora entera cada minuto, y hacerlo
        # solo al dar de alta un símbolo deja sin arreglar las fechas que ya se
        # guardaron mal.
        reparar_fechas = self._cierres_por_confirmar is None

        if self._cierres_por_confirmar is None:
            # Sin una observación anterior no hay nada que confirmar: esta
            # pasada solo sirve para tomarla. Pasa en el primer ciclo tras
            # arrancar y tras cada caída de sesión.
            cierres: List[CierreDetectado] = []
        else:
            cierres = detectar_cierres(
                previas, actuales, confirmados=self._cierres_por_confirmar
            )

        # La observación de esta pasada es la que confirmará la siguiente.
        self._cierres_por_confirmar = dict(actuales)

        for cierre in cierres:
            self._registrar_cierre_automatico(cierre)

        registrados = {c.simbolo for c in cierres}

        nueva_foto = {
            simbolo: {
                "cantidad": float(p.cantidad),
                # `PosicionIB` lo llama `precio_promedio`; en la foto se guarda
                # como `precio_entrada` porque es lo que representa para el
                # cálculo del P&L al cerrar.
                "precio_entrada": float(getattr(p, "precio_promedio", 0) or 0),
                "fecha_apertura": self._fecha_apertura_preferida(
                    simbolo, previas, reparar=reparar_fechas
                ),
            }
            for simbolo, p in posiciones_ib.items()
        }

        # Una reducción todavía sin confirmar NO puede bajar la foto: si se
        # actualizara, el ciclo siguiente compararía contra la cantidad ya
        # reducida y el cierre no llegaría a detectarse nunca. Se conserva la
        # cantidad anterior hasta que la reducción se confirme o se deshaga.
        for simbolo, previa in previas.items():
            if simbolo in registrados:
                continue
            cantidad_ahora = float(actuales.get(simbolo, 0.0))
            if cantidad_ahora < float(previa.cantidad):
                nueva_foto[simbolo] = {
                    "cantidad": float(previa.cantidad),
                    "precio_entrada": float(previa.precio_entrada),
                    "fecha_apertura": previa.fecha_apertura,
                }

        self.estado.guardar_posiciones_vistas(nueva_foto)
        self._recuperar_niveles_olvidados(posiciones_ib)

        return [c.simbolo for c in cierres]

    def _recuperar_niveles_olvidados(self, posiciones_ib: Dict[str, Any]) -> None:
        """Rellena desde IB los niveles de las posiciones que los perdieron.

        Autorreparación barata: si hay posición abierta y el bot no recuerda
        sus niveles, los lee de las órdenes de protección vivas, donde el
        precio de disparo del stop y el límite del target **son** los niveles.

        Args:
            posiciones_ib: Posiciones abiertas según IB, por símbolo.
        """
        for simbolo in posiciones_ib:
            if self.position_manager.niveles_conocidos(simbolo) is not None:
                continue
            if self.position_manager.recuperar_niveles_desde_ib(simbolo) is None:
                # Sin las dos patas no se inventa la otra: esa es justo la
                # protección incompleta que las alertas deben denunciar.
                logger.debug("No se pudieron recuperar los niveles de %s desde IB.", simbolo)

    def _fecha_apertura_preferida(
        self,
        simbolo: str,
        previas: Dict[str, PosicionVista],
        reparar: bool,
    ) -> str:
        """Elige la fecha de apertura a guardar en la foto.

        La bitácora manda sobre la foto: es donde quedó escrita la entrada real.
        La foto puede tener una fecha equivocada de antes —pasó el 21/08/2026,
        cuando un falso cierre sacó NVDA de la foto y el ciclo siguiente la
        volvió a dar de alta con la fecha de ese día en vez de la de su
        entrada—, y esa clase de error no se arregla sola si solo se consulta
        la bitácora al dar de alta un símbolo nuevo.

        Args:
            simbolo: Ticker.
            previas: Foto del ciclo anterior.
            reparar: Si toca revisar contra la bitácora, no solo confiar en la
                foto. Se activa en el primer ciclo tras arrancar.

        Returns:
            La fecha de mercado de apertura, en formato ISO.
        """
        guardada = previas[simbolo].fecha_apertura if simbolo in previas else ""

        if guardada and not reparar:
            return guardada

        de_la_bitacora = self._fecha_en_bitacora(simbolo)
        if not de_la_bitacora:
            # Sin entrada registrada no hay con qué corregir. Conservar lo
            # guardado es mejor que sustituirlo por la fecha de hoy, que sería
            # inventarse un dato peor que el que ya había.
            return guardada or self._fecha_de_apertura(simbolo)

        if guardada and guardada != de_la_bitacora:
            logger.warning(
                "Fecha de apertura de %s corregida: %s → %s (manda la bitácora).",
                simbolo,
                guardada,
                de_la_bitacora,
            )
        return de_la_bitacora

    def _fecha_en_bitacora(self, simbolo: str) -> str:
        """Fecha de mercado de la última entrada registrada de un símbolo.

        Args:
            simbolo: Ticker.

        Returns:
            La fecha en formato ISO, o cadena vacía si no hay entrada
            registrada (posición abierta a mano fuera del bot).
        """
        try:
            entradas = self.journal.eventos(
                tipos=[TipoEvento.ENTRADA_EJECUTADA], simbolo=simbolo
            )
        except Exception as error:  # pragma: no cover - defensivo
            logger.error("No se pudo buscar la fecha de apertura de %s: %s", simbolo, error)
            return ""
        return str(entradas[-1].fecha_mercado) if entradas else ""

    def _fecha_de_apertura(self, simbolo: str) -> str:
        """Averigua cuándo se abrió realmente una posición.

        La primera vez que el bot ve una posición NO es necesariamente el día
        en que se abrió: basta con desplegar esta función con una posición ya
        viva, o reiniciar tras una caída larga. Tomar "hoy" por defecto marcaría
        como *day trade* algo que no lo es, y el contador de PDT es una
        protección regulatoria: sus datos tienen que ser ciertos.

        Por eso la fecha se busca en la bitácora, que sí registró la entrada.

        Args:
            simbolo: Ticker.

        Returns:
            La fecha de mercado de la última entrada ejecutada, o la de hoy si
            no hay ninguna registrada (posición abierta a mano fuera del bot).
        """
        try:
            entradas = self.journal.eventos(
                tipos=[TipoEvento.ENTRADA_EJECUTADA], simbolo=simbolo
            )
        except Exception as error:  # pragma: no cover - defensivo
            logger.error("No se pudo buscar la fecha de apertura de %s: %s", simbolo, error)
            entradas = []

        if entradas:
            return str(entradas[-1].fecha_mercado)

        logger.warning(
            "Sin entrada registrada para %s: se usa la fecha de hoy como apertura. "
            "Puede marcar como day trade algo que no lo es.",
            simbolo,
        )
        return self.position_manager.fecha_mercado_actual().isoformat()

    def _registrar_cierre_automatico(self, cierre: CierreDetectado) -> None:
        """Deja constancia de un cierre hecho por IB y avisa al usuario.

        Args:
            cierre: El cierre detectado al comparar las dos fotos.
        """
        niveles = self.position_manager.niveles_conocidos(cierre.simbolo) or {}
        stop = niveles.get("stop_loss")
        target = niveles.get("profit_target")

        precio_salida, order_ids = self._precio_de_salida(cierre)
        causa = clasificar_salida(precio_salida, stop, target)
        pnl = calcular_pnl(cierre.precio_entrada, precio_salida, cierre.cantidad_cerrada)

        fecha_hoy = self.position_manager.fecha_mercado_actual()
        es_day_trade = bool(cierre.fecha_apertura) and cierre.fecha_apertura == fecha_hoy.isoformat()

        self.journal.registrar(
            TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION,
            simbolo=cierre.simbolo,
            cantidad=int(cierre.cantidad_cerrada),
            precio=float(precio_salida or 0.0),
            pnl_realizado=float(pnl or 0.0),
            es_day_trade=es_day_trade,
            detalle={
                "origen": "reconciliacion_de_posiciones",
                "causa": causa,
                "precio_entrada": cierre.precio_entrada,
                "precio_salida": precio_salida,
                "cantidad_restante": cierre.cantidad_restante,
                "cierre_total": cierre.total,
                "stop_loss_conocido": stop,
                "profit_target_conocido": target,
                "order_ids": order_ids,
                "fecha_apertura": cierre.fecha_apertura,
                # Sin precio no hay P&L, y un P&L inventado falsearía el win
                # rate. Se registra el cierre —vale mucho más que el silencio—
                # pero fuera de las métricas.
                "precio_desconocido": precio_salida is None,
                "excluir_de_metricas": precio_salida is None,
            },
        )

        if cierre.total:
            self.position_manager.olvidar_niveles(cierre.simbolo)

        self._enviar_alerta(self._mensaje_de_cierre(cierre, causa, precio_salida, pnl), False)

    def _precio_de_salida(self, cierre: CierreDetectado) -> tuple[Optional[float], List[int]]:
        """Busca en las ejecuciones de IB a qué precio se cerró.

        Args:
            cierre: El cierre detectado.

        Returns:
            Tupla ``(precio medio ponderado, ids de las órdenes)``. El precio es
            ``None`` si no se encontró ninguna venta atribuible.
        """
        try:
            ventas = self.ib.ventas_ejecutadas(cierre.simbolo)
        except Exception as error:  # pragma: no cover - defensivo
            logger.error("No se pudieron leer las ventas de %s: %s", cierre.simbolo, error)
            return None, []

        # Se toman las más recientes hasta cubrir la cantidad cerrada.
        acumulado = 0.0
        importe = 0.0
        order_ids: List[int] = []
        for venta in reversed(ventas):
            if acumulado >= cierre.cantidad_cerrada:
                break
            cantidad = float(venta.get("cantidad", 0) or 0)
            precio = float(venta.get("precio", 0) or 0)
            if cantidad <= 0 or precio <= 0:
                continue
            usable = min(cantidad, cierre.cantidad_cerrada - acumulado)
            acumulado += usable
            importe += usable * precio
            order_ids.append(int(venta.get("order_id", 0) or 0))

        if acumulado <= 0:
            return None, []
        return round(importe / acumulado, 4), order_ids

    def _mensaje_de_cierre(
        self,
        cierre: CierreDetectado,
        causa: str,
        precio_salida: Optional[float],
        pnl: Optional[float],
    ) -> str:
        """Redacta el aviso de Telegram de un cierre automático.

        Args:
            cierre: El cierre detectado.
            causa: Pata por la que salió, según la clasificación.
            precio_salida: Precio medio de salida, si se conoce.
            pnl: P&L realizado, si se pudo calcular.

        Returns:
            El mensaje listo para enviar.
        """
        nombres = {
            "stop_loss": "🛑 stop-loss",
            "profit_target": "🎯 profit target",
            "desconocida": "❔ causa no determinada",
        }
        titulo = "Posición cerrada" if cierre.total else "Posición reducida"

        lineas = [
            f"{'🔴' if (pnl or 0) < 0 else '🟢'} *{titulo}: {cierre.simbolo}*",
            "",
            f"Cerró Interactive Brokers, no el bot: {nombres.get(causa, causa)}.",
            f"Acciones: {int(cierre.cantidad_cerrada)}",
            f"Entrada: ${cierre.precio_entrada:,.2f}",
        ]

        if precio_salida is not None:
            lineas.append(f"Salida: ${precio_salida:,.2f}")
        else:
            lineas.append(
                "Salida: *no se pudo determinar el precio*. El cierre queda "
                "registrado, pero fuera de las métricas para no falsear el win rate."
            )

        if pnl is not None:
            lineas.append(f"P&L realizado: ${pnl:,.2f}")

        if not cierre.total:
            lineas.append(f"Siguen abiertas {int(cierre.cantidad_restante)} acciones.")

        return "\n".join(lineas)

    def barrer_recomendaciones_expiradas(self) -> Dict[str, List[str]]:
        """Registra y depura las recomendaciones que caducaron sin respuesta.

        Una recomendación que nadie aprueba ni descarta simplemente vence. Ese
        silencio es un dato de cumplimiento —dice cuántas señales se dejaron
        pasar— y hasta ahora no se escribía en ninguna parte: el único evento de
        caducidad lo emitía la puerta 4 de ``ejecutar_recomendacion``, o sea
        cuando el usuario SÍ había respondido, solo que tarde.

        La depuración va después del registro y con retraso deliberado. La
        recomendación vencida se conserva un tiempo porque ``/execute`` la usa
        para explicar *por qué* ya no sirve, comparando su precio de referencia
        con el actual. Borrarla al instante degradaría ese mensaje a "no hay
        ninguna recomendación pendiente", que no informa de nada. Pasado el
        periodo de retención la comparación es absurda —en producción quedó una
        de TTWO del 17/08 visible el 26/09, con un precio 40 días viejo— y el
        registro solo estorba en ``/estado``.

        Returns:
            Diccionario con los símbolos cuya caducidad se registró y los
            símbolos cuyo registro se purgó en esta pasada.
        """
        retencion_horas = float(
            self.config.risk.get("recommendations", {}).get(
                "expired_recommendation_retention_hours", 24
            )
        )
        acciones: Dict[str, List[str]] = {"registradas": [], "purgadas": []}
        ahora = ahora_utc()

        for simbolo, recomendacion in self.estado.recomendaciones_pendientes().items():
            if not recomendacion.esta_expirada(ahora):
                continue

            if not recomendacion.expiracion_registrada:
                self.journal.registrar(
                    TipoEvento.RECOMENDACION_EXPIRADA,
                    simbolo=simbolo,
                    cantidad=recomendacion.cantidad,
                    precio=recomendacion.precio_referencia,
                    detalle={
                        "id_recomendacion": recomendacion.id,
                        "ejecutable": recomendacion.ejecutable,
                        "sin_respuesta": True,
                    },
                )
                self.estado.marcar_expiracion_registrada(simbolo)
                acciones["registradas"].append(simbolo)
                logger.info(
                    "La recomendación %s de %s caducó sin respuesta.",
                    recomendacion.id,
                    simbolo,
                )

            generada = desde_iso_utc(recomendacion.generada_utc)
            if generada is None:  # pragma: no cover - defensivo
                continue
            if (ahora - generada).total_seconds() >= retencion_horas * 3600:
                self.estado.eliminar_recomendacion(simbolo)
                acciones["purgadas"].append(simbolo)

        return acciones

    def tarea_periodica(self) -> Dict[str, Any]:
        """Trabajo recurrente del bucle principal.

        Hace tres cosas, en este orden de prioridad:

        1. Repite las alertas críticas pendientes (posición desprotegida,
           discrepancia de cuenta). Va primero porque es lo único que puede
           implicar capital en riesgo ahora mismo.
        2. Detecta posiciones abiertas que perdieron su bracket y lo
           reconstruye.
        3. Evalúa los límites de riesgo.

        Returns:
            Diccionario con lo que se hizo en esta pasada.
        """
        acciones: Dict[str, Any] = {
            "alertas_repetidas": [],
            "protecciones_rehechas": [],
            "cierres_detectados": [],
        }

        # --- 0. Reconciliar posiciones -------------------------------------------
        # Va ANTES que todo lo demás: si el stop o el target acaban de cerrar una
        # posición, el resto de comprobaciones tienen que verla ya cerrada. Si no,
        # se alertaría de que una posición inexistente perdió su protección.
        acciones["cierres_detectados"] = self.reconciliar_posiciones()

        # --- 1. Alertas críticas repetidas ---------------------------------------
        intervalo = int(self.config.telegram.get("critical_alert_repeat_minutes", 5))
        pausa = self.estado.obtener_pausa()

        if pausa.estado == EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA.value:
            ultima = desde_iso_utc(pausa.ultima_alerta_utc)
            if ultima is None or (ahora_utc() - ultima).total_seconds() >= intervalo * 60:
                self._enviar_alerta(f"🚨 Discrepancia de cuenta sin resolver. {pausa.motivo}", True)
                self.estado.marcar_alerta_repetida()
                acciones["alertas_repetidas"].append("discrepancia_cuenta")

        intervalo_proteccion = int(
            self.config.risk.get("protection_orders", {}).get(
                "unprotected_position_alert_interval_minutes", 2
            )
        )
        for simbolo in list(self.executor.posiciones_desprotegidas):
            clave = f"proteccion_fallida:{simbolo}"
            ultima = self.estado.obtener_alerta_repetida(clave)
            if ultima is None or (ahora_utc() - ultima).total_seconds() >= intervalo_proteccion * 60:
                self.executor.alertar_posiciones_desprotegidas()
                self.estado.registrar_alerta_repetida(clave)
                acciones["alertas_repetidas"].append(clave)

        # --- 2. Reconstruir protección perdida ------------------------------------
        if not pausa.bloquea_consultas_de_posiciones:
            simbolos_desprotegidos = set()

            for posicion in self.position_manager.posiciones_sin_proteccion():
                simbolos_desprotegidos.add(posicion.simbolo)
                niveles = self.position_manager.niveles_conocidos(posicion.simbolo)

                if not niveles:
                    self._alertar_sin_niveles(posicion, intervalo_proteccion, acciones)
                    continue

                # Los niveles guardados pueden no corresponder a ESTA posición:
                # podrías haber abierto una posición a mano en IB a un precio muy
                # distinto, o venir de una recomendación anterior. Colocar un
                # stop por encima del precio de entrada lo ejecutaría de
                # inmediato, así que se valida antes de enviarlo.
                #
                # Se valida PARA PROTEGER, no como propuesta de entrada. La
                # posición ya existe: exigirle el ratio riesgo/beneficio mínimo
                # la dejaría desnuda por un criterio de calidad de entrada que ya
                # no aplica. Con el ratio en 4.0 bastaba un fill a 120.36 en vez
                # de 120.00 para que unos niveles propios cayeran a 3.72 y el
                # bracket no se recolocara.
                validacion = self.risk_manager.validar_niveles_para_proteger(
                    posicion.precio_entrada, niveles["stop_loss"], niveles["profit_target"]
                )
                if not validacion.permitido:
                    logger.error(
                        "Los niveles guardados de %s no son válidos para la posición actual: %s",
                        posicion.simbolo,
                        validacion.motivo,
                    )
                    self._alertar_sin_niveles(
                        posicion,
                        intervalo_proteccion,
                        acciones,
                        detalle_extra=(
                            f"El bot sí conserva unos niveles (stop ${niveles['stop_loss']:.2f} / "
                            f"target ${niveles['profit_target']:.2f}) pero NO son válidos para "
                            f"esta posición: {validacion.motivo}"
                        ),
                    )
                    continue

                self.estado.limpiar_alerta_repetida(f"sin_niveles:{posicion.simbolo}")
                self.estado.limpiar_alerta_repetida(f"sin_niveles_desde:{posicion.simbolo}")

                # SEGUNDA CAPA, por la carrera del mismo segundo. La primera —que
                # una protección desconocida no entre en
                # `posiciones_sin_proteccion`— no la cierra sola: la conexión puede
                # caer ENTRE la consulta de órdenes y esta línea. Antes de enviar
                # un bracket, se vuelve a mirar.
                if not self.ib.esta_conectado:
                    logger.warning(
                        "%s parecía sin protección pero IB acaba de desconectarse: "
                        "no se envía ningún bracket hasta poder confirmar las "
                        "órdenes vivas.",
                        posicion.simbolo,
                    )
                    continue

                logger.critical(
                    "Se detectó %s abierta sin protección. Reconstruyendo el bracket.",
                    posicion.simbolo,
                )
                try:
                    proteccion = self.executor.asegurar_proteccion(
                        simbolo=posicion.simbolo,
                        cantidad=abs(posicion.cantidad),
                        precio_entrada=posicion.precio_entrada,
                        stop_loss=niveles["stop_loss"],
                        profit_target=niveles["profit_target"],
                    )
                except Exception:
                    # Si la excepción llega SIN conexión es la desconexión de
                    # siempre —el autorreinicio de las 23:45 UTC—, no un fallo de
                    # protección: aviso normal. Con conexión, sí es un fallo real,
                    # y se relanza para que suba como alerta crítica. Una alerta
                    # crítica que salta por ruido conocido enseña a ignorarlas.
                    if self.ib.esta_conectado:
                        raise
                    logger.warning(
                        "La reconstrucción del bracket de %s falló por desconexión "
                        "de IB; se reintentará en la próxima pasada con conexión.",
                        posicion.simbolo,
                    )
                    continue
                if proteccion.colocada:
                    acciones["protecciones_rehechas"].append(posicion.simbolo)

            # --- 2b. Protección viva pero descuadrada -------------------------
            # NO se reconstruye automáticamente: las órdenes existen, solo que
            # con la cantidad equivocada. Poner un bracket nuevo encima dejaría
            # dos juegos vivos, y cancelar el existente dejaría la posición
            # desnuda por decisión del bot en un estado que ya indica que algo
            # salió mal. Se avisa y decide una persona.
            for posicion in self.position_manager.posiciones_con_proteccion_descuadrada():
                self._alertar_proteccion_descuadrada(posicion, intervalo_proteccion, acciones)

            # Un símbolo que ya no aparece como desprotegido tiene su situación
            # resuelta: se limpia su estado de alerta para que, si volviera a
            # ocurrir, el primer aviso vuelva a salir de inmediato en lugar de
            # quedar silenciado por el throttle anterior.
            for simbolo in self.config.simbolos_habilitados():
                if simbolo not in simbolos_desprotegidos:
                    self.estado.limpiar_alerta_repetida(f"sin_niveles:{simbolo}")
                    self.estado.limpiar_alerta_repetida(f"sin_niveles_desde:{simbolo}")

        # --- 3. Límites de riesgo --------------------------------------------------
        if not pausa.esta_pausado:
            resumen = self.ib.obtener_resumen_cuenta()
            if resumen is not None:
                fecha = ahora_utc().astimezone(self.config.market_timezone).date()
                self.risk_manager.aplicar_limites(resumen, fecha)

        # --- 4. Recomendaciones caducadas -----------------------------------------
        # Va al final y fuera de cualquier guarda de pausa: no toca capital, y una
        # recomendación caduca igual de vencida esté el bot pausado o no.
        acciones["recomendaciones_expiradas"] = self.barrer_recomendaciones_expiradas()

        return acciones
