"""Tests de la calibración del deslizamiento de entrada.

## Lo que esta comparación NO es, y por qué importa

La primera versión de estos tests comprobaba si el deslizamiento real supera el
supuesto del estudio, tratándolo como una pregunta abierta. **No lo es.** El bot
entra con una orden LÍMITE en ``precio_referencia × (1 + margen)``, y una límite
se ejecuta a su precio **o mejor**: el deslizamiento está acotado por
construcción.

Medido el 05/10/2026, la estrategia cruza a negativo en **80 puntos básicos** de
deslizamiento y el tope son 60. Así que el deslizamiento por sí solo no puede
llevarla a pérdidas, y una comparación que preguntaba eso tenía la respuesta
garantizada de antemano.

## Lo que sí preguntan estos tests

1. **Que una cifra por encima del tope se marque como DEFECTO**, no como
   condición de mercado. Es estructuralmente imposible con una límite, así que
   si aparece es una orden a mercado colada, un fill parcial mal promediado o
   una referencia que no es la que se cree.
2. **Que diga dónde dentro del rango se está llenando.** Llenar pegado al tope
   significa que el precio corre durante los 15 minutos de retraso del dato.
3. **Que apunte al sitio correcto para el coste real**: las entradas que no
   llegan a llenarse, que mide el libro sombra.
4. **Las unidades**, que es donde esto se equivoca en silencio: la bitácora
   guarda porcentaje y la configuración fracciones.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from src.compliance.performance_reporter import MetricasPeriodo

TOPE = 0.006  # fracción, como en risk_config.yaml
MINIMO = 10


def metricas(media_pct: float, muestras: int) -> MetricasPeriodo:
    """Construye métricas con el deslizamiento diferido indicado.

    Args:
        media_pct: Deslizamiento medio deseado, en PORCENTAJE.
        muestras: Cuántas entradas lo componen.
    """
    m = MetricasPeriodo(
        etiqueta="prueba", desde=date(2026, 10, 1), hasta=date(2026, 10, 5)
    )
    m.slippage_muestras_diferidas = muestras
    m.slippage_pct_total_diferidas = media_pct * muestras
    return m


class TestLasUnidades:
    """Fracción en la configuración, porcentaje en la bitácora."""

    def test_el_tope_se_convierte_a_porcentaje(self) -> None:
        """0.006 en fracción son 0,600% en pantalla.

        Sin la conversión, 0.006 se compararía contra un medido de 0,350 y el
        informe gritaría un defecto estructural que no existe.
        """
        linea = metricas(0.350, MINIMO).calibracion_deslizamiento(TOPE, MINIMO)

        assert "0.600%" in linea
        assert "🔴" not in linea, (
            "0,350% está DENTRO de un tope de 0,600%. Si sale como defecto, "
            "falta la conversión de fracción a porcentaje."
        )

    def test_un_medido_igual_al_tope_no_es_defecto(self) -> None:
        """Llenar exactamente en el límite es el caso normal, no un fallo."""
        linea = metricas(0.600, MINIMO).calibracion_deslizamiento(TOPE, MINIMO)

        assert "🔴" not in linea


class TestLoImposible:
    """Por encima del tope no es mercado: es un defecto."""

    def test_superar_el_tope_se_marca_como_defecto(self) -> None:
        """Una orden límite no puede ejecutarse peor que su límite.

        Si el informe lo ve, hay que buscar una orden a mercado colada o una
        referencia equivocada — no culpar al mercado.
        """
        linea = metricas(1.200, MINIMO).calibracion_deslizamiento(TOPE, MINIMO)

        assert "🔴" in linea
        assert "NO debería poder pasar" in linea
        assert "orden a mercado" in linea

    def test_el_redondeo_del_limite_no_dispara_la_alarma(self) -> None:
        """El límite se redondea a dos decimales y puede pasarse por centavos.

        Sin tolerancia, un símbolo barato dispararía la alarma por aritmética y
        no por un defecto, y una alarma que salta sola deja de leerse.
        """
        linea = metricas(0.620, MINIMO).calibracion_deslizamiento(TOPE, MINIMO)

        assert "🔴" not in linea


class TestLaCalidadDeEjecucion:
    """Dentro del tope, lo informativo es dónde."""

    def test_pegado_al_tope_lo_dice(self) -> None:
        """Llenar siempre en el límite significa que el precio corrió.

        Es el síntoma del retraso de 15 minutos del dato, visible sin comprar
        datos en vivo para comprobarlo.
        """
        linea = metricas(0.550, MINIMO).calibracion_deslizamiento(TOPE, MINIMO)

        assert "pegado al tope" in linea
        assert "retraso del dato" in linea

    def test_holgado_lo_dice(self) -> None:
        linea = metricas(0.100, MINIMO).calibracion_deslizamiento(TOPE, MINIMO)

        assert "holgado" in linea

    def test_siempre_apunta_al_coste_real(self) -> None:
        """El coste del dato diferido no está aquí, y el mensaje lo dice.

        Está en las entradas que no se llenan — medido, el 36,4% de las del
        lunes. Sin esta línea, un deslizamiento holgado se leería como "la
        ejecución va bien" cuando el problema está en otro sitio.
        """
        linea = metricas(0.100, MINIMO).calibracion_deslizamiento(TOPE, MINIMO)

        assert "no llegan a llenarse" in linea
        assert "libro sombra" in linea


class TestLaMuestra:
    """Con dos entradas la media es ruido."""

    def test_bajo_el_minimo_no_se_juzga(self) -> None:
        linea = metricas(1.200, 2).calibracion_deslizamiento(TOPE, MINIMO)

        assert "Hacen falta 10" in linea
        assert "🔴" not in linea

    def test_sin_entradas_diferidas_no_hay_linea(self) -> None:
        assert metricas(0.0, 0).calibracion_deslizamiento(TOPE, MINIMO) is None


class TestLaConfiguracion:
    """Las cifras medidas tienen que estar donde el código las lee."""

    def test_el_tope_y_el_equilibrio_estan_declarados(self, config: Any) -> None:
        referencia = config.risk["dolor_esperado"]

        assert "deslizamiento_supuesto_pct" in referencia
        assert "deslizamiento_equilibrio_pct" in referencia
        assert "minimo_entradas_para_calibrar" in referencia

    def test_el_equilibrio_esta_por_encima_del_tope(self, config: Any) -> None:
        """Es lo que hace que el deslizamiento no pueda hundir la estrategia.

        Si alguien subiera el margen del límite por encima del equilibrio, el
        deslizamiento pasaría de estar acotado a ser el factor que decide si se
        gana dinero. Esta prueba es la que avisaría.
        """
        referencia = config.risk["dolor_esperado"]
        tope = float(referencia["deslizamiento_supuesto_pct"])
        equilibrio = float(referencia["deslizamiento_equilibrio_pct"])

        assert equilibrio > tope, (
            f"El tope del límite ({tope:.2%}) alcanzó al punto de equilibrio "
            f"({equilibrio:.2%}). Con el margen ahí, llenar al tope deja de ser "
            f"inofensivo: pasa a ser la diferencia entre ganar y perder."
        )

    def test_las_unidades_son_fracciones(self, config: Any) -> None:
        """Con 0.6 en vez de 0.006, el tope serían 60% y nada saltaría nunca."""
        referencia = config.risk["dolor_esperado"]

        assert referencia["deslizamiento_supuesto_pct"] < 0.1
        assert referencia["deslizamiento_equilibrio_pct"] < 0.1


class TestIntegracion:
    """La línea tiene que llegar al informe de verdad."""

    def _reporter(self, config: Any, journal: Any) -> Any:
        from src.compliance.performance_reporter import PerformanceReporter
        from src.risk.risk_manager import RiskManager

        return PerformanceReporter(
            config=config,
            journal=journal,
            risk_manager=RiskManager(
                config_riesgo=config.risk,
                config_ia=config.claude_api,
                journal=journal,
                ruta_gasto=config.state_path("api_spend"),
            ),
            estado_conexion=None,
        )

    def test_el_informe_pasa_la_referencia(self, config: Any, journal: Any) -> None:
        reporte = self._reporter(config, journal).generar_reporte_semanal(
            fecha_referencia=date(2026, 10, 5)
        )

        assert reporte.referencia_dolor.get("deslizamiento_supuesto_pct") == pytest.approx(
            config.risk["dolor_esperado"]["deslizamiento_supuesto_pct"]
        )

    def test_la_linea_aparece_en_el_mensaje(self, config: Any, journal: Any) -> None:
        reporte = self._reporter(config, journal).generar_reporte_semanal(
            fecha_referencia=date(2026, 10, 5)
        )

        reporte.mes.slippage_muestras_diferidas = 12
        reporte.mes.slippage_pct_total_diferidas = 0.550 * 12

        mensaje = reporte.como_mensaje()

        assert "pegado al tope" in mensaje
        assert "libro sombra" in mensaje
