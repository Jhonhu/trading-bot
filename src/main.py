"""Punto de entrada de trading-bot.service.

Modelo de concurrencia (decisión de diseño importante)
------------------------------------------------------
``ib_insync`` necesita ser dueño del bucle de eventos: es ahí donde procesa los
mensajes de IB, incluidos los avisos de que una orden se ejecutó. Si otra
librería (asyncio de python-telegram-bot, hilos de APScheduler) le disputa ese
bucle, el síntoma no es un crash limpio — es que el bot deja de enterarse de un
fill. Con dinero real, ese fallo es inaceptable.

Por eso el diseño es deliberadamente simple:

* **Hilo principal**: ib_insync y TODA la lógica de trading. Un bucle que llama
  a ``ib.sleep(1)`` para ceder el control al bucle de eventos, y entre ciclo y
  ciclo revisa si toca ejecutar algo.
* **Hilo secundario**: solo hace long-polling HTTP a Telegram y encola los
  comandos recibidos. No toca ib_insync ni el estado de trading.
* **Planificador propio**: en lugar de APScheduler, un chequeo en línea dentro
  del bucle principal. Calcula todo en zona horaria de MERCADO.

Secuencia de arranque
---------------------
1. Cargar y validar configuración (si falla, no se arranca).
2. Configurar logging.
3. Conectar a IBGateway y **validar la cuenta**. Si hay discrepancia al
   arrancar, el bot se REHÚSA a iniciar. No hay modo degradado para esto: un
   bot operando sobre la cuenta equivocada es peor que un bot apagado.
4. Cablear los módulos.
5. Entrar al bucle principal.
"""

from __future__ import annotations

import signal
import sys
import traceback

# OJO con el nombre: este módulo hace `from datetime import ... time ...` más
# abajo, y ese `time` PISA al módulo estándar. Importarlo como `time` a secas
# hacía que `time.sleep` resolviera a `datetime.time.sleep`, que no existe:
#   AttributeError: type object 'datetime.time' has no attribute 'sleep'
# El proceso moría en el primer reintento de conexión y systemd lo reiniciaba.
import time as modulo_tiempo
from datetime import date, datetime, time, timedelta, timezone
from types import FrameType
from typing import Any, Callable, Dict, List, Optional

from src.ai.claude_analyzer import ClaudeAnalyzer
from src.analysis import seguimiento as modulo_seguimiento
from src.analysis.news import NewsAnalyzer
from src.analysis.panorama import Zona
from src.backtest.libro_sombra import LibroSombraStore
from src.broker.connection_state import ConnectionStateStore
from src.broker.ib_integration import IBIntegration
from src.broker.session_monitor import MonitorDeSesion
from src.compliance.compliance_reporter import ComplianceReporter
from src.compliance.performance_reporter import PerformanceReporter
from src.compliance.trade_journal import TradeJournal
from src.config import Config, ConfigError, load_config
from src.data.cache import Cache
from src.heartbeat import Latido
from src.logger_config import get_logger, setup_logging
from src.notifications.telegram import TelegramCommands, TelegramNotifier
from src.risk.pdt_checker import PDTChecker
from src.risk.psychology_checker import PsychologyChecker
from src.risk.risk_manager import RiskManager
from src.timeutils import (
    ahora_mercado,
    ahora_utc,
    desde_iso_utc,
    es_dia_habil_mercado,
    formatear_para_usuario,
    hora_cierre_mercado,
    mercado_abierto,
    parsear_hora,
)
from src.trading.order_executor import OrderExecutor
from src.trading.position_manager import PositionManager
from src.trading.state_store import OrigenPausa, TradingStateStore
from src.trading.strategy import Ciclo, SwingTradingStrategy
from src.trading.trade_controller import TradeController

logger = get_logger(__name__)


class Tarea:
    """Una tarea programada del planificador interno.

    Attributes:
        nombre: Identificador legible, usado en logs.
        accion: Función a ejecutar.
        hora: Hora de mercado a la que debe correr. ``None`` para tareas por
            intervalo.
        dias_semana: Días en que aplica (0=lunes ... 6=domingo). ``None`` = todos.
        cada_minutos: Intervalo en minutos, para tareas recurrentes.
        solo_mercado_abierto: Si solo debe correr con el mercado regular abierto.
        ultima_ejecucion: Última vez que corrió, para no repetirla.
    """

    def __init__(
        self,
        nombre: str,
        accion: Callable[[], None],
        hora: Optional[time] = None,
        dias_semana: Optional[List[int]] = None,
        cada_minutos: Optional[int] = None,
        solo_mercado_abierto: bool = False,
    ) -> None:
        """Inicializa una tarea programada.

        Args:
            nombre: Identificador legible.
            accion: Función sin argumentos a ejecutar.
            hora: Hora de mercado de ejecución.
            dias_semana: Días de la semana en que aplica.
            cada_minutos: Intervalo en minutos para tareas recurrentes.
            solo_mercado_abierto: Restringir al horario regular de mercado.
        """
        self.nombre = nombre
        self.accion = accion
        self.hora = hora
        self.dias_semana = dias_semana
        self.cada_minutos = cada_minutos
        self.solo_mercado_abierto = solo_mercado_abierto
        self.ultima_ejecucion: Optional[datetime] = None
        self._ultimo_dia_ejecutado: Optional[date] = None

    def debe_ejecutarse(self, momento_mercado: datetime, apertura: time, cierre: time) -> bool:
        """Decide si la tarea debe correr en este instante.

        Args:
            momento_mercado: Instante actual YA en zona de mercado.
            apertura: Hora de apertura del mercado.
            cierre: Hora de cierre del mercado.

        Returns:
            ``True`` si toca ejecutarla ahora.
        """
        if self.dias_semana is not None and momento_mercado.weekday() not in self.dias_semana:
            return False

        if self.solo_mercado_abierto and not mercado_abierto(momento_mercado, apertura, cierre):
            return False

        # --- Tareas por intervalo ---
        if self.cada_minutos is not None:
            if self.ultima_ejecucion is None:
                return True
            # En UTC, no en hora de mercado. Python resta dos `datetime` con la
            # MISMA ZoneInfo como horas de reloj, sin mirar el desfase, y la de
            # Nueva York es siempre el mismo objeto (se cachea). En la hora
            # repetida de otoño un minuto real daba -59 y la tarea de seguridad
            # se paraba una hora; en primavera, las largas se adelantaban una.
            transcurrido = (
                momento_mercado.astimezone(timezone.utc)
                - self.ultima_ejecucion.astimezone(timezone.utc)
            ).total_seconds() / 60
            return transcurrido >= self.cada_minutos

        # --- Tareas a hora fija ---
        if self.hora is None:
            return False

        # Solo una vez por día de mercado, aunque el bucle pase varias veces
        # por el mismo minuto.
        if self._ultimo_dia_ejecutado == momento_mercado.date():
            return False

        # Ventana de 5 minutos: si el proceso estaba ocupado justo a la hora
        # exacta, la tarea igual se ejecuta en cuanto quede libre.
        objetivo = momento_mercado.replace(
            hour=self.hora.hour, minute=self.hora.minute, second=0, microsecond=0
        )
        return objetivo <= momento_mercado < objetivo + timedelta(minutes=5)

    def marcar_ejecutada(self, momento_mercado: datetime) -> None:
        """Registra que la tarea acaba de correr.

        Args:
            momento_mercado: Instante de la ejecución, en zona de mercado.
        """
        self.ultima_ejecucion = momento_mercado
        self._ultimo_dia_ejecutado = momento_mercado.date()


