"""Integración con Finnhub para noticias de mercado.

Se usa Finnhub (no NewsAPI) porque cubre noticias financieras por símbolo con
categorización propia y tiene un plan gratuito suficiente para dos tickers.

Clasificación de severidad
--------------------------
Las noticias se clasifican localmente en tres niveles a partir de palabras
clave. Esa clasificación es barata y determinista, y evita gastar llamadas a
Claude para descubrir que un titular era rutinario.

* ``CRITICAL``: cambia la tesis de inversión (resultados, investigación
  regulatoria, cambio de CEO, fusión, corte de guía).
* ``RELEVANTE``: aporta contexto (mejoras o recortes de analistas, contratos).
* ``RUTINA``: ruido de mercado.

Fines de semana
---------------
Sábado y domingo las noticias se consultan y se **loguean pasivamente**, sin
llamar a Claude. Una noticia ``CRITICAL`` solo dispara un aviso por Telegram.
**No se guarda nada para el lunes**: el ciclo del lunes vuelve a pedir noticias
con su propia ventana (``lookback_hours``), y lo del fin de semana entra si cae
dentro de ella y del tope de artículos por símbolo. Hasta el 25/10/2026 los
avisos y este docstring prometían lo contrario.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Dict, List, Optional

from src.logger_config import get_logger
from src.timeutils import ahora_utc

logger = get_logger(__name__)

try:  # pragma: no cover - en tests se inyecta un doble de prueba
    import finnhub
except ImportError:  # pragma: no cover
    finnhub = None  # type: ignore[assignment]


class SeveridadNoticia(str, Enum):
    """Nivel de impacto potencial de una noticia."""

    CRITICAL = "CRITICAL"
    RELEVANTE = "RELEVANTE"
    RUTINA = "RUTINA"


# Palabras clave por severidad. Se comparan en minúsculas contra titular y
# resumen. La lista está en inglés porque Finnhub entrega titulares en inglés.
PALABRAS_CRITICAS = (
    "earnings", "guidance", "sec investigation", "investigation", "lawsuit",
    "recall", "bankruptcy", "delisting", "ceo steps down", "ceo resigns",
    "resigns", "merger", "acquisition", "acquires", "halted", "fraud",
    "restatement", "downgrade to sell", "profit warning", "cuts outlook",
    "slashes", "plunge", "crash", "export ban", "sanctions", "antitrust",
)

PALABRAS_RELEVANTES = (
    "upgrade", "downgrade", "price target", "analyst", "contract", "partnership",
    "launch", "product", "revenue", "beats", "misses", "outlook", "forecast",
    "buyback", "dividend", "insider", "stake",
)


@dataclass
class Noticia:
    """Una noticia individual ya clasificada.

    Attributes:
        simbolo: Ticker al que pertenece.
        titular: Titular original.
        resumen: Resumen corto.
        fuente: Medio que la publicó.
        url: Enlace a la nota.
        publicada_utc: Cuándo se publicó.
        severidad: Nivel asignado por la clasificación local.
        palabras_detectadas: Qué palabras clave dispararon la clasificación.
    """

    simbolo: str
    titular: str
    resumen: str
    fuente: str
    url: str
    publicada_utc: str
    severidad: str
    palabras_detectadas: List[str] = field(default_factory=list)

    def compacta(self) -> Dict[str, Any]:
        """Versión reducida para incluir en el prompt de Claude.

        Se recorta el resumen a 200 caracteres: el titular y la severidad
        cargan casi toda la información útil, y el resto solo gastaría tokens.

        Returns:
            Diccionario compacto con la noticia.
        """
        return {
            "titular": self.titular[:180],
            "resumen": self.resumen[:200],
            "severidad": self.severidad,
            "fuente": self.fuente,
            "publicada": self.publicada_utc,
        }


@dataclass
class ResumenNoticias:
    """Conjunto de noticias de un símbolo en una ventana de tiempo.

    Attributes:
        simbolo: Ticker.
        noticias: Lista de noticias clasificadas, la más reciente primero.
        hay_criticas: ``True`` si al menos una es ``CRITICAL``.
        consultado_utc: Cuándo se hizo la consulta.
        error: Descripción del fallo si la consulta no se pudo completar.
    """

    simbolo: str
    noticias: List[Noticia] = field(default_factory=list)
    hay_criticas: bool = False
    consultado_utc: str = ""
    error: str = ""

    @property
    def criticas(self) -> List[Noticia]:
        """Solo las noticias clasificadas como ``CRITICAL``."""
        return [n for n in self.noticias if n.severidad == SeveridadNoticia.CRITICAL.value]

    def compacto(self, maximo: int = 5) -> List[Dict[str, Any]]:
        """Lista compacta priorizando las noticias críticas.

        Args:
            maximo: Cuántas noticias incluir como máximo.

        Returns:
            Lista de diccionarios compactos.
        """
        ordenadas = sorted(
            self.noticias,
            key=lambda n: (n.severidad != SeveridadNoticia.CRITICAL.value, n.publicada_utc),
        )
        return [noticia.compacta() for noticia in ordenadas[:maximo]]


def clasificar_severidad(titular: str, resumen: str) -> tuple[str, List[str]]:
    """Clasifica una noticia por palabras clave.

    Args:
        titular: Titular de la noticia.
        resumen: Resumen de la noticia.

    Returns:
        Tupla ``(severidad, palabras_detectadas)``.
    """
    texto = f"{titular} {resumen}".lower()

    criticas = [palabra for palabra in PALABRAS_CRITICAS if palabra in texto]
    if criticas:
        return SeveridadNoticia.CRITICAL.value, criticas

    relevantes = [palabra for palabra in PALABRAS_RELEVANTES if palabra in texto]
    if relevantes:
        return SeveridadNoticia.RELEVANTE.value, relevantes

    return SeveridadNoticia.RUTINA.value, []


class NewsAnalyzer:
    """Cliente de Finnhub con clasificación local de severidad.

    Attributes:
        config_noticias: Sección ``news_source`` de config.yaml.
        cliente: Cliente de Finnhub.
    """

    def __init__(
        self,
        api_key: str,
        config_noticias: Dict[str, Any],
        cliente: Optional[Any] = None,
    ) -> None:
        """Inicializa el analizador de noticias.

        Args:
            api_key: Clave de API de Finnhub, leída de ``.env``.
            config_noticias: Sección ``news_source`` de config.yaml.
            cliente: Cliente ya construido. Solo se pasa en tests.
        """
        self.config_noticias = config_noticias
        if cliente is not None:
            self.cliente = cliente
        elif finnhub is not None and api_key:
            self.cliente = finnhub.Client(api_key=api_key)
        else:
            self.cliente = None
            logger.warning(
                "Finnhub no está disponible (falta la librería o FINNHUB_API_KEY). "
                "El análisis funcionará sin contexto de noticias."
            )

    def obtener_noticias(
        self,
        simbolo: str,
        horas_atras: Optional[int] = None,
        momento: Optional[datetime] = None,
    ) -> ResumenNoticias:
        """Consulta las noticias recientes de un símbolo.

        Args:
            simbolo: Ticker.
            horas_atras: Ventana de búsqueda. Por defecto, la de config.yaml.
            momento: Instante de referencia. Por defecto, ahora.

        Returns:
            El resumen de noticias. Si la consulta falla, el resumen viene
            vacío con el campo ``error`` relleno: la ausencia de noticias
            nunca debe confundirse con un fallo de la API.
        """
        instante = momento or ahora_utc()
        resumen = ResumenNoticias(simbolo=simbolo, consultado_utc=instante.isoformat())

        if self.cliente is None:
            resumen.error = "Cliente de Finnhub no disponible"
            return resumen

        horas = horas_atras or int(self.config_noticias.get("lookback_hours", 48))
        desde = (instante - timedelta(hours=horas)).date().isoformat()
        hasta = instante.date().isoformat()

        try:
            crudas = self.cliente.company_news(simbolo, _from=desde, to=hasta)
        except Exception as error:
            # Finnhub lanza excepciones propias y también errores HTTP. Se
            # capturan todas: un fallo de noticias no debe tumbar el análisis,
            # pero sí debe quedar registrado y visible.
            logger.error("Fallo al consultar noticias de %s en Finnhub: %s", simbolo, error)
            resumen.error = str(error)
            return resumen

        maximo = int(self.config_noticias.get("max_articles_per_symbol", 15))

        for cruda in (crudas or [])[:maximo]:
            titular = str(cruda.get("headline", ""))
            texto = str(cruda.get("summary", ""))
            severidad, palabras = clasificar_severidad(titular, texto)

            try:
                publicada = datetime.fromtimestamp(
                    int(cruda.get("datetime", 0)), tz=instante.tzinfo
                ).isoformat()
            except (TypeError, ValueError, OSError):
                publicada = ""

            resumen.noticias.append(
                Noticia(
                    simbolo=simbolo,
                    titular=titular,
                    resumen=texto,
                    fuente=str(cruda.get("source", "")),
                    url=str(cruda.get("url", "")),
                    publicada_utc=publicada,
                    severidad=severidad,
                    palabras_detectadas=palabras,
                )
            )

        resumen.noticias.sort(key=lambda n: n.publicada_utc, reverse=True)
        resumen.hay_criticas = bool(resumen.criticas)

        if resumen.hay_criticas:
            logger.warning(
                "%s tiene %s noticia(s) CRITICAL en las últimas %s horas: %s",
                simbolo,
                len(resumen.criticas),
                horas,
                [n.titular[:80] for n in resumen.criticas],
            )
        else:
            logger.info(
                "%s: %s noticias revisadas, ninguna crítica.", simbolo, len(resumen.noticias)
            )

        return resumen

    def registro_pasivo_fin_de_semana(self, simbolos: List[str]) -> Dict[str, ResumenNoticias]:
        """Consulta y loguea noticias en fin de semana, sin llamar a Claude.

        La única salida de esta función es el log y la marca de noticias
        críticas. Si hay alguna crítica, el ciclo del lunes por la mañana la
        recogerá y la incluirá en su contexto.

        Args:
            simbolos: Tickers a revisar.

        Returns:
            Diccionario ``{simbolo: ResumenNoticias}``.
        """
        resultados: Dict[str, ResumenNoticias] = {}
        for simbolo in simbolos:
            resumen = self.obtener_noticias(simbolo)
            resultados[simbolo] = resumen

            for noticia in resumen.noticias:
                logger.info(
                    "[fin de semana][%s][%s] %s (%s)",
                    simbolo,
                    noticia.severidad,
                    noticia.titular[:120],
                    noticia.fuente,
                )

        return resultados
