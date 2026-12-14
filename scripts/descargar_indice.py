#!/usr/bin/env python3
"""Descarga las velas diarias del indice de referencia (SPY) para el filtro de regimen.

SPY vive aparte de ``descargar_historico.py`` a proposito: no es un simbolo
operable del universo, es el **medidor del regimen**. Mezclarlo con los 24 del
estudio haria que un barrido del universo lo tratara como candidato, y el filtro
dejaria de ser exogeno a lo que filtra.

Es un ETF, asi que su bolsa primaria es ARCA, no NASDAQ ni NYSE.

Uso:
    python scripts/descargar_indice.py datos-estudio-indice
    python scripts/descargar_indice.py datos-estudio-indice "15 Y"
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List

from ib_insync import IB, Stock, util

HOST = "127.0.0.1"
PUERTO = 4001
# Distinto de los 80 de descargar_historico.py y de los del bot: dos clientes con
# el mismo id se expulsan entre si.
CLIENT_ID = 81
# Mas que los 10 anos del estudio: la media de 200 sesiones necesita 200 velas
# ANTES de la primera fecha que se quiera evaluar, o el primer ano del
# walk-forward se evaluaria sin filtro y no seria comparable.
DURACION_POR_OMISION = "15 Y"

# (ticker, bolsa primaria). Solo el indice de referencia.
INDICES: List[tuple] = [
    ("SPY", "ARCA"),
]


def descargar(ib: IB, simbolo: str, bolsa: str, duracion: str) -> object:
    """Pide las velas diarias de un simbolo.

    Args:
        ib: Conexion ya establecida.
        simbolo: Ticker.
        bolsa: Bolsa primaria.
        duracion: Ventana historica, por ejemplo ``"15 Y"``.

    Returns:
        La lista de velas, vacia si IB no devolvio nada.
    """
    contrato = Stock(simbolo, "SMART", "USD", primaryExchange=bolsa)
    return ib.reqHistoricalData(
        contrato,
        endDateTime="",
        durationStr=duracion,
        barSizeSetting="1 day",
        whatToShow="TRADES",
        useRTH=True,
        formatDate=1,
    )


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de linea de comandos.

    Returns:
        0 si todo bajo, 1 si hubo algun fallo.
    """
    if len(argv) < 2:
        print(__doc__)
        return 2

    destino = Path(argv[1])
    duracion = argv[2] if len(argv) > 2 else DURACION_POR_OMISION
    destino.mkdir(parents=True, exist_ok=True)

    ib = IB()
    try:
        ib.connect(HOST, PUERTO, clientId=CLIENT_ID, timeout=30)
    except Exception as error:
        print(f"ERROR: no se pudo conectar a IBGateway: {error}")
        return 1

    fallidos: List[str] = []
    try:
        for simbolo, bolsa in INDICES:
            ruta = destino / f"{simbolo}.csv"
            if ruta.exists():
                print(f"{simbolo}: ya existe, se salta")
                continue
            try:
                velas = descargar(ib, simbolo, bolsa, duracion)
            except Exception as error:
                print(f"{simbolo}: FALLO {error}")
                fallidos.append(simbolo)
                continue
            if not velas:
                print(f"{simbolo}: SIN DATOS")
                fallidos.append(simbolo)
                continue
            marco = util.df(velas)
            marco.to_csv(ruta, index=False)
            print(
                f"{simbolo}: {len(marco):>5} velas | {marco['date'].iloc[0]} -> "
                f"{marco['date'].iloc[-1]}"
            )
    finally:
        try:
            ib.disconnect()
        except Exception as error:
            print(f"AVISO: fallo al desconectar ({error})")

    if fallidos:
        print(f"sin datos: {', '.join(fallidos)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
