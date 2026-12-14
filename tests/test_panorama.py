"""Tests de la aritmética del panorama mecánico.

El panorama es la capa gratuita: todo lo que hay aquí se calcula sin gastar una
sola llamada a Claude. Por eso estas pruebas se centran en dos cosas que, si se
rompen en silencio, nadie notaría hasta que el bot mandara cifras equivocadas:

1. Que los niveles mecánicos son **los mismos** que los del estudio fuera de
   muestra. La implementación está duplicada a propósito (producción no importa
   el simulador), así que la prueba de equivalencia es lo único que impide que
   las dos se separen.
2. Que la huella de cambio ignora el precio. Si dejara de ignorarlo, el aviso
   "cuando cambie algo" se volvería un aviso cada 30 minutos y el usuario
   dejaría de leerlo.
"""

from __future__ import annotations

import pytest

from src.analysis.panorama import (
    FilaPanorama,
    Panorama,
    Zona,
    avance,
    calcular_niveles_mecanicos,
    clasificar_zona,
    porcentaje_hasta,
    zonas_previas,
)
from src.backtest.replay import ParametrosReplay, calcular_niveles

# Los mismos límites que rigen en `config/risk_config.yaml` el 28/09/2026.
MULTIPLO_ATR = 2.0
STOP_MIN = 0.015
STOP_MAX = 0.08
RATIO = 4.0


def niveles(precio: float, atr: float):
    """Atajo para invocar los niveles mecánicos con la configuración vigente."""
    return calcular_niveles_mecanicos(
        precio_entrada=precio,
        atr=atr,
        multiplo_atr=MULTIPLO_ATR,
        distancia_minima_pct=STOP_MIN,
        distancia_maxima_pct=STOP_MAX,
        ratio_riesgo_beneficio=RATIO,
    )


class TestEquivalenciaConElEstudio:
    """El panorama debe enseñar la operación que el walk-forward midió."""

    @pytest.mark.parametrize(
        "precio, atr",
        [
            (100.0, 2.0),  # caso central: el ATR manda
            (100.0, 0.10),  # ATR diminuto: manda el suelo del 1,5%
            (100.0, 20.0),  # ATR enorme: manda el techo del 8%
            (201.35, 3.87),  # TTWO real
            (12.5, 0.4),  # precio bajo
            (874.2, 19.6),  # precio alto
        ],
    )
    def test_los_niveles_coinciden_con_el_simulador(self, precio: float, atr: float) -> None:
        """La réplica de producción y la del simulador dan el mismo número.

        Si esta prueba se pone roja, alguien cambió una de las dos
        implementaciones: el panorama estaría enseñando una operación distinta
        de la que tiene evidencia medida.
        """
        params = ParametrosReplay(
            multiplo_atr_stop=MULTIPLO_ATR,
            distancia_stop_minima_pct=STOP_MIN,
            distancia_stop_maxima_pct=STOP_MAX,
            ratio_riesgo_beneficio=RATIO,
        )
        esperado_stop, esperado_target = calcular_niveles(precio, atr, params)
        stop, target = niveles(precio, atr)

        assert stop == pytest.approx(esperado_stop)
        assert target == pytest.approx(esperado_target)

    def test_el_target_se_calcula_sobre_el_riesgo_recortado(self) -> None:
        """Con un ATR enorme el target sale del stop recortado, no del que pedía el ATR."""
        precio, atr = 100.0, 50.0  # 2 × ATR = 100, muy por encima del techo
        stop, target = niveles(precio, atr)

        assert stop == pytest.approx(92.0)  # techo del 8%
        # 8 de riesgo × 4.0, no 100 × 4.0.
        assert target == pytest.approx(132.0)

    def test_precio_no_positivo_es_error(self) -> None:
        """Sin precio no hay operación que describir; inventarla sería peor."""
        with pytest.raises(ValueError):
            niveles(0.0, 1.0)


class TestAvanceYPorcentajes:
    """Las cifras que el usuario pidió explícitamente: USD y %."""

    def test_avance_en_el_punto_medio(self) -> None:
        assert avance(110.0, 100.0, 120.0) == pytest.approx(0.5)

    def test_avance_bajo_el_stop_es_negativo(self) -> None:
        assert avance(95.0, 100.0, 120.0) == pytest.approx(-0.25)

    def test_niveles_degenerados_no_devuelven_numero(self) -> None:
        """Con target por debajo del stop la pregunta no tiene respuesta."""
        assert avance(110.0, 120.0, 100.0) is None

    def test_porcentaje_al_stop_es_negativo(self) -> None:
        assert porcentaje_hasta(100.0, 92.0) == pytest.approx(-0.08)

    def test_porcentaje_al_target_es_positivo(self) -> None:
        assert porcentaje_hasta(100.0, 132.0) == pytest.approx(0.32)

    def test_sin_nivel_no_hay_porcentaje(self) -> None:
        assert porcentaje_hasta(100.0, None) is None


