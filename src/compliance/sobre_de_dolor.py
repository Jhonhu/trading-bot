"""Compara el dolor actual contra el que la estrategia produce de normal.

Con ratio 4:1 la tasa de acierto medida es del 27,6% (M-67): casi tres de cada
cuatro operaciones pierden. Eso convierte las rachas perdedoras largas en el
comportamiento **normal** del sistema, no en una señal de avería.

El modo en que este sistema falla no es técnico. Es que el operador apague el
bot después de siete pérdidas seguidas que estaban dentro de lo esperado, justo
antes de la operación que las paga. Un sistema que sabe decir "estás dentro del
sobre" cambia más la conducta bajo estrés que cualquier indicador nuevo.

## Lo que compara

* **La racha perdedora en curso** contra el p50, el p95 y el máximo medidos.
* **Los días sin un máximo nuevo de equidad** contra la sequía más larga medida.

## Lo que NO es

Una predicción. Las cifras de referencia salen de una simulación sobre más
símbolos y sin tope de posiciones; esta cuenta opera 8 símbolos con tope y
aprobación manual. Son dos poblaciones distintas, así que la referencia vale
como **orden de magnitud de lo que es normal**, no como pronóstico de esta
cuenta. El mensaje lo dice, y cita la población que dice ``dolor_esperado``:
escrita aquí a mano, siguió diciendo "1.342 operaciones con la entrada
regalada" después de re-medir con otras (M-67).

Y por debajo del mínimo de operaciones cerradas no se compara nada: una racha de
dos sobre una muestra de dos no informa de nada.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Tuple


class Veredicto(str, Enum):
    """Dónde cae el dolor actual respecto al medido."""

    # No hay muestra suficiente para comparar nada.
    SIN_MUESTRA = "sin_muestra"
    # Por debajo de la mediana: ni siquiera es una racha notable.
    NORMAL = "normal"
    # Entre la mediana y el p95: rutinario, pasa constantemente.
    RUTINARIO = "rutinario"
    # Entre el p95 y el máximo: infrecuente, pero ocurrió en los 10 años.
    INFRECUENTE = "infrecuente"
    # Peor que nada medido en 10 años. El único caso que pide mirar.
    FUERA_DEL_SOBRE = "fuera_del_sobre"


@dataclass(frozen=True)
class SobreDeDolor:
    """El dolor actual, el medido, y el veredicto de comparar los dos.

    Attributes:
        operaciones_cerradas: Cuántas operaciones cuentan en la muestra.
        racha_actual: Pérdidas consecutivas al cierre más reciente.
        racha_p50: Mediana de las rachas medidas.
        racha_p95: Percentil 95 de las rachas medidas.
        racha_maxima: Racha más larga medida en 10 años.
        dias_sin_maximo: Días desde el último máximo de equidad, o ``None``.
        sequia_maxima_dias: Sequía más larga medida.
        win_rate_actual: Tasa de acierto de la muestra, o ``None``.
        win_rate_esperado: Tasa de acierto medida en el estudio.
        veredicto: Dónde cae la racha actual.
        minimo_para_comparar: Operaciones cerradas que exige la comparación.
        operaciones_de_referencia: Cuántas operaciones simuladas dieron las
            cifras medidas.
        poblacion_de_referencia: De qué simulación salen, tal como la
            imprime ``scripts/medir_dolor_esperado.py``.
    """

    operaciones_cerradas: int
    racha_actual: int
    racha_p50: int
    racha_p95: int
    racha_maxima: int
    dias_sin_maximo: Optional[int]
    sequia_maxima_dias: int
    win_rate_actual: Optional[float]
    win_rate_esperado: float
    veredicto: str
    minimo_para_comparar: int
    operaciones_de_referencia: int
    poblacion_de_referencia: str

    @property
    def hay_muestra(self) -> bool:
        """``True`` si la muestra alcanza para que la comparación signifique algo."""
        return self.operaciones_cerradas >= self.minimo_para_comparar

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el sobre para la bitácora.

        Returns:
            Diccionario con las cifras.
        """
        return {
            "operaciones_cerradas": self.operaciones_cerradas,
            "racha_actual": self.racha_actual,
            "racha_p50": self.racha_p50,
            "racha_p95": self.racha_p95,
            "racha_maxima": self.racha_maxima,
            "dias_sin_maximo": self.dias_sin_maximo,
            "sequia_maxima_dias": self.sequia_maxima_dias,
            "win_rate_actual": self.win_rate_actual,
            "win_rate_esperado": self.win_rate_esperado,
            "veredicto": self.veredicto,
            "operaciones_de_referencia": self.operaciones_de_referencia,
        }

    @property
    def sequia_maxima_legible(self) -> str:
        """La sequía medida en años con un decimal.

        En días, 844 no dice nada a primera vista; en años son 2,3, que es lo
        que hace entender la magnitud. El `// 365` daba "2" y se quedaba casi
        un tercio de año corto.
        """
        return f"{self.sequia_maxima_dias / 365:.1f}"

    def como_lineas(self) -> List[str]:
        """Construye el bloque de texto para Telegram.

        Returns:
            Las líneas del bloque, ya en Markdown.
        """
        if not self.hay_muestra:
            return [
                "*Sobre de dolor*",
                f"   {self.operaciones_cerradas} operación(es) cerrada(s); hacen falta "
                f"{self.minimo_para_comparar} para comparar.",
                f"   _De referencia: el estudio midió {self.win_rate_esperado:.0%} de "
                f"acierto, rachas de hasta {self.racha_maxima} pérdidas seguidas y "
                f"{self.sequia_maxima_legible} años sin un máximo nuevo de equidad. Con "
                f"ratio 4:1 eso es NORMAL, no avería._",
            ]

        iconos = {
            Veredicto.NORMAL.value: "🟢",
            Veredicto.RUTINARIO.value: "⚪",
            Veredicto.INFRECUENTE.value: "🟠",
            Veredicto.FUERA_DEL_SOBRE.value: "🔴",
        }
        frases = {
            Veredicto.NORMAL.value: "por debajo de la mediana medida",
            Veredicto.RUTINARIO.value: "rutinario: pasa constantemente",
            Veredicto.INFRECUENTE.value: "infrecuente, pero medido en los 10 años",
            Veredicto.FUERA_DEL_SOBRE.value: (
                "PEOR que nada medido en 10 años. Esto sí pide mirar"
            ),
        }

        lineas = [
            "*Sobre de dolor*",
            f"   {iconos.get(self.veredicto, '⚪')} racha actual: "
            f"*{self.racha_actual}* pérdidas seguidas — {frases.get(self.veredicto, '')}",
            f"   medido: mediana {self.racha_p50}, p95 {self.racha_p95}, "
            f"máximo {self.racha_maxima}",
        ]

        if self.win_rate_actual is not None:
            lineas.append(
                f"   acierto: {self.win_rate_actual:.0%} en {self.operaciones_cerradas} "
                f"operaciones · medido {self.win_rate_esperado:.0%}"
            )

        if self.dias_sin_maximo is not None:
            lineas.append(
                f"   sin máximo nuevo: {self.dias_sin_maximo} días · la sequía más "
                f"larga medida fue de {self.sequia_maxima_dias} días "
                f"({self.sequia_maxima_legible} años)"
            )

        # Separador de miles a la española: "1.251", no "1,251".
        operaciones = f"{self.operaciones_de_referencia:,}".replace(",", ".")
        lineas.append(
            f"   _Referencia: {operaciones} operaciones simuladas "
            f"({self.poblacion_de_referencia}). Orden de magnitud de lo normal, no "
            "pronóstico de esta cuenta._"
        )
        return lineas


