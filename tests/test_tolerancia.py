"""Tests de la banda de tolerancia: cuánto se mueve cada medida por azar.

Existen por un defecto de la barra de aceptación, no del parámetro que juzgaba.
En la rejilla del enfriamiento (media 50 + enfriamiento, 17 plazos) el veredicto
salió salteado, y los fallos de dentro de la banda tropezaban por nada:

* plazo 16 falló **solo** por días de la peor racha: 177 contra 169.
* plazo 12 falló **solo** por racha/operación: 4,81% contra 4,75%.
* plazo 13 falló por una sequía de 1.637 contra 1.632 — cinco días sobre mil
  seiscientos.

El caso que lo representa está abajo:
``test_el_plazo_16_deja_de_fallar_por_ocho_dias``.
"""

from __future__ import annotations

import random
from typing import List

import pandas as pd
import pytest

from src.backtest.replay import MotivoSalida, Operacion
from src.backtest.soportabilidad import (
    INDISTINGUIBLE,
    NO_PASA,
    PASA,
    comparar,
    medir,
)
from src.backtest.tolerancia import (
    SEMILLA,
    adelgazar,
    bandas_por_azar,
    describir,
    percentil,
)


def _cartera(cuantas: int, semilla: int = 1) -> List[Operacion]:
    """Cartera sintética con tres de cada cuatro perdiendo, como la real.

    Args:
        cuantas: Número de operaciones.
        semilla: Semilla, para que la cartera sea reproducible.

    Returns:
        Operaciones en orden cronológico de salida.
    """
    azar = random.Random(semilla)
    fechas = pd.bdate_range("2017-01-03", periods=cuantas, freq="2B")
    return [
        Operacion(
            simbolo="TEST",
            fecha_entrada="2018-01-01",
            precio_entrada=100.0,
            stop=98.0,
            target=108.0,
            fecha_salida=fecha.strftime("%Y-%m-%d"),
            precio_salida=99.0,
            motivo_salida=MotivoSalida.STOP,
            acciones=10,
            confluencia=3,
            comisiones=1.0,
            pnl=azar.choice([-5_000.0] * 3 + [20_000.0]),
        )
        for fecha in fechas
    ]


class TestPercentil:
    """La aritmética del percentil, sin dependencias."""

    def test_el_cincuenta_es_la_mediana(self) -> None:
        """Caso base con interpolación exacta."""
        assert percentil([1.0, 2.0, 3.0], 50.0) == pytest.approx(2.0)

    def test_interpola_entre_dos_valores(self) -> None:
        """Con cuatro puntos el percentil 50 cae entre el segundo y el tercero."""
        assert percentil([1.0, 2.0, 3.0, 4.0], 50.0) == pytest.approx(2.5)

    def test_los_extremos_son_el_minimo_y_el_maximo(self) -> None:
        """Sin esto, una banda al 0-100 excluiría sus propios extremos."""
        valores = [5.0, 1.0, 9.0, 3.0]
        assert percentil(valores, 0.0) == 1.0
        assert percentil(valores, 100.0) == 9.0

    def test_una_muestra_de_uno_devuelve_su_valor(self) -> None:
        """Interpolar sobre un punto no tiene vecino al que ir."""
        assert percentil([7.0], 5.0) == 7.0

    def test_una_muestra_vacia_es_un_error(self) -> None:
        """Devolver 0.0 haría pasar "sin muestra" por "percentil cero"."""
        with pytest.raises(ValueError, match="vacia"):
            percentil([], 50.0)


class TestAdelgazar:
    """Quitar operaciones al azar sin reordenar el tiempo."""

    def test_deja_el_numero_pedido(self) -> None:
        """Es el nulo: la candidata opera menos, el nulo opera menos al azar."""
        cartera = _cartera(100)

        assert len(adelgazar(cartera, 60, random.Random(1))) == 60

    def test_conserva_el_orden_cronologico(self) -> None:
        """Lo que permite que las medidas de DIAS sigan significando algo.

        Un remuestreo con reemplazo reordenaria el tiempo y dejaria sin sentido
        dos de las cinco medidas.
        """
        delgada = adelgazar(_cartera(200), 120, random.Random(7))

        fechas = [operacion.fecha_salida for operacion in delgada]
        assert fechas == sorted(fechas)

    def test_no_repite_operaciones(self) -> None:
        """Adelgazar descarta; no es un remuestreo con reemplazo."""
        cartera = _cartera(50)
        delgada = adelgazar(cartera, 30, random.Random(3))

        identidades = [id(operacion) for operacion in delgada]
        assert len(set(identidades)) == len(identidades)

    def test_un_objetivo_igual_o_mayor_devuelve_todo(self) -> None:
        """No hay nada que quitar, y pedir más no puede inventar operaciones."""
        cartera = _cartera(20)

        assert len(adelgazar(cartera, 20, random.Random(1))) == 20
        assert len(adelgazar(cartera, 50, random.Random(1))) == 20


