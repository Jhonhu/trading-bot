#!/usr/bin/env python
"""Mide la regla del hueco a la baja con la barra de soportabilidad.

La regla, derivada el 20/10/2026 y no elegida
---------------------------------------------
El validador comprueba que el stop esté entre el 1,5% y el 8% **de la
referencia**. Pero el llenado puede llegar muy por debajo del límite —un hueco a
la baja en la apertura— y entonces la distancia real del precio PAGADO al stop
queda fuera de esa banda, porque **el stop no se mueve**::

    el llenado no puede quedar por debajo de  stop / (1 - suelo)

El caso: NVDA 14/10/2026, llenó 5,32% bajo su límite y quedó a **0,21%** de su
stop, siete veces bajo el suelo. Murió en una sesión. La regla sale del suelo que
ya está medido en ``config/risk_config.yaml``, así que **no introduce ningún
parámetro que barrer**.

Por qué soportabilidad y no un conteo de perdedoras
---------------------------------------------------
La primera lectura, del 22/10/2026, fue que la regla descarta del 1,0% al 1,7% de
las entradas y que entre el **69% y el 76%** eran perdedoras. Suena a favor y
**no basta**, por dos razones:

1. **La tasa base de perdedoras ya es alta.** Con R:B 4.0 el reparto es 344
   target contra 907 stop: ~72% perdedoras. Un 69% en lo descartado está **por
   debajo** de la base, no por encima.
2. **Toda regla que descarta opera menos**, y operar menos mueve las cinco
   medidas por sí solo. Ese es justo el confuso que hizo falsa la barra anterior
   del proyecto en abril: ``media 50 + enfriamiento 42`` parecía la mejor fila y
   era la peor en racha por operación, porque lo hacía con 826 operaciones en vez
   de 1.348.

Así que el juicio es el de ``soportabilidad.comparar`` con las bandas de
``tolerancia.bandas_por_azar``: **el nulo es "operar menos, AL AZAR"**. Se le
quita a la referencia el mismo *número* de operaciones que descartó la regla,
pero elegidas al azar, 500 veces, y la banda es el intervalo 5-95. Si la regla no
bate eso, su mejora era el recuento.

PREDICCIÓN, DECLARADA ANTES DE CORRER
-------------------------------------
Derivada de los números que ya se tenían, no del resultado:

* **R:B 1.5 — puede mostrar algo.** Descarta un 76% de perdedoras contra una
  tasa base de ~54%: el conjunto descartado es peor que la media.
* **R:B 4.0 — INDISTINGUIBLE, y es el que gobierna produccion.** Descarta un 69%
  contra una base de ~72%: el conjunto descartado es **representativo**. El 69%
  sonaba impresionante y es la tasa base.

Si el 4.0 sale ``PASA``, mi lectura de las tasas estaba mal y hay que entender
por qué antes de adoptar nada.

Lo que esto NO resuelve
-----------------------
**Cómo implementarla.** En produccion el precio de llenado se conoce DESPUÉS de
llenar, así que "no tomar la entrada" no es implementable tal cual: habría que
cerrar inmediatamente —con su ida y vuelta de comisiones, que esta simulación no
cobra— o recalcular el stop desde el precio pagado, que es **otra regla** y
rompería el "los niveles no se tocan". Medir aquí dice si vale la pena resolver
ese diseño.

Uso:
    python scripts/medir_piso_del_llenado.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.estudio import (  # noqa: E402
    CONFLUENCIA_MINIMA,
    MARGEN_ENTRADA,
    cargar_datos,
    parametros_de_produccion,
)
from src.backtest.replay import (  # noqa: E402
    DESCARTAR,
    PERMITIR,
    RECALCULAR,
    Operacion,
    repetir_senales,
)
from src.backtest.soportabilidad import (  # noqa: E402
    cabecera,
    comparar,
    fila,
    medir,
)
from src.backtest.tolerancia import bandas_por_azar, describir  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

RATIOS: Tuple[float, ...] = (1.5, 4.0)


def _cartera(
    datos: Dict[str, Any], ratio: float, tratamiento: str
) -> Tuple[List[Operacion], int]:
    """Recorre todos los símbolos y devuelve la cartera en orden cronológico.

    El orden importa: ``dias_bajo_el_agua`` y ``peor_racha_dias`` no significan
    nada sobre una cartera desordenada, y por eso ``tolerancia`` adelgaza
    conservando el orden en vez de remuestrear.

    Args:
        datos: Mapa ``{simbolo: (velas, confluencia)}``.
        ratio: Ratio riesgo/beneficio a medir.
        tratamiento: Qué hacer con los llenados fuera de banda.

    Returns:
        Tupla ``(operaciones ordenadas por fecha de salida, casos tocados)``.
    """
    params = parametros_de_produccion(
        deslizamiento=0.0,
        ratio_riesgo_beneficio=ratio,
        modelo_de_llenado=True,
        tratamiento_fuera_de_banda=tratamiento,
        margen_entrada=MARGEN_ENTRADA,
    )

    operaciones: List[Operacion] = []
    descartadas = 0
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )
        operaciones.extend(resultado.operaciones)
        descartadas += (
            resultado.descartadas_por_piso + resultado.recalculadas_fuera_de_banda
        )

    # Por SALIDA: `soportabilidad.medir` lo exige y no reordena, y las bandas
    # adelgazan conservando el orden que reciben. Hasta el 28/10/2026 decía
    # `fecha_entrada`, y los veredictos de M-39 salían de otro orden.
    operaciones.sort(key=lambda operacion: (operacion.fecha_salida, operacion.simbolo))
    return operaciones, descartadas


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

    datos = cargar_datos(Path(argv[1]), Path(argv[2]), silencioso=True)
    if not datos:
        print("ERROR: no hay símbolos con velas y confluencia")
        return 1

    print()
    print("=" * 100)
    print("LA REGLA DEL HUECO A LA BAJA, CONTRA LA BARRA DE SOPORTABILIDAD")
    print("=" * 100)
    print(f"  símbolos: {len(datos)} | umbral {CONFLUENCIA_MINIMA}/5 | escenario diferido")
    print("  Las dos corridas usan modelo_de_llenado; solo cambia el piso.")
    print("  El nulo es OPERAR MENOS AL AZAR: se le quita a la referencia el mismo")
    print("  NÚMERO de operaciones que descartó la regla, pero al azar, 500 veces.")
    print("  Si la regla no bate eso, su mejora era el recuento y no la regla.")

    for ratio in RATIOS:
        base, _ = _cartera(datos, ratio, PERMITIR)

        print()
        print("-" * 100)
        print(f"  R:B {ratio}")
        print("-" * 100)
        if not base:
            print("    sin operaciones en la referencia")
            continue

        medidas_base = medir(base)
        print("    " + cabecera())
        print("    " + fila("permitir (hoy)", medidas_base, None))

        for tratamiento in (DESCARTAR, RECALCULAR):
            candidata, tocadas = _cartera(datos, ratio, tratamiento)
            if not candidata:
                print(f"    {tratamiento}: sin operaciones")
                continue

            # BANDAS SIEMPRE QUE LA CANDIDATA OPERE MENOS, aunque sea poco.
            #
            # El 23/10/2026 se probo un umbral —solo bandas si la reduccion
            # pasaba del 1%— y FUE PEOR. `descartar` en R:B 4.0 cayo al 0,56%
            # —descarta 13 entradas pero el conteo solo baja 7, porque liberar
            # el simbolo deja entrar otras senales— y sin bandas su veredicto
            # paso de INDISTINGUIBLE a INTERCAMBIO. Las bandas son MAS
            # conservadoras: una diferencia dentro de la banda cuenta como
            # igual, mientras que sin ellas cuenta cualquiera. Quitarlas
            # convirtio un "no se puede afirmar nada" en un "intercambio", y el
            # umbral solo movio la arbitrariedad a otro sitio.
            #
            # Tambien se creyo que el NO PASA de `recalcular` en R:B 1.5 era un
            # artefacto de una banda degenerada. No lo era: sin bandas sale el
            # mismo NO PASA, con una medida empeorada mas.
            if len(candidata) < len(base):
                bandas = bandas_por_azar(base, len(candidata))
            else:
                bandas = None
            veredicto, mejoras, empeoramientos = comparar(
                medidas_base, medir(candidata), bandas
            )
            print("    " + fila(tratamiento, medir(candidata), veredicto))
            print(
                f"      casos tocados: {tocadas} "
                f"({tocadas / len(base) * 100.0:.1f}% de la referencia) | "
                f"operaciones {len(candidata)} contra {len(base)}"
            )
            if bandas is None:
                print(
                    "      SIN bandas del azar: no opera materialmente menos, así"
                )
                print(
                    "      que 'operar menos al azar' no es el confuso a descontar."
                )
                print(
                    "      Cualquier diferencia cuenta, y eso hace el veredicto"
                )
                print("      más severo que el de descartar, no menos.")
            else:
                for linea in describir(bandas, medidas_base):
                    print("        " + linea)
            if mejoras:
                print(f"      MEJORA: {', '.join(mejoras)}")
            if empeoramientos:
                print(f"      EMPEORA: {', '.join(empeoramientos)}")
            if not mejoras and not empeoramientos:
                print("      ninguna de las cinco medidas cambia de forma demostrable")
            print()

    print()
    print("CÓMO LEERLO, declarado antes de correr:")
    print("  - se predijo INDISTINGUIBLE en R:B 4.0, que es el que gobierna")
    print("    produccion: descarta un 69% de perdedoras contra una tasa base de")
    print("    ~72%, o sea un conjunto REPRESENTATIVO. Si sale PASA, la lectura de")
    print("    las tasas estaba mal y hay que entender por qué antes de adoptar.")
    print("  - INDISTINGUIBLE no es un fracaso de la regla: es que no se puede")
    print("    afirmar nada. Con bandas anchas es el resultado más común.")
    print("  - un PASA aquí tampoco autoriza adoptarla: falta decidir CÓMO se")
    print("    implementa, porque el precio de llenado se conoce después de llenar.")
    print()
    print("Esta simulación NO cobra la ida y vuelta de cerrar una entrada que ya")
    print("llenó, que es lo que la regla costaría en produccion. Un PASA ajustado")
    print("podría no sobrevivir a ese coste.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
