#!/usr/bin/env python
"""¿Cómo se comporta la estrategia con los stops que Claude pone de verdad?

La brecha, encontrada el 24/10/2026
-----------------------------------
Todo lo validado —estudio, walk-forward, libro sombra, soportabilidad, frenos—
usa stops a **2 x ATR**. Pero cuando Claude aprueba, el bot ejecuta SUS niveles,
y en las 4 propuestas registradas los puso a **~0,85 ATR** (2,0-2,4% del precio)
con el R:B pegado al mínimo de 4,0. Con el presupuesto de riesgo fijo, eso son
**2,2 a 2,6 veces más acciones**. La estrategia que el bot ejecuta no la ha
medido nadie.

``ParametrosReplay.multiplo_atr_stop`` ya existe, así que se mide sin esperar a
Claude: produccion con el múltiplo en 2,0 (lo validado), 1,0, 0,85 y 0,75. Se
acota entre 0,75 y 1,0 porque 4 casos no fijan el valor.

PREDICCIÓN DERIVADA, declarada antes de correr
----------------------------------------------
Con R:B fijo en 4 el stop y el target se acercan juntos. En un paseo aleatorio
sin tendencia, la probabilidad de tocar el target antes que el stop es
``1 / (1 + 4) = 20%`` **a cualquier escala**. Lo que la sube es la DERIVA que la
señal quiere capturar, y la deriva solo pesa si hay sitio: a distancias cortas
domina el ruido. Así que:

* **El acierto cae hacia el 20%** al ajustar el stop: 27,5% con 2 ATR, del
  orden de 20-23% con 0,85.
* **La ventaja por operación tiende a cero.** En múltiplos de R es
  ``4p - (1 - p)``: +0,375 R con p = 27,5%, **0** con p = 20%.
* **Más operaciones**, porque se resuelven antes; el total puede ir a cualquier
  lado.
* **La peor operación contra su presupuesto empeora**: más acciones expuestas a
  cada hueco que salte el stop.

Si se cumple, los stops de Claude no son solo distintos: le quitan a la
estrategia el sitio donde vive su ventaja.

CALIBRACIÓN DEL NULO, hecha antes de correr sobre datos reales
--------------------------------------------------------------
Sobre un paseo aleatorio SIN deriva, con confluencia 5 en todas las velas, este
mismo script dio:

    2,00 ATR  acierto 17,6%  esperanza -0,063 R
    1,00 ATR  acierto 16,3%  esperanza -0,094 R
    0,85 ATR  acierto 17,0%  esperanza -0,091 R
    0,75 ATR  acierto 17,3%  esperanza -0,084 R

La parte derivada se cumple —sin deriva el acierto es **plano a todas las
escalas**— pero el piso del simulador no es el 20% teórico: es **~17% y
~-0,08 R**. La diferencia es de resolución: una vela que toca stop y target a la
vez cuenta como stop, y los huecos saltan stops. Sesgo conservador, y correcto.

**Así que el nulo de "sin habilidad" aquí es 17% y -0,08 R, no 20% y 0.** La
predicción queda: al ajustar el stop, acierto hacia el 17% y esperanza hacia
-0,08 R.

Uso:
    python scripts/medir_stop_de_claude.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import dataclasses
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(RAIZ / "scripts"))

from medir_frenos_de_perdida import curva_diaria  # noqa: E402
from src.backtest.estudio import (  # noqa: E402
    MARGEN_ENTRADA,
    PATRIMONIO_INICIAL,
    cargar_datos,
    parametros_de_produccion,
    simbolos_de_produccion,
)
from src.backtest.replay import (  # noqa: E402
    MotivoSalida,
    Operacion,
    ParametrosReplay,
    repetir_senales,
)
from src.backtest.soportabilidad import cabecera, comparar, fila, medir  # noqa: E402
from src.backtest.tolerancia import bandas_por_azar  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

# El 2,0 es lo validado; 0,85 es la media de lo que Claude puso en sus 4
# propuestas (0,76 / 0,93 / 0,82 / 0,88 ATR); 0,75 y 1,0 lo acotan.
MULTIPLOS: Tuple[float, ...] = (2.0, 1.0, 0.85, 0.75)
VALIDADO = 2.0

# Una perdida mayor que esto en multiplos de R es un hueco que salto el stop: con
# deslizamiento cero, un stop bien ejecutado pierde exactamente 1 R o menos.
UMBRAL_HUECO_R = 1.5


def riesgo_planificado(operacion: Operacion) -> Optional[float]:
    """El riesgo con el que se dimensionó: acciones x (peor llenado - stop).

    Es el denominador honesto de un múltiplo de R: lo que el gestor de riesgo
    creyó arriesgar. Una pérdida mayor que esto es un hueco.

    Args:
        operacion: Operación del estudio con ``precio_limite`` registrado.

    Returns:
        El riesgo en dólares, o ``None`` si falta el límite.
    """
    if operacion.precio_limite is None:
        return None
    riesgo = operacion.acciones * (operacion.precio_limite - operacion.stop)
    return riesgo if riesgo > 0 else None


def multiplo_r(operacion: Operacion) -> Optional[float]:
    """El resultado de la operación en múltiplos de su riesgo planificado."""
    riesgo = riesgo_planificado(operacion)
    return None if riesgo is None else operacion.pnl / riesgo


def stop_en_el_suelo(operacion: Operacion, params: ParametrosReplay) -> bool:
    """``True`` si el recorte de la banda fijó el stop en su suelo.

    La referencia no se guarda, pero con el modelo de llenado el límite es
    ``referencia x (1 + margen)``, así que se recupera exacta.
    """
    if operacion.precio_limite is None:
        return False
    referencia = operacion.precio_limite / (1 + params.margen_entrada_pct)
    distancia = 1 - operacion.stop / referencia
    return abs(distancia - params.distancia_stop_minima_pct) < 1e-9


def _correr(datos: Dict[str, Any], multiplo: float) -> Tuple[List[Operacion], ParametrosReplay]:
    params = dataclasses.replace(
        parametros_de_produccion(
            deslizamiento=0.0, modelo_de_llenado=True, margen_entrada=MARGEN_ENTRADA
        ),
        multiplo_atr_stop=multiplo,
    )
    operaciones: List[Operacion] = []
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )
        operaciones.extend(resultado.operaciones)
    # Por SALIDA: `soportabilidad.medir` lo exige y no reordena. Hasta el
    # 28/10/2026 decía `fecha_entrada`, y los veredictos de M-47 salían de otro
    # orden. `curva_diaria` acepta cualquiera.
    operaciones.sort(key=lambda o: (str(o.fecha_salida), o.simbolo))
    return operaciones, params


def _resumen(operaciones: List[Operacion], params: ParametrosReplay, cierres: Dict[str, Dict[str, float]]) -> Dict[str, Any]:
    erres = [r for r in (multiplo_r(o) for o in operaciones) if r is not None]
    exposiciones = [o.precio_entrada * o.acciones / PATRIMONIO_INICIAL for o in operaciones]
    curva = curva_diaria(operaciones, cierres)
    return {
        "oper": len(operaciones),
        "acierto": sum(o.motivo_salida is MotivoSalida.TARGET for o in operaciones) / len(operaciones),
        "esperanza_r": statistics.mean(erres) if erres else None,
        "pnl": sum(o.pnl for o in operaciones),
        "en_suelo": sum(stop_en_el_suelo(o, params) for o in operaciones) / len(operaciones),
        "exposicion": statistics.median(exposiciones),
        "peor_r": min(erres) if erres else None,
        "huecos": sum(r < -UMBRAL_HUECO_R for r in erres),
        "caida_mercado": max(d.drawdown for d in curva) if curva else None,
    }


def _o_nd(valor: Optional[float], formato: str) -> str:
    """Formatea un valor opcional, o ``n/d`` si no hay."""
    return "n/d" if valor is None else formato.format(valor)


def main(argv: List[str]) -> int:
    """Punto de entrada."""
    if len(argv) < 3:
        print(__doc__)
        return 1

    datos = cargar_datos(Path(argv[1]), Path(argv[2]), silencioso=True, simbolos=simbolos_de_produccion())
    if not datos:
        print("ERROR: no hay símbolos de produccion con velas y confluencia")
        return 1
    cierres = {
        s: {str(f)[:10]: float(c) for f, c in zip(b["date"], b["close"])}
        for s, (b, _) in datos.items()
    }

    print()
    print("=" * 112)
    print("¿CÓMO SE COMPORTA LA ESTRATEGIA CON LOS STOPS QUE CLAUDE PONE DE VERDAD?")
    print("=" * 112)
    print(f"  símbolos de produccion: {len(datos)} | R:B 4.0 | modelo de llenado | sin filtro de cadencia")
    print("  2,0 ATR = lo validado | 0,85 ATR = lo que Claude puso en sus 4 propuestas")
    print()
    print(f"  {'stop':>8} {'oper':>6} {'acierto':>8} {'esperanza':>10} {'P&L':>12} "
          f"{'en suelo':>9} {'exposición':>11} {'peor':>8} {'huecos':>7} {'caída mercado':>14}")

    carteras: Dict[float, List[Operacion]] = {}
    for multiplo in MULTIPLOS:
        operaciones, params = _correr(datos, multiplo)
        carteras[multiplo] = operaciones
        if not operaciones:
            print(f"  {multiplo:>5.2f} ATR   sin operaciones")
            continue
        r = _resumen(operaciones, params, cierres)
        esperanza = _o_nd(r["esperanza_r"], "{:+.3f} R")
        peor = _o_nd(r["peor_r"], "{:+.2f} R")
        caida = _o_nd(r["caida_mercado"], "{:.1%}")
        print(
            f"  {multiplo:>5.2f} ATR {r['oper']:>6} {r['acierto']:>8.1%} {esperanza:>10} "
            f"{r['pnl']:>+12,.0f} {r['en_suelo']:>9.1%} {r['exposicion']:>11.1%} "
            f"{peor:>8} {r['huecos']:>7} {caida:>14}"
        )

    base = carteras.get(VALIDADO) or []
    if base:
        print()
        print("  SOPORTABILIDAD, cada stop contra el validado de 2,0 ATR:")
        print("    " + cabecera())
        print("    " + fila("2,0 ATR (validado)", medir(base), None))
        for multiplo in MULTIPLOS:
            if multiplo == VALIDADO or not carteras.get(multiplo):
                continue
            candidata = carteras[multiplo]
            bandas = bandas_por_azar(base, len(candidata)) if len(candidata) < len(base) else None
            veredicto, mejoras, empeoramientos = comparar(medir(base), medir(candidata), bandas)
            print("    " + fila(f"{multiplo:.2f} ATR", medir(candidata), veredicto))
            if empeoramientos:
                print(f"        EMPEORA: {', '.join(empeoramientos)}")
            if mejoras:
                print(f"        MEJORA: {', '.join(mejoras)}")

    print()
    print("COLUMNAS:")
    print("  esperanza = media del resultado en múltiplos de R, sobre el riesgo planificado")
    print("  en suelo  = stops que el recorte de la banda fijó en el 1,5%")
    print("  exposición = mediana del valor de la posición sobre el patrimonio inicial")
    print(f"  huecos    = operaciones que perdieron más de {UMBRAL_HUECO_R} R: el stop se saltó")
    print()
    print("CÓMO LEERLO, declarado antes de correr:")
    print("  - acierto hacia el 17% y esperanza hacia -0,08 R al ajustar el stop: es")
    print("    lo que da ESTE simulador sobre un paseo aleatorio sin deriva (calibrado")
    print("    antes de correr; el 20% teórico baja por la resolución conservadora).")
    print("    La ventaja vive en la deriva, y la deriva necesita sitio.")
    print("  - si 0,85 ATR sale igual o mejor, Claude sabe algo que el ATR no.")
    print("  - más operaciones con stops cortos: bandas del azar solo si opera MENOS.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
