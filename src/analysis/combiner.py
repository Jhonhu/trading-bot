"""Combinación de señales: técnico + noticias + correlación.

Este módulo construye el **contexto completo** que se le pasa a Claude en cada
llamada, y calcula una puntuación de confluencia previa que sirve para dos
cosas:

1. decidir si vale la pena siquiera consultar al modelo,
2. dar al usuario una segunda opinión independiente del análisis de Claude.

Nota importante sobre memoria: cada llamada a la API de Claude es
**independiente y sin memoria** de las anteriores. Por eso todo el contexto se
construye y se envía explícitamente en cada llamada — precios, indicadores,
noticias, posiciones abiertas y estado de la cuenta. Ningún módulo debe asumir
que Claude "recuerda" lo que se le dijo hace media hora.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from src.analysis.news import ResumenNoticias, SeveridadNoticia
from src.analysis.technical import AnalisisTecnico
from src.logger_config import get_logger
from src.trading.position_manager import EstadoPosicion

logger = get_logger(__name__)


@dataclass
class ContextoAnalisis:
    """Contexto completo de un símbolo, listo para enviarse a Claude.

    Attributes:
        simbolo: Ticker.
        precio_actual: Último precio.
        tecnico: Análisis técnico.
        noticias: Resumen de noticias.
        posicion: Estado de la posición abierta, si la hay.
        correlacion: Información de correlación con otros símbolos.
        cuenta: Cifras relevantes de la cuenta.
        puntuacion_confluencia: Valor de 0 a 1 con la fuerza de la señal.
        veredicto_local: Lectura del sistema antes de consultar a Claude.
    """

    simbolo: str
    precio_actual: float
    tecnico: Optional[AnalisisTecnico] = None
    noticias: Optional[ResumenNoticias] = None
    posicion: Optional[EstadoPosicion] = None
    correlacion: Dict[str, Any] = field(default_factory=dict)
    cuenta: Dict[str, Any] = field(default_factory=dict)
    puntuacion_confluencia: float = 0.0
    veredicto_local: str = ""

    def como_prompt(self) -> Dict[str, Any]:
        """Serializa el contexto en formato compacto para el prompt.

        Se omiten los campos vacíos a propósito: cada clave innecesaria en el
        JSON del prompt es presupuesto que se va sin aportar información.

        Returns:
            Diccionario compacto con el contexto.
        """
        datos: Dict[str, Any] = {
            "simbolo": self.simbolo,
            "precio_actual": round(self.precio_actual, 2),
            "puntuacion_confluencia_local": round(self.puntuacion_confluencia, 2),
        }

        if self.tecnico is not None:
            datos["tecnico"] = self.tecnico.como_detalle()

        if self.noticias is not None and self.noticias.noticias:
            datos["noticias"] = self.noticias.compacto(maximo=5)

        if self.posicion is not None:
            datos["posicion_abierta"] = self.posicion.como_detalle()

        if self.correlacion:
            datos["correlacion"] = self.correlacion

        if self.cuenta:
            datos["cuenta"] = self.cuenta

        return datos


class SignalCombiner:
    """Construye el contexto de análisis y puntúa la confluencia.

    Attributes:
        config: Configuración global.
    """

    def __init__(self, config: Any) -> None:
        """Inicializa el combinador.

        Args:
            config: Configuración global.
        """
        self.config = config

    def combinar(
        self,
        simbolo: str,
        precio_actual: float,
        tecnico: Optional[AnalisisTecnico],
        noticias: Optional[ResumenNoticias] = None,
        posicion: Optional[EstadoPosicion] = None,
        correlacion: Optional[Dict[str, Any]] = None,
        cuenta: Optional[Dict[str, Any]] = None,
    ) -> ContextoAnalisis:
        """Construye el contexto completo y calcula la confluencia.

        Args:
            simbolo: Ticker.
            precio_actual: Último precio conocido.
            tecnico: Análisis técnico calculado.
            noticias: Resumen de noticias.
            posicion: Estado de la posición abierta.
            correlacion: Datos de correlación con otros símbolos.
            cuenta: Cifras de la cuenta.

        Returns:
            El contexto listo para enviar a Claude.
        """
        contexto = ContextoAnalisis(
            simbolo=simbolo,
            precio_actual=precio_actual,
            tecnico=tecnico,
            noticias=noticias,
            posicion=posicion,
            correlacion=correlacion or {},
            cuenta=cuenta or {},
        )

        contexto.puntuacion_confluencia = self._puntuar(tecnico, noticias, correlacion)
        contexto.veredicto_local = self._veredicto(simbolo, tecnico, noticias, contexto.puntuacion_confluencia)

        return contexto

    def _puntuar(
        self,
        tecnico: Optional[AnalisisTecnico],
        noticias: Optional[ResumenNoticias],
        correlacion: Optional[Dict[str, Any]],
    ) -> float:
        """Calcula una puntuación de confluencia entre 0 y 1.

        El peso principal es el técnico (70%), porque es la parte medible y
        reproducible. Las noticias solo restan: una noticia crítica puede
        invalidar una señal técnica buena, pero una ausencia de malas noticias
        no debería convertir una señal mediocre en buena.

        Args:
            tecnico: Análisis técnico.
            noticias: Resumen de noticias.
            correlacion: Datos de correlación.

        Returns:
            Puntuación de 0 a 1.
        """
        if tecnico is None:
            return 0.0

        total_indicadores = len(tecnico.lecturas) or 1
        base = tecnico.indicadores_alcistas / total_indicadores * 0.7

        # Los indicadores bajistas restan: una señal 3-alcista/2-bajista es
        # bastante peor que una 3-alcista/0-bajista, aunque ambas "cumplan"
        # la confluencia mínima.
        penalizacion_bajista = tecnico.indicadores_bajistas / total_indicadores * 0.2

        penalizacion_noticias = 0.0
        if noticias is not None and noticias.hay_criticas:
            penalizacion_noticias = 0.25
        elif noticias is not None and any(
            n.severidad == SeveridadNoticia.RELEVANTE.value for n in noticias.noticias
        ):
            penalizacion_noticias = 0.05

        penalizacion_correlacion = 0.0
        if correlacion and correlacion.get("correlacion_alta_con_posicion_abierta"):
            penalizacion_correlacion = 0.15

        # Bonificación por consenso muy claro (4 o 5 indicadores alineados).
        bonificacion = 0.3 if tecnico.indicadores_alcistas >= total_indicadores - 1 else 0.0

        puntuacion = base + bonificacion - penalizacion_bajista - penalizacion_noticias - penalizacion_correlacion
        return max(0.0, min(1.0, puntuacion))

    def _veredicto(
        self,
        simbolo: str,
        tecnico: Optional[AnalisisTecnico],
        noticias: Optional[ResumenNoticias],
        puntuacion: float,
    ) -> str:
        """Genera el veredicto local en una frase.

        Args:
            simbolo: Ticker.
            tecnico: Análisis técnico.
            noticias: Resumen de noticias.
            puntuacion: Puntuación de confluencia.

        Returns:
            Texto explicativo para el usuario y para el prompt.
        """
        if tecnico is None:
            return f"Sin análisis técnico válido para {simbolo}."

        partes = [
            f"{tecnico.indicadores_alcistas} indicador(es) alcista(s) y "
            f"{tecnico.indicadores_bajistas} bajista(s) de {len(tecnico.lecturas)}",
            f"puntuación de confluencia local {puntuacion:.2f}",
        ]

        if noticias is not None and noticias.hay_criticas:
            partes.append(
                f"{len(noticias.criticas)} noticia(s) CRITICAL que pueden invalidar la señal técnica"
            )

        if not tecnico.confluencia_suficiente:
            partes.append("no se alcanza la confluencia mínima exigida")

        return f"{simbolo}: " + "; ".join(partes) + "."

    def consolidar_para_una_llamada(
        self,
        contextos: List[ContextoAnalisis],
    ) -> Dict[str, Any]:
        """Agrupa varios símbolos en un solo payload de prompt.

        Cuando hay posición abierta en NVDA y en TTWO a la vez, mandar dos
        llamadas separadas duplica el costo del system prompt sin ganar nada.
        Esta función arma un solo bloque con ambos.

        Args:
            contextos: Contextos de cada símbolo.

        Returns:
            Diccionario con todos los símbolos en un solo payload.
        """
        return {
            "simbolos": [contexto.como_prompt() for contexto in contextos],
            "total_simbolos": len(contextos),
        }