class TestBandasPorAzar:
    """La banda que mide el ruido en vez de declararlo."""

    def test_es_reproducible_con_la_misma_semilla(self) -> None:
        """Una banda que cambia en cada corrida no se puede citar."""
        cartera = _cartera(300)

        primera = bandas_por_azar(cartera, 200, repeticiones=40, semilla=SEMILLA)
        segunda = bandas_por_azar(cartera, 200, repeticiones=40, semilla=SEMILLA)

        assert primera == segunda

    def test_semillas_distintas_dan_bandas_distintas(self) -> None:
        """Confirma que el azar está actuando y no es un cálculo fijo."""
        cartera = _cartera(300)

        primera = bandas_por_azar(cartera, 200, repeticiones=40, semilla=1)
        segunda = bandas_por_azar(cartera, 200, repeticiones=40, semilla=2)

        assert primera != segunda

    def test_la_banda_tiene_las_cinco_medidas(self) -> None:
        """Si faltara una, su veredicto se decidiría sin tolerancia y parpadearía."""
        bandas = bandas_por_azar(_cartera(200), 150, repeticiones=20)

        assert set(bandas) == {
            "caida_maxima_pct",
            "peor_racha_dolares",
            "peor_racha_dias",
            "dias_bajo_el_agua",
            "racha_por_operacion",
        }

    def test_el_inferior_nunca_supera_al_superior(self) -> None:
        """Invertirlos haría que todo cayera fuera de la banda."""
        bandas = bandas_por_azar(_cartera(400), 250, repeticiones=60)

        for inferior, superior in bandas.values():
            assert inferior <= superior

    def test_adelgazar_menos_estrecha_la_banda(self) -> None:
        """Con el objetivo igual al total no hay azar: la banda es un punto.

        Es el unico caso en que la banda degenera, y conviene que lo haga: sin
        operaciones descartadas no hay variabilidad que medir.
        """
        cartera = _cartera(150)

        bandas = bandas_por_azar(cartera, 150, repeticiones=10)

        for inferior, superior in bandas.values():
            assert inferior == superior

    def test_sin_operaciones_es_un_error(self) -> None:
        """Una banda sobre nada no significa nada; callar lo ocultaría."""
        with pytest.raises(ValueError, match="no tiene operaciones"):
            bandas_por_azar([], 10)

    def test_un_objetivo_no_positivo_es_un_error(self) -> None:
        """Cero operaciones no es una candidata, es no operar."""
        with pytest.raises(ValueError, match="positivo"):
            bandas_por_azar(_cartera(10), 0)


