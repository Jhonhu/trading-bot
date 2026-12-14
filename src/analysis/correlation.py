"""Correlación entre símbolos.

NVDA y TTWO parecen dos apuestas distintas (semiconductores y videojuegos),
pero ambos responden al mismo apetito de riesgo por tecnología. Cuando esa
correlación es alta, tener posición abierta en los dos **no diversifica**:
duplica la misma apuesta con dos nombres diferentes.

El sistema no bloquea por correlación — sería demasiado rígido con solo dos
símbolos — pero sí **reduce el tamaño** de la segunda posición y se lo explica
al usuario en la recomendación.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from src.logger_config import get_logger

logger = get_logger(__name__)


@dataclass
class ResultadoCorrelacion:
    """Correlación entre un símbolo y las posiciones ya abiertas.

    Attributes:
        simbolo: Ticker que se está evaluando.
        correlaciones: Coeficiente de Pearson contra cada otro símbolo.
        correlacion_maxima: La correlación más alta encontrada.
        simbolo_mas_correlacionado: Con qué símbolo se dio esa correlación.
        correlacion_alta_con_posicion_abierta: ``True`` si supera el umbral
            contra un símbolo en el que ya hay posición.
        factor_reduccion_tamano: Multiplicador a aplicar al tamaño (1.0 = sin
            reducción).
        explicacion: Texto legible para el usuario.
    """

    simbolo: str
    correlaciones: Dict[str, float]
    correlacion_maxima: float
    simbolo_mas_correlacionado: str
    correlacion_alta_con_posicion_abierta: bool
    factor_reduccion_tamano: float
    explicacion: str

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el resultado para el prompt o para Telegram.

        Returns:
            Diccionario con los campos del resultado.
        """
        return {
            "correlacion_maxima": round(self.correlacion_maxima, 3),
            "simbolo_mas_correlacionado": self.simbolo_mas_correlacionado,
            "correlacion_alta_con_posicion_abierta": self.correlacion_alta_con_posicion_abierta,
            "factor_reduccion_tamano": self.factor_reduccion_tamano,
            "explicacion": self.explicacion,
        }


class CorrelationAnalyzer:
    """Calcula correlaciones de retornos diarios entre símbolos.

    Attributes:
        config_correlacion: Sección ``correlation`` de risk_config.yaml.
    """

    def __init__(self, config_correlacion: Dict[str, Any]) -> None:
        """Inicializa el analizador.

        Args:
            config_correlacion: Sección ``correlation`` de risk_config.yaml.
        """
        self.config_correlacion = config_correlacion

    @property
    def umbral_alto(self) -> float:
        """Coeficiente a partir del cual se considera correlación alta."""
        return float(self.config_correlacion.get("high_correlation_threshold", 0.70))

    @property
    def dias_ventana(self) -> int:
        """Número de días de retornos usados en el cálculo."""
        return int(self.config_correlacion.get("lookback_days", 60))

    @property
    def factor_reduccion(self) -> float:
        """Multiplicador de tamaño cuando hay correlación alta."""
        return float(self.config_correlacion.get("size_reduction_factor_when_correlated", 0.5))

    @staticmethod
    def _retornos_diarios(marco: pd.DataFrame) -> Optional[pd.Series]:
        """Convierte una serie de cierres en retornos porcentuales diarios.

        Se usan retornos y no precios porque dos acciones con precios muy
        distintos pueden estar perfectamente correlacionadas en movimiento, y
        es el movimiento lo que importa para el riesgo.

        Args:
            marco: DataFrame con columna ``close``.

        Returns:
            Serie de retornos, o ``None`` si el DataFrame no sirve.
        """
        if marco is None or marco.empty or "close" not in marco.columns:
            return None
        return marco["close"].astype(float).pct_change().dropna()

    def calcular(
        self,
        simbolo: str,
        historicos: Dict[str, pd.DataFrame],
        simbolos_con_posicion: List[str],
    ) -> ResultadoCorrelacion:
        """Calcula la correlación de un símbolo contra los demás.

        Args:
            simbolo: Ticker que se evalúa para una entrada nueva.
            historicos: Diccionario ``{simbolo: DataFrame}`` con los históricos.
            simbolos_con_posicion: Tickers en los que ya hay posición abierta.

        Returns:
            El resultado de la correlación, con el factor de reducción a
            aplicar al tamaño de la posición.
        """
        vacio = ResultadoCorrelacion(
            simbolo=simbolo,
            correlaciones={},
            correlacion_maxima=0.0,
            simbolo_mas_correlacionado="",
            correlacion_alta_con_posicion_abierta=False,
            factor_reduccion_tamano=1.0,
            explicacion="No hay datos suficientes para calcular correlaciones.",
        )

        retornos_base = self._retornos_diarios(historicos.get(simbolo, pd.DataFrame()))
        if retornos_base is None or len(retornos_base) < 20:
            return vacio

        ventana = self.dias_ventana
        correlaciones: Dict[str, float] = {}

        for otro, marco in historicos.items():
            if otro == simbolo:
                continue
            retornos_otro = self._retornos_diarios(marco)
            if retornos_otro is None or len(retornos_otro) < 20:
                continue

            # Se alinean por la cola: las últimas N observaciones comunes.
            n = min(len(retornos_base), len(retornos_otro), ventana)
            serie_a = retornos_base.iloc[-n:].reset_index(drop=True)
            serie_b = retornos_otro.iloc[-n:].reset_index(drop=True)

            coeficiente = float(serie_a.corr(serie_b))
            if not np.isnan(coeficiente):
                correlaciones[otro] = coeficiente

        if not correlaciones:
            return vacio

        simbolo_max = max(correlaciones, key=lambda k: abs(correlaciones[k]))
        correlacion_max = correlaciones[simbolo_max]

        alta_con_posicion = (
            simbolo_max in simbolos_con_posicion and abs(correlacion_max) >= self.umbral_alto
        )
        factor = self.factor_reduccion if alta_con_posicion else 1.0

        if alta_con_posicion:
            explicacion = (
                f"{simbolo} tiene una correlación de {correlacion_max:.2f} con {simbolo_max}, "
                f"donde ya hay posición abierta (umbral: {self.umbral_alto:.2f}). Abrir ambas "
                f"no diversifica: es la misma apuesta con dos nombres. El tamaño de la nueva "
                f"posición se reduce al {factor:.0%}."
            )
            logger.warning(explicacion)
        else:
            explicacion = (
                f"Correlación más alta de {simbolo}: {correlacion_max:.2f} con {simbolo_max}. "
                f"Sin conflicto con posiciones abiertas."
            )

        return ResultadoCorrelacion(
            simbolo=simbolo,
            correlaciones=correlaciones,
            correlacion_maxima=correlacion_max,
            simbolo_mas_correlacionado=simbolo_max,
            correlacion_alta_con_posicion_abierta=alta_con_posicion,
            factor_reduccion_tamano=factor,
            explicacion=explicacion,
        )
