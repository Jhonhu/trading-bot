"""Tests del simulador de repetición de señales.

El simulador contesta una pregunta concreta: sobre histórico real, ¿cuántas
veces habría disparado el filtro de confluencia y qué habría pasado después?

Lo que NO simula, y por eso no se le puede pedir: la capa de Claude. En
producción el filtro técnico solo decide si vale la pena *preguntar*; Claude
propone o descarta la entrada y fija los niveles. Reconstruir eso exigiría
miles de llamadas y el contexto de noticias de cada día histórico. El
simulador usa en su lugar una regla mecánica de stop y target, así que sus
resultados hablan del **umbral de confluencia**, no del sistema completo.

Las barras de estos tests son sintéticas y deterministas a propósito: cada
resultado esperado se puede calcular a mano.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd
import pytest

from src.backtest.replay import (
    MotivoSalida,
    ParametrosReplay,
    calcular_niveles,
    repetir_senales,
    resolver_salida,
)


def _barras(filas: List[Dict[str, Any]]) -> pd.DataFrame:
    """Construye un marco de velas a partir de filas explícitas.

    Args:
        filas: Cada una con ``date``, ``open``, ``high``, ``low``, ``close``.

    Returns:
        El ``DataFrame`` con la columna de volumen rellenada.
    """
    for fila in filas:
        fila.setdefault("volume", 1_000_000.0)
    return pd.DataFrame(filas)


class AnalizadorFalso:
    """Analizador que devuelve una confluencia predefinida por índice de vela.

    Permite probar la mecánica del simulador —entradas, salidas, apilamiento,
    cadencia— sin depender de que unas velas sintéticas produzcan de verdad
    ciertos indicadores.

    Attributes:
        por_indice: Confluencia a devolver para cada índice de la última vela.
    """

    def __init__(self, por_indice: Dict[int, int]) -> None:
        """Inicializa el doble.

        Args:
            por_indice: Mapa ``{índice de la última vela: indicadores alcistas}``.
        """
        self.por_indice = por_indice
        self.consultas: List[int] = []

    def indicadores_alcistas(self, marco: pd.DataFrame) -> Optional[int]:
        """Devuelve la confluencia configurada para la última vela del marco."""
        indice = len(marco) - 1
        self.consultas.append(indice)
        return self.por_indice.get(indice)


# ===========================================================================
# Niveles mecánicos
# ===========================================================================
class TestCalculoDeNiveles:
    """El stop sale del ATR, recortado a los límites que exige el validador."""

    def test_el_stop_es_un_multiplo_del_atr(self) -> None:
        """Con el ATR dentro de los límites, manda el múltiplo."""
        params = ParametrosReplay(multiplo_atr_stop=2.0, ratio_riesgo_beneficio=1.5)

        stop, target = calcular_niveles(precio_entrada=100.0, atr=2.0, params=params)

        assert stop == pytest.approx(96.0)
        assert target == pytest.approx(106.0)

    def test_un_atr_diminuto_se_recorta_al_minimo(self) -> None:
        """Un stop del 0.2% se ejecutaría por ruido: el validador exige 1.5%."""
        params = ParametrosReplay(multiplo_atr_stop=2.0, distancia_stop_minima_pct=0.015)

        stop, _ = calcular_niveles(precio_entrada=100.0, atr=0.05, params=params)

        assert stop == pytest.approx(98.5)

    def test_un_atr_enorme_se_recorta_al_maximo(self) -> None:
        """Un stop del 30% rompe el tope de riesgo por operación."""
        params = ParametrosReplay(multiplo_atr_stop=2.0, distancia_stop_maxima_pct=0.08)

        stop, _ = calcular_niveles(precio_entrada=100.0, atr=15.0, params=params)

        assert stop == pytest.approx(92.0)

    def test_el_target_respeta_el_ratio_sobre_el_stop_ya_recortado(self) -> None:
        """El ratio se aplica al riesgo real, no al que pedía el ATR."""
        params = ParametrosReplay(
            multiplo_atr_stop=2.0, distancia_stop_maxima_pct=0.08, ratio_riesgo_beneficio=1.5
        )

        stop, target = calcular_niveles(precio_entrada=100.0, atr=15.0, params=params)

        assert stop == pytest.approx(92.0)
        assert target == pytest.approx(112.0)


# ===========================================================================
# Resolución de la salida
# ===========================================================================
class TestResolucionDeSalida:
    """Qué toca primero, el stop o el target."""

    def test_el_target_cierra_la_operacion(self) -> None:
        """Una vela cuyo máximo alcanza el target cierra ahí."""
        barras = _barras(
            [
                {"date": "2026-01-02", "open": 100, "high": 103, "low": 99, "close": 102},
                {"date": "2026-01-05", "open": 102, "high": 107, "low": 101, "close": 106},
            ]
        )

        indice, precio, motivo = resolver_salida(barras, 0, stop=96.0, target=106.0, maximo_velas=10)

        assert indice == 1
        assert precio == pytest.approx(106.0)
        assert motivo is MotivoSalida.TARGET

    def test_el_stop_cierra_la_operacion(self) -> None:
        """Una vela cuyo mínimo perfora el stop cierra ahí."""
        barras = _barras(
            [
                {"date": "2026-01-02", "open": 100, "high": 101, "low": 99, "close": 100},
                {"date": "2026-01-05", "open": 100, "high": 100, "low": 94, "close": 95},
            ]
        )

        indice, precio, motivo = resolver_salida(barras, 0, stop=96.0, target=106.0, maximo_velas=10)

        assert indice == 1
        assert precio == pytest.approx(96.0)
        assert motivo is MotivoSalida.STOP

    def test_si_una_vela_toca_ambos_se_asume_el_stop(self) -> None:
        """Sin datos intradía no se sabe el orden; se supone el peor caso.

        Suponer el target inflaría los resultados justo en las velas más
        volátiles, que son las que más pesan.
        """
        barras = _barras(
            [
                {"date": "2026-01-02", "open": 100, "high": 101, "low": 99, "close": 100},
                {"date": "2026-01-05", "open": 100, "high": 108, "low": 94, "close": 104},
            ]
        )

        indice, precio, motivo = resolver_salida(barras, 0, stop=96.0, target=106.0, maximo_velas=10)

        assert motivo is MotivoSalida.STOP
        assert precio == pytest.approx(96.0)

    def test_sin_toque_se_cierra_al_agotarse_el_plazo(self) -> None:
        """El plazo máximo evita operaciones abiertas para siempre."""
        barras = _barras(
            [
                {"date": "2026-01-02", "open": 100, "high": 101, "low": 99, "close": 100},
                {"date": "2026-01-05", "open": 100, "high": 101, "low": 99, "close": 100},
                {"date": "2026-01-06", "open": 100, "high": 102, "low": 99, "close": 101},
            ]
        )

        indice, precio, motivo = resolver_salida(barras, 0, stop=96.0, target=106.0, maximo_velas=2)

        assert indice == 2
        assert precio == pytest.approx(101.0)
        assert motivo is MotivoSalida.PLAZO

    def test_una_operacion_sin_velas_siguientes_queda_abierta(self) -> None:
        """La última señal del histórico no se puede resolver: no se cuenta."""
        barras = _barras(
            [{"date": "2026-01-02", "open": 100, "high": 101, "low": 99, "close": 100}]
        )

        resultado = resolver_salida(barras, 0, stop=96.0, target=106.0, maximo_velas=10)

        assert resultado is None


# ===========================================================================
# Repetición completa
# ===========================================================================
class TestRepeticionDeSenales:
    """La mecánica del recorrido: sin mirar al futuro y sin apilar."""

    def _serie_plana(self, velas: int, precio: float = 100.0) -> pd.DataFrame:
        """Construye una serie plana con fechas hábiles consecutivas."""
        fechas = pd.bdate_range("2026-01-05", periods=velas)
        return _barras(
            [
                {
                    "date": fecha.strftime("%Y-%m-%d"),
                    "open": precio,
                    "high": precio + 0.5,
                    "low": precio - 0.5,
                    "close": precio,
                }
                for fecha in fechas
            ]
        )

    def test_la_entrada_usa_la_apertura_de_la_vela_siguiente(self) -> None:
        """Entrar al cierre de la vela que generó la señal sería mirar al futuro."""
        barras = self._serie_plana(12)
        barras.loc[6, "open"] = 110.0
        barras.loc[6, "high"] = 130.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3, maximo_velas_en_posicion=5, periodo_atr=3
            ),
        )

        assert len(resultado.operaciones) == 1
        assert resultado.operaciones[0].precio_entrada == pytest.approx(110.0)

    def test_una_confluencia_baja_no_abre_operacion(self) -> None:
        """Es el umbral que se está midiendo: por debajo no pasa nada."""
        resultado = repetir_senales(
            simbolo="TEST",
            barras=self._serie_plana(6),
            analizador=AnalizadorFalso({2: 2}),
            params=ParametrosReplay(confluencia_minima=3),
        )

        assert resultado.operaciones == []
        assert resultado.senales == 0

    def test_no_se_apilan_posiciones_en_el_mismo_simbolo(self) -> None:
        """El bot real lo prohíbe con ``prevent_position_stacking``."""
        barras = self._serie_plana(12)

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4, 6: 4, 7: 4}),
            params=ParametrosReplay(
                confluencia_minima=3, maximo_velas_en_posicion=5, periodo_atr=3
            ),
        )

        assert len(resultado.operaciones) == 1
        assert resultado.senales_omitidas_por_posicion_abierta == 2

    def test_la_cadencia_descarta_las_senales_de_otros_dias(self) -> None:
        """El bot solo evalúa entradas lunes y viernes: dos ocasiones por semana.

        Es la restricción estructural que conviene medir aparte del umbral.
        """
        barras = self._serie_plana(10)
        # bdate_range desde el lunes 2026-01-05: índice 2 es miércoles.
        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({2: 4}),
            params=ParametrosReplay(
                confluencia_minima=3, dias_de_evaluacion=frozenset({0, 4})
            ),
        )

        assert resultado.operaciones == []
        assert resultado.senales_omitidas_por_cadencia == 1

    def test_el_tamano_respeta_el_riesgo_por_operacion(self) -> None:
        """El tamaño sale del PEOR llenado posible, no de la referencia.

        Hasta el 13/10/2026 esta prueba exigía 5.000 acciones: 2% de $1.000.000
        dividido por los $4 que van de la referencia al stop. Eso hacía que el
        riesgo fuera exactamente el presupuesto, y producción dejó de dimensionar
        así el 12/10/2026 — ahora divide por la distancia desde el precio límite,
        que es el peor llenado que una orden límite puede darte.

        El valor esperado se DERIVA de la regla en vez de escribirse. Si se
        pegara el número, la prueba diría el resultado y no la regla, y volvería
        a pasar cuando alguien cambiara la regla y recalculara el número.
        """
        barras = self._serie_plana(12)
        params = ParametrosReplay(
            confluencia_minima=3,
            multiplo_atr_stop=2.0,
            distancia_stop_minima_pct=0.04,
            riesgo_por_operacion=0.02,
            patrimonio_inicial=1_000_000.0,
            maximo_velas_en_posicion=4,
            periodo_atr=3,
        )

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=params,
        )

        operacion = resultado.operaciones[0]
        presupuesto = params.patrimonio_inicial * params.riesgo_por_operacion
        peor_llenado = 100.0 * (1 + params.margen_entrada_pct)
        esperado = int(presupuesto / (peor_llenado - operacion.stop))

        assert operacion.acciones == esperado
        # Y menos que con la regla vieja, que dividía por la distancia desde la
        # referencia. El recorte es la propiedad; el número es su consecuencia.
        assert operacion.acciones < int(presupuesto / (100.0 - operacion.stop))

    def test_el_pnl_sale_de_los_precios_reales_de_entrada_y_salida(self) -> None:
        """Entrada 100, stop 4 abajo, target 6 arriba, 5.000 acciones: +$30.000."""
        barras = self._serie_plana(12)
        barras.loc[8, "high"] = 200.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                distancia_stop_minima_pct=0.04,
                ratio_riesgo_beneficio=1.5,
                maximo_velas_en_posicion=5,
                periodo_atr=3,
            ),
        )

        operacion = resultado.operaciones[0]
        assert operacion.precio_entrada == pytest.approx(100.0)
        assert operacion.stop == pytest.approx(96.0)
        assert operacion.target == pytest.approx(106.0)
        assert operacion.precio_salida == pytest.approx(106.0)
        # El P&L sale de los precios REALES y del tamaño que se tomó, que desde
        # el 13/10/2026 es menor: se dimensiona desde el precio límite.
        esperado = operacion.acciones * (
            operacion.precio_salida - operacion.precio_entrada
        )
        assert operacion.pnl == pytest.approx(esperado)
        assert resultado.pnl_total == pytest.approx(esperado)

    def test_la_tasa_de_acierto_cuenta_operaciones_cerradas(self) -> None:
        """Sin operaciones no hay tasa: devolver 0% mentiría."""
        resultado = repetir_senales(
            simbolo="TEST",
            barras=self._serie_plana(6),
            analizador=AnalizadorFalso({}),
            params=ParametrosReplay(confluencia_minima=3),
        )

        assert resultado.tasa_acierto is None


# ===========================================================================
# Costes de operar
# ===========================================================================
class TestCostesDeOperar:
    """Comisión y deslizamiento se restan del resultado.

    Sin ellos el simulador mide una estrategia que nadie puede ejecutar. El
    deslizamiento importa especialmente aquí: el bot opera con datos diferidos
    y su deriva medida a 15 minutos es p90 = 0,6%, que sobre el tamaño que
    dimensiona el 2% de riesgo son miles de dólares por operación.
    """

    def _serie(self, velas: int, precio: float = 100.0) -> pd.DataFrame:
        """Serie plana de fechas hábiles consecutivas."""
        fechas = pd.bdate_range("2026-01-05", periods=velas)
        return _barras(
            [
                {
                    "date": fecha.strftime("%Y-%m-%d"),
                    "open": precio,
                    "high": precio + 0.5,
                    "low": precio - 0.5,
                    "close": precio,
                }
                for fecha in fechas
            ]
        )

    def test_el_deslizamiento_encarece_la_entrada(self) -> None:
        """Se compra peor que la apertura teórica: 100 con 1% pasa a 101."""
        barras = self._serie(12)

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                maximo_velas_en_posicion=4,
                deslizamiento_pct=0.01,
            ),
        )

        assert resultado.operaciones[0].precio_entrada == pytest.approx(101.0)

    def test_el_deslizamiento_castiga_la_salida_por_stop(self) -> None:
        """Un stop se convierte en orden a mercado: se vende peor que el nivel."""
        barras = self._serie(12)
        barras.loc[8, "low"] = 50.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                distancia_stop_minima_pct=0.04,
                maximo_velas_en_posicion=5,
                deslizamiento_pct=0.01,
            ),
        )

        operacion = resultado.operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.STOP
        # EL STOP NO SE MUEVE CON EL LLENADO. Sale de la referencia (100), un 4%
        # abajo = 96. Hasta el 13/10/2026 salía del precio pagado (101) y daba
        # 96,96, así que un llenado peor alejaba el stop y lo hacía menos
        # probable — producción no hace eso: el nivel se fija al nacer la
        # recomendación y el usuario lo aprueba antes de que haya llenado nada.
        assert operacion.precio_entrada == pytest.approx(101.0)
        assert operacion.stop == pytest.approx(96.0)
        assert operacion.precio_salida == pytest.approx(operacion.stop * 0.99)

    def test_el_target_no_sufre_deslizamiento(self) -> None:
        """El target es una orden límite: se cobra ese precio o mejor.

        Castigarlo también inventaría un coste que la orden no tiene.
        """
        barras = self._serie(12)
        barras.loc[8, "high"] = 200.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                distancia_stop_minima_pct=0.04,
                maximo_velas_en_posicion=5,
                deslizamiento_pct=0.01,
            ),
        )

        operacion = resultado.operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.TARGET
        assert operacion.precio_salida == pytest.approx(operacion.target)

    def test_la_comision_se_cobra_en_las_dos_puntas(self) -> None:
        """IB cobra por acción al entrar y al salir."""
        barras = self._serie(12)
        barras.loc[8, "high"] = 200.0

        params = ParametrosReplay(
            confluencia_minima=3,
            periodo_atr=3,
            distancia_stop_minima_pct=0.04,
            ratio_riesgo_beneficio=1.5,
            maximo_velas_en_posicion=5,
            comision_por_accion=0.005,
        )
        resultado = repetir_senales(
            simbolo="TEST", barras=barras, analizador=AnalizadorFalso({5: 4}), params=params
        )

        operacion = resultado.operaciones[0]
        bruto = (operacion.precio_salida - operacion.precio_entrada) * operacion.acciones
        assert operacion.comisiones == pytest.approx(operacion.acciones * 0.005 * 2)
        assert operacion.pnl == pytest.approx(bruto - operacion.comisiones)

    def test_sin_costes_configurados_el_resultado_es_el_bruto(self) -> None:
        """El valor por omisión no debe cambiar los resultados ya medidos."""
        barras = self._serie(12)
        barras.loc[8, "high"] = 200.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                distancia_stop_minima_pct=0.04,
                maximo_velas_en_posicion=5,
            ),
        )

        operacion = resultado.operaciones[0]
        assert operacion.comisiones == 0.0
        assert operacion.precio_entrada == pytest.approx(100.0)
        assert operacion.pnl == pytest.approx(
            operacion.acciones * (operacion.precio_salida - operacion.precio_entrada)
        )

    def test_la_salida_puede_tener_un_deslizamiento_distinto(self) -> None:
        """La deriva del dato diferido encarece la ENTRADA, no el stop ya puesto.

        El 0,6% medido es la deriva del precio de referencia con 15 minutos de
        retraso: afecta a dónde se coloca el límite de entrada. El stop es una
        orden GTC que ya vive en IB, y su deslizamiento es de hueco y liquidez,
        no del retraso del dato. Cobrar el mismo peaje en las dos puntas
        exageraría el coste de no tener datos en vivo.
        """
        barras = self._serie(12)
        barras.loc[8, "low"] = 50.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                distancia_stop_minima_pct=0.04,
                maximo_velas_en_posicion=5,
                deslizamiento_pct=0.01,
                deslizamiento_salida_pct=0.002,
            ),
        )

        operacion = resultado.operaciones[0]
        assert operacion.precio_entrada == pytest.approx(101.0)
        # El stop sale de la referencia, no del pagado: 1% de deslizamiento de
        # entrada no mueve el nivel.
        assert operacion.stop == pytest.approx(96.0)
        assert operacion.precio_salida == pytest.approx(operacion.stop * 0.998)

    def test_sin_deslizamiento_de_salida_se_usa_el_de_entrada(self) -> None:
        """El valor por omisión no cambia los resultados ya medidos."""
        barras = self._serie(12)
        barras.loc[8, "low"] = 50.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                distancia_stop_minima_pct=0.04,
                maximo_velas_en_posicion=5,
                deslizamiento_pct=0.01,
            ),
        )

        operacion = resultado.operaciones[0]
        assert operacion.stop == pytest.approx(96.0)
        assert operacion.precio_salida == pytest.approx(operacion.stop * 0.99)


# ===========================================================================
# Huecos de apertura
# ===========================================================================
class TestHuecosDeApertura:
    """Un hueco que salta el stop se ejecuta peor que el stop.

    Un stop-loss en IB es una orden que se convierte en mercado al tocarse, no
    una garantía de precio. Si la vela abre por debajo del nivel —un gap por
    earnings, por una noticia nocturna— la venta ocurre en la apertura, no en el
    stop. Asumir el stop exacto subestima las pérdidas justo en los eventos que
    más duelen, y lo hace más en las configuraciones que sostienen posiciones
    más tiempo, que son las que este estudio está evaluando.
    """

    def _serie(self, velas: int, precio: float = 100.0) -> pd.DataFrame:
        """Serie plana de fechas hábiles consecutivas."""
        fechas = pd.bdate_range("2026-01-05", periods=velas)
        return _barras(
            [
                {
                    "date": fecha.strftime("%Y-%m-%d"),
                    "open": precio,
                    "high": precio + 0.5,
                    "low": precio - 0.5,
                    "close": precio,
                }
                for fecha in fechas
            ]
        )

    def test_un_hueco_bajo_el_stop_se_ejecuta_en_la_apertura(self) -> None:
        """Entrada 100, stop 96, vela que abre en 80: se vende en 80, no en 96."""
        barras = self._serie(12)
        barras.loc[8, ["open", "high", "low", "close"]] = [80.0, 81.0, 79.0, 80.0]

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                distancia_stop_minima_pct=0.04,
                maximo_velas_en_posicion=5,
            ),
        )

        operacion = resultado.operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.STOP
        assert operacion.stop == pytest.approx(96.0)
        assert operacion.precio_salida == pytest.approx(80.0), (
            "Con la apertura en 80 el stop de 96 no se puede obtener: la orden "
            "se convierte en mercado y se ejecuta donde abrió."
        )

    def test_sin_hueco_el_stop_se_obtiene_al_nivel(self) -> None:
        """Si la vela abre por encima del stop y luego lo toca, se paga el nivel."""
        barras = self._serie(12)
        barras.loc[8, ["open", "high", "low", "close"]] = [99.0, 99.5, 90.0, 95.0]

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                distancia_stop_minima_pct=0.04,
                maximo_velas_en_posicion=5,
            ),
        )

        assert resultado.operaciones[0].precio_salida == pytest.approx(96.0)

    def test_un_hueco_sobre_el_target_se_ejecuta_en_la_apertura(self) -> None:
        """Simetría: un hueco al alza también se ejecuta mejor que el límite.

        Sin esto el simulador cobraría los huecos malos y regalaría los buenos,
        que es un sesgo, no prudencia.
        """
        barras = self._serie(12)
        barras.loc[8, ["open", "high", "low", "close"]] = [120.0, 121.0, 119.0, 120.0]

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=ParametrosReplay(
                confluencia_minima=3,
                periodo_atr=3,
                distancia_stop_minima_pct=0.04,
                ratio_riesgo_beneficio=1.5,
                maximo_velas_en_posicion=5,
            ),
        )

        operacion = resultado.operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.TARGET
        assert operacion.target == pytest.approx(106.0)
        assert operacion.precio_salida == pytest.approx(120.0)
