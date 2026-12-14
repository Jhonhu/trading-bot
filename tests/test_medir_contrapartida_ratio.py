# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_contrapartida_ratio.py` sin datos de mercado (M-16).

Lo que más importa fijar es `juzgar`: es el criterio que el usuario aprobó
ANTES de correr (28/10/2026). Si alguien lo afloja después de ver la tabla, la
medición deja de ser una prueba y pasa a ser una justificación.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

from src.backtest import estudio
from src.backtest.soportabilidad import INDISTINGUIBLE, INTERCAMBIO, NO_PASA, PASA

RUTA = Path(__file__).resolve().parent.parent / "scripts" / "medir_contrapartida_ratio.py"


def _cargar() -> Any:
    especificacion = importlib.util.spec_from_file_location("contrapartida_ratio", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["contrapartida_ratio"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


M = _cargar()


class TestElCriterioAprobado:
    def test_no_pasa_en_un_solo_cruce_cierra_la_pregunta(self) -> None:
        """Aunque los otros tres pasen: el criterio no promedia."""
        assert M.juzgar([PASA, PASA, PASA, NO_PASA]) == M.CERRAR

    def test_no_pasa_manda_sobre_un_intercambio(self) -> None:
        assert M.juzgar([INTERCAMBIO, NO_PASA, INTERCAMBIO, PASA]) == M.CERRAR

    def test_pasa_o_indistinguible_en_los_cuatro_es_candidato(self) -> None:
        assert M.juzgar([PASA, INDISTINGUIBLE, PASA, INDISTINGUIBLE]) == M.CANDIDATO_2027

    def test_indistinguible_en_los_cuatro_tambien_es_candidato(self) -> None:
        """INDISTINGUIBLE no es fracaso (M-21): no duele más que operar menos al azar."""
        assert M.juzgar([INDISTINGUIBLE] * 4) == M.CANDIDATO_2027

    def test_un_intercambio_sin_no_pasa_lo_decide_el_usuario(self) -> None:
        assert M.juzgar([PASA, INTERCAMBIO, PASA, PASA]) == M.DECIDE_EL_USUARIO

    def test_si_no_decide_se_queda_el_4(self) -> None:
        assert "se queda el 4.0" in M.DECIDE_EL_USUARIO


class TestLosParametros:
    def test_la_referencia_es_el_ratio_de_produccion(self) -> None:
        """Derivada, no escrita (M-32)."""
        assert M.REFERENCIA == estudio.parametros_de_produccion().ratio_riesgo_beneficio == 4.0

    def test_el_candidato_es_solo_el_6(self) -> None:
        assert M.CANDIDATO == 6.0

    def test_cartera_entrega_ratio_llenado_y_margen(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Lección de M-40: no basta con construirlos bien, hay que ENTREGARLOS."""
        vistos: List[Any] = []

        def repetir(**kwargs: Any) -> Any:
            vistos.append(kwargs["params"])
            return type("R", (), {"operaciones": []})()

        monkeypatch.setattr(M, "repetir_senales", repetir)

        M.cartera({"NVDA": (None, {})}, 0.0005, 6.0)

        assert vistos == [estudio.parametros_de_produccion(
            ratio_riesgo_beneficio=6.0, modelo_de_llenado=True, margen_entrada=0.0005
        )]

    def test_cartera_ordena_por_salida(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`soportabilidad.medir` lo exige y no reordena."""
        temprana = SimpleNamespace(fecha_entrada="2020-03-01", fecha_salida="2020-03-05", simbolo="B")
        tardia = SimpleNamespace(fecha_entrada="2020-01-01", fecha_salida="2020-06-01", simbolo="A")

        def repetir(**kwargs: Any) -> Any:
            return type("R", (), {"operaciones": [tardia, temprana]})()

        monkeypatch.setattr(M, "repetir_senales", repetir)

        assert M.cartera({"NVDA": (None, {})}, 0.006, 4.0) == [temprana, tardia]


def _op(entrada: str, salida: str, pnl: float, simbolo: str = "MSFT") -> Any:
    return SimpleNamespace(
        fecha_entrada=entrada, fecha_salida=salida, pnl=pnl, ganadora=pnl > 0, simbolo=simbolo,
        precio_limite=101.0, precio_entrada=100.0, stop=96.0, acciones=100,
    )


class TestLosExtras:
    def test_atraviesa_si_la_reaccion_cae_tras_la_entrada_y_no_tras_la_salida(self) -> None:
        operacion = _op("2020-01-10", "2020-02-10", 100.0)

        assert M.atraviesa_reporte(operacion, frozenset({"2020-02-10"}))
        assert not M.atraviesa_reporte(operacion, frozenset({"2020-01-10"}))
        assert not M.atraviesa_reporte(operacion, frozenset({"2020-02-11"}))

    def test_cuenta_plazo_cola_y_reportes(self) -> None:
        operaciones = [
            _op("2020-01-01", "2020-01-11", -1000.0),   # 10 días, -2R desde 101
            _op("2020-01-01", "2020-04-10", 2500.0),    # 100 días, cruza el reporte
        ]

        e = M.extras(operaciones, {"MSFT": frozenset({"2020-02-01"})})

        assert e["ops"] == 2 and e["acierto"] == 0.5
        assert e["plazo_p90"] == 100 and e["plazo_p50"] == 100
        assert e["peor_r"] == pytest.approx(-2.0) and e["cola"] == 1
        assert e["cruzan_reporte"] == 0.5
        assert e["pnl"] == 1500.0


class TestElVeredicto:
    def test_con_menos_operaciones_compara_con_bandas(self, monkeypatch: pytest.MonkeyPatch) -> None:
        llamadas: List[int] = []
        monkeypatch.setattr(M, "bandas_por_azar", lambda ref, n: llamadas.append(n) or {})
        monkeypatch.setattr(M, "medir", lambda ops: len(ops))
        monkeypatch.setattr(M, "comparar", lambda a, b, bandas: (PASA, ["caída"], []))

        assert M.veredicto([1, 2, 3], [1, 2]) == (PASA, True, ["caída"], [])
        assert llamadas == [2]

    def test_si_opera_igual_o_mas_compara_sin_bandas(self, monkeypatch: pytest.MonkeyPatch) -> None:
        vistas: List[Any] = []
        monkeypatch.setattr(M, "bandas_por_azar", lambda ref, n: pytest.fail("no debía adelgazar"))
        monkeypatch.setattr(M, "medir", lambda ops: len(ops))
        monkeypatch.setattr(M, "comparar", lambda a, b, bandas: vistas.append(bandas) or (NO_PASA, [], []))

        assert M.veredicto([1, 2], [1, 2, 3]) == (NO_PASA, False, [], [])
        assert vistas == [None]
