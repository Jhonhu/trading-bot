"""Estrategia de swing trading: de los datos a una recomendación.

Este módulo une todas las piezas de análisis y produce **una** recomendación
por símbolo y por ciclo. Es el punto donde se decide de qué **tipo** es esa
recomendación, y esa decisión es la protección central contra el apilamiento de
posiciones:

* Si **no** hay posición abierta en el símbolo → recomendación de
  ``nueva_entrada``, que ``/execute`` puede ejecutar.
* Si **sí** hay posición abierta → recomendación de ``estado_actual``: un
  informe con el P&L no realizado, la distancia a stop y target, y si mantener
  la posición sigue teniendo sentido. ``/execute`` la rechaza siempre.

La verificación se hace en **ambos ciclos** (pre-análisis del viernes y
pre-market del lunes). Es el caso normal, no la excepción: en swing trading una
posición abierta el viernes sigue abierta el lunes con toda naturalidad.

Orden de las validaciones
-------------------------
1. ¿Hay posición abierta? → determina el tipo de recomendación.
2. Análisis técnico (5 indicadores, confluencia mínima de 3).
3. Noticias de Finnhub.
4. Filtro local: ¿se justifica llamar a Claude?
5. Claude propone acción y niveles.
6. El risk manager **valida** los niveles y calcula el tamaño.
7. PDT checker y psychology checker.

Cualquier bloqueo en los pasos 6 o 7 descarta la entrada. Los niveles los
propone Claude pero los aprueba el sistema: un stop fuera de los límites duros
invalida la recomendación completa, nunca se ajusta en silencio.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from src.ai.claude_analyzer import ClaudeAnalyzer, TipoLlamada
from src.backtest.libro_sombra import (
    LibroSombraStore,
    MotivoCierreSombra,
    OperacionSombra,
    avanzar,
    precio_limite_de_entrada,
    resumir,
    ultima_salida_por_simbolo,
)
from src.analysis.combiner import SignalCombiner
from src.analysis.regimen import (
    regimen_de_la_ultima_sesion_cerrada,
    sesiones_transcurridas,
)
from src.analysis.correlation import CorrelationAnalyzer
from src.analysis.news import NewsAnalyzer, ResumenNoticias
from src.analysis.panorama import (
    EvaluacionMecanica,
    FilaPanorama,
    Panorama,
    Zona,
    calcular_niveles_mecanicos,
    clasificar_zona,
    porcentaje_hasta,
)
from src.analysis.signal_filter import SignalFilter, TipoAnalisisSolicitado
from src.analysis.technical import AnalisisTecnico, TechnicalAnalyzer, calcular_atr
from src.broker.ib_integration import IBIntegration, ResumenCuenta
from src.compliance.trade_journal import TipoEvento, TradeJournal
from src.data.cache import Cache
from src.logger_config import get_logger
from src.risk.pdt_checker import PDTChecker
from src.risk.psychology_checker import PsychologyChecker
from src.risk.risk_manager import RiskManager
from src.timeutils import a_iso_utc, ahora_mercado, ahora_utc
from src.trading.position_manager import PositionManager, TransicionHalt
from src.trading.state_store import (
    AccionRecomendada,
    Recomendacion,
    TipoRecomendacion,
)

logger = get_logger(__name__)

# De dónde salen los niveles de una entrada nueva, según
# `stop_and_target.niveles_de_entrada` en config/risk_config.yaml. Desde el
# 24/10/2026 son los MECÁNICOS: la medición está junto al ajuste en el YAML.
FUENTE_MECANICA = "mecanicos"
FUENTE_CLAUDE = "claude"


class Ciclo:
    """Nombres de los ciclos de análisis, usados en logs y en la bitácora."""

    VIERNES_PREANALISIS = "viernes_preanalisis"
    LUNES_PREMARKET = "lunes_premarket"
    REANALISIS = "reanalisis"
    MONITOREO = "monitoreo"


@dataclass
class ResultadoEstrategia:
    """Resultado de correr la estrategia sobre un símbolo.

    Attributes:
        simbolo: Ticker.
        recomendacion: Recomendación generada, si la hubo.
        genero_recomendacion: ``True`` si se produjo algo que enviar.
        motivo_sin_recomendacion: Por qué no se generó, si aplica.
        bloqueos: Lista de bloqueos que impidieron una entrada.
        advertencias: Avisos que no impiden la operación.
        hubo_llamada_ia: Si se consumió presupuesto de Claude.
        detalle: Datos auxiliares para el journal y el mensaje de Telegram.
    """

    simbolo: str
    recomendacion: Optional[Recomendacion] = None
    genero_recomendacion: bool = False
    motivo_sin_recomendacion: str = ""
    bloqueos: List[str] = field(default_factory=list)
    advertencias: List[str] = field(default_factory=list)
    hubo_llamada_ia: bool = False
    detalle: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SenalCerrada:
    """Una señal del libro sombra, evaluada como la ve el estudio.

    Attributes:
        fecha: Fecha de la última vela CERRADA, que es la vela de señal.
        confluencia: Indicadores alcistas sobre esa vela.
        precio: Su cierre: la referencia del límite de entrada.
        mecanica: Stop, target y tamaño calculados sobre ese cierre.
        inicio_ventana: Fecha de la primera vela del marco usado.
        atr: El ATR que dio el stop, sin redondear.
    """

    fecha: str
    confluencia: int
    precio: float
    mecanica: EvaluacionMecanica
    inicio_ventana: str
    atr: float


class SwingTradingStrategy:
    """Estrategia principal del bot.

    Attributes:
        config: Configuración global.
        ib: Cliente de Interactive Brokers.
        position_manager: Gestor de posiciones.
        risk_manager: Gestor de riesgo.
        pdt_checker: Verificador de la regla PDT.
        psychology_checker: Verificador de bloqueos psicológicos.
        news: Analizador de noticias.
        claude: Cliente de Claude.
        journal: Bitácora de operaciones.
        cache: Caché de datos históricos.
    """

    def __init__(
        self,
        config: Any,
        ib: IBIntegration,
        position_manager: PositionManager,
        risk_manager: RiskManager,
        pdt_checker: PDTChecker,
        psychology_checker: PsychologyChecker,
        news: NewsAnalyzer,
        claude: ClaudeAnalyzer,
        journal: TradeJournal,
        cache: Cache,
        libro_sombra: Optional[LibroSombraStore] = None,
        libro_sombra_variante: Optional[LibroSombraStore] = None,
    ) -> None:
        """Inicializa la estrategia con todas sus dependencias.

        Args:
            config: Configuración global.
            ib: Cliente de Interactive Brokers.
            position_manager: Gestor de posiciones.
            risk_manager: Gestor de riesgo.
            pdt_checker: Verificador de PDT.
            psychology_checker: Verificador psicológico.
            news: Analizador de noticias.
            claude: Cliente de Claude.
            journal: Bitácora de operaciones.
            cache: Caché de datos.
            libro_sombra: Almacén del libro sombra. Opcional: sin él la
                estrategia funciona igual y no mide nada.
            libro_sombra_variante: Almacén de la variante con filtro de régimen
                y enfriamiento. Archivo **distinto** del base a propósito: el
                base está acumulando una muestra que no hay que perturbar, y
                mezclar las dos poblaciones invitaría a promediarlas.
        """
        self.config = config
        self.ib = ib
        self.position_manager = position_manager
        self.risk_manager = risk_manager
        self.pdt_checker = pdt_checker
        self.psychology_checker = psychology_checker
        self.news = news
        self.claude = claude
        self.journal = journal
        self.cache = cache
        self.libro_sombra = libro_sombra
        # Almacen SEPARADO del base, a proposito: el libro base esta
        # acumulando una muestra que no hay que perturbar, y mezclar dos
        # poblaciones en un archivo invita a promediarlas.
        self.libro_sombra_variante = libro_sombra_variante

        self.filtro = SignalFilter(config)
        self.combinador = SignalCombiner(config)
        self.correlacion = CorrelationAnalyzer(config.risk.get("correlation", {}))

    # ------------------------------------------------------------- datos
    def _obtener_historico(
        self,
        simbolo: str,
        duracion_minima: Optional[str] = None,
        permitir_no_declarado: bool = False,
    ) -> Optional[pd.DataFrame]:
        """Descarga el histórico de un símbolo, usando caché si está vigente.

        Args:
            simbolo: Ticker.
            duracion_minima: Ventana a pedir en vez de la declarada para el
                símbolo. La usa el libro sombra, que necesita más historia que
                el panorama: con la ventana estándar de 6 meses (~126 velas) una
                operación de más de 126 sesiones pierde su vela de entrada y no
                se puede resolver nunca. Como el p90 de sostenimiento es de 122
                sesiones y el máximo de 615, eso dejaría sin resolver justo las
                operaciones largas — que con ratio 4:1 son desproporcionadamente
                las GANADORAS, porque llegar al target tarda más que saltar el
                stop. Sería un sesgo que subestima la estrategia.
            permitir_no_declarado: Admite un símbolo ausente de
                ``symbols_config.yaml``. Por omisión ``False``, así que el ciclo
                de entrada y el panorama siguen exigiendo símbolo declarado. Lo
                usa el libro sombra al avanzar operaciones de símbolos que
                salieron del universo: sin esto, sacar un símbolo del YAML
                mientras tiene una operación viva haría que el libro lanzara en
                cada pasada y dejara de avanzar TODAS las demás.

        Returns:
            DataFrame con las velas, o ``None`` si no se pudo obtener.
        """
        try:
            detalle = self.config.symbol_config(simbolo).get("historial", {})
        except Exception:
            if not permitir_no_declarado:
                raise
            logger.info(
                "%s ya no está declarado en symbols_config.yaml; se pide su histórico "
                "con los valores estándar para poder resolver lo que quede abierto.",
                simbolo,
            )
            detalle = {}
        duracion = duracion_minima or str(detalle.get("duracion", "6 M"))
        vela = str(detalle.get("tamano_vela", "1 day"))

        cacheado = self.cache.obtener_historico(simbolo, duracion, vela)
        if cacheado is not None:
            logger.debug("Histórico de %s servido desde caché.", simbolo)
            return cacheado

        marco = self.ib.obtener_historico(
            simbolo, duracion, vela, permitir_no_declarado=permitir_no_declarado
        )
        if marco is not None:
            self.cache.guardar_historico(simbolo, duracion, vela, marco)
        return marco

    def _analizar_tecnico(self, simbolo: str) -> tuple[Optional[AnalisisTecnico], Optional[pd.DataFrame]]:
        """Calcula los indicadores técnicos de un símbolo.

        Args:
            simbolo: Ticker.

        Returns:
            Tupla ``(analisis, historico)``. Ambos pueden ser ``None``.
        """
        marco = self._obtener_historico(simbolo)
        if marco is None:
            return None, None
        analizador = TechnicalAnalyzer(self.config.symbol_config(simbolo))
        return analizador.analizar(simbolo, marco), marco

    # ------------------------------------------------------------- ciclos
    def ejecutar_ciclo_de_entrada(
        self,
        simbolo: str,
        ciclo: str,
        resumen_cuenta: Optional[ResumenCuenta],
        fecha_mercado: date,
    ) -> ResultadoEstrategia:
        """Corre un ciclo de análisis y deja constancia de su veredicto.

        Envuelve a :meth:`_correr_ciclo_de_entrada` solo para registrar. El ciclo
        tiene trece puntos de salida —bloqueos, halt, sin precio, filtro local,
        fallo de la IA, ESPERAR, COMPRAR— y escribir el registro en cada uno
        sería una invitación a que alguno se olvide. Un único punto de escritura
        garantiza que TODO análisis quede contado, que es la condición para que
        la muestra sirva de algo.

        El registro no altera el resultado: solo escribe.

        Limitación conocida: si el ciclo lanza una excepción, no hay registro.
        Ese caso ya lo capta y alerta ``TradeController``, y añadir aquí un
        `finally` obligaría a inventar un resultado que no existe.

        Args:
            simbolo: Ticker.
            ciclo: Nombre del ciclo (:class:`Ciclo`).
            resumen_cuenta: Cifras de la cuenta.
            fecha_mercado: Día de mercado actual.

        Returns:
            El resultado, con la recomendación generada si la hubo.
        """
        resultado = self._correr_ciclo_de_entrada(
            simbolo, ciclo, resumen_cuenta, fecha_mercado
        )
        self._registrar_analisis_de_entrada(simbolo, ciclo, resultado)
        return resultado

    def _registrar_analisis_de_entrada(
        self, simbolo: str, ciclo: str, resultado: ResultadoEstrategia
    ) -> None:
        """Escribe en la bitácora el veredicto de un análisis de entrada.

        Guarda lado a lado lo que dijo el filtro mecánico y lo que dijo Claude,
        porque la pregunta abierta del sistema es si el segundo aporta sobre el
        primero. Medido el 27/09/2026: de 56 análisis, 46 acabaron en ESPERAR y
        de esos no quedaba nada consultable — el 82% de la evidencia se perdía.

        Distingue "no le pregunté" de "preguntó y dijo esperar". Confundirlos
        arruinaría la medición: un ESPERAR de Claude es evidencia sobre Claude,
        una llamada que nunca se hizo no lo es.

        Args:
            simbolo: Ticker.
            ciclo: Ciclo que produjo el análisis.
            resultado: Lo que devolvió el ciclo.
        """
        recomendacion = resultado.recomendacion
        detalle = resultado.detalle

        stop = recomendacion.stop_loss if recomendacion else None
        target = recomendacion.profit_target if recomendacion else None
        precio = recomendacion.precio_referencia if recomendacion else detalle.get("precio")

        # DOS ratios, no uno, y la separación importa. Hasta el 03/10/2026 esto
        # era un solo campo `ratio_riesgo_beneficio` y el reporte lo etiquetaba
        # "ratio propuesto". Mezclaba dos cantidades que no se pueden agregar:
        #
        #   · en una entrada nueva, (target - precio) / (precio - stop) es lo que
        #     Claude PROPONE, y tiene que cumplir el mínimo de 4,0;
        #   · en una posición abierta, la misma fórmula da el ratio que QUEDA por
        #     recorrer, que baja a medida que el precio sube hacia el target y no
        #     tiene por qué cumplir ningún mínimo.
        #
        # Juntos daban cifras engañosas: un "mínimo propuesto de 1,91" que en
        # realidad era una posición de MSFT a medio camino de su target, leído
        # como si Claude hubiera propuesto una entrada que el validador debería
        # haber rechazado.
        ratio = None
        if stop is not None and target is not None and precio and precio > stop:
            ratio = (target - precio) / (precio - stop)

        es_entrada_nueva = (
            recomendacion is not None
            and recomendacion.tipo == TipoRecomendacion.NUEVA_ENTRADA.value
        )

        self.journal.registrar(
            TipoEvento.ANALISIS_DE_ENTRADA,
            simbolo=simbolo,
            precio=precio,
            detalle={
                "ciclo": ciclo,
                "confluencia": detalle.get("confluencia"),
                "confluencia_suficiente": detalle.get("confluencia_suficiente"),
                "veredicto_ia": detalle.get("veredicto_ia", "sin_llamada"),
                "hubo_llamada_ia": resultado.hubo_llamada_ia,
                "genero_recomendacion": resultado.genero_recomendacion,
                "id_recomendacion": recomendacion.id if recomendacion else None,
                "tipo_recomendacion": recomendacion.tipo if recomendacion else None,
                "ejecutable": recomendacion.ejecutable if recomendacion else None,
                "noticias_criticas": detalle.get("noticias_criticas", 0),
                "precio_referencia": precio,
                "stop_loss": stop,
                "profit_target": target,
                # De dónde salieron stop_loss y profit_target, y lo que Claude
                # propuso aparte. Desde el 24/10/2026 la orden lleva los
                # mecánicos; los de Claude se guardan para la barra pareada.
                "fuente_niveles": detalle.get("fuente_niveles"),
                "stop_claude": (detalle.get("niveles_claude") or {}).get("stop"),
                "target_claude": (detalle.get("niveles_claude") or {}).get("target"),
                # El ratio de los niveles que lleva la ORDEN. Es el que tiene que
                # cumplir min_risk_reward_ratio.
                "ratio_propuesto": ratio if es_entrada_nueva else None,
                # El ratio que QUEDA por recorrer en una posición ya abierta.
                # Baja cuando el precio sube hacia el target, y no cumple ningún
                # mínimo ni debe hacerlo.
                "ratio_restante": None if es_entrada_nueva else ratio,
                "bloqueos": list(resultado.bloqueos),
                "motivo_sin_recomendacion": resultado.motivo_sin_recomendacion[:200],
            },
        )

    def _correr_ciclo_de_entrada(
        self,
        simbolo: str,
        ciclo: str,
        resumen_cuenta: Optional[ResumenCuenta],
        fecha_mercado: date,
    ) -> ResultadoEstrategia:
        """Corre un ciclo completo de análisis para un símbolo.

        Args:
            simbolo: Ticker.
            ciclo: Nombre del ciclo (:class:`Ciclo`).
            resumen_cuenta: Cifras de la cuenta.
            fecha_mercado: Día de mercado actual.

        Returns:
            El resultado, con la recomendación generada si la hubo.
        """
        logger.info("=== Ciclo '%s' para %s ===", ciclo, simbolo)
        resultado = ResultadoEstrategia(simbolo=simbolo)

        # --- Paso 0: ¿se pueden consultar posiciones? -------------------------
        permitido, motivo = self.position_manager.consultas_permitidas()
        if not permitido:
            resultado.motivo_sin_recomendacion = motivo
            logger.warning("Ciclo de %s abortado: %s", simbolo, motivo)
            return resultado

        # --- Paso 1: ¿hay posición abierta? -----------------------------------
        # Esta comprobación va PRIMERO porque determina todo lo demás: el tipo
        # de recomendación, qué se le pide a Claude, y si /execute podrá actuar.
        hay_posicion = self.position_manager.hay_posicion_abierta(simbolo)
        posicion = self.position_manager.evaluar_posicion(simbolo) if hay_posicion else None

        # --- Paso 2: análisis técnico -----------------------------------------
        tecnico, historico = self._analizar_tecnico(simbolo)
        # Como número, no como frase. `veredicto_local` guarda un texto legible
        # que no se puede agregar ni cruzar con el veredicto de Claude.
        if tecnico is not None:
            resultado.detalle["confluencia"] = tecnico.indicadores_alcistas
            resultado.detalle["confluencia_suficiente"] = tecnico.confluencia_suficiente
        precio_actual = (
            tecnico.precio_actual if tecnico else (self.ib.obtener_precio_actual(simbolo) or 0.0)
        )

        if precio_actual <= 0:
            resultado.motivo_sin_recomendacion = (
                f"No se pudo obtener un precio válido para {simbolo}. Sin precio no se puede "
                f"dimensionar nada, así que el ciclo se aborta sin generar recomendación."
            )
            logger.error(resultado.motivo_sin_recomendacion)
            return resultado

        # --- Paso 2b: ¿está el instrumento detenido? ----------------------------
        # Se comprueba ANTES de llamar a Claude, por dos razones:
        #   · no tiene sentido dimensionar una posición sobre algo que no se
        #     puede negociar,
        #   · una llamada a Opus cuesta presupuesto y no habría nada que hacer
        #     con su respuesta.
        #
        # Si YA hay posición abierta el ciclo continúa: el halt es información
        # relevante para el informe de estado, no un motivo para dejar al usuario
        # sin saber cómo va su posición.
        estado_mercado = self.ib.consultar_mercado(simbolo)
        transicion_halt = self.position_manager.procesar_transicion_halt(
            simbolo, estado_mercado.esta_halted
        )
        if estado_mercado.esta_halted:
            if not hay_posicion:
                # Deduplicación: el ciclo de entrada corre dos veces por semana,
                # así que una suspensión larga generaría el mismo aviso cada
                # lunes y cada viernes. Se notifica solo en la transición; los
                # ciclos siguientes bloquean igual, pero en silencio.
                resultado.detalle["notificar"] = transicion_halt is TransicionHalt.ENTRO_EN_HALT
                resultado.bloqueos.append(
                    f"{simbolo}: {estado_mercado.motivo_halt}. No se evalúa una entrada nueva "
                    f"sobre un instrumento detenido, y no se gastó ninguna llamada a Claude. "
                    f"Es transitorio: el próximo ciclo lo reevaluará."
                )
                resultado.motivo_sin_recomendacion = resultado.bloqueos[-1]
                logger.warning(resultado.motivo_sin_recomendacion)
                self.journal.registrar(
                    TipoEvento.BLOQUEO_INSTRUMENTO_HALTED,
                    simbolo=simbolo,
                    precio=precio_actual,
                    detalle={
                        "motivo": "instrumento halted",
                        "origen": f"ciclo_{ciclo}",
                        "llamada_ia_evitada": True,
                        **estado_mercado.como_detalle(),
                    },
                )
                return resultado

            resultado.advertencias.append(
                f"⏸ {simbolo} está {estado_mercado.motivo_halt} ahora mismo. Tu posición sigue "
                f"abierta y sus órdenes de protección GTC siguen colocadas en IB, pero no se "
                f"ejecutarán mientras el instrumento esté detenido."
            )
            logger.warning(
                "%s tiene posición abierta y está halted: se informa pero no se bloquea el ciclo.",
                simbolo,
            )

        # --- Paso 3: noticias ---------------------------------------------------
        noticias = self.news.obtener_noticias(simbolo)
        resultado.detalle["noticias_criticas"] = (
            len(noticias.criticas) if noticias is not None else 0
        )
        resultado.detalle["precio"] = precio_actual

        # --- Paso 4: filtro local ----------------------------------------------
        decision = self.filtro.evaluar_ciclo_de_entrada(simbolo, tecnico, hay_posicion, noticias)
        resultado.detalle["filtro"] = decision.resumen

        if not decision.llamar_a_ia:
            resultado.motivo_sin_recomendacion = decision.resumen
            return resultado

        # --- Paso 5: correlación -------------------------------------------------
        datos_correlacion: Dict[str, Any] = {}
        factor_correlacion = 1.0

        if not hay_posicion and historico is not None:
            historicos = {simbolo: historico}
            for otro in self.config.simbolos_habilitados():
                if otro == simbolo:
                    continue
                marco_otro = self._obtener_historico(otro)
                if marco_otro is not None:
                    historicos[otro] = marco_otro

            con_posicion = [
                s for s in self.config.simbolos_habilitados()
                if s != simbolo and self.position_manager.hay_posicion_abierta(s)
            ]
            resultado_corr = self.correlacion.calcular(simbolo, historicos, con_posicion)
            datos_correlacion = resultado_corr.como_detalle()
            factor_correlacion = resultado_corr.factor_reduccion_tamano
            if resultado_corr.correlacion_alta_con_posicion_abierta:
                resultado.advertencias.append(resultado_corr.explicacion)

        # --- Paso 6: contexto y llamada a Claude ---------------------------------
        contexto = self.combinador.combinar(
            simbolo=simbolo,
            precio_actual=precio_actual,
            tecnico=tecnico,
            noticias=noticias,
            posicion=posicion,
            correlacion=datos_correlacion,
            cuenta=self._resumen_cuenta_compacto(resumen_cuenta),
        )
        resultado.detalle["veredicto_local"] = contexto.veredicto_local

        respuesta = self.claude.analizar(
            contexto={"simbolos": [contexto.como_prompt()], "total_simbolos": 1},
            tipo_llamada=TipoLlamada.CICLO_ENTRADA,
            tipo_analisis=decision.tipo_analisis,
        )
        resultado.hubo_llamada_ia = respuesta.estado not in ("no_llamado", "presupuesto_agotado")

        self.journal.registrar(
            TipoEvento.LLAMADA_IA,
            simbolo=simbolo,
            detalle={
                "ciclo": ciclo,
                "estado": respuesta.estado,
                "modelo": respuesta.modelo_usado,
                "costo_usd": round(respuesta.costo_usd, 4),
            },
        )

        if not respuesta.exitosa:
            resultado.motivo_sin_recomendacion = (
                f"No se obtuvo análisis válido de Claude para {simbolo}: {respuesta.mensaje}"
            )
            logger.error(resultado.motivo_sin_recomendacion)
            return resultado

        analisis_ia = respuesta.para(simbolo)
        if analisis_ia is not None:
            resultado.detalle["veredicto_ia"] = analisis_ia.accion
        if analisis_ia is None:
            resultado.motivo_sin_recomendacion = (
                f"Claude respondió pero no incluyó análisis para {simbolo}."
            )
            return resultado

        # --- Paso 7: construir la recomendación -----------------------------------
        if decision.tipo_recomendacion == TipoRecomendacion.ESTADO_ACTUAL.value:
            resultado.recomendacion = self._construir_estado_actual(
                simbolo, ciclo, precio_actual, posicion, analisis_ia, noticias
            )
            resultado.genero_recomendacion = True
            return resultado

        return self._construir_nueva_entrada(
            resultado=resultado,
            simbolo=simbolo,
            ciclo=ciclo,
            precio_actual=precio_actual,
            analisis_ia=analisis_ia,
            resumen_cuenta=resumen_cuenta,
            fecha_mercado=fecha_mercado,
            tecnico=tecnico,
            factor_correlacion=factor_correlacion,
            historico=historico,
        )

    # ------------------------------------------------- construir recomendación
    def _construir_estado_actual(
        self,
        simbolo: str,
        ciclo: str,
        precio_actual: float,
        posicion: Any,
        analisis_ia: Any,
        noticias: Optional[ResumenNoticias],
    ) -> Recomendacion:
        """Construye una recomendación informativa sobre una posición abierta.

        Nunca es ejecutable: ``ejecutable=False`` y tipo ``estado_actual``. Es
        lo que el usuario recibe en lugar de una segunda entrada.

        Args:
            simbolo: Ticker.
            ciclo: Ciclo que la genera.
            precio_actual: Último precio.
            posicion: Estado de la posición abierta.
            analisis_ia: Análisis devuelto por Claude.
            noticias: Resumen de noticias.

        Returns:
            La recomendación de tipo ``estado_actual``.
        """
        horas = self.config.horas_validez_recomendacion(ciclo)

        partes: List[str] = [analisis_ia.razonamiento]
        if posicion is not None and posicion.precio_obsoleto:
            partes.append(
                f"Posición: {posicion.cantidad} acciones a ${posicion.precio_entrada:.2f}. "
                f"P&L NO DISPONIBLE: el instrumento está halted y el último precio "
                f"(${posicion.precio_actual:.2f}) es anterior a la suspensión."
            )
        elif posicion is not None:
            partes.append(
                f"Posición: {posicion.cantidad} acciones a ${posicion.precio_entrada:.2f}. "
                f"P&L no realizado: ${posicion.pnl_no_realizado:,.2f} "
                f"({posicion.pnl_no_realizado_pct:+.2f}%)."
            )
            if posicion.distancia_a_stop_pct is not None:
                partes.append(f"Distancia al stop: {posicion.distancia_a_stop_pct:.1f}%.")
            if posicion.distancia_a_target_pct is not None:
                partes.append(f"Distancia al target: {posicion.distancia_a_target_pct:.1f}%.")
            partes.extend(posicion.advertencias)

        if noticias and noticias.hay_criticas:
            partes.append(f"{len(noticias.criticas)} noticia(s) CRITICAL en el periodo.")

        accion = (
            AccionRecomendada.CERRAR
            if analisis_ia.accion == "CERRAR"
            else AccionRecomendada.MANTENER
        )

        return Recomendacion.crear(
            simbolo=simbolo,
            tipo=TipoRecomendacion.ESTADO_ACTUAL,
            accion=accion,
            cantidad=0,
            precio_referencia=precio_actual,
            stop_loss=posicion.stop_loss if posicion else None,
            profit_target=posicion.profit_target if posicion else None,
            confianza=analisis_ia.confianza,
            razonamiento=" ".join(partes),
            ciclo=ciclo,
            horas_validez=horas,
            ejecutable=False,
            indicadores_a_favor=analisis_ia.indicadores_a_favor,
            metadatos={
                "posicion": posicion.como_detalle() if posicion else {},
                "modelo": analisis_ia.tipo,
            },
        )

    def _construir_nueva_entrada(
        self,
        resultado: ResultadoEstrategia,
        simbolo: str,
        ciclo: str,
        precio_actual: float,
        analisis_ia: Any,
        resumen_cuenta: Optional[ResumenCuenta],
        fecha_mercado: date,
        tecnico: Optional[AnalisisTecnico],
        factor_correlacion: float,
        historico: Optional[pd.DataFrame] = None,
    ) -> ResultadoEstrategia:
        """Valida y construye una recomendación de entrada nueva.

        Args:
            resultado: Resultado en construcción.
            simbolo: Ticker.
            ciclo: Ciclo que la genera.
            precio_actual: Último precio.
            analisis_ia: Análisis devuelto por Claude.
            resumen_cuenta: Cifras de la cuenta.
            fecha_mercado: Día de mercado actual.
            tecnico: Análisis técnico.
            factor_correlacion: Reducción de tamaño por correlación.
            historico: Velas diarias, para los niveles mecánicos. Sin ellas, con
                la fuente mecánica, la entrada se bloquea en vez de caer a los
                niveles de Claude.

        Returns:
            El resultado con la recomendación, o con los bloqueos que la
            impidieron.
        """
        horas = self.config.horas_validez_recomendacion(ciclo)

        # --- Claude no quiere entrar ------------------------------------------
        if analisis_ia.accion != "COMPRAR":
            resultado.motivo_sin_recomendacion = (
                f"El análisis no sugiere entrada en {simbolo} (acción: {analisis_ia.accion}). "
                f"{analisis_ia.razonamiento}"
            )
            logger.info(resultado.motivo_sin_recomendacion)
            return resultado

        # --- Confluencia técnica exigida por el sistema -------------------------
        minimo = int(self.config.symbol_config(simbolo).get("confluencia_minima_indicadores", 3))
        if tecnico is not None and tecnico.indicadores_alcistas < minimo:
            bloqueo = (
                f"Confluencia insuficiente en {simbolo}: {tecnico.indicadores_alcistas} "
                f"indicador(es) alcista(s), se exigen al menos {minimo}. La recomendación de "
                f"Claude se descarta: el sistema aplica su propio umbral por encima del "
                f"criterio del modelo."
            )
            resultado.bloqueos.append(bloqueo)
            logger.info(bloqueo)
            return resultado

        # --- PDT -----------------------------------------------------------------
        pdt = self.pdt_checker.verificar(fecha_mercado, resumen_cuenta)
        if not pdt.permitido:
            resultado.bloqueos.append(pdt.motivo)
            self.journal.registrar(
                TipoEvento.BLOQUEO_PDT, simbolo=simbolo, detalle=pdt.como_detalle()
            )
            return resultado

        # --- Psicología ------------------------------------------------------------
        psico = self.psychology_checker.verificar(
            simbolo=simbolo,
            fecha_mercado=fecha_mercado,
            precio_actual=precio_actual,
            cierre_previo=tecnico.cierre_previo if tecnico else None,
        )
        resultado.advertencias.extend(psico.advertencias)
        if not psico.permitido:
            resultado.bloqueos.extend(psico.bloqueos_activos)
            self.journal.registrar(
                TipoEvento.BLOQUEO_PSICOLOGIA, simbolo=simbolo, detalle=psico.como_detalle()
            )
            return resultado

        # --- Niveles: de dónde salen -------------------------------------------------
        # MECÁNICOS desde el 24/10/2026, por decisión del usuario. Claude decide
        # QUÉ comprar; el stop y el target los pone la regla que se validó en el
        # estudio, el walk-forward, el libro sombra y los frenos. Los de Claude
        # —medidos a ~0,85 ATR, dentro del rango diario— le quitaban dos tercios
        # de la ventaja a cada operación y hacían saltar el freno del 20%. La
        # medición está junto a `niveles_de_entrada` en config/risk_config.yaml.
        #
        # Los de Claude se REGISTRAN igual: la barra pareada de §6 de CLAUDE.md
        # los necesita para juzgarlos algún día, y sin el registro no habría
        # forma de hacerlo nunca.
        limites = self.config.risk["stop_and_target"]
        fuente = str(limites.get("niveles_de_entrada", FUENTE_MECANICA))
        resultado.detalle["niveles_claude"] = {
            "stop": analisis_ia.stop_loss,
            "target": analisis_ia.profit_target,
        }
        if fuente == FUENTE_CLAUDE:
            stop, target = analisis_ia.stop_loss, analisis_ia.profit_target
        else:
            # Cualquier otro valor cuenta como mecánico: lo desconocido falla
            # hacia lo validado, no hacia lo que no se ha medido.
            fuente = FUENTE_MECANICA
            niveles = self._niveles_mecanicos(precio_actual, historico, limites)
            if niveles is None:
                # NO se cae a los niveles de Claude. Sería ejecutar en silencio la
                # estrategia que se acaba de medir peor, justo cuando falta un dato.
                bloqueo = (
                    f"No se pudieron calcular los niveles mecánicos de {simbolo} "
                    f"(sin histórico o sin ATR). La entrada se descarta: no se usan "
                    f"los niveles de Claude en su lugar."
                )
                resultado.bloqueos.append(bloqueo)
                logger.info(bloqueo)
                return resultado
            stop, target = niveles
        resultado.detalle["fuente_niveles"] = fuente

        # --- Riesgo: valida niveles y calcula tamaño ---------------------------------
        riesgo = self.risk_manager.calcular_tamano_posicion(
            simbolo=simbolo,
            precio_entrada=precio_actual,
            stop_loss=stop,
            profit_target=target,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib=self.position_manager.obtener_posiciones_ib(),
            posiciones_manuales=self.position_manager.obtener_posiciones_manuales(),
            factor_correlacion=factor_correlacion,
        )
        resultado.advertencias.extend(riesgo.advertencias)

        if not riesgo.permitido:
            resultado.bloqueos.append(riesgo.motivo)
            self.journal.registrar(
                TipoEvento.BLOQUEO_RIESGO, simbolo=simbolo, detalle=riesgo.como_detalle()
            )
            logger.info("Entrada en %s bloqueada por riesgo: %s", simbolo, riesgo.motivo)
            return resultado

        # --- Recomendación final ------------------------------------------------------
        ejecutable = self.config.puede_ejecutar_via_ib(simbolo)

        razonamiento = (
            f"{analisis_ia.razonamiento} "
            f"Tamaño calculado: {riesgo.cantidad} acciones (riesgo ${riesgo.riesgo_total_usd:,.2f}, "
            f"{riesgo.riesgo_pct_patrimonio:.2%} del patrimonio). "
            f"R:R {riesgo.relacion_riesgo_beneficio:.2f}. {pdt.motivo}"
        )
        if fuente == FUENTE_MECANICA:
            # Dicho en el mensaje y no solo en el log: el razonamiento de Claude
            # de arriba puede citar SUS niveles, y la orden lleva otros.
            razonamiento += (
                f" Niveles MECÁNICOS (2 ATR): stop {stop:.2f}, target {target:.2f}. "
                f"Claude había propuesto stop {analisis_ia.stop_loss} y target "
                f"{analisis_ia.profit_target}; no se usan."
            )
        if not ejecutable:
            razonamiento += (
                f" NOTA: {simbolo} está en modo 'solo sugerencia'. El bot NO ejecutará esta "
                f"operación: tienes que colocarla tú en el broker secundario. Cuando lo hagas, regístrala con "
                f"/ttwo_abierta para que el bot no vuelva a sugerir una entrada encima."
            )

        recomendacion = Recomendacion.crear(
            simbolo=simbolo,
            tipo=TipoRecomendacion.NUEVA_ENTRADA,
            accion=AccionRecomendada.COMPRAR,
            cantidad=riesgo.cantidad,
            precio_referencia=precio_actual,
            stop_loss=stop,
            profit_target=target,
            confianza=analisis_ia.confianza,
            razonamiento=razonamiento,
            ciclo=ciclo,
            horas_validez=horas,
            ejecutable=ejecutable,
            indicadores_a_favor=analisis_ia.indicadores_a_favor,
            metadatos={
                "riesgo": riesgo.como_detalle(),
                "pdt": pdt.como_detalle(),
                "psicologia": psico.como_detalle(),
                "tecnico": tecnico.como_detalle() if tecnico else {},
            },
        )

        resultado.recomendacion = recomendacion
        resultado.genero_recomendacion = True
        return resultado

    # -------------------------------------------------------- libro sombra
    def actualizar_libro_sombra(self, panorama: Panorama) -> Dict[str, Any]:
        """Hace nacer señales sombra y avanza las que ya existen.

        Se llama en CADA pasada del panorama, no solo cuando el panorama se
        envía. La diferencia importa: el envío depende de que algo haya cambiado
        y de un suelo de cadencia, y atar la medición a eso dejaría huecos justo
        en las sesiones tranquilas.

        Una señal nace cuando un símbolo califica y **no tiene ya una operación
        viva**. Ese límite replica la prevención de apilamiento del bot real: sin
        él, un símbolo que califica trece pasadas seguidas crearía trece
        operaciones idénticas y el libro mediría la cadencia del reloj en vez de
        la estrategia.

        No aplica el tope de 8 posiciones simultáneas, y es deliberado: del
        registro sin tope se puede simular el tope después, y del registro con
        tope no se recuperan las señales rechazadas.

        Args:
            panorama: El panorama recién calculado.

        Returns:
            Diccionario con ``nacidas``, ``avanzadas`` y ``resumen``. Viene vacío
            si el libro está desactivado o no hay almacén inyectado.
        """
        if self.libro_sombra is None:
            return {}

        ajustes = self.config.risk.get("libro_sombra", {}) or {}
        if not ajustes.get("enabled", True):
            return {}

        # La MISMA clave y la MISMA sección que lee el ejecutor real al colocar
        # el límite de entrada (order_executor.py). Leerla de otro sitio, o
        # copiar el número, dejaría el libro midiendo una entrada que el bot no
        # intenta — la clase de deriva que ya mordió al prompt y al validador.
        margen = float(
            self.config.interactive_brokers.get("entry_limit_slippage_delayed_pct", 0.006)
        )
        maximo_velas = int(ajustes.get("max_holding_sessions", 250))

        hoy_mercado = str(ahora_mercado(self.config.market_timezone).date())
        limites = self.config.risk["stop_and_target"]
        operaciones = self.libro_sombra.operaciones()
        vivas = {op.simbolo for op in operaciones if op.viva}
        registradas = {(op.simbolo, op.fecha_senal) for op in operaciones}
        salidas = ultima_salida_por_simbolo(operaciones)
        nacidas: List[str] = []

        # --- Señales nuevas -------------------------------------------------
        # Se recorren TODAS las filas, NO `panorama.candidatos`. La diferencia
        # es el sesgo: `candidatos` excluye los símbolos con posición en la
        # cuenta REAL, y esa posición existe porque el usuario la aprobó. Leer
        # de ahí hacía que el libro midiera solo los símbolos que el usuario no
        # operó, y empeoraba con el tiempo.
        #
        # De la fila solo se toma el símbolo y el halt. La señal NO sale de
        # `fila.califica` ni de `fila.precio`: esos se calculan con la vela de
        # HOY a medio formar. Ver `_senal_de_vela_cerrada`.
        #
        # El único estado que decide aquí es el del PROPIO libro: una operación
        # viva por símbolo, que replica la prevención de apilamiento sin
        # importar nada de la cuenta.
        for fila in panorama.filas:
            if fila.simbolo in vivas or fila.halted:
                continue
            senal = self._senal_de_vela_cerrada(
                fila.simbolo, hoy_mercado, panorama.resumen_cuenta, limites
            )
            if senal is None or (fila.simbolo, senal.fecha) in registradas:
                continue
            if not self._libre_como_el_gemelo(fila.simbolo, senal.fecha, salidas):
                continue

            mecanica = senal.mecanica
            limite = round(precio_limite_de_entrada(senal.precio, margen), 4)
            operaciones.append(
                OperacionSombra(
                    simbolo=fila.simbolo,
                    fecha_senal=senal.fecha,
                    senal_utc=a_iso_utc(ahora_utc()),
                    confluencia=senal.confluencia,
                    precio_referencia=round(senal.precio, 4),
                    precio_limite=limite,
                    stop=round(float(mecanica.stop), 4),
                    target=round(float(mecanica.target), 4),
                    cantidad=int(mecanica.cantidad),
                    inicio_ventana=senal.inicio_ventana,
                    atr=senal.atr,
                )
            )
            vivas.add(fila.simbolo)
            registradas.add((fila.simbolo, senal.fecha))
            nacidas.append(fila.simbolo)
            logger.info(
                "Libro sombra: nace señal de %s con la vela cerrada del %s a %.2f "
                "(confluencia %s, límite %.2f, stop %.2f, target %.2f, %s acciones%s).",
                fila.simbolo,
                senal.fecha,
                senal.precio,
                senal.confluencia,
                limite,
                mecanica.stop,
                mecanica.target,
                mecanica.cantidad,
                " — con posición real abierta" if fila.hay_posicion else "",
            )

        avanzadas = self._avanzar_operaciones_sombra(
            operaciones,
            duracion=str(ajustes.get("history_duration", "2 Y")),
            maximo_velas=maximo_velas,
            hoy_mercado=hoy_mercado,
            etiqueta="Libro sombra",
        )

        if nacidas or avanzadas:
            self.libro_sombra.guardar(operaciones)

        resumen = resumir(operaciones)
        return {
            "nacidas": nacidas,
            "avanzadas": avanzadas,
            "resumen": resumen.como_detalle(),
        }

    def _senal_de_vela_cerrada(
        self,
        simbolo: str,
        hoy_mercado: str,
        resumen_cuenta: Optional[ResumenCuenta],
        limites: Dict[str, Any],
    ) -> Optional[SenalCerrada]:
        """La señal del libro sombra, con la última vela CERRADA.

        **Por qué no se usa la fila del panorama** (medido el 26/10/2026): en
        sesión, IB devuelve la vela de HOY a medio formar, y el panorama la
        usa. 15 de las primeras 17 señales del libro nacieron a las 09:30 NY,
        cuando esa vela llevaba un minuto —es el precio de apertura—, así que
        un hueco al alza bastaba para voltear indicadores. Recalculadas con la
        vela cerrada, 7 de las 17 no calificaban. El estudio con el que se va a
        comparar el libro solo ve velas cerradas: señal en la vela d, entrada
        en la d+1, con el límite sobre el cierre de d.

        Aquí la vela de señal es la última con fecha ANTERIOR a hoy, también
        fuera de sesión: tras el cierre la de hoy ya está completa, pero
        esperar a mañana no cambia nada —la entrada sería mañana igual— y la
        regla queda sin depender de la hora.

        Args:
            simbolo: Ticker.
            hoy_mercado: Fecha de mercado en curso, ``YYYY-MM-DD``.
            resumen_cuenta: Cifras de la cuenta, para dimensionar.
            limites: Bloque ``stop_and_target`` de la configuración.

        Returns:
            La señal si califica y la regla la dimensiona; ``None`` si no
            califica, falta histórico, o el riesgo la bloquea.
        """
        marco = self._obtener_historico(simbolo)
        if marco is None or marco.empty:
            return None
        fechas = pd.to_datetime(marco["date"]).dt.strftime("%Y-%m-%d")
        cerrado = marco[fechas < hoy_mercado].reset_index(drop=True)
        if cerrado.empty:
            return None

        analizador = TechnicalAnalyzer(self.config.symbol_config(simbolo))
        tecnico = analizador.analizar(simbolo, cerrado)
        if tecnico is None or tecnico.indicadores_alcistas < analizador.confluencia_minima:
            return None

        precio = float(cerrado["close"].iloc[-1])
        mecanica = self._evaluacion_mecanica(
            simbolo, precio, cerrado, tecnico, resumen_cuenta, limites
        )
        atr = self._atr_mecanico(cerrado, limites)
        if not mecanica.utilizable or atr is None:
            return None
        return SenalCerrada(
            fecha=str(fechas[fechas < hoy_mercado].iloc[-1]),
            confluencia=int(tecnico.indicadores_alcistas),
            precio=precio,
            mecanica=mecanica,
            inicio_ventana=str(fechas.iloc[0]),
            atr=atr,
        )

    @staticmethod
    def _libre_como_el_gemelo(simbolo: str, fecha_senal: str, salidas: Dict[str, str]) -> bool:
        """¿Puede nacer una señal en esta vela, según la regla del gemelo?

        Solo en una vela POSTERIOR a la última salida del símbolo; ver
        :func:`ultima_salida_por_simbolo`. Va en DEBUG y no en INFO porque el
        caso dura uno o dos días y el panorama pasa trece veces por sesión.

        Args:
            simbolo: Ticker.
            fecha_senal: Fecha de la vela de señal.
            salidas: Resultado de :func:`ultima_salida_por_simbolo`.

        Returns:
            ``True`` si la vela es posterior a la última salida, o no hubo salida.
        """
        salida = salidas.get(simbolo)
        if salida is None or fecha_senal > salida:
            return True
        logger.debug(
            "Libro sombra: %s no reentra con la vela del %s; la anterior salió el %s "
            "y el gemelo solo reentra con una vela posterior a la salida.",
            simbolo,
            fecha_senal,
            salida,
        )
        return False

    def _avanzar_operaciones_sombra(
        self,
        operaciones: List[OperacionSombra],
        duracion: str,
        maximo_velas: int,
        hoy_mercado: str,
        etiqueta: str,
    ) -> List[str]:
        """Avanza las operaciones vivas de un libro sombra cualquiera.

        Compartido entre el libro base y la variante. **Avanzar ocurre siempre**,
        también cuando la variante no puede evaluar su régimen: el filtro
        gobierna ENTRADAS, y una posición ya abierta sigue su stop y su target
        pase lo que pase. Pararla porque hoy no se pudo leer el índice
        inventaría una salida que no ocurrió.

        Solo se pide histórico de los símbolos que lo necesitan, y sale de la
        caché de 4 horas que el panorama ya llenó: coste cero.

        Args:
            operaciones: Todas las del libro; se filtran las vivas aquí.
            duracion: Ventana de histórico a pedir.
            maximo_velas: Plazo máximo antes de cerrar por tiempo.
            hoy_mercado: Fecha de mercado en curso, cuya vela no se resuelve.
            etiqueta: Nombre del libro para el registro.

        Returns:
            Lista de ``"SIMBOLO:estado"`` de las que cambiaron.
        """
        avanzadas: List[str] = []
        pendientes_por_simbolo: Dict[str, List[OperacionSombra]] = {}
        for operacion in operaciones:
            if operacion.viva:
                pendientes_por_simbolo.setdefault(operacion.simbolo, []).append(operacion)

        for simbolo, grupo in pendientes_por_simbolo.items():
            marco = self._obtener_historico(
                simbolo,
                duracion_minima=duracion,
                permitir_no_declarado=True,
            )
            if marco is None or marco.empty:
                logger.debug("%s: sin histórico de %s, no se avanza.", etiqueta, simbolo)
                continue
            for operacion in grupo:
                if avanzar(operacion, marco, maximo_velas, hoy_mercado):
                    avanzadas.append(f"{simbolo}:{operacion.estado}")
        return avanzadas

    def actualizar_libro_sombra_variante(self, panorama: Panorama) -> Dict[str, Any]:
        """Registra qué habría hecho el camino mecánico CON el filtro candidato.

        La regla se congeló el 07/10/2026, antes de escribir este método:
        **media de 50 sesiones del índice más enfriamiento de 16 sesiones tras
        stop**. Una sola variante. Si al leer esto aparece la tentación de
        "probar también el 15 o el 17", esa es la señal de que se está
        repitiendo el error que todo el estudio del 06-07/10 trató de evitar: se
        miraron más de veinte celdas en los mismos diez años, y cualquier plazo
        elegido después de ver la tabla está elegido mirando el resultado.

        Lo que esta variante mide es si la regla **acierta hacia adelante**, con
        datos que todavía no existen. Eso tarda, y el silencio es el resultado
        funcionando, no un fallo.

        Tres diferencias con el libro base, y ninguna más:

        1. Una señal solo nace si el **régimen** lo permite, evaluado con la
           última sesión CERRADA del índice. Nunca con la vela de hoy a medio
           formar: el régimen podría voltearse entre pasadas del mismo día y dos
           señales del mismo día quedarían bajo regímenes distintos.
        2. Una señal no nace si el símbolo está **enfriándose** tras un stop de
           esta misma variante, contado en sesiones de mercado.
        3. Si el índice no se puede obtener o no da para la media, **no nace
           nada y se cuenta**. Nunca se asume el último régimen conocido: un
           régimen asumido fabrica datos en silencio, y un hueco contado se
           audita.

        Avanzar las operaciones vivas ocurre SIEMPRE, incluso sin régimen: el
        filtro gobierna entradas, no salidas.

        Args:
            panorama: El panorama recién calculado.

        Returns:
            Diccionario con ``nacidas``, ``avanzadas``, ``bloqueadas_regimen``,
            ``bloqueadas_enfriamiento``, ``sin_regimen`` y ``resumen``. Vacío si
            la variante está desactivada o no hay almacén inyectado.
        """
        if self.libro_sombra_variante is None:
            return {}

        ajustes = self.config.risk.get("libro_sombra_variante", {}) or {}
        if not ajustes.get("enabled", True):
            return {}

        base = self.config.risk.get("libro_sombra", {}) or {}
        # El margen del límite sale de la MISMA clave que lee el ejecutor real,
        # igual que en el libro base: copiar el número dejaría la variante
        # midiendo una entrada que el bot no intenta.
        margen = float(
            self.config.interactive_brokers.get(
                "entry_limit_slippage_delayed_pct", 0.006
            )
        )
        maximo_velas = int(base.get("max_holding_sessions", 250))
        duracion = str(base.get("history_duration", "2 Y"))

        ventana = int(ajustes.get("regimen_ventana_sesiones", 50))
        enfriamiento = int(ajustes.get("enfriamiento_sesiones", 16))
        simbolo_indice = str(ajustes.get("indice", "SPY"))

        hoy_mercado = str(ahora_mercado(self.config.market_timezone).date())
        operaciones = self.libro_sombra_variante.operaciones()

        # --- El régimen, de la última sesión cerrada -------------------------
        indice = None
        try:
            indice = self._obtener_historico(
                simbolo_indice, duracion_minima=duracion, permitir_no_declarado=True
            )
        except Exception as error:  # el índice no debe poder tumbar la medición
            logger.warning(
                "Variante: no se pudo obtener el índice %s (%s). No nacen señales "
                "en esta pasada; las vivas se avanzan igual.",
                simbolo_indice,
                error,
            )

        regimen: Optional[bool] = None
        if indice is not None and not indice.empty:
            regimen = regimen_de_la_ultima_sesion_cerrada(indice, ventana, hoy_mercado)

        nacidas: List[str] = []
        bloqueadas_regimen: List[str] = []
        bloqueadas_enfriamiento: List[str] = []
        sin_regimen = regimen is None

        if sin_regimen:
            logger.info(
                "Variante: régimen desconocido (índice %s, media de %s sesiones). "
                "No nace ninguna señal en esta pasada y queda contado.",
                simbolo_indice,
                ventana,
            )
        else:
            limites = self.config.risk["stop_and_target"]
            vivas = {op.simbolo for op in operaciones if op.viva}
            registradas = {(op.simbolo, op.fecha_senal) for op in operaciones}
            salidas = ultima_salida_por_simbolo(operaciones)
            for fila in panorama.filas:
                if fila.simbolo in vivas or fila.halted:
                    continue
                # La misma señal que el libro base, con la vela CERRADA: la
                # variante solo puede diferir del base en el régimen y el
                # enfriamiento, y en nada más. Por eso también libera igual.
                senal = self._senal_de_vela_cerrada(
                    fila.simbolo, hoy_mercado, panorama.resumen_cuenta, limites
                )
                if senal is None or (fila.simbolo, senal.fecha) in registradas:
                    continue
                if not self._libre_como_el_gemelo(fila.simbolo, senal.fecha, salidas):
                    continue

                if not regimen:
                    bloqueadas_regimen.append(fila.simbolo)
                    continue

                sesiones = self._sesiones_enfriando(
                    fila.simbolo, operaciones, indice, hoy_mercado
                )
                # `<=`, no `<`: `sesiones` cuenta desde la salida HASTA la vela de
                # señal incluida, y el gemelo bloquea hasta `indice_salida + 1 +
                # enfriamiento` (repetir_senales): 16 sesiones enteras de
                # enfriamiento, señal desde la X+17. Con `<` se reentraba una
                # sesión antes que la regla congelada (M-29, M-62).
                if sesiones is not None and sesiones <= enfriamiento:
                    bloqueadas_enfriamiento.append(f"{fila.simbolo}:{sesiones}")
                    continue

                mecanica = senal.mecanica
                operaciones.append(
                    OperacionSombra(
                        simbolo=fila.simbolo,
                        fecha_senal=senal.fecha,
                        senal_utc=a_iso_utc(ahora_utc()),
                        confluencia=senal.confluencia,
                        precio_referencia=round(senal.precio, 4),
                        precio_limite=round(
                            precio_limite_de_entrada(senal.precio, margen), 4
                        ),
                        stop=round(float(mecanica.stop), 4),
                        target=round(float(mecanica.target), 4),
                        cantidad=int(mecanica.cantidad),
                        inicio_ventana=senal.inicio_ventana,
                        atr=senal.atr,
                    )
                )
                vivas.add(fila.simbolo)
                registradas.add((fila.simbolo, senal.fecha))
                nacidas.append(fila.simbolo)
                logger.info(
                    "Variante: nace señal de %s con la vela cerrada del %s a %.2f "
                    "(confluencia %s).",
                    fila.simbolo,
                    senal.fecha,
                    senal.precio,
                    senal.confluencia,
                )

        avanzadas = self._avanzar_operaciones_sombra(
            operaciones,
            duracion=duracion,
            maximo_velas=maximo_velas,
            hoy_mercado=hoy_mercado,
            etiqueta="Variante",
        )

        if nacidas or avanzadas:
            self.libro_sombra_variante.guardar(operaciones)

        return {
            "nacidas": nacidas,
            "avanzadas": avanzadas,
            "bloqueadas_regimen": bloqueadas_regimen,
            "bloqueadas_enfriamiento": bloqueadas_enfriamiento,
            "sin_regimen": sin_regimen,
            "resumen": resumir(operaciones).como_detalle(),
        }

    def _sesiones_enfriando(
        self,
        simbolo: str,
        operaciones: List[OperacionSombra],
        indice: Optional[pd.DataFrame],
        hoy_mercado: str,
    ) -> Optional[int]:
        """Sesiones transcurridas desde el último stop de un símbolo.

        Solo cuenta el STOP. Salir por target es la hipótesis confirmándose, y
        bloquear después de acertar sería otra regla con otra justificación.

        El calendario de sesiones sale del propio índice, que ya se descarga
        para el régimen: dieciséis días naturales serían unas once sesiones, así
        que contar días de calendario mediría otra cosa.

        Args:
            simbolo: Ticker.
            operaciones: Operaciones de la variante.
            indice: Velas del índice, que hacen de calendario de sesiones.
            hoy_mercado: Fecha de mercado en curso.

        Returns:
            Sesiones desde el último stop, o ``None`` si el símbolo nunca ha
            salido por stop en esta variante. ``None`` no es cero: significa que
            no hay nada que enfriar.
        """
        if indice is None or indice.empty:
            return None

        fechas = [
            op.fecha_cierre
            for op in operaciones
            if op.simbolo == simbolo
            and op.motivo_cierre == MotivoCierreSombra.STOP.value
            and op.fecha_cierre
        ]
        if not fechas:
            return None
        return sesiones_transcurridas(indice, max(fechas), hoy_mercado)

    # ------------------------------------------------------ símbolo externo
    def datos_de_simbolo_externo(self, simbolo: str) -> Dict[str, Any]:
        """Reúne, sin llamar a Claude, todo lo medible de un símbolo cualquiera.

        Sirve al comando ``/analiza`` de Telegram, para símbolos que **no** están
        en ``symbols_config.yaml``. Hace el trabajo gratis primero por una razón
        que no es el ahorro: el corte de entrenamiento del modelo hace que
        cualquier cifra que recuerde de memoria suene igual de segura que un dato
        real. Para un precio, eso es peor que no contestar. Con estos datos
        delante, Claude opina sobre números de hoy.

        PARÁMETROS PRESTADOS: un símbolo fuera del universo no tiene
        configuración de indicadores propia, así que se usan los del símbolo de
        referencia declarado en ``manual_queries.reference_symbol_for_indicators``.
        Para una acción con otra volatilidad, un RSI y unas Bollinger calibradas
        para otra descolocan la lectura. El diccionario lo declara en
        ``parametros_prestados_de`` para que el mensaje pueda advertirlo.

        Args:
            simbolo: Ticker, ya normalizado a mayúsculas.

        Returns:
            Diccionario listo para el prompt. Si algo no se pudo obtener, la
            clave viene con ``None`` y ``errores`` lo explica: una consulta con
            datos parciales sigue valiendo más que ningún dato.
        """
        ajustes = self.config.claude_api.get("manual_queries", {}) or {}
        referencia = str(ajustes.get("reference_symbol_for_indicators", "NVDA"))
        try:
            parametros = dict(self.config.symbol_config(referencia))
        except Exception:
            logger.warning(
                "El símbolo de referencia '%s' no está declarado; se usan los valores "
                "por defecto del analizador técnico.",
                referencia,
            )
            parametros = {}

        datos: Dict[str, Any] = {
            "simbolo": simbolo,
            "en_el_universo_del_bot": False,
            "parametros_prestados_de": referencia,
            "errores": [],
        }

        estado_mercado = self.ib.consultar_mercado(simbolo, permitir_no_declarado=True)
        datos["precio"] = (
            round(estado_mercado.precio, 2) if estado_mercado.precio is not None else None
        )
        datos["halted"] = estado_mercado.esta_halted
        datos["tipo_de_dato"] = estado_mercado.descripcion_tipo_dato
        if estado_mercado.error:
            datos["errores"].append(f"precio: {estado_mercado.error}")

        marco = self.ib.obtener_historico(simbolo, permitir_no_declarado=True)
        if marco is None or marco.empty:
            datos["errores"].append("histórico: IB no devolvió velas")
            datos["tecnico"] = None
        else:
            analizador = TechnicalAnalyzer(parametros)
            tecnico = analizador.analizar(simbolo, marco)
            datos["tecnico"] = tecnico.como_detalle() if tecnico is not None else None
            datos["velas"] = int(len(marco))

            limites = self.config.risk["stop_and_target"]
            serie_atr = calcular_atr(marco, int(limites["atr_period"]))
            atr = float(serie_atr.iloc[-1]) if len(serie_atr) else float("nan")
            precio_para_niveles = datos["precio"] or (
                tecnico.precio_actual if tecnico is not None else 0.0
            )

            if atr == atr and atr > 0 and precio_para_niveles > 0:
                stop, target = calcular_niveles_mecanicos(
                    precio_entrada=precio_para_niveles,
                    atr=atr,
                    multiplo_atr=float(limites["atr_stop_multiple"]),
                    distancia_minima_pct=float(limites["min_stop_distance_pct"]),
                    distancia_maxima_pct=float(limites["max_stop_distance_pct"]),
                    ratio_riesgo_beneficio=float(limites["min_risk_reward_ratio"]),
                )
                datos["atr"] = round(atr, 3)
                datos["niveles_mecanicos"] = {
                    "stop": round(stop, 2),
                    "target": round(target, 2),
                    "pct_al_stop": round(porcentaje_hasta(precio_para_niveles, stop) or 0.0, 4),
                    "pct_al_target": round(porcentaje_hasta(precio_para_niveles, target) or 0.0, 4),
                    "nota": "Calculados con las mismas reglas del bot, NO son una orden.",
                }
            else:
                datos["errores"].append("ATR: no se pudo calcular")

        noticias = self.news.obtener_noticias(simbolo)
        if noticias is not None:
            datos["noticias_criticas"] = [
                noticia.titular[:120] for noticia in list(noticias.criticas)[:5]
            ]
        else:
            datos["errores"].append("noticias: no disponibles")

        return datos

    # -------------------------------------------------------------- panorama
    def construir_panorama(
        self,
        resumen_cuenta: Optional[ResumenCuenta],
        zonas_conocidas: Optional[Dict[str, Zona]] = None,
        posiciones: Optional[Dict[str, Any]] = None,
    ) -> Panorama:
        """Calcula la foto mecánica del universo entero, sin gastar en Claude.

        Es la capa gratuita del sistema. Todo lo que devuelve sale de velas
        diarias ya cacheadas y de una consulta de precios a IB: confluencia,
        niveles de ATR, tamaño en acciones y en dólares, y distancia porcentual
        a stop y target, tanto para las posiciones abiertas como para los
        símbolos comprables.

        LIMITACIÓN QUE NO SE DEBE OLVIDAR: la señal se calcula sobre velas
        **diarias**. Entre la apertura y el cierre la confluencia casi no
        cambia, así que lo que de verdad se mueve de una pasada a otra son las
        cifras dependientes del precio. Pasar a velas horarias para "refrescar
        la señal" invalidaría el estudio walk-forward completo, que se midió
        sobre velas diarias.

        SEGUNDA LIMITACIÓN: el tamaño de los candidatos se dimensiona con
        ``factor_correlacion = 1.0``. El ciclo de entrada real calcula la
        correlación contra la cartera y puede recortar el tamaño, así que la
        cifra que sale aquí es un TECHO, nunca una promesa. El mensaje de
        Telegram lo dice explícitamente.

        Args:
            resumen_cuenta: Cifras de la cuenta, para dimensionar.
            zonas_conocidas: Zona de cada símbolo en la pasada anterior, para
                aplicar histéresis y no cambiar de tramo por un roce.
            posiciones: Posiciones ya evaluadas, si el llamador las tiene. Se
                pasan para no consultarlas dos veces en la misma pasada.

        Returns:
            El panorama. Si las consultas están bloqueadas por una pausa, viene
            vacío con el motivo dentro.
        """
        permitido, motivo = self.position_manager.consultas_permitidas()
        if not permitido:
            return Panorama(motivo=motivo)

        # Los 16 DECLARADOS, no solo los habilitados: el libro sombra come de
        # `panorama.filas` y su ritmo lo limita el numero de simbolos vigilados.
        # El ciclo de entrada sigue recorriendo `simbolos_habilitados()` por su
        # cuenta, asi que esto no cambia lo que el bot opera ni gasta una
        # llamada mas a Claude. Ver `Config.simbolos_declarados`.
        simbolos = list(self.config.simbolos_declarados())
        operables = set(self.config.simbolos_habilitados())
        if not simbolos:
            return Panorama(motivo="No hay símbolos declarados.")

        if posiciones is None:
            posiciones = self.position_manager.evaluar_todas()

        zonas_conocidas = zonas_conocidas or {}
        limites = self.config.risk["stop_and_target"]
        ajustes = self.config.risk.get("panorama", {})
        margen = float(ajustes.get("zone_margin", 0.15))
        histeresis = float(ajustes.get("zone_hysteresis", 0.03))

        # Una sola espera para los 16 símbolos. En bucle serían más de dos
        # minutos de hilo bloqueado cada media hora (ver
        # `IBIntegration.consultar_mercado_varios`).
        estados = self.ib.consultar_mercado_varios(simbolos)

        posiciones_ib = self.position_manager.obtener_posiciones_ib()
        posiciones_manuales = self.position_manager.obtener_posiciones_manuales()

        filas: List[FilaPanorama] = []
        for simbolo in simbolos:
            filas.append(
                self._fila_de_panorama(
                    simbolo=simbolo,
                    operable=simbolo in operables,
                    estado_mercado=estados.get(simbolo),
                    posicion=posiciones.get(simbolo),
                    resumen_cuenta=resumen_cuenta,
                    posiciones_ib=posiciones_ib,
                    posiciones_manuales=posiciones_manuales,
                    limites=limites,
                    zona_previa=zonas_conocidas.get(simbolo),
                    margen=margen,
                    histeresis=histeresis,
                )
            )

        return Panorama(filas=filas, resumen_cuenta=resumen_cuenta)

    @staticmethod
    def _atr_mecanico(marco: Optional[pd.DataFrame], limites: Dict[str, Any]) -> Optional[float]:
        """El ATR de la última vela del marco, el que usa la regla mecánica.

        Separado de :meth:`_niveles_mecanicos` para que el libro sombra registre
        EL MISMO número que dio el stop, no uno recalculado aparte.

        Args:
            marco: Velas diarias.
            limites: Bloque ``stop_and_target`` de la configuración.

        Returns:
            El ATR, o ``None`` si no hay marco o no se puede calcular.
        """
        if marco is None:
            return None
        serie_atr = calcular_atr(marco, int(limites["atr_period"]))
        atr = float(serie_atr.iloc[-1]) if len(serie_atr) else float("nan")
        if atr != atr or atr <= 0:  # (atr != atr) descarta NaN
            return None
        return atr

    def _niveles_mecanicos(
        self,
        precio: float,
        marco: Optional[pd.DataFrame],
        limites: Dict[str, Any],
    ) -> Optional[Tuple[float, float]]:
        """Stop y target de la regla mecánica: 2 x ATR, banda, R:B del YAML.

        **Un solo sitio para los dos que los usan**: el panorama —y con él el
        libro sombra— y, desde el 24/10/2026, la entrada nueva que se ejecuta.
        Dos copias de esta regla serían el defecto recurrente esperando: la que
        se corrige es la que alguien está leyendo.

        Args:
            precio: Precio de referencia de la entrada.
            marco: Velas diarias, para el ATR.
            limites: Bloque ``stop_and_target`` de la configuración.

        Returns:
            ``(stop, target)``, o ``None`` si falta el histórico o el ATR no se
            puede calcular. ``None`` no es un nivel por defecto: quien llama
            decide qué hacer sin niveles, y en una entrada eso es no entrar.
        """
        if precio <= 0:
            return None
        atr = self._atr_mecanico(marco, limites)
        if atr is None:
            return None
        # Sin valores por omisión (M-69): una copia de la regla aquí podría
        # separarse del YAML sin que nada lo viera. `config.py` no arranca sin ellos.
        return calcular_niveles_mecanicos(
            precio_entrada=precio,
            atr=atr,
            multiplo_atr=float(limites["atr_stop_multiple"]),
            distancia_minima_pct=float(limites["min_stop_distance_pct"]),
            distancia_maxima_pct=float(limites["max_stop_distance_pct"]),
            ratio_riesgo_beneficio=float(limites["min_risk_reward_ratio"]),
        )

    def _evaluacion_mecanica(
        self,
        simbolo: str,
        precio: float,
        marco: Optional[pd.DataFrame],
        tecnico: Optional[AnalisisTecnico],
        resumen_cuenta: Optional[ResumenCuenta],
        limites: Dict[str, Any],
    ) -> EvaluacionMecanica:
        """Calcula la operación que la regla propondría, haya posición o no.

        Pide el dimensionamiento con las posiciones **vacías**, así que salta la
        prevención de apilamiento y el tope de posiciones simultáneas. Es
        deliberado y coherente con el diseño del libro sombra: registra el
        superconjunto, y del superconjunto se simula el tope después.

        ACOPLAMIENTO QUE QUEDA, y conviene saberlo: los frenos por pérdida
        diaria, pérdida mensual y *drawdown* siguen mirando la cuenta real,
        porque viven dentro de ``calcular_tamano_posicion`` y no se pasan por
        parámetro. Si alguno se activa, el libro deja de registrar. Se acepta
        porque son globales y visibles —paran todo el bot, no un símbolo— al
        contrario que el apilamiento, que silenciaba símbolos sueltos durante
        meses sin que nada lo dijera.

        Args:
            simbolo: Ticker.
            precio: Precio actual.
            marco: Velas diarias, para el ATR.
            tecnico: Análisis técnico, solo para saber si hay datos.
            resumen_cuenta: Cifras de la cuenta, para dimensionar.
            limites: Bloque ``stop_and_target`` de la configuración.

        Returns:
            La evaluación. Viene vacía si falta el ATR o el histórico.
        """
        if tecnico is None:
            return EvaluacionMecanica()
        niveles = self._niveles_mecanicos(precio, marco, limites)
        if niveles is None:
            return EvaluacionMecanica()
        stop, target = niveles

        riesgo = self.risk_manager.calcular_tamano_posicion(
            simbolo=simbolo,
            precio_entrada=precio,
            stop_loss=stop,
            profit_target=target,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib={},
            posiciones_manuales={},
        )

        return EvaluacionMecanica(
            stop=stop,
            target=target,
            cantidad=riesgo.cantidad if riesgo.permitido else 0,
            riesgo_usd=riesgo.riesgo_total_usd if riesgo.permitido else None,
            capital_usd=riesgo.capital_comprometido if riesgo.permitido else None,
            bloqueo=None if riesgo.permitido else riesgo.motivo,
            codigo_bloqueo=None if riesgo.permitido else riesgo.motivo_codigo,
        )

    def _fila_de_panorama(
        self,
        simbolo: str,
        operable: bool,
        estado_mercado: Optional[Any],
        posicion: Optional[Any],
        resumen_cuenta: Optional[ResumenCuenta],
        posiciones_ib: Dict[str, Any],
        posiciones_manuales: Dict[str, Any],
        limites: Dict[str, Any],
        zona_previa: Optional[Zona],
        margen: float,
        histeresis: float,
    ) -> FilaPanorama:
        """Construye la fila de un símbolo.

        Separado de :meth:`construir_panorama` porque tiene dos ramas muy
        distintas —posición abierta contra candidato— y mezclarlas con el bucle
        haría que un ``return`` temprano se saltara símbolos enteros.

        Args:
            simbolo: Ticker.
            estado_mercado: Precio y halt, o ``None`` si no se pudo consultar.
            posicion: Posición abierta, si la hay.
            resumen_cuenta: Cifras de la cuenta.
            posiciones_ib: Posiciones según IB, para el dimensionamiento.
            posiciones_manuales: Posiciones declaradas a mano.
            limites: Bloque ``stop_and_target`` de la configuración de riesgo.
            zona_previa: Tramo en el que estaba en la pasada anterior.
            margen: Ancho del tramo "junto a" un nivel.
            histeresis: Cuánto hay que rebasar la frontera para cambiar de tramo.

        Returns:
            La fila, siempre. Cuando falta un dato se devuelve con ``nota``
            explicando qué faltó, nunca se omite el símbolo: un símbolo ausente
            del mensaje se leería como "no pasa nada aquí", que es mentira.
        """
        minimo = int(self.config.symbol_config(simbolo).get("confluencia_minima_indicadores", 3))
        hay_posicion = posicion is not None
        halted = bool(estado_mercado.esta_halted) if estado_mercado is not None else False

        tecnico, marco = self._analizar_tecnico(simbolo)
        confluencia = tecnico.indicadores_alcistas if tecnico is not None else None

        # El precio de una posición abierta se toma de la propia posición: es
        # el número sobre el que se calculó su P&L, y enseñar un precio distinto
        # del que explica la ganancia sería confuso sin aportar nada.
        if hay_posicion:
            precio = float(posicion.precio_actual) or None
        else:
            precio = estado_mercado.precio if estado_mercado is not None else None

        base = dict(
            simbolo=simbolo,
            operable=operable,
            precio=precio,
            confluencia=confluencia,
            confluencia_minima=minimo,
            califica=confluencia is not None and confluencia >= minimo,
            hay_posicion=hay_posicion,
            halted=halted,
        )

        if precio is None or precio <= 0:
            motivo = ""
            if estado_mercado is not None and estado_mercado.error:
                motivo = f": {estado_mercado.error}"
            # Los niveles REALES se conservan aunque no haya precio, y no es
            # cosmetico: este retorno ocurre antes de la rama de posicion, asi
            # que hasta el 21/10/2026 tiraba un stop y un target que ya tenia en
            # mano. El mensaje decia "Sin precio" sin poder decir que habia en
            # riesgo ni donde estaba la proteccion. Medido con una sonda: con
            # precio la fila trae 110/150 y sin precio traia None/None.
            niveles = (
                {"stop": posicion.stop_loss, "target": posicion.profit_target}
                if hay_posicion
                else {}
            )
            return FilaPanorama(**base, **niveles, nota=f"Sin precio{motivo}")

        # --- Evaluación mecánica, para TODOS -------------------------------
        # Se calcula antes de ramificar y sin mirar si hay posición. El libro
        # sombra la necesita así: leía de `Panorama.candidatos`, que excluye los
        # símbolos con posición abierta, y como esa posición depende de qué
        # aprobó el usuario, heredaba justo el sesgo que existe para eliminar.
        mecanica = self._evaluacion_mecanica(
            simbolo=simbolo,
            precio=precio,
            marco=marco,
            tecnico=tecnico,
            resumen_cuenta=resumen_cuenta,
            limites=limites,
        )
        base["mecanica"] = mecanica

        # --- Rama 1: posición abierta -------------------------------------
        # Los niveles son los REALES colocados en IB, no los mecánicos. Enseñar
        # un stop calculado cuando hay otro vivo en el broker sería enseñar una
        # protección que no existe.
        if hay_posicion:
            stop = posicion.stop_loss
            target = posicion.profit_target
            zona = (
                clasificar_zona(precio, stop, target, zona_previa, margen, histeresis)
                if stop is not None and target is not None
                else None
            )
            return FilaPanorama(
                **base,
                stop=stop,
                target=target,
                pct_al_stop=porcentaje_hasta(precio, stop),
                pct_al_target=porcentaje_hasta(precio, target),
                zona=zona,
                cantidad_abierta=posicion.cantidad,
                precio_entrada=posicion.precio_entrada,
                pnl_usd=posicion.pnl_no_realizado,
                pnl_pct=posicion.pnl_no_realizado_pct / 100.0,
                nota="" if stop is not None and target is not None else "Sin niveles conocidos",
            )

        # --- Rama 2: candidato --------------------------------------------
        if marco is None or tecnico is None:
            return FilaPanorama(**base, nota="Sin histórico para calcular indicadores")
        if mecanica.stop is None or mecanica.target is None:
            return FilaPanorama(**base, nota="ATR no disponible")

        stop, target = mecanica.stop, mecanica.target

        # El dimensionamiento que se ENSEÑA pasa por el gestor de riesgo con las
        # posiciones reales, para que incluya el apilamiento y el tope de 8: lo
        # que se muestra tiene que ser lo que `/execute` podría comprar de
        # verdad. La evaluación mecánica de arriba es otra cosa y va al libro.
        riesgo = self.risk_manager.calcular_tamano_posicion(
            simbolo=simbolo,
            precio_entrada=precio,
            stop_loss=stop,
            profit_target=target,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib=posiciones_ib,
            posiciones_manuales=posiciones_manuales,
        )

        return FilaPanorama(
            **base,
            stop=stop,
            target=target,
            pct_al_stop=porcentaje_hasta(precio, stop),
            pct_al_target=porcentaje_hasta(precio, target),
            # Un candidato NO tiene tramo, y no es un olvido. Sus niveles se
            # calculan a partir del precio de AHORA, así que el avance vale
            # siempre 1/(1+ratio) —0,20 con el ratio 4,0 vigente— para todos los
            # símbolos y en todas las pasadas. Guardarlo fingiría una posición
            # dentro de un recorrido que el precio todavía no ha empezado; con
            # un ratio de 6,0 el valor caería a 0,14 y el panorama etiquetaría
            # "junto al stop" a cada compra posible.
            zona=None,
            cantidad=riesgo.cantidad if riesgo.permitido else 0,
            riesgo_usd=riesgo.riesgo_total_usd if riesgo.permitido else None,
            capital_usd=riesgo.capital_comprometido if riesgo.permitido else None,
            bloqueo=None if riesgo.permitido else riesgo.motivo,
            # El código va aparte del texto: el texto lleva cifras que cambian en
            # cada pasada y el código no. Es lo que permite que el log nombre la
            # puerta en vez de decir solo "bloqueado".
            codigo_bloqueo=None if riesgo.permitido else riesgo.motivo_codigo,
        )

    # -------------------------------------------------------------- monitoreo
    def monitorear_posiciones(self, resumen_cuenta: Optional[ResumenCuenta]) -> Dict[str, Any]:
        """Monitorea las posiciones abiertas, consolidando en una sola llamada.

        Args:
            resumen_cuenta: Cifras de la cuenta.

        Returns:
            Diccionario con el resultado del monitoreo por símbolo.
        """
        permitido, motivo = self.position_manager.consultas_permitidas()
        if not permitido:
            return {"monitoreado": False, "motivo": motivo}

        posiciones = self.position_manager.evaluar_todas()
        if not posiciones:
            return {"monitoreado": False, "motivo": "No hay posiciones abiertas."}

        # --- Muestreo de halt con posición abierta ---------------------------
        # `evaluar_todas` ya consultó el mercado de cada símbolo, así que el
        # estado de halt viene incluido sin coste adicional.
        #
        # Se notifica AUNQUE EL PRECIO NO SE HAYA MOVIDO. Es justo lo contrario
        # de lo que decidiría el filtro local: durante un halt el precio está
        # congelado por definición, así que el filtro concluiría "nada relevante
        # cambió" y el usuario no se enteraría de nada. El halt en sí es la
        # señal, no el movimiento.
        avisos_halt: List[Dict[str, Any]] = []
        for simbolo, posicion in posiciones.items():
            transicion = self.position_manager.procesar_transicion_halt(simbolo, posicion.halted)

            if transicion is TransicionHalt.ENTRO_EN_HALT:
                avisos_halt.append(
                    {
                        "simbolo": simbolo,
                        "transicion": transicion.value,
                        "mensaje": (
                            f"⚠️ *{simbolo} está HALTED* y tienes posición abierta\n\n"
                            f"{posicion.cantidad} acciones a ${posicion.precio_entrada:.2f}.\n\n"
                            f"El último precio negociado antes de la suspensión fue "
                            f"${posicion.precio_actual:.2f}, pero **no es el precio de ahora**: "
                            f"mientras dure el halt no hay cotización nueva, así que cualquier "
                            f"P&L que veas está calculado sobre ese número congelado.\n\n"
                            f"Tus órdenes de protección GTC siguen colocadas en IB, pero **no "
                            f"pueden ejecutarse** mientras el instrumento esté detenido: no hay "
                            f"mercado donde hacerlo. A la reapertura el precio puede saltar por "
                            f"encima del stop y ejecutarlo bastante por debajo de su nivel.\n\n"
                            f"No hay ninguna acción que puedas tomar ahora. Te avisaré cuando "
                            f"vuelva a negociarse."
                        ),
                    }
                )
                self.journal.registrar(
                    TipoEvento.BLOQUEO_INSTRUMENTO_HALTED,
                    simbolo=simbolo,
                    cantidad=posicion.cantidad,
                    precio=posicion.precio_actual,
                    detalle={
                        "motivo": "instrumento halted",
                        "origen": "monitoreo_con_posicion_abierta",
                        "transicion": transicion.value,
                        "posicion_abierta": True,
                        "precio_obsoleto": True,
                    },
                )

            elif transicion is TransicionHalt.SALIO_DE_HALT:
                avisos_halt.append(
                    {
                        "simbolo": simbolo,
                        "transicion": transicion.value,
                        "mensaje": (
                            f"✅ *{simbolo} volvió a negociarse*\n\n"
                            f"El halt terminó. El precio y el P&L de tu posición vuelven a ser "
                            f"actuales, y tus órdenes de protección GTC pueden ejecutarse otra "
                            f"vez con normalidad.\n\n"
                            f"Precio actual: ${posicion.precio_actual:.2f}."
                        ),
                    }
                )

        contextos = []
        motivos_por_simbolo: Dict[str, str] = {}

        for simbolo, posicion in posiciones.items():
            tecnico, _ = self._analizar_tecnico(simbolo)
            noticias = self.news.obtener_noticias(simbolo)

            decision = self.filtro.evaluar_monitoreo(
                simbolo=simbolo,
                analisis=tecnico,
                posicion=posicion,
                noticias=noticias,
            )
            motivos_por_simbolo[simbolo] = decision.resumen

            if not decision.llamar_a_ia:
                continue

            contextos.append(
                self.combinador.combinar(
                    simbolo=simbolo,
                    precio_actual=posicion.precio_actual,
                    tecnico=tecnico,
                    noticias=noticias,
                    posicion=posicion,
                    cuenta=self._resumen_cuenta_compacto(resumen_cuenta),
                )
            )

        if not contextos:
            return {
                "monitoreado": True,
                "llamada_ia": False,
                "motivos": motivos_por_simbolo,
                "avisos_halt": avisos_halt,
            }

        # Consolidación: un solo prompt para todos los símbolos que lo ameritan.
        consolidado = self.combinador.consolidar_para_una_llamada(contextos)
        respuesta = self.claude.analizar_con_escalamiento(
            consolidado, TipoAnalisisSolicitado.MANTENER_O_AJUSTAR.value
        )

        return {
            "monitoreado": True,
            "llamada_ia": True,
            "motivos": motivos_por_simbolo,
            "respuesta": respuesta,
            "avisos_halt": avisos_halt,
            "posiciones": {s: p.como_detalle() for s, p in posiciones.items()},
        }

    # ------------------------------------------------------------ auxiliares
    @staticmethod
    def _resumen_cuenta_compacto(resumen: Optional[ResumenCuenta]) -> Dict[str, Any]:
        """Reduce el resumen de cuenta a lo que Claude necesita saber.

        No se envía el número de cuenta ni ningún identificador: el modelo no
        lo necesita para analizar y no hay razón para que ese dato salga del
        sistema.

        Args:
            resumen: Cifras de la cuenta.

        Returns:
            Diccionario compacto, vacío si no hay datos.
        """
        if resumen is None:
            return {}
        return {
            "patrimonio_liquido": round(resumen.patrimonio_liquido, 2),
            "poder_compra": round(resumen.poder_compra, 2),
            "pnl_no_realizado": round(resumen.pnl_no_realizado, 2),
            "day_trades_restantes": resumen.day_trades_restantes,
        }
