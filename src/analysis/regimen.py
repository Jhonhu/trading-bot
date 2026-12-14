"""Filtro de régimen de mercado: cuándo el camino mecánico tiene permiso de abrir.

## Por qué existe

Medido sobre 24 símbolos y 10 años con la configuración de producción: la racha
perdedora máxima **por símbolo** es de 15 operaciones, y la de **cartera** es de
64. Esa diferencia no es mala suerte acumulada, es correlación: las tres peores
rachas —2022 (64 en 169 días, -362.788), febrero de 2018 (45) y el COVID (39)—
fueron caídas amplias de mercado, no fallos de un símbolo.

Un filtro por símbolo no puede atacar eso, porque el problema no está en ningún
símbolo. Hace falta una señal **de mercado**, común a todos, que corte las
entradas mientras el mercado entero cae.

## Por qué SPY y su media larga, decidido ANTES de medir

La regla se eligió a priori, por fuera de los datos de validación, y esto importa
más que su elegancia: elegir la señal mirando los mismos diez años con los que se
va a validar es sobreajuste, y produciría un filtro que explica el pasado sin
servir para el futuro.

Se eligió "SPY por encima de su media móvil simple de N sesiones" porque:

* Es exógena al universo. Los 24 símbolos del estudio son los que el filtro
  filtra; usar su propia amplitud como señal haría que la medición se mordiera
  la cola.
* Tiene **un solo parámetro**, N. Cada parámetro extra multiplica las formas de
  sobreajustar, y N es además lo único que el walk-forward tiene que elegir.
* Está documentada fuera de este proyecto desde mucho antes, así que no es un
  hallazgo nuestro sobre nuestros datos.

## Por qué devuelve fechas y no un indicador dentro de ``replay``

``replay`` no sabe que SPY existe, y no debe saberlo. El régimen se calcula aquí,
una vez, y se le entrega como un conjunto de fechas en las que se permite abrir.
Dos consecuencias buscadas:

* El filtro queda **exógeno a lo que filtra**: la simulación no puede consultar
  el índice ni por accidente.
* Las fechas son el único empalme correcto entre el calendario de SPY y el de
  cada símbolo. Un índice de vela no sirve: la vela 300 de SPY y la vela 300 de
  NVDA no son el mismo día si alguno tiene un hueco en su histórico.

## El calentamiento, y por qué se verifica aparte

Las primeras ``ventana - 1`` sesiones de SPY no tienen media. Esas fechas **no
aparecen** en el conjunto, así que quedan bloqueadas. Es la opción conservadora,
pero crea un riesgo de lectura: si el histórico del índice empieza a la vez que
el de los símbolos, el primer tramo saldría sin operaciones y **parecería que el
filtro funciona** cuando lo que pasó es que no había media que consultar.

Por eso ``cobertura_suficiente`` existe y hay que llamarla. El resultado de una
validación cuyo índice no cubre el calentamiento no es comparable con nada.
"""

from __future__ import annotations

from typing import Dict, FrozenSet, List, Optional

import pandas as pd

from src.logger_config import get_logger

logger = get_logger(__name__)


def fechas_de_barras(barras: pd.DataFrame) -> List[str]:
    """Extrae las fechas de las velas como cadenas ``YYYY-MM-DD``.

    Args:
        barras: Marco con una columna ``date``.

    Returns:
        Lista de fechas en el mismo orden que las velas.
    """
    return [str(pd.Timestamp(valor).date()) for valor in barras["date"]]


def regimen_por_fecha(indice: pd.DataFrame, ventana: int) -> Dict[str, bool]:
    """Calcula, para cada sesión del índice, si el régimen es alcista.

    Alcista significa que el cierre del índice está **por encima** de su media
    móvil simple de ``ventana`` sesiones. Se compara el cierre del día con la
    media que incluye ese mismo día, que es la información disponible al cierre:
    la entrada del bot ocurre en la apertura siguiente, así que no hay anticipo.

    Las sesiones sin media definida —las primeras ``ventana - 1``— no aparecen
    en el resultado. Ausente no es ``False``: es "no se sabe", y el llamador
    tiene que decidir qué hacer con eso.

    Args:
        indice: Velas diarias del índice, con ``date`` y ``close``, en orden
            cronológico.
        ventana: Sesiones de la media móvil.

    Returns:
        Mapa ``{fecha: es_alcista}`` solo con las fechas que tienen media.

    Raises:
        ValueError: Si ``ventana`` no es positiva o faltan columnas.
    """
    if ventana <= 0:
        raise ValueError(f"la ventana debe ser positiva, se recibio {ventana}")
    for columna in ("date", "close"):
        if columna not in indice.columns:
            raise ValueError(f"el indice no tiene la columna {columna}")

    cierres = indice["close"].astype(float)
    medias = cierres.rolling(window=ventana, min_periods=ventana).mean()
    fechas = fechas_de_barras(indice)

    resultado: Dict[str, bool] = {}
    for posicion, fecha in enumerate(fechas):
        media = medias.iloc[posicion]
        if pd.isna(media):
            continue
        resultado[fecha] = bool(cierres.iloc[posicion] > media)
    return resultado


def fechas_permitidas(indice: pd.DataFrame, ventana: int) -> FrozenSet[str]:
    """Fechas en las que el régimen permite abrir posiciones.

    Args:
        indice: Velas diarias del índice.
        ventana: Sesiones de la media móvil.

    Returns:
        Conjunto de fechas con régimen alcista. Las fechas sin media quedan
        fuera, es decir bloqueadas.
    """
    return frozenset(
        fecha
        for fecha, alcista in regimen_por_fecha(indice, ventana).items()
        if alcista
    )


