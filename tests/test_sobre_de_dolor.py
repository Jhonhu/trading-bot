"""Tests del sobre de dolor.

Con ratio 4:1 la tasa de acierto medida es del 27,6% (M-67): casi tres de cada
cuatro operaciones pierden, así que las rachas largas son el comportamiento NORMAL del
sistema. El modo en que esto falla no es técnico — es apagar el bot después de
siete pérdidas que estaban dentro de lo esperado, justo antes de la operación
que las paga.

De ahí lo que se prueba aquí:

* Que una racha rutinaria se etiqueta como rutinaria. Si el mensaje alarmara con
  siete pérdidas, haría exactamente el daño que viene a evitar.
* Que una racha PEOR que nada medido en 10 años sí se marca. Es el único caso
  que pide mirar, y confundirlo con los demás volvería el aviso inútil.
* Que por debajo del mínimo de muestra no se compara nada. Una racha de dos
  sobre una muestra de dos no informa, y presentarla como veredicto sería peor
  que no decir nada.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, List, Tuple

import pytest

from src.compliance.sobre_de_dolor import (
    Veredicto,
    construir,
    dias_sin_maximo_de_equidad,
    racha_perdedora_al_final,
)

HOY = date(2026, 10, 5)

# Las cifras del 03/10/2026, re-medidas el 28/10 (M-67). Aquí solo fijan los
# bordes de cada veredicto; las de risk_config.yaml las comprueba
# TestIntegracionConElReporte. La procedencia es de prueba a propósito: si el
# mensaje la escribiera a mano, no aparecería.
REFERENCIA = {
    "win_rate_esperado": 0.252,
    "racha_perdedora_p50": 2,
    "racha_perdedora_p95": 18,
    "racha_perdedora_maxima": 64,
    "sequia_maxima_dias": 1632,
    "minimo_operaciones_para_comparar": 10,
    "operaciones_de_referencia": 1234,
    "poblacion_de_referencia": "población de prueba",
}


def serie(*pnls: float) -> List[Tuple[date, float]]:
    """Construye operaciones con una fecha por día, en orden."""
    return [(HOY - timedelta(days=len(pnls) - i), pnl) for i, pnl in enumerate(pnls)]


class TestLaRachaEnCurso:
    """Pérdidas consecutivas al cierre más reciente."""

    def test_sin_operaciones_no_hay_racha(self) -> None:
        assert racha_perdedora_al_final([]) == 0

    def test_la_ultima_ganadora_corta_la_racha(self) -> None:
        assert racha_perdedora_al_final([-1, -1, -1, 5]) == 0

    def test_cuenta_solo_las_del_final(self) -> None:
        """Una racha vieja ya pasó; lo que duele es la de ahora."""
        assert racha_perdedora_al_final([-1, -1, -1, -1, 5, -1, -1]) == 2

    def test_un_cero_cuenta_como_perdida(self) -> None:
        """Una operación que no deja dinero no rompe la racha.

        Contarla como ganadora inflaría el win rate con operaciones que no
        ganaron nada, que es justo lo que el win rate debe distinguir.
        """
        assert racha_perdedora_al_final([5, 0.0, -1]) == 2


class TestLaSequia:
    """Días sin un máximo nuevo de equidad: la cifra que rompe a la gente."""

    def test_sin_operaciones_no_hay_sequia(self) -> None:
        assert dias_sin_maximo_de_equidad([], HOY) is None

    def test_la_ultima_ganadora_que_hace_maximo_pone_la_sequia_a_cero(self) -> None:
        operaciones = [(HOY - timedelta(days=2), -100.0), (HOY, 500.0)]
        assert dias_sin_maximo_de_equidad(operaciones, HOY) == 0

    def test_una_racha_larga_alarga_la_sequia(self) -> None:
        """El pico fue hace 10 días y desde entonces solo se ha perdido."""
        operaciones = [(HOY - timedelta(days=10), 500.0)] + [
            (HOY - timedelta(days=d), -50.0) for d in range(9, -1, -1)
        ]
        assert dias_sin_maximo_de_equidad(operaciones, HOY) == 10

    def test_se_mide_en_dias_y_no_en_operaciones(self) -> None:
        """Lo que se sufre es el tiempo, no el número de intentos."""
        operaciones = [(date(2026, 1, 1), 500.0), (date(2026, 1, 2), -10.0)]
        assert dias_sin_maximo_de_equidad(operaciones, date(2026, 7, 1)) == 181


class TestElVeredicto:
    """La etiqueta, que es lo que cambia la conducta."""

    def test_sin_muestra_no_se_compara(self) -> None:
        """Una racha de dos sobre una muestra de dos no informa de nada."""
        sobre = construir(serie(-100.0, -100.0), REFERENCIA, HOY)

        assert sobre.veredicto == Veredicto.SIN_MUESTRA.value
        assert not sobre.hay_muestra

    def test_una_racha_rutinaria_no_alarma(self) -> None:
        """Siete pérdidas seguidas están entre la mediana y el p95.

        Si esto se etiquetara como problema, el mensaje haría el daño que viene
        a evitar: apagar el bot en una racha normal.
        """
        sobre = construir(serie(*([500.0] * 5 + [-100.0] * 7)), REFERENCIA, HOY)

        assert sobre.racha_actual == 7
        assert sobre.veredicto == Veredicto.RUTINARIO.value
        assert "rutinario" in " ".join(sobre.como_lineas())

    def test_bajo_la_mediana_es_normal(self) -> None:
        sobre = construir(serie(*([500.0] * 10 + [-100.0] * 2)), REFERENCIA, HOY)

        assert sobre.veredicto == Veredicto.NORMAL.value

    def test_sobre_el_p95_es_infrecuente_pero_no_alarma(self) -> None:
        """19 pérdidas pasan del p95 de 18, pero el máximo medido es 64."""
        sobre = construir(serie(*([500.0] * 5 + [-100.0] * 19)), REFERENCIA, HOY)

        assert sobre.veredicto == Veredicto.INFRECUENTE.value

    def test_peor_que_nada_medido_si_se_marca(self) -> None:
        """El único caso que pide mirar.

        Confundirlo con los demás volvería el aviso inútil: si todo alarma,
        nada alarma.
        """
        sobre = construir(serie(*([500.0] * 5 + [-100.0] * 65)), REFERENCIA, HOY)

        assert sobre.racha_actual == 65
        assert sobre.veredicto == Veredicto.FUERA_DEL_SOBRE.value
        assert "PEOR que nada medido" in " ".join(sobre.como_lineas())

    def test_el_limite_exacto_del_maximo_no_esta_fuera(self) -> None:
        """64 es lo medido, no lo imposible. Fuera del sobre empieza en 65."""
        sobre = construir(serie(*([500.0] * 5 + [-100.0] * 64)), REFERENCIA, HOY)

        assert sobre.veredicto == Veredicto.INFRECUENTE.value


class TestElMensaje:
    """Lo que el usuario lee, que es donde esto sirve o no sirve."""

    def test_sin_muestra_igual_da_las_cifras_de_referencia(self) -> None:
        """Con 2 operaciones no hay veredicto, pero el contexto ya vale.

        Saber de antemano que el sistema pierde 3 de cada 4 veces y puede pasar
        años sin un máximo es lo que evita la sorpresa.
        """
        texto = " ".join(construir(serie(-100.0, -100.0), REFERENCIA, HOY).como_lineas())

        assert "hacen falta 10" in texto
        assert "25%" in texto
        assert "64" in texto
        assert "NORMAL, no avería" in texto

    def test_el_mensaje_advierte_que_no_es_un_pronostico(self) -> None:
        """La referencia corrió sin tope y en 24 símbolos.

        Esta cuenta opera 8 símbolos con tope y aprobación manual: son
        poblaciones distintas, y presentar la referencia como predicción sería
        la clase de sobreafirmación que ya corregimos en el libro sombra.
        """
        texto = " ".join(
            construir(serie(*([500.0] * 5 + [-100.0] * 7)), REFERENCIA, HOY).como_lineas()
        )

        assert "no pronóstico" in texto

    def test_la_procedencia_sale_de_la_referencia(self) -> None:
        """M-67: escrita a mano, decía "1.342 operaciones con la entrada regalada".

        Lo siguió diciendo después de re-medir el sobre con 1.251 operaciones y
        modelo de llenado: las cifras eran nuevas y su procedencia, la vieja.
        """
        texto = " ".join(
            construir(serie(*([500.0] * 5 + [-100.0] * 7)), REFERENCIA, HOY).como_lineas()
        )

        assert "1.234 operaciones" in texto
        assert "población de prueba" in texto
        assert "1.342" not in texto and "regalada" not in texto

    def test_el_mensaje_lleva_la_racha_y_las_tres_referencias(self) -> None:
        texto = " ".join(
            construir(serie(*([500.0] * 5 + [-100.0] * 7)), REFERENCIA, HOY).como_lineas()
        )

        assert "*7* pérdidas seguidas" in texto
        assert "mediana 2" in texto
        assert "p95 18" in texto
        assert "máximo 64" in texto


class TestIntegracionConElReporte:
    """El sobre tiene que llegar al reporte semanal de verdad."""

    def test_el_reporte_incluye_el_bloque(self, config: Any, journal: Any) -> None:
        from src.compliance.performance_reporter import PerformanceReporter
        from src.risk.risk_manager import RiskManager

        reporter = PerformanceReporter(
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

        reporte = reporter.generar_reporte_semanal(fecha_referencia=HOY)

        assert reporte.sobre_de_dolor is not None
        assert "Sobre de dolor" in reporte.como_mensaje()

    def test_las_cifras_salen_de_la_configuracion(self, config: Any) -> None:
        """Hardcodearlas haría que un cambio de ratio dejara el aviso mintiendo.

        La tasa de acierto es consecuencia aritmética del ratio, y de la tasa
        salen las rachas: al cambiar el ratio estas cifras dejan de aplicar.
        """
        from src.config import CLAVES_DOLOR_ESPERADO

        referencia = config.risk["dolor_esperado"]

        for clave in CLAVES_DOLOR_ESPERADO:
            assert clave in referencia, f"Falta {clave} en risk_config.yaml"

        sobre = construir(serie(-100.0), referencia, HOY)
        assert sobre.racha_maxima == referencia["racha_perdedora_maxima"]

    def test_el_mensaje_real_cita_la_medicion_del_yaml(self, config: Any) -> None:
        """Con la configuración de verdad, la procedencia es la de M-67."""
        referencia = config.risk["dolor_esperado"]
        operaciones = serie(*([500.0] * 5 + [-100.0] * 7))

        texto = " ".join(construir(operaciones, referencia, HOY).como_lineas())

        assert f"{referencia['operaciones_de_referencia']:,}".replace(",", ".") in texto
        assert referencia["poblacion_de_referencia"] in texto
        assert "con modelo de llenado" in texto and "regalad" not in texto
