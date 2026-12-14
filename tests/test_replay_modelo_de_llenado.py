# -*- coding: utf-8 -*-
"""Pruebas del modelo de llenado de `repetir_senales` (22/10/2026).

**Qué desbloquea, y por qué llevaba meses pendiente.** Hasta hoy `replay.py`
suponía el llenado: `precio_entrada = referencia × (1 + deslizamiento)`, siempre
y sin fallar. Con eso tres cosas no se podían medir:

* **El no-llenado.** Un hueco al alza deja el mínimo de la sesión por encima del
  límite y la orden TIF=DAY expira. El libro sombra lo midió en el **36,4%** de
  las recomendaciones del lunes, y la hipótesis abierta más valiosa del proyecto
  es si esas eran justo las **ganadoras**.
* **El hueco a la baja.** Un llenado muy por debajo del límite acerca el precio
  pagado al stop, que no se mueve. `tests/test_hueco_a_la_baja_no_es_medible_en_replay.py`
  demuestra que **sin** este modelo la condición es imposible por álgebra.
* **El 36% de llenados en el límite exacto**, que es el peor caso y no una cola.

**La referencia cambia, y es lo que hace que el modelo modele algo.** Pasa a ser
el **cierre de la vela de señal** —la referencia del ciclo del lunes en
producción— en vez de la apertura de la vela de entrada. Con la apertura, el
límite queda siempre por encima de ella y el llenado es seguro por construcción:
no habría huecos al alza que modelar.

**Y va detrás de un flag**, igual que `--solo-produccion` y `--cadencia-real`:
las cifras publicadas se midieron con el llenado determinista y esto mide **otra
población de operaciones**.
"""

from __future__ import annotations

import dataclasses
from typing import Optional, Tuple

import pandas as pd
import pytest

from src.backtest.estudio import (
    DISTANCIA_STOP_MINIMA_PCT,
    MARGEN_ENTRADA,
    parametros_de_produccion,
)
from src.backtest.replay import repetir_senales, resolver_llenado
from src.backtest.walkforward import VentanaAnalizador

# Velas de calentamiento ESTRECHAS: el rango verdadero queda en ~0,4% del
# precio, asi que `2 x ATR` pide menos que el suelo del 1,5% y `calcular_niveles`
# recorta por abajo. Con el stop en su suelo los numeros son predecibles:
# referencia 100 -> stop 98,50 y limite 100,60.
FILAS_PLANAS = 80
PRECIO_PLANO = 100.0
ANCHO = 0.002


def _barras(entrada: Tuple[float, float, float, float]) -> pd.DataFrame:
    """Velas planas, una vela de entrada a medida, y una caída que resuelve.

    Args:
        entrada: ``(open, high, low, close)`` de la vela de entrada, que es la
            siguiente a la señal.

    Returns:
        Marco con ``date``, ``open``, ``high``, ``low`` y ``close``.
    """
    planas = [PRECIO_PLANO] * FILAS_PLANAS
    filas = [
        {
            "open": p,
            "high": p * (1 + ANCHO),
            "low": p * (1 - ANCHO),
            "close": p,
        }
        for p in planas
    ]
    filas.append(
        {"open": entrada[0], "high": entrada[1], "low": entrada[2], "close": entrada[3]}
    )
    # Caida posterior para que la operacion cierre por stop. `resolver_salida`
    # nunca evalua la vela de entrada, asi que esto no interfiere con el llenado.
    for _ in range(3):
        filas.append({"open": 80.0, "high": 80.5, "low": 79.0, "close": 80.0})

    fechas = pd.date_range("2020-01-01", periods=len(filas), freq="B")
    marco = pd.DataFrame(filas)
    marco.insert(0, "date", [f.strftime("%Y-%m-%d") for f in fechas])
    return marco


def _una_sola_senal(filas: int) -> VentanaAnalizador:
    """Analizador en que SOLO la última vela plana califica.

    Aislar una señal no es comodidad, es necesario: con todas calificando, la
    vela de entrada que se construye a medida se convierte a su vez en vela de
    señal de la pasada siguiente, y su entrada cae en la caída que cierra la
    operación. La primera versión de este archivo contaba esa segunda operación
    y daba por llenado un hueco al alza que sí había expirado.

    Args:
        filas: Cuántas velas tiene el marco.

    Returns:
        El analizador, con confluencia 5 solo en la vela de la señal.
    """
    confluencias = {indice: 0 for indice in range(filas)}
    confluencias[FILAS_PLANAS - 1] = 5
    return VentanaAnalizador(confluencias, desplazamiento=0)


