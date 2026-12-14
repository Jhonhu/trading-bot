#!/usr/bin/env python
"""¿El bot en vivo ve la misma confluencia que el estudio?

La discordancia, leída de la fuente el 24/10/2026
-------------------------------------------------
* **El estudio** precalcula cada vela con el **prefijo completo**
  (``precalcular_confluencia.precalcular``: ``barras.iloc[: indice + 1]``).
* **El bot en vivo** analiza lo que devuelve ``_obtener_historico``, con
  ``duracion: "6 M"`` heredada por todos los símbolos: **seis meses**, unas 126
  velas. El panorama, el ciclo de entrada y por tanto el libro sombra salen de ahí.

Y el proyecto **ya había medido que truncar importa**. El docstring de
``precalcular_confluencia.py`` dice que una ventana de 250 o 500 velas *"da entre
0,09% y 0,18% de velas con confluencia distinta"*, y por eso el estudio paga el
prefijo completo. Pero la ventana que usa produccion —126— es **la mitad** de la
que ya daba diferencias, y nunca se midió.

Un detalle de ese docstring impide predecirlo con la matemática del suavizado:
**la ventana de 500 no salía mejor que la de 250.** Si fuera solo la convergencia
del RSI y el MACD, duplicar la ventana la reduciría en órdenes de magnitud. Que no
lo haga dice que hay otro componente sin explicar. Por eso se mide directamente.

Qué se mide
-----------
Para cada vela de cada símbolo, la confluencia sobre **la ventana que el bot
tendría ese día** —seis meses CALENDARIO hacia atrás, que es como IB interpreta
``"6 M"``, no un número fijo de velas— contra la precalculada del estudio. Lo que
importa no es cuántas velas difieren sino **cuántas cambian de veredicto en el
umbral**: una señal que califica en vivo y no en el estudio, o al revés.

PREDICCIÓN, DECLARADA ANTES DE CORRER
-------------------------------------
Más velas distintas que el 0,09-0,18% de la ventana de 250 —del orden de unas
décimas por ciento— y cambios de veredicto en el umbral en una fracción de eso.
**Si los cambios de veredicto pasan del ~1% de las señales que califican**, el
estudio mide un conjunto de señales materialmente distinto del que ve el bot.

Lo que NO mide
--------------
**La vela parcial de hoy.** En sesión, IB probablemente devuelve también la vela
del día en curso, incompleta, y el ciclo del viernes a las 15:00 la vería. Eso es
otra discordancia, quizá mayor, y este script no la toca: los datos históricos
solo tienen velas cerradas.

Uso:
    python scripts/medir_ventana_de_confluencia.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import logging
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analysis.technical import TechnicalAnalyzer  # noqa: E402
from src.backtest.estudio import (  # noqa: E402
    CONFLUENCIA_MINIMA,
    cargar_datos,
    simbolos_de_produccion,
)
from src.config import load_config  # noqa: E402

# La duracion que hereda cada simbolo en config/symbols_config.yaml. Atada al
# YAML por `tests/test_medir_ventana_de_confluencia.py`.
MESES_DE_VENTANA = 6


def inicio_de_ventana(indice: int, fechas: pd.Series, meses: int = MESES_DE_VENTANA) -> int:
    """Primer índice de la ventana que el bot tendría el día ``indice``.

    **Por calendario y no por número de velas**, porque IB interpreta ``"6 M"``
    como seis meses hacia atrás: un semestre con festivos trae menos velas que
    otro. Fijar 126 sería medir una ventana que el bot no usa.

    Args:
        indice: Índice de la vela evaluada.
        fechas: Columna de fechas como ``Timestamp``.
        meses: Meses hacia atrás.

    Returns:
        El índice de la primera vela posterior al corte.
    """
    corte = fechas.iloc[indice] - pd.DateOffset(months=meses)
    return int(fechas.searchsorted(corte, side="right"))


@dataclass
class Comparacion:
    """Lo que se acumula al comparar las dos confluencias.

    Attributes:
        comparadas: Velas con las dos confluencias definidas.
        distintas: Velas donde el número de indicadores alcistas difiere.
        califica_solo_en_vivo: Señales que el bot vería y el estudio no.
        califica_solo_en_estudio: Señales que el estudio cuenta y el bot no vería.
        califican_en_estudio: Señales que califican en el estudio, el denominador
            de lo que importa.
        sin_dato_en_vivo: Velas con dato en el estudio y sin él en la ventana.
        diferencias: Reparto de ``vivo - estudio``.
        velas_por_ventana: Tamaños de ventana observados.
    """

    comparadas: int = 0
    distintas: int = 0
    califica_solo_en_vivo: int = 0
    califica_solo_en_estudio: int = 0
    califican_en_estudio: int = 0
    sin_dato_en_vivo: int = 0
    diferencias: Counter = field(default_factory=Counter)
    velas_por_ventana: List[int] = field(default_factory=list)

    def registrar(self, estudio: Optional[int], vivo: Optional[int]) -> None:
        """Acumula una vela.

        Args:
            estudio: Confluencia con el prefijo completo.
            vivo: Confluencia con la ventana de produccion.
        """
        if estudio is None:
            return
        if vivo is None:
            self.sin_dato_en_vivo += 1
            return
        self.comparadas += 1
        en_estudio = estudio >= CONFLUENCIA_MINIMA
        en_vivo = vivo >= CONFLUENCIA_MINIMA
        if en_estudio:
            self.califican_en_estudio += 1
        if vivo != estudio:
            self.distintas += 1
            self.diferencias[vivo - estudio] += 1
        if en_vivo and not en_estudio:
            self.califica_solo_en_vivo += 1
        if en_estudio and not en_vivo:
            self.califica_solo_en_estudio += 1


def comparar_simbolo(
    simbolo: str,
    barras: pd.DataFrame,
    confluencias: Dict[int, Optional[int]],
    analizador: TechnicalAnalyzer,
    acumulado: Comparacion,
) -> None:
    """Compara vela a vela un símbolo.

    Solo desde que hay seis meses completos de historia: antes, la ventana del
    bot y el prefijo serían la misma cosa y la comparación inflaría el acuerdo.
    """
    fechas = pd.to_datetime(barras["date"].astype(str).str[:10])
    primero = int(fechas.searchsorted(fechas.iloc[0] + pd.DateOffset(months=MESES_DE_VENTANA)))
    for indice in range(primero, len(barras)):
        desde = inicio_de_ventana(indice, fechas)
        acumulado.velas_por_ventana.append(indice + 1 - desde)
        analisis = analizador.analizar(simbolo, barras.iloc[desde : indice + 1])
        vivo = analisis.indicadores_alcistas if analisis else None
        estudio = confluencias.get(indice)
        acumulado.registrar(None if estudio is None else int(estudio), vivo)


def _pct(parte: int, todo: int) -> str:
    return f"{parte / todo:.2%}" if todo else "n/d"


def imprimir(nombre: str, c: Comparacion) -> None:
    """Imprime un bloque de resultados."""
    print()
    print(f"  {nombre}")
    if not c.comparadas:
        print("    sin velas comparables")
        return
    tamanos = sorted(c.velas_por_ventana)
    print(
        f"    velas por ventana de 6 M: min {tamanos[0]} | mediana "
        f"{tamanos[len(tamanos) // 2]} | max {tamanos[-1]}"
    )
    print(f"    velas comparadas: {c.comparadas}")
    print(f"    confluencia distinta: {c.distintas} ({_pct(c.distintas, c.comparadas)})")
    if c.diferencias:
        reparto = ", ".join(f"{k:+d}: {v}" for k, v in sorted(c.diferencias.items()))
        print(f"      reparto de vivo - estudio: {reparto}")
    print(f"    señales que califican en el estudio: {c.califican_en_estudio}")
    print(
        f"    CAMBIAN DE VEREDICTO en el umbral {CONFLUENCIA_MINIMA}/5: "
        f"{c.califica_solo_en_vivo + c.califica_solo_en_estudio} "
        f"({_pct(c.califica_solo_en_vivo + c.califica_solo_en_estudio, c.califican_en_estudio)}"
        f" de las que califican)"
    )
    print(f"      califica solo en vivo (el bot ve, el estudio no): {c.califica_solo_en_vivo}")
    print(f"      califica solo en el estudio (el estudio cuenta, el bot no ve): {c.califica_solo_en_estudio}")
    if c.sin_dato_en_vivo:
        print(f"    sin dato con la ventana de vivo: {c.sin_dato_en_vivo}")


def main(argv: List[str]) -> int:
    """Punto de entrada."""
    if len(argv) < 3:
        print(__doc__)
        return 1

    logging.getLogger("src.analysis.technical").setLevel(logging.CRITICAL)
    config = load_config()
    datos = cargar_datos(Path(argv[1]), Path(argv[2]), silencioso=True)
    if not datos:
        print("ERROR: no hay símbolos con velas y confluencia")
        return 1
    operables = simbolos_de_produccion()

    print()
    print("=" * 86)
    print("¿EL BOT EN VIVO VE LA MISMA CONFLUENCIA QUE EL ESTUDIO?")
    print("=" * 86)
    print("  estudio: prefijo completo | vivo: seis meses CALENDARIO hacia atrás")
    print(f"  símbolos: {len(datos)} ({len(operables & set(datos))} operables)")

    todos, solo_operables = Comparacion(), Comparacion()
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        # La misma plantilla que usa precalcular_confluencia, para que la unica
        # diferencia entre los dos lados sea la ventana.
        plantilla = simbolo if simbolo in ("NVDA", "TTWO") else "NVDA"
        analizador = TechnicalAnalyzer(config.symbol_config(plantilla))
        propio = Comparacion()
        comparar_simbolo(simbolo, barras, confluencias, analizador, propio)
        for destino in (todos,) + ((solo_operables,) if simbolo in operables else ()):
            destino.comparadas += propio.comparadas
            destino.distintas += propio.distintas
            destino.califica_solo_en_vivo += propio.califica_solo_en_vivo
            destino.califica_solo_en_estudio += propio.califica_solo_en_estudio
            destino.califican_en_estudio += propio.califican_en_estudio
            destino.sin_dato_en_vivo += propio.sin_dato_en_vivo
            destino.diferencias.update(propio.diferencias)
            destino.velas_por_ventana.extend(propio.velas_por_ventana)
        print(
            f"    {simbolo:<6} distintas {_pct(propio.distintas, propio.comparadas):>7} | "
            f"cambian de veredicto {propio.califica_solo_en_vivo + propio.califica_solo_en_estudio}",
            flush=True,
        )

    imprimir("LOS 24 SÍMBOLOS DEL ESTUDIO", todos)
    imprimir("SOLO LOS OPERABLES", solo_operables)

    print()
    print("CÓMO LEERLO, declarado antes de correr:")
    print("  - se predijeron más velas distintas que el 0,09-0,18% de la ventana")
    print("    de 250, y cambios de veredicto en una fracción de eso.")
    print("  - lo que importa es CAMBIAN DE VEREDICTO, no 'distinta': un 3 que")
    print("    pasa a 4 no cambia ninguna decisión; un 3 que pasa a 2, sí.")
    print("  - si pasan del ~1% de las que califican, el estudio mide señales")
    print("    materialmente distintas de las que ve el bot.")
    print()
    print("NO incluye la vela parcial del día en curso, que el ciclo del viernes a")
    print("las 15:00 probablemente ve. Es otra discordancia, sin medir.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
