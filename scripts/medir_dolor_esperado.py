#!/usr/bin/env python
"""Mide el DOLOR que la estrategia produce, no su ganancia.

Con ratio 4:1 la tasa de acierto medida es de ~28% (27,6% con modelo de
llenado, 28/10/2026, M-67): casi tres de cada cuatro operaciones pierden. Eso convierte las rachas perdedoras largas en el
comportamiento NORMAL del sistema, no en una señal de avería.

El problema que esto resuelve no es técnico, es de conducta. Sin saber cuánto
dolor es normal, un operador apaga el bot después de siete pérdidas seguidas
que estaban dentro de lo esperado — y lo apaga justo antes de la operación que
paga las siete. Un sistema que sabe decir "estás dentro del sobre" cambia más
el comportamiento bajo estrés que cualquier indicador nuevo.

## Qué mide, y por qué estas cifras y no otras

* **Racha perdedora, a nivel CARTERA.** No por símbolo. Lo que el operador vive
  es la secuencia cronológica de todas sus operaciones juntas; que NVDA perdiera
  siete veces seguidas en tres años no se siente, que la cartera pierda siete
  veces seguidas en tres semanas sí.
* **El p95 de la racha, no solo el máximo.** El máximo es UNA observación y
  puede ser un accidente del periodo. El p95 dice qué es rutinario.
* **La sequía: cuánto se tarda en volver a un máximo de equidad.** Es la cifra
  que de verdad rompe a la gente. Una caída del 20% que se recupera en un mes se
  tolera; la misma caída estancada catorce meses, no.
* **La caída máxima en dólares y en porcentaje** del capital simulado.

## La configuración que mide, y su contaminación

Mide la configuración de producción **fija** —confluencia 3, ratio 4:1— sobre el
histórico completo. Como es fija y no se elige por ventana, no hay selección
dentro de cada ventana que sesgue el resultado.

LO QUE SÍ ESTÁ CONTAMINADO, y hay que decirlo: el ratio 4.0 se eligió mirando
estos mismos datos. Así que el P&L de aquí está inflado por esa elección. **Las
cifras de dolor son menos sensibles a eso** —la estructura de rachas la impone
la tasa de acierto, que es consecuencia aritmética del ratio— pero tampoco son
inmunes. Se usan como ORDEN DE MAGNITUD de lo que es normal, no como promesa.

Uso:
    python scripts/medir_dolor_esperado.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

# El script se invoca desde `scripts/`, así que la raíz del proyecto no está en
# sys.path. Sin esto, el import de `src` falla.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Las rachas viven en src/backtest/rachas.py desde el 06/10/2026: estaban
# duplicadas aqui y en walkforward_regimen.py, y una de las dos copias tenia
# un criterio de atribucion falso. Se comprobo la equivalencia sobre 2.000
# secuencias aleatorias antes de sustituirlas, para que las cifras de este
# script sigan siendo comparables con las que ya se publicaron.
from src.backtest.estudio import (
    CALENTAMIENTO,
    DESLIZAMIENTO_DIFERIDO,
    DESLIZAMIENTO_LIMPIO,
    MARGEN_ENTRADA,
    MARGEN_LIMPIO,
    PATRIMONIO_INICIAL,
    cargar_datos,
    parametros_de_produccion,
)
from src.backtest.rachas import longitudes as rachas_perdedoras
from src.backtest.rachas import rachas_con_fechas
from src.backtest.replay import Operacion, ParametrosReplay, repetir_senales
from src.backtest.walkforward import VentanaAnalizador

# LOS PARÁMETROS SALEN DE `parametros_de_produccion`, NO DE AQUÍ (desde el
# 28/10/2026, M-67). Hasta entonces este script declaraba los suyos a mano, y
# se separó de producción dos veces sin que nada lo dijera: el 13/10, cuando
# `replay.py` pasó a fijar los niveles sobre la referencia como el bot (M-33),
# y el 21/10, cuando se declaró el deslizamiento de salida (M-40). Las cifras
# del 03/10 —25,2% de acierto, racha p95 de 18— medían un simulador que ya no
# existía.
#
# Con MODELO DE LLENADO: el bot entra con una orden límite que puede no
# llenarse, así que una señal puede no producir operación. Es la población que
# vive la cuenta (y la que mide el libro sombra). Por eso el escenario lo
# distingue el MARGEN del límite, no el deslizamiento de entrada, que con el
# modelo puesto deja de aplicarse: ver `estudio.MARGEN_LIMPIO`.
ESCENARIOS = {
    "diferido (60 pb)": (DESLIZAMIENTO_DIFERIDO, MARGEN_ENTRADA),
    "limpio (5 pb)": (DESLIZAMIENTO_LIMPIO, MARGEN_LIMPIO),
}


def parametros_del_sobre(deslizamiento: float, margen: float) -> ParametrosReplay:
    """Los parámetros de producción con modelo de llenado, para un escenario.

    Args:
        deslizamiento: Coste de ejecución del escenario.
        margen: Margen del límite de entrada.

    Returns:
        Los parámetros de la simulación.
    """
    return parametros_de_produccion(
        deslizamiento=deslizamiento, modelo_de_llenado=True, margen_entrada=margen
    )




def curva_y_sequia(
    operaciones: Sequence[Operacion],
) -> Tuple[float, float, int, str, str]:
    """Caída máxima y la sequía más larga sin un máximo nuevo de equidad.

    La sequía se mide en DÍAS DE CALENDARIO entre el máximo anterior y el día en
    que se vuelve a superar. En días naturales y no en operaciones porque lo que
    se sufre es el tiempo, no el número de intentos.

    Args:
        operaciones: Operaciones ya ordenadas cronológicamente.

    Returns:
        Tupla ``(caida_maxima_usd, pico_en_la_caida, dias_de_sequia,
        inicio_sequia, fin_sequia)``.
    """
    acumulado = PATRIMONIO_INICIAL
    pico = PATRIMONIO_INICIAL
    fecha_pico = operaciones[0].fecha_salida if operaciones else ""
    caida_maxima = 0.0
    pico_en_la_caida = PATRIMONIO_INICIAL
    sequia_maxima = 0
    inicio = fin = ""

    for operacion in operaciones:
        acumulado += operacion.pnl
        hoy = pd.Timestamp(operacion.fecha_salida)

        if acumulado >= pico:
            # Se superó el máximo anterior: la sequía que venía arrastrándose
            # termina hoy, y solo ahora se sabe cuánto duró.
            dias = (hoy - pd.Timestamp(fecha_pico)).days
            if dias > sequia_maxima:
                sequia_maxima, inicio, fin = dias, fecha_pico, operacion.fecha_salida
            pico = acumulado
            fecha_pico = operacion.fecha_salida
            continue

        caida = pico - acumulado
        if caida > caida_maxima:
            caida_maxima, pico_en_la_caida = caida, pico

    # Una sequía todavía abierta al final del histórico cuenta: es justo la que
    # el operador estaría viviendo hoy.
    if operaciones:
        dias = (pd.Timestamp(operaciones[-1].fecha_salida) - pd.Timestamp(fecha_pico)).days
        if dias > sequia_maxima:
            sequia_maxima, inicio, fin = dias, fecha_pico, "(sigue abierta)"

    return caida_maxima, pico_en_la_caida, sequia_maxima, inicio, fin


def percentil(valores: Sequence[int], fraccion: float) -> Optional[int]:
    """Percentil de una lista pequeña, sin dependencias.

    Args:
        valores: Valores a ordenar.
        fraccion: Entre 0 y 1.

    Returns:
        El valor en ese percentil, o ``None`` si la lista está vacía.
    """
    if not valores:
        return None
    ordenados = sorted(valores)
    indice = min(len(ordenados) - 1, int(len(ordenados) * fraccion))
    return ordenados[indice]


def medir(
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]],
    params: ParametrosReplay,
) -> Tuple[List[Operacion], Dict[str, int]]:
    """Corre la configuración de producción sobre todos los símbolos.

    Args:
        datos: Velas y confluencias por símbolo.
        params: Parámetros del escenario (:func:`parametros_del_sobre`).

    Returns:
        Tupla ``(operaciones ordenadas por fecha de salida, racha máxima por
        símbolo)``.
    """
    todas: List[Operacion] = []
    por_simbolo: Dict[str, int] = {}

    for simbolo, (barras, confluencias) in datos.items():
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=CALENTAMIENTO,
        )
        todas.extend(resultado.operaciones)
        rachas = rachas_perdedoras(resultado.operaciones)
        por_simbolo[simbolo] = max(rachas) if rachas else 0
        print(
            f"  {simbolo:<6} {len(resultado.operaciones):>4} oper, "
            f"racha máx {por_simbolo[simbolo]:>2}"
        )

    # El orden cronológico es por fecha de SALIDA: una pérdida se siente cuando
    # se materializa, no cuando se abrió la posición.
    todas.sort(key=lambda o: (o.fecha_salida, o.simbolo))
    return todas, por_simbolo


def encabezado(etiqueta: str, params: ParametrosReplay) -> None:
    """Imprime el encabezado de un escenario, derivado de sus parámetros.

    Derivado y no escrito: una etiqueta a mano llegó a decir "R:B 1.5" con el
    ratio en 4.0 desde hacía semanas (M-32).

    Args:
        etiqueta: Nombre del escenario.
        params: Parámetros con que se midió.
    """
    print()
    print("=" * 72)
    print(f"SOBRE DE DOLOR — {etiqueta}")
    print(f"confluencia >= {params.confluencia_minima}, ratio {params.ratio_riesgo_beneficio}:1, "
          f"{llenado(params)}, margen {params.margen_entrada_pct:.2%}, cartera completa")
    print("=" * 72)


def llenado(params: ParametrosReplay) -> str:
    """Cómo se llenan las entradas, dicho desde los parámetros.

    Args:
        params: Parámetros con que se midió.

    Returns:
        La frase, para el encabezado y para la población del YAML.
    """
    return "con modelo de llenado" if params.modelo_de_llenado else "llenado regalado"


def poblacion(simbolos: int, params: ParametrosReplay) -> str:
    """De qué simulación salen las cifras, para ``poblacion_de_referencia``.

    "Evaluación diaria" y "sin tope" no salen de los parámetros porque este
    script no tiene otra forma de medir: ``medir`` evalúa cada vela y
    ``repetir_senales`` no conoce el tope de posiciones.

    Args:
        simbolos: Cuántos símbolos se midieron.
        params: Parámetros con que se midió.

    Returns:
        La frase que el reporte semanal cita junto al sobre.
    """
    return f"{simbolos} símbolos, evaluación diaria, sin tope de posiciones, {llenado(params)}"


def bloque_para_el_yaml(
    operaciones: List[Operacion], params: ParametrosReplay, simbolos: int
) -> Dict[str, Any]:
    """Las claves medidas de ``dolor_esperado``, listas para copiar.

    Las cifras y su procedencia salen juntas: el mensaje del sobre citó una
    procedencia escrita a mano que se quedó vieja al re-medir (M-67). El
    mínimo de operaciones para comparar no está: es una política, no se mide.

    Args:
        operaciones: Operaciones ordenadas cronológicamente, no vacía.
        params: Parámetros con que se midió.
        simbolos: Cuántos símbolos se midieron.

    Returns:
        Clave del YAML y su valor.
    """
    rachas = rachas_perdedoras(operaciones)
    ganadoras = sum(1 for o in operaciones if o.ganadora)
    _, _, sequia, _, _ = curva_y_sequia(operaciones)
    return {
        "win_rate_esperado": round(ganadoras / len(operaciones), 3),
        "racha_perdedora_p50": percentil(rachas, 0.50) or 0,
        "racha_perdedora_p95": percentil(rachas, 0.95) or 0,
        "racha_perdedora_maxima": max(rachas) if rachas else 0,
        "sequia_maxima_dias": sequia,
        "operaciones_de_referencia": len(operaciones),
        "poblacion_de_referencia": poblacion(simbolos, params),
    }


def reportar(
    operaciones: List[Operacion], por_simbolo: Dict[str, int], etiqueta: str,
    params: ParametrosReplay,
) -> None:
    """Imprime el sobre de dolor de un escenario.

    Args:
        operaciones: Operaciones ordenadas cronológicamente.
        por_simbolo: Racha máxima de cada símbolo.
        etiqueta: Nombre del escenario.
        params: Parámetros con que se midió, para el encabezado.
    """
    if not operaciones:
        print(f"\n{etiqueta}: sin operaciones.")
        return

    rachas = rachas_perdedoras(operaciones)
    perdedoras = sum(1 for o in operaciones if not o.ganadora)
    pnl = sum(o.pnl for o in operaciones)
    caida, pico, sequia, desde, hasta = curva_y_sequia(operaciones)

    encabezado(etiqueta, params)
    print(f"Operaciones:            {len(operaciones):>8,}")
    print(
        f"Perdedoras:             {perdedoras:>8,}  "
        f"({perdedoras / len(operaciones):.1%})"
    )
    print(f"P&L acumulado:         ${pnl:>+12,.0f}")
    print()
    print("RACHAS PERDEDORAS CONSECUTIVAS (nivel cartera)")
    print(f"  máxima:               {max(rachas) if rachas else 0:>8}")
    print(f"  p95:                  {percentil(rachas, 0.95) or 0:>8}")
    print(f"  p50:                  {percentil(rachas, 0.50) or 0:>8}")
    print(f"  rachas contadas:      {len(rachas):>8}")
    print()
    print("LA SEQUÍA: tiempo sin un máximo nuevo de equidad")
    print(f"  más larga:            {sequia:>8} días naturales")
    print(f"  desde / hasta:        {desde} -> {hasta}")
    print()
    print("CAÍDA MÁXIMA desde un máximo")
    print(f"  en dólares:          ${caida:>12,.0f}")
    if pico > 0:
        print(f"  sobre el pico:        {caida / pico:>8.1%}")
    print()
    peor = min(operaciones, key=lambda o: o.pnl)
    print(f"Peor operación:       ${peor.pnl:>+12,.0f}  ({peor.simbolo}, {peor.fecha_salida})")
    print()
    print("LAS TRES PEORES RACHAS, con fechas")
    for largo, desde, hasta, perdido in sorted(
        rachas_con_fechas(operaciones), key=lambda r: -r[0]
    )[:3]:
        dias = (pd.Timestamp(hasta) - pd.Timestamp(desde)).days
        print(
            f"  {largo:>3} pérdidas seguidas  {desde} -> {hasta}  "
            f"({dias:>4} días, ${perdido:>+11,.0f})"
        )
    print("  Una racha larga concentrada en pocos días es correlación: ocho")
    print("  posiciones largas en una caída general son UNA sola apuesta.")

    print()
    print("Racha máxima POR SÍMBOLO, para contraste:")
    peores = sorted(por_simbolo.items(), key=lambda par: -par[1])[:5]
    print("  " + ", ".join(f"{s} {n}" for s, n in peores))
    print("  La de cartera es la que se vive; esta se incluye solo para ver la")
    print("  diferencia entre sufrir siete pérdidas en tres años o en tres semanas.")
    print()
    print("PARA config/risk_config.yaml, bloque dolor_esperado (se copia entero):")
    for clave, valor in bloque_para_el_yaml(operaciones, params, len(por_simbolo)).items():
        print(f'  {clave}: "{valor}"' if isinstance(valor, str) else f"  {clave}: {valor}")
    print("=" * 72)


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    if len(argv) < 3:
        print(__doc__)
        return 1

    datos = cargar_datos(Path(argv[1]), Path(argv[2]))
    if not datos:
        print("No se cargó ningún símbolo.")
        return 1

    print(f"{len(datos)} símbolos cargados.\n")

    for etiqueta, (deslizamiento, margen) in ESCENARIOS.items():
        print(f"--- {etiqueta} ---")
        params = parametros_del_sobre(deslizamiento, margen)
        operaciones, por_simbolo = medir(datos, params)
        reportar(operaciones, por_simbolo, etiqueta, params)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
