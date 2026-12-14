"""La barra de aceptación: cinco medidas de dolor, y ninguna decide sola.

## Por qué existe, y qué estaba mal

La barra original era "¿baja la racha perdedora máxima?", contada en
operaciones. Se usó cuatro veces entre el 06 y el 07/10/2026 antes de que
apareciera el defecto: **un filtro de entrada reduce el número de operaciones,
y una racha de longitud fija es una fracción mayor de una actividad menor.**

Lo que eso produjo, medido:

* ``media 50 + enfriamiento 42`` tenía los mejores titulares —P&L por encima del
  caso base, caída del 31,8% al 24,8%, las tres crisis abajo— y era la **peor de
  diez configuraciones** en racha por operación: 7,02% contra 4,75% del caso
  base. 58 rachas sobre 826 operaciones en vez de 64 sobre 1.348.
* La misma fila estiraba la peor racha de **169 días a 311**. Los dólares bajaban
  un 7% y el tiempo bajo el agua casi se duplicaba. Con una sola medida, eso era
  invisible.

## Por qué cinco y no una compuesta

Un índice único —dolor por dólar, o cualquier ponderación— esconde justo lo que
hay que ver: que una configuración compra dólares pagando tiempo. Elegir los
pesos de ese índice sería tomar la decisión en nombre del usuario, y es su
decisión. Así que las cinco se reportan por separado:

1. **Caída máxima en % de la equidad.** Lo que el saldo retrocede. Sobre la
   EQUIDAD, nunca sobre el pico del P&L acumulado: eso dio un 121,3% imposible
   en la primera versión del sobre de dolor.
2. **Dólares de la peor racha.** El agujero en dinero.
3. **Días de la peor racha.** Cuánto dura el agujero. Es la medida que más
   castiga a quien lo vive y la que ninguna otra captura.
4. **Racha por operación.** La longitud de la racha relativa a la actividad.
   Es la que corrige el defecto: sin ella, reducir operaciones parece reducir
   dolor.
5. **Días bajo el agua.** La sequía: cuánto se tarda en recuperar un máximo
   anterior. Un agujero del 20% recuperado en un mes y otro del 20% que tarda
   cuatro años se viven de forma muy distinta, y ninguna de las otras cuatro
   distingue esos dos casos.

## Por qué el veredicto es estricto

Una candidata **pasa** solo si ninguna de las cinco empeora. Si mejora cuatro y
empeora una, no es una mejora de soportabilidad: es un intercambio, y un
intercambio lo decide el usuario, no el script. Esa es la regla que habría
frenado la tentación de adoptar ``media 50 + enfriamiento 42``.

Las cinco se **juzgan**, no solo se imprimen. Una columna en pantalla que no
cuenta para el veredicto es la misma deriva que este proyecto arrastra seis
veces: lo que se muestra y lo que gobierna, separándose en silencio.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from src.backtest.rachas import rachas_con_fechas
from src.backtest.replay import Operacion

# Patrimonio de partida del simulador. Las caidas se expresan en fraccion de la
# EQUIDAD, asi que este es su denominador inicial.
PATRIMONIO_INICIAL = 1_000_000.0

# Veredictos posibles de una comparacion.
# Las fechas se repiten mucho -unas 2.500 distintas en diez anos- y el calculo
# de bandas de tolerancia llama a esto millones de veces. Sin memo, construir
# pd.Timestamp domina el tiempo del estudio entero.
@lru_cache(maxsize=8192)
def _fecha(cadena: str) -> pd.Timestamp:
    """Convierte una fecha ``YYYY-MM-DD`` a ``Timestamp``, memorizada.

    Args:
        cadena: La fecha.

    Returns:
        El ``Timestamp`` correspondiente.
    """
    return pd.Timestamp(cadena)


PASA = "PASA"
NO_PASA = "NO PASA"
INTERCAMBIO = "INTERCAMBIO - decision humana"

# Cuarto veredicto, anadido el 13/10/2026. Hasta entonces `NO PASA` significaba
# DOS cosas y la tabla no las distinguia: "alguna medida empeoro" y "ninguna
# medida cambio de forma demostrable". La segunda aparece cuando las cinco
# diferencias caen DENTRO de la banda del azar, o sea cuando la candidata es
# indistinguible de simplemente operar menos.
#
# Why importa: son dos hallazgos opuestos. "Empeora" dice que la regla dana;
# "indistinguible" dice que no se puede afirmar nada, que con bandas anchas es
# el resultado mas comun y el mas facil de confundir con un fracaso. Al releer
# la rejilla del enfriamiento con el dimensionado alineado, `media 50 + enfr 17`
# mejoraba las CINCO medidas y salia `NO PASA`: las cinco mejoras estaban dentro
# del ruido. Leerlo como fracaso habria hecho parecer isla a lo que era ruido.
INDISTINGUIBLE = "INDISTINGUIBLE del azar"


@dataclass(frozen=True)
class Soportabilidad:
    """Las cinco medidas de dolor de una configuración.

    Attributes:
        operaciones: Total de operaciones cerradas.
        caida_maxima_pct: Mayor retroceso de la equidad, en fracción.
        peor_racha_operaciones: Longitud de la peor racha perdedora.
        peor_racha_dolares: Pérdida acumulada de esa racha, negativa.
        peor_racha_dias: Días de calendario que duró esa racha.
        peor_racha_inicio: Fecha de salida de su primera perdedora.
        peor_racha_fin: Fecha de salida de su última perdedora.
        dias_bajo_el_agua: Mayor número de días entre dos máximos de equidad.
            Incluye el tramo final si la curva termina por debajo de su máximo:
            seguir bajo el agua al final del histórico es un hecho, no un dato
            que falte.
        racha_por_operacion: ``peor_racha_operaciones / operaciones``. Es la que
            corrige el defecto de la barra original.
    """

    operaciones: int
    caida_maxima_pct: float
    peor_racha_operaciones: int
    peor_racha_dolares: float
    peor_racha_dias: int
    peor_racha_inicio: str
    peor_racha_fin: str
    dias_bajo_el_agua: int
    racha_por_operacion: float


def caida_maxima_pct(operaciones: Sequence[Operacion]) -> float:
    """Mayor retroceso de la curva de equidad, en fracción del patrimonio.

    Args:
        operaciones: Operaciones YA ordenadas cronológicamente.

    Returns:
        La caída máxima como fracción positiva.
    """
    equidad = PATRIMONIO_INICIAL
    pico = PATRIMONIO_INICIAL
    peor = 0.0
    for operacion in operaciones:
        equidad += operacion.pnl
        pico = max(pico, equidad)
        peor = max(peor, (pico - equidad) / pico)
    return peor


def dias_bajo_el_agua(operaciones: Sequence[Operacion]) -> int:
    """Días del tramo más largo entre caer bajo un máximo y recuperarlo.

    Es la sequía: cuánto se tarda en volver a un máximo anterior. Mide una cosa
    que la caída máxima no mide — un agujero del 20% que se recupera en un mes y
    otro del 20% que tarda cuatro años se viven de forma muy distinta.

    **La sequía empieza cuando la equidad cae por debajo del máximo, no cuando
    pasa el tiempo.** La primera versión de esta función contaba los días entre
    dos máximos *consecutivos*, y con eso dos operaciones ganadoras separadas
    por cinco meses producían una sequía de 151 días en una curva que nunca
    bajó del pico. El defecto estaba en la definición, no en el código.

    El tramo final cuenta aunque la curva no haya recuperado: terminar bajo el
    agua es un hecho del histórico, y descartarlo premiaría a las
    configuraciones que acaban peor.

    Args:
        operaciones: Operaciones YA ordenadas cronológicamente por fecha de
            salida.

    Returns:
        Días de la sequía más larga, o ``0`` sin operaciones.
    """
    if not operaciones:
        return 0

    equidad = PATRIMONIO_INICIAL
    pico = PATRIMONIO_INICIAL
    fecha_del_pico = _fecha(operaciones[0].fecha_salida)
    peor = 0
    bajo_el_agua = False

    for operacion in operaciones:
        equidad += operacion.pnl
        fecha = _fecha(operacion.fecha_salida)
        if equidad >= pico:
            # Igualar el pico ya es recuperarlo: la sequia termina aqui.
            if bajo_el_agua:
                peor = max(peor, (fecha - fecha_del_pico).days)
            pico = equidad
            fecha_del_pico = fecha
            bajo_el_agua = False
        else:
            bajo_el_agua = True

    if bajo_el_agua:
        ultima = _fecha(operaciones[-1].fecha_salida)
        peor = max(peor, (ultima - fecha_del_pico).days)
    return peor


def medir(operaciones: Sequence[Operacion]) -> Soportabilidad:
    """Calcula las cinco medidas de dolor de una cartera.

    Args:
        operaciones: Operaciones YA ordenadas cronológicamente por fecha de
            salida. Esta función no las ordena: el criterio de orden es una
            decisión de medición y esconderla aquí la volvería invisible.

    Returns:
        Las medidas. Sin operaciones devuelve todo a cero, que significa "no
        operé" y no "no dolió".
    """
    rachas = rachas_con_fechas(operaciones)
    if not operaciones or not rachas:
        return Soportabilidad(
            operaciones=len(operaciones),
            caida_maxima_pct=caida_maxima_pct(operaciones),
            peor_racha_operaciones=0,
            peor_racha_dolares=0.0,
            peor_racha_dias=0,
            peor_racha_inicio="",
            peor_racha_fin="",
            dias_bajo_el_agua=dias_bajo_el_agua(operaciones),
            racha_por_operacion=0.0,
        )

    longitud, inicio, fin, pnl = max(rachas, key=lambda racha: racha[0])
    return Soportabilidad(
        operaciones=len(operaciones),
        caida_maxima_pct=caida_maxima_pct(operaciones),
        peor_racha_operaciones=longitud,
        peor_racha_dolares=pnl,
        peor_racha_dias=(_fecha(fin) - _fecha(inicio)).days,
        peor_racha_inicio=inicio,
        peor_racha_fin=fin,
        dias_bajo_el_agua=dias_bajo_el_agua(operaciones),
        racha_por_operacion=longitud / len(operaciones),
    )


# Las cinco medidas, con su nombre para la salida. Todas son "menos es mejor",
# que es lo que permite un veredicto automatico sin ponderar nada. Esta tupla es
# la UNICA definicion de la barra: lo que se imprime sale de aqui, asi que no
# puede haber una columna en pantalla que el veredicto ignore.
# (campo, nombre legible, menos_es_mejor). La direccion va declarada aqui y no
# deducida del nombre: `peor_racha_dolares` es NEGATIVA, asi que para ella mas es
# mejor, y una comparacion que lo ignore invierte su lectura exactamente en la
# medida del agujero en dinero.
MEDIDAS: Tuple[Tuple[str, str, bool], ...] = (
    ("caida_maxima_pct", "caida % equidad", True),
    ("peor_racha_dolares", "dolares peor racha", False),
    ("peor_racha_dias", "dias peor racha", True),
    ("dias_bajo_el_agua", "dias bajo el agua", True),
    ("racha_por_operacion", "racha / operacion", True),
)


def _empeora(menos_es_mejor: bool, referencia: float, candidata: float) -> bool:
    """Decide si una medida empeoró, según su dirección declarada.

    Args:
        menos_es_mejor: Dirección de la medida, de :data:`MEDIDAS`.
        referencia: Valor del caso base.
        candidata: Valor de la candidata.

    Returns:
        ``True`` si la candidata está peor.
    """
    if menos_es_mejor:
        return candidata > referencia
    return candidata < referencia


def comparar(
    referencia: Soportabilidad,
    candidata: Soportabilidad,
    bandas: Optional[Dict[str, Tuple[float, float]]] = None,
) -> Tuple[str, List[str], List[str]]:
    """Compara una candidata contra el caso base y emite veredicto.

    El veredicto es estricto a propósito: una candidata pasa solo si **ninguna**
    de las cinco medidas empeora. Mejorar cuatro y empeorar una no es una mejora
    de soportabilidad, es un intercambio — y un intercambio lo decide el
    usuario, no el script.

    **Con ``bandas``, una diferencia dentro de la banda cuenta como igual.** Sin
    ellas, cualquier diferencia cuenta, y eso convirtió un continuo ruidoso en un
    binario que parpadeaba: en la rejilla del enfriamiento el plazo 16 "falló"
    por 177 días contra 169, y el 13 por una sequía de 1.637 contra 1.632. Las
    bandas vienen de :mod:`src.backtest.tolerancia`, que mide cuánto se mueve
    cada medida cuando la referencia simplemente opera menos, al azar.

    Args:
        referencia: Medidas del caso base.
        candidata: Medidas de la configuración a juzgar.
        bandas: Mapa ``{campo: (inferior, superior)}`` del ruido esperable, o
            ``None`` para comparar sin tolerancia.

    **Cuatro veredictos, no tres:**

    * ``PASA`` — alguna medida mejora y ninguna empeora.
    * ``NO_PASA`` — alguna medida empeora y ninguna mejora.
    * ``INTERCAMBIO`` — mejora unas y empeora otras; lo decide el usuario.
    * ``INDISTINGUIBLE`` — ni mejoras ni empeoramientos. Con bandas significa
      que las cinco diferencias caen dentro del ruido, que es el resultado más
      común cuando la banda es ancha, y **no** es un fracaso: es que no hay nada
      que afirmar. Hasta el 13/10/2026 este caso devolvía ``NO_PASA`` y era
      indistinguible de "empeora" al leer la tabla.

    Returns:
        Tupla ``(veredicto, mejoras, empeoramientos)``, cada lista con los
        nombres legibles de las medidas que cambiaron. Las que quedan iguales no
        aparecen en ninguna de las dos, así que con ``INDISTINGUIBLE`` las dos
        vienen vacías.
    """
    mejoras: List[str] = []
    empeoramientos: List[str] = []

    for campo, legible, menos_es_mejor in MEDIDAS:
        valor_referencia = float(getattr(referencia, campo))
        valor_candidata = float(getattr(candidata, campo))

        if bandas is not None and campo in bandas:
            inferior, superior = bandas[campo]
            # Dentro de la banda es indistinguible de operar menos al azar.
            if inferior <= valor_candidata <= superior:
                continue
            fuera_por_abajo = valor_candidata < inferior
            if fuera_por_abajo == menos_es_mejor:
                mejoras.append(legible)
            else:
                empeoramientos.append(legible)
            continue

        if valor_candidata == valor_referencia:
            continue
        if _empeora(menos_es_mejor, valor_referencia, valor_candidata):
            empeoramientos.append(legible)
        else:
            mejoras.append(legible)

    if empeoramientos and mejoras:
        return INTERCAMBIO, mejoras, empeoramientos
    if empeoramientos:
        return NO_PASA, mejoras, empeoramientos
    if mejoras:
        return PASA, mejoras, empeoramientos
    # Ni mejoras ni empeoramientos: con bandas, las cinco diferencias cayeron
    # dentro del ruido. NO es un fracaso — es que no hay nada que afirmar. Sin
    # bandas solo puede ocurrir con las cinco medidas EXACTAMENTE iguales.
    return INDISTINGUIBLE, mejoras, empeoramientos


def como_diccionario(medidas: Soportabilidad) -> Dict[str, object]:
    """Devuelve las medidas como diccionario, para imprimir en tabla.

    Args:
        medidas: Las medidas.

    Returns:
        Diccionario con los campos de :class:`Soportabilidad`.
    """
    return {
        "operaciones": medidas.operaciones,
        "caida_maxima_pct": medidas.caida_maxima_pct,
        "peor_racha_operaciones": medidas.peor_racha_operaciones,
        "peor_racha_dolares": medidas.peor_racha_dolares,
        "peor_racha_dias": medidas.peor_racha_dias,
        "dias_bajo_el_agua": medidas.dias_bajo_el_agua,
        "racha_por_operacion": medidas.racha_por_operacion,
    }


def cabecera() -> str:
    """Cabecera de la tabla de soportabilidad."""
    return (
        f"  {'config':<24} {'oper':>5} {'caida':>7} {'$ racha':>12} "
        f"{'dias':>5} {'seca':>5} {'r/op':>6}  veredicto"
    )


def fila(etiqueta: str, medidas: Soportabilidad, veredicto: Optional[str]) -> str:
    """Una fila de la tabla de soportabilidad.

    Args:
        etiqueta: Nombre de la configuración.
        medidas: Sus medidas.
        veredicto: El veredicto, o ``None`` para el caso base.

    Returns:
        La línea formateada.
    """
    return (
        f"  {etiqueta:<24} {medidas.operaciones:>5} "
        f"{medidas.caida_maxima_pct * 100:>6.1f}% "
        f"{medidas.peor_racha_dolares:>+12,.0f} "
        f"{medidas.peor_racha_dias:>5} {medidas.dias_bajo_el_agua:>5} "
        f"{medidas.racha_por_operacion * 100:>5.2f}%  "
        f"{veredicto if veredicto else '(referencia)'}"
    )
