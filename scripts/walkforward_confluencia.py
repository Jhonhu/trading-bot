#!/usr/bin/env python
"""Validación walk-forward de los parámetros de entrada y salida.

El barrido sobre los tres años completos dijo que un ratio riesgo/beneficio de
4.0 rendía cinco veces más que el 1.5 de producción. Ese número no decide nada:
se eligió porque destacó en los mismos datos con los que se mide.

Aquí los parámetros se eligen mirando SOLO la ventana de entreno y se miden en
la siguiente. Se reporta únicamente lo segundo, y se compara contra la
configuración actual de producción medida en las MISMAS ventanas: si optimizar
no le gana, el parámetro actual se queda.

Se corre a dos niveles de coste porque el bot opera con datos diferidos:
  * limpio:   5 puntos base, el escenario con datos en vivo.
  * diferido: 60 puntos base, la deriva p90 ya medida a 15 minutos.

Uso:
    python scripts/walkforward_confluencia.py <directorio-con-csv>
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

# El script se invoca desde `scripts/`, así que la raíz del proyecto no está en
# sys.path y el import de `src` falla con ModuleNotFoundError. Pasó en el droplet
# el 05/10/2026: estos scripts estaban documentados como ejecutables y no lo
# eran. La alternativa —exigir PYTHONPATH en cada invocación— convierte un
# defecto del script en un paso que el usuario tiene que recordar.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analysis.technical import TechnicalAnalyzer
from src.backtest.replay import ParametrosReplay
from src.backtest.walkforward import ValidacionWalkForward, validar_walkforward
from src.config import load_config

VELAS_ENTRENO = 252  # un año de bolsa
VELAS_PRUEBA = 63  # un trimestre
MINIMO_OPERACIONES = 5

RATIOS = (1.5, 2.5, 4.0, 6.0)
UMBRALES = (3, 4)
COMISION_POR_ACCION = 0.005  # IB, escalonado

ESCENARIOS = {
    "limpio (5 pb)": 0.0005,
    "diferido (60 pb)": 0.006,
}


def rejilla(deslizamiento: float) -> List[ParametrosReplay]:
    """Construye la rejilla de candidatos para un nivel de coste.

    Ocho combinaciones a propósito. Cuanto más grande la rejilla, más margen de
    sobreajuste dentro de muestra: con cien combinaciones alguna destaca por
    azar en cualquier ventana.

    Args:
        deslizamiento: Deslizamiento del escenario.

    Returns:
        Los candidatos.
    """
    return [
        ParametrosReplay(
            confluencia_minima=umbral,
            ratio_riesgo_beneficio=ratio,
            comision_por_accion=COMISION_POR_ACCION,
            deslizamiento_pct=deslizamiento,
        )
        for umbral in UMBRALES
        for ratio in RATIOS
    ]


def produccion(deslizamiento: float) -> ParametrosReplay:
    """Devuelve la configuración que hoy está en producción.

    Args:
        deslizamiento: Deslizamiento del escenario.

    Returns:
        Los parámetros de referencia: 3/5 y ratio mínimo 1.5.
    """
    return ParametrosReplay(
        confluencia_minima=3,
        ratio_riesgo_beneficio=1.5,
        comision_por_accion=COMISION_POR_ACCION,
        deslizamiento_pct=deslizamiento,
    )


def calcular_confluencias(
    simbolo: str, barras: pd.DataFrame, analizador: TechnicalAnalyzer
) -> Dict[int, Optional[int]]:
    """Calcula la confluencia de cada vela con el analizador de producción.

    Args:
        simbolo: Ticker.
        barras: Histórico completo.
        analizador: El analizador real.

    Returns:
        Confluencia por índice absoluto.
    """
    serie: Dict[int, Optional[int]] = {}
    for indice in range(len(barras)):
        analisis = analizador.analizar(simbolo, barras.iloc[: indice + 1])
        serie[indice] = analisis.indicadores_alcistas if analisis else None
    return serie


def _describir(params: Optional[ParametrosReplay]) -> str:
    """Resume unos parámetros en una etiqueta corta."""
    if params is None:
        return "nada elegible"
    return f"{params.confluencia_minima}/5 R:B {params.ratio_riesgo_beneficio}"


def imprimir_validacion(validacion: ValidacionWalkForward) -> None:
    """Imprime el detalle por pliegue y el agregado.

    Args:
        validacion: La validación ya corrida.
    """
    print(
        f"    {'pliegue':<9} {'elegido en entreno':<20} {'P&L entreno':>12} "
        f"{'oper':>5} {'P&L PRUEBA':>12} {'oper':>5} {'referencia':>12}"
    )
    for resultado in validacion.pliegues:
        prueba = resultado.resultado_prueba
        referencia = resultado.resultado_referencia
        pnl_prueba = f"{prueba.pnl_total:,.0f}" if prueba else "—"
        ops_prueba = f"{len(prueba.operaciones)}" if prueba else "—"
        pnl_ref = f"{referencia.pnl_total:,.0f}" if referencia else "—"
        print(
            f"    {resultado.pliegue.indice:<9} {_describir(resultado.elegidos):<20} "
            f"{resultado.pnl_entreno:>12,.0f} {resultado.operaciones_entreno:>5} "
            f"{pnl_prueba:>12} {ops_prueba:>5} {pnl_ref:>12}"
        )

    tasa = validacion.tasa_acierto_fuera_de_muestra
    referencia = validacion.pnl_referencia
    print()
    print(f"    FUERA DE MUESTRA: {validacion.pnl_fuera_de_muestra:>+12,.0f}  "
          f"({len(validacion.operaciones_fuera_de_muestra)} operaciones, "
          f"acierto {f'{tasa:.1f}%' if tasa is not None else 'n/d'})")
    if referencia is not None:
        print(f"    PRODUCCIÓN 3/5 R:B 1.5: {referencia:>+7,.0f}")
        print(f"    diferencia: {validacion.pnl_fuera_de_muestra - referencia:>+17,.0f}")
    if validacion.pliegues_sin_eleccion:
        print(
            f"    pliegues sin nada elegible: "
            f"{validacion.pliegues_sin_eleccion} de {len(validacion.pliegues)}"
        )


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    if len(argv) < 2:
        print(__doc__)
        return 2

    directorio = Path(argv[1])
    archivos = sorted(directorio.glob("*.csv"))
    if not archivos:
        print(f"ERROR: no hay CSV en {directorio}")
        return 1

    logging.getLogger("src.analysis.technical").setLevel(logging.CRITICAL)
    config = load_config()

    print()
    print("VALIDACIÓN WALK-FORWARD")
    print(f"  entreno: {VELAS_ENTRENO} velas | prueba: {VELAS_PRUEBA} velas | "
          f"mínimo {MINIMO_OPERACIONES} operaciones para elegir")
    print(f"  rejilla: umbrales {UMBRALES} x ratios {RATIOS} = "
          f"{len(UMBRALES) * len(RATIOS)} combinaciones")
    print(f"  comisión: ${COMISION_POR_ACCION}/acción en las dos puntas")

    for archivo in archivos:
        simbolo = archivo.stem
        barras = pd.read_csv(archivo)
        analizador = TechnicalAnalyzer(config.symbol_config(simbolo))
        confluencias = calcular_confluencias(simbolo, barras, analizador)

        print()
        print("=" * 78)
        print(f"  {simbolo}: {len(barras)} velas | "
              f"{barras['date'].iloc[0]} -> {barras['date'].iloc[-1]}")
        print("=" * 78)

        for nombre, deslizamiento in ESCENARIOS.items():
            print()
            print(f"  ESCENARIO {nombre}")
            validacion = validar_walkforward(
                simbolo=simbolo,
                barras=barras,
                confluencias=confluencias,
                candidatos=rejilla(deslizamiento),
                velas_entreno=VELAS_ENTRENO,
                velas_prueba=VELAS_PRUEBA,
                minimo_operaciones=MINIMO_OPERACIONES,
                referencia=produccion(deslizamiento),
            )
            imprimir_validacion(validacion)

    print()
    print("Recordatorio: la capa de Claude no está simulada. Esto valida el filtro")
    print("mecánico y sus parámetros, no el sistema completo.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
