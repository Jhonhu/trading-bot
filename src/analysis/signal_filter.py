"""Filtro local previo a cualquier llamada a Claude.

Este módulo existe por una razón de costo: el presupuesto mensual de Claude API
es de $15 USD, y llamar al modelo cada 30 minutos para que responda "no ha
pasado nada relevante" lo agotaría en días sin aportar una sola decisión útil.

El filtro decide **localmente** (sin gastar un token) si algo cambió lo
suficiente como para justificar una llamada:

* el precio se movió más de ``min_price_change_pct_to_trigger`` (1.5%),
* el RSI cruzó un umbral de sobrecompra o sobreventa,
* el precio se acercó al stop-loss o al profit target,
* hay una noticia clasificada como ``CRITICAL``.

Además cumple una función que no es de costo sino de **seguridad**: verifica si
ya existe una posición abierta en el símbolo. Si la hay, el ciclo de entrada no
puede pedir un análisis de "nueva entrada" — debe pedir uno de "mantener o
ajustar la posición existente". Ver docs/APPROVAL_FLOW_GUIDE.md.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from src.analysis.news import ResumenNoticias
from src.analysis.technical import AnalisisTecnico
from src.logger_config import get_logger
from src.timeutils import ahora_mercado
from src.trading.position_manager import EstadoPosicion
from src.trading.state_store import TipoRecomendacion

logger = get_logger(__name__)


class TipoAnalisisSolicitado(str, Enum):
    """Qué tipo de análisis debe pedirse a Claude, si es que se pide alguno."""

    NUEVA_ENTRADA = "nueva_entrada"
    MANTENER_O_AJUSTAR = "mantener_o_ajustar"
    NINGUNO = "ninguno"


@dataclass
class DecisionFiltro:
    """Veredicto del filtro local.

    Attributes:
        llamar_a_ia: ``True`` si vale la pena gastar una llamada a Claude.
        tipo_analisis: Qué debe pedírsele al modelo.
        tipo_recomendacion: Tipo de recomendación que producirá el ciclo.
        motivos: Qué disparadores se activaron.
        hay_posicion_abierta: Si ya existe exposición en el símbolo.
        resumen: Explicación en una línea, para el log.
    """

    llamar_a_ia: bool
    tipo_analisis: str
    tipo_recomendacion: str
    motivos: List[str] = field(default_factory=list)
    hay_posicion_abierta: bool = False
    resumen: str = ""


class SignalFilter:
    """Decide si se justifica una llamada a Claude y de qué tipo.

    Attributes:
        config: Configuración global.
    """

    def __init__(self, config: Any) -> None:
        """Inicializa el filtro.

        Args:
            config: Configuración global (:class:`src.config.Config`).
        """
        self.config = config

    @property
    def _config_costos(self) -> Dict[str, Any]:
        """Sección ``cost_optimization`` de config.yaml."""
        return self.config.cost_optimization

    def evaluar_ciclo_de_entrada(
        self,
        simbolo: str,
        analisis: Optional[AnalisisTecnico],
        hay_posicion_abierta: bool,
        noticias: Optional[ResumenNoticias] = None,
    ) -> DecisionFiltro:
        """Evalúa un ciclo de entrada (pre-análisis viernes o pre-market lunes).

        A diferencia del monitoreo rutinario, un ciclo de entrada **siempre**
        justifica una llamada: son solo dos veces por semana y son el momento
        en que se toma la decisión importante. Lo que sí decide el filtro aquí
        es **qué tipo** de análisis pedir.

        Args:
            simbolo: Ticker.
            analisis: Análisis técnico ya calculado.
            hay_posicion_abierta: Si ya existe exposición en el símbolo.
            noticias: Resumen de noticias, si se consultó.

        Returns:
            El veredicto del filtro.
        """
        motivos: List[str] = []

        if analisis is None:
            return DecisionFiltro(
                llamar_a_ia=False,
                tipo_analisis=TipoAnalisisSolicitado.NINGUNO.value,
                tipo_recomendacion=TipoRecomendacion.NUEVA_ENTRADA.value,
                hay_posicion_abierta=hay_posicion_abierta,
                resumen=(
                    f"No se pudo calcular el análisis técnico de {simbolo} (histórico "
                    f"insuficiente o datos incompletos). No se llama a Claude: sería pedirle "
                    f"una decisión sobre datos que no existen."
                ),
            )

        # --- Prevención de apilamiento ---------------------------------------
        if hay_posicion_abierta:
            motivos.append("Ya existe una posición abierta en este símbolo")
            resumen = (
                f"{simbolo} ya tiene posición abierta. El análisis será de tipo ESTADO ACTUAL "
                f"(mantener o ajustar), nunca de nueva entrada: una segunda entrada apilaría "
                f"exposición y rompería el límite de riesgo por operación."
            )
            logger.info(resumen)
            return DecisionFiltro(
                llamar_a_ia=True,
                tipo_analisis=TipoAnalisisSolicitado.MANTENER_O_AJUSTAR.value,
                tipo_recomendacion=TipoRecomendacion.ESTADO_ACTUAL.value,
                motivos=motivos,
                hay_posicion_abierta=True,
                resumen=resumen,
            )

        # --- Confluencia técnica ---------------------------------------------
        if analisis.confluencia_suficiente:
            motivos.append(
                f"Confluencia alcanzada: {analisis.indicadores_alcistas} indicadores alcistas"
            )
        else:
            motivos.append(
                f"Confluencia insuficiente: solo {analisis.indicadores_alcistas} indicadores "
                f"alcistas de los {len(analisis.lecturas)} evaluados"
            )

        if noticias and noticias.hay_criticas:
            motivos.append(f"{len(noticias.criticas)} noticia(s) CRITICAL detectadas")

        # --- No preguntar por una entrada que el sistema no tomaría ----------
        # El sistema aplica su propio umbral POR ENCIMA del criterio del modelo:
        # un COMPRAR por debajo de la confluencia mínima se descarta igual en
        # `_construir_nueva_entrada`. Así que la llamada no puede cambiar el
        # resultado — solo cuesta.
        #
        # Y medido: 45 análisis por debajo del umbral, CERO compras. Ni una.
        if not analisis.confluencia_suficiente and self._salta_llamada_por_confluencia(
            simbolo, analisis
        ):
            resumen = (
                f"Ciclo de entrada para {simbolo}: {analisis.indicadores_alcistas} de "
                f"{len(analisis.lecturas)} indicadores alcistas, por debajo del umbral. "
                f"NO se llama a Claude: el sistema descartaría un COMPRAR suyo de todas "
                f"formas, y por debajo del umbral nunca ha dicho COMPRAR en 45 análisis "
                f"medidos. {'; '.join(motivos)}."
            )
            logger.info(resumen)
            return DecisionFiltro(
                llamar_a_ia=False,
                tipo_analisis=TipoAnalisisSolicitado.NINGUNO.value,
                tipo_recomendacion=TipoRecomendacion.NUEVA_ENTRADA.value,
                motivos=motivos,
                hay_posicion_abierta=False,
                resumen=resumen,
            )

        resumen = (
            f"Ciclo de entrada para {simbolo}: sin posición abierta, se pedirá análisis de "
            f"NUEVA ENTRADA. {'; '.join(motivos)}."
        )
        logger.info(resumen)

        return DecisionFiltro(
            llamar_a_ia=True,
            tipo_analisis=TipoAnalisisSolicitado.NUEVA_ENTRADA.value,
            tipo_recomendacion=TipoRecomendacion.NUEVA_ENTRADA.value,
            motivos=motivos,
            hay_posicion_abierta=False,
            resumen=resumen,
        )

    def _salta_llamada_por_confluencia(
        self, simbolo: str, analisis: AnalisisTecnico
    ) -> bool:
        """Decide si saltarse la llamada, dejando pasar la muestra de control.

        La muestra de control es la parte que importa. Las 45 observaciones que
        justifican este filtro existen porque se llamaba; al cerrar la puerta se
        corta la fuente de datos que prueba que la puerta es segura. Si cambiara
        el modelo, el prompt o el comportamiento del mercado, nunca nos
        enteraríamos y el filtro se volvería autojustificante.

        Así que 1 de cada N análisis por debajo del umbral se llama igual y su
        veredicto queda en la bitácora. Con ~8 análisis bajos por semana y N=10
        son unos $0,02 al mes.

        El muestreo es DETERMINISTA, por hash del símbolo y la fecha de mercado:
        reproducible, sin estado que guardar, y fijable en un test. Con un RNG,
        un test tendría que parchear el azar y la cobertura dependería de la
        semilla.

        Args:
            simbolo: Ticker.
            analisis: Análisis técnico, ya sabido insuficiente.

        Returns:
            ``True`` si hay que saltarse la llamada.
        """
        if not bool(self._config_costos.get("skip_ai_call_below_confluence", False)):
            return False

        cada = int(self._config_costos.get("ai_call_sample_rate_below_confluence", 0))
        if cada <= 1:
            # 0 desactiva la muestra; 1 la llamaría siempre, que es no filtrar.
            return cada != 1

        hoy = ahora_mercado(self.config.market_timezone).date().isoformat()
        huella = hashlib.sha256(f"{simbolo}:{hoy}".encode("utf-8")).hexdigest()
        if int(huella, 16) % cada == 0:
            logger.info(
                "%s cae en la muestra de control (1 de cada %s): se llama a Claude pese a "
                "la confluencia baja (%s) para que la evidencia del filtro siga viva.",
                simbolo,
                cada,
                analisis.indicadores_alcistas,
            )
            return False

        return True

    def evaluar_monitoreo(
        self,
        simbolo: str,
        analisis: Optional[AnalisisTecnico],
        posicion: Optional[EstadoPosicion],
        noticias: Optional[ResumenNoticias] = None,
        precio_ultimo_analisis: Optional[float] = None,
        rsi_ultimo_analisis: Optional[float] = None,
    ) -> DecisionFiltro:
        """Evalúa si el monitoreo rutinario justifica una llamada a Claude.

        Este es el caso que más veces se ejecuta (cada 30 minutos con mercado
        abierto) y donde el filtro ahorra la mayor parte del presupuesto.

        Args:
            simbolo: Ticker.
            analisis: Análisis técnico actual.
            posicion: Estado de la posición abierta, si la hay.
            noticias: Resumen de noticias.
            precio_ultimo_analisis: Precio en la última llamada a Claude.
            rsi_ultimo_analisis: RSI en la última llamada a Claude.

        Returns:
            El veredicto del filtro.
        """
        motivos: List[str] = []

        # Sin posición abierta no hay nada que monitorear: las entradas nuevas
        # solo se evalúan en los ciclos de viernes y lunes.
        if self._config_costos.get("monitor_only_open_positions", True) and posicion is None:
            return DecisionFiltro(
                llamar_a_ia=False,
                tipo_analisis=TipoAnalisisSolicitado.NINGUNO.value,
                tipo_recomendacion=TipoRecomendacion.ESTADO_ACTUAL.value,
                hay_posicion_abierta=False,
                resumen=f"{simbolo} no tiene posición abierta; no se monitorea.",
            )

        if analisis is None:
            return DecisionFiltro(
                llamar_a_ia=False,
                tipo_analisis=TipoAnalisisSolicitado.NINGUNO.value,
                tipo_recomendacion=TipoRecomendacion.ESTADO_ACTUAL.value,
                hay_posicion_abierta=posicion is not None,
                resumen=f"Sin análisis técnico válido para {simbolo}; no se llama a Claude.",
            )

        umbral_precio = float(self._config_costos.get("min_price_change_pct_to_trigger", 1.5))

        # --- Disparador 1: movimiento de precio -------------------------------
        if precio_ultimo_analisis and precio_ultimo_analisis > 0:
            variacion = abs(
                (analisis.precio_actual - precio_ultimo_analisis) / precio_ultimo_analisis * 100
            )
            if variacion >= umbral_precio:
                motivos.append(
                    f"El precio se movió {variacion:.2f}% desde el último análisis "
                    f"(umbral {umbral_precio}%)"
                )
        elif abs(analisis.cambio_pct) >= umbral_precio:
            motivos.append(
                f"El precio se movió {analisis.cambio_pct:.2f}% respecto al cierre previo"
            )

        # --- Disparador 2: cruce de umbral de RSI ------------------------------
        lectura_rsi = next((l for l in analisis.lecturas if l.nombre == "rsi"), None)
        if lectura_rsi is not None:
            params = self.config.symbol_config(simbolo).get("indicadores", {})
            sobrecompra = float(params.get("rsi_sobrecompra", 70))
            sobreventa = float(params.get("rsi_sobreventa", 30))
            actual = lectura_rsi.valor

            if actual >= sobrecompra or actual <= sobreventa:
                motivos.append(f"RSI en zona extrema ({actual:.1f})")
            elif rsi_ultimo_analisis is not None:
                cruzo = (rsi_ultimo_analisis < 50 <= actual) or (rsi_ultimo_analisis >= 50 > actual)
                if cruzo:
                    motivos.append(
                        f"El RSI cruzó el nivel 50 ({rsi_ultimo_analisis:.1f} → {actual:.1f})"
                    )

        # --- Disparador 3: proximidad a stop o target --------------------------
        if posicion is not None:
            umbrales = self.config.symbol_config(simbolo).get("filtro_local", {})
            umbral_stop = float(umbrales.get("distancia_a_stop_pct_alerta", 2.0))
            umbral_target = float(umbrales.get("distancia_a_target_pct_alerta", 2.0))

            if (
                posicion.distancia_a_stop_pct is not None
                and posicion.distancia_a_stop_pct <= umbral_stop
            ):
                motivos.append(
                    f"El precio está a {posicion.distancia_a_stop_pct:.1f}% del stop-loss"
                )
            if (
                posicion.distancia_a_target_pct is not None
                and posicion.distancia_a_target_pct <= umbral_target
            ):
                motivos.append(
                    f"El precio está a {posicion.distancia_a_target_pct:.1f}% del profit target"
                )

        # --- Disparador 4: noticia crítica --------------------------------------
        if noticias and noticias.hay_criticas:
            motivos.append(f"{len(noticias.criticas)} noticia(s) CRITICAL")

        if not motivos:
            resumen = (
                f"{simbolo}: nada relevante cambió (precio ${analisis.precio_actual:.2f}, "
                f"cambio {analisis.cambio_pct:+.2f}%). No se llama a Claude; solo se loguea."
            )
            logger.info(resumen)
            return DecisionFiltro(
                llamar_a_ia=False,
                tipo_analisis=TipoAnalisisSolicitado.NINGUNO.value,
                tipo_recomendacion=TipoRecomendacion.ESTADO_ACTUAL.value,
                hay_posicion_abierta=posicion is not None,
                resumen=resumen,
            )

        resumen = f"{simbolo}: se justifica llamada a Claude. {'; '.join(motivos)}."
        logger.info(resumen)

        return DecisionFiltro(
            llamar_a_ia=True,
            tipo_analisis=TipoAnalisisSolicitado.MANTENER_O_AJUSTAR.value,
            tipo_recomendacion=TipoRecomendacion.ESTADO_ACTUAL.value,
            motivos=motivos,
            hay_posicion_abierta=posicion is not None,
            resumen=resumen,
        )

    def evaluar_fin_de_semana(
        self,
        noticias_por_simbolo: Dict[str, ResumenNoticias],
    ) -> DecisionFiltro:
        """Decide si una situación de fin de semana amerita romper el silencio.

        En sábado y domingo no se llama a Claude. La única excepción es un
        evento extremo (varias noticias críticas a la vez, que es la firma
        habitual de una crisis de mercado), y ni siquiera entonces se llama.

        **No se guarda nada para el lunes.** Hasta el 25/10/2026 esto decía que
        el contexto "se marca" para el ciclo del lunes, y el aviso de Telegram
        lo repetía; nadie lo guardaba. El lunes las noticias se vuelven a pedir
        con su propia ventana, y lo del fin de semana entra solo si cae dentro.

        Args:
            noticias_por_simbolo: Noticias recogidas pasivamente.

        Returns:
            Veredicto con ``llamar_a_ia`` siempre en ``False``, y las noticias
            críticas como motivos, para el aviso de Telegram.
        """
        criticas: List[str] = []
        for simbolo, resumen in noticias_por_simbolo.items():
            for noticia in resumen.criticas:
                criticas.append(f"{simbolo}: {noticia.titular[:100]}")

        if criticas:
            texto = (
                f"Fin de semana con {len(criticas)} noticia(s) CRITICAL. No se llama a Claude "
                f"ahora; el ciclo del lunes vuelve a pedir noticias con su propia ventana."
            )
            logger.warning("%s Detalle: %s", texto, criticas)
        else:
            texto = "Fin de semana sin noticias críticas. Registro pasivo únicamente."
            logger.info(texto)

        return DecisionFiltro(
            llamar_a_ia=False,
            tipo_analisis=TipoAnalisisSolicitado.NINGUNO.value,
            tipo_recomendacion=TipoRecomendacion.ESTADO_ACTUAL.value,
            motivos=criticas,
            resumen=texto,
        )
