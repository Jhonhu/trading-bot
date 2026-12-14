"""Tests de la barra de aceptación.

La barra original —"¿baja la racha perdedora máxima?", contada en operaciones—
se usó cuatro veces antes de que apareciera su defecto: un filtro de entrada
reduce el número de operaciones, así que una racha de longitud fija es una
fracción mayor de una actividad menor.

El caso que lo destapó está abajo con su nombre:
``test_reducir_operaciones_no_cuenta_como_reducir_dolor``, con los números
reales de ``media 50 + enfriamiento 42`` (58 rachas sobre 826 operaciones) y del
caso base (64 sobre 1.348).
"""

from __future__ import annotations

from typing import List

import pytest

from src.backtest.replay import MotivoSalida, Operacion
from src.backtest.soportabilidad import (
    INDISTINGUIBLE,
    INTERCAMBIO,
    MEDIDAS,
    NO_PASA,
    PASA,
    PATRIMONIO_INICIAL,
    Soportabilidad,
    caida_maxima_pct,
    comparar,
    dias_bajo_el_agua,
    medir,
)


def _operacion(fecha_salida: str, pnl: float) -> Operacion:
    """Operación cerrada con el resultado y la fecha que importan."""
    return Operacion(
        simbolo="TEST",
        fecha_entrada="2018-01-01",
        precio_entrada=100.0,
        stop=98.0,
        target=108.0,
        fecha_salida=fecha_salida,
        precio_salida=99.0,
        motivo_salida=MotivoSalida.STOP,
        acciones=10,
        confluencia=3,
        comisiones=1.0,
        pnl=pnl,
    )


def _medidas(
    operaciones: int = 1_000,
    caida: float = 0.30,
    racha: int = 50,
    dolares: float = -300_000.0,
    dias: int = 150,
    seca: int = 400,
) -> Soportabilidad:
    """Construye medidas explícitas, para probar solo la comparación."""
    return Soportabilidad(
        operaciones=operaciones,
        caida_maxima_pct=caida,
        peor_racha_operaciones=racha,
        peor_racha_dolares=dolares,
        peor_racha_dias=dias,
        peor_racha_inicio="2022-01-01",
        peor_racha_fin="2022-06-01",
        dias_bajo_el_agua=seca,
        racha_por_operacion=racha / operaciones,
    )


class TestCaidaMaxima:
    """El denominador, que ya produjo un 121,3% imposible una vez."""

    def test_se_mide_sobre_la_equidad_y_no_sobre_el_acumulado(self) -> None:
        """Sobre el pico del acumulado esto serian el 200%, un imposible."""
        operaciones = [
            _operacion("2018-01-01", +1_000.0),
            _operacion("2018-01-02", -2_000.0),
        ]

        caida = caida_maxima_pct(operaciones)

        assert caida == pytest.approx(2_000.0 / (PATRIMONIO_INICIAL + 1_000.0))
        assert caida < 1.0

    def test_una_curva_que_solo_sube_no_tiene_caida(self) -> None:
        """Definición: se mide contra el pico anterior."""
        assert caida_maxima_pct(
            [_operacion("2018-01-01", +100.0), _operacion("2018-01-02", +100.0)]
        ) == 0.0

    def test_toma_la_peor_y_no_la_ultima(self) -> None:
        """Una recuperación posterior no borra el dolor que ya ocurrió."""
        operaciones = [
            _operacion("2018-01-01", -100_000.0),
            _operacion("2018-01-02", +200_000.0),
            _operacion("2018-01-03", -1_000.0),
        ]

        assert caida_maxima_pct(operaciones) == pytest.approx(0.1)


class TestDiasBajoElAgua:
    """La sequía: lo que la caída máxima no mide."""

    def test_mide_los_dias_hasta_recuperar_el_maximo(self) -> None:
        """Baja el 1 de enero y recupera el 1 de marzo: 59 dias."""
        operaciones = [
            _operacion("2018-01-01", +1_000.0),
            _operacion("2018-02-01", -500.0),
            _operacion("2018-03-01", +600.0),
        ]

        assert dias_bajo_el_agua(operaciones) == 59

    def test_una_curva_que_solo_sube_no_tiene_sequia(self) -> None:
        """Cada operación marca un máximo nuevo."""
        operaciones = [
            _operacion("2018-01-01", +100.0),
            _operacion("2018-06-01", +100.0),
        ]

        assert dias_bajo_el_agua(operaciones) == 0

    def test_el_tramo_final_sin_recuperar_cuenta(self) -> None:
        """Terminar bajo el agua es un hecho, no un dato que falte.

        Descartarlo premiaria a las configuraciones que acaban peor: les
        borraria del expediente justo su peor tramo.
        """
        operaciones = [
            _operacion("2018-01-01", +1_000.0),
            _operacion("2018-02-01", -500.0),
            _operacion("2018-12-01", -100.0),
        ]

        assert dias_bajo_el_agua(operaciones) == 334

    def test_sin_operaciones_la_sequia_es_cero(self) -> None:
        """No operar no es estar bajo el agua."""
        assert dias_bajo_el_agua([]) == 0


