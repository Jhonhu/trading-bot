# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_dolor_esperado.py` sin datos de mercado (M-67).

El sobre de dolor del 03/10/2026 se midió con parámetros escritos A MANO en el
script, y se separó de producción en silencio dos veces: el 13/10, cuando
`replay.py` pasó a fijar los niveles sobre la referencia como el bot (M-33), y
el 21/10, cuando `parametros_de_produccion` declaró el deslizamiento de salida
(M-40). Lo que impide la tercera no es haber puesto los valores bien, sino que
el script los PIDA a `parametros_de_produccion` —la única fuente— y que estas
pruebas comprueben que se los entrega a la simulación.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest
import yaml

from src.backtest import estudio
from src.config import CLAVES_DOLOR_ESPERADO

RUTA = Path(__file__).resolve().parent.parent / "scripts" / "medir_dolor_esperado.py"


def _cargar() -> Any:
    especificacion = importlib.util.spec_from_file_location("medir_dolor", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["medir_dolor"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


M = _cargar()


class TestLosParametrosSonLosDeProduccion:
    @pytest.mark.parametrize("etiqueta", list(M.ESCENARIOS))
    def test_cada_escenario_es_produccion_con_modelo_de_llenado(self, etiqueta: str) -> None:
        deslizamiento, margen = M.ESCENARIOS[etiqueta]

        assert M.parametros_del_sobre(deslizamiento, margen) == estudio.parametros_de_produccion(
            deslizamiento=deslizamiento, modelo_de_llenado=True, margen_entrada=margen
        )

    def test_el_diferido_es_el_escenario_que_vive_la_cuenta(self) -> None:
        params = M.parametros_del_sobre(*M.ESCENARIOS["diferido (60 pb)"])

        assert params.modelo_de_llenado
        assert params.margen_entrada_pct == estudio.MARGEN_ENTRADA
        assert params.deslizamiento_salida_pct == estudio.DESLIZAMIENTO_SALIDA

    def test_medir_entrega_esos_parametros_a_la_simulacion(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Lección de M-40: no basta con construirlos bien, hay que ENTREGARLOS."""
        vistos: List[Any] = []

        def repetir(**kwargs: Any) -> Any:
            vistos.append(kwargs["params"])
            return type("R", (), {"operaciones": []})()

        monkeypatch.setattr(M, "repetir_senales", repetir)
        params = M.parametros_del_sobre(*M.ESCENARIOS["diferido (60 pb)"])

        M.medir({"NVDA": (None, {})}, params)

        assert vistos == [params]


class TestLaEtiquetaSaleDeLosParametros:
    def test_el_encabezado_dice_el_ratio_y_el_umbral_de_los_parametros(
        self, capsys: pytest.CaptureFixture
    ) -> None:
        """M-32: una etiqueta escrita a mano dijo "R:B 1.5" con el ratio en 4.0."""
        import dataclasses

        params = dataclasses.replace(M.parametros_del_sobre(0.006, 0.006),
                                     ratio_riesgo_beneficio=6.0, confluencia_minima=4)

        M.encabezado("prueba", params)

        salida = capsys.readouterr().out
        assert "confluencia >= 4" in salida and "ratio 6.0:1" in salida
        assert "modelo de llenado" in salida


def _operacion(pnl: float, fecha: str) -> Any:
    """Lo que leen las rachas y la sequía de una operación, y nada más."""
    return SimpleNamespace(pnl=pnl, fecha_salida=fecha, ganadora=pnl > 0)


class TestElBloqueParaElYaml:
    """M-67: el mensaje del sobre citaba una procedencia escrita a mano que se
    quedó vieja al re-medir. Ahora la procedencia viaja con las cifras: el
    script imprime el bloque entero y el YAML lo copia."""

    OPERACIONES = [
        _operacion(500.0, "2020-01-10"),
        _operacion(-100.0, "2020-02-10"),
        _operacion(-100.0, "2020-03-10"),
        _operacion(900.0, "2020-04-10"),
    ]

    def test_emite_todas_las_claves_medidas_que_exige_la_configuracion(self) -> None:
        """El mínimo de operaciones es una política, no una medición."""
        params = M.parametros_del_sobre(*M.ESCENARIOS["diferido (60 pb)"])

        bloque = M.bloque_para_el_yaml(self.OPERACIONES, params, simbolos=24)

        assert set(bloque) | {"minimo_operaciones_para_comparar"} == set(CLAVES_DOLOR_ESPERADO)

    def test_cuenta_y_describe_lo_que_midio(self) -> None:
        params = M.parametros_del_sobre(*M.ESCENARIOS["diferido (60 pb)"])

        bloque = M.bloque_para_el_yaml(self.OPERACIONES, params, simbolos=7)

        assert bloque["operaciones_de_referencia"] == 4
        assert bloque["win_rate_esperado"] == 0.5
        assert bloque["racha_perdedora_maxima"] == 2
        assert bloque["sequia_maxima_dias"] == 91
        assert bloque["poblacion_de_referencia"].startswith("7 símbolos")
        assert "con modelo de llenado" in bloque["poblacion_de_referencia"]

        import dataclasses

        regalado = dataclasses.replace(params, modelo_de_llenado=False)
        assert "llenado regalado" in M.poblacion(7, regalado)

    def test_la_poblacion_del_yaml_es_la_que_el_script_describe(self) -> None:
        """El YAML dice lo que el script, con los 24 del estudio, en el diferido."""
        ruta = Path(__file__).resolve().parent.parent / "config" / "risk_config.yaml"
        dolor = yaml.safe_load(ruta.read_text(encoding="utf-8"))["dolor_esperado"]
        params = M.parametros_del_sobre(*M.ESCENARIOS["diferido (60 pb)"])

        assert dolor["poblacion_de_referencia"] == M.poblacion(24, params)
