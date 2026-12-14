#!/usr/bin/env python3
"""Desarma una racha perdedora para ver si un filtro de ENTRADA podria evitarla.

## La pregunta, y por que se hace antes de construir nada

El filtro de regimen corta 2022 (64 -> 25) y el COVID (39 -> 23), y no toca
febrero de 2018 (63 -> 63) ni con la media mas rapida de las cinco. Como
feb-2018 es quien fija la racha maxima de cartera, la tentacion inmediata es
construir un cortacircuitos de caida rapida que si la detecte.

Pero hay una posibilidad que lo volveria inutil antes de escribirlo: **si la
mayoria de esas 63 operaciones se ABRIERON antes del desplome, ningun filtro de
entrada puede evitarlas.** Un filtro de entrada solo puede impedir reentradas.
Lo que ya esta abierto sigue su stop, y el stop se paga igual.

Este script contesta eso con numeros en vez de con intuicion. Reparte las
operaciones de la racha en dos cubos:

* **Inevitables por entrada:** abiertas antes del inicio de la ventana. Solo una
  regla de SALIDA podria haber hecho algo con ellas.
* **Potencialmente evitables:** abiertas dentro de la ventana. Son el techo
  absoluto de lo que cualquier filtro de entrada puede comprar, y "techo" es
  generoso: supone un filtro perfecto que las bloquee todas y no bloquee
  ninguna ganadora.

Si el primer cubo domina, la respuesta a feb-2018 no es un filtro de entrada y
construirlo seria trabajo medido de antemano como inutil.

## Lo que NO contesta

Cuanto costaria la regla de salida alternativa. Cerrar al cambiar el regimen es
otra estrategia: tiene su propio deslizamiento, y en una caida rapida las
salidas forzadas se ejecutan en el peor momento posible. Eso se mide aparte.

Uso:
    python scripts/anatomia_de_racha.py <dir-velas> <dir-confluencia>
    python scripts/anatomia_de_racha.py <dir-velas> <dir-confluencia> \\
        --desde 2022-01-01 --hasta 2022-12-31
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

from src.backtest.rachas import rachas_con_fechas  # noqa: E402
from src.backtest.replay import (  # noqa: E402
    MotivoSalida,
    Operacion,
    ParametrosReplay,
    repetir_senales,
)
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

# La configuracion de produccion, declarada entera. Es la misma de
# medir_dolor_esperado.py y walkforward_regimen.py, y coincide con
# config/risk_config.yaml: min_risk_reward_ratio 4.0, risk_per_trade 0.005.
CONFLUENCIA_MINIMA = 3
RATIO = 4.0
COMISION_POR_ACCION = 0.005
RIESGO_POR_OPERACION = 0.005
SIN_TOPE_DE_PLAZO = 100_000
PATRIMONIO_INICIAL = 1_000_000.0
CALENTAMIENTO = 60
DESLIZAMIENTO_DIFERIDO = 0.006

# La racha que fija la racha maxima de cartera, medida el 06/10/2026:
# 63 operaciones, 2018-02-02 -> 2018-05-31, -362.150.
VENTANA_POR_OMISION = ("2018-01-01", "2018-04-30")


def cargar(
    dir_velas: Path, dir_confluencia: Path
) -> Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]]:
    """Carga velas y confluencias de los símbolos que tengan las dos cosas.

    Args:
        dir_velas: Directorio con los CSV de velas.
        dir_confluencia: Directorio con los CSV de confluencia precalculada.

    Returns:
        Mapa ``{simbolo: (velas, confluencia por índice absoluto)}``.
    """
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]] = {}

    for archivo in sorted(dir_velas.glob("*.csv")):
        simbolo = archivo.stem
        ruta = dir_confluencia / f"{simbolo}.csv"
        if not ruta.exists():
            print(f"  {simbolo}: sin confluencia precalculada, se omite")
            continue

        barras = pd.read_csv(archivo)
        marco = pd.read_csv(ruta)
        datos[simbolo] = (
            barras,
            {
                int(fila.indice): (
                    None if pd.isna(fila.alcistas) else int(fila.alcistas)
                )
                for fila in marco.itertuples()
            },
        )

    return datos


def correr_cartera(
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]]
) -> List[Operacion]:
    """Corre todos los símbolos con la configuración de producción.

    Args:
        datos: Velas y confluencias por símbolo.

    Returns:
        Operaciones ordenadas por fecha de salida.
    """
    params = ParametrosReplay(
        confluencia_minima=CONFLUENCIA_MINIMA,
        ratio_riesgo_beneficio=RATIO,
        comision_por_accion=COMISION_POR_ACCION,
        deslizamiento_pct=DESLIZAMIENTO_DIFERIDO,
        riesgo_por_operacion=RIESGO_POR_OPERACION,
        maximo_velas_en_posicion=SIN_TOPE_DE_PLAZO,
        patrimonio_inicial=PATRIMONIO_INICIAL,
    )

    todas: List[Operacion] = []
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=CALENTAMIENTO,
        )
        todas.extend(resultado.operaciones)

    todas.sort(key=lambda operacion: (operacion.fecha_salida, operacion.simbolo))
    return todas


def operaciones_de_la_racha(
    operaciones: Sequence[Operacion], desde: str, hasta: str
) -> Tuple[List[Operacion], str, str]:
    """Extrae las operaciones de la racha más larga que empieza en la ventana.

    Args:
        operaciones: Cartera YA ordenada por fecha de salida.
        desde: Inicio de la ventana, ``YYYY-MM-DD``.
        hasta: Fin de la ventana, ``YYYY-MM-DD``.

    Returns:
        Tupla ``(operaciones de la racha, fecha_inicio, fecha_fin)``. Lista
        vacía si ninguna racha empieza dentro de la ventana.
    """
    rachas = [
        (longitud, inicio, fin)
        for longitud, inicio, fin, _pnl in rachas_con_fechas(operaciones)
        if desde <= inicio <= hasta
    ]
    if not rachas:
        return [], "", ""

    _longitud, inicio, fin = max(rachas, key=lambda r: r[0])
    # La racha son perdedoras consecutivas por fecha de salida, asi que el tramo
    # [inicio, fin] las contiene todas y no contiene ninguna ganadora: si
    # hubiera una, habria cortado la racha y el tramo seria mas corto.
    de_la_racha = [
        operacion
        for operacion in operaciones
        if inicio <= operacion.fecha_salida <= fin and not operacion.ganadora
    ]
    return de_la_racha, inicio, fin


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
    parser.add_argument("--desde", default=VENTANA_POR_OMISION[0])
    parser.add_argument("--hasta", default=VENTANA_POR_OMISION[1])
    args = parser.parse_args(list(argv))

    datos = cargar(args.dir_velas, args.dir_confluencia)
    if not datos:
        print("ERROR: no hay simbolos con velas y confluencia")
        return 1

    operaciones = correr_cartera(datos)
    racha, inicio, fin = operaciones_de_la_racha(operaciones, args.desde, args.hasta)

    print()
    print("=" * 84)
    print("  ANATOMIA DE UNA RACHA - puede un filtro de ENTRADA evitarla?")
    print("=" * 84)
    print(f"  ventana buscada: {args.desde} -> {args.hasta}")

    if not racha:
        print("  Ninguna racha EMPIEZA dentro de esa ventana.")
        print("  Cero no es 'no hubo perdidas': es 'ninguna racha empezo aqui'.")
        return 0

    print(f"  racha encontrada: {len(racha)} operaciones, {inicio} -> {fin}")
    print()
    print(f"  {'simbolo':<8} {'entrada':>12} {'salida':>12} {'dias':>5} "
          f"{'motivo':>8} {'pnl':>12}  cubo")

    antes: List[Operacion] = []
    dentro: List[Operacion] = []

    for operacion in racha:
        # El corte es el INICIO DE LA VENTANA, no el de la racha: lo que se
        # pregunta es que podria haber hecho un filtro que reaccionara al
        # desplome, y el desplome empieza con la ventana.
        if operacion.fecha_entrada < args.desde:
            antes.append(operacion)
            cubo = "ya abierta"
        else:
            dentro.append(operacion)
            cubo = "evitable"
        dias = (
            pd.Timestamp(operacion.fecha_salida) - pd.Timestamp(operacion.fecha_entrada)
        ).days
        motivo = (
            operacion.motivo_salida.value
            if isinstance(operacion.motivo_salida, MotivoSalida)
            else str(operacion.motivo_salida)
        )
        print(
            f"  {operacion.simbolo:<8} {operacion.fecha_entrada[:10]:>12} "
            f"{operacion.fecha_salida[:10]:>12} {dias:>5} {motivo:>8} "
            f"{operacion.pnl:>+12,.0f}  {cubo}"
        )

    perdida_antes = sum(operacion.pnl for operacion in antes)
    perdida_dentro = sum(operacion.pnl for operacion in dentro)
    total = perdida_antes + perdida_dentro

    print()
    print("=" * 84)
    print("  REPARTO")
    print("=" * 84)
    print(f"  ya abiertas al empezar la ventana: {len(antes):>3} oper, "
          f"{perdida_antes:>+14,.0f}")
    print(f"  abiertas dentro de la ventana:     {len(dentro):>3} oper, "
          f"{perdida_dentro:>+14,.0f}")
    print(f"  total de la racha:                 {len(racha):>3} oper, "
          f"{total:>+14,.0f}")

    if total:
        print()
        print(f"  Un filtro de entrada PERFECTO -que bloqueara las "
              f"{len(dentro)} evitables")
        print(f"  y ninguna ganadora- habria recortado la racha a "
              f"{len(antes)} operaciones")
        print(f"  y la perdida a {perdida_antes:+,.0f}, un "
              f"{perdida_dentro / total * 100:.0f}% menos.")
        print()
        print("  Ese es el TECHO, no una estimacion. Ningun filtro real bloquea")
        print("  solo perdedoras, asi que lo que se puede comprar de verdad es")
        print("  menos que esto. Si el techo ya es pequeno, no hay nada que")
        print("  construir y la respuesta a esta racha son las SALIDAS.")

    # --- Cuando entraron, que es lo que fija la DURACION del corte ----------
    # El cubo 'evitable' sobreestima: una operacion abierta en septiembre dentro
    # de una racha que arranco en febrero no la habria impedido ningun
    # cortacircuitos, porque a esas alturas llevaria meses reiniciado. Este
    # reparto dice cuanto tiempo tendria que estar apagado el filtro, que es una
    # pregunta distinta y mas dura que si detecta el desplome.
    por_mes: Dict[str, Tuple[int, float]] = {}
    for operacion in racha:
        mes = operacion.fecha_entrada[:7]
        cuantas, perdida = por_mes.get(mes, (0, 0.0))
        por_mes[mes] = (cuantas + 1, perdida + operacion.pnl)

    print()
    print("=" * 84)
    print("  CUANDO ENTRARON (fija cuanto tiempo tendria que estar apagado)")
    print("=" * 84)
    print(f"  {'mes':>9} {'oper':>5} {'perdida':>14} {'acumulado':>11}")
    acumuladas = 0
    for mes in sorted(por_mes):
        cuantas, perdida = por_mes[mes]
        acumuladas += cuantas
        print(f"  {mes:>9} {cuantas:>5} {perdida:>+14,.0f} "
              f"{acumuladas / len(racha) * 100:>10.0f}%")
    print()
    print("  Si las entradas se concentran en uno o dos meses, un cortacircuitos")
    print("  corto las alcanza. Si se reparten a lo largo de la racha entera,")
    print("  haria falta un filtro apagado durante meses -que es practicamente")
    print("  dejar de operar, y eso ya se sabe que cuesta toda la ganancia.")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
