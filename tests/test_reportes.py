# -*- coding: utf-8 -*-
"""Pruebas de `src/backtest/reportes.py`, sin red.

Lo que se fija aquí decide en qué apertura cae el hueco de cada reporte, y con
eso qué operaciones "atraviesan" un reporte en la medición. Un error de una
hora en la conversión a NY mueve un reporte publicado a las 16:04 al tramo de
sesión, y su hueco al día equivocado.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.backtest.reportes import (
    ANTES,
    DESPUES,
    SESION,
    Reporte,
    a_hora_ny,
    cargar,
    clasificar_tramo,
    extraer_reportes,
    fusionar_cercanos,
    guardar,
    sesion_de_reaccion,
)


def _r(publicado_ny: str, tramo: str = DESPUES, simbolo: str = "MSFT") -> Reporte:
    return Reporte(simbolo, publicado_ny, tramo, "0000789019")


class TestTramo:
    @pytest.mark.parametrize(
        "utc, esperado",
        [
            # Verano (EDT, UTC-4): 20:04Z son las 16:04 NY.
            ("2026-07-29T20:04:53.000Z", DESPUES),
            # Invierno (EST, UTC-5): 21:04Z son las 16:04 NY...
            ("2026-01-28T21:04:38.000Z", DESPUES),
            # ...y 20:30Z son las 15:30 NY: EN SESIÓN. Con un desfase fijo de
            # verano saldría "después" y el hueco caería un día tarde.
            ("2026-01-28T20:30:00.000Z", SESION),
            # Antes de la apertura: 11:32Z en enero son las 06:32 NY.
            ("2023-01-31T11:32:00.000Z", ANTES),
        ],
    )
    def test_convierte_con_horario_de_verano(self, utc: str, esperado: str) -> None:
        assert clasificar_tramo(a_hora_ny(utc)) == esperado

    @pytest.mark.parametrize(
        "hora, esperado",
        [("09:29", ANTES), ("09:30", SESION), ("15:59", SESION), ("16:00", DESPUES)],
    )
    def test_fronteras(self, hora: str, esperado: str) -> None:
        assert clasificar_tramo(a_hora_ny(f"2026-03-02T{hora}:00-05:00")) == esperado


class TestExtraer:
    BLOQUE = {
        "form": ["8-K", "8-K", "8-K/A", "10-Q", "8-K", "8-K"],
        "items": ["2.02,9.01", "7.01", "2.02", "", "2.02,7.01", "12.02"],
        "acceptanceDateTime": [
            "2026-07-29T20:04:53.000Z",
            "2026-07-30T12:00:00.000Z",
            "2026-08-05T20:00:00.000Z",
            "2026-08-01T12:00:00.000Z",
            "2015-10-22T20:00:00.000Z",
            "2026-09-01T20:00:00.000Z",
        ],
    }

    def test_solo_8k_con_item_202_desde_la_fecha(self) -> None:
        reportes = extraer_reportes("MSFT", [self.BLOQUE], "0000789019", "2016-01-01")
        assert [r.fecha for r in reportes] == ["2026-07-29"]
        assert reportes[0].tramo == DESPUES
        assert reportes[0].origen == "0000789019"


class TestFusionar:
    def test_dos_a_pocos_dias_son_uno_y_vale_el_primero(self) -> None:
        """El patrón de NKE: un segundo 2.02 a los 3 días."""
        reportes = fusionar_cercanos(
            [_r("2016-03-25T15:34:00-04:00"), _r("2016-03-22T16:26:00-04:00")]
        )
        assert [r.fecha for r in reportes] == ["2016-03-22"]

    def test_un_trimestre_despues_son_dos(self) -> None:
        reportes = fusionar_cercanos(
            [_r("2016-01-28T16:05:00-05:00"), _r("2016-04-21T16:05:00-04:00")]
        )
        assert len(reportes) == 2

    def test_la_frontera_de_diez_dias_ya_son_dos(self) -> None:
        reportes = fusionar_cercanos(
            [_r("2020-01-01T16:05:00-05:00"), _r("2020-01-11T16:05:00-05:00")]
        )
        assert len(reportes) == 2

    def test_se_compara_contra_el_ultimo_conservado(self) -> None:
        """Una cadena cada 7 días no se funde entera: el de 14 días queda."""
        reportes = fusionar_cercanos(
            [
                _r("2020-01-01T16:05:00-05:00"),
                _r("2020-01-08T16:05:00-05:00"),
                _r("2020-01-15T16:05:00-05:00"),
            ]
        )
        assert [r.fecha for r in reportes] == ["2020-01-01", "2020-01-15"]


class TestSesionDeReaccion:
    # Lunes 2026-10-26 a lunes 2026-11-02, sin fin de semana.
    SESIONES = ["2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30", "2026-11-02"]

    def test_antes_de_la_apertura_reacciona_ese_dia(self) -> None:
        assert sesion_de_reaccion(_r("2026-10-27T06:30:00-04:00", ANTES), self.SESIONES) == "2026-10-27"

    def test_en_sesion_reacciona_ese_dia(self) -> None:
        assert sesion_de_reaccion(_r("2026-10-27T12:00:00-04:00", SESION), self.SESIONES) == "2026-10-27"

    def test_tras_el_cierre_reacciona_la_sesion_siguiente(self) -> None:
        """MSFT el 28/10/2026: publica tras el cierre, el hueco es el jueves 29."""
        assert sesion_de_reaccion(_r("2026-10-28T16:05:00-04:00", DESPUES), self.SESIONES) == "2026-10-29"

    def test_un_viernes_tras_el_cierre_reacciona_el_lunes(self) -> None:
        assert sesion_de_reaccion(_r("2026-10-30T16:05:00-04:00", DESPUES), self.SESIONES) == "2026-11-02"

    def test_publicado_en_dia_sin_sesion_reacciona_en_la_siguiente(self) -> None:
        assert sesion_de_reaccion(_r("2026-10-31T08:00:00-04:00", ANTES), self.SESIONES) == "2026-11-02"

    def test_despues_de_la_ultima_sesion_conocida_es_none(self) -> None:
        assert sesion_de_reaccion(_r("2026-11-02T16:05:00-05:00", DESPUES), self.SESIONES) is None


def test_guardar_y_cargar_ida_y_vuelta(tmp_path: Path) -> None:
    datos = {"MSFT": [_r("2026-07-29T16:04:53-04:00")], "KO": [_r("2026-07-22T06:55:00-04:00", ANTES, "KO")]}
    ruta = tmp_path / "sub" / "reportes.json"
    guardar(datos, ruta)
    assert cargar(ruta) == datos