class TestZonas:
    """Los tramos que deciden cuándo vale la pena hablar."""

    def test_junto_al_stop(self) -> None:
        # Recorrido 100→140. El 10% del recorrido es 104.
        assert clasificar_zona(104.0, 100.0, 140.0) is Zona.JUNTO_AL_STOP

    def test_camino(self) -> None:
        assert clasificar_zona(120.0, 100.0, 140.0) is Zona.CAMINO

    def test_junto_al_target(self) -> None:
        assert clasificar_zona(136.0, 100.0, 140.0) is Zona.JUNTO_AL_TARGET

    def test_bajo_el_stop(self) -> None:
        assert clasificar_zona(99.0, 100.0, 140.0) is Zona.BAJO_EL_STOP

    def test_sobre_el_target(self) -> None:
        assert clasificar_zona(141.0, 100.0, 140.0) is Zona.SOBRE_EL_TARGET

    def test_niveles_degenerados_no_tienen_zona(self) -> None:
        assert clasificar_zona(110.0, 140.0, 100.0) is None


class TestHisteresis:
    """Sin histéresis, un precio quieto en la frontera manda un aviso cada media hora."""

    def test_un_roce_de_la_frontera_no_saca_de_la_zona(self) -> None:
        """A 106.4 el avance es 0.16: cruzó el 15%, pero no el 15%+3%."""
        zona = clasificar_zona(106.4, 100.0, 140.0, zona_previa=Zona.JUNTO_AL_STOP)
        assert zona is Zona.JUNTO_AL_STOP

    def test_un_cruce_con_conviccion_si_saca_de_la_zona(self) -> None:
        """A 108.1 el avance es 0.2025: rebasa el 18% y el cambio es real."""
        zona = clasificar_zona(108.1, 100.0, 140.0, zona_previa=Zona.JUNTO_AL_STOP)
        assert zona is Zona.CAMINO

    def test_la_histeresis_no_dificulta_entrar_en_la_zona_de_peligro(self) -> None:
        """Viniendo de CAMINO, acercarse al stop se detecta a la primera.

        Asimetría deliberada: cuesta salir de una zona, nunca cuesta entrar. Un
        aviso tardío de "tu posición está junto al stop" no sirve de nada.
        """
        # 111.0 está por encima del 15% pero por debajo del 15% menos 3%.
        assert clasificar_zona(111.0, 100.0, 140.0, zona_previa=Zona.CAMINO) is Zona.CAMINO
        # 104.0 está claramente dentro: se detecta pese a venir de CAMINO.
        assert (
            clasificar_zona(104.0, 100.0, 140.0, zona_previa=Zona.CAMINO) is Zona.JUNTO_AL_STOP
        )