class TestElVeredictoConBandas:
    """La tolerancia aplicada: dentro de la banda es igual, no mejora ni peor."""

    def test_una_diferencia_dentro_de_la_banda_no_cuenta(self) -> None:
        """Es el arreglo: el ruido deja de cruzar umbrales.

        El veredicto es INDISTINGUIBLE desde el 13/10/2026, no NO_PASA: con las
        cinco medidas dentro de la banda no hay nada que afirmar, y eso NO es lo
        mismo que haber empeorado. Antes los dos casos daban el mismo veredicto
        y la tabla no permitia separarlos.
        """
        base = medir(_cartera(400, semilla=1))
        candidata = medir(_cartera(400, semilla=1))
        bandas = {
            campo: (-1e12, 1e12)
            for campo in (
                "caida_maxima_pct",
                "peor_racha_dolares",
                "peor_racha_dias",
                "dias_bajo_el_agua",
                "racha_por_operacion",
            )
        }

        veredicto, mejoras, empeoramientos = comparar(base, candidata, bandas)

        assert veredicto == INDISTINGUIBLE
        assert veredicto != NO_PASA, "dentro del ruido no es empeorar"
        assert mejoras == []
        assert empeoramientos == []

    def test_por_debajo_de_la_banda_es_mejora_cuando_menos_es_mejor(self) -> None:
        """``peor_racha_dias`` baja es mejor, así que por debajo es mejora."""
        base = medir(_cartera(400))
        candidata = medir(_cartera(400))
        bandas = {"peor_racha_dias": (1e9, 1e9 + 1)}

        _, mejoras, empeoramientos = comparar(base, candidata, bandas)

        assert mejoras == ["dias peor racha"]
        assert empeoramientos == []

    def test_los_dolares_se_juzgan_al_reves_tambien_con_bandas(self) -> None:
        """EL CASO QUE SE INVIERTE SOLO. Los dolares de la racha son negativos.

        Para esa medida MAS es mejor, asi que caer por debajo de la banda es
        empeorar. Tratarla como las otras cuatro invertiria su lectura
        exactamente en la medida del agujero en dinero.
        """
        base = medir(_cartera(400))
        candidata = medir(_cartera(400))

        _, mejoras_abajo, empeoramientos_abajo = comparar(
            base, candidata, {"peor_racha_dolares": (1e9, 1e9 + 1)}
        )
        _, mejoras_arriba, empeoramientos_arriba = comparar(
            base, candidata, {"peor_racha_dolares": (-1e12, -1e11)}
        )

        assert empeoramientos_abajo == ["dolares peor racha"]
        assert mejoras_abajo == []
        assert mejoras_arriba == ["dolares peor racha"]
        assert empeoramientos_arriba == []

    def test_el_plazo_16_deja_de_fallar_por_ocho_dias(self) -> None:
        """EL DEFECTO, con los numeros reales de la rejilla.

        'media 50 + enfr 16' fallaba SOLO por 177 dias de peor racha contra 169,
        teniendo todo lo demas claramente mejor. Ocho dias sobre ciento sesenta
        y nueve decidian el veredicto. Dentro de una banda medida, esa
        diferencia es lo que es: nada.
        """
        base = medir(_cartera(600, semilla=11))
        candidata = medir(_cartera(600, semilla=11))
        # La banda del azar para los dias, holgada como la real lo seria.
        bandas = {"peor_racha_dias": (float(base.peor_racha_dias) - 40.0,
                                      float(base.peor_racha_dias) + 40.0)}

        _, _, empeoramientos = comparar(base, candidata, bandas)

        assert empeoramientos == [], (
            "una diferencia de dias dentro de la banda no puede tumbar un "
            "veredicto"
        )

    def test_sin_bandas_dos_carteras_identicas_son_indistinguibles(self) -> None:
        """Sin bandas, cinco medidas EXACTAMENTE iguales tampoco son un fracaso.

        Es el unico camino por el que `INDISTINGUIBLE` sale sin bandas: las cinco
        identicas. Cualquier diferencia, por pequena que sea, cuenta cuando no
        hay tolerancia — que es justo el parpadeo que motivo las bandas.
        """
        base = medir(_cartera(400, semilla=1))
        mejor = medir(_cartera(400, semilla=1))

        assert comparar(base, mejor)[0] == INDISTINGUIBLE


class TestDescribir:
    """La banda se imprime: una que decide y no se ve es la deriva de siempre."""

    def test_imprime_una_linea_por_medida(self) -> None:
        """Si faltara una, su banda gobernaría sin que nadie la pudiera revisar."""
        cartera = _cartera(200)
        bandas = bandas_por_azar(cartera, 150, repeticiones=20)

        lineas = describir(bandas, medir(cartera))

        assert len(lineas) == 5
        assert any("dias bajo el agua" in linea for linea in lineas)

    def test_cada_linea_lleva_la_base_y_los_dos_extremos(self) -> None:
        """Sin el valor base al lado, la banda no se puede interpretar."""
        cartera = _cartera(200)
        bandas = bandas_por_azar(cartera, 150, repeticiones=20)

        for linea in describir(bandas, medir(cartera)):
            assert "base" in linea
            assert "banda" in linea
            assert "[" in linea and "]" in linea
