# -*- coding: utf-8 -*-
"""El estudio NO puede medir la regla del hueco a la baja, y hay que saberlo.

**El plan que había escrito era imposible (visto el 22/10/2026).** §6 de
CLAUDE.md propone medir la regla del hueco a la baja —``llenado >= stop /
0,985``— "añadiendo el piso al modelo de llenado" de ``replay.py``. No se puede:
**el simulador no tiene un modelo de llenado capaz de producir un hueco a la
baja.**

El llenado y el stop salen de la MISMA referencia::

    referencia     = barras.iloc[indice_entrada]["open"]
    stop, target   = calcular_niveles(referencia, atr, params)   # banda sobre la referencia
    precio_entrada = referencia * (1 + params.deslizamiento_pct) # SIEMPRE por encima

Y ``calcular_niveles`` recorta la distancia del stop a la banda con
``max(minima, min(distancia, maxima))``, así que el margen del llenado al stop
es algebraico y no depende de los datos::

    margen = (llenado - stop) / llenado = (s + d) / (1 + s)

con ``s`` el deslizamiento del escenario y ``d`` la distancia del stop, que nunca
baja de ``distancia_stop_minima_pct``. El mínimo posible, con ``d`` en su suelo y
el escenario limpio, es **1,5492%** — por encima del suelo de 1,5%.

**Por qué importa que esto esté fijado en una prueba y no solo dicho:** si
alguien implementa el piso tal como el plan lo describe, descartaría **cero**
entradas en todas las corridas. Y "cero entradas descartadas" se lee como *"la
regla es inocua, se puede adoptar"*, cuando lo que significa es *"el simulador no
puede expresar la condición"*. Es el defecto de la prueba tautológica —el mismo
que hizo falsa la primera versión del techo de riesgo, que se cumplía por
construcción— pero esta vez venía dentro del plan.

**Qué haría falta de verdad**, y las dos opciones tienen su coste:

1. **Un modelo de llenado en ``replay.py``** que mire la vela de verdad, como
   ``resolver_llenado`` del libro sombra. Cambia la POBLACIÓN de operaciones, no
   solo su tamaño, así que **vuelve a invalidar todas las cifras publicadas**. El
   propio comentario de ``repetir_senales`` ya marca ese cambio como "distinto
   del que se pedía aquí".
2. **Medirlo en el libro sombra**, que sí tiene llenados reales y ya detecta los
   nacimientos fuera de banda desde el 20/10. Al 22/10 tiene **1** de 11
   llenados fuera de banda: muy por debajo del 30 que el proyecto exige.

Mientras ninguna de las dos esté, la regla sigue **derivada pero sin medir**, y
eso es distinto de "pendiente de implementar".
"""

from __future__ import annotations

import pandas as pd
import pytest

from src.backtest.estudio import (
    DESLIZAMIENTO_DIFERIDO,
    DESLIZAMIENTO_LIMPIO,
    DISTANCIA_STOP_MINIMA_PCT,
    parametros_de_produccion,
)
from src.backtest.replay import repetir_senales
from src.backtest.walkforward import VentanaAnalizador


# Velas ESTRECHAS a propósito: el rango verdadero queda en ~0,4% del precio, así
# que ``2 x ATR`` pide una distancia de stop por debajo del suelo del 1,5% y el
# recorte de ``calcular_niveles`` muerde por abajo. Es el único caso donde la
# invariante está apretada —margen 1,5492%— y por tanto el único donde se puede
# comprobar.
#
# La primera versión de este archivo usaba velas con caídas de 103 a 60: el ATR
# se disparaba, el stop se pegaba a su TECHO del 8%, y entonces un llenado 3% por
# debajo seguía en banda. Los dos mutantes que importan SOBREVIVIERON y la prueba
# era tautológica. Se vio al mutar, no al escribirla.
ANCHO_VELA = 0.002
CAIDA_FINAL = 95.0


