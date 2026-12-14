#!/usr/bin/env python
"""¿Conviene vender antes de un reporte trimestral en vez de sostener?

La pregunta
-----------
Un reporte puede abrir la acción de golpe por debajo del stop, y entonces la
venta ocurre en la apertura: la peor operación medida perdió $94.312 con un
presupuesto de $20.000. Vender al cierre de la víspera lo evita, pero el
sistema con R:B 4.0 vive de pocas ganadoras grandes, y un reporte también da
huecos A FAVOR. Es un seguro: protege y cuesta. Política vigente (CLAUDE.md §9,
25/10/2026): en papel se sostiene; esto decide la regla antes del dinero real.

Qué se compara
--------------
* **A — sostener**: el sistema de hoy.
* **B optimista**: sale antes de TODOS los 8-K 2.02, incluidos ~20 avisos no
  programados (~2%) que nadie podía prever. Cota SUPERIOR de la regla.
* **B conservadora**: no usa como disparador ningún evento a menos de 60 días
  de otro. Pierde algunas salidas legítimas. Cota INFERIOR.
* **C, sin reentrada** (28/10/2026, en las dos cotas): vende igual que B, pero
  el símbolo sigue ocupado hasta donde habría salido sosteniendo. Mismas
  entradas que A: A -> C es el coste de la SALIDA sola y C -> B, el de las
  reentradas (+48% de operaciones en B). No entra en el criterio, que es el
  de B y está aprobado; solo separa el precio del seguro.

Dos escenarios (limpio / diferido) x dos universos (24 / 8 de producción),
R:B 4.0, con ``modelo_de_llenado``.

CRITERIO, DECLARADO Y APROBADO POR EL USUARIO ANTES DE CORRER (26/10/2026)
-------------------------------------------------------------------------
1. **ADOPTAR** si B conservadora iguala o supera a A en P&L en los cuatro
   cruces y su veredicto de dolor no es ``NO PASA`` en ninguno.
2. **RECHAZAR** si incluso B optimista pierde P&L en los cuatro cruces y no
   reduce el dolor en ninguno (veredicto ni ``PASA`` ni ``INTERCAMBIO``, y no
   menos operaciones en la cola de -1,5R).
3. Cualquier otro caso: **INTERCAMBIO**, un seguro con precio. No se adopta
   solo; decide el usuario con las cifras. **Si no decide, se sostiene.**

PREDICCIÓN: B recorta la cola pero cuesta P&L. Se espera INTERCAMBIO.

Uso:
    python scripts/medir_salida_antes_de_reporte.py <dir-velas> <dir-confluencia> <reportes.json>
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.estudio import (  # noqa: E402
    CALENTAMIENTO,
    MARGEN_ENTRADA,
    MARGEN_LIMPIO,
    cargar_datos,
    parametros_de_produccion,
    simbolos_de_produccion,
)
from src.backtest.replay import MotivoSalida, Operacion, repetir_senales  # noqa: E402
from src.backtest.reportes import Reporte, cargar, sesion_de_reaccion  # noqa: E402
from src.backtest.soportabilidad import (  # noqa: E402
    INTERCAMBIO,
    NO_PASA,
    PASA,
    comparar,
    medir,
)
from src.backtest.tolerancia import bandas_por_azar  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

RATIO = 4.0
ESCENARIOS = (("limpio", MARGEN_LIMPIO), ("diferido", MARGEN_ENTRADA))
DIAS_AMBIGUO = 60
COLA_R = -1.5

ADOPTAR = "ADOPTAR"
RECHAZAR = "RECHAZAR"
INTERCAMBIO_GLOBAL = "INTERCAMBIO - decide el usuario; si no decide, se sostiene"


def fechas_de(barras: Any) -> List[str]:
    """Fechas de sesión de un marco de velas, ``YYYY-MM-DD``."""
    import pandas as pd

    return list(pd.to_datetime(barras["date"]).dt.strftime("%Y-%m-%d"))


def sin_ambiguos(reportes: Sequence[Reporte], dias: int = DIAS_AMBIGUO) -> List[Reporte]:
    """Quita los eventos a menos de ``dias`` de otro, a cualquier lado.

    Quita los DOS de cada par —el aviso y el reporte programado—, porque desde
    la fecha sola no se sabe cuál es cuál. Por eso es una cota inferior.
    """
    fechas = [date.fromisoformat(r.fecha) for r in reportes]
    conservados = []
    for i, reporte in enumerate(reportes):
        cerca = any(
            j != i and abs((fechas[j] - fechas[i]).days) < dias for j in range(len(fechas))
        )
        if not cerca:
            conservados.append(reporte)
    return conservados


def sesiones_de_reaccion(
    reportes: Mapping[str, Sequence[Reporte]],
    sesiones: Mapping[str, Sequence[str]],
    conservador: bool,
) -> Dict[str, FrozenSet[str]]:
    """``{simbolo: fechas de reacción}`` contra las sesiones de cada símbolo.

    Raises:
        ValueError: Si un símbolo con velas no tiene reportes: aplicar la regla
            a unos y no a otros mediría una mezcla sin decirlo.
    """
    faltan = sorted(set(sesiones) - set(reportes))
    if faltan:
        raise ValueError(f"Símbolos sin reportes: {faltan}")
    resultado = {}
    for simbolo, fechas in sesiones.items():
        lista = sin_ambiguos(reportes[simbolo]) if conservador else list(reportes[simbolo])
        resultado[simbolo] = frozenset(
            s for s in (sesion_de_reaccion(r, fechas) for r in lista) if s is not None
        )
    return resultado


def en_r(operacion: Operacion) -> float:
    """Resultado en múltiplos del riesgo planificado (desde el peor llenado)."""
    referencia = operacion.precio_limite or operacion.precio_entrada
    riesgo = operacion.acciones * (referencia - operacion.stop)
    return operacion.pnl / riesgo if riesgo > 0 else 0.0


def cartera(
    datos: Mapping[str, Any],
    margen: float,
    sesiones: Optional[Mapping[str, FrozenSet[str]]],
    reentrada: bool = True,
) -> Tuple[List[Operacion], int]:
    """Operaciones de todos los símbolos en orden cronológico, y omitidas.

    ``reentrada=False`` es la variante C: tras vender por reporte, el símbolo
    sigue ocupado hasta la salida sostenida.
    """
    params = parametros_de_produccion(
        deslizamiento=0.0,
        ratio_riesgo_beneficio=RATIO,
        modelo_de_llenado=True,
        margen_entrada=margen,
        sesiones_de_reaccion=sesiones,
        reentrada_tras_reporte=reentrada,
    )
    operaciones: List[Operacion] = []
    omitidas = 0
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=CALENTAMIENTO,
        )
        operaciones.extend(resultado.operaciones)
        omitidas += resultado.senales_omitidas_por_reporte
    # Por SALIDA: `soportabilidad.medir` lo exige y no reordena. Hasta el
    # 28/10/2026 decía `fecha_entrada`, y las cinco medidas de M-54 y M-70
    # salían de otro orden.
    operaciones.sort(key=lambda op: (op.fecha_salida, op.simbolo))
    return operaciones, omitidas


def resumen(operaciones: Sequence[Operacion]) -> Dict[str, float]:
    """P&L, esperanza, cola y salidas por reporte."""
    rs = [en_r(op) for op in operaciones]
    pnl = sum(op.pnl for op in operaciones)
    return {
        "ops": len(operaciones),
        "pnl": pnl,
        "esperanza": pnl / len(operaciones) if operaciones else 0.0,
        "peor_r": min(rs) if rs else 0.0,
        "cola": sum(1 for r in rs if r <= COLA_R),
        "por_reporte": sum(1 for op in operaciones if op.motivo_salida is MotivoSalida.REPORTE),
    }


def descomponer(
    a: Mapping[str, float], b: Mapping[str, float], c: Mapping[str, float]
) -> Dict[str, float]:
    """Parte el cambio de P&L de B contra A en salida y reentradas.

    Las dos partes suman el total, todas como fracción del P&L de A.

    Args:
        a: Resumen de sostener.
        b: Resumen de vender antes, con reentrada.
        c: Resumen de vender antes, sin reentrada.

    Returns:
        ``{"total", "salida", "reentradas"}``.
    """
    base = a["pnl"]
    return {
        "total": (b["pnl"] - base) / base,
        "salida": (c["pnl"] - base) / base,
        "reentradas": (b["pnl"] - c["pnl"]) / base,
    }


def juzgar(cruces: Sequence[Dict[str, Any]]) -> str:
    """Aplica el criterio declarado a los cuatro cruces.

    Cada cruce trae ``a``, ``opt`` y ``cons`` (resúmenes) y ``ver_opt`` /
    ``ver_cons`` (veredictos de dolor).
    """
    if all(c["cons"]["pnl"] >= c["a"]["pnl"] and c["ver_cons"] != NO_PASA for c in cruces):
        return ADOPTAR
    reduce_dolor = any(
        c["ver_opt"] in (PASA, INTERCAMBIO) or c["opt"]["cola"] < c["a"]["cola"] for c in cruces
    )
    if all(c["opt"]["pnl"] < c["a"]["pnl"] for c in cruces) and not reduce_dolor:
        return RECHAZAR
    return INTERCAMBIO_GLOBAL


def _veredicto(base: List[Operacion], candidata: List[Operacion]) -> str:
    # Bandas solo cuando la candidata opera MENOS: el nulo es "operar menos al
    # azar" y adelgazar no puede fabricar operaciones. Si opera más —vender
    # antes libera el símbolo— cualquier diferencia cuenta, y se dice.
    bandas = bandas_por_azar(base, len(candidata)) if 0 < len(candidata) < len(base) else None
    veredicto, _, _ = comparar(medir(base), medir(candidata), bandas)
    return veredicto + ("" if bandas else " (sin bandas: opera igual o más)")


def _linea(nombre: str, r: Dict[str, float], veredicto: str = "") -> str:
    return (
        f"    {nombre:15s} ops {r['ops']:5d}  P&L {r['pnl']:>13,.0f}  esp {r['esperanza']:>9,.0f}  "
        f"peor {r['peor_r']:6.2f}R  cola<=-1.5R {r['cola']:3d}  por reporte {r['por_reporte']:4d}  {veredicto}"
    )


def main(argv: List[str]) -> int:
    if len(argv) < 4:
        print(__doc__)
        return 1
    datos = cargar_datos(Path(argv[1]), Path(argv[2]), silencioso=True)
    reportes = cargar(Path(argv[3]))
    sesiones = {s: fechas_de(barras) for s, (barras, _) in datos.items()}
    optimista = sesiones_de_reaccion(reportes, sesiones, conservador=False)
    conservadora = sesiones_de_reaccion(reportes, sesiones, conservador=True)
    produccion = simbolos_de_produccion()

    print("=" * 110)
    print("SALIR ANTES DEL REPORTE vs SOSTENER  |  R:B 4.0, modelo de llenado")
    print(f"  eventos: optimista {sum(map(len, optimista.values()))}, "
          f"conservadora {sum(map(len, conservadora.values()))}")
    print("=" * 110)

    cruces = []
    for universo, simbolos in (("24 del estudio", set(datos)), ("8 de producción", produccion)):
        sub = {s: v for s, v in datos.items() if s in simbolos}
        for escenario, margen in ESCENARIOS:
            a, _ = cartera(sub, margen, None)
            opt, om_opt = cartera(sub, margen, optimista)
            cons, om_cons = cartera(sub, margen, conservadora)
            c_opt, _ = cartera(sub, margen, optimista, reentrada=False)
            c_cons, _ = cartera(sub, margen, conservadora, reentrada=False)
            cruce = {
                "a": resumen(a), "opt": resumen(opt), "cons": resumen(cons),
                "ver_opt": _veredicto(a, opt).split(" (")[0],
                "ver_cons": _veredicto(a, cons).split(" (")[0],
            }
            cruces.append(cruce)
            print(f"\n  {universo} | {escenario}  ({len(sub)} símbolos)")
            print(_linea("A sostener", cruce["a"]))
            print(_linea("B optimista", cruce["opt"], _veredicto(a, opt)) + f"  no abiertas {om_opt}")
            print(_linea("B conservadora", cruce["cons"], _veredicto(a, cons)) + f"  no abiertas {om_cons}")
            print(_linea("C optimista", resumen(c_opt), _veredicto(a, c_opt)))
            print(_linea("C conservadora", resumen(c_cons), _veredicto(a, c_cons)))
            for cota, b, c in (("optimista", cruce["opt"], resumen(c_opt)),
                               ("conservadora", cruce["cons"], resumen(c_cons))):
                d = descomponer(cruce["a"], b, c)
                print(f"    {cota:15s} total {d['total']:+.1%} = salida {d['salida']:+.1%} "
                      f"+ reentradas {d['reentradas']:+.1%}")

    print("\n" + "=" * 110)
    print(f"VEREDICTO DEL CRITERIO DECLARADO: {juzgar(cruces)}")
    print("=" * 110)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
