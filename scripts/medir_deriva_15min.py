#!/usr/bin/env python3
"""Mide cuánto se mueven NVDA y TTWO en 15 minutos.

POR QUÉ EXISTE
==============
Con datos de mercado diferidos, el precio que ve el bot tiene ~15 minutos de
antigüedad. El margen de la orden límite de entrada tiene que cubrir esa deriva,
pero elegir el valor "a ojo" es exactamente lo que este proyecto evita.

Este script mide la distribución real del movimiento en ventanas de 15 minutos
para poder elegir el margen con una cifra detrás.

SOLO LECTURA: pide datos históricos. No coloca ni consulta órdenes.

Uso:  python scripts/medir_deriva_15min.py
"""

from __future__ import annotations

import sys
from typing import Any, Dict, List

from ib_insync import IB, Stock

HOST = "127.0.0.1"
PUERTO = 4001
CLIENT_ID = 83          # ver el inventario en tests/test_client_ids.py
SIMBOLOS = ("NVDA", "TTWO")
DURACION = "20 D"
TAMANO_BARRA = "15 mins"
PERCENTILES = (50, 75, 90, 95, 99)


def _percentil(valores: List[float], p: float) -> float:
    """Percentil por interpolación lineal.

    Args:
        valores: Muestras, se ordenan dentro de la función.
        p: Percentil deseado, de 0 a 100.

    Returns:
        El valor del percentil.
    """
    if not valores:
        return float("nan")
    ordenados = sorted(valores)
    if len(ordenados) == 1:
        return ordenados[0]
    posicion = (len(ordenados) - 1) * p / 100.0
    bajo = int(posicion)
    alto = min(bajo + 1, len(ordenados) - 1)
    peso = posicion - bajo
    return ordenados[bajo] * (1 - peso) + ordenados[alto] * peso


def _analizar(ib: IB, simbolo: str) -> Dict[str, Any]:
    """Descarga barras de 15 min y mide la deriva dentro de cada una.

    Se mide ``|close - open| / open`` de cada barra: es exactamente el error que
    cometería el bot al usar un precio de hace 15 minutos como referencia.

    Args:
        ib: Conexión viva.
        simbolo: Ticker.

    Returns:
        Diccionario con los percentiles y el número de barras.
    """
    contrato = Stock(simbolo, "SMART", "USD", primaryExchange="NASDAQ")
    ib.qualifyContracts(contrato)

    barras = ib.reqHistoricalData(
        contrato,
        endDateTime="",
        durationStr=DURACION,
        barSizeSetting=TAMANO_BARRA,
        whatToShow="TRADES",
        useRTH=True,
        formatDate=1,
    )
    if not barras:
        return {"simbolo": simbolo, "barras": 0}

    derivas = [
        abs(b.close - b.open) / b.open * 100.0
        for b in barras
        if b.open and b.open > 0
    ]
    # Deriva con signo, solo al alza: es la que hace que una compra se llene
    # más cara de lo previsto.
    al_alza = [
        (b.close - b.open) / b.open * 100.0
        for b in barras
        if b.open and b.open > 0 and b.close > b.open
    ]

    return {
        "simbolo": simbolo,
        "barras": len(derivas),
        "absoluta": {p: _percentil(derivas, p) for p in PERCENTILES},
        "al_alza": {p: _percentil(al_alza, p) for p in PERCENTILES},
        "maxima": max(derivas) if derivas else float("nan"),
    }


def main() -> int:
    """Ejecuta la medición.

    Returns:
        ``0`` si se pudo medir al menos un símbolo.
    """
    ib = IB()
    try:
        ib.connect(HOST, PUERTO, clientId=CLIENT_ID, timeout=20)
    except Exception as error:
        print(f"ERROR: no se pudo conectar: {type(error).__name__}: {error}")
        return 1

    try:
        print(f"Deriva en ventanas de {TAMANO_BARRA} — últimos {DURACION}, solo horario regular")
        print("Medida: |cierre - apertura| / apertura, en %\n")

        resultados = []
        for simbolo in SIMBOLOS:
            r = _analizar(ib, simbolo)
            resultados.append(r)
            if not r.get("barras"):
                print(f"{simbolo}: sin datos")
                continue

            print(f"{r['simbolo']}  ({r['barras']} barras de 15 min)")
            fila_abs = "  |movimiento|  " + "  ".join(
                f"p{p}={r['absoluta'][p]:.2f}%" for p in PERCENTILES
            )
            fila_alza = "  solo al alza  " + "  ".join(
                f"p{p}={r['al_alza'][p]:.2f}%" for p in PERCENTILES
            )
            print(fila_abs)
            print(fila_alza)
            print(f"  máximo observado: {r['maxima']:.2f}%\n")

        validos = [r for r in resultados if r.get("barras")]
        if not validos:
            return 1

        print("=== LECTURA ===")
        for p in (90, 95):
            peor = max(r["al_alza"][p] for r in validos)
            print(f"  Un margen de {peor:.2f}% cubriría el p{p} de las subidas de 15 min")
        return 0
    finally:
        ib.disconnect()


if __name__ == "__main__":
    sys.exit(main())
