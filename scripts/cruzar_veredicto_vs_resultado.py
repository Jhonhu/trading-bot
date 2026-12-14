#!/usr/bin/env python
"""Contesta si los rechazos de Claude evitan pérdidas o destruyen ganadores.

Es la pregunta abierta del sistema entero. Claude rechaza el 82% de las señales
que pasan el filtro mecánico, y eso puede ser (a) criterio valioso o (b) el
destructor de la única ventaja que tenemos medida. Nadie lo sabe, y mientras no
se sepa el bot opera una estrategia **sin** evidencia mientras tiene en la banca
la que **sí** la tiene.

## Por qué no se cruza contra el libro sombra

Era el diseño obvio y no funciona. El libro mantiene **una operación viva por
símbolo** —replica la prevención de apilamiento— y Claude evalúa cada símbolo
dos veces por semana. Así que solo emparejaría el PRIMER veredicto de cada
operación: con 16 símbolos, unas 20-30 parejas al año. No llegaría a concluir
nunca.

## Lo que hace en su lugar

Para cada veredicto de Claude, calcula el **contrafactual mecánico desde esa
misma fecha** sobre las velas históricas, que IB entrega gratis. Eso empareja el
**100%** de los veredictos, y la única espera es que la operación se resuelva.

La regla del contrafactual es la del estudio walk-forward, reutilizada y no
reimplementada: entrada en la apertura de la vela siguiente, stop de 2×ATR
recortado a la banda, target por ratio, y ``resolver_salida`` con sus huecos.

## Qué mira, y la cifra que decide

La comparación central es el **resultado por dólar de riesgo asumido**, no el
P&L. Normaliza tamaños y símbolos, así que compara decisiones y no posiciones.

* Si los ``ESPERAR`` de Claude habrían perdido más que sus ``COMPRAR``, el filtro
  aporta y se queda.
* Si habrían ganado más, Claude está **invertido**: rechaza justo lo bueno.
* Si no se distinguen, es un sello de goma caro y se quita del camino de entrada.

## Un control accidental que salió al probarlo

Con veredictos ALEATORIOS sobre fechas al azar, las dos ramas dan el mismo
acierto —la prueba de que el script no inventa discriminación— y un R medio de
−0,08 a −0,14. El mismo stop y el mismo ratio sobre fechas de confluencia ≥3
dieron ≈ +0,13R (``scripts/medir_dolor_esperado.py``, 1.342 operaciones).

Entrar al azar pierde; entrar con el filtro gana. Es sugerente de que el umbral
3/5 hace trabajo real, no concluyente: una sola extracción aleatoria pequeña no
es un grupo de control diseñado.

## Lo que NO prueba

Nada, todavía. Los eventos ``analisis_de_entrada`` empezaron el 27/09/2026 y una
operación con ratio 4:1 tarda una mediana de 23 sesiones en resolverse, con p90
de 122. Antes de ~30 veredictos resueltos por grupo esto no distingue una
diferencia real del azar, y el script lo dice en pantalla.

Uso:
    python scripts/cruzar_veredicto_vs_resultado.py <journal.jsonl> <dir-velas>
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analysis.technical import calcular_atr
from src.backtest.replay import MotivoSalida, ParametrosReplay, calcular_niveles, resolver_salida

# La configuración de producción, declarada ENTERA. Confiar en los defectos de
# ParametrosReplay es lo que hizo falsa la primera versión de
# scripts/medir_dolor_esperado.py: su tope de plazo son 60 velas y su riesgo por
# operación el 2%, y ninguno de los dos es lo que gobierna hoy.
CONFLUENCIA_MINIMA = 3
PARAMS = ParametrosReplay(
    confluencia_minima=CONFLUENCIA_MINIMA,
    ratio_riesgo_beneficio=4.0,
    multiplo_atr_stop=2.0,
    distancia_stop_minima_pct=0.015,
    distancia_stop_maxima_pct=0.08,
    comision_por_accion=0.005,
    deslizamiento_pct=0.006,  # dato diferido, que es el de esta cuenta
    riesgo_por_operacion=0.005,
    maximo_velas_en_posicion=100_000,  # sin tope, como el estudio
    patrimonio_inicial=1_000_000.0,
    periodo_atr=14,
)

# Veredictos resueltos mínimos por grupo antes de que las cifras signifiquen
# algo. Por debajo, la diferencia entre dos grupos es ruido.
MINIMO_PARA_CONCLUIR = 30


class Contrafactual:
    """Lo que la regla mecánica habría logrado desde una fecha dada."""

    def __init__(self, motivo: Optional[MotivoSalida], pnl_por_riesgo: Optional[float]) -> None:
        """Inicializa el contrafactual.

        Args:
            motivo: Qué cerró la operación, o ``None`` si no se resolvió.
            pnl_por_riesgo: Resultado en múltiplos del riesgo asumido.
        """
        self.motivo = motivo
        self.pnl_por_riesgo = pnl_por_riesgo

    @property
    def resuelto(self) -> bool:
        """``True`` si las velas disponibles alcanzaron a cerrarla."""
        return self.motivo is not None


def cargar_velas(dir_velas: Path) -> Dict[str, pd.DataFrame]:
    """Carga los CSV de velas por símbolo.

    Args:
        dir_velas: Directorio con un CSV por símbolo.

    Returns:
        Mapa ``{simbolo: velas}``.
    """
    return {
        archivo.stem: pd.read_csv(archivo) for archivo in sorted(dir_velas.glob("*.csv"))
    }


def veredictos(ruta: Path) -> List[Dict[str, Any]]:
    """Lee de la bitácora los análisis de entrada comparables.

    Se descartan, y cada exclusión tiene su motivo:

    * los que no llamaron a Claude: no hay veredicto que juzgar;
    * los de tipo ``estado_actual``: son sobre una posición ya abierta, no una
      decisión de entrada;
    * los de confluencia por debajo del mínimo: ahí la regla mecánica tampoco
      entraría, así que no hay contrafactual contra el que comparar.

    Args:
        ruta: Ruta al ``trade_journal.jsonl``.

    Returns:
        Lista de diccionarios con ``simbolo``, ``fecha``, ``confluencia`` y
        ``veredicto``.
    """
    comparables: List[Dict[str, Any]] = []
    descartes: collections.Counter = collections.Counter()

    with ruta.open(encoding="utf-8") as archivo:
        for linea in archivo:
            try:
                evento = json.loads(linea)
            except json.JSONDecodeError:
                descartes["línea ilegible"] += 1
                continue

            if evento.get("tipo") != "analisis_de_entrada":
                continue

            detalle = evento.get("detalle", {})
            if not detalle.get("hubo_llamada_ia"):
                descartes["sin llamada a Claude"] += 1
                continue
            if detalle.get("tipo_recomendacion") == "estado_actual":
                descartes["sobre posición abierta"] += 1
                continue

            confluencia = detalle.get("confluencia")
            if confluencia is None or int(confluencia) < CONFLUENCIA_MINIMA:
                descartes["confluencia bajo el mínimo"] += 1
                continue

            comparables.append(
                {
                    "simbolo": evento.get("simbolo", ""),
                    "fecha": evento.get("fecha_mercado", ""),
                    "confluencia": int(confluencia),
                    "veredicto": str(detalle.get("veredicto_ia", "desconocido")),
                }
            )

    if descartes:
        print("Descartados:")
        for motivo, cuantos in descartes.most_common():
            print(f"  {motivo}: {cuantos}")
        print()

    return comparables


def contrafactual(velas: pd.DataFrame, fecha: str) -> Optional[Contrafactual]:
    """Calcula qué habría logrado la regla mecánica entrando tras esa fecha.

    Entra en la apertura de la vela SIGUIENTE a la de la señal, igual que
    ``replay.repetir_senales`` (``indice_entrada = indice + 1``). Juzgar la
    entrada contra la vela de la propia señal usaría precios que pudieron
    ocurrir antes de que la señal existiera.

    Args:
        velas: Histórico del símbolo, con ``date, open, high, low, close``.
        fecha: Fecha de mercado del veredicto, ``YYYY-MM-DD``.

    Returns:
        El contrafactual, o ``None`` si la fecha no está en el histórico o no
        hay vela siguiente.
    """
    fechas = [str(pd.Timestamp(valor).date()) for valor in velas["date"]]
    if fecha not in fechas:
        return None

    indice = fechas.index(fecha)
    entrada = indice + 1
    if entrada >= len(velas):
        return None  # la señal es de hoy: no hay vela de entrada todavía

    atr_serie = calcular_atr(velas, PARAMS.periodo_atr)
    atr = float(atr_serie.iloc[indice])
    if atr != atr or atr <= 0:  # (atr != atr) descarta NaN
        return None

    precio = float(velas.iloc[entrada]["open"]) * (1.0 + PARAMS.deslizamiento_pct)
    stop, target = calcular_niveles(precio, atr, PARAMS)
    riesgo_por_accion = precio - stop
    if riesgo_por_accion <= 0:
        return None

    salida = resolver_salida(velas, entrada, stop, target, PARAMS.maximo_velas_en_posicion)
    if salida is None:
        return Contrafactual(None, None)

    _, precio_salida, motivo = salida
    if motivo is MotivoSalida.STOP:
        # Un stop se convierte en orden a mercado al tocarse. El mismo
        # deslizamiento de salida que aplica el simulador.
        precio_salida *= 1.0 - PARAMS.deslizamiento_pct

    return Contrafactual(motivo, (precio_salida - precio) / riesgo_por_accion)


def reportar(filas: List[Tuple[Dict[str, Any], Contrafactual]]) -> None:
    """Imprime la comparación por veredicto.

    Args:
        filas: Pares ``(veredicto, contrafactual)``.
    """
    por_veredicto: Dict[str, List[Contrafactual]] = collections.defaultdict(list)
    for registro, resultado in filas:
        por_veredicto[registro["veredicto"]].append(resultado)

    print("=" * 72)
    print("VEREDICTO DE CLAUDE  vs  LO QUE LA REGLA MECÁNICA HABRÍA LOGRADO")
    print("=" * 72)
    print(f"{'veredicto':<12} {'n':>4} {'resuelt':>8} {'target':>7} {'stop':>6} "
          f"{'acierto':>8} {'R medio':>9}")

    concluyente = True
    for veredicto, resultados in sorted(por_veredicto.items()):
        resueltos = [r for r in resultados if r.resuelto]
        objetivos = sum(1 for r in resueltos if r.motivo is MotivoSalida.TARGET)
        stops = sum(1 for r in resueltos if r.motivo is MotivoSalida.STOP)
        decididos = objetivos + stops
        acierto = f"{objetivos / decididos:.1%}" if decididos else "—"
        erres = [r.pnl_por_riesgo for r in resueltos if r.pnl_por_riesgo is not None]
        medio = f"{sum(erres) / len(erres):+.2f}R" if erres else "—"

        print(
            f"{veredicto:<12} {len(resultados):>4} {len(resueltos):>8} "
            f"{objetivos:>7} {stops:>6} {acierto:>8} {medio:>9}"
        )
        if len(resueltos) < MINIMO_PARA_CONCLUIR:
            concluyente = False

    print()
    print("'R medio' es el resultado en múltiplos del riesgo asumido. Normaliza")
    print("tamaños y símbolos, así que compara DECISIONES y no posiciones.")
    print()

    esperar = [r for r in por_veredicto.get("ESPERAR", []) if r.pnl_por_riesgo is not None]
    comprar = [r for r in por_veredicto.get("COMPRAR", []) if r.pnl_por_riesgo is not None]

    if esperar and comprar:
        r_esperar = sum(x.pnl_por_riesgo for x in esperar) / len(esperar)
        r_comprar = sum(x.pnl_por_riesgo for x in comprar) / len(comprar)
        print(f"Lo que Claude RECHAZÓ habría dado {r_esperar:+.2f}R de media.")
        print(f"Lo que Claude APROBÓ   habría dado {r_comprar:+.2f}R de media.")
        print()
        if r_esperar > r_comprar:
            print("⚠ LECTURA PRELIMINAR: Claude estaría INVERTIDO — rechazando")
            print("  justo lo que mejor habría salido.")
        else:
            print("Lectura preliminar: los rechazos de Claude evitan las peores.")
    else:
        print("Todavía no hay los dos grupos resueltos; nada que comparar.")

    if not concluyente:
        print()
        print(f"⚠ MUESTRA INSUFICIENTE. Hacen falta {MINIMO_PARA_CONCLUIR} veredictos")
        print("  RESUELTOS por grupo. Por debajo, la diferencia entre grupos es ruido.")
        print("  Con ratio 4:1 una operación tarda una mediana de 23 sesiones en")
        print("  resolverse, y el p90 son 122. Esto es cuestión de meses.")
    print("=" * 72)


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    if len(argv) < 3:
        print(__doc__)
        return 1

    ruta_journal, dir_velas = Path(argv[1]), Path(argv[2])
    if not ruta_journal.exists():
        print(f"No existe {ruta_journal}")
        return 1

    registros = veredictos(ruta_journal)
    if not registros:
        print("La bitácora no tiene análisis de entrada comparables todavía.")
        return 0

    velas = cargar_velas(dir_velas)
    print(f"{len(registros)} veredictos comparables, {len(velas)} símbolos con velas.\n")

    filas: List[Tuple[Dict[str, Any], Contrafactual]] = []
    sin_velas: collections.Counter = collections.Counter()

    for registro in registros:
        marco = velas.get(registro["simbolo"])
        if marco is None:
            sin_velas[registro["simbolo"]] += 1
            continue
        resultado = contrafactual(marco, registro["fecha"])
        if resultado is None:
            sin_velas[f"{registro['simbolo']} (fecha fuera del histórico)"] += 1
            continue
        filas.append((registro, resultado))

    if sin_velas:
        print("Sin contrafactual calculable:")
        for clave, cuantos in sin_velas.most_common():
            print(f"  {clave}: {cuantos}")
        print()

    if not filas:
        print("Ningún veredicto pudo cruzarse con velas. ¿Está el directorio al día?")
        return 0

    reportar(filas)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