def _correr(
    entrada: Tuple[float, float, float, float], modelo: bool
) -> Tuple[int, int, Optional[float], Optional[float]]:
    """Corre una sola señal con o sin modelo de llenado.

    Args:
        entrada: La vela de entrada.
        modelo: Si se activa ``modelo_de_llenado``.

    Returns:
        ``(operaciones, no_llenadas, precio_entrada, stop)``.
    """
    barras = _barras(entrada)
    params = dataclasses.replace(
        parametros_de_produccion(deslizamiento=0.006), modelo_de_llenado=modelo
    )
    resultado = repetir_senales(
        simbolo="TEST",
        barras=barras,
        analizador=_una_sola_senal(len(barras)),
        params=params,
        desde_indice=FILAS_PLANAS - 1,
    )
    primera = resultado.operaciones[0] if resultado.operaciones else None
    return (
        len(resultado.operaciones),
        resultado.senales_no_llenadas,
        primera.precio_entrada if primera else None,
        primera.stop if primera else None,
    )


class TestLosTresCaminosDelLlenado:
    """Los tres casos de `resolver_llenado`, a través de `repetir_senales`.

    La función ya estaba probada en aislamiento (`test_libro_sombra.py`); lo que
    estas pruebas fijan es que **llegue** al simulador y cambie la población.
    """

    def test_un_hueco_al_alza_NO_llena_y_no_hay_operacion(self) -> None:
        """EL CASO QUE NO SE PODÍA MEDIR. Es el 36,4% del libro sombra.

        El mínimo de la sesión (104) queda por encima del límite (100,60), así
        que la orden TIF=DAY expira. Lo que rompe si falla: el estudio vuelve a
        suponer que toda señal se convierte en operación, y la hipótesis de si
        las no llenadas eran las ganadoras deja de ser medible.
        """
        operaciones, no_llenadas, precio, _ = _correr((105.0, 106.0, 104.0, 105.5), True)

        assert operaciones == 0, "un hueco al alza no puede producir operación"
        assert no_llenadas == 1, "y tiene que quedar CONTADO, no desaparecer"
        assert precio is None

    def test_si_abre_por_debajo_del_limite_llena_en_la_apertura(self) -> None:
        """Una límite se ejecuta a su precio O MEJOR.

        Regalar el precio mejor sería tan sesgado como ignorar los huecos malos.
        """
        operaciones, no_llenadas, precio, _ = _correr((100.5, 100.8, 100.2, 100.4), True)

        assert operaciones == 1
        assert no_llenadas == 0
        assert precio == pytest.approx(100.5), "debe llenar en la APERTURA, no en el límite"

    def test_si_abre_arriba_pero_baja_llena_en_el_limite_exacto(self) -> None:
        """EL PEOR CASO, y está medido en el 36% de los llenados reales.

        La sesión abre por encima del límite y baja a tocarlo: el llenado es el
        límite exacto. Por eso *llenado = límite* **es** el peor caso y no una
        cola — y por eso el presupuesto de riesgo es un techo justo ahí.
        """
        limite = PRECIO_PLANO * (1 + MARGEN_ENTRADA)
        operaciones, _, precio, _ = _correr((101.0, 101.5, 100.0, 100.8), True)

        assert operaciones == 1
        assert precio == pytest.approx(limite), "el peor llenado es el límite exacto"


