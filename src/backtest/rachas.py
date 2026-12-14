"""Rachas perdedoras de una cartera, y cómo atribuirlas a una crisis.

## Por qué vive en ``src`` y no en un script

Esta lógica estaba duplicada en ``medir_dolor_esperado.py`` y en
``walkforward_regimen.py``, y una de las dos copias tenía un criterio de
atribución falso. Dos copias de la misma regla son la deriva del proyecto
esperando a ocurrir: la que se corrige es la que alguien está leyendo, y la otra
sigue contando otra historia.

Vive aquí también para que tenga pruebas. El defecto que motivó el módulo
—atribuir a febrero de 2018 una racha que solo rozaba la ventana— no lo habría
detectado ninguna prueba, porque no había ninguna.

## Por qué el orden es por fecha de SALIDA

Una racha es una secuencia de pérdidas *sentidas*, y una pérdida se siente
cuando se materializa, no cuando se abrió la posición. Ordenar por fecha de
entrada mezclaría operaciones que se solapan en el tiempo y produciría rachas
que nadie vivió en ese orden.
"""

from __future__ import annotations

from typing import List, Sequence, Tuple

from src.backtest.replay import Operacion

# (longitud, fecha_inicio, fecha_fin, pnl_acumulado)
Racha = Tuple[int, str, str, float]


def rachas_con_fechas(operaciones: Sequence[Operacion]) -> List[Racha]:
    """Cada racha perdedora con su longitud, fechas y pérdida acumulada.

    Las fechas importan: una racha de 64 con una mediana de 2 no es azar -con
    25% de acierto la probabilidad es de 1 en 100 millones- así que hay algo
    sistemático detrás, y saber CUÁNDO ocurrió es lo que permite nombrarlo.

    Args:
        operaciones: Operaciones YA ordenadas cronológicamente por fecha de
            salida. Esta función no las ordena: hacerlo aquí ocultaría al
            llamador que el criterio de orden es una decisión de medición.

    Returns:
        Lista de ``(longitud, fecha_inicio, fecha_fin, pnl_acumulado)`` en el
        orden en que ocurrieron.
    """
    rachas: List[Racha] = []
    actual = 0
    inicio = ""
    fin = ""
    acumulado = 0.0

    for operacion in operaciones:
        if operacion.ganadora:
            if actual:
                rachas.append((actual, inicio, fin, acumulado))
            actual, acumulado = 0, 0.0
        else:
            if not actual:
                inicio = operacion.fecha_salida
            actual += 1
            acumulado += operacion.pnl
            fin = operacion.fecha_salida

    if actual:
        rachas.append((actual, inicio, fin, acumulado))
    return rachas


def longitudes(operaciones: Sequence[Operacion]) -> List[int]:
    """Solo las longitudes de las rachas, para percentiles.

    Args:
        operaciones: Operaciones YA ordenadas cronológicamente.

    Returns:
        Longitud de cada racha, en el orden en que ocurrieron.
    """
    return [longitud for longitud, _, _, _ in rachas_con_fechas(operaciones)]


def racha_que_empieza_en(
    rachas: Sequence[Racha], desde: str, hasta: str
) -> Tuple[int, float]:
    """Racha más larga que EMPIEZA dentro de una ventana de fechas.

    El criterio es la fecha de inicio, y no es un detalle. Las dos alternativas
    fallan, cada una por su lado:

    * **Solape** atribuye a la ventana cualquier racha que la roce. Fue la
      primera versión, y daba 63 para febrero de 2018 cuando la medición de
      referencia era 45: una racha larga que empezaba mucho antes quedaba
      contada como si fuera de esa crisis. Lo que delató el defecto fue un
      imposible aritmético —63 pérdidas seguidas no caben en cuatro meses con
      135 operaciones al año—, no la tabla, que se veía normal.
    * **Contención completa** descarta justo el caso que importa: la racha de
      2022 duró 169 días y cruza el año, así que exigir que cayera entera
      dentro de la ventana la dejaría fuera.

    La fecha de inicio es la que nombra una racha, igual que a una crisis se la
    nombra por cuándo empezó.

    Args:
        rachas: Rachas con fechas, de :func:`rachas_con_fechas`.
        desde: Inicio de la ventana, ``YYYY-MM-DD``, inclusive.
        hasta: Fin de la ventana, ``YYYY-MM-DD``, inclusive.

    Returns:
        Tupla ``(longitud, pnl_acumulado)`` de la racha más larga que empieza
        dentro, o ``(0, 0.0)`` si ninguna lo hace. El cero significa "ninguna
        racha empezó aquí", que no es lo mismo que "no hubo pérdidas".
    """
    candidatas = [
        (longitud, pnl)
        for longitud, inicio, _fin, pnl in rachas
        if desde <= inicio <= hasta
    ]
    if not candidatas:
        return 0, 0.0
    return max(candidatas, key=lambda par: par[0])
