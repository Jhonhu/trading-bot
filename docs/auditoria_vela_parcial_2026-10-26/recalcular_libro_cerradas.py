# -*- coding: utf-8 -*-
"""SOLO LECTURA: recalcula cada señal del libro sombra con la vela CERRADA.

Se ejecuta en el droplet por stdin desde /home/trader/ib-bot/app. No escribe
nada: lee state/libro_sombra.json, state/cache y config/symbols_config.yaml.

Grupo CONTROL: señales nacidas fuera de sesión. Su última vela ya estaba
cerrada, así que el recálculo DEBE coincidir con lo registrado; si no coincide,
el método está mal y el resto no vale nada.
Grupo SESIÓN: señales nacidas entre 09:30 y 16:00 NY, con la vela del día a
medias. Lo que difiera ahí es el efecto de la vela parcial.
"""
import json
import pickle
import sys
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

sys.path.insert(0, ".")
from src.analysis.technical import TechnicalAnalyzer  # noqa: E402

NY = ZoneInfo("America/New_York")
CACHE = Path("state/cache")


def cargar_cache():
    marcos = {}
    for meta_path in CACHE.glob("*.json"):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        clave = str(meta.get("clave", ""))
        partes = clave.split(":")
        if len(partes) != 4 or partes[3] != "1 day":
            continue
        datos = meta_path.with_suffix(".pkl")
        if datos.exists():
            with datos.open("rb") as archivo:
                marcos[(partes[1], partes[2])] = pickle.load(archivo)
    return marcos


def main():
    simbolos = yaml.safe_load(Path("config/symbols_config.yaml").read_text(encoding="utf-8"))["symbols"]
    libro = json.loads(Path("state/libro_sombra.json").read_text(encoding="utf-8"))
    operaciones = libro.get("operaciones", [])
    marcos = cargar_cache()

    filas = []
    for op in operaciones:
        sym = op["simbolo"]
        fecha = op["fecha_senal"]
        instante = datetime.fromisoformat(op["senal_utc"].replace("Z", "+00:00")).astimezone(NY)
        en_sesion = instante.date().isoformat() == fecha and time(9, 30) <= instante.time() < time(16, 0)

        # Misma longitud de ventana que el panorama (6 M): la ventana mueve los
        # indicadores con memoria (EMA del MACD), y aquí solo se quiere aislar
        # la vela parcial. La caché de 6 M de hoy incluye la vela de hoy, así
        # que su largo es el de una ventana de 6 M terminada en una sesión.
        corta = marcos.get((sym, "6 M"))
        largo = len(corta) if corta is not None else 126
        base = marcos.get((sym, "2 Y"))
        if base is None:
            base = marcos.get((sym, "6 M"))
        if base is None or sym not in simbolos:
            filas.append((sym, fecha, instante.strftime("%H:%M"), en_sesion, op["confluencia"], None, "sin datos"))
            continue

        fechas = base["date"].astype(str)
        # En sesión la vela de la fecha de la señal es la que estaba a medias:
        # se toma CERRADA. Fuera de sesión se toma lo que había entonces: si la
        # señal nació antes de la apertura, la última vela es la del día anterior.
        if en_sesion or instante.time() >= time(16, 0):
            ventana = base[fechas <= fecha]
        else:
            ventana = base[fechas < fecha]
        if len(ventana) == 0 or ventana["date"].astype(str).iloc[-1] > fecha:
            filas.append((sym, fecha, instante.strftime("%H:%M"), en_sesion, op["confluencia"], None, "fuera de caché"))
            continue
        ventana = ventana.tail(largo).reset_index(drop=True)
        analizador = TechnicalAnalyzer(simbolos[sym])
        analisis = analizador.analizar(sym, ventana)
        if analisis is None:
            filas.append((sym, fecha, instante.strftime("%H:%M"), en_sesion, op["confluencia"], None, "sin análisis"))
            continue
        filas.append((sym, fecha, instante.strftime("%H:%M"), en_sesion, op["confluencia"],
                      analisis.indicadores_alcistas, analizador.confluencia_minima))

    print(f"{len(operaciones)} operaciones en el libro\n")
    for grupo, nombre in ((False, "CONTROL (fuera de sesión)"), (True, "SESIÓN (vela parcial)")):
        sub = [f for f in filas if f[3] == grupo]
        validas = [f for f in sub if isinstance(f[5], int)]
        iguales = sum(1 for f in validas if f[4] == f[5])
        dejan = sum(1 for f in validas if f[5] < f[6] <= f[4])
        print(f"{nombre}: {len(sub)} señales, {len(validas)} recalculables, "
              f"{iguales} iguales, {len(validas) - iguales} distintas, "
              f"{dejan} DEJAN DE CALIFICAR con la vela cerrada")
        for f in sub:
            if not isinstance(f[5], int) or f[4] != f[5]:
                print(f"   {f[0]:5s} {f[1]} {f[2]} NY  registrada {f[4]}  cerrada {f[5]}  minimo/nota {f[6]}")
        print()


main()