class TestElModeloNoEsElDefecto:
    """Sin el flag, el comportamiento publicado no se toca."""

    def test_sin_el_flag_un_hueco_al_alza_SI_produce_operacion(self) -> None:
        """LA DISCRIMINACIÓN. Es lo que mantiene comparables las cifras viejas.

        Con la misma vela que arriba no llenaba, sin el modelo sí hay operación:
        el llenado se supone y la referencia es la apertura de la vela de
        entrada. Si esta prueba se pone roja, el modelo pasó a ser el defecto y
        **todas las tablas publicadas dejaron de ser comparables en silencio**.
        """
        operaciones, no_llenadas, precio, _ = _correr((105.0, 106.0, 104.0, 105.5), False)

        assert operaciones == 1
        assert no_llenadas == 0, "sin modelo el contador se queda en cero"
        assert precio == pytest.approx(105.0 * 1.006), (
            "sin modelo, la entrada es la apertura de la vela de entrada por el "
            "deslizamiento del escenario"
        )

    def test_la_referencia_cambia_con_el_flag(self) -> None:
        """Lo que hace que el modelo modele algo, y no es cosmético.

        Con el modelo la referencia es el cierre de la vela de SEÑAL (100), así
        que el stop sale de ahí: 98,50. Sin el modelo sale de la apertura de la
        vela de entrada (105), y el stop queda en 103,42 — un stop por encima
        del precio al que la sesión anterior cerró.

        Si los dos stops coincidieran, la referencia no habría cambiado y el
        límite quedaría siempre por encima de la apertura: el llenado sería
        seguro por construcción y no habría huecos al alza que medir.
        """
        _, _, _, stop_con = _correr((100.5, 100.8, 100.2, 100.4), True)
        _, _, _, stop_sin = _correr((100.5, 100.8, 100.2, 100.4), False)

        esperado_con = PRECIO_PLANO * (1 - DISTANCIA_STOP_MINIMA_PCT)
        assert stop_con == pytest.approx(esperado_con)
        assert stop_sin != pytest.approx(stop_con)


class TestElHuecoALaBajaYaEsMedible:
    """La consecuencia que el proyecto llevaba esperando desde el 20/10/2026."""

    def test_un_hueco_a_la_baja_nace_fuera_de_la_banda_del_stop(self) -> None:
        """LO QUE ANTES ERA IMPOSIBLE POR ÁLGEBRA.

        Sin el modelo, llenado y stop salían de la misma referencia y el margen
        era `(s + d) / (1 + s) >= 1,5492%` siempre. Con el modelo el llenado
        viene de la vela: si abre en 99, el precio pagado queda a **0,5%** de un
        stop de 98,50 — por debajo del suelo del 1,5%, que existe porque *"por
        debajo se ejecutaría por ruido"*.

        Es el caso NVDA 14/10/2026, que murió en una sesión con un margen del
        0,21%. **Ahora el backtest puede contar cuántas entradas descartaría la
        regla `llenado >= stop / 0,985` y si las descartadas eran perdedoras**,
        que es exactamente lo que §6 pide medir antes de adoptarla.
        """
        operaciones, _, precio, stop = _correr((99.0, 99.4, 98.9, 99.2), True)

        assert operaciones == 1
        assert precio == pytest.approx(99.0)
        margen = (precio - stop) / precio
        assert margen < DISTANCIA_STOP_MINIMA_PCT, (
            "el llenado tiene que poder quedar DENTRO del suelo para que la "
            "regla del hueco a la baja sea medible; salió %.4f%%" % (margen * 100)
        )

    def test_el_techo_del_presupuesto_se_sostiene_sin_precondicion(self) -> None:
        """Con el modelo, el techo deja de depender de una precondición.

        Sin modelo, el techo solo valía mientras `deslizamiento_pct <=
        margen_entrada_pct`; por encima el llenado supera al límite y esas filas
        medían operaciones que el bot no habría tenido. Con el modelo
        `resolver_llenado` **nunca** devuelve peor que el límite, así que el
        riesgo no puede superar el presupuesto por construcción.
        """
        params = dataclasses.replace(
            parametros_de_produccion(deslizamiento=0.02), modelo_de_llenado=True
        )
        limite = PRECIO_PLANO * (1 + MARGEN_ENTRADA)
        barras = _barras((101.0, 101.5, 100.0, 100.8))

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=_una_sola_senal(len(barras)),
            params=params,
            desde_indice=FILAS_PLANAS - 1,
        )

        assert resultado.operaciones
        for operacion in resultado.operaciones:
            assert operacion.precio_entrada <= limite + 1e-9, (
                "un deslizamiento del 2%% no debe poder empujar el llenado por "
                "encima del límite cuando el modelo está puesto"
            )


def test_resolver_llenado_se_importa_desde_replay() -> None:
    """La atadura del movimiento. Dos definiciones serían dos reglas.

    `resolver_llenado` vivía en `libro_sombra.py` y se movió a `replay.py`
    porque `repetir_senales` también la necesita y `libro_sombra` ya importa
    `resolver_salida` de allí. Definirla en los dos sitios habría dejado dos
    versiones de la regla que decide **qué operaciones existen**.

    Lo que rompe si falla: alguien volvió a definirla en `libro_sombra` y el
    libro sombra de producción puede divergir del estudio sin que nada avise.
    """
    from src.backtest import libro_sombra

    assert libro_sombra.resolver_llenado is resolver_llenado