def _barras(filas: int = 80) -> pd.DataFrame:
    """Velas estrechas y planas, con una caída al final para que la posición cierre.

    La caída va DESPUÉS del tramo plano a propósito: el ATR que fija el stop es
    el de la vela de la señal, así que las primeras operaciones nacen con el stop
    en su suelo —el caso apretado— y la caída solo sirve para resolverlas.

    Args:
        filas: Velas del tramo plano.

    Returns:
        Marco con ``date``, ``open``, ``high``, ``low`` y ``close``.
    """
    base = [100.0] * filas + [CAIDA_FINAL] * 3
    fechas = pd.date_range("2020-01-01", periods=len(base), freq="B")
    return pd.DataFrame(
        {
            "date": [f.strftime("%Y-%m-%d") for f in fechas],
            "open": base,
            "high": [p * (1 + ANCHO_VELA) for p in base],
            "low": [p * (1 - ANCHO_VELA) for p in base],
            "close": base,
        }
    )


@pytest.mark.parametrize(
    "deslizamiento", [DESLIZAMIENTO_LIMPIO, DESLIZAMIENTO_DIFERIDO]
)
def test_el_margen_al_stop_nunca_baja_del_suelo(deslizamiento: float) -> None:
    """LA INVARIANTE. Es lo que hace imposible la medición propuesta.

    Lo que rompe si falla: alguien añadió a ``replay.py`` un modelo de llenado
    que ya no deriva del mismo precio que el stop — y entonces la regla del hueco
    a la baja **SÍ se vuelve medible**, y hay que ir a §6 a quitar el aviso de
    que no lo es.

    O sea que esta prueba no protege un comportamiento: **marca el día en que la
    medición pendiente se desbloquea.** Ponerla en rojo es una buena noticia.
    """
    barras = _barras()
    params = parametros_de_produccion(deslizamiento=deslizamiento)
    confluencias = {indice: 5 for indice in range(len(barras))}

    resultado = repetir_senales(
        simbolo="TEST",
        barras=barras,
        analizador=VentanaAnalizador(confluencias, desplazamiento=0),
        params=params,
        desde_indice=60,
    )

    assert resultado.operaciones, "la prueba no vale sin operaciones"
    for operacion in resultado.operaciones:
        margen = (operacion.precio_entrada - operacion.stop) / operacion.precio_entrada
        assert margen >= DISTANCIA_STOP_MINIMA_PCT, (
            "%s nació con un margen de %.4f%%, por debajo del suelo: el "
            "simulador ya PUEDE producir huecos a la baja y la regla pasó a ser "
            "medible" % (operacion.fecha_entrada, margen * 100)
        )


def test_el_minimo_algebraico_queda_por_encima_del_suelo() -> None:
    """La cota, explícita, para que el argumento no haya que rederivarlo.

    ``margen = (s + d) / (1 + s)`` con ``d >= distancia_stop_minima_pct``. El
    caso más apretado es el escenario limpio, porque un deslizamiento menor
    acerca el llenado a la referencia y por tanto al stop.

    Si esta cota cayera por debajo del suelo —bajando
    ``distancia_stop_minima_pct`` en el YAML, por ejemplo— el estudio empezaría a
    producir entradas fuera de banda y la invariante de arriba se rompería. Las
    dos pruebas miran la misma propiedad desde los dos lados: una la mide sobre
    operaciones simuladas, esta la deriva.
    """
    for deslizamiento in (DESLIZAMIENTO_LIMPIO, DESLIZAMIENTO_DIFERIDO):
        cota = (deslizamiento + DISTANCIA_STOP_MINIMA_PCT) / (1 + deslizamiento)
        assert cota >= DISTANCIA_STOP_MINIMA_PCT

    apretado = (DESLIZAMIENTO_LIMPIO + DISTANCIA_STOP_MINIMA_PCT) / (
        1 + DESLIZAMIENTO_LIMPIO
    )
    assert apretado == pytest.approx(0.015492, abs=1e-6), (
        "la cota citada en el docstring de este módulo y en M-39 de docs/MEDICIONES.md "
        "dejó de ser cierta"
    )
