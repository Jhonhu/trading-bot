# -*- coding: utf-8 -*-
"""Los cuatro casos raros de los 8-K 2.02: EA, XOM, DIS, TTWO, y los cortos de NKE."""
import json
import time
import urllib.request
from collections import Counter

UA = {"User-Agent": "trading-bot-estudio investigacion-personal"}


def pedir(url):
    time.sleep(0.15)
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def ochok(cik, desde="2016-01-01", hasta="2099"):
    d = pedir(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json")
    bloques = [d["filings"]["recent"]] + [
        pedir(f"https://data.sec.gov/submissions/{f['name']}") for f in d["filings"].get("files", [])
    ]
    out = []
    for b in bloques:
        for i in range(len(b["form"])):
            if b["form"][i] == "8-K" and desde <= b["filingDate"][i] <= hasta:
                out.append((b["filingDate"][i], b["acceptanceDateTime"][i][11:16], b["items"][i]))
    return d.get("name"), sorted(set(out))


# EA: CIK 712515 (Electronic Arts)
nombre, ea = ochok(712515)
print("EA", nombre, "| 8-K 2.02:", sum("2.02" in x[2] for x in ea), "| último 8-K:", ea[-1] if ea else None)

# XOM: qué items usa en sus 8-K de resultados (finales de ene/abr/jul/oct)
nombre, xom = ochok(34088, "2023-01-01", "2024-12-31")
print("\nXOM", nombre, "items más comunes:", Counter(x[2] for x in xom).most_common(5))
print("   ejemplos fin de mes trimestral:", [x for x in xom if x[0][5:7] in ("01", "04", "07", "10") and x[0][8:] >= "24"][:6])

# DIS: entidad vieja TWDC Enterprises 18 (CIK 1001039), 2016-2019
nombre, dis = ochok(1001039, "2016-01-01", "2019-12-31")
print("\nDIS vieja", nombre, "| 8-K 2.02:", [x[0] for x in dis if "2.02" in x[2]])

# TTWO: qué hay entre 2022-11 y 2023-05
nombre, ttwo = ochok(946581, "2022-11-01", "2023-06-01")
print("\nTTWO", nombre, "8-K en el hueco:", ttwo)

# NKE: los 2.02 a menos de 45 días del anterior
nombre, nke = ochok(320187)
nke202 = [x for x in nke if "2.02" in x[2]]
from datetime import date
cortos = [(a, b) for a, b in zip(nke202, nke202[1:])
          if (date.fromisoformat(b[0]) - date.fromisoformat(a[0])).days < 45]
print("\nNKE pares a menos de 45 días:", cortos[:6])