def test_la_operacion_guarda_su_limite() -> None:
    """Sin el campo relleno, "llenó en el límite" no se puede medir.

    Y el campo es ``Optional`` con defecto ``None`` —hizo falta para no romper
    las 42 pruebas que construyen operaciones a mano—, así que **quedarse en
    ``None`` es un fallo silencioso**: la métrica saldría en cero y se leería
    como "nunca llena en el límite", que es lo contrario de lo medido (36% en
    el libro sombra).

    Se comprueba en los dos modos: el límite es el precio desde el que se
    dimensiona, y eso existe con modelo y sin él.
    """
    for modelo in (True, False):
        barras = _barras((101.0, 101.5, 100.0, 100.8))
        params = dataclasses.replace(
            parametros_de_produccion(deslizamiento=0.006), modelo_de_llenado=modelo
        )
        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=_una_sola_senal(len(barras)),
            params=params,
            desde_indice=FILAS_PLANAS - 1,
        )
        assert resultado.operaciones, "la prueba no vale sin operaciones"
        for operacion in resultado.operaciones:
            assert operacion.precio_limite is not None, (
                "con modelo=%s el límite se quedó sin registrar" % modelo
            )
            assert operacion.precio_entrada <= operacion.precio_limite + 1e-9 or not modelo, (
                "con el modelo puesto, el llenado nunca puede superar su límite"
            )