def cobertura_suficiente(
    indice: pd.DataFrame, ventana: int, primera_fecha_evaluada: str
) -> bool:
    """Comprueba que el índice tiene media definida antes de la primera evaluación.

    Si no la tiene, el tramo inicial de la validación saldría sin operaciones
    por falta de datos y no por decisión del filtro. Los dos casos producen el
    mismo número —cero entradas— y solo esta comprobación los distingue.

    Args:
        indice: Velas diarias del índice.
        ventana: Sesiones de la media móvil.
        primera_fecha_evaluada: Primera fecha en que la validación abriría,
            en formato ``YYYY-MM-DD``.

    Returns:
        ``True`` si hay al menos ``ventana`` sesiones de índice anteriores o
        iguales a esa fecha.
    """
    fechas = fechas_de_barras(indice)
    anteriores = sum(1 for fecha in fechas if fecha <= primera_fecha_evaluada)
    if anteriores < ventana:
        logger.warning(
            "cobertura del indice insuficiente: %d sesiones hasta %s, la media "
            "de %d necesita al menos %d",
            anteriores,
            primera_fecha_evaluada,
            ventana,
            ventana,
        )
        return False
    return True


def resumir_regimen(indice: pd.DataFrame, ventana: int) -> Dict[str, object]:
    """Describe cuánto bloquea el filtro, para poder juzgarlo antes de usarlo.

    Un filtro que bloquea el 2% del tiempo no puede haber cambiado nada, y uno
    que bloquea el 70% no está filtrando caídas: está dejando de operar.

    Args:
        indice: Velas diarias del índice.
        ventana: Sesiones de la media móvil.

    Returns:
        Diccionario con ``sesiones_con_media``, ``sesiones_alcistas``,
        ``fraccion_alcista``, ``primera_fecha`` y ``ultima_fecha``.
    """
    regimen = regimen_por_fecha(indice, ventana)
    total = len(regimen)
    alcistas = sum(1 for valor in regimen.values() if valor)
    ordenadas = sorted(regimen)
    return {
        "ventana": ventana,
        "sesiones_con_media": total,
        "sesiones_alcistas": alcistas,
        "fraccion_alcista": (alcistas / total) if total else None,
        "primera_fecha": ordenadas[0] if ordenadas else None,
        "ultima_fecha": ordenadas[-1] if ordenadas else None,
    }


def sesiones_cerradas(
    indice: pd.DataFrame, fecha_mercado_actual: Optional[str]
) -> List[str]:
    """Fechas del índice que ya cerraron, excluyendo la sesión en curso.

    Mientras el mercado está abierto, ``reqHistoricalData`` devuelve también la
    vela de HOY, a medio formar. Usarla haría que el régimen pudiera voltearse
    entre pasadas del mismo día: una señal nacida a las 10:00 vería un régimen y
    otra a las 14:00 vería otro, y volver a correrlo daría algo distinto.

    Args:
        indice: Velas diarias del índice, con ``date``.
        fecha_mercado_actual: Fecha de mercado en curso, ``YYYY-MM-DD``. Las
            velas con esa fecha o posteriores se descartan. ``None`` las acepta
            todas, que es lo que quieren los estudios sobre histórico cerrado.

    Returns:
        Las fechas que ya cerraron, en orden.
    """
    fechas = fechas_de_barras(indice)
    if fecha_mercado_actual is None:
        return fechas
    return [fecha for fecha in fechas if fecha < fecha_mercado_actual]


def regimen_de_la_ultima_sesion_cerrada(
    indice: pd.DataFrame, ventana: int, fecha_mercado_actual: Optional[str] = None
) -> Optional[bool]:
    """Régimen vigente según la última sesión que YA cerró.

    Es la forma que se decidió el 07/10/2026 para el libro sombra en vivo:
    estructuralmente idéntica al estudio —cierre contra media, los dos de velas
    completas— con un día de retraso que queda documentado, y determinista, así
    que todas las señales del mismo día ven el mismo régimen.

    Args:
        indice: Velas diarias del índice, con ``date`` y ``close``.
        ventana: Sesiones de la media móvil.
        fecha_mercado_actual: Fecha de mercado en curso, para descartar su vela
            a medio formar.

    Returns:
        ``True`` si el cierre supera a su media, ``False`` si no, y **``None``
        si no se puede saber** —sin datos suficientes para la media—. ``None``
        no es ``False``: el llamador tiene que distinguir "el mercado está
        bajista" de "no sé en qué régimen estamos", porque la segunda no
        autoriza a registrar nada.
    """
    cerradas = sesiones_cerradas(indice, fecha_mercado_actual)
    if len(cerradas) < ventana:
        return None

    regimen = regimen_por_fecha(indice, ventana)
    ultima = cerradas[-1]
    return regimen.get(ultima)


def sesiones_transcurridas(
    indice: pd.DataFrame, desde_fecha: str, fecha_mercado_actual: Optional[str] = None
) -> int:
    """Sesiones de mercado cerradas desde una fecha, sin contarla.

    El enfriamiento se mide en SESIONES, no en días de calendario: dieciséis
    días naturales incluyen fines de semana y festivos, y serían unas once
    sesiones. El calendario sale del propio índice, que ya se descarga para el
    régimen, así que no hace falta una fuente de días hábiles aparte.

    Args:
        indice: Velas diarias del índice.
        desde_fecha: Fecha de referencia, ``YYYY-MM-DD``. No se cuenta.
        fecha_mercado_actual: Fecha en curso, cuya vela se descarta.

    Returns:
        Número de sesiones cerradas posteriores a ``desde_fecha``.
    """
    return sum(
        1 for fecha in sesiones_cerradas(indice, fecha_mercado_actual)
        if fecha > desde_fecha
    )