def racha_perdedora_al_final(resultados: Sequence[float]) -> int:
    """Cuántas pérdidas consecutivas hay al final de la secuencia.

    Args:
        resultados: P&L de cada operación, en orden cronológico.

    Returns:
        La longitud de la racha en curso. Cero si la última ganó.
    """
    racha = 0
    for pnl in reversed(resultados):
        if pnl > 0:
            break
        racha += 1
    return racha


def dias_sin_maximo_de_equidad(
    operaciones: Sequence[Tuple[date, float]], hoy: date
) -> Optional[int]:
    """Días transcurridos desde el último máximo de la curva de equidad.

    Es la cifra que de verdad rompe a la gente: una caída que se recupera en un
    mes se tolera, la misma caída estancada un año no. Se mide en días de
    calendario y no en operaciones porque lo que se sufre es el tiempo.

    Args:
        operaciones: Pares ``(fecha de cierre, P&L)`` en orden cronológico.
        hoy: Fecha de referencia.

    Returns:
        Días desde el máximo, o ``None`` si no hay operaciones.
    """
    if not operaciones:
        return None

    acumulado = 0.0
    pico = 0.0
    fecha_pico = operaciones[0][0]

    for fecha, pnl in operaciones:
        acumulado += pnl
        if acumulado >= pico:
            pico, fecha_pico = acumulado, fecha

    return (hoy - fecha_pico).days