class TestMedir:
    """Las cuatro medidas juntas."""

    def test_toma_la_racha_mas_larga_con_sus_dolares_y_dias(self) -> None:
        """La peor racha es la más larga, y arrastra sus propias cifras."""
        operaciones = [
            _operacion("2018-01-01", -100.0),
            _operacion("2018-01-02", +500.0),
            _operacion("2018-02-01", -200.0),
            _operacion("2018-02-02", -300.0),
            _operacion("2018-03-01", -400.0),
        ]

        medidas = medir(operaciones)

        assert medidas.peor_racha_operaciones == 3
        assert medidas.peor_racha_dolares == pytest.approx(-900.0)
        assert medidas.peor_racha_inicio == "2018-02-01"
        assert medidas.peor_racha_fin == "2018-03-01"
        assert medidas.peor_racha_dias == 28

    def test_la_racha_por_operacion_usa_el_total_de_operaciones(self) -> None:
        """Es la medida que corrige el defecto de la barra original."""
        operaciones = [_operacion(f"2018-01-{d:02d}", -100.0) for d in range(1, 5)]
        operaciones.append(_operacion("2018-01-05", +100.0))

        medidas = medir(operaciones)

        assert medidas.operaciones == 5
        assert medidas.peor_racha_operaciones == 4
        assert medidas.racha_por_operacion == pytest.approx(0.8)

    def test_sin_operaciones_todo_es_cero(self) -> None:
        """Cero significa "no operé", no "no dolió"."""
        medidas = medir([])

        assert medidas.operaciones == 0
        assert medidas.peor_racha_operaciones == 0
        assert medidas.racha_por_operacion == 0.0

    def test_sin_perdedoras_no_hay_racha(self) -> None:
        """Una cartera que nunca perdió no tiene peor racha que informar."""
        medidas = medir([_operacion("2018-01-01", +100.0)])

        assert medidas.peor_racha_operaciones == 0
        assert medidas.peor_racha_inicio == ""


