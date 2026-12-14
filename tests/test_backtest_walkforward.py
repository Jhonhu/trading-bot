"""Tests de la validación walk-forward.

Por qué existe este módulo
--------------------------
El barrido de parámetros sobre los tres años completos dijo que un ratio
riesgo/beneficio de 4.0 rendía cinco veces más que el 1.5 de producción. Ese
número no sirve para decidir nada: se eligió *porque* salió mejor en los mismos
datos con los que se mide. Es la definición de sobreajuste.

La validación walk-forward separa las dos cosas. En cada pliegue se eligen los
parámetros mirando SOLO la ventana de entreno, y se miden en la ventana
siguiente, que el criterio de elección no vio. Solo lo segundo cuenta.

La comparación que de verdad decide es contra la configuración actual de
producción medida en las MISMAS ventanas de prueba: si optimizar no le gana,
optimizar no aporta.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd
import pytest

from src.backtest.replay import ParametrosReplay
from src.backtest.walkforward import (
    Pliegue,
    VentanaAnalizador,
    elegir_parametros,
    generar_pliegues,
    validar_walkforward,
)


def _serie(velas: int) -> pd.DataFrame:
    """Serie plana de fechas hábiles consecutivas."""
    fechas = pd.bdate_range("2024-01-01", periods=velas)
    return pd.DataFrame(
        [
            {
                "date": fecha.strftime("%Y-%m-%d"),
                "open": 100.0,
                "high": 100.5,
                "low": 99.5,
                "close": 100.0,
                "volume": 1_000_000.0,
            }
            for fecha in fechas
        ]
    )


class AnalizadorPorIndice:
    """Confluencia fija por índice ABSOLUTO de vela."""

    def __init__(self, por_indice: Dict[int, int]) -> None:
        """Inicializa el doble."""
        self.por_indice = por_indice

    def indicadores_alcistas(self, marco: pd.DataFrame) -> Optional[int]:
        """Devuelve la confluencia de la última vela del marco."""
        return self.por_indice.get(len(marco) - 1)


# ===========================================================================
# Generación de pliegues
# ===========================================================================
class TestGeneracionDePliegues:
    """Las ventanas avanzan sin solaparse en la parte de prueba."""

    def test_parte_el_historico_en_pliegues_consecutivos(self) -> None:
        """Entreno 100, prueba 50, sobre 250 velas: dos pliegues completos."""
        pliegues = generar_pliegues(total_velas=250, velas_entreno=100, velas_prueba=50)

        assert len(pliegues) == 3
        assert pliegues[0] == Pliegue(0, 0, 100, 100, 150)
        assert pliegues[1] == Pliegue(1, 50, 150, 150, 200)
        assert pliegues[2] == Pliegue(2, 100, 200, 200, 250)

    def test_las_ventanas_de_prueba_no_se_solapan(self) -> None:
        """Un dato de prueba usado dos veces contaría dos veces el mismo acierto."""
        pliegues = generar_pliegues(total_velas=500, velas_entreno=200, velas_prueba=60)

        for anterior, siguiente in zip(pliegues, pliegues[1:]):
            assert siguiente.prueba_desde == anterior.prueba_hasta

    def test_el_entreno_siempre_precede_a_la_prueba(self) -> None:
        """Entrenar con datos posteriores a la prueba es mirar al futuro."""
        pliegues = generar_pliegues(total_velas=500, velas_entreno=200, velas_prueba=60)

        for pliegue in pliegues:
            assert pliegue.entreno_hasta == pliegue.prueba_desde
            assert pliegue.entreno_desde < pliegue.entreno_hasta

    def test_un_historico_demasiado_corto_no_da_pliegues(self) -> None:
        """Sin espacio para entreno + prueba no hay validación posible."""
        assert generar_pliegues(total_velas=120, velas_entreno=100, velas_prueba=50) == []

    def test_el_resto_que_no_completa_una_ventana_se_descarta(self) -> None:
        """Una ventana de prueba a medias daría una muestra incomparable."""
        pliegues = generar_pliegues(total_velas=270, velas_entreno=100, velas_prueba=50)

        assert len(pliegues) == 3
        assert pliegues[-1].prueba_hasta == 250


# ===========================================================================
# Ventana del analizador
# ===========================================================================
class TestVentanaAnalizador:
    """La confluencia se indexa sobre el histórico completo, no sobre la ventana."""

    def test_traduce_el_indice_relativo_al_absoluto(self) -> None:
        """Sin la traducción, cada pliegue leería la confluencia de otras velas.

        ``repetir_senales`` pasa el marco recortado, así que la última vela cae
        en el índice relativo. La confluencia se calculó una vez sobre el
        histórico completo y vive en índices absolutos.
        """
        ventana = VentanaAnalizador({107: 4}, desplazamiento=100)

        assert ventana.indicadores_alcistas(_serie(8)) == 4
        assert ventana.indicadores_alcistas(_serie(7)) is None


# ===========================================================================
# Elección de parámetros
# ===========================================================================
class TestEleccionDeParametros:
    """Qué combinación se lleva la ventana de entreno."""

    def test_elige_la_de_mejor_resultado(self) -> None:
        """El criterio es el P&L de la ventana de entreno."""
        a = ParametrosReplay(ratio_riesgo_beneficio=1.5)
        b = ParametrosReplay(ratio_riesgo_beneficio=4.0)

        elegida = elegir_parametros(
            [a, b],
            evaluar=lambda p: (1000.0, 10) if p is a else (5000.0, 10),
            minimo_operaciones=5,
        )

        assert elegida is b

    def test_descarta_las_combinaciones_con_muestra_insuficiente(self) -> None:
        """Un P&L enorme con dos operaciones es azar, no una elección.

        Sin este filtro la validación premiaría justo a los parámetros tan
        restrictivos que casi no operan, que son los más fáciles de sobreajustar.
        """
        pobre = ParametrosReplay(ratio_riesgo_beneficio=6.0)
        solida = ParametrosReplay(ratio_riesgo_beneficio=2.5)

        elegida = elegir_parametros(
            [pobre, solida],
            evaluar=lambda p: (99_000.0, 2) if p is pobre else (1_000.0, 20),
            minimo_operaciones=5,
        )

        assert elegida is solida

    def test_sin_ninguna_combinacion_elegible_no_elige(self) -> None:
        """Devolver la menos mala inventaría una decisión que los datos no dan."""
        elegida = elegir_parametros(
            [ParametrosReplay()],
            evaluar=lambda p: (10_000.0, 1),
            minimo_operaciones=5,
        )

        assert elegida is None

    def test_un_entreno_en_perdidas_no_se_elige(self) -> None:
        """Llevar a producción algo que perdió en su propio entreno no tiene sentido."""
        elegida = elegir_parametros(
            [ParametrosReplay()],
            evaluar=lambda p: (-5_000.0, 20),
            minimo_operaciones=5,
        )

        assert elegida is None


# ===========================================================================
# Validación completa
# ===========================================================================
class TestValidacionCompleta:
    """El resultado que cuenta es el de las ventanas no vistas."""

    def test_mide_los_parametros_elegidos_en_la_ventana_siguiente(self) -> None:
        """Es el punto entero del ejercicio."""
        barras = _serie(300)
        # Señales en entreno del pliegue 0 y en su ventana de prueba.
        senales = {indice: 4 for indice in (60, 70, 80, 90, 110, 120, 130)}

        validacion = validar_walkforward(
            simbolo="TEST",
            barras=barras,
            confluencias=senales,
            candidatos=[
                ParametrosReplay(confluencia_minima=3, periodo_atr=3, maximo_velas_en_posicion=5),
            ],
            velas_entreno=100,
            velas_prueba=50,
            minimo_operaciones=1,
        )

        assert validacion.pliegues
        assert all(r.resultado_prueba is not None for r in validacion.pliegues if r.elegidos)

    def test_la_referencia_se_mide_en_las_mismas_ventanas(self) -> None:
        """Comparar contra otras ventanas no diría nada.

        La pregunta es si optimizar gana a dejar la configuración actual, y eso
        solo se responde sobre los mismos datos fuera de muestra.
        """
        barras = _serie(300)
        senales = {indice: 4 for indice in range(60, 260, 10)}
        referencia = ParametrosReplay(
            confluencia_minima=3, periodo_atr=3, maximo_velas_en_posicion=5
        )

        validacion = validar_walkforward(
            simbolo="TEST",
            barras=barras,
            confluencias=senales,
            candidatos=[referencia, ParametrosReplay(
                confluencia_minima=3, periodo_atr=3, ratio_riesgo_beneficio=4.0,
                maximo_velas_en_posicion=5,
            )],
            velas_entreno=100,
            velas_prueba=50,
            minimo_operaciones=1,
            referencia=referencia,
        )

        assert validacion.pnl_referencia is not None
        assert len(validacion.pliegues) == len(generar_pliegues(300, 100, 50))

    def test_un_historico_corto_devuelve_una_validacion_vacia(self) -> None:
        """No hay pliegues, así que no hay nada que concluir."""
        validacion = validar_walkforward(
            simbolo="TEST",
            barras=_serie(80),
            confluencias={},
            candidatos=[ParametrosReplay()],
            velas_entreno=100,
            velas_prueba=50,
        )

        assert validacion.pliegues == []
        assert validacion.pnl_fuera_de_muestra == 0.0


# ===========================================================================
# Fronteras de la ventana
# ===========================================================================
class TestFronterasDeLaVentana:
    """Qué señal pertenece a qué ventana. Es donde se cuela el look-ahead.

    Una señal en la última vela del entreno se ejecuta en la apertura de la
    siguiente, que ya es la primera de la prueba. Eso no es mirar al futuro
    —es el comportamiento real: señal al cierre, compra en la apertura— pero la
    operación pertenece al pliegue donde se DECIDIÓ. Si la frontera se corre, el
    entreno contamina justo la cifra que se publica.
    """

    def _serie_con_pico(self, velas: int, indice_pico: int) -> pd.DataFrame:
        """Serie plana con un máximo alto en una vela, para tocar el target.

        Una serie totalmente plana cierra por plazo con resultado exactamente
        cero, y ``elegir_parametros`` descarta con razón lo que no gana nada.

        Args:
            velas: Longitud de la serie.
            indice_pico: Vela cuyo máximo dispara el target.

        Returns:
            El marco de velas.
        """
        marco = _serie(velas)
        marco.loc[indice_pico, "high"] = 200.0
        return marco

    def _validar(self, indice_senal: int) -> Any:
        """Valida con una única señal, cuyo target se toca tres velas después."""
        params = ParametrosReplay(
            confluencia_minima=3, periodo_atr=3, maximo_velas_en_posicion=5
        )
        return validar_walkforward(
            simbolo="TEST",
            barras=self._serie_con_pico(300, indice_senal + 3),
            confluencias={indice_senal: 4},
            candidatos=[params],
            velas_entreno=100,
            velas_prueba=50,
            minimo_operaciones=1,
            referencia=params,
        )

    def test_una_senal_de_la_ultima_vela_del_entreno_es_del_entreno(self) -> None:
        """Señal en la vela 99: se decide en el entreno, no se mide en la prueba."""
        primero = self._validar(99).pliegues[0]

        assert primero.elegidos is not None, "El entreno tuvo una operación ganadora"
        assert primero.operaciones_entreno == 1
        assert primero.resultado_prueba is not None
        assert primero.resultado_prueba.operaciones == []

    def test_una_senal_de_la_primera_vela_de_la_prueba_es_de_la_prueba(self) -> None:
        """Señal en la vela 100: el entreno del pliegue 0 no la ve."""
        validacion = self._validar(100)
        primero = validacion.pliegues[0]

        assert primero.operaciones_entreno == 0
        assert primero.elegidos is None, (
            "Sin nada elegible en entreno no se mide la prueba: elegir a ciegas "
            "sería inventar una decisión que los datos no dan."
        )
        assert primero.resultado_referencia is not None
        assert len(primero.resultado_referencia.operaciones) == 1, (
            "La referencia sí se mide siempre en la ventana de prueba, que es "
            "lo que permite comparar contra no optimizar."
        )

    def test_el_calentamiento_del_atr_no_desplaza_la_frontera(self) -> None:
        """El recorte arranca antes de la ventana, pero abrir empieza en ella.

        Si el desplazamiento se calculara mal, las señales entrarían corridas
        tantas velas como dure el calentamiento del ATR.
        """
        validacion = self._validar(120)

        con_operacion = [
            resultado for resultado in validacion.pliegues if resultado.operaciones_entreno == 1
        ]
        assert con_operacion, "La señal de la vela 120 debe caer en algún entreno"
        for resultado in con_operacion:
            assert resultado.pliegue.entreno_desde <= 120 < resultado.pliegue.entreno_hasta

    def test_la_referencia_encuentra_la_senal_en_su_ventana_de_prueba(self) -> None:
        """La señal de la vela 120 cae en la prueba del pliegue 0 (100-150)."""
        validacion = self._validar(120)
        primero = validacion.pliegues[0]

        assert primero.resultado_referencia is not None
        assert len(primero.resultado_referencia.operaciones) == 1