class TestElTratamientoFueraDeBanda:
    """Los tres caminos de un llenado que nace fuera de la banda del stop.

    Viene del caso NVDA 14/10/2026: llenó 5,32% bajo su límite y quedó a
    **0,21%** de su stop, siete veces bajo el suelo. Murió en una sesión. La
    condición se deriva de `distancia_stop_minima_pct`, ya medido en el YAML,
    así que ningún tratamiento añade un parámetro que barrer.
    """

    # Referencia 100 con velas estrechas: stop 98,50 y limite 100,60. Abrir en
    # 99 deja un margen de (99 - 98,50)/99 = 0,51%, bajo el suelo del 1,5%.
    FUERA_DE_BANDA = (99.0, 99.4, 98.9, 99.2)
    EN_BANDA = (100.5, 100.8, 100.2, 100.4)

    def _correr(
        self,
        entrada: Tuple[float, float, float, float],
        tratamiento: str,
        modelo: bool = True,
    ) -> Any:
        """Devuelve el ``ResultadoReplay`` de una sola señal."""
        barras = _barras(entrada)
        params = dataclasses.replace(
            parametros_de_produccion(deslizamiento=0.006),
            modelo_de_llenado=modelo,
            tratamiento_fuera_de_banda=tratamiento,
        )
        return repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=_una_sola_senal(len(barras)),
            params=params,
            desde_indice=FILAS_PLANAS - 1,
        )

    def test_permitir_es_el_defecto_y_la_deja_nacer(self) -> None:
        """EL DEFECTO ACTUAL, y es lo que el bot hace hoy.

        Si esto cambiara sin que nadie lo pidiera, el estudio dejaría de medir
        la estrategia que corre en producción.
        """
        from src.backtest.replay import PERMITIR

        assert parametros_de_produccion().tratamiento_fuera_de_banda == PERMITIR

        resultado = self._correr(self.FUERA_DE_BANDA, PERMITIR)

        assert len(resultado.operaciones) == 1
        assert resultado.descartadas_por_piso == 0
        assert resultado.recalculadas_fuera_de_banda == 0

    def test_descartar_la_quita_y_la_cuenta(self) -> None:
        """La regla del hueco a la baja. Descartar sin contar esconde cuántas quitó."""
        from src.backtest.replay import DESCARTAR

        resultado = self._correr(self.FUERA_DE_BANDA, DESCARTAR)

        assert len(resultado.operaciones) == 0
        assert resultado.descartadas_por_piso == 1
        assert resultado.recalculadas_fuera_de_banda == 0

    def test_recalcular_la_deja_nacer_EN_banda(self) -> None:
        """LA VARIANTE. El stop sale del precio PAGADO, así que el margen cuadra.

        Lo que rompe si falla: la variante no arregla nada y la operación sigue
        naciendo sin sitio, que es el defecto que viene a resolver.
        """
        from src.backtest.replay import RECALCULAR

        resultado = self._correr(self.FUERA_DE_BANDA, RECALCULAR)

        assert len(resultado.operaciones) == 1
        assert resultado.recalculadas_fuera_de_banda == 1
        assert resultado.descartadas_por_piso == 0

        operacion = resultado.operaciones[0]
        margen = (operacion.precio_entrada - operacion.stop) / operacion.precio_entrada

        # TOLERANCIA, y no es cosmetica: recalcular deja el margen EXACTAMENTE en
        # el suelo, asi que la comparacion cae en el borde de la banda y la coma
        # flotante decide. Salio 0.014999999999999994 contra 0.015.
        #
        # Es el mismo defecto que §7 de CLAUDE.md documenta: "el validador de
        # niveles rechazaba el 49,5% de los niveles que el propio generador
        # producia, por coma flotante en el borde de la banda". Que la variante
        # produzca posiciones justo en el minimo es un dato sobre ella, no un
        # detalle de esta prueba: el validador real tendria que tolerarlo igual.
        assert margen == pytest.approx(DISTANCIA_STOP_MINIMA_PCT, rel=1e-9), (
            "recalcular tiene que devolver el margen a la banda, y lo deja justo "
            "en el suelo; salió %.6f%%" % (margen * 100)
        )

    def test_recalcular_mueve_TAMBIEN_el_target(self) -> None:
        """Mover el stop y dejar el target cambiaría el ratio en silencio.

        Es justo lo que `calcular_niveles` existe para no hacer: el target se
        aplica sobre el riesgo YA recortado. Si solo se moviera el stop, la
        operación tendría un R:B distinto del configurado sin que nada avisara.
        """
        from src.backtest.replay import PERMITIR, RECALCULAR

        permitida = self._correr(self.FUERA_DE_BANDA, PERMITIR).operaciones[0]
        recalculada = self._correr(self.FUERA_DE_BANDA, RECALCULAR).operaciones[0]

        assert recalculada.stop != pytest.approx(permitida.stop)
        assert recalculada.target != pytest.approx(permitida.target)

        riesgo = recalculada.precio_entrada - recalculada.stop
        beneficio = recalculada.target - recalculada.precio_entrada
        assert beneficio / riesgo == pytest.approx(
            parametros_de_produccion().ratio_riesgo_beneficio, rel=1e-6
        )

    def test_una_entrada_EN_BANDA_no_la_toca_ningun_tratamiento(self) -> None:
        """LA DISCRIMINACIÓN. Los tratamientos solo actúan donde la banda se violó.

        Sin esto, hacer que `RECALCULAR` recalculara SIEMPRE dejaría verdes las
        pruebas de arriba — y eso sería revertir la decisión del 12/10/2026 sobre
        de dónde salen los niveles, no una variante de esta regla.
        """
        from src.backtest.replay import DESCARTAR, PERMITIR, RECALCULAR

        referencia = self._correr(self.EN_BANDA, PERMITIR).operaciones[0]
        for tratamiento in (DESCARTAR, RECALCULAR):
            resultado = self._correr(self.EN_BANDA, tratamiento)
            assert len(resultado.operaciones) == 1
            assert resultado.descartadas_por_piso == 0
            assert resultado.recalculadas_fuera_de_banda == 0
            assert resultado.operaciones[0].stop == pytest.approx(referencia.stop)
            assert resultado.operaciones[0].target == pytest.approx(referencia.target)

    def test_sin_modelo_de_llenado_ningun_tratamiento_puede_morder(self) -> None:
        """LA PRECONDICIÓN, y la razón de que la regla llevara meses sin medir.

        Sin modelo, llenado y stop salen de la misma referencia y el margen es
        algebraico: nunca baja de 1,5492%. Ningún tratamiento actuaría, y "cero
        casos" se leería como *"no hace falta"*.
        """
        from src.backtest.replay import DESCARTAR, RECALCULAR

        for tratamiento in (DESCARTAR, RECALCULAR):
            resultado = self._correr(
                self.FUERA_DE_BANDA, tratamiento, modelo=False
            )
            assert resultado.descartadas_por_piso == 0
            assert resultado.recalculadas_fuera_de_banda == 0
            assert len(resultado.operaciones) == 1