class TestElVeredicto:
    """Estricto a propósito: ninguna de las cuatro puede empeorar."""

    def test_mejorar_todas_pasa(self) -> None:
        """El único caso que es una mejora de soportabilidad sin matices.

        Mueve LAS CINCO a proposito. La primera version de este test dejaba la
        sequia igual, asi que seguia contando 4 mejoras y dejo de cubrir la
        quinta medida en el momento en que se agrego: una prueba que se queda
        corta en silencio es peor que no tenerla.
        """
        referencia = _medidas()
        candidata = _medidas(
            operaciones=1_000,
            caida=0.20,
            racha=40,
            dolares=-200_000.0,
            dias=100,
            seca=300,
        )

        veredicto, mejoras, empeoramientos = comparar(referencia, candidata)

        assert veredicto == PASA
        assert empeoramientos == []
        assert len(mejoras) == len(MEDIDAS)

    def test_mejorar_tres_y_empeorar_una_es_un_intercambio(self) -> None:
        """No es una mejora: es una decisión del usuario, no del script.

        Es la regla que habria frenado la tentacion de adoptar
        'media 50 + enfriamiento 42'.
        """
        referencia = _medidas()
        candidata = _medidas(
            operaciones=1_000, caida=0.20, racha=40, dolares=-200_000.0, dias=300
        )

        veredicto, mejoras, empeoramientos = comparar(referencia, candidata)

        assert veredicto == INTERCAMBIO
        assert "dias peor racha" in empeoramientos
        assert len(mejoras) == 3

    def test_empeorar_todas_no_pasa(self) -> None:
        """El caso evidente."""
        referencia = _medidas()
        candidata = _medidas(
            operaciones=1_000,
            caida=0.40,
            racha=60,
            dolares=-400_000.0,
            dias=200,
            seca=500,
        )

        veredicto, _, empeoramientos = comparar(referencia, candidata)

        assert veredicto == NO_PASA
        assert len(empeoramientos) == len(MEDIDAS)

    def test_no_cambiar_nada_es_indistinguible_no_un_fracaso(self) -> None:
        """Igualar la referencia no es mejorarla, pero tampoco es empeorarla.

        Hasta el 13/10/2026 esto devolvia ``NO_PASA``, el mismo veredicto que
        "alguna medida empeoro", y en la tabla los dos casos se leian igual.
        """
        veredicto, mejoras, empeoramientos = comparar(_medidas(), _medidas())

        assert veredicto == INDISTINGUIBLE
        assert veredicto != NO_PASA, "no es lo mismo no cambiar que empeorar"
        assert mejoras == []
        assert empeoramientos == []

    def test_cinco_mejoras_dentro_de_la_banda_son_indistinguibles(self) -> None:
        """EL CASO REAL del 13/10/2026, con sus numeros.

        Al releer la rejilla del enfriamiento con el dimensionado alineado,
        ``media 50 + enfr 17`` mejoraba las CINCO medidas respecto a la base y
        salia ``NO PASA``. No era un defecto: las cinco mejoras estaban DENTRO
        de la banda del azar, asi que ninguna contaba. Pero con el veredicto de
        entonces esa fila era indistinguible de una que empeorara, y leerla como
        fracaso hacia parecer ISLA a lo que solo era ruido — y de eso dependia si
        la regla congelada se sostenia.

        Los numeros son los de la corrida: base y candidata reales, bandas
        reales.
        """
        base = _medidas(
            operaciones=1_211, caida=0.2530, dolares=-288_797.0, dias=116, seca=1_557
        )
        # `racha` se fija para que `racha / operaciones` de el 3,85% real de la
        # corrida: el helper la deriva, y dejarla en su defecto habria dado
        # 4,82% -peor que la base- y la prueba habria medido otra cosa.
        candidata = _medidas(
            operaciones=1_038, caida=0.2240, dolares=-233_882.0, dias=109,
            seca=1_533, racha=40
        )
        bandas = {
            "caida_maxima_pct": (0.2002, 0.2796),
            "peor_racha_dolares": (-300_662.0, -213_686.0),
            "peor_racha_dias": (109, 179),
            "dias_bajo_el_agua": (868, 1_785),
            "racha_por_operacion": (0.0380, 0.0554),
        }

        # Sin bandas, las cinco mejoran y el veredicto es PASA.
        sin_bandas, mejoras_sin, _ = comparar(base, candidata)
        assert sin_bandas == PASA
        assert len(mejoras_sin) == len(MEDIDAS)

        # Con las bandas medidas, ninguna sale del ruido.
        con_bandas, mejoras, empeoramientos = comparar(base, candidata, bandas)

        assert con_bandas == INDISTINGUIBLE
        assert mejoras == []
        assert empeoramientos == []

    def test_los_dolares_se_juzgan_con_su_signo(self) -> None:
        """EL CASO QUE SE INVIERTE SOLO. Los dolares de la racha son negativos.

        Tratarlos como las otras tres medidas invertiria su lectura
        exactamente en la medida del agujero en dinero: -400.000 saldria como
        mejor que -200.000 porque es un numero menor.
        """
        referencia = _medidas(dolares=-200_000.0)
        peor_en_dinero = _medidas(dolares=-400_000.0)
        mejor_en_dinero = _medidas(dolares=-100_000.0)

        veredicto_peor, _, empeoramientos = comparar(referencia, peor_en_dinero)
        veredicto_mejor, mejoras, _ = comparar(referencia, mejor_en_dinero)

        assert veredicto_peor == NO_PASA
        assert "dolares peor racha" in empeoramientos
        assert veredicto_mejor == PASA
        assert "dolares peor racha" in mejoras

    def test_reducir_operaciones_no_cuenta_como_reducir_dolor(self) -> None:
        """EL DEFECTO DE LA BARRA ORIGINAL, con los numeros reales.

        'media 50 + enfriamiento 42' bajo la racha de 64 a 58 y parecia una
        mejora. Pero lo hizo con 826 operaciones en vez de 1.348: la racha paso
        del 4,75% de la actividad al 7,02%. La barra vieja veia una mejora
        donde la nueva ve el peor resultado de las diez configuraciones.
        """
        base = _medidas(operaciones=1_348, racha=64, dias=169, dolares=-362_788.0)
        candidata = _medidas(
            operaciones=826, caida=0.248, racha=58, dias=311, dolares=-335_519.0
        )

        assert candidata.peor_racha_operaciones < base.peor_racha_operaciones
        assert candidata.racha_por_operacion > base.racha_por_operacion

        veredicto, mejoras, empeoramientos = comparar(base, candidata)

        assert veredicto == INTERCAMBIO
        assert "racha / operacion" in empeoramientos
        assert "dias peor racha" in empeoramientos
        assert "dolares peor racha" in mejoras


class TestLaBarraEstaCompleta:
    """Lo que se imprime y lo que gobierna tienen que ser lo mismo."""

    def test_son_cinco_medidas(self) -> None:
        """Si alguien agrega una sexta sin tocar la cabecera, esto lo avisa.

        El defecto que este test previene ya ocurrio: la sequia se imprimia en
        la tabla y no contaba para el veredicto. Una columna en pantalla que el
        veredicto ignora es la deriva de siempre.
        """
        assert len(MEDIDAS) == 5

    def test_cada_medida_existe_en_el_dataclass(self) -> None:
        """Un nombre de campo mal escrito haría que esa medida no se juzgara.

        ``getattr`` sobre un campo inexistente reventaria, pero solo al
        comparar: este test lo detecta sin necesidad de una cartera.
        """
        campos = {campo for campo, _, _ in MEDIDAS}
        medidas = _medidas()
        for campo in campos:
            assert hasattr(medidas, campo), campo

    def test_la_sequia_participa_en_el_veredicto(self) -> None:
        """Era la que se imprimia sin contar. Sola, basta para no pasar."""
        referencia = _medidas(seca=400)
        candidata = _medidas(seca=900)

        veredicto, mejoras, empeoramientos = comparar(referencia, candidata)

        assert veredicto == NO_PASA
        assert empeoramientos == ["dias bajo el agua"]
        assert mejoras == []
