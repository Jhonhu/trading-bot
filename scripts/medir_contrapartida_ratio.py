#!/usr/bin/env python
"""La contrapartida del R:B 6.0 contra el 4.0 de producción (M-16).

La pregunta
-----------
El 6.0 le gana al 4.0 en P&L en todas las corridas (M-16, M-42), y en ningún
sitio está escrito por qué se paró en 4.0. Subirlo mirando el P&L sería elegir
el parámetro que gana en los datos que se acaban de mirar (M-11). Lo que falta
es su contrapartida: cuánto más DUELE. Esto la mide con la barra de
soportabilidad —las cinco medidas, con bandas— igual que el enfriamiento.

Qué se compara
--------------
* **Referencia**: el ratio de producción (``parametros_de_produccion``, 4.0).
* **Candidato**: 6.0. Solo ese: probar varios y quedarse con el mejor sería otra
  vez elegir mirando (M-29).

Cuatro cruces: 24 del estudio / 8 de producción x limpio / diferido. Umbral 3/5,
modelo de llenado, histórico completo. Las bandas salen de adelgazar al azar la
cartera del 4.0 hasta las operaciones del 6.0 (M-23); si el 6.0 operara más, se
compara sin bandas y se dice. Además se imprimen, SIN que decidan: plazo p50 y
p90, peor operación en R, cola <= -1,5R, fracción que atraviesa un reporte y
P&L.

CRITERIO, DECLARADO Y APROBADO POR EL USUARIO ANTES DE CORRER (28/10/2026)
-------------------------------------------------------------------------
1. **NO PASA en algún cruce**: se cierra M-16; el 4.0 se queda, con su razón
   escrita.
2. **PASA o INDISTINGUIBLE en los cuatro**: el 6.0 queda como CANDIDATO para
   marzo de 2027, y antes de tocar nada se valida hacia adelante (M-22: pasar
   en el histórico completo no basta).
3. Cualquier otro caso (algún INTERCAMBIO, ningún NO PASA): **decide el
   usuario** con las cifras; si no decide, se queda el 4.0.

PREDICCIÓN: el 6.0 gana más y duele más —menos acierto (~22%), rachas más
largas, más días bajo el agua, p90 del plazo mucho mayor, más operaciones a
través de un reporte—. Se espera INTERCAMBIO o NO PASA.

Uso:
    python scripts/medir_contrapartida_ratio.py <dir-velas> <dir-confluencia> <reportes.json>
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.estudio import (  # noqa: E402
    CALENTAMIENTO,
    MARGEN_ENTRADA,
    MARGEN_LIMPIO,
    cargar_datos,
    parametros_de_produccion,
    simbolos_de_produccion,
)
from src.backtest.replay import Operacion, repetir_senales  # noqa: E402
from src.backtest.reportes import cargar, sesion_de_reaccion  # noqa: E402
from src.backtest.soportabilidad import (  # noqa: E402
    INDISTINGUIBLE,
    NO_PASA,
    PASA,
    comparar,
    medir,
)
from src.backtest.tolerancia import bandas_por_azar  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

# Derivada de los parámetros, no escrita (M-32).
REFERENCIA = parametros_de_produccion().ratio_riesgo_beneficio
CANDIDATO = 6.0
ESCENARIOS = (("limpio", MARGEN_LIMPIO), ("diferido", MARGEN_ENTRADA))
COLA_R = -1.5

CERRAR = "NO PASA: se cierra M-16, el 4.0 se queda con su razón escrita"
CANDIDATO_2027 = "CANDIDATO para marzo de 2027; validar hacia adelante antes de tocar nada"
DECIDE_EL_USUARIO = "INTERCAMBIO - decide el usuario; si no decide, se queda el 4.0"


def cartera(datos: Mapping[str, Any], margen: float, ratio: float) -> List[Operacion]:
    """Operaciones de todos los símbolos, ordenadas por fecha de SALIDA.

    Por salida y no por entrada: ``soportabilidad.medir`` lo exige y no
    reordena, porque una pérdida se sufre cuando se materializa.

    Args:
        datos: Velas y confluencias por símbolo.
        margen: Margen del límite del escenario.
        ratio: R:B a medir.

    Returns:
        La cartera en orden cronológico de salida.
    """
    params = parametros_de_produccion(
        ratio_riesgo_beneficio=ratio,
        modelo_de_llenado=True,
        margen_entrada=margen,
    )
    operaciones: List[Operacion] = []
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=CALENTAMIENTO,
        )
        operaciones.extend(resultado.operaciones)
    operaciones.sort(key=lambda op: (op.fecha_salida, op.simbolo))
    return operaciones


def percentil(valores: Sequence[float], fraccion: float) -> float:
    """Percentil por posición, sin interpolar; 0 con la lista vacía."""
    if not valores:
        return 0.0
    ordenados = sorted(valores)
    return ordenados[min(len(ordenados) - 1, int(len(ordenados) * fraccion))]


def en_r(operacion: Operacion) -> float:
    """Resultado en múltiplos del riesgo planificado (desde el peor llenado)."""
    referencia = operacion.precio_limite or operacion.precio_entrada
    riesgo = operacion.acciones * (referencia - operacion.stop)
    return operacion.pnl / riesgo if riesgo > 0 else 0.0


def atraviesa_reporte(operacion: Operacion, reacciones: FrozenSet[str]) -> bool:
    """``True`` si alguna sesión de reacción cae después de la entrada y no
    después de la salida: sostenerla expuso la posición a ese hueco."""
    return any(operacion.fecha_entrada < s <= operacion.fecha_salida for s in reacciones)


def extras(
    operaciones: Sequence[Operacion], reacciones: Mapping[str, FrozenSet[str]]
) -> Dict[str, float]:
    """Lo que se imprime sin decidir: plazo, cola, reportes y P&L."""
    dias = [
        (pd.Timestamp(op.fecha_salida) - pd.Timestamp(op.fecha_entrada)).days
        for op in operaciones
    ]
    rs = [en_r(op) for op in operaciones]
    cruzan = sum(
        1 for op in operaciones if atraviesa_reporte(op, reacciones.get(op.simbolo, frozenset()))
    )
    return {
        "ops": len(operaciones),
        "acierto": sum(1 for op in operaciones if op.ganadora) / len(operaciones)
        if operaciones else 0.0,
        "plazo_p50": percentil(dias, 0.50),
        "plazo_p90": percentil(dias, 0.90),
        "peor_r": min(rs) if rs else 0.0,
        "cola": sum(1 for r in rs if r <= COLA_R),
        "cruzan_reporte": cruzan / len(operaciones) if operaciones else 0.0,
        "pnl": sum(op.pnl for op in operaciones),
    }


def veredicto(
    referencia: List[Operacion], candidata: List[Operacion]
) -> Tuple[str, bool, List[str], List[str]]:
    """Barra de soportabilidad del candidato contra la referencia.

    Bandas solo cuando el candidato opera MENOS: el nulo es "operar menos al
    azar", y adelgazar no fabrica operaciones (M-23).

    Returns:
        Tupla ``(veredicto, con_bandas, mejoras, empeoramientos)``; las dos
        listas, con los nombres de las medidas que salieron de su banda.
    """
    con_bandas = 0 < len(candidata) < len(referencia)
    bandas = bandas_por_azar(referencia, len(candidata)) if con_bandas else None
    resultado, mejoras, empeoramientos = comparar(medir(referencia), medir(candidata), bandas)
    return resultado, con_bandas, mejoras, empeoramientos


def juzgar(veredictos: Sequence[str]) -> str:
    """Aplica el criterio aprobado a los veredictos de los cuatro cruces."""
    if any(v == NO_PASA for v in veredictos):
        return CERRAR
    if all(v in (PASA, INDISTINGUIBLE) for v in veredictos):
        return CANDIDATO_2027
    return DECIDE_EL_USUARIO


def reacciones_por_simbolo(
    reportes: Mapping[str, Sequence[Any]], datos: Mapping[str, Any]
) -> Dict[str, FrozenSet[str]]:
    """Sesiones de reacción de cada símbolo, contra sus propias velas."""
    resultado = {}
    for simbolo, (barras, _) in datos.items():
        fechas = [str(f)[:10] for f in barras["date"]]
        resultado[simbolo] = frozenset(
            s for s in (sesion_de_reaccion(r, fechas) for r in reportes.get(simbolo, []))
            if s is not None
        )
    return resultado


def _linea(nombre: str, e: Mapping[str, float], medidas: Any) -> str:
    return (
        f"    {nombre:8s} ops {e['ops']:5.0f}  acierto {e['acierto']:5.1%}  "
        f"P&L {e['pnl']:>13,.0f}  plazo p50/p90 {e['plazo_p50']:4.0f}/{e['plazo_p90']:4.0f} d  "
        f"peor {e['peor_r']:6.2f}R  cola {e['cola']:3.0f}  cruzan reporte {e['cruzan_reporte']:5.1%}\n"
        f"             caída {medidas.caida_maxima_pct:6.1%}  peor racha {medidas.peor_racha_operaciones} ops "
        f"/ ${medidas.peor_racha_dolares:,.0f} / {medidas.peor_racha_dias} d  "
        f"racha/op {medidas.racha_por_operacion:6.2%}  bajo el agua {medidas.dias_bajo_el_agua} d"
    )


def main(argv: List[str]) -> int:
    if len(argv) < 4:
        print(__doc__)
        return 1
    datos = cargar_datos(Path(argv[1]), Path(argv[2]), silencioso=True)
    reacciones = reacciones_por_simbolo(cargar(Path(argv[3])), datos)
    produccion = simbolos_de_produccion()

    print("=" * 110)
    print(f"R:B {CANDIDATO} CONTRA {REFERENCIA}  |  3/5, modelo de llenado, histórico completo")
    print("=" * 110)

    veredictos: List[str] = []
    for universo, simbolos in (("24 del estudio", set(datos)), ("8 de producción", produccion)):
        sub = {s: v for s, v in datos.items() if s in simbolos}
        for escenario, margen in ESCENARIOS:
            ref = cartera(sub, margen, REFERENCIA)
            cand = cartera(sub, margen, CANDIDATO)
            resultado, con_bandas, mejoras, empeoramientos = veredicto(ref, cand)
            veredictos.append(resultado)
            print(f"\n  {universo} | {escenario}  ({len(sub)} símbolos)")
            print(_linea(f"R:B {REFERENCIA}", extras(ref, reacciones), medir(ref)))
            print(_linea(f"R:B {CANDIDATO}", extras(cand, reacciones), medir(cand)))
            print(f"    veredicto: {resultado}" + ("" if con_bandas else "  (sin bandas: opera igual o más)"))
            print(f"      mejora: {', '.join(mejoras) or '-'}  |  empeora: {', '.join(empeoramientos) or '-'}")

    print("\n" + "=" * 110)
    print(f"VEREDICTO DEL CRITERIO APROBADO: {juzgar(veredictos)}")
    print("=" * 110)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
