#!/usr/bin/env python
"""Validación walk-forward sobre muchos símbolos, con confluencia precalculada.

Qué añade sobre ``walkforward_confluencia.py``
----------------------------------------------
El estudio anterior se apoyaba en 2 símbolos y 3 años: 12-16 operaciones fuera
de muestra por celda, con pliegues que iban de -100.790 a +99.802 sobre 1-5
operaciones. Con esa muestra no se distingue una ventaja real de la suerte, y de
hecho un número convincente del primer barrido (+57.782) se deshizo al medirlo
bien.

Este script corre lo mismo sobre 24 símbolos y 10 años, y agrega los resultados
fuera de muestra de todos ellos. La confluencia viene precalculada por
``precalcular_confluencia.py``, que la computa con el prefijo completo, igual
que producción.

La lista de símbolos incluye rezagadas y laterales a propósito. Un estudio hecho
solo con ganadoras conocidas sale inflado por construcción.

AVISO SOBRE LA REJILLA, anotado el 07/10/2026
---------------------------------------------
ARREGLADO el 07/10/2026. ``rejilla()`` y ``_fijo()`` NO fijaban
``riesgo_por_operacion`` ni ``maximo_velas_en_posicion``, asi que heredaban los
defectos de ``ParametrosReplay``: **riesgo 0,02** y **tope de 60 velas**, cuando
produccion usa **0,005** desde el 27/09/2026 y **no tiene tope**. Ahora las dos
salen de ``src.backtest.estudio`` y solo barren umbral y ratio.

Lo delato un conteo: el YAML cita 2.148 operaciones con R:B 1.5 y 1.298 con R:B
4.0. Con el tope puesto, R:B 1.5 daba 2.144 -identico, porque con el target
cerca la operacion cierra antes de 60 velas- y R:B 4.0 daba 1.445, porque con
ratio 4:1 el p90 de sostenimiento son 122 dias y el tope mordia en casi todas.
Solo divergia el 4.0, y esa asimetria es la firma del tope.

Es el mismo defecto que hizo falsa la primera version de
``medir_dolor_esperado.py``, y de este script sale el **+4.490.705** que
``config/risk_config.yaml`` cita tres veces y ``CLAUDE.md`` dos.

Que implica y que no:

* **El dolar no es comparable** con el +846.558 del sobre de dolor. El riesgo
  cuadruplicado escala el P&L unas cuatro veces, y el tope de 60 velas corta por
  tiempo a los ganadores -con ratio 4:1 el p90 de sostenimiento es de 122 dias-.
* **La ELECCION del ratio probablemente aguanta.** El riesgo solo escala el
  tamano, asi que no cambia el orden entre ratios; y el tope de 60 velas
  penaliza mas al 4,0 que a los ratios cortos, de modo que el 4,0 gano **con un
  lastre**, no con una ventaja.

No se ha corregido la rejilla a proposito: hacerlo cambiaria el numero citado, y
eso es una decision del usuario, no un arreglo silencioso.

Uso:
    python scripts/walkforward_multi.py <dir-velas> <dir-confluencia>
    python scripts/walkforward_multi.py <dir-velas> <dir-confluencia> --solo-produccion

``--solo-produccion`` corre solo los símbolos con ``enabled: true`` en
``config/symbols_config.yaml`` (8 desde el 05/10/2026). Las cifras citadas en
``CLAUDE.md`` salen de los 24 con datos, así que **no son comparables** con una
corrida filtrada.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import FrozenSet, List, Optional, Tuple


# El script se invoca desde `scripts/`, así que la raíz del proyecto no está en
# sys.path y el import de `src` falla con ModuleNotFoundError. Pasó en el droplet
# el 05/10/2026: estos scripts estaban documentados como ejecutables y no lo
# eran. La alternativa —exigir PYTHONPATH en cada invocación— convierte un
# defecto del script en un paso que el usuario tiene que recordar.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.estudio import (  # noqa: E402
    CADENCIA_REAL,
    DESLIZAMIENTO_DIFERIDO,
    cargar_datos,
    parametros_de_produccion,
    simbolos_de_produccion,
)
from src.backtest.replay import ParametrosReplay
from src.backtest.walkforward import validar_walkforward

VELAS_ENTRENO = 504  # dos años de bolsa
VELAS_PRUEBA = 126  # medio año
MINIMO_OPERACIONES = 5

RATIOS = (1.5, 2.5, 4.0, 6.0)
UMBRALES = (3, 4)
COMISION_POR_ACCION = 0.005

ESCENARIOS = {
    "limpio (5 pb)": 0.0005,
    "diferido (60 pb)": 0.006,
}


# `cargar()` vivia aqui, identica a `estudio.cargar_datos`. Era otra copia de
# algo que gobierna —que simbolos entran en el estudio— y se borro el 13/10/2026
# al anadir el filtro de universo: mantener dos cargadores habria dejado el
# filtro en uno solo.


def rejilla(
    deslizamiento: float, cadencia: Optional[FrozenSet[int]] = None
) -> List[ParametrosReplay]:
    """Construye la rejilla de candidatos para un nivel de coste.

    Solo barre el umbral y el ratio; **todo lo demas se queda en produccion**.
    Antes construia ParametrosReplay a mano y heredaba sus defectos: riesgo
    0,02 en vez de 0,005 y un tope de 60 velas cuando produccion no tiene
    ninguno. El comentario de ``risk_config.yaml`` que cita esta tabla dice
    "sin tope de plazo", asi que el codigo se habia separado de su propia
    medicion.

    Args:
        deslizamiento: Coste de ejecucion del escenario.

    Returns:
        La lista de candidatos.
    """
    return [
        parametros_de_produccion(
            deslizamiento=deslizamiento,
            confluencia_minima=umbral,
            ratio_riesgo_beneficio=ratio,
            dias_de_evaluacion=cadencia,
        )
        for umbral in UMBRALES
        for ratio in RATIOS
    ]


def produccion(
    deslizamiento: float, cadencia: Optional[FrozenSet[int]] = None
) -> ParametrosReplay:
    """Devuelve la configuración que hoy está en producción.

    Sale de :mod:`src.backtest.estudio`, que es el único sitio donde viven esas
    constantes y está atado a ``config/risk_config.yaml`` por
    ``tests/test_estudio.py``. Antes se construía aquí a mano con ratio **1,5**
    —el valor anterior al cambio a 4,0— y la salida llevaba semanas imprimiendo
    "producción" sobre una configuración que ya no lo era.

    Args:
        deslizamiento: Deslizamiento del escenario.

    Returns:
        Los parámetros de producción.
    """
    return parametros_de_produccion(
        deslizamiento=deslizamiento, dias_de_evaluacion=cadencia
    )


def etiqueta_de(params: ParametrosReplay) -> str:
    """Describe unos parámetros para la salida, a partir de los parámetros.

    La etiqueta se DERIVA, no se escribe. La anterior estaba a mano
    ("producción 3/5 R:B 1.5") y no cambió cuando sí cambió lo que describía:
    exactamente la deriva entre lo que se muestra y lo que gobierna.

    Args:
        params: Los parámetros a describir.

    Returns:
        Una etiqueta corta.
    """
    return (
        f"{params.confluencia_minima}/5 R:B {params.ratio_riesgo_beneficio} "
        f"riesgo {params.riesgo_por_operacion:.3%}"
    )


def _fijo(
    umbral: int,
    ratio: float,
    deslizamiento: float,
    cadencia: Optional[FrozenSet[int]] = None,
) -> ParametrosReplay:
    """Parametros fijos, para medir sin ninguna seleccion.

    Misma correccion que :func:`rejilla`: barre umbral y ratio y deja el resto
    en produccion.

    Args:
        umbral: Confluencia minima a medir.
        ratio: Ratio riesgo/beneficio a medir.
        deslizamiento: Coste de ejecucion del escenario.

    Returns:
        Los parametros.
    """
    return parametros_de_produccion(
        deslizamiento=deslizamiento,
        confluencia_minima=umbral,
        ratio_riesgo_beneficio=ratio,
        dias_de_evaluacion=cadencia,
    )


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    if len(argv) < 3:
        print(__doc__)
        return 2

    # El filtro NO es el defecto. Las cifras publicadas se midieron sobre los 24
    # simbolos con datos, y correr 8 por omision haria que una tabla nueva
    # pareciera comparable con una vieja cuando no lo es.
    solo_produccion = "--solo-produccion" in argv
    universo = simbolos_de_produccion() if solo_produccion else None

    # Misma resolucion que el flag de arriba y por la misma razon: la cadencia
    # fiel modela 1 de los 2 ciclos de produccion, pero las cifras publicadas se
    # midieron evaluando los cinco dias.
    cadencia = CADENCIA_REAL if "--cadencia-real" in argv else None

    datos = cargar_datos(Path(argv[1]), Path(argv[2]), simbolos=universo)
    if not datos:
        print("ERROR: no hay símbolos con velas y confluencia")
        return 1

    print()
    print("VALIDACIÓN WALK-FORWARD MULTI-SÍMBOLO")
    if solo_produccion:
        print("  UNIVERSO DE PRODUCCIÓN (--solo-produccion): NO comparable con")
        print("  las cifras publicadas, que salen de los 24 símbolos con datos.")
    # EL AVISO SE DERIVA DE LOS PARAMETROS QUE DE VERDAD SE VAN A USAR, no del
    # flag. El 21/10/2026 el flag se parseaba, el aviso se imprimia y las cuatro
    # llamadas de abajo NO pasaban la cadencia, asi que una corrida SIN filtrar
    # quedo etiquetada como filtrada: +1.969.816 identico a la corrida anterior,
    # con el encabezado diciendo "señales solo en [4]". Una etiqueta que miente
    # es peor que no tenerla, porque la tabla se habria leido como "la cadencia
    # real no cambia nada".
    #
    # Es la misma resolucion que `etiqueta_de`: la etiqueta se DERIVA, no se
    # escribe. Si alguna llamada deja de propagar la cadencia, este aviso
    # desaparece en vez de mentir.
    cadencia_efectiva = produccion(DESLIZAMIENTO_DIFERIDO, cadencia).dias_de_evaluacion
    if cadencia_efectiva is not None:
        print(f"  CADENCIA REAL (--cadencia-real): señales solo en {sorted(cadencia_efectiva)}")
        print("  (0=lunes). Modela 1 de los 2 ciclos: una señal de viernes entra")
        print("  el lunes, que es el ciclo pre-market. El de los viernes entra el")
        print("  MISMO día y el simulador no puede expresarlo.")
        print("  NO comparable con las cifras publicadas, y MÁS RUIDOSA: con 1/5")
        print("  de los días de evaluación, una diferencia pequeña no dice nada.")
    print(f"  símbolos: {len(datos)} | {', '.join(sorted(datos))}")
    print(f"  entreno: {VELAS_ENTRENO} velas | prueba: {VELAS_PRUEBA} velas")
    print(f"  rejilla: umbrales {UMBRALES} x ratios {RATIOS}")

    for nombre, deslizamiento in ESCENARIOS.items():
        print()
        print("=" * 78)
        print(f"  ESCENARIO {nombre}")
        print("=" * 78)

        # --- 1. Selección walk-forward, la prueba limpia -----------------------
        total_optimizado = 0.0
        total_referencia = 0.0
        operaciones_optimizado = 0
        ganadoras_optimizado = 0
        sin_eleccion = 0
        pliegues_totales = 0
        por_simbolo: List[Tuple[str, float, float, int]] = []

        for simbolo, (barras, confluencias) in sorted(datos.items()):
            validacion = validar_walkforward(
                simbolo=simbolo,
                barras=barras,
                confluencias=confluencias,
                candidatos=rejilla(deslizamiento, cadencia),
                velas_entreno=VELAS_ENTRENO,
                velas_prueba=VELAS_PRUEBA,
                minimo_operaciones=MINIMO_OPERACIONES,
                referencia=produccion(deslizamiento, cadencia),
            )
            operaciones = validacion.operaciones_fuera_de_muestra
            referencia = validacion.pnl_referencia or 0.0

            total_optimizado += validacion.pnl_fuera_de_muestra
            total_referencia += referencia
            operaciones_optimizado += len(operaciones)
            ganadoras_optimizado += sum(1 for o in operaciones if o.ganadora)
            sin_eleccion += validacion.pliegues_sin_eleccion
            pliegues_totales += len(validacion.pliegues)
            por_simbolo.append(
                (simbolo, validacion.pnl_fuera_de_muestra, referencia, len(operaciones))
            )

        print()
        print(f"  {'símbolo':<8} {'optimizado':>13} {'producción':>13} {'oper':>5}")
        for simbolo, optimizado, referencia, operaciones in por_simbolo:
            print(f"  {simbolo:<8} {optimizado:>+13,.0f} {referencia:>+13,.0f} {operaciones:>5}")

        acierto = (
            ganadoras_optimizado / operaciones_optimizado * 100
            if operaciones_optimizado
            else None
        )
        print()
        print(f"  TOTAL optimizado por pliegue: {total_optimizado:>+14,.0f}  "
              f"({operaciones_optimizado} oper, "
              f"acierto {f'{acierto:.1f}%' if acierto is not None else 'n/d'})")
        referencia_params = produccion(deslizamiento, cadencia)
        print(f"  TOTAL produccion {etiqueta_de(referencia_params)}: "
              f"{total_referencia:>+14,.0f}")
        print(f"  diferencia:                   {total_optimizado - total_referencia:>+14,.0f}")
        print(f"  pliegues sin nada elegible: {sin_eleccion} de {pliegues_totales}")

        # --- 2. Parámetros fijos, sin selección alguna -------------------------
        # Sin selección no hay sesgo de selección: es la comparación más limpia
        # entre configuraciones, aunque no diga cómo elegir una sin ver el futuro.
        print()
        print(f"  {'fijo':<14} {'P&L fuera de muestra':>22} {'oper':>6} {'acierto':>8}")
        for umbral in UMBRALES:
            for ratio in RATIOS:
                total = 0.0
                operaciones = 0
                ganadoras = 0
                for simbolo, (barras, confluencias) in sorted(datos.items()):
                    params = _fijo(umbral, ratio, deslizamiento, cadencia)
                    validacion = validar_walkforward(
                        simbolo=simbolo,
                        barras=barras,
                        confluencias=confluencias,
                        candidatos=[params],
                        velas_entreno=VELAS_ENTRENO,
                        velas_prueba=VELAS_PRUEBA,
                        minimo_operaciones=MINIMO_OPERACIONES,
                        referencia=params,
                    )
                    for resultado in validacion.pliegues:
                        if resultado.resultado_referencia is None:
                            continue
                        total += resultado.resultado_referencia.pnl_total
                        operaciones += len(resultado.resultado_referencia.operaciones)
                        ganadoras += resultado.resultado_referencia.ganadoras
                tasa = ganadoras / operaciones * 100 if operaciones else 0.0
                print(f"  {f'{umbral}/5 R:B {ratio}':<14} {total:>+22,.0f} "
                      f"{operaciones:>6} {tasa:>7.1f}%")

    print()
    print("La capa de Claude no está simulada. Esto valida el filtro mecánico.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
