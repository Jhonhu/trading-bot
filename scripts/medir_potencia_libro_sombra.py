#!/usr/bin/env python
"""¿Puede el libro sombra demostrar ventaja en marzo de 2027?

La pregunta
-----------
La barra de ventaja del libro sombra es **30 cerradas Y 122 sesiones** (CLAUDE.md
§6), y de ella cuelgan la decisión sobre la capa de Claude y el paso 5. Con R:B
4.0 el sistema gana si acierta más del ~20%, y el estudio dice ~28%: con 30
operaciones el error estándar de esa tasa es de unos 8 puntos. La sospecha
(revisión del 26/10/2026) es que marzo solo podrá **descartar** que el sistema
vaya mucho peor que el estudio, no **demostrar** que gana.

El método: revivir marzo cientos de veces
-----------------------------------------
El **gemelo** del libro —sus reglas exactas, sacadas del código el 26/10/2026—
se corre sobre los 10 años. Después se toman ventanas de ``L`` sesiones,
empezando una cada ~mes, y en cada una se cuenta **solo lo que el libro vería
al final de la ventana**: operaciones que ENTRARON dentro y ya CERRARON. Las
ganadoras lentas que no cerraron quedan fuera, igual que en el libro real —es
el sesgo "lo rápido cierra primero" de §6—.

**Potencia** = fracción de ventanas cuyo resultado medio en R es positivo con
significancia unilateral del 5% (t >= 1,645), **sabiendo que el sistema sí
tiene la ventaja del estudio**. Es optimista: supone que el futuro se parece a
los diez años medidos.

Las reglas del gemelo
---------------------
16 símbolos declarados; evaluación diaria con vela CERRADA; entrada límite a
cierre x 1,006 en la vela siguiente con modelo de llenado; 2 ATR, banda 1,5-8%,
R:B 4.0; plazo 250 sesiones; resultado BRUTO (sin comisión ni deslizamiento);
R = (salida - entrada) / (entrada - stop), la definición de
``OperacionSombra.riesgo_asumido``.

PREDICCIÓN, DECLARADA ANTES DE CORRER (26/10/2026)
-------------------------------------------------
16 símbolos, 122 sesiones: mediana de ~35 cerradas, **potencia ~25%**, tasa de
acierto sesgada por debajo del 28%. Para el 80% de potencia harían falta ~2 años.

Uso:
    python scripts/medir_potencia_libro_sombra.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import dataclasses
import math
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from src.backtest.estudio import (  # noqa: E402
    CALENTAMIENTO,
    MARGEN_ENTRADA,
    cargar_datos,
    parametros_de_produccion,
    simbolos_de_produccion,
)
from src.backtest.replay import Operacion, ParametrosReplay, repetir_senales  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

PLAZO_DEL_LIBRO = 250  # risk_config.yaml: libro_sombra.max_holding_sessions
LARGOS = (122, 250, 500)
PASO = 21  # una ventana nueva cada ~mes de sesiones
T_UNILATERAL_5 = 1.645
Z_POTENCIA_80 = 0.8416


def parametros_gemelo() -> ParametrosReplay:
    """Las reglas del libro sombra: producción, pero bruto y con su plazo."""
    return dataclasses.replace(
        parametros_de_produccion(
            deslizamiento=0.0, modelo_de_llenado=True, margen_entrada=MARGEN_ENTRADA
        ),
        deslizamiento_salida_pct=0.0,
        comision_por_accion=0.0,
        maximo_velas_en_posicion=PLAZO_DEL_LIBRO,
    )


def simbolos_declarados(ruta: Path = RAIZ / "config" / "symbols_config.yaml") -> frozenset:
    """Los 16 que vigila el panorama, y con él el libro sombra."""
    return frozenset(yaml.safe_load(ruta.read_text(encoding="utf-8"))["symbols"])


def r_bruto(operacion: Operacion) -> float:
    """Resultado en R como lo mide el libro: sobre el precio de LLENADO."""
    riesgo = operacion.precio_entrada - operacion.stop
    return (operacion.precio_salida - operacion.precio_entrada) / riesgo if riesgo > 0 else 0.0


def ventanas(sesiones: Sequence[str], largo: int, paso: int = PASO) -> List[Tuple[str, str]]:
    """Ventanas ``(inicio, fin)`` de ``largo`` sesiones, una cada ``paso``."""
    return [
        (sesiones[i], sesiones[i + largo - 1])
        for i in range(0, len(sesiones) - largo + 1, paso)
    ]


def lo_que_veria_el_libro(
    operaciones: Sequence[Operacion], inicio: str, fin: str
) -> List[float]:
    """R de las operaciones que ENTRARON en la ventana y ya CERRARON en ella."""
    return [
        r_bruto(op)
        for op in operaciones
        if inicio <= op.fecha_entrada[:10] <= fin and op.fecha_salida[:10] <= fin
    ]


def estadistico_t(rs: Sequence[float]) -> Optional[float]:
    """t de una muestra contra media cero; ``None`` si no se puede calcular."""
    if len(rs) < 2:
        return None
    desviacion = statistics.stdev(rs)
    if desviacion == 0:
        return None
    return statistics.mean(rs) / (desviacion / math.sqrt(len(rs)))


def percentil(valores: Sequence[float], fraccion: float) -> float:
    """Percentil por posición, sin interpolar."""
    ordenados = sorted(valores)
    return ordenados[min(len(ordenados) - 1, int(fraccion * len(ordenados)))]


def n_para_potencia_80(media: float, desviacion: float) -> Optional[int]:
    """Operaciones necesarias para detectar ``media`` con potencia 80%, alfa 5%."""
    if media <= 0:
        return None
    return math.ceil(((T_UNILATERAL_5 + Z_POTENCIA_80) * desviacion / media) ** 2)


def resumir(
    operaciones: Sequence[Operacion], sesiones: Sequence[str], largo: int
) -> Dict[str, Any]:
    """Distribución de lo que el libro vería, sobre todas las ventanas."""
    filas = []
    for inicio, fin in ventanas(sesiones, largo):
        rs = lo_que_veria_el_libro(operaciones, inicio, fin)
        t = estadistico_t(rs)
        filas.append(
            {
                "n": len(rs),
                "acierto": sum(1 for r in rs if r > 0) / len(rs) if rs else 0.0,
                "media": statistics.mean(rs) if rs else 0.0,
                "significativa": t is not None and t >= T_UNILATERAL_5,
                "positiva": bool(rs) and statistics.mean(rs) > 0,
            }
        )
    return {
        "ventanas": len(filas),
        "n": [percentil([f["n"] for f in filas], p) for p in (0.1, 0.5, 0.9)],
        "bajo_30": sum(1 for f in filas if f["n"] < 30) / len(filas),
        "acierto": [percentil([f["acierto"] for f in filas], p) for p in (0.05, 0.5, 0.95)],
        "media": [percentil([f["media"] for f in filas], p) for p in (0.05, 0.5, 0.95)],
        "potencia": sum(1 for f in filas if f["significativa"]) / len(filas),
        "positiva": sum(1 for f in filas if f["positiva"]) / len(filas),
    }


def gemelo(datos: Mapping[str, Any], simbolos: frozenset) -> List[Operacion]:
    """Operaciones del gemelo sobre ``simbolos``, en orden de entrada."""
    params = parametros_gemelo()
    operaciones: List[Operacion] = []
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        if simbolo not in simbolos:
            continue
        operaciones.extend(
            repetir_senales(
                simbolo=simbolo,
                barras=barras,
                analizador=VentanaAnalizador(confluencias, desplazamiento=0),
                params=params,
                desde_indice=CALENTAMIENTO,
            ).operaciones
        )
    operaciones.sort(key=lambda op: op.fecha_entrada)
    return operaciones


def main(argv: List[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 1
    import pandas as pd

    datos = cargar_datos(Path(argv[1]), Path(argv[2]), silencioso=True)
    sesiones = sorted(
        {f for barras, _ in datos.values()
         for f in pd.to_datetime(barras["date"]).dt.strftime("%Y-%m-%d")}
    )[CALENTAMIENTO:]

    universos = (
        ("16 del libro", simbolos_declarados()),
        ("24 del estudio", frozenset(datos)),
        ("8 de producción", simbolos_de_produccion()),
    )
    print("=" * 100)
    print("¿PUEDE EL LIBRO SOMBRA DEMOSTRAR VENTAJA?  gemelo del libro, ventanas cada ~mes")
    print("=" * 100)
    for nombre, simbolos in universos:
        ops = gemelo(datos, simbolos & frozenset(datos))
        rs = [r_bruto(op) for op in ops]
        media, desviacion = statistics.mean(rs), statistics.stdev(rs)
        acierto = sum(1 for r in rs if r > 0) / len(rs)
        anios = (pd.Timestamp(sesiones[-1]) - pd.Timestamp(sesiones[0])).days / 365.25
        print(f"\n  {nombre}: {len(ops)} ops en {anios:.1f} años ({len(ops) / anios / 12:.1f}/mes) | "
              f"VERDAD del estudio: acierto {acierto:.1%}, media {media:+.3f}R, desv {desviacion:.2f}R | "
              f"n para potencia 80%: {n_para_potencia_80(media, desviacion)}")
        for largo in LARGOS:
            r = resumir(ops, sesiones, largo)
            print(
                f"    {largo:3d} sesiones ({r['ventanas']:3d} ventanas): cerradas p10/p50/p90 "
                f"{r['n'][0]:3d}/{r['n'][1]:3d}/{r['n'][2]:3d} (bajo 30: {r['bajo_30']:.0%}) | "
                f"acierto p5/p50/p95 {r['acierto'][0]:.0%}/{r['acierto'][1]:.0%}/{r['acierto'][2]:.0%} | "
                f"media R p5/p50/p95 {r['media'][0]:+.2f}/{r['media'][1]:+.2f}/{r['media'][2]:+.2f} | "
                f"POTENCIA {r['potencia']:.0%} | media>0 {r['positiva']:.0%}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
