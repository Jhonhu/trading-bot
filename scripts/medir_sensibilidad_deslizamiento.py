#!/usr/bin/env python
"""Mide cuánto depende el resultado del estudio del supuesto de deslizamiento.

El resultado del estudio descansa sobre un supuesto de coste: **0,6% de
deslizamiento** en el escenario diferido, que es el que vive esta cuenta. El informe semanal ya compara el deslizamiento REAL contra ese
supuesto, pero saber que el real lo excede no dice **cuánto importa**.

Esto lo contesta: corre la configuración de producción a varios niveles de
deslizamiento y enseña cómo se mueve el resultado.

## Para qué sirve el número

* Si el P&L apenas se mueve entre 60 y 120 puntos básicos, el supuesto no es
  crítico y el informe puede avisar sin alarmar.
* Si se desploma, entonces **toda la referencia del sistema depende de ejecutar
  bien**, y un deslizamiento real por encima del supuesto deja de ser un detalle
  para convertirse en el factor que decide si la estrategia vale.

Lo mismo con la tasa de acierto: el deslizamiento empuja el precio de entrada
hacia arriba, lo que aleja el target y acerca el stop. Si el acierto se hunde al
subir el coste, el margen es más fino de lo que parece.

## Lo que NO contesta

Cuál es el deslizamiento real. Eso sale de la bitácora y lo mide el informe
semanal con las entradas de verdad, que hoy son dos.

Uso:
    python scripts/medir_sensibilidad_deslizamiento.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.estudio import (
    CALENTAMIENTO,
    DESLIZAMIENTO_DIFERIDO,
    cargar_datos,
    parametros_de_produccion,
)
from src.backtest.replay import ParametrosReplay, repetir_senales
from src.backtest.walkforward import VentanaAnalizador

# El supuesto del estudio va en la lista para que su fila sirva de ancla. Sale
# de `estudio` y no se escribe: es el mismo número que el escenario diferido.
SUPUESTO_DEL_ESTUDIO_PB = round(DESLIZAMIENTO_DIFERIDO * 10_000)
NIVELES_PB = (5, 30, 60, 90, 120, 180, 250)


def parametros_del_nivel(deslizamiento_pb: int) -> ParametrosReplay:
    """La configuración de producción con cada entrada llenando en su límite.

    Los parámetros se piden a ``parametros_de_produccion`` y no se escriben
    aquí. Escritos a mano, este script siguió midiendo con el simulador
    anterior al 13/10 y cobrando en cada stop el deslizamiento de ENTRADA,
    cuando producción declara un supuesto de salida propio (M-40). El 80 pb del
    05/10 salió de ahí.

    El margen sube con el deslizamiento. El techo del presupuesto solo se
    sostiene mientras deslizamiento <= margen (la precondición de
    ``repetir_senales``), y por encima del margen esa orden en producción no
    habría llenado. Con margen = deslizamiento y sin modelo de llenado, cada
    entrada llena justo en su límite: el peor caso si el margen fuera ese. Con
    el modelo de llenado el deslizamiento no significa nada, porque el llenado
    sale de la vela.

    Args:
        deslizamiento_pb: Deslizamiento, y margen, en puntos básicos.

    Returns:
        Los parámetros del nivel.
    """
    fraccion = deslizamiento_pb / 10_000
    return parametros_de_produccion(deslizamiento=fraccion, margen_entrada=fraccion)


def linea_para_el_yaml(equilibrio_pb: int) -> str:
    """La línea de ``dolor_esperado`` que se copia a ``risk_config.yaml``.

    En fracción, como el resto de porcentajes de esa configuración: con "1.86"
    en vez de "0.0186" la prueba del tope no saltaría nunca.

    Args:
        equilibrio_pb: Punto de equilibrio en puntos básicos.

    Returns:
        La línea, sin sangría.
    """
    return f"deslizamiento_equilibrio_pct: {equilibrio_pb / 10_000:.4f}"


def correr(
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]],
    deslizamiento_pb: int,
) -> Tuple[int, int, float, float]:
    """Corre la configuración de producción a un nivel de deslizamiento.

    Args:
        datos: Velas y confluencias por símbolo.
        deslizamiento_pb: Deslizamiento en puntos básicos.

    Returns:
        Tupla ``(operaciones, ganadoras, pnl, riesgo asumido total)``.
    """
    params = parametros_del_nivel(deslizamiento_pb)

    operaciones = ganadoras = 0
    pnl = riesgo = 0.0

    for simbolo, (barras, confluencias) in datos.items():
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=CALENTAMIENTO,
        )
        operaciones += len(resultado.operaciones)
        ganadoras += sum(1 for o in resultado.operaciones if o.ganadora)
        pnl += resultado.pnl_total
        riesgo += sum(
            (o.precio_entrada - o.stop) * o.acciones for o in resultado.operaciones
        )

    return operaciones, ganadoras, pnl, riesgo


def buscar_equilibrio(
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]],
    bajo: int = 5,
    alto: int = 500,
) -> Optional[int]:
    """Busca por bisección el deslizamiento al que el resultado cruza cero.

    Es el número contra el que de verdad hay que comparar el deslizamiento real.
    Compararlo contra el SUPUESTO dice si el estudio fue optimista; compararlo
    contra el EQUILIBRIO dice si se gana dinero.

    Bisección y no interpolación lineal porque la relación no es lineal: al
    subir el deslizamiento sube también el número de operaciones —el precio de
    entrada más alto acerca el stop, las operaciones cierran antes y el símbolo
    queda libre para otra señal— así que la curva se dobla.

    Args:
        datos: Velas y confluencias por símbolo.
        bajo: Extremo inferior en puntos básicos, donde se espera ganancia.
        alto: Extremo superior, donde se espera pérdida.

    Returns:
        El deslizamiento de equilibrio en puntos básicos, o ``None`` si el
        resultado no cambia de signo en el intervalo.
    """
    if correr(datos, bajo)[2] <= 0 or correr(datos, alto)[2] >= 0:
        return None

    while alto - bajo > 1:
        medio = (bajo + alto) // 2
        if correr(datos, medio)[2] > 0:
            bajo = medio
        else:
            alto = medio

    return bajo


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

    # Derivado de los parámetros, no escrito (M-32).
    ancla_params = parametros_del_nivel(SUPUESTO_DEL_ESTUDIO_PB)
    print(f"{len(datos)} símbolos, configuración de producción "
          f"(confluencia >= {ancla_params.confluencia_minima}, "
          f"ratio {ancla_params.ratio_riesgo_beneficio}:1, deslizamiento de salida "
          f"{ancla_params.deslizamiento_salida_pct:.2%}); cada entrada llena en su "
          f"límite (margen = deslizamiento)\n")
    print(f"{'desliz.':>9} {'oper':>6} {'acierto':>8} {'P&L':>14} {'por riesgo':>11} "
          f"{'vs supuesto':>12}")

    ancla: Optional[float] = None
    filas: List[Tuple[int, float]] = []

    for pb in NIVELES_PB:
        operaciones, ganadoras, pnl, riesgo = correr(datos, pb)
        if operaciones == 0:
            print(f"{pb:>7}pb  sin operaciones")
            continue

        if pb == SUPUESTO_DEL_ESTUDIO_PB:
            ancla = pnl
        relativo = "" if ancla in (None, 0) else f"{pnl / ancla - 1:+.0%}"
        marca = "  <- el supuesto" if pb == SUPUESTO_DEL_ESTUDIO_PB else ""

        print(
            f"{pb:>7}pb {operaciones:>6} {ganadoras / operaciones:>7.1%} "
            f"{pnl:>14,.0f} {pnl / riesgo if riesgo else 0:>10.2f}R {relativo:>12}{marca}"
        )
        filas.append((pb, pnl))

    print()
    if ancla and len(filas) >= 2:
        # Cuánto cuesta cada punto básico de más, cerca del supuesto.
        cercanos = [f for f in filas if SUPUESTO_DEL_ESTUDIO_PB <= f[0] <= 120]
        if len(cercanos) >= 2:
            (pb0, pnl0), (pb1, pnl1) = cercanos[0], cercanos[-1]
            por_pb = (pnl1 - pnl0) / (pb1 - pb0)
            print(
                f"Entre {pb0} y {pb1} pb, cada punto básico de deslizamiento de más "
                f"cuesta ${-por_pb:,.0f}"
            )
            print(
                f"({-por_pb / ancla:.2%} del resultado del estudio por cada punto básico)"
            )
    # --- El punto de equilibrio, que es EL número --------------------------
    # Comparar el deslizamiento real contra el supuesto dice si el estudio fue
    # optimista. Compararlo contra el equilibrio dice si se gana dinero, que es
    # otra pregunta y la que importa.
    equilibrio = buscar_equilibrio(datos)
    if equilibrio is not None:
        margen = equilibrio - SUPUESTO_DEL_ESTUDIO_PB
        print(f"PUNTO DE EQUILIBRIO: {equilibrio} pb ({equilibrio / 100:.2f}%)")
        print(
            f"El supuesto son {SUPUESTO_DEL_ESTUDIO_PB} pb, así que el margen entero "
            f"son {margen} puntos básicos."
        )
        print(
            "Por encima de ese deslizamiento la estrategia pierde dinero, por buena "
            "que sea la señal."
        )
        print(f"PARA config/risk_config.yaml (dolor_esperado): {linea_para_el_yaml(equilibrio)}")
        print()

    print("Para leerlo: si el resultado apenas se mueve en ese tramo, el supuesto no")
    print("es crítico. Si se desploma, toda la referencia del sistema depende de")
    print("ejecutar bien, y el deslizamiento real deja de ser un detalle.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
