# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_salida_antes_de_reporte.py` sin datos de mercado.

Lo que más importa fijar es `juzgar`: es el criterio que el usuario aprobó
ANTES de correr (26/10/2026). Si alguien lo afloja después de ver la tabla,
la medición deja de ser una prueba y pasa a ser una justificación.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

from src.backtest.replay import MotivoSalida, Operacion
from src.backtest.reportes import ANTES, DESPUES, Reporte
from src.backtest.soportabilidad import INDISTINGUIBLE, INTERCAMBIO, NO_PASA, PASA

RAIZ = Path(__file__).resolve().parent.parent
RUTA = RAIZ / "scripts" / "medir_salida_antes_de_reporte.py"


def _cargar() -> Any:
    especificacion = importlib.util.spec_from_file_location("salida_reporte", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["salida_reporte"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


M = _cargar()


def _rep(fecha: str, tramo: str = DESPUES) -> Reporte:
    hora = "16:05:00" if tramo == DESPUES else "07:00:00"
    return Reporte("MSFT", f"{fecha}T{hora}-04:00", tramo, "x")


class TestSinAmbiguos:
    def test_quita_los_dos_de_un_par_cercano(self) -> None:
        reportes = [_rep("2019-01-02"), _rep("2019-01-29"), _rep("2019-04-30")]
        assert [r.fecha for r in M.sin_ambiguos(reportes)] == ["2019-04-30"]

    def test_un_trimestre_normal_no_se_toca(self) -> None:
        reportes = [_rep("2019-01-29"), _rep("2019-04-30"), _rep("2019-07-18")]
        assert len(M.sin_ambiguos(reportes)) == 3

    def test_la_frontera_de_60_dias_ya_no_es_ambigua(self) -> None:
        reportes = [_rep("2019-01-01"), _rep("2019-03-02")]  # 60 días exactos
        assert len(M.sin_ambiguos(reportes)) == 2


class TestSesionesDeReaccion:
    SESIONES = {"MSFT": ["2019-01-02", "2019-01-03", "2019-01-29", "2019-01-30"]}

    def test_tras_el_cierre_reacciona_al_dia_siguiente(self) -> None:
        sesiones = M.sesiones_de_reaccion({"MSFT": [_rep("2019-01-29")]}, self.SESIONES, False)
        assert sesiones == {"MSFT": frozenset({"2019-01-30"})}

    def test_conservadora_quita_los_ambiguos(self) -> None:
        reportes = {"MSFT": [_rep("2019-01-02", ANTES), _rep("2019-01-29")]}
        assert M.sesiones_de_reaccion(reportes, self.SESIONES, False)["MSFT"] == frozenset(
            {"2019-01-02", "2019-01-30"}
        )
        assert M.sesiones_de_reaccion(reportes, self.SESIONES, True)["MSFT"] == frozenset()

    def test_un_simbolo_sin_reportes_es_un_error_no_un_silencio(self) -> None:
        with pytest.raises(ValueError, match="KO"):
            M.sesiones_de_reaccion({"MSFT": []}, {**self.SESIONES, "KO": ["2019-01-02"]}, False)


def test_en_r_mide_contra_el_peor_llenado() -> None:
    """Riesgo = acciones x (límite - stop) = 100 x (101 - 96) = 500."""
    operacion = Operacion(
        simbolo="MSFT", fecha_entrada="2019-01-02", precio_entrada=100.0, stop=96.0,
        target=120.0, fecha_salida="2019-01-03", precio_salida=90.0,
        motivo_salida=MotivoSalida.STOP, acciones=100, confluencia=4, comisiones=0.0,
        pnl=-1000.0, precio_limite=101.0,
    )
    assert M.en_r(operacion) == pytest.approx(-2.0)


def _r(pnl: float, cola: int = 5) -> Dict[str, float]:
    return {"pnl": pnl, "cola": cola}


def _cruce(a: float, opt: float, cons: float, ver_opt: str = INDISTINGUIBLE,
           ver_cons: str = INDISTINGUIBLE, cola_opt: int = 5) -> Dict[str, Any]:
    return {"a": _r(a), "opt": _r(opt, cola_opt), "cons": _r(cons),
            "ver_opt": ver_opt, "ver_cons": ver_cons}


class TestElCriterioDeclarado:
    def test_adoptar_si_la_conservadora_gana_en_los_cuatro(self) -> None:
        assert M.juzgar([_cruce(100, 120, 100)] * 4) == M.ADOPTAR

    def test_no_adoptar_si_un_cruce_pierde_aunque_sea_poco(self) -> None:
        cruces = [_cruce(100, 120, 110)] * 3 + [_cruce(100, 120, 99)]
        assert M.juzgar(cruces) == M.INTERCAMBIO_GLOBAL

    def test_no_adoptar_si_el_dolor_no_pasa(self) -> None:
        cruces = [_cruce(100, 120, 110)] * 3 + [_cruce(100, 120, 110, ver_cons=NO_PASA)]
        assert M.juzgar(cruces) != M.ADOPTAR

    def test_rechazar_si_la_optimista_pierde_y_no_protege(self) -> None:
        assert M.juzgar([_cruce(100, 90, 80)] * 4) == M.RECHAZAR

    def test_protege_la_cola_es_intercambio_no_rechazo(self) -> None:
        cruces = [_cruce(100, 90, 80)] * 3 + [_cruce(100, 90, 80, cola_opt=2)]
        assert M.juzgar(cruces) == M.INTERCAMBIO_GLOBAL

    @pytest.mark.parametrize("veredicto", [PASA, INTERCAMBIO])
    def test_mejora_el_dolor_es_intercambio_no_rechazo(self, veredicto: str) -> None:
        cruces = [_cruce(100, 90, 80)] * 3 + [_cruce(100, 90, 80, ver_opt=veredicto)]
        assert M.juzgar(cruces) == M.INTERCAMBIO_GLOBAL

    def test_si_la_optimista_gana_en_alguno_no_se_rechaza(self) -> None:
        cruces = [_cruce(100, 90, 80)] * 3 + [_cruce(100, 101, 80)]
        assert M.juzgar(cruces) == M.INTERCAMBIO_GLOBAL


class TestLaVarianteSinReentrada:
    """M-54 no separaba cuánto del coste es la salida y cuánto las reentradas."""

    def test_cartera_entrega_la_reentrada_a_la_simulacion(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Lección de M-40: no basta con aceptarla, hay que ENTREGARLA."""
        vistos = []

        def repetir(**kwargs: Any) -> Any:
            vistos.append(kwargs["params"].reentrada_tras_reporte)
            return type("R", (), {"operaciones": [], "senales_omitidas_por_reporte": 0})()

        monkeypatch.setattr(M, "repetir_senales", repetir)

        M.cartera({"NVDA": (None, {})}, 0.006, {"NVDA": frozenset()}, reentrada=False)
        M.cartera({"NVDA": (None, {})}, 0.006, {"NVDA": frozenset()})

        assert vistos == [False, True]

    def test_la_descomposicion_suma_el_total(self) -> None:
        """Sostener 100, vender sin reentrada 80, con reentrada 88: la salida
        cuesta 20 y las reentradas devuelven 8."""
        d = M.descomponer({"pnl": 100.0}, {"pnl": 88.0}, {"pnl": 80.0})

        assert d["total"] == pytest.approx(-0.12)
        assert d["salida"] == pytest.approx(-0.20)
        assert d["reentradas"] == pytest.approx(0.08)
        assert d["salida"] + d["reentradas"] == pytest.approx(d["total"])


def test_cartera_ordena_por_salida(monkeypatch: pytest.MonkeyPatch) -> None:
    """`soportabilidad.medir` exige el orden por SALIDA y no reordena: una
    pérdida se sufre cuando se materializa. Hasta el 28/10/2026 esto ordenaba
    por entrada, y las cinco medidas de M-54 y M-70 salían de otro orden."""
    from types import SimpleNamespace

    temprana = SimpleNamespace(fecha_entrada="2020-03-01", fecha_salida="2020-03-05", simbolo="B")
    tardia = SimpleNamespace(fecha_entrada="2020-01-01", fecha_salida="2020-06-01", simbolo="A")

    def repetir(**kwargs: Any) -> Any:
        return type("R", (), {"operaciones": [tardia, temprana], "senales_omitidas_por_reporte": 0})()

    monkeypatch.setattr(M, "repetir_senales", repetir)

    operaciones, _ = M.cartera({"NVDA": (None, {})}, 0.006, None)

    assert operaciones == [temprana, tardia]
