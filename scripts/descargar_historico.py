#!/usr/bin/env python
"""Descarga velas diarias históricas de IB para el estudio de backtest.

Solo lectura: no envía ninguna orden, no toca ``state/`` y usa un clientId
propio (80), separado del bot y del resto de los scripts. El inventario completo
de clientIds, con la prueba que impide que dos coincidan, está en
``tests/test_client_ids.py``: decía "(77, 78)" cuando ya había siete, y dos
scripts compartían el 81 — un choque desaloja al que llegó primero.

Límites de ritmo de IB
----------------------
La documentación de la API declara un máximo de 60 peticiones de histórico por
ventana de 10 minutos, y nada de repetir la misma petición antes de 15
segundos. Pasarse no cuesta dinero: la petición falla con **Error 162 (pacing
violation)**. El problema es que el presupuesto es de la cuenta, no de cada
conexión, así que agotarlo puede hacer fallar una petición del propio bot y
costarle un ciclo de entrada.

Por eso este script espacia 15 segundos entre peticiones y **aborta** al primer
error de ritmo en lugar de insistir. Conviene correrlo con el mercado cerrado y
lejos de los ciclos de entrada (lunes 08:20 y viernes 15:00 NY).

Sobre la lista de símbolos
--------------------------
Lleva rezagadas y laterales a propósito (INTC, PFE, NKE, BA, CSCO) junto a las
que subieron. Un estudio hecho solo con ganadoras conocidas da un resultado
inflado por construcción. Queda un sesgo que no se puede quitar así: todas
estas empresas siguen existiendo hoy.

Uso:
    python scripts/descargar_historico.py <directorio-destino> [duracion]
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import List

from ib_insync import IB, Stock, util

HOST = "127.0.0.1"
PUERTO = 4001
CLIENT_ID = 80
DURACION_POR_OMISION = "10 Y"
DURACION_DE_RESPALDO = "5 Y"
SEGUNDOS_ENTRE_PETICIONES = 15
ERROR_RITMO = 162

# (ticker, bolsa principal). Mezcla deliberada de sectores y de comportamientos.
SIMBOLOS: List[tuple] = [
    ("NVDA", "NASDAQ"),
    ("TTWO", "NASDAQ"),
    ("AAPL", "NASDAQ"),
    ("MSFT", "NASDAQ"),
    ("GOOGL", "NASDAQ"),
    ("AMZN", "NASDAQ"),
    ("META", "NASDAQ"),
    ("AMD", "NASDAQ"),
    ("INTC", "NASDAQ"),
    ("CSCO", "NASDAQ"),
    ("EA", "NASDAQ"),
    ("SBUX", "NASDAQ"),
    ("KO", "NYSE"),
    ("PG", "NYSE"),
    ("NKE", "NYSE"),
    ("JNJ", "NYSE"),
    ("PFE", "NYSE"),
    ("UNH", "NYSE"),
    ("JPM", "NYSE"),
    ("BAC", "NYSE"),
    ("XOM", "NYSE"),
    ("CVX", "NYSE"),
    ("CAT", "NYSE"),
    ("BA", "NYSE"),
    ("DIS", "NYSE"),
]


def descargar(ib: IB, simbolo: str, bolsa: str, duracion: str) -> object:
    """Pide las velas diarias de un símbolo.

    Args:
        ib: Conexión ya establecida.
        simbolo: Ticker.
        bolsa: Bolsa principal.
        duracion: Ventana histórica, por ejemplo ``"10 Y"``.

    Returns:
        La lista de velas, vacía si IB no devolvió nada.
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
        argv: Argumentos de línea de comandos.

    Returns:
        0 si todo bajó, 1 si hubo algún fallo, 3 si se abortó por ritmo.
    """
    if len(argv) < 2:
        print(__doc__)
        return 2

    destino = Path(argv[1])
    duracion = argv[2] if len(argv) > 2 else DURACION_POR_OMISION
    destino.mkdir(parents=True, exist_ok=True)

    ib = IB()
    errores_de_ritmo: List[str] = []

    def al_recibir_error(reqId: int, codigo: int, texto: str, contrato: object) -> None:
        """Anota los errores de ritmo para poder abortar."""
        if codigo == ERROR_RITMO:
            errores_de_ritmo.append(f"reqId={reqId}: {texto}")

    try:
        ib.connect(HOST, PUERTO, clientId=CLIENT_ID, timeout=30)
    except Exception as error:
        print(f"ERROR: no se pudo conectar a IBGateway: {error}")
        return 1

    ib.errorEvent += al_recibir_error

    bajados = 0
    saltados = 0
    fallidos: List[str] = []

    try:
        for indice, (simbolo, bolsa) in enumerate(SIMBOLOS):
            ruta = destino / f"{simbolo}.csv"
            if ruta.exists():
                print(f"{simbolo}: ya existe, se salta")
                saltados += 1
                continue

            if errores_de_ritmo:
                print()
                print("ABORTADO por límite de ritmo de IB. Ya bajado queda en disco.")
                for detalle in errores_de_ritmo:
                    print(f"  {detalle}")
                return 3

            if indice > 0 and saltados + bajados > 0:
                time.sleep(SEGUNDOS_ENTRE_PETICIONES)

            try:
                velas = descargar(ib, simbolo, bolsa, duracion)
                if not velas and duracion != DURACION_DE_RESPALDO:
                    print(f"{simbolo}: sin datos con {duracion}, reintento con "
                          f"{DURACION_DE_RESPALDO}")
                    time.sleep(SEGUNDOS_ENTRE_PETICIONES)
                    velas = descargar(ib, simbolo, bolsa, DURACION_DE_RESPALDO)
            except Exception as error:
                print(f"{simbolo}: FALLO {error}")
                fallidos.append(simbolo)
                continue

            if not velas:
                print(f"{simbolo}: SIN DATOS")
                fallidos.append(simbolo)
                continue

            marco = util.df(velas)
            # Se guarda en cuanto llega: un corte no pierde lo ya descargado.
            marco.to_csv(ruta, index=False)
            bajados += 1
            print(
                f"{simbolo}: {len(marco):>5} velas | {marco['date'].iloc[0]} -> "
                f"{marco['date'].iloc[-1]}"
            )
    finally:
        try:
            ib.errorEvent -= al_recibir_error
            ib.disconnect()
        except Exception as error:
            print(f"AVISO: fallo al desconectar ({error})")

    print()
    print(f"bajados: {bajados} | saltados: {saltados} | fallidos: {len(fallidos)}")
    if fallidos:
        print(f"  sin datos: {', '.join(fallidos)}")
    return 1 if fallidos else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
