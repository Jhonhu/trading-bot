"""Indicadores técnicos calculados sobre velas históricas.

Se implementan a mano sobre pandas en vez de usar TA-Lib. Dos razones:

1. TA-Lib exige compilar una librería en C, lo que complica el despliegue en el
   droplet y añade un punto de fallo en cada actualización.
2. Cinco indicadores bien entendidos y verificables en un test valen más que
   una caja negra: si un número sale raro, se puede leer la fórmula aquí mismo.

Los cinco indicadores del sistema son RSI, cruce de medias móviles, MACD,
Bandas de Bollinger y volumen. La estrategia exige **confluencia de al menos 3
de los 5** antes de considerar una entrada — un solo indicador a favor no basta.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from src.logger_config import get_logger

logger = get_logger(__name__)


class Señal(str, Enum):
    """Dirección que sugiere un indicador."""

    ALCISTA = "alcista"
    BAJISTA = "bajista"
    NEUTRAL = "neutral"


@dataclass
class LecturaIndicador:
    """Resultado de un indicador individual.

    Attributes:
        nombre: Nombre del indicador.
        señal: Dirección sugerida.
        valor: Valor numérico principal.
        descripcion: Explicación breve en español, para el usuario y para el
            prompt de Claude.
        datos: Valores auxiliares del indicador.
    """

    nombre: str
    señal: str
    valor: float
    descripcion: str
    datos: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AnalisisTecnico:
    """Conjunto completo de indicadores para un símbolo.

    Attributes:
        simbolo: Ticker.
        precio_actual: Último cierre disponible.
        cierre_previo: Cierre de la vela anterior.
        cambio_pct: Variación porcentual respecto al cierre previo.
        lecturas: Lecturas de los cinco indicadores.
        indicadores_alcistas: Cuántos apuntan al alza.
        indicadores_bajistas: Cuántos apuntan a la baja.
        confluencia_suficiente: ``True`` si se alcanza el mínimo configurado.
        velas_analizadas: Número de velas usadas en el cálculo.
    """

    simbolo: str
    precio_actual: float
    cierre_previo: float
    cambio_pct: float
    lecturas: List[LecturaIndicador]
    indicadores_alcistas: int
    indicadores_bajistas: int
    confluencia_suficiente: bool
    velas_analizadas: int

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el análisis en formato compacto.

        Pensado para incluirse en el prompt de Claude sin gastar tokens de más:
        solo los números y una frase por indicador.

        Returns:
            Diccionario compacto con el análisis.
        """
        return {
            "simbolo": self.simbolo,
            "precio": round(self.precio_actual, 2),
            "cambio_pct": round(self.cambio_pct, 2),
            "alcistas": self.indicadores_alcistas,
            "bajistas": self.indicadores_bajistas,
            "confluencia_ok": self.confluencia_suficiente,
            "indicadores": {
                lectura.nombre: {
                    "señal": lectura.señal,
                    "valor": round(lectura.valor, 3),
                    "nota": lectura.descripcion,
                }
                for lectura in self.lecturas
            },
        }


# ---------------------------------------------------------------------------
# Fórmulas base
# ---------------------------------------------------------------------------
def calcular_rsi(cierres: pd.Series, periodo: int = 14) -> pd.Series:
    """Calcula el RSI (Relative Strength Index) de Wilder.

    Mide la fuerza relativa de las subidas frente a las bajadas recientes, en
    una escala de 0 a 100. Por encima de 70 se considera sobrecompra; por
    debajo de 30, sobreventa.

    Args:
        cierres: Serie de precios de cierre.
        periodo: Ventana del indicador.

    Returns:
        Serie con el RSI. Los primeros ``periodo`` valores son ``NaN``.
    """
    delta = cierres.diff()
    ganancias = delta.clip(lower=0)
    perdidas = -delta.clip(upper=0)

    # Suavizado exponencial de Wilder: alpha = 1/periodo.
    media_ganancias = ganancias.ewm(alpha=1 / periodo, adjust=False, min_periods=periodo).mean()
    media_perdidas = perdidas.ewm(alpha=1 / periodo, adjust=False, min_periods=periodo).mean()

    # Se evita la división por cero cuando no hubo ninguna bajada en la ventana.
    fuerza_relativa = media_ganancias / media_perdidas.replace(0, np.nan)
    rsi = 100 - (100 / (1 + fuerza_relativa))
    return rsi.fillna(100 * (media_ganancias > 0))