class TestHuellaDeCambio:
    """La huella es lo que decide si el bot habla. Su diseño es el punto clave."""

    @staticmethod
    def _fila(**cambios) -> FilaPanorama:
        base = dict(
            simbolo="NVDA",
            precio=110.0,
            confluencia=4,
            confluencia_minima=3,
            califica=True,
            stop=100.0,
            target=140.0,
            zona=Zona.CAMINO,
            cantidad=100,
        )
        base.update(cambios)
        return FilaPanorama(**base)

    def test_el_precio_no_cambia_la_huella(self) -> None:
        """El precio se mueve siempre; si contara, habría mensaje cada ciclo."""
        antes = Panorama(filas=[self._fila(precio=110.0)])
        despues = Panorama(filas=[self._fila(precio=118.0)])
        assert antes.huella() == despues.huella()

    def test_cambiar_de_zona_si_cambia_la_huella(self) -> None:
        antes = Panorama(filas=[self._fila(zona=Zona.CAMINO)])
        despues = Panorama(filas=[self._fila(zona=Zona.JUNTO_AL_TARGET)])
        assert antes.huella() != despues.huella()

    def test_empezar_a_calificar_cambia_la_huella(self) -> None:
        antes = Panorama(filas=[self._fila(califica=False, confluencia=2)])
        despues = Panorama(filas=[self._fila(califica=True, confluencia=3)])
        assert antes.huella() != despues.huella()

    def test_entrar_en_halt_cambia_la_huella(self) -> None:
        antes = Panorama(filas=[self._fila(halted=False)])
        despues = Panorama(filas=[self._fila(halted=True)])
        assert antes.huella() != despues.huella()

    def test_abrir_posicion_cambia_la_huella(self) -> None:
        antes = Panorama(filas=[self._fila(hay_posicion=False)])
        despues = Panorama(filas=[self._fila(hay_posicion=True)])
        assert antes.huella() != despues.huella()

    def test_que_el_riesgo_empiece_a_bloquear_cambia_la_huella(self) -> None:
        """Pasar de comprable a bloqueado por el tope es información, no ruido."""
        antes = Panorama(filas=[self._fila(bloqueo=None)])
        despues = Panorama(filas=[self._fila(bloqueo="Tope de 8 posiciones alcanzado.")])
        assert antes.huella() != despues.huella()

    def test_la_clave_legible_nombra_la_puerta_que_bloqueo(self) -> None:
        """"bloqueado" no sirve para diagnosticar: hay seis puertas distintas.

        El 29/09/2026 el panorama se envió en 10 de 13 pasadas y la sospecha
        principal era que una puerta de riesgo oscilaba. Sin el código, el log
        no puede distinguir cuál.
        """
        fila = self._fila(
            bloqueo="La posición requiere $333,214.08 pero el poder de compra es $330,000.00.",
            codigo_bloqueo="capital_insuficiente",
        )
        assert "bloqueo=capital_insuficiente" in fila.clave_legible()

    def test_el_texto_del_bloqueo_no_entra_en_la_clave(self) -> None:
        """El texto lleva cifras que cambian en cada pasada.

        Si entrara en la clave, la huella cambiaría por unos centavos de
        diferencia en el precio y el panorama volvería a hablar cada media hora.
        """
        una = self._fila(bloqueo="requiere $333,214.08", codigo_bloqueo="capital_insuficiente")
        otra = self._fila(bloqueo="requiere $333,891.44", codigo_bloqueo="capital_insuficiente")
        assert una.clave_legible() == otra.clave_legible()
        assert Panorama(filas=[una]).huella() == Panorama(filas=[otra]).huella()

    def test_la_evaluacion_mecanica_no_cambia_la_huella(self) -> None:
        """Lo que el libro lee no debe hacer hablar al panorama.

        La evaluación mecánica se calcula para TODOS los símbolos, también los
        que ya tienen posición y no se enseñan. Si entrara en la clave, el
        panorama volvería a parpadear cuando una puerta de riesgo oscilara en un
        símbolo que ni aparece en el mensaje.
        """
        from src.analysis.panorama import EvaluacionMecanica

        sin = self._fila(mecanica=None)
        con = self._fila(
            mecanica=EvaluacionMecanica(stop=100.0, target=140.0, cantidad=50)
        )
        bloqueada = self._fila(
            mecanica=EvaluacionMecanica(
                stop=100.0, target=140.0, cantidad=0, codigo_bloqueo="capital_insuficiente"
            )
        )

        assert Panorama(filas=[sin]).huella() == Panorama(filas=[con]).huella()
        assert Panorama(filas=[con]).huella() == Panorama(filas=[bloqueada]).huella()

    def test_el_orden_de_las_filas_no_cambia_la_huella(self) -> None:
        """Si el orden contara, el bot hablaría por cómo IB devolvió la lista."""
        una = self._fila(simbolo="NVDA")
        otra = self._fila(simbolo="MSFT")
        assert Panorama(filas=[una, otra]).huella() == Panorama(filas=[otra, una]).huella()


class TestSeleccionYOrden:
    """Qué se enseña primero cuando el mensaje es largo."""

    @staticmethod
    def _fila(**cambios) -> FilaPanorama:
        base = dict(
            simbolo="X",
            precio=110.0,
            confluencia=3,
            confluencia_minima=3,
            califica=True,
            stop=100.0,
            target=140.0,
            cantidad=10,
        )
        base.update(cambios)
        return FilaPanorama(**base)

    def test_un_simbolo_con_posicion_no_es_candidato(self) -> None:
        assert not self._fila(hay_posicion=True).es_candidato

    def test_un_simbolo_halted_no_es_candidato(self) -> None:
        assert not self._fila(halted=True).es_candidato

    def test_un_simbolo_bloqueado_por_riesgo_no_es_candidato(self) -> None:
        assert not self._fila(bloqueo="Tope alcanzado.").es_candidato

    def test_sin_cantidad_no_es_candidato(self) -> None:
        """Un tamaño de cero acciones no es una compra, por mucho que califique."""
        assert not self._fila(cantidad=0).es_candidato

    def test_los_candidatos_salen_por_confluencia_descendente(self) -> None:
        panorama = Panorama(
            filas=[
                self._fila(simbolo="AAA", confluencia=3),
                self._fila(simbolo="BBB", confluencia=5),
                self._fila(simbolo="CCC", confluencia=4),
            ]
        )
        assert [fila.simbolo for fila in panorama.candidatos] == ["BBB", "CCC", "AAA"]

    def test_las_posiciones_salen_de_la_mas_cercana_al_stop(self) -> None:
        """Si el usuario solo lee la primera línea, tiene que ser la que peligra."""
        panorama = Panorama(
            filas=[
                self._fila(simbolo="LEJOS", hay_posicion=True, precio=135.0),
                self._fila(simbolo="CERCA", hay_posicion=True, precio=102.0),
            ]
        )
        assert [fila.simbolo for fila in panorama.posiciones] == ["CERCA", "LEJOS"]

    def test_zonas_previas_omite_las_filas_sin_zona(self) -> None:
        filas = [
            self._fila(simbolo="CON", zona=Zona.CAMINO),
            self._fila(simbolo="SIN", zona=None),
        ]
        assert zonas_previas(filas) == {"CON": Zona.CAMINO}
