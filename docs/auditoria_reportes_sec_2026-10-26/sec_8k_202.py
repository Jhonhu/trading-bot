# -*- coding: utf-8 -*-
"""¿Sirven los 8-K Item 2.02 de la SEC como histórico de reportes del estudio?

Por símbolo: cuántos hay, desde cuándo, si son trimestrales (huecos), y a qué
hora se publican en NY (antes de la apertura / en sesión / tras el cierre).
Guarda las fechas en sec_8k_202.json para la medición posterior.
"""
import json
import time
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

UA = {"User-Agent": "trading-bot-estudio investigacion-personal"}
NY = ZoneInfo("America/New_York")
SIMBOLOS = ("NVDA TTWO AAPL MSFT GOOGL AMZN META AMD INTC CSCO EA SBUX KO PG NKE "
            "JNJ PFE UNH JPM BAC XOM CVX CAT BA DIS").split()
DESDE = "2016-01-01"
SALIDA = Path(__file__).with_name("sec_8k_202.json")


def pedir(url):
    time.sleep(0.15)  # la SEC pide no pasar de 10 peticiones por segundo
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def filas(bloque):
    n = len(bloque["form"])
    for i in range(n):
        yield (bloque["form"][i], bloque["items"][i], bloque["filingDate"][i],
               bloque["acceptanceDateTime"][i])


def tramo(aceptacion):
    t = datetime.fromisoformat(aceptacion.replace("Z", "+00:00")).astimezone(NY)
    if t.hour < 9 or (t.hour == 9 and t.minute < 30):
        return "antes", t
    if t.hour >= 16:
        return "despues", t
    return "sesion", t


ciks = {v["ticker"]: f"{int(v['cik_str']):010d}"
        for v in pedir("https://www.sec.gov/files/company_tickers.json").values()}

resultado = {}
for sym in SIMBOLOS:
    cik = ciks.get(sym)
    if cik is None:
        print(f"{sym:5s} SIN CIK")
        continue
    datos = pedir(f"https://data.sec.gov/submissions/CIK{cik}.json")
    bloques = [datos["filings"]["recent"]]
    for extra in datos["filings"].get("files", []):
        bloques.append(pedir(f"https://data.sec.gov/submissions/{extra['name']}"))
    eventos = []
    for bloque in bloques:
        for forma, items, fecha, aceptacion in filas(bloque):
            if forma in ("8-K", "8-K/A") and "2.02" in str(items) and fecha >= DESDE:
                cuando, t = tramo(aceptacion)
                eventos.append((t.strftime("%Y-%m-%d"), t.strftime("%H:%M"), cuando, forma))
    eventos = sorted(set(eventos))
    originales = [e for e in eventos if e[3] == "8-K"]
    fechas = [datetime.strptime(e[0], "%Y-%m-%d") for e in originales]
    huecos = [(b - a).days for a, b in zip(fechas, fechas[1:])]
    largos = [(originales[i][0], originales[i + 1][0], h) for i, h in enumerate(huecos) if h > 120]
    cortos = sum(1 for h in huecos if h < 45)
    horas = Counter(e[2] for e in originales)
    resultado[sym] = [list(e) for e in originales]
    print(f"{sym:5s} {len(originales):3d} desde {originales[0][0] if originales else '-'} | "
          f"antes {horas['antes']:2d} sesion {horas['sesion']:2d} despues {horas['despues']:2d} | "
          f"huecos>120d {len(largos)} {largos[:2]} | <45d {cortos}")

SALIDA.write_text(json.dumps(resultado, indent=1), encoding="utf-8")
print("\nguardado en", SALIDA)