def calcular_sma(cierres: pd.Series, periodo: int) -> pd.Series:
    """Calcula la media móvil simple.

    Args:
        cierres: Serie de precios de cierre.
        periodo: Número de velas de la ventana.

    Returns:
        Serie con la media móvil.
    """
    return cierres.rolling(window=periodo, min_periods=periodo).mean()


def calcular_ema(cierres: pd.Series, periodo: int) -> pd.Series:
    """Calcula la media móvil exponencial.

    Args:
        cierres: Serie de precios de cierre.
        periodo: Número de velas de la ventana.

    Returns:
        Serie con la media móvil exponencial.
    """
    return cierres.ewm(span=periodo, adjust=False, min_periods=periodo).mean()


def calcular_macd(
    cierres: pd.Series,
    periodo_rapido: int = 12,
    periodo_lento: int = 26,
    periodo_señal: int = 9,
) -> Dict[str, pd.Series]:
    """Calcula el MACD y su línea de señal.

    Args:
        cierres: Serie de precios de cierre.
        periodo_rapido: Ventana de la EMA rápida.
        periodo_lento: Ventana de la EMA lenta.
        periodo_señal: Ventana de la EMA de la línea de señal.

    Returns:
        Diccionario con las series ``macd``, ``señal`` e ``histograma``.
    """
    ema_rapida = calcular_ema(cierres, periodo_rapido)
    ema_lenta = calcular_ema(cierres, periodo_lento)
    macd = ema_rapida - ema_lenta
    linea_señal = macd.ewm(span=periodo_señal, adjust=False, min_periods=periodo_señal).mean()
    return {"macd": macd, "señal": linea_señal, "histograma": macd - linea_señal}


def calcular_bollinger(
    cierres: pd.Series,
    periodo: int = 20,
    desviaciones: float = 2.0,
) -> Dict[str, pd.Series]:
    """Calcula las Bandas de Bollinger.

    Args:
        cierres: Serie de precios de cierre.
        periodo: Ventana de la media central.
        desviaciones: Cuántas desviaciones estándar separan las bandas.

    Returns:
        Diccionario con las series ``media``, ``superior``, ``inferior`` y
        ``ancho`` (anchura relativa de la banda).
    """
    media = cierres.rolling(window=periodo, min_periods=periodo).mean()
    desviacion = cierres.rolling(window=periodo, min_periods=periodo).std()
    superior = media + desviaciones * desviacion
    inferior = media - desviaciones * desviacion
    return {
        "media": media,
        "superior": superior,
        "inferior": inferior,
        "ancho": (superior - inferior) / media.replace(0, np.nan),
    }


def calcular_atr(marco: pd.DataFrame, periodo: int = 14) -> pd.Series:
    """Calcula el ATR (Average True Range), medida de volatilidad.

    No es uno de los cinco indicadores de confluencia, pero se incluye en el
    contexto que se le pasa a Claude: sirve para que los niveles de stop y
    target que proponga sean coherentes con la volatilidad real del símbolo.

    Args:
        marco: DataFrame con columnas ``high``, ``low`` y ``close``.
        periodo: Ventana del indicador.

    Returns:
        Serie con el ATR.
    """
    alto_bajo = marco["high"] - marco["low"]
    alto_cierre_previo = (marco["high"] - marco["close"].shift()).abs()
    bajo_cierre_previo = (marco["low"] - marco["close"].shift()).abs()
    rango_verdadero = pd.concat(
        [alto_bajo, alto_cierre_previo, bajo_cierre_previo], axis=1
    ).max(axis=1)
    return rango_verdadero.ewm(alpha=1 / periodo, adjust=False, min_periods=periodo).mean()


