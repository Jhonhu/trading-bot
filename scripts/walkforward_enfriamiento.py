#!/usr/bin/env python3
"""Mide el enfriamiento tras stop contra la racha que ningun filtro de fecha toco.

## Por que esta regla y no otra

Medido el 06/10/2026, y es una refutacion, no una hipotesis:

* El filtro de regimen corta 2022 (64 -> 25) y el COVID (39 -> 23).
* En febrero de 2018 **SPY estuvo por debajo de su media de 50 el 63% del
  tramo** -30 sesiones alcistas de 81- o sea que el filtro estuvo apagado la
  mayor parte del tiempo. Y la racha se quedo en **63**, identica, solo estirada
  cinco dias mas (2018-02-02 -> 2018-06-05 en vez de 2018-05-31).

Mismo numero de perdidas, otras fechas. Un porton por fecha no quita entradas,
las **desplaza**: como no se apila, bloquear una senal no gasta la capacidad del
simbolo y el sistema entra el primer dia que el porton se abre. Con el regimen
parpadeando dentro de un tramo lateral, se abre constantemente.

La anatomia lo cuantifica: 58 de las 63 operaciones se abrieron DENTRO de la
ventana, y el sistema entro 49 veces durante los cuatro meses en que no dejo de
perder. 20 en febrero, 10 en marzo, 13 en abril, 6 en mayo.

El enfriamiento ataca eso donde nace y **no depende de que ninguna senal de
mercado acierte**: un simbolo que acaba de tocar stop queda fuera N sesiones.

## La barra, puesta de antemano

La misma: si feb-2018 no baja de 63, no sirve. Y a diferencia del regimen, aqui
el mecanismo predice que SI deberia bajar -las 49 reentradas son justo lo que
bloquea-, asi que esta medicion es una prueba real de la explicacion, no solo de
la regla. Si tampoco baja, mi diagnostico del desplazamiento era falso.

## Lo que este script NO mide

* **La capa de Claude.** Valida el camino mecanico, igual que el resto.
* **Salidas.** El enfriamiento gobierna ENTRADAS. Lo ya abierto sigue su stop.
* **El coste de no estar dentro.** Un enfriamiento tambien bloquea la reentrada
  que habria sido ganadora. Eso sale en el P&L, no aparte.

Uso:
    python scripts/walkforward_enfriamiento.py <dir-velas> <dir-confluencia>
    python scripts/walkforward_enfriamiento.py <dir-velas> <dir-confluencia> \\
        --indice <dir-indice>
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

# El script se invoca desde `scripts/`, asi que la raiz del proyecto no esta en
# sys.path y el import de `src` falla con ModuleNotFoundError.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analysis.regimen import fechas_permitidas  # noqa: E402
from src.backtest.estudio import (  # noqa: E402
    caida_maxima_pct,
    cargar_datos,
    correr_cartera,
    parametros_de_produccion,
    simbolos_de_produccion,
)
from src.backtest.rachas import racha_que_empieza_en, rachas_con_fechas  # noqa: E402
from src.backtest.soportabilidad import (  # noqa: E402
    cabecera as cabecera_barra,
    comparar as comparar_soportabilidad,
    fila as fila_barra,
    medir as medir_soportabilidad,
)
from src.backtest.tolerancia import (  # noqa: E402
    REPETICIONES as REPETICIONES_TOLERANCIA,
    SEMILLA as SEMILLA_TOLERANCIA,
    bandas_por_azar,
    describir as describir_bandas,
)
from src.backtest.replay import Operacion  # noqa: E402

# Plazos candidatos, en sesiones. Pocos y redondos a proposito: una rejilla fina
# sobre un solo parametro es una invitacion a elegir el pico del ruido. Cubren
# una semana, dos, un mes y dos meses de bolsa.
PLAZOS = (5, 10, 21, 42)

# La ventana de regimen que mejor corto 2022 al menor coste, para la seccion
# combinada. No se elige aqui: viene medida de walkforward_regimen.py.
VENTANA_REGIMEN = 50

# Las tres crisis que fijan la barra. Una racha es de la crisis si EMPIEZA
# dentro; el criterio esta en src/backtest/rachas.py con su porque.
# Las ventanas son GENEROSAS por el borde de entrada, y no por comodidad: el
# criterio de atribucion es "la racha EMPIEZA dentro", asi que un dia de
# calendario decide. Medido el 07/10/2026: con la ventana del COVID empezando el
# 2020-02-01, los plazos 16 a 19 informaban rachas de 3 a 5 operaciones cuando la
# suya de verdad era de 28 a 30, porque arrancaba el 2020-01-31. Un dia antes.
#
# Casi se cito un "el COVID baja de 39 a 3" que era falso. Lo delato la tabla de
# rachas con fechas de la seccion 3, que existe exactamente para eso.
#
# El remedio no es cambiar el criterio -el solape atribuia a feb-2018 rachas que
# solo la rozaban- sino dar margen al borde: dos semanas antes del inicio
# nominal de cada episodio.
CRISIS = {
    "feb-2018": ("2018-01-01", "2018-04-30"),
    "COVID": ("2020-01-15", "2020-06-30"),
    "2022": ("2021-12-15", "2022-12-31"),
}


def metricas(
    etiqueta: str, operaciones: List[Operacion], bloqueadas: Optional[int]
) -> Dict[str, object]:
    """Calcula e imprime una fila de la tabla.

    Args:
        etiqueta: Nombre de la configuración.
        operaciones: Cartera en orden cronológico.
        bloqueadas: Señales que la regla impidió, o ``None`` si no aplica.

    Returns:
        Las métricas de la fila, para poder compararlas después.
    """
    rachas = rachas_con_fechas(operaciones)
    peor = max((longitud for longitud, _, _, _ in rachas), default=0)
    ganadoras = sum(1 for operacion in operaciones if operacion.ganadora)
    pnl = sum(operacion.pnl for operacion in operaciones)
    acierto = ganadoras / len(operaciones) * 100 if operaciones else 0.0

    fila: Dict[str, object] = {
        "etiqueta": etiqueta,
        "operaciones": len(operaciones),
        "pnl": pnl,
        "acierto": acierto,
        "racha": peor,
        "caida": caida_maxima_pct(operaciones),
    }
    for nombre, (desde, hasta) in CRISIS.items():
        fila[nombre] = racha_que_empieza_en(rachas, desde, hasta)[0]

    print(
        f"  {etiqueta:<22} {len(operaciones):>5} "
        f"{('n/d' if bloqueadas is None else f'{bloqueadas:,}'):>8} "
        f"{pnl:>+14,.0f} {acierto:>7.1f}% {peor:>7} "
        f"{float(fila['caida']) * 100:>7.1f}% "
        f"{fila['feb-2018']:>9} {fila['COVID']:>6} {fila['2022']:>5}"
    )
    return fila


def cabecera() -> None:
    """Imprime la cabecera de la tabla de métricas."""
    print(f"  {'config':<22} {'oper':>5} {'bloq':>8} {'P&L':>14} "
          f"{'acierto':>8} {'racha':>7} {'caida':>8} "
          f"{'feb-2018':>9} {'COVID':>6} {'2022':>5}")


def diferencias(referencia: Dict[str, object], filas: Sequence[Dict[str, object]]) -> None:
    """Imprime las diferencias de cada fila contra la referencia.

    Args:
        referencia: La fila de 'sin regla'.
        filas: Las filas a comparar.
    """
    print()
    print("  Diferencias contra 'sin regla':")
    print()
    print(f"  {'config':<22} {'d P&L':>14} {'d racha':>9} {'d caida':>9} "
          f"{'d feb-18':>9} {'d COVID':>8} {'d 2022':>7}")
    for fila in filas:
        print(
            f"  {str(fila['etiqueta']):<22} "
            f"{float(fila['pnl']) - float(referencia['pnl']):>+14,.0f} "
            f"{int(fila['racha']) - int(referencia['racha']):>+9} "
            f"{(float(fila['caida']) - float(referencia['caida'])) * 100:>+8.1f}% "
            f"{int(fila['feb-2018']) - int(referencia['feb-2018']):>+9} "
            f"{int(fila['COVID']) - int(referencia['COVID']):>+8} "
            f"{int(fila['2022']) - int(referencia['2022']):>+7}"
        )


def rachas_largas(etiqueta: str, operaciones: Sequence[Operacion]) -> None:
    """Imprime las rachas más largas con sus fechas, para poder nombrarlas.

    Args:
        etiqueta: Nombre de la configuración.
        operaciones: Cartera en orden cronológico.
    """
    print()
    print(f"  rachas mas largas de '{etiqueta}':")
    print(f"    {'largo':>6} {'inicio':>12} {'fin':>12} {'dias':>6} {'pnl':>14}")
    for longitud, inicio, fin, pnl in sorted(
        rachas_con_fechas(operaciones), key=lambda r: -r[0]
    )[:6]:
        dias = (pd.Timestamp(fin) - pd.Timestamp(inicio)).days
        print(f"    {longitud:>6} {inicio:>12} {fin:>12} {dias:>6} {pnl:>+14,.0f}")


def main(argv: Sequence[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    sys.stdout.reconfigure(line_buffering=True)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dir_velas", type=Path)
    parser.add_argument("dir_confluencia", type=Path)
    parser.add_argument(
        "--plazos",
        default=None,
        help=(
            "Plazos en sesiones, separados por comas. Por omision la rejilla "
            "gruesa 5,10,21,42. Una rejilla FINA alrededor de un plazo que paso "
            "contesta si es una meseta o un pico: un parametro que funciona en "
            "10 y falla en 9 y en 11 no tiene mecanismo, tiene suerte."
        ),
    )
    parser.add_argument(
        "--semilla",
        type=int,
        default=None,
        help=(
            "Semilla de la banda de tolerancia. Por omision la fija del modulo. "
            "Cambiarla comprueba la banda, no la estrategia: los percentiles se "
            "estiman con 500 repeticiones y tienen error de muestreo, asi que "
            "los BORDES de una meseta pueden moverse. Si se mueven, la meseta "
            "es mas blanda de lo que parece."
        ),
    )
    parser.add_argument(
        "--indice",
        type=Path,
        default=None,
        help="Directorio con SPY.csv, para la seccion combinada con el regimen.",
    )
    parser.add_argument(
        "--solo-produccion",
        action="store_true",
        help=(
            "Corre solo los simbolos con enabled: true en symbols_config.yaml. "
            "NO comparable con las cifras publicadas, que salen de los 24."
        ),
    )
    args = parser.parse_args(list(argv))
    semilla_banda = (
        args.semilla if args.semilla is not None else SEMILLA_TOLERANCIA
    )

    if args.plazos:
        try:
            plazos = tuple(int(parte) for parte in args.plazos.split(","))
        except ValueError:
            print(f"ERROR: --plazos no es una lista de enteros: {args.plazos}")
            return 2
        if any(plazo <= 0 for plazo in plazos):
            print("ERROR: los plazos tienen que ser positivos")
            return 2
    else:
        plazos = PLAZOS

    universo = simbolos_de_produccion() if args.solo_produccion else None
    if universo is not None:
        print()
        print("UNIVERSO DE PRODUCCIÓN (--solo-produccion). Las cifras NO son")
        print("comparables con las publicadas: esas salen de los 24 con datos.")
    datos = cargar_datos(
        args.dir_velas, args.dir_confluencia, simbolos=universo
    )
    if not datos:
        print("ERROR: no hay simbolos con velas y confluencia")
        return 1

    print()
    print("=" * 104)
    print("  ENFRIAMIENTO TRAS STOP - un simbolo que toca stop queda fuera N sesiones")
    print("=" * 104)
    print(f"  simbolos: {len(datos)} | {', '.join(sorted(datos))}")
    print("  escenario: diferido (60 pb), confluencia >= 3, ratio 4.0:1, "
          "riesgo 0.500%, sin tope de plazo")
    print(f"  plazos candidatos: {plazos} sesiones")

    print()
    print("  1. EL ENFRIAMIENTO SOLO")
    print()
    print("  La barra son las tres ultimas columnas. A diferencia del regimen,")
    print("  aqui el mecanismo predice que feb-2018 SI deberia bajar: las 49")
    print("  reentradas de esos cuatro meses son justo lo que bloquea. Si no")
    print("  baja, el diagnostico del desplazamiento era falso.")
    print()
    cabecera()

    carteras: List[Tuple[str, List[Operacion]]] = []

    operaciones, _ = correr_cartera(datos, parametros_de_produccion())
    referencia = metricas("sin regla", operaciones, 0)
    carteras.append(("sin regla", operaciones))

    filas: List[Dict[str, object]] = []
    for plazo in plazos:
        operaciones, omitidas = correr_cartera(
            datos, parametros_de_produccion(enfriamiento_tras_stop=plazo)
        )
        etiqueta = f"enfriamiento {plazo}"
        filas.append(metricas(etiqueta, operaciones, omitidas["enfriamiento"]))
        carteras.append((etiqueta, operaciones))

    diferencias(referencia, filas)

    # --- 2. Combinado con el regimen, si hay indice -------------------------
    if args.indice is not None:
        ruta = args.indice / "SPY.csv"
        if not ruta.exists():
            print()
            print(f"  AVISO: no existe {ruta}, se omite la seccion combinada.")
        else:
            indice = pd.read_csv(ruta)
            permitidas = fechas_permitidas(indice, VENTANA_REGIMEN)

            print()
            print(f"  2. REGIMEN (media {VENTANA_REGIMEN}) + ENFRIAMIENTO")
            print()
            print("  El regimen corta 2022 y el COVID; el enfriamiento ataca el")
            print("  desplazamiento. Si son independientes, juntos deberian")
            print("  bajar las tres. Si no suman, comparten mecanismo.")
            print()
            cabecera()

            solo_regimen, omitidas = correr_cartera(
                datos, parametros_de_produccion(fechas_permitidas=permitidas)
            )
            metricas(f"solo media {VENTANA_REGIMEN}", solo_regimen, omitidas["regimen"])

            combinadas: List[Dict[str, object]] = []
            for plazo in plazos:
                operaciones, omitidas = correr_cartera(
                    datos,
                    parametros_de_produccion(
                        fechas_permitidas=permitidas, enfriamiento_tras_stop=plazo
                    ),
                )
                etiqueta = f"media {VENTANA_REGIMEN} + enfr {plazo}"
                combinadas.append(
                    metricas(etiqueta, operaciones, omitidas["enfriamiento"])
                )
                carteras.append((etiqueta, operaciones))

            diferencias(referencia, combinadas)

    # --- 3. Las rachas con fechas, para poder nombrarlas --------------------
    print()
    print("  3. LAS RACHAS LARGAS CON SUS FECHAS")
    print()
    print("  Atribuir una racha a una crisis es una decision de medicion, no un")
    print("  hecho. Con las fechas delante se comprueba leyendola.")
    for etiqueta, operaciones in carteras:
        rachas_largas(etiqueta, operaciones)

    # --- BARRA DE ACEPTACION: las cuatro medidas, y ninguna decide sola ----
    print()
    print("=" * 104)
    print("  BARRA DE ACEPTACION")
    print("=" * 104)
    print("  Cinco medidas de dolor. PASA si alguna mejora y ninguna empeora.")
    print("  INDISTINGUIBLE es que las cinco diferencias caben en la banda del")
    print("  azar: no es un fracaso, es que no hay nada que afirmar.")
    print("  Si mejora unas y empeora otras es un INTERCAMBIO, y un")
    print("  intercambio lo decides tu, no el script.")
    print()
    print("  Por que cinco: la barra original era el conteo de racha, y un")
    print("  filtro de entrada reduce las operaciones, asi que una racha de")
    print("  longitud fija es una fraccion mayor de una actividad menor.")
    print("  'media 50 + enfr 42' bajo la racha de 64 a 58 y parecia mejor:")
    print("  con 826 operaciones en vez de 1.348 paso del 4,75% al 7,02%.")
    print()
    print("  caida = % de equidad | $ racha = dolares de la peor racha")
    print("  dias = duracion de la peor racha | seca = sequia mas larga")
    print("  r/op = racha maxima / operaciones")
    print()
    print("  La TOLERANCIA no es un numero elegido: se mide. El nulo es")
    print("  'operar menos, al azar' -quitarle a la referencia el mismo NUMERO")
    print("  de operaciones, pero elegidas al azar- y una diferencia dentro de")
    print("  esa banda cuenta como igual. Si una candidata no bate a operar")
    print("  menos al azar, su mejora era el recuento y no la regla.")
    print()
    print(f"  banda del azar ({REPETICIONES_TOLERANCIA} repeticiones, semilla "
          f"{semilla_banda}),")
    print("  calculada al tamano de cada candidata:")
    print()

    base_operaciones = carteras[0][1]
    base = medir_soportabilidad(base_operaciones)

    # La banda depende solo del NUMERO de operaciones, asi que se calcula una vez
    # por tamano distinto. Con 17 configuraciones eso ahorra la mayor parte del
    # coste, que es el calculo mas caro del estudio.
    bandas_por_tamano: Dict[int, object] = {}
    for _, operaciones in carteras[1:]:
        if len(operaciones) not in bandas_por_tamano:
            bandas_por_tamano[len(operaciones)] = bandas_por_azar(
                base_operaciones,
                len(operaciones),
                semilla=semilla_banda,
            )

    # Se imprime la banda de la candidata mas grande y la de la mas pequena: son
    # los dos extremos, y con ellas se puede juzgar cualquier fila intermedia.
    if bandas_por_tamano:
        for tamano in (max(bandas_por_tamano), min(bandas_por_tamano)):
            print(f"    --- al tamano de {tamano} operaciones ---")
            for linea in describir_bandas(bandas_por_tamano[tamano], base):
                print(linea)
            print()

    print(cabecera_barra())
    print(fila_barra(carteras[0][0], base, None))
    for etiqueta, operaciones in carteras[1:]:
        medidas = medir_soportabilidad(operaciones)
        veredicto, mejoras, empeoramientos = comparar_soportabilidad(
            base, medidas, bandas_por_tamano[len(operaciones)]
        )
        print(fila_barra(etiqueta, medidas, veredicto))
        if mejoras:
            print(f"      {'mejora:':<10} {', '.join(mejoras)}")
        if empeoramientos:
            print(f"      {'empeora:':<10} {', '.join(empeoramientos)}")

    print()
    print("=" * 104)
    print("  COMO LEER ESTO")
    print("=" * 104)
    print("  * El veredicto de la BARRA manda, no las columnas de crisis. Las")
    print("    rachas por crisis dicen DONDE actuo la regla; la barra dice si")
    print("    lo que hizo fue comprar soportabilidad o solo moverla de sitio.")
    print("  * INDISTINGUIBLE tampoco es un no: ninguna de las cinco salio de")
    print("    la banda del azar. Con bandas anchas -y se ensanchan cuando hay")
    print("    menos operaciones- es el resultado mas comun.")
    print("  * INTERCAMBIO no es un no: es que mejora unas medidas y empeora")
    print("    otras, y eso no lo puede resolver un script. Mira que empeora.")
    print("  * PASA sobre el historico completo NO es evidencia suficiente para")
    print("    adoptar. La superficie de este parametro es ruidosa -con el")
    print("    enfriamiento la racha salio 75, 61, 71, 52 para 5, 10, 21 y 42,")
    print("    sin relacion monotona- asi que elegir la mejor celda de una")
    print("    tabla es sobreajuste con otro nombre. Hace falta validar fuera")
    print("    de muestra el parametro que sobreviva.")
    print("  * 'bloq' cerca de 0 significa que la regla casi no actuo, y")
    print("    entonces cualquier mejora es ruido.")
    print("  * La capa de Claude no esta simulada.")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
