#!/usr/bin/env python3
"""Descarga de la SEC las fechas de reportes trimestrales del universo del estudio.

Lee los 8-K con Item 2.02 de cada símbolo (ver `src/backtest/reportes.py`),
aplica los arreglos que la fuente necesita y escribe un JSON por símbolo.
Gratis y sin clave: solo pide una cabecera ``User-Agent``.

Los arreglos, comprobados uno a uno el 26/10/2026 (CLAUDE.md §9):

* **EA** fue comprada y deslistada en 08/2026: ya no está en
  ``company_tickers.json`` y se pide por su CIK directo.
* **DIS** y **XOM** cambiaron de entidad legal (Disney tras comprar Fox en
  2019; Exxon en 2026). El ticker apunta a la entidad NUEVA, y la historia
  anterior está bajo el CIK viejo: se piden los dos y se unen.
* **TTWO** presentó su reporte de 02/2023 como 8-K con SOLO el Item 9.01 —el
  comunicado como anexo— sin 2.02. Se añade a mano.

Uso:
    python scripts/descargar_reportes_sec.py datos-estudio-reportes/reportes_8k.json
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from src.backtest.reportes import (  # noqa: E402
    Reporte,
    a_hora_ny,
    clasificar_tramo,
    extraer_reportes,
    fusionar_cercanos,
    guardar,
)

# La SEC pide identificarse y no pasar de 10 peticiones por segundo.
CABECERAS = {"User-Agent": "trading-bot-estudio investigacion-personal"}
PAUSA_SEGUNDOS = 0.15

DESDE = "2016-01-01"

# El universo de `scripts/descargar_historico.py`.
SIMBOLOS = (
    "NVDA TTWO AAPL MSFT GOOGL AMZN META AMD INTC CSCO EA SBUX KO PG NKE "
    "JNJ PFE UNH JPM BAC XOM CVX CAT BA DIS"
).split()

CIK_DIRECTO = {"EA": "0000712515"}
CIK_ADICIONAL = {"DIS": ["0001001039"], "XOM": ["0000034088"]}
MANUALES = {"TTWO": ["2023-02-06T21:16:00Z"]}

# Con ~4 reportes al año desde 2016, menos de esto es una fuente rota, no una
# empresa que reporta poco.
MINIMO_ESPERADO = 38


def pedir(url: str) -> Any:
    """GET con la cabecera y la pausa que pide la SEC."""
    time.sleep(PAUSA_SEGUNDOS)
    peticion = urllib.request.Request(url, headers=CABECERAS)
    with urllib.request.urlopen(peticion, timeout=30) as respuesta:
        return json.loads(respuesta.read().decode("utf-8"))


def bloques_de(cik: str) -> List[Dict[str, Any]]:
    """``filings.recent`` y todas las páginas antiguas de un CIK."""
    datos = pedir(f"https://data.sec.gov/submissions/CIK{cik}.json")
    bloques = [datos["filings"]["recent"]]
    for pagina in datos["filings"].get("files", []):
        bloques.append(pedir(f"https://data.sec.gov/submissions/{pagina['name']}"))
    return bloques


def manuales(simbolo: str) -> List[Reporte]:
    """Los reportes añadidos a mano, con el mismo formato que los extraídos."""
    resultado = []
    for aceptacion in MANUALES.get(simbolo, []):
        instante = a_hora_ny(aceptacion)
        resultado.append(Reporte(simbolo, instante.isoformat(), clasificar_tramo(instante), "manual"))
    return resultado


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    destino = Path(sys.argv[1])

    tickers = {
        v["ticker"]: f"{int(v['cik_str']):010d}"
        for v in pedir("https://www.sec.gov/files/company_tickers.json").values()
    }

    todos: Dict[str, List[Reporte]] = {}
    cortos: List[str] = []
    for simbolo in SIMBOLOS:
        ciks = [CIK_DIRECTO.get(simbolo) or tickers.get(simbolo)] + CIK_ADICIONAL.get(simbolo, [])
        if ciks[0] is None:
            print(f"{simbolo:5s} SIN CIK: no se descarga")
            cortos.append(simbolo)
            continue
        crudos: List[Reporte] = manuales(simbolo)
        for cik in ciks:
            crudos += extraer_reportes(simbolo, bloques_de(cik), cik, DESDE)
        reportes = fusionar_cercanos(crudos)
        todos[simbolo] = reportes

        tramos = Counter(r.tramo for r in reportes)
        aviso = "" if len(reportes) >= MINIMO_ESPERADO else "  <-- POCOS"
        if aviso:
            cortos.append(simbolo)
        print(
            f"{simbolo:5s} {len(reportes):3d} (de {len(crudos)} crudos) desde "
            f"{reportes[0].fecha if reportes else '-'} | antes {tramos['antes']:2d} "
            f"sesion {tramos['sesion']:2d} despues {tramos['despues']:2d}{aviso}"
        )

    guardar(todos, destino)
    print(f"\nEscrito {destino}")
    if cortos:
        print(f"REVISAR antes de medir: {cortos}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
