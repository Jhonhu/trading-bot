#!/usr/bin/env python
"""Cruza el filtro mecánico contra el veredicto de Claude, desde la bitácora.

La pregunta que existe para contestar
-------------------------------------
Todo el sistema apuesta a que Claude, leyendo indicadores y noticias, elige
mejor que el filtro de confluencia. Eso nunca se ha medido. Este script lee los
eventos ``analisis_de_entrada`` y arma la tabla que permite empezar a verlo:
cuántos análisis hubo en cada nivel de confluencia y qué decidió Claude en cada
uno.

Lo que la tabla puede mostrar, con muestra suficiente:

* Si Claude nunca aprueba por debajo de un nivel de confluencia, ese nivel se
  puede filtrar antes de gastar la llamada. Medido con logs el 27/09/2026:
  32 análisis por debajo de 3/5, cero compras.
* Si Claude rechaza mucho justo donde el filtro aprueba, está aportando un
  criterio propio. Si acepta casi todo lo que el filtro aprueba, es un sello de
  goma caro.

Lo que NO puede mostrar: si las decisiones de Claude fueron las CORRECTAS. Para
eso hace falta cruzar `id_recomendacion` con el resultado de la operación, y por
ahora la mayoría de las recomendaciones caducan sin ejecutarse.

Sesgo a vigilar
---------------
Los análisis con el mismo símbolo y el mismo día no son observaciones
independientes. Con dos símbolos y dos ciclos por semana, cualquier conclusión
de menos de varios meses es anecdótica.

Uso:
    python scripts/comparar_filtro_vs_ia.py [ruta-al-journal]
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

RUTA_POR_OMISION = Path("state/trade_journal.jsonl")
TIPO = "analisis_de_entrada"


def leer_analisis(ruta: Path) -> List[Dict[str, Any]]:
    """Lee los eventos de análisis de entrada de la bitácora.

    Args:
        ruta: Archivo JSONL del journal.

    Returns:
        Los detalles de cada evento, en orden cronológico.
    """
    eventos: List[Dict[str, Any]] = []
    with ruta.open(encoding="utf-8") as archivo:
        for linea in archivo:
            linea = linea.strip()
            if not linea:
                continue
            try:
                registro = json.loads(linea)
            except json.JSONDecodeError:
                continue
            if registro.get("tipo") != TIPO:
                continue
            detalle = dict(registro.get("detalle") or {})
            detalle["_simbolo"] = registro.get("simbolo", "?")
            detalle["_fecha"] = str(registro.get("timestamp_utc", ""))[:10]
            eventos.append(detalle)
    return eventos


def imprimir_cruce(eventos: List[Dict[str, Any]]) -> None:
    """Imprime la tabla de confluencia contra veredicto.

    Args:
        eventos: Detalles de los análisis.
    """
    cruce: Dict[Any, collections.Counter] = collections.defaultdict(collections.Counter)
    for detalle in eventos:
        cruce[detalle.get("confluencia")][detalle.get("veredicto_ia", "sin_llamada")] += 1

    veredictos = sorted({v for fila in cruce.values() for v in fila})
    ancho = max((len(v) for v in veredictos), default=8) + 2

    encabezado = f"  {'confluencia':>12}" + "".join(f"{v:>{ancho}}" for v in veredictos)
    print(encabezado)
    print("  " + "-" * (len(encabezado) - 2))

    def orden(clave: Any) -> tuple:
        """Ordena poniendo los niveles numéricos primero."""
        return (0, clave) if isinstance(clave, int) else (1, 0)

    for nivel in sorted(cruce, key=orden):
        etiqueta = "sin dato" if nivel is None else f"{nivel} de 5"
        fila = "".join(f"{cruce[nivel][v]:>{ancho}}" for v in veredictos)
        print(f"  {etiqueta:>12}{fila}")


def imprimir_resumen(eventos: List[Dict[str, Any]]) -> None:
    """Imprime las cifras agregadas que interesan.

    Args:
        eventos: Detalles de los análisis.
    """
    total = len(eventos)
    con_llamada = sum(1 for d in eventos if d.get("hubo_llamada_ia"))
    compras = sum(1 for d in eventos if d.get("veredicto_ia") == "COMPRAR")
    generaron = sum(1 for d in eventos if d.get("genero_recomendacion"))

    bajos = [d for d in eventos if isinstance(d.get("confluencia"), int) and d["confluencia"] < 3]
    compras_bajas = sum(1 for d in bajos if d.get("veredicto_ia") == "COMPRAR")

    def numeros(clave: str) -> list:
        """Valores numéricos de una clave, descartando los ausentes."""
        return [d[clave] for d in eventos if isinstance(d.get(clave), (int, float))]

    propuestos = numeros("ratio_propuesto")
    restantes = numeros("ratio_restante")
    # Eventos anteriores al 03/10/2026, cuando los dos ratios vivían en un solo
    # campo. No se pueden sumar a ninguno de los dos: no hay forma de saber si
    # un valor era una propuesta de entrada o el recorrido que le quedaba a una
    # posición abierta. Se cuentan aparte para que la muestra no mienta por
    # omisión.
    ambiguos = numeros("ratio_riesgo_beneficio")

    print()
    print(f"  análisis registrados:        {total}")
    print(f"  con llamada a Claude:        {con_llamada}")
    print(f"  veredicto COMPRAR:           {compras}")
    print(f"  generaron recomendación:     {generaron}")
    print()
    print(f"  análisis con confluencia <3: {len(bajos)}")
    print(f"    de esos, COMPRAR:          {compras_bajas}", end="")
    if bajos and compras_bajas == 0:
        print("   <- llamadas que el filtro podría ahorrar")
    else:
        print()

    def resumir_ratios(etiqueta: str, valores: list, nota: str = "") -> None:
        """Imprime mínimo, mediana y máximo de un grupo de ratios."""
        if not valores:
            return
        print(
            f"  {etiqueta}: mínimo {min(valores):.2f} | "
            f"mediana {sorted(valores)[len(valores) // 2]:.2f} | "
            f"máximo {max(valores):.2f}  (n={len(valores)})"
        )
        if nota:
            print(f"    {nota}")

    if propuestos or restantes or ambiguos:
        print()
        resumir_ratios(
            "ratio PROPUESTO en entradas nuevas",
            propuestos,
            "es el que debe cumplir min_risk_reward_ratio (4.0 hoy)",
        )
        resumir_ratios(
            "ratio RESTANTE en posiciones abiertas",
            restantes,
            "baja al subir el precio hacia el target; no cumple ningún mínimo",
        )
        resumir_ratios(
            "ratio ambiguo, de eventos previos al 03/10/2026",
            ambiguos,
            "los dos ratios vivían en un campo y no se pueden separar a posteriori",
        )

    simbolos = collections.Counter(d["_simbolo"] for d in eventos)
    dias = len({d["_fecha"] for d in eventos})
    print()
    print(f"  cobertura: {len(simbolos)} símbolo(s), {dias} día(s) distintos")
    if len(simbolos) <= 2 or dias < 40:
        print("  AVISO: muestra corta y poco diversa. Las conclusiones son anecdóticas.")


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    ruta = Path(argv[1]) if len(argv) > 1 else RUTA_POR_OMISION
    if not ruta.exists():
        print(f"ERROR: no existe {ruta}")
        return 1

    eventos = leer_analisis(ruta)
    print()
    print("FILTRO MECÁNICO CONTRA VEREDICTO DE CLAUDE")
    print(f"  fuente: {ruta}")
    print()

    if not eventos:
        print("  Todavía no hay eventos 'analisis_de_entrada' en la bitácora.")
        print("  Se escriben desde el despliegue del registro; los ciclos")
        print("  anteriores no dejaron este rastro y no se pueden recuperar.")
        return 0

    imprimir_cruce(eventos)
    imprimir_resumen(eventos)
    print()
    print("Esto mide qué DECIDIÓ Claude, no si acertó. Para lo segundo hay que")
    print("cruzar id_recomendacion con el resultado de la operación.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