class TradingBot:
    """Aplicación completa: cableado, planificación y bucle principal.

    Attributes:
        config: Configuración global.
        ib: Cliente de Interactive Brokers.
        controller: Orquestador de trading.
        telegram: Notificador de Telegram.
        comandos: Receptor de comandos de Telegram.
    """

    def __init__(self, config: Config) -> None:
        """Construye y cablea todos los módulos del sistema.

        Args:
            config: Configuración ya validada.
        """
        self.config = config
        self._corriendo = False
        # Se pone a True en cuanto llega SIGTERM/SIGINT, incluso si el bot
        # todavía no entró al bucle: durante los reintentos de conexión al
        # arrancar, `_corriendo` sigue en False y sin esta bandera el proceso
        # ignoraría un `systemctl stop`.
        self._parar_solicitado = False
        self.tareas: List[Tarea] = []

        # --- Estado persistente ------------------------------------------------
        self.estado = TradingStateStore(config.state_path("trading_state"))
        # Última pasada del panorama y su hora de mercado, para `/panorama
        # SIMBOLO`. En memoria a propósito: el comando NO recalcula (la pasada
        # consulta 16 símbolos a IB en el único hilo del bucle) y tras un
        # reinicio basta esperar a la siguiente pasada.
        self._ultimo_panorama: Optional[Any] = None
        self._ultimo_panorama_en: Optional[datetime] = None
        # Símbolos de `/sigue`: reciben su fila en cada pasada. En memoria a
        # propósito (decisión del 18/11/2026, por coste): un reinicio lo apaga,
        # y el comando lo avisa al activarlo.
        self._simbolos_seguidos: set[str] = set()
        # Marca de vida del bucle. La escribe este proceso y la vigila
        # health-check.service: un bucle colgado no puede detectarse a sí mismo.
        self.latido = Latido(
            config.state_path("heartbeat"),
            intervalo_minimo_segundos=float(
                config.health_check.get("heartbeat_write_interval_seconds", 15)
            ),
        )
        self.estado_conexion = ConnectionStateStore(
            config.state_path("connection_state"),
            int(config.health_check.get("max_disconnection_history", 50)),
        )

        # --- Notificaciones (se crea primero: todo lo demás alerta a través de él)
        self.telegram = TelegramNotifier(config)

        # --- Broker ------------------------------------------------------------
        self.ib = IBIntegration(config)
        # IBGateway se reinicia a diario: una caída de sesión es rutina, no
        # incidente. El monitor decide cuándo deja de serlo.
        self.monitor_sesion = MonitorDeSesion(
            umbral_minutos=float(
                config.interactive_brokers.get("disconnect_alert_minutes", 10)
            )
        )

        # --- Compliance --------------------------------------------------------
        self.journal = TradeJournal(config.state_path("trade_journal"), config.market_timezone)

        # --- Riesgo ------------------------------------------------------------
        self.risk_manager = RiskManager(
            config_riesgo=config.risk,
            config_ia=config.claude_api,
            journal=self.journal,
            ruta_gasto=config.state_path("api_spend"),
            config_broker=config.interactive_brokers,
        )
        self.pdt_checker = PDTChecker(self.journal, config.risk.get("pdt", {}))
        self.psychology_checker = PsychologyChecker(
            self.journal, config.risk.get("psychology", {}), config.market_timezone
        )

        # --- Datos y análisis ---------------------------------------------------
        self.cache = Cache(config.state_path("cache_directory"))
        import os

        self.news = NewsAnalyzer(os.environ.get("FINNHUB_API_KEY", ""), config.news_source)
        # Lista de seguimiento (M-72): precio de Finnhub, nunca de IB. La misma
        # clave que las noticias, con su propio control de ritmo.
        self.fuente_seguimiento = modulo_seguimiento.FuenteFinnhub(
            os.environ.get("FINNHUB_API_KEY", "")
        )
        # Último mensaje periódico por símbolo (cadencia propia, ``cada N``).
        # En memoria: tras un reinicio sale uno en la primera pasada.
        self._seguimiento_ultimos: Dict[str, datetime] = {}
        # BTC y ETH del usuario: API pública del exchange de cripto, sin clave, nunca IB.
        self.fuente_cripto = modulo_seguimiento.FuenteExchangeCripto()
        self.claude = ClaudeAnalyzer(
            config, self.risk_manager, os.environ.get("ANTHROPIC_API_KEY", "")
        )

        # --- Trading -------------------------------------------------------------
        self.position_manager = PositionManager(self.ib, self.estado, config)
        self.executor = OrderExecutor(
            self.ib, config, self.journal, enviar_alerta=self.telegram.enviar
        )
        self.libro_sombra = LibroSombraStore(config.state_path("libro_sombra"))
        self.libro_sombra_variante = LibroSombraStore(
            config.state_path("libro_sombra_variante")
        )
        self.strategy = SwingTradingStrategy(
            config=config,
            ib=self.ib,
            position_manager=self.position_manager,
            risk_manager=self.risk_manager,
            pdt_checker=self.pdt_checker,
            psychology_checker=self.psychology_checker,
            news=self.news,
            claude=self.claude,
            journal=self.journal,
            cache=self.cache,
            libro_sombra=self.libro_sombra,
            libro_sombra_variante=self.libro_sombra_variante,
        )
        self.controller = TradeController(
            config=config,
            ib=self.ib,
            estado=self.estado,
            strategy=self.strategy,
            executor=self.executor,
            position_manager=self.position_manager,
            risk_manager=self.risk_manager,
            pdt_checker=self.pdt_checker,
            journal=self.journal,
            enviar_alerta=self.telegram.enviar,
        )

        # --- Reportes -------------------------------------------------------------
        self.performance = PerformanceReporter(
            config, self.journal, self.risk_manager, self.estado_conexion
        )
        self.compliance = ComplianceReporter(config, self.journal, self.estado)

        # --- Comandos de Telegram ---------------------------------------------------
        # La tabla se guarda además de pasarse: es la única lista de lo que el
        # bot sabe atender, y tenerla a mano permite comprobarla sin levantar el
        # hilo de polling.
        self._comandos = self._construir_manejadores()
        self.comandos = TelegramCommands(
            config=config,
            notifier=self.telegram,
            manejadores=self._comandos,
        )

        self._registrar_tareas()

    # ==================================================================== SETUP
    def _construir_manejadores(self) -> Dict[str, Callable[[List[str]], str]]:
        """Mapea cada comando de Telegram a su función.

        Returns:
            Diccionario ``{comando: función(args) -> respuesta}``.
        """
        return {
            "execute": self._cmd_execute,
            "skip": self._cmd_skip,
            "cerrar": self._cmd_cerrar,
            "cerrar_confirmar": self._cmd_cerrar_confirmar,
            "pausar": self._cmd_pausar,
            "reanudar": self._cmd_reanudar,
            "reanalizar": self._cmd_reanalizar,
            "panorama": self._cmd_panorama,
            "sigue": self._cmd_sigue,
            "seguir": self._cmd_seguir,
            "dejar": self._cmd_dejar,
            "seguimiento": self._cmd_seguimiento,
            "cripto": self._cmd_cripto,
            "pregunta": self._cmd_pregunta,
            "analiza": self._cmd_analiza,
            "health_check": self._cmd_health_check,
            "reconnect_status": self._cmd_reconnect_status,
            "force_check": self._cmd_force_check,
            "health_log": self._cmd_health_log,
            "status": self._cmd_status,
            "ttwo_abierta": self._cmd_ttwo_abierta,
            "ttwo_cerrada": self._cmd_ttwo_cerrada,
            "reporte": self._cmd_reporte,
            "ayuda": self._cmd_ayuda,
            "start": self._cmd_ayuda,
        }

    def _registrar_tareas(self) -> None:
        """Declara todas las tareas programadas del bot.

        Todas las horas se interpretan en zona horaria de MERCADO (New York),
        nunca en la del usuario. Ver docs/TRADING_LOGIC_GUIDE.md.
        """
        planificacion = self.config.scheduling

        self.tareas = [
            # Pre-análisis del viernes: una hora antes del cierre, para que
            # quede margen real de aprobar con /execute y que la orden TIF=DAY
            # alcance a llenarse el mismo viernes.
            Tarea(
                nombre="pre-análisis del viernes",
                accion=lambda: self._ciclo_de_entrada(Ciclo.VIERNES_PREANALISIS),
                hora=parsear_hora(str(planificacion.get("friday_preanalysis_time", "15:00"))),
                dias_semana=[4],
            ),
            # Pre-market del lunes.
            Tarea(
                nombre="pre-market del lunes",
                accion=lambda: self._ciclo_de_entrada(Ciclo.LUNES_PREMARKET),
                hora=parsear_hora(str(planificacion.get("monday_premarket_time", "08:20"))),
                dias_semana=[0],
            ),
            # Monitoreo de posiciones abiertas, solo con mercado abierto.
            Tarea(
                nombre="monitoreo de posiciones",
                accion=self._monitorear,
                cada_minutos=int(self.config.claude_api.get("monitoring_interval_minutes", 30)),
                solo_mercado_abierto=True,
            ),
            # Cancelación explícita de remanentes de entrada antes del cierre.
            Tarea(
                nombre="limpieza de remanentes de entrada",
                accion=self._limpiar_remanentes,
                hora=parsear_hora(str(planificacion.get("entry_remainder_cleanup_time", "15:58"))),
                dias_semana=[0, 1, 2, 3, 4],
            ),
            # Lista de seguimiento (M-72): tarea PROPIA, fuera de la pasada del
            # panorama, así que no toca su huella ni su suelo (M-59). Revisa los
            # umbrales cada 5 min y manda el mensaje cada 30.
            Tarea(
                nombre="lista de seguimiento",
                accion=self._pasada_seguimiento,
                cada_minutos=modulo_seguimiento.REVISION_MINUTOS,
                solo_mercado_abierto=True,
            ),
            Tarea(
                nombre="cierre de la lista de seguimiento",
                accion=self._cierre_seguimiento,
                hora=parsear_hora("16:05"),
                dias_semana=[0, 1, 2, 3, 4],
            ),
            # Cripto (BTC y ETH en el exchange de cripto): cotiza 24/7, así que la revisión
            # corre todos los días a toda hora (decisión del usuario, 13/12).
            # El resumen, solo dos veces al día para no llenar Telegram.
            Tarea(
                nombre="alertas de cripto",
                accion=self._pasada_cripto,
                cada_minutos=modulo_seguimiento.REVISION_MINUTOS,
            ),
            *[
                Tarea(
                    nombre=f"resumen de cripto {hora}",
                    accion=self._resumen_cripto,
                    hora=parsear_hora(hora),
                )
                for hora in modulo_seguimiento.HORAS_RESUMEN_CRIPTO
            ],
            # Reporte semanal de desempeño.
            Tarea(
                nombre="reporte semanal",
                accion=self._reporte_semanal,
                hora=parsear_hora(
                    str(self.config.performance_reporting.get("weekly_report_time", "18:00"))
                ),
                dias_semana=[6],
            ),
            # Registro pasivo de noticias en fin de semana (sin llamar a Claude).
            Tarea(
                nombre="noticias de fin de semana",
                accion=self._noticias_fin_de_semana,
                cada_minutos=240,
                dias_semana=[5, 6],
            ),
            # Trabajo recurrente de seguridad: alertas repetidas, reconstrucción
            # de protección perdida y evaluación de límites de riesgo.
            Tarea(
                nombre="tarea periódica de seguridad",
                accion=self._tarea_periodica,
                cada_minutos=1,
            ),
        ]

    # ================================================================== ARRANQUE
    def arrancar(self) -> bool:
        """Conecta a IB, valida la cuenta y prepara el bot para operar.

        Returns:
            ``True`` si el arranque fue correcto. ``False`` si hubo una
            discrepancia de cuenta o no se pudo conectar — en ambos casos el
            proceso debe terminar sin operar.
        """
        logger.info("=" * 78)
        logger.info(
            "Arrancando trading-bot | modo=%s | símbolos=%s | %s",
            self.config.trading_mode.upper(),
            ", ".join(self.config.simbolos_habilitados()),
            formatear_para_usuario(
                ahora_utc(), self.config.user_timezone, self.config.market_timezone
            ),
        )
        logger.info("=" * 78)

        # --- Conexión y validación de cuenta -----------------------------------
        validacion = self._conectar_con_reintentos()
        if validacion is None:
            logger.info("Arranque abortado antes de establecer la sesión con IBGateway.")
            return False

        if not validacion.coincide:
            # REGLA DURA: discrepancia al arrancar = el bot no arranca.
            # No hay modo degradado. Operar sobre la cuenta equivocada haría
            # que todos los cálculos de riesgo (que son porcentajes del
            # patrimonio) se aplicaran sobre un patrimonio que no es el que se
            # cree, y que las órdenes fueran a parar a otra cuenta.
            mensaje = (
                f"🚨 EL BOT SE REHÚSA A ARRANCAR — discrepancia de cuenta detectada al "
                f"ARRANQUE.\n\n{validacion.mensaje}\n\n"
                f"Qué revisar:\n"
                f"1. TRADING_MODE en el .env del bot (ahora: {self.config.trading_mode})\n"
                f"2. La cuenta realmente logueada en IBGateway (mírala por VNC)\n"
                f"3. Que docker-compose.yml y .env apunten a la MISMA cuenta\n\n"
                f"El proceso va a terminar. Corrige y reinicia con:\n"
                f"sudo systemctl restart trading-bot"
            )
            logger.critical(mensaje)
            self.telegram.enviar(mensaje, critica=True)
            self.ib.desconectar()
            return False

        # --- Estado de pausa heredado de una ejecución anterior -------------------
        pausa = self.estado.obtener_pausa()
        if pausa.esta_pausado:
            logger.warning(
                "El bot arranca con una pausa heredada del estado anterior: %s (%s)",
                pausa.estado,
                pausa.motivo,
            )
            self.telegram.enviar(
                f"ℹ️ El bot se reinició y conserva la pausa que estaba activa:\n"
                f"*{pausa.estado}*\n\n{pausa.motivo}\n\n"
                f"Usa /reanudar cuando corresponda."
            )

        # --- Comandos de Telegram --------------------------------------------------
        self.comandos.iniciar()

        resumen = self.ib.obtener_resumen_cuenta()
        patrimonio = f"${resumen.patrimonio_liquido:,.2f}" if resumen else "no disponible"

        self.telegram.enviar(
            f"✅ *Bot arrancado*\n\n"
            f"Modo: `{self.config.trading_mode}`\n"
            f"Cuenta validada correctamente\n"
            f"Patrimonio: {patrimonio}\n"
            f"Símbolos: {', '.join(self.config.simbolos_habilitados())}\n"
            f"Hora: {formatear_para_usuario(ahora_utc(), self.config.user_timezone, self.config.market_timezone)}\n\n"
            f"Usa /ayuda para ver los comandos."
        )

        self._corriendo = True
        return True

    # ================================================================ BUCLE
    def ejecutar(self) -> None:
        """Bucle principal. Bloquea hasta recibir una señal de parada."""
        apertura = parsear_hora(str(self.config.scheduling.get("market_open", "09:30")))
        cierre_config = parsear_hora(str(self.config.scheduling.get("market_close", "16:00")))

        while self._corriendo:
            try:
                # 1. Ceder el control al bucle de eventos de ib_insync. Sin
                #    esto, el cliente no procesa los mensajes de IB.
                # 0. Marca de vida, ANTES de tocar IB. La posición importa:
                #    si el latido se escribiera al final de la vuelta, una
                #    llamada a IB que se cuelga a mitad de iteración dejaría el
                #    latido fresco de la vuelta anterior y el vigilante no
                #    vería nada. Escribiendo al principio, un bloqueo en
                #    cualquier punto posterior detiene el latido, que es
                #    exactamente la señal que se quiere.
                self.latido.marcar()

                self.ib.dormir(1)

                # 1b. Si llegó SIGTERM mientras dormíamos, salir AQUÍ. El
                #     manejador de la señal corre en este mismo hilo y ya cerró
                #     la conexión; sin este corte, la ejecución vuelve a la
                #     iteración interrumpida y `asegurar_conexion` reconecta
                #     para una sesión que se abandona acto seguido — 20 s de
                #     apagado extra y una validación de cuenta inútil.
                if self._parar_solicitado:
                    break

                # 2. Reconectar si hace falta. Si es una reconexión, dispara la
                #    revalidación de cuenta automáticamente.
                self.ib.asegurar_conexion()

                # 2b. Evaluar la sesión en CADA ciclo, no solo al capturar la
                #     excepción: ib_insync lanza ConnectionError una sola vez
                #     por caída, así que una sesión muerta y silenciosa nunca
                #     llegaría a escalar si solo se mirara en el except.
                self._revisar_sesion()

                # 3. Atender comandos de Telegram. Se ejecutan en el HILO
                #    PRINCIPAL, no en el del poller: así toda la lógica de
                #    trading queda en un solo hilo.
                self.comandos.procesar_pendientes()

                # 4. Tareas programadas.
                momento = ahora_mercado(self.config.market_timezone)
                cierre = hora_cierre_mercado(momento.date(), cierre_config)

                for tarea in self.tareas:
                    if not tarea.debe_ejecutarse(momento, apertura, cierre):
                        continue
                    tarea.marcar_ejecutada(momento)
                    self._ejecutar_tarea(tarea)

            except KeyboardInterrupt:
                logger.info("Interrupción por teclado recibida.")
                self._corriendo = False
            except ConnectionError as error:
                # Caída de la sesión con IBGateway. NO es un error no
                # controlado: IBGateway se reinicia todos los días y el bot
                # reconecta solo en el siguiente ciclo. Solo se escala si la
                # sesión no vuelve (ver MonitorDeSesion).
                self.monitor_sesion.registrar_caida(error)
                self.ib.dormir(5)
            except Exception as error:
                # El bucle NUNCA debe morir por una excepción de una tarea:
                # si muere, se dejan de vigilar las posiciones abiertas.
                logger.exception("Error no controlado en el bucle principal: %s", error)
                self.telegram.enviar(
                    f"⚠️ Error no controlado en el bucle principal: {error}\n\n"
                    f"El bot sigue corriendo. Revisa los logs con:\n"
                    f"`journalctl -u trading-bot -n 100`",
                    critica=True,
                )
                self.ib.dormir(5)

    # Espera entre reintentos de conexión al arrancar, en segundos. Crece y se
    # estabiliza en 5 min: el reinicio de fin de semana de IBKR dura horas, y
    # sondear cada 10 s durante horas no lo acelera.
    ESPERAS_DE_CONEXION_AL_ARRANCAR = (30, 60, 120, 300)

    def _conectar_con_reintentos(self) -> Optional[object]:
        """Conecta con IBGateway insistiendo mientras el fallo sea transitorio.

        Separa dos fallos que antes se trataban igual y no lo son:

        * **IBGateway caído o sin enlace con IBKR**: transitorio. Interactive
          Brokers reinicia sus servidores cada noche y el fin de semana, y en
          esa ventana la sesión de API no llega a establecerse. Terminar el
          proceso aquí es contraproducente: la unidad de systemd tiene
          ``Restart=always``, así que el bot entra en bucle de reinicios y
          manda una alerta crítica en cada vuelta. Medido en producción: una
          cada ~50 segundos, indefinidamente, hasta que IBKR volviera.
        * **Discrepancia de cuenta**: determinista, no se arregla esperando.
          Ese caso sigue terminando el proceso, y se decide en ``arrancar``.

        Avisa **una sola vez** por episodio, y avisa de la recuperación solo si
        avisó de la caída.

        Returns:
            El resultado de la validación de cuenta si se logró conectar, o
            ``None`` si se pidió parar el proceso mientras se reintentaba.
        """
        intento = 0
        aviso_enviado = False

        while not self._parar_solicitado:
            try:
                validacion = self.ib.conectar(es_reconexion=False)
            except ConnectionError as error:
                intento += 1
                indice = min(intento - 1, len(self.ESPERAS_DE_CONEXION_AL_ARRANCAR) - 1)
                espera = self.ESPERAS_DE_CONEXION_AL_ARRANCAR[indice]
                logger.warning(
                    "Intento %s de establecer la sesión con IBGateway fallido. "
                    "Se reintenta en %s s. Detalle: %s",
                    intento,
                    espera,
                    error,
                )

                if not aviso_enviado:
                    aviso_enviado = True
                    self.telegram.enviar(
                        f"🔌 *El bot no puede establecer la sesión con IBGateway*\n\n"
                        f"{error}\n\n"
                        f"El bot NO se rinde: seguirá reintentando (hasta 5 min entre "
                        f"intentos) y avisará cuando lo consiga. No hace falta que "
                        f"reinicies nada.\n\n"
                        f"Las órdenes de protección (stop-loss y profit target, TIF=GTC "
                        f"con vínculo OCA) siguen ACTIVAS en Interactive Brokers.",
                        critica=True,
                    )

                self._esperar(espera)
                continue

            if aviso_enviado:
                self.telegram.enviar(
                    f"✅ *Sesión con IBGateway establecida*\n\n"
                    f"Se consiguió en el intento {intento + 1}. El bot continúa el "
                    f"arranque normalmente.",
                    critica=True,
                )
            return validacion

        return None

    def _esperar(self, segundos: float) -> None:
        """Espera troceando el sueño para poder atender una señal de parada.

        Un ``sleep`` largo de una sola pieza haría que ``systemctl stop`` se
        quedara colgado hasta el SIGKILL.

        Args:
            segundos: Tiempo total a esperar.
        """
        restante = float(segundos)
        while restante > 0 and not self._parar_solicitado:
            modulo_tiempo.sleep(min(1.0, restante))
            restante -= 1.0

    def _revisar_sesion(self) -> None:
        """Notifica una caída de sesión solo si deja de ser rutinaria.

        La política vive en :class:`MonitorDeSesion`; aquí solo se hace la
        entrada/salida. Una caída normal no genera ningún mensaje: las
        protecciones (stop-loss y target, GTC con OCA) están en los servidores
        de IB y siguen cubriendo las posiciones abiertas aunque el bot pierda
        la sesión.
        """
        decision = self.monitor_sesion.evaluar(self.ib.esta_conectado)

        if decision.alertar_caida:
            self.telegram.enviar(
                f"🔌 *Sin sesión con IBGateway*\n\n"
                f"El bot lleva *{decision.minutos_caida:.0f} minutos* sin poder "
                f"reconectar.\n"
                f"Motivo: `{decision.motivo or 'desconocido'}`\n\n"
                f"Las órdenes de protección (stop-loss y profit target, TIF=GTC con "
                f"vínculo OCA) siguen ACTIVAS en Interactive Brokers y protegen tus "
                f"posiciones abiertas.\n"
                f"Lo que el bot NO puede hacer mientras tanto es abrir posiciones "
                f"nuevas ni reconstruir protecciones.",
                critica=True,
            )

        if decision.alertar_recuperacion:
            self.telegram.enviar(
                f"✅ *Sesión con IBGateway restablecida*\n\n"
                f"Estuvo caída {decision.minutos_caida:.0f} minutos. "
                f"El bot vuelve a operar con normalidad.",
                critica=True,
            )

    def _ejecutar_tarea(self, tarea: Tarea) -> None:
        """Ejecuta una tarea aislando sus errores.

        Args:
            tarea: Tarea a ejecutar.
        """
        logger.info("▶ Ejecutando tarea: %s", tarea.nombre)
        try:
            tarea.accion()
        except Exception as error:
            logger.exception("La tarea '%s' falló: %s", tarea.nombre, error)
            self.telegram.enviar(
                f"⚠️ La tarea '{tarea.nombre}' falló: {error}\n\n"
                f"El bot sigue operando. Las protecciones GTC de las posiciones abiertas "
                f"no dependen de esta tarea.",
                critica=True,
            )

    def detener(self, señal: Optional[int] = None, marco: Optional[FrameType] = None) -> None:
        """Detiene el bot de forma ordenada.

        Se registra como manejador de ``SIGTERM`` para que ``systemctl stop``
        cierre limpiamente en vez de matar el proceso a mitad de una operación.

        IMPORTANTE: al detenerse NO se cancela ninguna orden de protección. Las
        órdenes GTC con vínculo OCA siguen vivas en IB y protegen las posiciones
        abiertas aunque el bot esté apagado. Ese es justamente el punto de
        usar GTC.

        Args:
            señal: Número de señal recibida.
            marco: Marco de pila. No se usa; lo exige la firma de ``signal``.
        """
        # Antes del early return: si la señal llega durante los reintentos de
        # conexión del arranque, esta bandera es lo único que corta la espera.
        self._parar_solicitado = True

        if not self._corriendo:
            return

        logger.info("Deteniendo el bot (señal=%s)...", señal)
        self._corriendo = False

        try:
            self.comandos.detener()
        except Exception as error:
            logger.error("Error al detener el receptor de Telegram: %s", error)

        self.telegram.enviar(
            "⏹ *Bot detenido*\n\n"
            "Las órdenes de protección (stop-loss y profit target, TIF=GTC con vínculo OCA) "
            "siguen ACTIVAS en Interactive Brokers y continúan protegiendo tus posiciones "
            "abiertas aunque el bot esté apagado."
        )

        try:
            self.ib.desconectar()
        except Exception as error:
            logger.error("Error al desconectar de IB: %s", error)

    # ============================================================== TAREAS
    def _ciclo_de_entrada(self, ciclo: str) -> None:
        """Corre un ciclo de análisis y envía las recomendaciones.

        Args:
            ciclo: Nombre del ciclo.
        """
        resultados = self.controller.procesar_ciclo(ciclo)

        if not resultados:
            self.telegram.enviar(
                f"ℹ️ Ciclo *{ciclo}* completado sin resultados. "
                f"Puede ser por una pausa activa o porque no se pudo analizar ningún símbolo."
            )
            return

        for resultado in resultados:
            # `notificar=False` lo pone la deduplicación de halt: el bloqueo
            # sigue aplicándose, pero ya se avisó en la transición y repetirlo
            # cada lunes y cada viernes durante una suspensión larga sería ruido.
            if resultado.detalle.get("notificar") is False:
                logger.info(
                    "%s: aviso omitido por deduplicación (ya se notificó la transición).",
                    resultado.simbolo,
                )
                continue
            self.telegram.enviar_resultado_estrategia(resultado)

    def _monitorear(self) -> None:
        """Monitorea las posiciones abiertas y manda el panorama mecánico.

        Hasta el 28/09/2026 esta tarea corría cada 30 minutos y casi siempre se
        quedaba callada: sin posiciones abiertas salía por "no hay posiciones",
        y con posiciones salía por "nada relevante cambió". Solo hablaba cuando
        decidía gastar en Claude. El panorama mecánico llena ese silencio sin
        gastar nada, y por eso va FUERA de las salidas tempranas de arriba.
        """
        resumen_cuenta = self.ib.obtener_resumen_cuenta()
        informe = self.strategy.monitorear_posiciones(resumen_cuenta)

        if not informe.get("monitoreado"):
            logger.info("Monitoreo omitido: %s", informe.get("motivo"))
        else:
            # Los avisos de halt se mandan ANTES de la salida por "nada
            # relevante cambió". Durante un halt el precio está congelado por
            # definición, así que el filtro local siempre concluiría que no hay
            # nada que reportar — y el usuario no se enteraría de que su
            # posición está inmovilizada. El halt es la señal, no el movimiento.
            for aviso in informe.get("avisos_halt", []):
                self.telegram.enviar(aviso["mensaje"], critica=False)

            if informe.get("llamada_ia"):
                self.telegram.enviar_informe_monitoreo(informe)
            else:
                logger.info("Monitoreo sin llamada a Claude: nada relevante cambió.")

        self._enviar_panorama(resumen_cuenta)

    def _enviar_panorama(self, resumen_cuenta: Optional[Any]) -> None:
        """Calcula el panorama mecánico y lo envía solo si algo cambió.

        El cálculo corre en cada pasada; lo que se condiciona es el ENVÍO. Tiene
        que ser así: la huella de esta pasada solo se puede comparar con la
        anterior si esta pasada se calculó.

        El estado se guarda DESPUÉS de enviar. Si se guardara antes y el envío
        fallara, el bot creería haber avisado de un cambio que el usuario nunca
        vio y no volvería a intentarlo hasta el cambio siguiente.

        Args:
            resumen_cuenta: Cifras de la cuenta, para dimensionar los candidatos.
        """
        ajustes = self.config.risk.get("panorama", {})
        if not ajustes.get("enabled", True):
            return

        previo = self.estado.obtener_panorama_enviado()

        # Las zonas del envío anterior alimentan la histéresis. Un valor que ya
        # no exista en el enum (por un cambio de versión) se descarta en vez de
        # reventar: perder la histéresis de un símbolo cuesta un mensaje de más,
        # una excepción aquí dejaría al usuario sin panorama.
        zonas: Dict[str, Zona] = {}
        for simbolo, valor in (previo.get("zonas") or {}).items():
            try:
                zonas[simbolo] = Zona(valor)
            except ValueError:
                logger.debug("Zona desconocida '%s' para %s; se ignora.", valor, simbolo)

        # La duración se mide porque la pasada consulta 16 símbolos a IB y el
        # bucle de tareas es de UN SOLO HILO: mientras el panorama calcula, la
        # tarea periódica de seguridad no corre. Sin este número no hay forma de
        # saber si hay que bajar el timeout, y el 28/09 pedí comprobarlo sin
        # haber dejado manera de verlo.
        comenzo = modulo_tiempo.monotonic()
        panorama = self.strategy.construir_panorama(resumen_cuenta, zonas_conocidas=zonas)
        duracion = modulo_tiempo.monotonic() - comenzo

        if not panorama.filas:
            logger.info("Panorama omitido tras %.1fs: %s", duracion, panorama.motivo)
            return

        # Se guarda ANTES de la huella y el suelo: `/panorama SIMBOLO` debe ver
        # cada pasada, se haya enviado el mensaje o no (M-59).
        self._ultimo_panorama = panorama
        self._ultimo_panorama_en = ahora_mercado(self.config.market_timezone)

        # `/sigue` va aparte del panorama y antes de su huella: es un mensaje
        # propio que no toca cuándo se envía el panorama (M-59). Si falla, se
        # registra y la pasada sigue: el libro sombra y el panorama mandan.
        try:
            self._enviar_seguimiento(panorama, self._ultimo_panorama_en)
        except Exception as error:
            logger.exception("El seguimiento de /sigue falló y se omite: %s", error)

        # El libro sombra se actualiza ANTES de decidir si el panorama se envía,
        # y es deliberado: el envío depende de que algo haya cambiado y de un
        # suelo de cadencia, así que atar la medición a eso dejaría huecos justo
        # en las sesiones tranquilas. La medición no se salta nunca.
        try:
            self.strategy.actualizar_libro_sombra(panorama)
        except Exception as error:
            # El libro es medición, no operación. Si falla se registra y se
            # sigue: perder una pasada de muestra no justifica dejar al usuario
            # sin su panorama.
            logger.exception("El libro sombra falló y se omite esta pasada: %s", error)

        # La variante va en su PROPIO try: un fallo suyo —por ejemplo que el
        # índice no se pueda descargar— no debe llevarse por delante al libro
        # base, que es el que lleva muestra acumulada.
        try:
            self.strategy.actualizar_libro_sombra_variante(panorama)
        except Exception as error:
            logger.exception(
                "La variante del libro sombra falló y se omite esta pasada: %s", error
            )

        huella = panorama.huella()
        resumen = (
            f"{len(panorama.filas)} símbolos, {len(panorama.posiciones)} posiciones, "
            f"{len(panorama.candidatos)} candidatos, {duracion:.1f}s"
        )

        # URGENCIA: una posicion en el stop o sin precio atraviesa la puerta de
        # "nada cambio". Hasta el 22/10/2026 no lo hacia, y por eso este archivo
        # afirmaba un "pasa siempre" que no era siempre: las exenciones viven en
        # `_cadencia_permite_enviar`, que se llama DESPUES de este `return`, asi
        # que una posicion tres pasadas seguidas en JUNTO_AL_STOP se quedaba
        # callada porque su huella no se movia.
        #
        # Why NO se salta tambien el suelo de cadencia: sin el suelo, una
        # posicion parada junto a su stop mandaria un mensaje cada 30 minutos
        # —48 al dia—, que es exactamente la molestia para la que el suelo
        # existe. El salto del suelo sigue reservado a que algo haya cambiado de
        # verdad; esto solo convierte el silencio en un LATIDO de 90 minutos.
        urgentes = panorama.posiciones_en_peligro or panorama.posiciones_sin_precio

        if ajustes.get("send_only_on_change", True) and huella == previo.get("huella"):
            if not urgentes:
                logger.info(
                    "Panorama sin cambios (huella %s): %s. No se envía.", huella, resumen
                )
                return
            logger.info(
                "Panorama sin cambios (huella %s) pero HAY URGENCIA (%s): %s. "
                "Se reevalúa la cadencia.",
                huella,
                ", ".join(fila.simbolo for fila in urgentes),
                resumen,
            )

        # Qué cambió, símbolo por símbolo. La huella es un hash y no se puede
        # diferenciar: el 29/09/2026 el panorama se envió en 10 de 13 pasadas y
        # no había forma de saber qué campo se movía.
        cambios = panorama.diferencias(previo.get("claves") or {})
        logger.info(
            "Panorama CAMBIÓ (huella %s -> %s): %s. Cambios: %s",
            previo.get("huella") or "ninguna",
            huella,
            resumen,
            "; ".join(cambios) if cambios else "(ninguno visible: revisar la huella)",
        )

        if not self._cadencia_permite_enviar(
            panorama, previo, ajustes, huella_cambio=huella != previo.get("huella")
        ):
            return

        if not self.telegram.enviar_panorama(
            panorama, int(ajustes.get("max_candidates_shown", 6))
        ):
            logger.warning("El panorama no se pudo enviar; no se registra como enviado.")
            return

        self.estado.guardar_panorama_enviado(
            huella,
            {fila.simbolo: fila.zona.value for fila in panorama.filas if fila.zona},
            panorama.claves_legibles(),
        )
        logger.info("Panorama ENVIADO (huella %s).", huella)

    def _cadencia_permite_enviar(
        self,
        panorama: Any,
        previo: Dict[str, Any],
        ajustes: Dict[str, Any],
        huella_cambio: bool = True,
    ) -> bool:
        """Aplica el suelo de minutos entre envíos, con una exención.

        Es una red, no el arreglo de fondo. El 29/09/2026 la huella cambió en 10
        de 13 pasadas, así que la cadencia efectiva acabó siendo la del reloj —
        justo lo que el diseño quería evitar. Hasta saber qué campo se mueve,
        esto acota el daño.

        EXENCIÓN: una posición abierta en el stop o junto a él pasa siempre.
        Retrasar ese aviso cuesta dinero, y es el único caso en que la urgencia
        gana al ruido. El suelo protege de la molestia, no de la pérdida.

        El estado NO se actualiza cuando se frena, y es a propósito: el cambio
        sigue pendiente de contar, así que el primer envío pasado el suelo lo
        incluirá en lugar de haberlo perdido.

        Args:
            panorama: El panorama recién calculado.
            previo: Lo que se guardó del envío anterior.
            ajustes: El bloque ``panorama`` de la configuración.

        Returns:
            ``True`` si se puede enviar.
        """
        suelo = float(ajustes.get("min_minutes_between_sends", 0))
        if suelo <= 0:
            return True

        enviado = desde_iso_utc(previo.get("enviado_utc"))
        if enviado is None:
            return True

        minutos = (ahora_utc() - enviado).total_seconds() / 60
        if minutos >= suelo:
            return True

        # Las exenciones saltan el SUELO, y eso solo se justifica cuando hay algo
        # nuevo que contar. Con la huella igual estamos en el latido: se envia si
        # el suelo ya se cumplio, y se calla si no. Sin esta condicion, el latido
        # saldria en cada pasada y el suelo dejaria de existir.
        if not huella_cambio:
            logger.info(
                "Suelo de cadencia (%.0f min) NO cumplido y la huella no cambió: "
                "el latido de urgencia espera.",
                suelo,
            )
            return False

        urgentes = panorama.posiciones_en_peligro
        if urgentes:
            logger.info(
                "Suelo de cadencia (%.0f min) EXIMIDO: %s en el stop o junto a él.",
                suelo,
                ", ".join(f"{fila.simbolo} ({fila.zona.value})" for fila in urgentes),
            )
            return True

        # Una posicion cuyo precio no se pudo leer EXIME tambien, y es el
        # arreglo del 21/10/2026: la zona se calcula desde el precio, asi que
        # sin precio la fila sale de `posiciones_en_peligro` y la exencion de
        # arriba no puede dispararse. El estado que desarmaba la alarma era el
        # alarmante. Conservador por construccion: solo puede producir mas
        # avisos, nunca menos.
        ciegas = panorama.posiciones_sin_precio
        if ciegas:
            logger.info(
                "Suelo de cadencia (%.0f min) EXIMIDO: sin precio para %s, "
                "con posicion abierta. No se sabe si esta junto al stop.",
                suelo,
                ", ".join(fila.simbolo for fila in ciegas),
            )
            return True

        cartera = panorama.cambios_de_cartera(previo.get("claves") or {})
        if cartera:
            logger.info(
                "Suelo de cadencia (%.0f min) EXIMIDO: cambió la cartera (%s).",
                suelo,
                ", ".join(cartera),
            )
            return True

        logger.info(
            "Panorama frenado por el suelo de cadencia: %.0f de %.0f min desde el último "
            "envío, sin cambios de cartera y sin posiciones junto al stop. El cambio sigue "
            "pendiente y entrará en el próximo envío.",
            minutos,
            suelo,
        )
        return False

    def _limpiar_remanentes(self) -> None:
        """Cancela los remanentes de órdenes de entrada TIF=DAY antes del cierre."""
        pausa = self.estado.obtener_pausa()
        if pausa.bloquea_consultas_de_posiciones:
            logger.warning("Limpieza de remanentes omitida: %s", pausa.motivo)
            return

        cancelados = self.executor.cancelar_remanentes_de_entrada()
        if not cancelados:
            return

        self.telegram.enviar(
            f"🧹 Se cancelaron los remanentes no llenados de las órdenes de entrada de: "
            f"{', '.join(cancelados)}.\n\n"
            f"Esto NO afecta a las órdenes de protección: la parte que sí se ejecutó "
            f"conserva su bracket GTC con vínculo OCA."
        )

    def _reporte_semanal(self) -> None:
        """Genera y envía el reporte semanal de desempeño."""
        if not self.config.performance_reporting.get("weekly_report_enabled", True):
            return

        reporte = self.performance.generar_reporte_semanal(
            resumen_cuenta=self.ib.obtener_resumen_cuenta()
        )
        self.telegram.enviar(reporte.como_mensaje())

        # La auditoría de cumplimiento va junto al reporte de desempeño, pero
        # separada: responden preguntas distintas. Una semana rentable en la que
        # una posición quedó sin bracket es una semana en la que el sistema falló.
        cumplimiento = self.compliance.reporte_semanal()
        self.telegram.enviar(
            cumplimiento.como_mensaje(), critica=bool(cumplimiento.hallazgos_criticos)
        )

    def _noticias_fin_de_semana(self) -> None:
        """Registra pasivamente las noticias del fin de semana."""
        if not self.config.news_source.get("weekend_passive_logging", True):
            return

        resumenes = self.news.registro_pasivo_fin_de_semana(self.config.simbolos_habilitados())
        decision = self.strategy.filtro.evaluar_fin_de_semana(resumenes)

        if decision.motivos:
            # Dice lo que de verdad pasa. Hasta el 25/10/2026 prometía que "el
            # contexto se incluirá en el análisis del lunes", y nada lo guardaba:
            # el lunes las noticias se vuelven a pedir con su propia ventana.
            horas = int(self.config.news_source.get("lookback_hours", 48))
            self.telegram.enviar(
                "📰 *Noticias críticas en fin de semana*\n\n"
                + "\n".join(f"• {motivo}" for motivo in decision.motivos[:8])
                + "\n\nNo se llamó a Claude (es fin de semana). Este aviso NO se guarda: "
                f"el lunes el bot vuelve a pedir las noticias de las últimas {horas} h, "
                "así que lo de antes de esa ventana no llega al análisis. "
                "\"CRITICAL\" sale de palabras clave: revisa los titulares.",
                critica=False,
            )

    def _tarea_periodica(self) -> None:
        """Ejecuta el trabajo recurrente de seguridad del orquestador."""
        self.controller.tarea_periodica()

    # ============================================================= COMANDOS
    def _cmd_execute(self, args: List[str]) -> str:
        """Maneja ``/execute [SIMBOLO]``.

        Args:
            args: Argumentos del comando.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return "Uso: `/execute NVDA`"
        resultado = self.controller.ejecutar_recomendacion(args[0])
        prefijo = "✅" if resultado.aceptada else "❌"
        return f"{prefijo} {resultado.mensaje}"

    def _cmd_skip(self, args: List[str]) -> str:
        """Maneja ``/skip [SIMBOLO]``.

        Args:
            args: Argumentos del comando.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return "Uso: `/skip NVDA`"
        return f"⏭ {self.controller.rechazar_recomendacion(args[0])}"

    def _cmd_cerrar(self, args: List[str]) -> str:
        """Maneja ``/cerrar <SÍMBOLO>`` (primer paso, no ejecuta nada).

        Args:
            args: El símbolo a cerrar.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return (
                "❌ Falta el símbolo. Uso: `/cerrar NVDA`\n\n"
                "El símbolo es obligatorio a propósito: cerrar liquida la posición entera."
            )
        simbolo, rechazo = self._simbolo_vigilado(args[0])
        if simbolo is None:
            return rechazo
        return self.controller.cerrar_posicion_manual(simbolo).mensaje

    def _cmd_cerrar_confirmar(self, args: List[str]) -> str:
        """Maneja ``/cerrar_confirmar <SÍMBOLO>`` (segundo paso, ejecuta).

        Args:
            args: El símbolo a cerrar.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return "❌ Falta el símbolo. Uso: `/cerrar_confirmar NVDA`"
        simbolo, rechazo = self._simbolo_vigilado(args[0])
        if simbolo is None:
            return rechazo
        return self.controller.confirmar_cierre_manual(simbolo).mensaje

    def _simbolo_vigilado(self, argumento: str) -> tuple[Optional[str], str]:
        """Valida que el argumento sea un símbolo que el bot gestione.

        El rechazo nombra el símbolo recibido en vez de repetir el uso del
        comando: quien teclea ``/cerrar AAPL`` no se ha equivocado de sintaxis,
        se ha equivocado de bot, y un "falta el símbolo" ahí solo le haría
        volver a escribir lo mismo.

        Args:
            argumento: Primer argumento del comando, tal como llegó.

        Returns:
            ``(ticker en mayúsculas, "")`` si el bot lo vigila; ``(None,
            motivo)`` si no.
        """
        simbolo = argumento.upper()
        habilitados = self.config.simbolos_habilitados()
        if simbolo not in habilitados:
            # No es una restricción de comodidad. Cerrar arranca por retirar las
            # protecciones, y de una posición ajena el bot no conoce los
            # niveles: si la venta luego fallara, no tendría con qué reconstruir
            # el bracket y dejaría desnudo algo que ni siquiera abrió.
            return None, (
                f"❌ El bot no vigila {simbolo}. Símbolos habilitados: "
                f"{', '.join(habilitados)}.\n\n"
                "Una posición que el bot no gestiona hay que cerrarla desde IB: "
                "de ella no conoce los niveles con los que restaurar la "
                "protección si la venta fallara a medias."
            )
        return simbolo, ""

    def _cmd_pausar(self, args: List[str]) -> str:
        """Maneja ``/pausar`` (kill switch).

        Args:
            args: Argumentos del comando (no se usan).

        Returns:
            Respuesta para el usuario.
        """
        pausa = self.estado.obtener_pausa()
        if pausa.bloquea_consultas_de_posiciones:
            return (
                "⚠️ El bot ya está en `pausado_por_discrepancia_cuenta`. Ese estado NO se "
                "resuelve con /pausar: primero corrige la cuenta conectada en IBGateway "
                "(por VNC) y después usa /reanudar."
            )

        resultado = self.controller.activar_pausa_manual(
            motivo="Kill switch activado manualmente por el usuario.",
            origen=OrigenPausa.USUARIO,
        )
        return f"🛑 *Bot pausado*\n\n{resultado.mensaje}"

    def _cmd_reanudar(self, args: List[str]) -> str:
        """Maneja ``/reanudar``.

        Args:
            args: Argumentos del comando (no se usan).

        Returns:
            Respuesta para el usuario.
        """
        return f"▶️ {self.controller.reanudar()}"

    def _cmd_reanalizar(self, args: List[str]) -> str:
        """Maneja ``/reanalizar [SIMBOLO]``, con throttle.

        Args:
            args: Argumentos del comando.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return "Uso: `/reanalizar NVDA`"

        permitido, mensaje, resultado = self.controller.reanalizar(args[0].upper())
        if not permitido:
            return f"⏳ {mensaje}"

        if resultado is not None and resultado.recomendacion is not None:
            self.telegram.enviar_resultado_estrategia(resultado)
            return f"🔄 {mensaje}"

        detalle = resultado.motivo_sin_recomendacion if resultado else ""
        bloqueos = "\n".join(f"• {b}" for b in (resultado.bloqueos if resultado else []))
        return f"🔄 {mensaje}\n\n{detalle}\n{bloqueos}".strip()

    def _cmd_pregunta(self, args: List[str]) -> str:
        """Maneja ``/pregunta <texto>``: duda de trading, sin símbolo ni datos.

        No pasa por ninguna puerta de trading porque no produce nada que se
        pueda ejecutar. La única puerta que sí aplica es el sub-presupuesto, y la
        comprueba ``ClaudeAnalyzer.consultar`` por dentro.

        Args:
            args: Palabras del texto de la pregunta.

        Returns:
            Respuesta para el usuario.
        """
        pregunta = " ".join(args).strip()
        if not pregunta:
            return (
                "Uso: `/pregunta ¿por qué un stop-loss no garantiza el precio?`\n\n"
                "Para un símbolo concreto usa `/analiza SIMBOLO`."
            )

        maximo = int(
            (self.config.claude_api.get("manual_queries", {}) or {}).get(
                "max_question_chars", 500
            )
        )
        if len(pregunta) > maximo:
            return (
                f"La pregunta tiene {len(pregunta)} caracteres y el tope son {maximo}. "
                f"El límite acota el gasto de entrada, que se paga por token."
            )

        respuesta = self.claude.consultar(pregunta)
        self._registrar_consulta_manual("pregunta", None, pregunta, respuesta)
        return self.telegram.formatear_consulta(respuesta)

    def _cmd_analiza(self, args: List[str]) -> str:
        """Maneja ``/analiza <SÍMBOLO>`` para un símbolo fuera del universo.

        Los símbolos que **sí** están en el universo se mandan a
        ``/reanalizar``, que pasa por todas las puertas y sí puede generar una
        recomendación ejecutable. Tener dos caminos para lo mismo, uno con
        puertas y otro sin ellas, sería el peor resultado posible de este
        comando.

        Args:
            args: Argumentos del comando.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return "Uso: `/analiza AAPL` — para un símbolo que NO esté en el universo del bot."

        simbolo = args[0].upper().strip()
        if not simbolo.isalpha() or len(simbolo) > 6:
            return f"`{simbolo[:20]}` no parece un ticker."

        if simbolo in self.config.simbolos_habilitados():
            return (
                f"{simbolo} SÍ está en el universo del bot, así que usa `/reanalizar {simbolo}`.\n\n"
                f"Ese camino pasa por confluencia, riesgo, PDT y psicología, y puede generar "
                f"una recomendación que `/execute` ejecute de verdad. `/analiza` es solo "
                f"informativo y existe para los símbolos que el bot no puede operar."
            )

        if not self.ib.esta_conectado:
            return "Sin sesión con IBGateway: no puedo pedir precio ni velas para analizar nada."

        datos = self.strategy.datos_de_simbolo_externo(simbolo)
        pregunta = (
            f"Analiza {simbolo} con los datos de abajo. Di si el setup encaja o no con los "
            f"criterios del sistema y por qué. Menciona el riesgo principal que ves."
        )
        respuesta = self.claude.consultar(pregunta, contexto=datos)
        self._registrar_consulta_manual("analiza", simbolo, pregunta, respuesta)
        return self.telegram.formatear_consulta(respuesta, datos=datos)

    def _registrar_consulta_manual(
        self,
        comando: str,
        simbolo: Optional[str],
        pregunta: str,
        respuesta: Any,
    ) -> None:
        """Deja constancia de una consulta manual en la bitácora.

        Usa el tipo ``CONSULTA_MANUAL`` y **nunca** ``ANALISIS_DE_ENTRADA``: la
        muestra de análisis de entrada existe para medir si Claude aporta sobre
        el filtro mecánico en decisiones de entrada, y una pregunta sobre un
        símbolo que el bot no puede operar contaminaría esa medición.

        Se registra también cuando la consulta fue rechazada: saber cuántas veces
        se topó con el límite es parte de saber si el límite está bien puesto.

        Args:
            comando: ``"pregunta"`` o ``"analiza"``.
            simbolo: Ticker consultado, si lo hubo.
            pregunta: Texto enviado, recortado al registrar.
            respuesta: La ``RespuestaConsulta`` devuelta.
        """
        from src.compliance.trade_journal import TipoEvento

        try:
            self.journal.registrar(
                TipoEvento.CONSULTA_MANUAL,
                simbolo=simbolo or "",
                detalle={
                    "comando": comando,
                    "pregunta": pregunta[:200],
                    "exitosa": respuesta.exitosa,
                    "motivo": respuesta.motivo[:200],
                    "modelo": respuesta.modelo_usado,
                    "costo_usd": round(respuesta.costo_usd, 5),
                    "tokens_entrada": respuesta.tokens_entrada,
                    "tokens_salida": respuesta.tokens_salida,
                    "restante_usd": round(respuesta.restante_usd, 4),
                    "ejecutable": False,
                },
            )
        except Exception as error:
            # Un fallo al registrar no debe tragarse la respuesta que el usuario
            # ya pagó: se avisa en el log y se sigue.
            logger.error("No se pudo registrar la consulta manual: %s", error)

    def _cmd_health_check(self, args: List[str]) -> str:
        """Maneja ``/health_check``: conexión IB + estado de pausa.

        Lee los DOS archivos de estado para que no haya que ejecutar dos
        comandos distintos para saber si todo está bien. Esto no implica que
        health-check.service conozca el estado de pausa: es este comando el que
        consulta ambos archivos al construir la respuesta.

        Args:
            args: Argumentos del comando (no se usan).

        Returns:
            Respuesta para el usuario.
        """
        return self.telegram.formatear_health_check(
            self.estado_conexion.leer(), self.estado.obtener_pausa(), self.ib.esta_conectado
        )

    def _cmd_reconnect_status(self, args: List[str]) -> str:
        """Maneja ``/reconnect_status``.

        Args:
            args: Argumentos del comando (no se usan).

        Returns:
            Respuesta para el usuario.
        """
        return self.telegram.formatear_reconnect_status(self.estado_conexion.leer())

    def _cmd_force_check(self, args: List[str]) -> str:
        """Maneja ``/force_check``: verificación inmediata de conexión.

        Args:
            args: Argumentos del comando (no se usan).

        Returns:
            Respuesta para el usuario.
        """
        from health_check import VerificadorConexion

        verificador = VerificadorConexion(self.config)
        resultado = verificador.verificar()

        return (
            f"🔍 *Verificación forzada*\n\n"
            f"Container Docker: {'✅ Up' if resultado.docker_ok else '❌ caído'}\n"
            f"Puerto 4001 (TCP): {'✅ responde' if resultado.socket_ok else '❌ no responde'}\n"
            f"Sesión del bot con IB: {'✅ conectada' if self.ib.esta_conectado else '❌ desconectada'}\n\n"
            f"{resultado.detalle}"
        )

    def _cmd_health_log(self, args: List[str]) -> str:
        """Maneja ``/health_log``: últimas 10 desconexiones.

        Args:
            args: Argumentos del comando (no se usan).

        Returns:
            Respuesta para el usuario.
        """
        return self.telegram.formatear_health_log(self.estado_conexion.ultimas_desconexiones(10))

    def _cmd_panorama(self, args: List[str]) -> str:
        """Maneja ``/panorama SIMBOLO``: un símbolo de la última pasada.

        No recalcula nada ni llama a Claude: lee la pasada que el panorama ya
        hizo (cada 30 min en sesión). Así no añade peticiones a IB ni bloquea
        el bucle, y responde aunque el panorama no se haya enviado por la
        huella o el suelo de 90 minutos.

        Args:
            args: ``[SIMBOLO]``.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return "Uso: `/panorama NVDA`"

        simbolo = args[0].upper()
        if self._ultimo_panorama is None or self._ultimo_panorama_en is None:
            # "No hay pasada" no es "el símbolo no existe": se dice cuál es.
            return (
                "Todavía no hay una pasada del panorama desde el último arranque. "
                "Corre cada 30 minutos en sesión de mercado; prueba después de la siguiente."
            )

        fila = next(
            (f for f in self._ultimo_panorama.filas if f.simbolo == simbolo), None
        )
        if fila is None:
            vigilados = ", ".join(f.simbolo for f in self._ultimo_panorama.filas)
            return (
                f"{simbolo} no está entre los símbolos que vigila el panorama.\n\n"
                f"Vigilados: {vigilados}.\n"
                f"Para uno de fuera usa `/analiza {simbolo}`."
            )

        return self.telegram.formatear_fila_panorama(fila, self._ultimo_panorama_en)

    def _enviar_seguimiento(self, panorama: Any, momento: datetime) -> None:
        """Envía la fila de cada símbolo de ``/sigue`` tras una pasada.

        Args:
            panorama: La pasada recién calculada.
            momento: Su hora de mercado.
        """
        if not self._simbolos_seguidos:
            return
        filas = {fila.simbolo: fila for fila in panorama.filas}
        for simbolo in sorted(self._simbolos_seguidos):
            fila = filas.get(simbolo)
            if fila is None:
                # Un símbolo que dejó de vigilarse no se calla en silencio.
                self.telegram.enviar(
                    f"/sigue {simbolo}: no aparece en esta pasada del panorama."
                )
                continue
            self.telegram.enviar(self.telegram.formatear_fila_panorama(fila, momento))

    def _cmd_sigue(self, args: List[str]) -> str:
        """Maneja ``/sigue SIMBOLO``, ``/sigue off`` y ``/sigue``.

        Activa el envío de la fila del símbolo en cada pasada del panorama
        (cada 30 min en sesión). Sin argumentos dice qué se está siguiendo.

        Args:
            args: ``[SIMBOLO]``, ``["off"]`` o vacío.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            if not self._simbolos_seguidos:
                return "No sigues ningún símbolo. Uso: `/sigue NVDA` (y `/sigue off` para parar)."
            return "Sigues: " + ", ".join(sorted(self._simbolos_seguidos)) + "."

        if args[0].lower() == "off":
            antes = ", ".join(sorted(self._simbolos_seguidos)) or "ninguno"
            self._simbolos_seguidos.clear()
            return f"Seguimiento apagado (seguías: {antes})."

        simbolo = args[0].upper()
        if self._ultimo_panorama is not None and simbolo not in {
            fila.simbolo for fila in self._ultimo_panorama.filas
        }:
            return (
                f"{simbolo} no está entre los símbolos que vigila el panorama, así que "
                f"no habría nada que enviarte. Para uno de fuera usa `/analiza {simbolo}`."
            )

        self._simbolos_seguidos.add(simbolo)
        return (
            f"👀 Siguiendo *{simbolo}*: te llegará su fila en cada pasada del panorama "
            f"(cada 30 min en sesión, sin IA). `/sigue off` para parar.\n\n"
            f"_Se apaga si el bot se reinicia; vuelve a escribir `/sigue {simbolo}`._"
        )

    # ======================================================= LISTA DE SEGUIMIENTO
    def _pasada_seguimiento(self, ahora: Optional[datetime] = None) -> None:
        """Revisa los umbrales de la lista de seguimiento y, cada 30 min, manda el mensaje.

        No toca IB, ni la estrategia, ni el panorama, ni a Claude (M-72): solo
        Finnhub, ``trading_state.json`` y Telegram.

        Args:
            ahora: Instante de la pasada (pruebas); por omisión, ahora.
        """
        lista = self.estado.leer_lista_seguimiento()
        if not lista:
            return
        zona_mercado = self.config.market_timezone
        ahora = ahora or ahora_mercado(zona_mercado)
        resultado = modulo_seguimiento.hacer_pasada(
            lista, self.fuente_seguimiento, ahora, zona_mercado
        )

        alertas = {simbolo: texto for simbolo, _zona, texto in resultado.alertas}
        for lectura in resultado.lecturas:
            simbolo = lectura.seguido.simbolo
            zona = lectura.zona()
            # Sin dato la zona es desconocida y NO se mueve: "no pude
            # preguntar" no rearma ni dispara la alerta.
            if zona is None or zona == lectura.seguido.zona_alerta:
                continue
            if simbolo in alertas:
                # La zona se guarda solo si la alerta salió: si Telegram falla,
                # se reintenta en la pasada siguiente en vez de perderla.
                if self.telegram.enviar(alertas[simbolo]):
                    self.estado.guardar_zona_alerta(simbolo, zona)
            else:
                self.estado.guardar_zona_alerta(simbolo, zona)
        self._aplicar_eventos_seguimiento(resultado)

        # Mensaje periódico: cada símbolo con su cadencia; los de
        # ``solo-alertas`` no entran. Los que tocan a la vez van en un mensaje.
        tocan = []
        for lectura in resultado.lecturas:
            seguido = lectura.seguido
            if seguido.solo_alertas:
                continue
            ultimo = self._seguimiento_ultimos.get(seguido.simbolo)
            if ultimo is None or (
                ahora.astimezone(timezone.utc) - ultimo.astimezone(timezone.utc)
            ) >= timedelta(minutes=seguido.cadencia()):
                tocan.append(lectura)
        if tocan:
            texto = modulo_seguimiento.formatear_mensaje("Seguimiento", tocan, ahora, zona_mercado)
            if self.telegram.enviar(texto):
                for lectura in tocan:
                    self._seguimiento_ultimos[lectura.seguido.simbolo] = ahora

    def _aplicar_eventos_seguimiento(self, resultado: Any) -> None:
        """Persiste lo silencioso y manda los avisos del bloque de ETF.

        Cada aviso guarda su marca solo si salió: si Telegram falla, se
        reintenta en la pasada siguiente en vez de perderse.

        Args:
            resultado: ``ResultadoPasada`` de ``hacer_pasada``.
        """
        for simbolo, campos in resultado.actualizaciones.items():
            self.estado.actualizar_seguido(simbolo, campos)
        for evento in resultado.eventos:
            if self.telegram.enviar(evento.texto):
                self.estado.actualizar_seguido(evento.simbolo, evento.campos)

    def _cierre_seguimiento(self, ahora: Optional[datetime] = None) -> None:
        """Manda el cierre de cada símbolo seguido (~16:05 NY, días hábiles).

        Args:
            ahora: Instante (pruebas); por omisión, ahora.
        """
        lista = self.estado.leer_lista_seguimiento()
        zona_mercado = self.config.market_timezone
        ahora = ahora or ahora_mercado(zona_mercado)
        if not lista or not es_dia_habil_mercado(ahora.date()):
            return
        resultado = modulo_seguimiento.hacer_pasada(
            lista, self.fuente_seguimiento, ahora, zona_mercado, cierre=True
        )
        # Solo lo silencioso (sesión contada, rango del día): los avisos son
        # de la pasada en sesión, no del cierre.
        for simbolo, campos in resultado.actualizaciones.items():
            self.estado.actualizar_seguido(simbolo, campos)
        self.telegram.enviar(
            modulo_seguimiento.formatear_mensaje(
                "Cierre del seguimiento", resultado.lecturas, ahora, zona_mercado, detalle=True
            )
        )

    def _pasada_cripto(self, ahora: Optional[datetime] = None) -> None:
        """Revisa los avisos en pesos de BTC/ETH (cada 5 min, 24/7).

        Solo exchange de cripto, ``trading_state.json`` y Telegram: ni IB, ni Claude, ni el
        panorama.

        Args:
            ahora: Instante (pruebas); por omisión, ahora.
        """
        lista = self.estado.leer_cripto_seguida()
        if not lista:
            return
        zona_mercado = self.config.market_timezone
        ahora = ahora or ahora_mercado(zona_mercado)
        resultado = modulo_seguimiento.hacer_pasada_cripto(
            lista, self.fuente_cripto, ahora, zona_mercado
        )
        alertas = {simbolo: texto for simbolo, _zona, texto in resultado.alertas}
        for lectura in resultado.lecturas:
            simbolo = lectura.cripto.simbolo
            zona = lectura.zona()
            if zona is None or zona == lectura.cripto.zona_alerta:
                continue
            if simbolo in alertas:
                # Se guarda solo si salió: si Telegram falla, se reintenta.
                if self.telegram.enviar(alertas[simbolo]):
                    self.estado.guardar_zona_cripto(simbolo, zona)
            else:
                self.estado.guardar_zona_cripto(simbolo, zona)

    def _resumen_cripto(self, ahora: Optional[datetime] = None) -> None:
        """Manda el resumen de las cripto (09:00 y 21:00 NY, todos los días).

        Args:
            ahora: Instante (pruebas); por omisión, ahora.
        """
        lista = self.estado.leer_cripto_seguida()
        if not lista:
            return
        zona_mercado = self.config.market_timezone
        ahora = ahora or ahora_mercado(zona_mercado)
        resultado = modulo_seguimiento.hacer_pasada_cripto(
            lista, self.fuente_cripto, ahora, zona_mercado
        )
        self.telegram.enviar(
            modulo_seguimiento.formatear_mensaje_cripto(
                "Tus cripto", resultado.lecturas, ahora, zona_mercado
            )
        )

    def _cmd_cripto(self, args: List[str]) -> str:
        """Maneja ``/cripto``: la lista, alta/cambio de una, o ``/cripto BTC off``.

        Args:
            args: Vacío para ver la lista; ``SIMBOLO off`` para quitarla; si no,
                símbolo, costo total en pesos, ``xCANTIDAD`` y avisos en pesos.

        Returns:
            Respuesta para el usuario.
        """
        uso = (
            "Uso: `/cripto BTC 1859.30 x0.002 -200 +300` (lo que pagaste en total, "
            "cuánto compraste, y avisar si pierdes 200 o ganas 300 pesos). "
            "`/cripto` sola muestra tus cripto; `/cripto BTC off` la quita."
        )
        zona_mercado = self.config.market_timezone
        if not args:
            lista = self.estado.leer_cripto_seguida()
            if not lista:
                return f"No sigues ninguna cripto.\n\n{uso}"
            ahora = ahora_mercado(zona_mercado)
            resultado = modulo_seguimiento.hacer_pasada_cripto(
                lista, self.fuente_cripto, ahora, zona_mercado
            )
            return modulo_seguimiento.formatear_mensaje_cripto(
                "Tus cripto", resultado.lecturas, ahora, zona_mercado
            )
        if len(args) == 2 and args[1].lower() == "off":
            simbolo = args[0].upper()
            if self.estado.quitar_cripto(simbolo):
                return f"Dejé de seguir *{simbolo}/MXN*."
            return f"*{simbolo}* no estaba en tus cripto."
        try:
            cripto = modulo_seguimiento.parsear_cripto(args)
        except ValueError as error:
            return f"{error}\n\n{uso}"
        lista = self.estado.leer_cripto_seguida()
        if cripto.simbolo not in lista and len(lista) >= modulo_seguimiento.MAXIMO_CRIPTOS:
            return f"Ya sigues {len(lista)} cripto, el tope. Quita una con `/cripto X off`."
        ticker = self.fuente_cripto.ticker(cripto)
        if ticker is None:
            motivo = self.fuente_cripto.ultimo_motivo.get(cripto.simbolo, "")
            if motivo == modulo_seguimiento.MOTIVO_LIBRO_DESCONOCIDO:
                return f"exchange de cripto no tiene *{cripto.simbolo}/MXN*: no la guardé."
            return f"No pude comprobar *{cripto.simbolo}/MXN* en el exchange de cripto ({motivo}): no la guardé."
        self.estado.guardar_cripto(cripto.simbolo, cripto.a_dict())
        lectura = modulo_seguimiento.leer_cripto(cripto, ticker, ahora_mercado(zona_mercado))
        avisos = ""
        if cripto.tiene_umbrales():
            avisos = "\nAvisos 24/7, uno por cruce, revisando cada 5 min."
        return (
            f"🪙 Siguiendo *{cripto.simbolo}/MXN* (precio del exchange de cripto).{avisos}\n"
            f"Resumen a las 09:00 y 21:00 NY. Solo informa: el bot no opera cripto.\n\n"
            f"{modulo_seguimiento.formatear_lectura_cripto(lectura, zona_mercado)}"
        )

    def _cmd_seguir(self, args: List[str]) -> str:
        """Maneja ``/seguir SIMBOLO [referencia] [MXN] [-baja +sube] [solo-alertas] [cada N]``.

        Un símbolo nuevo se comprueba contra Finnhub antes de guardarlo: si no
        lo conoce, o si no se pudo preguntar, no se guarda (son dos mensajes
        distintos: "no lo conoce" no es "no pude preguntar").

        Args:
            args: Símbolo y, opcionales, referencia, moneda y umbrales.

        Returns:
            Respuesta para el usuario.
        """
        uso = (
            "Uso: `/seguir SOXL`, `/seguir SOXL 32.50` o `/seguir SOXL 620 MXN -8 +15` "
            "(referencia, moneda y umbrales en % contra la referencia). Opcional: "
            "`solo-alertas` (sin mensaje periódico) o `cada 60` (minutos entre mensajes)."
        )
        try:
            seguido = modulo_seguimiento.parsear_seguir(args)
        except ValueError as error:
            return f"{error}\n\n{uso}"
        lista = self.estado.leer_lista_seguimiento()
        if seguido.simbolo not in lista and len(lista) >= modulo_seguimiento.MAXIMO_SIMBOLOS:
            return (
                f"Ya sigues {len(lista)} símbolos, el tope "
                f"({modulo_seguimiento.MAXIMO_SIMBOLOS}). Quita uno con `/dejar SIMBOLO`."
            )
        anterior = lista.get(seguido.simbolo)
        if anterior is not None:
            # Cambiar la referencia o los umbrales no reinicia lo seguido: la
            # base del arrastre, el contador y lo ya avisado se conservan.
            previo = modulo_seguimiento.SimboloSeguido.desde_dict(seguido.simbolo, anterior)
            for campo in modulo_seguimiento.CAMPOS_DE_SEGUIMIENTO:
                setattr(seguido, campo, getattr(previo, campo))
            if previo.gemelo != seguido.gemelo:
                seguido.gemelo_alta = None
                seguido.escalon_arrastre = 0
        hoy = ahora_mercado(self.config.market_timezone).date()
        cotizacion = None
        if anterior is None or (seguido.es_apalancado() and not seguido.gemelo_alta):
            cotizacion = self.fuente_seguimiento.cotizar(seguido.simbolo)
            if cotizacion is None:
                return self._alta_rechazada(seguido.simbolo)
        precio_gemelo = None
        if seguido.es_apalancado() and not seguido.gemelo_alta:
            gemelo = self.fuente_seguimiento.cotizar(seguido.gemelo or "")
            if gemelo is None:
                return self._alta_rechazada(seguido.gemelo or "", f" (gemelo de {seguido.simbolo})")
            precio_gemelo = gemelo.precio
        if not seguido.alta_en:
            # Un símbolo de antes del 13/12 no traía fecha de alta: el
            # contador de sesiones empieza al volver a darlo de alta.
            seguido.alta_en = hoy.isoformat()
        if cotizacion is not None:
            if precio_gemelo is not None:
                # La base del arrastre: ETF y gemelo leídos en el mismo momento.
                seguido.precio_alta = cotizacion.precio
                seguido.gemelo_alta = precio_gemelo
                seguido.escalon_arrastre = 0
        self.estado.guardar_simbolo_seguido(seguido.simbolo, seguido.a_dict())

        detalle = ""
        if seguido.referencia is not None:
            detalle = f" contra {seguido.referencia:,.2f} {seguido.moneda}"
            umbrales = [f"{u:+g}%" for u in (seguido.baja_pct, seguido.sube_pct) if u is not None]
            if umbrales:
                detalle += f", alerta al cruzar {' / '.join(umbrales)} (una vez por cruce)"
        aviso_mxn = ""
        if seguido.moneda == "MXN":
            aviso_mxn = (
                "\n\n_En MXN el % contra tu referencia incluye el movimiento del tipo de "
                "cambio, que sale del BCE (Frankfurter, una tasa por día hábil). Si un día "
                "no hay tasa, verás el precio en USD, el aviso de que falta, y sin alertas._"
            )
        if seguido.solo_alertas:
            cadencia = "Solo alertas (sin mensaje periódico)"
        else:
            cadencia = f"Mensaje cada {seguido.cadencia()} min en sesión"
        apalancado = ""
        if seguido.es_apalancado():
            f = seguido.factor or 1
            apalancado = f"\nGemelo sin apalancar: *{seguido.gemelo}* ({f:g}× diario)."
            if seguido.precio_alta and seguido.gemelo_alta:
                apalancado += (
                    f" Arrastre medido desde {seguido.precio_alta:,.2f} / "
                    f"{seguido.gemelo_alta:,.2f} (alta, no tu compra)."
                )
            escala = [
                f"{u:+g}% en el {f:g}× ≈ {u / f:+.1f}% del sector"
                for u in (seguido.baja_pct, seguido.sube_pct)
                if u is not None
            ]
            if escala:
                apalancado += "\nA escala: " + " · ".join(escala) + "."
            if seguido.componentes:
                apalancado += f"\nReportes vigilados: {', '.join(seguido.componentes)}."
        return (
            f"👁 Siguiendo *{seguido.simbolo}*{detalle}.{apalancado}\n"
            f"{cadencia} y cierre a las 16:05 NY. Precio de Finnhub, "
            f"no de IB; el bot no opera este símbolo ni lo mete al panorama.\n"
            f"Se guarda: sobrevive a un reinicio. `/dejar {seguido.simbolo}` para quitarlo."
            f"{aviso_mxn}"
        )

    def _alta_rechazada(self, simbolo: str, nota: str = "") -> str:
        """Mensaje de un alta que no se guarda porque Finnhub no dio precio.

        Distingue "no lo conoce" (ceros) de "no pude preguntar" (fallo).

        Args:
            simbolo: El símbolo que falló.
            nota: Aclaración, por ejemplo que es el gemelo.

        Returns:
            Respuesta para el usuario.
        """
        motivo = self.fuente_seguimiento.ultimo_motivo.get(simbolo, "")
        if motivo == modulo_seguimiento.MOTIVO_SIMBOLO_DESCONOCIDO:
            return (
                f"Finnhub no conoce *{simbolo}*{nota} (no tiene precio): no lo guardé. "
                f"¿Está bien escrito?"
            )
        return (
            f"No pude comprobar *{simbolo}*{nota} en Finnhub ({motivo}): no lo guardé. "
            f"Prueba otra vez en un rato."
        )

    def _cmd_dejar(self, args: List[str]) -> str:
        """Maneja ``/dejar SIMBOLO``.

        Args:
            args: ``[SIMBOLO]``.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return "Uso: `/dejar SOXL`."
        simbolo = args[0].upper()
        if self.estado.quitar_simbolo_seguido(simbolo):
            return f"Dejé de seguir *{simbolo}*."
        return f"*{simbolo}* no estaba en tu lista. Mira cuáles sigues con `/seguimiento`."

    def _cmd_seguimiento(self, args: List[str]) -> str:
        """Maneja ``/seguimiento``: la lista, con una lectura de ahora.

        Args:
            args: No se usan.

        Returns:
            Respuesta para el usuario.
        """
        lista = self.estado.leer_lista_seguimiento()
        criptos = self.estado.leer_cripto_seguida()
        if not lista and not criptos:
            return "No sigues ningún símbolo. Uso: `/seguir SOXL 32.50 -8 +15`."
        zona_mercado = self.config.market_timezone
        ahora = ahora_mercado(zona_mercado)
        partes = []
        if lista:
            resultado = modulo_seguimiento.hacer_pasada(
                lista, self.fuente_seguimiento, ahora, zona_mercado
            )
            partes.append(
                modulo_seguimiento.formatear_mensaje(
                    "Tu lista de seguimiento", resultado.lecturas, ahora, zona_mercado, detalle=True
                )
            )
        if criptos:
            # El usuario espera verlo todo junto (13/12): las cripto van al
            # final, con su propio encabezado y su fuente (exchange de cripto).
            resultado_cripto = modulo_seguimiento.hacer_pasada_cripto(
                criptos, self.fuente_cripto, ahora, zona_mercado
            )
            partes.append(
                modulo_seguimiento.formatear_mensaje_cripto(
                    "Tus cripto", resultado_cripto.lecturas, ahora, zona_mercado
                )
            )
        return "\n\n".join(partes)

    def _cmd_status(self, args: List[str]) -> str:
        """Maneja ``/status``: posiciones y P&L.

        Args:
            args: Argumentos del comando (no se usan).

        Returns:
            Respuesta para el usuario.
        """
        pausa = self.estado.obtener_pausa()

        if pausa.bloquea_consultas_de_posiciones:
            return (
                f"⚠️ *Datos de posiciones NO disponibles*\n\n"
                f"El bot está en estado `pausado_por_discrepancia_cuenta`.\n\n{pausa.motivo}\n\n"
                f"No se consultan posiciones en este estado porque IBGateway está conectado a "
                f"una cuenta distinta a la esperada y los datos serían de la cuenta "
                f"equivocada.\n\n"
                f"Tu capital NO está desprotegido: las órdenes GTC con vínculo OCA ya "
                f"colocadas siguen activas en IB sin depender del bot."
            )

        return self.telegram.formatear_status(
            posiciones=self.position_manager.evaluar_todas(),
            posiciones_manuales=self.position_manager.obtener_posiciones_manuales(),
            resumen_cuenta=self.ib.obtener_resumen_cuenta(),
            pausa=pausa,
            recomendaciones=self.estado.recomendaciones_pendientes(),
            estado_gasto=self.risk_manager.estado_gasto_ia(),
            circuito_abierto=self.executor.circuito_abierto,
        )

    def _cmd_ttwo_abierta(self, args: List[str]) -> str:
        """Maneja ``/ttwo_abierta [cantidad] [precio]``.

        TTWO se opera a mano en el broker secundario, fuera de IB. El bot no puede ver esa
        posición por API, así que el usuario la registra aquí. Ese registro
        alimenta la prevención de apilamiento igual que una posición de IB.

        Args:
            args: ``[cantidad, precio]``.

        Returns:
            Respuesta para el usuario.
        """
        from src.trading.state_store import PosicionManual
        from src.timeutils import a_iso_utc

        if len(args) < 2:
            return "Uso: `/ttwo_abierta 20 152.30`  (cantidad y precio de entrada)"

        try:
            cantidad = int(args[0])
            precio = float(args[1])
        except ValueError:
            return "❌ Cantidad y precio deben ser números. Ejemplo: `/ttwo_abierta 20 152.30`"

        if cantidad <= 0 or precio <= 0:
            return "❌ Cantidad y precio deben ser mayores que cero."

        existente = self.estado.obtener_posicion_manual("TTWO")
        if existente is not None:
            return (
                f"⚠️ Ya hay una posición de TTWO registrada: {existente.cantidad} acciones a "
                f"${existente.precio_entrada:.2f}. Ciérrala primero con `/ttwo_cerrada [precio]` "
                f"si ya la vendiste. El bot no permite apilar exposición sobre un símbolo con "
                f"posición abierta."
            )

        self.estado.registrar_posicion_manual(
            PosicionManual(
                simbolo="TTWO",
                cantidad=cantidad,
                precio_entrada=precio,
                abierta_utc=a_iso_utc(ahora_utc()),
                nota="Registrada manualmente desde Telegram (operada en el broker secundario)",
            )
        )
        from src.compliance.trade_journal import TipoEvento

        self.journal.registrar(
            TipoEvento.POSICION_MANUAL_ABIERTA,
            simbolo="TTWO",
            cantidad=cantidad,
            precio=precio,
        )

        return (
            f"✅ Posición manual registrada: *TTWO {cantidad} acciones a ${precio:.2f}*.\n\n"
            f"A partir de ahora el bot NO sugerirá una entrada nueva en TTWO: te enviará "
            f"informes de estado actual. Cuando la cierres en el broker secundario, avísale con "
            f"`/ttwo_cerrada [precio]`.\n\n"
            f"Recuerda: el stop-loss y el profit target de esta posición los administras tú "
            f"en el broker secundario. El bot no puede colocarlos ni vigilarlos."
        )

    def _cmd_ttwo_cerrada(self, args: List[str]) -> str:
        """Maneja ``/ttwo_cerrada [precio]``.

        Args:
            args: ``[precio_de_salida]``.

        Returns:
            Respuesta para el usuario.
        """
        if not args:
            return "Uso: `/ttwo_cerrada 158.10`  (precio de salida)"

        try:
            precio_salida = float(args[0])
        except ValueError:
            return "❌ El precio debe ser un número. Ejemplo: `/ttwo_cerrada 158.10`"

        posicion = self.estado.cerrar_posicion_manual("TTWO")
        if posicion is None:
            return "No había ninguna posición de TTWO registrada."

        pnl = (precio_salida - posicion.precio_entrada) * posicion.cantidad
        from src.compliance.trade_journal import TipoEvento

        self.journal.registrar(
            TipoEvento.POSICION_CERRADA,
            simbolo="TTWO",
            cantidad=posicion.cantidad,
            precio=precio_salida,
            pnl_realizado=pnl,
            detalle={"origen": "manual_broker_secundario", "precio_entrada": posicion.precio_entrada},
        )

        signo = "🟢" if pnl >= 0 else "🔴"
        return (
            f"{signo} Posición de TTWO cerrada.\n\n"
            f"Entrada: ${posicion.precio_entrada:.2f} → Salida: ${precio_salida:.2f}\n"
            f"Cantidad: {posicion.cantidad} acciones\n"
            f"P&L: *${pnl:,.2f}*\n\n"
            f"Ya se registró en la bitácora y cuenta para el reporte semanal. El bot vuelve a "
            f"poder sugerir entradas nuevas en TTWO."
        )

    def _cmd_reporte(self, args: List[str]) -> str:
        """Maneja ``/reporte`` y ``/reporte cumplimiento``.

        Args:
            args: ``[]`` para desempeño, ``["CUMPLIMIENTO"]`` para la auditoría.

        Returns:
            Respuesta para el usuario.
        """
        tipo = args[0].lower() if args else "desempeno"

        if tipo.startswith("cumpl"):
            return self.compliance.reporte_semanal().como_mensaje()
        if tipo.startswith("mes"):
            return self.compliance.reporte_mensual().como_mensaje()

        return self.performance.generar_reporte_semanal(
            resumen_cuenta=self.ib.obtener_resumen_cuenta()
        ).como_mensaje()

    def _cmd_ayuda(self, args: List[str]) -> str:
        """Maneja ``/ayuda`` y ``/start``.

        Args:
            args: Argumentos del comando (no se usan).

        Returns:
            Catálogo de comandos.
        """
        return self.telegram.texto_ayuda()


def main() -> int:
    """Arranca el bot y devuelve el código de salida del proceso.

    Returns:
        ``0`` si el bot terminó de forma ordenada, ``1`` si no pudo arrancar.
    """
    # --- Configuración -------------------------------------------------------
    try:
        config = load_config()
    except ConfigError as error:
        # Todavía no hay logging configurado: se escribe a stderr para que
        # systemd lo capture.
        print(f"ERROR DE CONFIGURACIÓN — el bot no puede arrancar:\n{error}", file=sys.stderr)
        return 1

    setup_logging(
        directorio_logs=config.log_directory,
        nivel=str(config.general.get("log_level", "INFO")),
        zona_mercado=config.market_timezone,
        zona_usuario=config.user_timezone,
    )

    try:
        bot = TradingBot(config)
    except Exception as error:
        logger.critical("No se pudo construir el bot: %s\n%s", error, traceback.format_exc())
        return 1

    signal.signal(signal.SIGTERM, bot.detener)
    signal.signal(signal.SIGINT, bot.detener)

    if not bot.arrancar():
        return 1

    try:
        bot.ejecutar()
    finally:
        bot.detener()

    logger.info("Proceso terminado de forma ordenada.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