def construir(
    operaciones: Sequence[Tuple[date, float]],
    referencia: Dict[str, Any],
    hoy: date,
) -> SobreDeDolor:
    """Compara el dolor actual contra el medido.

    Args:
        operaciones: Pares ``(fecha de cierre, P&L)`` de las operaciones que
            cuentan, en orden cronológico. El llamador se encarga de apartar las
            excluidas: esa lógica ya vive en ``PerformanceReporter`` y
            duplicarla aquí las dejaría poder divergir.
        referencia: Bloque ``dolor_esperado`` de la configuración de riesgo.
        hoy: Fecha de referencia para la sequía.

    Returns:
        El sobre, con el veredicto ya calculado.
    """
    # Sin valores por omisión (M-67): los que había eran las cifras del 03/10,
    # de un simulador anterior al 13/10, y revivían en silencio si faltaba una
    # clave. `config.py` no arranca sin ellas.
    p50 = int(referencia["racha_perdedora_p50"])
    p95 = int(referencia["racha_perdedora_p95"])
    maxima = int(referencia["racha_perdedora_maxima"])
    minimo = int(referencia["minimo_operaciones_para_comparar"])

    resultados = [pnl for _, pnl in operaciones]
    racha = racha_perdedora_al_final(resultados)
    ganadoras = sum(1 for pnl in resultados if pnl > 0)

    if len(operaciones) < minimo:
        veredicto = Veredicto.SIN_MUESTRA.value
    elif racha > maxima:
        veredicto = Veredicto.FUERA_DEL_SOBRE.value
    elif racha > p95:
        veredicto = Veredicto.INFRECUENTE.value
    elif racha > p50:
        veredicto = Veredicto.RUTINARIO.value
    else:
        veredicto = Veredicto.NORMAL.value

    return SobreDeDolor(
        operaciones_cerradas=len(operaciones),
        racha_actual=racha,
        racha_p50=p50,
        racha_p95=p95,
        racha_maxima=maxima,
        dias_sin_maximo=dias_sin_maximo_de_equidad(operaciones, hoy),
        sequia_maxima_dias=int(referencia["sequia_maxima_dias"]),
        win_rate_actual=(ganadoras / len(operaciones)) if operaciones else None,
        win_rate_esperado=float(referencia["win_rate_esperado"]),
        veredicto=veredicto,
        minimo_para_comparar=minimo,
        operaciones_de_referencia=int(referencia["operaciones_de_referencia"]),
        poblacion_de_referencia=str(referencia["poblacion_de_referencia"]),
    )
