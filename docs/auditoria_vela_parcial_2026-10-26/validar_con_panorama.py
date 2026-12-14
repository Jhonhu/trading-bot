# -*- coding: utf-8 -*-
"""SOLO LECTURA: último estado 'califica' del panorama el día de cada señal.

El panorama registra un cambio de huella cuando algo cambia. Para cada señal
del libro sombra se busca el ÚLTIMO estado de su símbolo ese día antes de las
16:00 NY. Es independiente del recálculo con velas cerradas: si los dos dicen
lo mismo, el recálculo queda validado por una fuente que no comparte método.
"""
import json
import re
from pathlib import Path

LOGS = sorted(Path("logs").glob("trading_bot.log*"))
libro = json.loads(Path("state/libro_sombra.json").read_text(encoding="utf-8"))
senales = {(op["simbolo"], op["fecha_senal"]) for op in libro.get("operaciones", [])}
fechas = {f for _, f in senales}

patron = re.compile(r"(\w+): \[califica=(si|no)[^\]]*\] -> \[califica=(si|no)")
ultimo = {}  # (sym, fecha) -> (hora, estado)
for ruta in LOGS:
    with ruta.open(encoding="utf-8", errors="replace") as archivo:
        for linea in archivo:
            if "Panorama CAMBI" not in linea:
                continue
            fecha, hora = linea[:10], linea[11:19]
            if fecha not in fechas or hora >= "16:00:00":
                continue
            cambios = linea.split("Cambios: ", 1)[-1]
            for sym, _antes, despues in patron.findall(cambios):
                previo = ultimo.get((sym, fecha))
                if previo is None or hora > previo[0]:
                    ultimo[(sym, fecha)] = (hora, despues)

for sym, fecha in sorted(senales, key=lambda x: (x[1], x[0])):
    hora, estado = ultimo.get((sym, fecha), ("--", "?"))
    print(f"{sym:5s} {fecha}  último estado del día: califica={estado} ({hora} NY)")