# ---------------------------------------------------------------------------
# Análisis compuesto
# ---------------------------------------------------------------------------
class TechnicalAnalyzer:
    """Calcula los cinco indicadores y evalúa su confluencia.

    Attributes:
        config_simbolo: Configuración del símbolo en symbols_config.yaml.
    """

    def __init__(self, config_simbolo: Dict[str, Any]) -> None:
        """Inicializa el analizador.

        Args:
            config_simbolo: Configuración del símbolo, con la subsección
                ``indicadores`` y ``confluencia_minima_indicadores``.
        """
        self.config_simbolo = config_simbolo

    @property
    def _params(self) -> Dict[str, Any]:
        """Parámetros de los indicadores para este símbolo."""
        return self.config_simbolo.get("indicadores", {})

    @property
    def confluencia_minima(self) -> int:
        """Indicadores que deben coincidir para considerar una entrada."""
        return int(self.config_simbolo.get("confluencia_minima_indicadores", 3))

    def analizar(self, simbolo: str, marco: pd.DataFrame) -> Optional[AnalisisTecnico]:
        """Calcula los indicadores y evalúa la confluencia.

        Args:
            simbolo: Ticker.
            marco: DataFrame con columnas ``open``, ``high``, ``low``,
                ``close`` y ``volume``, en orden cronológico.

        Returns:
            El análisis, o ``None`` si no hay suficientes velas para calcular
            todos los indicadores. Nunca se devuelve un análisis parcial: una
            confluencia calculada sobre indicadores incompletos daría una
            señal falsa.
        """
        columnas_requeridas = {"open", "high", "low", "close", "volume"}
        if marco is None or marco.empty or not columnas_requeridas.issubset(marco.columns):
            logger.error(
                "El histórico de %s no tiene las columnas necesarias %s",
                simbolo,
                columnas_requeridas,
            )
            return None

        params = self._params
        velas_minimas = max(
            int(params.get("sma_lenta", 50)),
            int(params.get("macd_lenta", 26)) + int(params.get("macd_signal", 9)),
            int(params.get("bollinger_periodo", 20)),
            int(params.get("rsi_periodo", 14)),
        ) + 5

        if len(marco) < velas_minimas:
            logger.error(
                "El histórico de %s tiene %s velas; se necesitan al menos %s para calcular "
                "todos los indicadores. No se generará señal.",
                simbolo,
                len(marco),
                velas_minimas,
            )
            return None

        cierres = marco["close"].astype(float)
        volumenes = marco["volume"].astype(float)
        precio_actual = float(cierres.iloc[-1])
        cierre_previo = float(cierres.iloc[-2])
        cambio_pct = (
            (precio_actual - cierre_previo) / cierre_previo * 100 if cierre_previo else 0.0
        )

        lecturas = [
            self._leer_rsi(cierres),
            self._leer_medias(cierres),
            self._leer_macd(cierres),
            self._leer_bollinger(cierres),
            self._leer_volumen(volumenes, cierres),
        ]

        alcistas = sum(1 for lectura in lecturas if lectura.señal == Señal.ALCISTA.value)
        bajistas = sum(1 for lectura in lecturas if lectura.señal == Señal.BAJISTA.value)

        return AnalisisTecnico(
            simbolo=simbolo,
            precio_actual=precio_actual,
            cierre_previo=cierre_previo,
            cambio_pct=cambio_pct,
            lecturas=lecturas,
            indicadores_alcistas=alcistas,
            indicadores_bajistas=bajistas,
            confluencia_suficiente=alcistas >= self.confluencia_minima,
            velas_analizadas=len(marco),
        )

    # ------------------------------------------------------- indicadores
    def _leer_rsi(self, cierres: pd.Series) -> LecturaIndicador:
        """Evalúa el RSI y traduce el valor a una señal.

        Args:
            cierres: Serie de precios de cierre.

        Returns:
            La lectura del indicador.
        """
        periodo = int(self._params.get("rsi_periodo", 14))
        sobrecompra = float(self._params.get("rsi_sobrecompra", 70))
        sobreventa = float(self._params.get("rsi_sobreventa", 30))

        rsi = calcular_rsi(cierres, periodo)
        valor = float(rsi.iloc[-1])
        valor_previo = float(rsi.iloc[-2])

        if valor <= sobreventa:
            señal = Señal.ALCISTA
            nota = f"RSI en {valor:.1f}: zona de sobreventa, posible rebote al alza."
        elif valor >= sobrecompra:
            señal = Señal.BAJISTA
            nota = f"RSI en {valor:.1f}: zona de sobrecompra, riesgo de corrección."
        elif valor > valor_previo and valor > 50:
            señal = Señal.ALCISTA
            nota = f"RSI en {valor:.1f} y subiendo por encima de 50: momentum al alza."
        elif valor < valor_previo and valor < 50:
            señal = Señal.BAJISTA
            nota = f"RSI en {valor:.1f} y bajando por debajo de 50: momentum a la baja."
        else:
            señal = Señal.NEUTRAL
            nota = f"RSI en {valor:.1f}: sin sesgo claro."

        return LecturaIndicador("rsi", señal.value, valor, nota, {"previo": round(valor_previo, 2)})

    def _leer_medias(self, cierres: pd.Series) -> LecturaIndicador:
        """Evalúa el cruce de medias móviles.

        Args:
            cierres: Serie de precios de cierre.

        Returns:
            La lectura del indicador.
        """
        periodo_rapida = int(self._params.get("sma_rapida", 20))
        periodo_lenta = int(self._params.get("sma_lenta", 50))

        rapida = calcular_sma(cierres, periodo_rapida)
        lenta = calcular_sma(cierres, periodo_lenta)

        actual_rapida = float(rapida.iloc[-1])
        actual_lenta = float(lenta.iloc[-1])
        previa_rapida = float(rapida.iloc[-2])
        previa_lenta = float(lenta.iloc[-2])
        precio = float(cierres.iloc[-1])

        cruce_alcista = previa_rapida <= previa_lenta and actual_rapida > actual_lenta
        cruce_bajista = previa_rapida >= previa_lenta and actual_rapida < actual_lenta

        if cruce_alcista:
            señal = Señal.ALCISTA
            nota = (
                f"Cruce dorado: la SMA{periodo_rapida} (${actual_rapida:.2f}) acaba de "
                f"superar a la SMA{periodo_lenta} (${actual_lenta:.2f})."
            )
        elif cruce_bajista:
            señal = Señal.BAJISTA
            nota = (
                f"Cruce de la muerte: la SMA{periodo_rapida} cayó por debajo de la "
                f"SMA{periodo_lenta}."
            )
        elif actual_rapida > actual_lenta and precio > actual_rapida:
            señal = Señal.ALCISTA
            nota = (
                f"Tendencia alcista sostenida: precio ${precio:.2f} por encima de la "
                f"SMA{periodo_rapida} (${actual_rapida:.2f}), que va por encima de la "
                f"SMA{periodo_lenta}."
            )
        elif actual_rapida < actual_lenta and precio < actual_rapida:
            señal = Señal.BAJISTA
            nota = f"Tendencia bajista: precio por debajo de ambas medias."
        else:
            señal = Señal.NEUTRAL
            nota = f"Medias entrelazadas, sin tendencia definida."

        return LecturaIndicador(
            "medias_moviles",
            señal.value,
            actual_rapida - actual_lenta,
            nota,
            {"sma_rapida": round(actual_rapida, 2), "sma_lenta": round(actual_lenta, 2)},
        )

    def _leer_macd(self, cierres: pd.Series) -> LecturaIndicador:
        """Evalúa el MACD.

        Args:
            cierres: Serie de precios de cierre.

        Returns:
            La lectura del indicador.
        """
        resultado = calcular_macd(
            cierres,
            int(self._params.get("macd_rapida", 12)),
            int(self._params.get("macd_lenta", 26)),
            int(self._params.get("macd_signal", 9)),
        )
        histograma = resultado["histograma"]
        actual = float(histograma.iloc[-1])
        previo = float(histograma.iloc[-2])

        if previo <= 0 < actual:
            señal = Señal.ALCISTA
            nota = "El MACD acaba de cruzar su línea de señal al alza."
        elif previo >= 0 > actual:
            señal = Señal.BAJISTA
            nota = "El MACD acaba de cruzar su línea de señal a la baja."
        elif actual > 0 and actual > previo:
            señal = Señal.ALCISTA
            nota = f"Histograma MACD positivo ({actual:.3f}) y creciendo."
        elif actual < 0 and actual < previo:
            señal = Señal.BAJISTA
            nota = f"Histograma MACD negativo ({actual:.3f}) y decreciendo."
        else:
            señal = Señal.NEUTRAL
            nota = f"Histograma MACD en {actual:.3f}, sin dirección clara."

        return LecturaIndicador(
            "macd",
            señal.value,
            actual,
            nota,
            {"macd": round(float(resultado["macd"].iloc[-1]), 3)},
        )

    def _leer_bollinger(self, cierres: pd.Series) -> LecturaIndicador:
        """Evalúa la posición del precio en las Bandas de Bollinger.

        Args:
            cierres: Serie de precios de cierre.

        Returns:
            La lectura del indicador.
        """
        bandas = calcular_bollinger(
            cierres,
            int(self._params.get("bollinger_periodo", 20)),
            float(self._params.get("bollinger_desviaciones", 2.0)),
        )
        precio = float(cierres.iloc[-1])
        superior = float(bandas["superior"].iloc[-1])
        inferior = float(bandas["inferior"].iloc[-1])
        media = float(bandas["media"].iloc[-1])

        rango = superior - inferior
        posicion = (precio - inferior) / rango if rango > 0 else 0.5

        if precio <= inferior:
            señal = Señal.ALCISTA
            nota = (
                f"Precio ${precio:.2f} en la banda inferior (${inferior:.2f}): posible rebote."
            )
        elif precio >= superior:
            señal = Señal.BAJISTA
            nota = (
                f"Precio ${precio:.2f} en la banda superior (${superior:.2f}): extendido al alza."
            )
        elif precio > media:
            señal = Señal.ALCISTA
            nota = f"Precio por encima de la banda media (${media:.2f})."
        else:
            señal = Señal.NEUTRAL
            nota = f"Precio por debajo de la banda media (${media:.2f})."

        return LecturaIndicador(
            "bollinger",
            señal.value,
            posicion,
            nota,
            {"superior": round(superior, 2), "media": round(media, 2), "inferior": round(inferior, 2)},
        )

    def _leer_volumen(self, volumenes: pd.Series, cierres: pd.Series) -> LecturaIndicador:
        """Evalúa el volumen frente a su promedio, en contexto de precio.

        El volumen por sí solo no tiene dirección: confirma o desmiente el
        movimiento del precio. Una subida con volumen alto es convicción; una
        subida con volumen bajo suele agotarse.

        Args:
            volumenes: Serie de volúmenes.
            cierres: Serie de precios de cierre.

        Returns:
            La lectura del indicador.
        """
        periodo = int(self._params.get("volumen_promedio_periodo", 20))
        multiplicador = float(self._params.get("volumen_spike_multiplicador", 1.5))

        promedio = float(volumenes.rolling(window=periodo, min_periods=periodo).mean().iloc[-1])
        actual = float(volumenes.iloc[-1])
        ratio = actual / promedio if promedio > 0 else 0.0

        precio_actual = float(cierres.iloc[-1])
        precio_previo = float(cierres.iloc[-2])
        subio = precio_actual > precio_previo

        if ratio >= multiplicador and subio:
            señal = Señal.ALCISTA
            nota = f"Volumen {ratio:.1f}x el promedio con el precio al alza: movimiento con convicción."
        elif ratio >= multiplicador and not subio:
            señal = Señal.BAJISTA
            nota = f"Volumen {ratio:.1f}x el promedio con el precio a la baja: presión vendedora."
        else:
            señal = Señal.NEUTRAL
            nota = f"Volumen en {ratio:.1f}x el promedio: sin señal de confirmación."

        return LecturaIndicador(
            "volumen",
            señal.value,
            ratio,
            nota,
            {"volumen_actual": int(actual), "promedio": int(promedio)},
        )
