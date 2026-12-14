"""Cuánto se mueve cada medida de dolor por azar, para no confundir ruido con regla.

## El defecto que esto arregla

La barra de aceptación compara cinco medidas y exige que ninguna empeore. Con
eso, la rejilla del enfriamiento salió así (media 50 + enfriamiento, 17 plazos):

    5 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 42
    x x x x  V  V  x  x  V  V  x  V  V  V  x  x  x

Pasadas salteadas. Y los fallos de dentro de la banda tropiezan por nada:

* plazo 16 falla **solo** por días de la peor racha: 177 contra 169.
* plazo 12 falla **solo** por racha/operación: 4,81% contra 4,75%.
* plazo 13 falla por sequía de 1.637 contra 1.632 — cinco días sobre mil
  seiscientos.

Un ``AND`` estricto sobre cinco medidas ruidosas produce un veredicto tan
ruidoso como ellas. El umbral convierte en binario algo que es continuo, y el
binario parpadea.

## Por qué el nulo es "operar menos, al azar"

La tentación es declarar una tolerancia redonda —un 5%— pero elegir ese número
sabiendo qué celdas pasan es el mismo sobreajuste con otra cara.

En lugar de eso, la banda se **mide**. El nulo es exactamente el confuso que ya
se identificó: toda candidata opera menos que la referencia, y una racha de
longitud fija es una fracción mayor de una actividad menor. Así que el nulo es
*quitarle a la referencia el mismo NÚMERO de operaciones, pero al azar*.

Si una candidata no bate a "operar menos al azar", su mejora era el recuento, no
la regla.

## Por qué adelgazar y no remuestrear

Se **adelgaza**: se descartan operaciones al azar y las que quedan conservan su
orden y su fecha. Un remuestreo con reemplazo reordenaría el tiempo, y entonces
``dias_bajo_el_agua`` y ``peor_racha_dias`` medirían sobre fechas que no van
hacia adelante — dos de las cinco medidas quedarían sin sentido.

Adelgazar conserva el tramo histórico completo, las fechas reales y el orden. Y
es el nulo exacto: la candidata quitó operaciones eligiéndolas; el nulo quita
las mismas eligiéndolas al azar.

## Los parámetros, declarados aquí antes de mirar ningún resultado

* ``REPETICIONES = 500``. Con 500 el percentil 5 se estima sobre 25 puntos, que
  es poco pero suficiente para una banda; subirlo multiplica el tiempo y el
  cálculo ya es el más caro del estudio.
* ``PERCENTIL_INFERIOR = 5`` y ``PERCENTIL_SUPERIOR = 95``, el intervalo
  bilateral del 90% convencional.
* ``SEMILLA = 20261007``, la fecha. Fija para que el resultado se reproduzca:
  una banda que cambia en cada corrida no se puede citar.
"""

from __future__ import annotations

import random
from typing import Dict, List, Sequence, Tuple

from src.backtest.replay import Operacion
from src.backtest.soportabilidad import MEDIDAS, Soportabilidad, medir

REPETICIONES = 500
PERCENTIL_INFERIOR = 5.0
PERCENTIL_SUPERIOR = 95.0
SEMILLA = 20261007

# (inferior, superior) de cada medida, por nombre de campo.
Bandas = Dict[str, Tuple[float, float]]


def percentil(valores: Sequence[float], fraccion: float) -> float:
    """Percentil por interpolación lineal, sin dependencias.

    Args:
        valores: Muestra, no necesariamente ordenada.
        fraccion: Percentil pedido, de 0 a 100.

    Returns:
        El valor del percentil.

    Raises:
        ValueError: Si la muestra está vacía.
    """
    if not valores:
        raise ValueError("no se puede sacar un percentil de una muestra vacia")
    ordenados = sorted(valores)
    if len(ordenados) == 1:
        return ordenados[0]
    posicion = (len(ordenados) - 1) * fraccion / 100.0
    bajo = int(posicion)
    alto = min(bajo + 1, len(ordenados) - 1)
    peso = posicion - bajo
    return ordenados[bajo] * (1.0 - peso) + ordenados[alto] * peso


def adelgazar(
    operaciones: Sequence[Operacion], objetivo: int, azar: random.Random
) -> List[Operacion]:
    """Descarta operaciones al azar hasta quedarse con ``objetivo``, sin reordenar.

    Conservar el orden y las fechas es lo que permite que las medidas de días
    sigan significando algo. Un remuestreo con reemplazo las invalidaría.

    Args:
        operaciones: Cartera de referencia, en orden cronológico.
        objetivo: Cuántas operaciones dejar.
        azar: Generador, para que la banda sea reproducible.

    Returns:
        Las operaciones supervivientes, en su orden original.
    """
    if objetivo >= len(operaciones):
        return list(operaciones)
    indices = sorted(azar.sample(range(len(operaciones)), objetivo))
    return [operaciones[indice] for indice in indices]


def bandas_por_azar(
    referencia: Sequence[Operacion],
    objetivo: int,
    repeticiones: int = REPETICIONES,
    semilla: int = SEMILLA,
) -> Bandas:
    """Banda de cada medida cuando la referencia opera ``objetivo`` veces al azar.

    Args:
        referencia: Cartera del caso base, en orden cronológico.
        objetivo: Número de operaciones de la candidata a la que se compara.
        repeticiones: Cuántos adelgazamientos simular.
        semilla: Semilla del generador.

    Returns:
        Mapa ``{campo: (percentil_inferior, percentil_superior)}``.

    Raises:
        ValueError: Si no hay operaciones de referencia o ``objetivo`` no es
            positivo.
    """
    if not referencia:
        raise ValueError("la referencia no tiene operaciones")
    if objetivo <= 0:
        raise ValueError(f"el objetivo debe ser positivo, se recibio {objetivo}")

    azar = random.Random(semilla)
    muestras: Dict[str, List[float]] = {campo: [] for campo, _, _ in MEDIDAS}

    for _ in range(repeticiones):
        medidas = medir(adelgazar(referencia, objetivo, azar))
        for campo, _, _ in MEDIDAS:
            muestras[campo].append(float(getattr(medidas, campo)))

    return {
        campo: (
            percentil(valores, PERCENTIL_INFERIOR),
            percentil(valores, PERCENTIL_SUPERIOR),
        )
        for campo, valores in muestras.items()
    }


def describir(bandas: Bandas, medidas_referencia: Soportabilidad) -> List[str]:
    """Líneas legibles con la banda de cada medida, para imprimirla.

    Se imprime a propósito: una banda que decide veredictos y no se ve es la
    misma deriva que este proyecto arrastra siete veces.

    Args:
        bandas: Las bandas.
        medidas_referencia: Medidas del caso base, para mostrar el contraste.

    Returns:
        Una línea por medida.
    """
    lineas: List[str] = []
    for campo, legible, _ in MEDIDAS:
        inferior, superior = bandas[campo]
        valor = float(getattr(medidas_referencia, campo))
        if campo in ("caida_maxima_pct", "racha_por_operacion"):
            lineas.append(
                f"    {legible:<20} base {valor * 100:>8.2f}%   banda "
                f"[{inferior * 100:>7.2f}%, {superior * 100:>7.2f}%]"
            )
        elif campo == "peor_racha_dolares":
            lineas.append(
                f"    {legible:<20} base {valor:>+9,.0f}   banda "
                f"[{inferior:>+10,.0f}, {superior:>+10,.0f}]"
            )
        else:
            lineas.append(
                f"    {legible:<20} base {valor:>9,.0f}   banda "
                f"[{inferior:>10,.0f}, {superior:>10,.0f}]"
            )
    return lineas
