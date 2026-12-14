# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_sensibilidad_deslizamiento.py` sin datos de mercado.

El punto de equilibrio del 05/10/2026 (80 pb, `deslizamiento_equilibrio_pct`)
se midió con parámetros escritos A MANO en el script, como el sobre de dolor
(M-67): con el simulador anterior al 13/10 y cobrando en cada stop el
deslizamiento de entrada, que M-40 separó en un supuesto de salida propio. Lo
que impide repetirlo es que el script PIDA sus parámetros a
`parametros_de_produccion` y que estas pruebas comprueben que se los entrega a
la simulación.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, List

import pytest

from src.backtest import estudio

RUTA = Path(__file__).resolve().parent.parent / "scripts" / "medir_sensibilidad_deslizamiento.py"


def _cargar() -> Any:
    especificacion = importlib.util.spec_from_file_location("medir_sensibilidad", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["medir_sensibilidad"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


M = _cargar()


class TestLosParametrosSonLosDeProduccion:
    @pytest.mark.parametrize("nivel", M.NIVELES_PB)
    def test_cada_nivel_es_produccion_con_el_margen_en_el_deslizamiento(self, nivel: int) -> None:
        fraccion = nivel / 10_000

        assert M.parametros_del_nivel(nivel) == estudio.parametros_de_produccion(
            deslizamiento=fraccion, margen_entrada=fraccion
        )

    def test_el_nivel_del_supuesto_es_el_diferido_publicado(self) -> None:
        """Su fila es el ancla: tiene que reproducir M-42."""
        assert M.parametros_del_nivel(M.SUPUESTO_DEL_ESTUDIO_PB) == estudio.parametros_de_produccion()

    @pytest.mark.parametrize("nivel", M.NIVELES_PB)
    def test_ningun_nivel_rompe_la_precondicion_del_techo(self, nivel: int) -> None:
        """Con deslizamiento > margen el riesgo supera al presupuesto, y en
        producción esa orden no habría llenado: mediría operaciones que el bot
        no tendría."""
        params = M.parametros_del_nivel(nivel)

        assert params.deslizamiento_pct <= params.margen_entrada_pct
        assert not params.modelo_de_llenado

    def test_el_deslizamiento_de_salida_no_sube_con_el_de_entrada(self) -> None:
        """El defecto del 05/10: a 250 pb de entrada, cada stop pagaba 250 pb."""
        assert M.parametros_del_nivel(250).deslizamiento_salida_pct == estudio.DESLIZAMIENTO_SALIDA

    def test_correr_entrega_esos_parametros_a_la_simulacion(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Lección de M-40: no basta con construirlos bien, hay que ENTREGARLOS."""
        vistos: List[Any] = []

        def repetir(**kwargs: Any) -> Any:
            vistos.append(kwargs["params"])
            return type("R", (), {"operaciones": [], "pnl_total": 0.0})()

        monkeypatch.setattr(M, "repetir_senales", repetir)

        M.correr({"NVDA": (None, {})}, 90)

        assert vistos == [M.parametros_del_nivel(90)]


class TestLaLineaParaElYaml:
    def test_va_en_fraccion_y_con_la_clave_que_lee_la_prueba_del_tope(self, config: Any) -> None:
        """Con 1.86 en vez de 0.0186, `equilibrio > tope` se cumpliría siempre."""
        clave, valor = M.linea_para_el_yaml(186).split(": ")

        assert valor == "0.0186"
        assert clave in config.risk["dolor_esperado"]
