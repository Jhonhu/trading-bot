#!/usr/bin/env python
"""¿Cuánto morderían las puertas de psicología al camino mecánico?

Por qué importa ahora, y no importaba hace una semana
-----------------------------------------------------
Las puertas de ``PsychologyChecker`` actúan **después de Claude**, y Claude
rechaza el 87,5% de las señales que califican: hoy casi nunca muerden. Pero el
24/10/2026 la decisión sobre la capa de Claude se ató al **camino mecánico** —el
paso 5 de la hoja de ruta—, y ese camino pasaría TODAS las señales que califican
por estas puertas. Y **el libro sombra no aplica ninguna** —``libro_sombra.py``
ni las menciona—: mide un camino mecánico sin puertas, que no es el que se
ejecutaría.

Las puertas, leídas de ``src/risk/psychology_checker.py``
---------------------------------------------------------
* **diaria**: bloquea si ya hay ``max_trades_per_day`` (2) entradas hoy.
* **semanal**: si ya hay ``max_trades_per_week`` (5) desde el lunes.
* **tras pérdida / ganancia**: si la última operación cerrada —de cualquier
  símbolo— cerró hace menos de 120 / 60 minutos.
* **FOMO**: si el precio actual subió ≥ ``fomo_price_surge_pct`` (5%) sobre
  ``tecnico.cierre_previo``, el cierre de la penúltima vela. En términos del
  estudio es **el retorno de la vela de señal**.

DEDUCCIÓN, antes de medir: con dos ciclos por semana y 2 por día, el máximo
semanal es 4, así que **la semanal de 5 no puede morder con los ciclos
automáticos**. Solo la alcanzarían entradas de ``/reanalizar`` manuales.

Los bloqueos de 60/120 minutos **no se pueden medir con velas diarias**. En el
modelo del estudio las entradas son a la apertura y ningún cierre ocurre en las
dos horas previas; en produccion solo podrían tocar al ciclo del viernes 15:00.

PREDICCIONES, DECLARADAS ANTES DE CORRER
----------------------------------------
* **FOMO: 2-5% de las operaciones**, e **INDISTINGUIBLE** de quitar el mismo
  número al azar —un día de +5% se parece a un hueco al alza, y los huecos al
  alza resultaron no anticipar nada (22/10/2026)—.
* **Tope diario: el que más muerde, 10-20% de las entradas**, porque las señales
  se agrupan en días de mercado amplio y con la cadencia real caen todas en lunes.

Cómo se simula el orden
-----------------------
Las entradas de un mismo día se procesan **en el orden de declaración de
``simbolos_habilitados()``**, que es el orden en que el ciclo de entrada los
recorre. Una entrada bloqueada no cuenta para los topes, igual que en produccion.

**Y los conteos son una COTA SUPERIOR de lo que se quita**, por el desplazamiento
medido dos veces en este proyecto: una entrada bloqueada deja el símbolo libre, y
en produccion entraría otra señal suya más adelante. Esta simulación no la
regenera.

Uso:
    python scripts/medir_puertas_de_psicologia.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.estudio import (  # noqa: E402
    CADENCIA_REAL,
    MARGEN_ENTRADA,
    cargar_datos,
    parametros_de_produccion,
    simbolos_de_produccion,
)
from src.backtest.replay import MotivoSalida, Operacion, repetir_senales  # noqa: E402
from src.backtest.soportabilidad import cabecera, comparar, fila, medir  # noqa: E402
from src.backtest.tolerancia import bandas_por_azar  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

# De config/risk_config.yaml -> psychology. Atados al YAML por
# `tests/test_medir_puertas_de_psicologia.py`.
MAX_POR_DIA = 2
MAX_POR_SEMANA = 5
FOMO_PCT = 5.0

DIARIA = "diaria"
SEMANAL = "semanal"
FOMO = "fomo"


def lunes_de(fecha: str) -> str:
    """Lunes de la semana de una fecha, como ``_inicio_semana_mercado``."""
    dia = date.fromisoformat(fecha[:10])
    return (dia - timedelta(days=dia.weekday())).isoformat()


def aplicar_puertas(
    entradas: Sequence[Tuple[str, str, Any]],
    orden: Dict[str, int],
    retorno_senal: Dict[int, float],
) -> Tuple[List[Any], Dict[str, List[Any]]]:
    """Pasa las entradas por las puertas, en el orden en que llegarían.

    Args:
        entradas: ``(fecha, simbolo, operacion)``. ``operacion`` es opaca.
        orden: Posición de cada símbolo en ``simbolos_habilitados()``.
        retorno_senal: ``{id(operacion): retorno de su vela de señal, en %}``.

    Returns:
        ``(aceptadas, {motivo: bloqueadas})``. Una entrada se atribuye al PRIMER
        bloqueo que la detiene, en el orden del checker: diaria, semanal, FOMO.
    """
    ordenadas = sorted(entradas, key=lambda e: (e[0][:10], orden.get(e[1], 99), e[1]))
    por_dia: Counter = Counter()
    por_semana: Counter = Counter()
    aceptadas: List[Any] = []
    bloqueadas: Dict[str, List[Any]] = {DIARIA: [], SEMANAL: [], FOMO: []}

    for fecha, _simbolo, operacion in ordenadas:
        dia, semana = fecha[:10], lunes_de(fecha)
        if por_dia[dia] >= MAX_POR_DIA:
            bloqueadas[DIARIA].append(operacion)
            continue
        if por_semana[semana] >= MAX_POR_SEMANA:
            bloqueadas[SEMANAL].append(operacion)
            continue
        if retorno_senal.get(id(operacion), 0.0) >= FOMO_PCT:
            bloqueadas[FOMO].append(operacion)
            continue
        aceptadas.append(operacion)
        por_dia[dia] += 1
        por_semana[semana] += 1
    return aceptadas, bloqueadas


def _tasa_target(operaciones: Sequence[Operacion]) -> Optional[float]:
    if not operaciones:
        return None
    return sum(1 for o in operaciones if o.motivo_salida is MotivoSalida.TARGET) / len(operaciones)


def _recorrer(
    datos: Dict[str, Any], cadencia: Optional[frozenset]
) -> Tuple[List[Tuple[str, str, Operacion]], Dict[int, float]]:
    """Corre produccion con modelo de llenado y devuelve entradas y retornos de señal."""
    params = parametros_de_produccion(
        deslizamiento=0.0,
        modelo_de_llenado=True,
        margen_entrada=MARGEN_ENTRADA,
        dias_de_evaluacion=cadencia,
    )
    entradas: List[Tuple[str, str, Operacion]] = []
    retornos: Dict[int, float] = {}
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )
        cierres = [float(c) for c in barras["close"]]
        posicion = {str(f)[:10]: i for i, f in enumerate(barras["date"])}
        for operacion in resultado.operaciones:
            fecha = str(operacion.fecha_entrada)[:10]
            entrada = posicion.get(fecha)
            if entrada is not None and entrada >= 2:
                senal = entrada - 1
                retornos[id(operacion)] = (cierres[senal] / cierres[senal - 1] - 1.0) * 100.0
            entradas.append((fecha, simbolo, operacion))
    return entradas, retornos


def carteras(
    entradas: Sequence[Tuple[str, str, Any]],
    orden: Dict[str, int],
    retorno_senal: Dict[int, float],
) -> Tuple[List[Any], List[Any], Dict[str, List[Any]]]:
    """Las dos carteras que se comparan, listas para ``soportabilidad.medir``.

    Las puertas se aplican en orden de LLEGADA (``aplicar_puertas``), pero lo
    que se mide va por SALIDA: ``medir`` lo exige y no reordena, y las bandas
    adelgazan conservando el orden que reciben. Hasta el 28/10/2026 las dos iban
    por ``fecha_entrada``, y los veredictos de M-46 salían de otro orden.

    Returns:
        ``(sin puertas, con puertas, {motivo: bloqueadas})``.
    """
    def clave(operacion: Any) -> Tuple[str, str]:
        return (str(operacion.fecha_salida), operacion.simbolo)

    base = sorted((e[2] for e in entradas), key=clave)
    aceptadas, bloqueadas = aplicar_puertas(entradas, orden, retorno_senal)
    aceptadas.sort(key=clave)
    return base, aceptadas, bloqueadas


def _imprimir(nombre: str, entradas: List[Tuple[str, str, Operacion]], retornos: Dict[int, float], orden: Dict[str, int]) -> None:
    base, aceptadas, bloqueadas = carteras(entradas, orden, retornos)

    print()
    print("-" * 92)
    print(f"  {nombre}")
    print("-" * 92)
    if not base:
        print("    sin operaciones")
        return

    fomo_puro = [o for o in base if retornos.get(id(o), 0.0) >= FOMO_PCT]
    print(f"    entradas del camino mecánico sin puertas: {len(base)}")
    print(f"    con la vela de señal ≥ +{FOMO_PCT:.0f}% (FOMO, sin contar las demás puertas): "
          f"{len(fomo_puro)} ({len(fomo_puro) / len(base):.1%})")
    print()
    print(f"    {'puerta':<10} {'bloquea':>8} {'% base':>8} {'target bloq':>12} {'target resto':>13}")
    for motivo in (DIARIA, SEMANAL, FOMO):
        lista = bloqueadas[motivo]
        t_bloq, t_resto = _tasa_target(lista), _tasa_target(aceptadas)
        print(
            f"    {motivo:<10} {len(lista):>8} {len(lista) / len(base):>8.1%} "
            f"{(f'{t_bloq:.1%}' if t_bloq is not None else 'n/d'):>12} "
            f"{(f'{t_resto:.1%}' if t_resto is not None else 'n/d'):>13}"
        )
    total = sum(len(v) for v in bloqueadas.values())
    print(f"    {'TOTAL':<10} {total:>8} {total / len(base):>8.1%}   -> quedan {len(aceptadas)}")
    print("    (cota SUPERIOR: una bloqueada libera el símbolo y en produccion")
    print("     entraría otra señal suya más adelante; aquí no se regenera)")

    if not aceptadas or len(aceptadas) >= len(base):
        return
    bandas = bandas_por_azar(base, len(aceptadas))
    veredicto, mejoras, empeoramientos = comparar(medir(base), medir(aceptadas), bandas)
    print()
    print("    " + cabecera())
    print("    " + fila("sin puertas", medir(base), None))
    print("    " + fila("con puertas", medir(aceptadas), veredicto))
    if mejoras:
        print(f"      MEJORA: {', '.join(mejoras)}")
    if empeoramientos:
        print(f"      EMPEORA: {', '.join(empeoramientos)}")
    if not mejoras and not empeoramientos:
        print("      ninguna medida cambia más que operar menos al azar")


def main(argv: List[str]) -> int:
    """Punto de entrada."""
    if len(argv) < 3:
        print(__doc__)
        return 1

    from src.config import load_config

    orden = {s: i for i, s in enumerate(load_config().simbolos_habilitados())}
    datos = cargar_datos(Path(argv[1]), Path(argv[2]), silencioso=True, simbolos=simbolos_de_produccion())
    if not datos:
        print("ERROR: no hay símbolos de produccion con velas y confluencia")
        return 1

    print()
    print("=" * 92)
    print("¿CUÁNTO MORDERÍAN LAS PUERTAS DE PSICOLOGÍA AL CAMINO MECÁNICO?")
    print("=" * 92)
    print(f"  símbolos de produccion: {len(datos)} | orden de llegada: {', '.join(sorted(orden, key=orden.get))}")
    print(f"  puertas: {MAX_POR_DIA}/día | {MAX_POR_SEMANA}/semana | FOMO ≥ +{FOMO_PCT:.0f}% sobre el cierre previo")

    for nombre, cadencia in (
        ("COTA ALTA — sin filtro de cadencia: entradas repartidas en 5 días", None),
        ("COTA BAJA — cadencia real: todas las entradas el lunes", CADENCIA_REAL),
    ):
        entradas, retornos = _recorrer(datos, cadencia)
        _imprimir(nombre, entradas, retornos, orden)

    print()
    print("CÓMO LEERLO, declarado antes de correr:")
    print("  - se predijo FOMO 2-5% e INDISTINGUIBLE, y el tope diario como el que")
    print("    más muerde, 10-20%.")
    print("  - la semanal NO puede morder con dos ciclos y 2/día (máximo 4 < 5);")
    print("    si aquí sale algo, es porque la cota alta reparte entradas en 5 días.")
    print("  - 'target bloq' contra 'target resto': si lo bloqueado acierta más, la")
    print("    puerta le cuesta ventaja al camino mecánico.")
    print("  - los bloqueos de 60/120 min no se pueden medir con velas diarias.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
