#!/usr/bin/env python
"""Precalcula la confluencia de cada vela y la guarda en disco.

Por qué existe
--------------
El estudio de parámetros necesita la confluencia de cada vela del histórico. El
`TechnicalAnalyzer` de producción la calcula sobre el prefijo completo, así que
recorrer un símbolo entero cuesta O(n²): con 2.512 velas y 24 símbolos son unos
35 minutos. Y cada barrido de parámetros lo repetiría.

Se probó el atajo evidente —pasarle solo una ventana de las últimas 250 o 500
velas— y **se descartó**: da entre 0,09% y 0,18% de velas con confluencia
distinta, porque el RSI y el MACD usan suavizado recursivo que arrastra toda la
historia. Peor aún, la ventana de 500 no es sistemáticamente mejor que la de
250, así que el error no se puede acotar subiéndola. Para un estudio cuyo
propósito es no engañarse, una aproximación silenciosa del 0,1% no vale el
ahorro.

Así que se paga el cálculo exacto una sola vez y se guarda.

**CORRECCIÓN del 24/10/2026 a la explicación de arriba:** la ventana que usa
produccion —seis meses, unas 126 velas— da **0,05%** de velas distintas y 0,08%
de cambios de veredicto (``scripts/medir_ventana_de_confluencia.py``): **menos**
que las de 250 y 500. Si la causa fuera el suavizado recursivo, la ventana más
corta sería la peor. La decisión de usar el prefijo completo sigue siendo
correcta —es exacto y se paga una vez—, pero la causa de esas diferencias no es
la que este docstring da, y no está medida.

Uso:
    python scripts/precalcular_confluencia.py <dir-csv> <dir-salida>
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import List

import pandas as pd

# El script se invoca desde `scripts/`, así que la raíz del proyecto no está en
# sys.path y el import de `src` falla con ModuleNotFoundError. Pasó en el droplet
# el 05/10/2026: estos scripts estaban documentados como ejecutables y no lo
# eran. La alternativa —exigir PYTHONPATH en cada invocación— convierte un
# defecto del script en un paso que el usuario tiene que recordar.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analysis.technical import TechnicalAnalyzer
from src.config import load_config


def precalcular(simbolo: str, barras: pd.DataFrame, analizador: TechnicalAnalyzer) -> pd.DataFrame:
    """Calcula la confluencia de cada vela con el prefijo completo.

    Args:
        simbolo: Ticker.
        barras: Histórico completo.
        analizador: El analizador de producción.

    Returns:
        Marco con ``indice``, ``date`` y ``alcistas`` (vacío donde no hay datos
        suficientes para todos los indicadores).
    """
    filas: List[dict] = []
    for indice in range(len(barras)):
        analisis = analizador.analizar(simbolo, barras.iloc[: indice + 1])
        filas.append(
            {
                "indice": indice,
                "date": barras["date"].iloc[indice],
                "alcistas": analisis.indicadores_alcistas if analisis else None,
            }
        )
    return pd.DataFrame(filas)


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

    origen = Path(argv[1])
    salida = Path(argv[2])
    salida.mkdir(parents=True, exist_ok=True)

    archivos = sorted(origen.glob("*.csv"))
    if not archivos:
        print(f"ERROR: no hay CSV en {origen}")
        return 1

    logging.getLogger("src.analysis.technical").setLevel(logging.CRITICAL)
    config = load_config()

    for archivo in archivos:
        simbolo = archivo.stem
        destino = salida / f"{simbolo}.csv"
        if destino.exists():
            print(f"{simbolo}: ya calculado, se salta", flush=True)
            continue

        barras = pd.read_csv(archivo)
        # Los parámetros de indicadores son los mismos para los símbolos del
        # bot; se usa la configuración de NVDA como plantilla para los demás.
        plantilla = simbolo if simbolo in ("NVDA", "TTWO") else "NVDA"
        analizador = TechnicalAnalyzer(config.symbol_config(plantilla))

        marco = precalcular(simbolo, barras, analizador)
        marco.to_csv(destino, index=False)

        validas = marco["alcistas"].notna().sum()
        reparto = marco["alcistas"].value_counts().sort_index().to_dict()
        print(
            f"{simbolo}: {len(marco)} velas, {validas} con confluencia | {reparto}",
            flush=True,
        )

    print("listo")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
