# -*- coding: utf-8 -*-
"""Pruebas de `scripts/descargar_reportes_sec.py` que no necesitan red.

Fijan los arreglos que la fuente necesita (comprobados el 26/10/2026): si
alguien los borra pensando que sobran, la descarga sigue "funcionando" y
devuelve 1 reporte de XOM, 30 de DIS y ninguno de EA, sin un solo error.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from src.backtest.reportes import DESPUES

RAIZ = Path(__file__).resolve().parent.parent
RUTA = RAIZ / "scripts" / "descargar_reportes_sec.py"


def _cargar() -> Any:
    especificacion = importlib.util.spec_from_file_location("descargar_reportes_sec", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["descargar_reportes_sec"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


def test_el_reporte_manual_de_ttwo_es_tras_el_cierre() -> None:
    """02/2023: 21:16Z en invierno son las 16:16 NY; el hueco, el 07/02."""
    modulo = _cargar()
    reportes = modulo.manuales("TTWO")
    assert [r.fecha for r in reportes] == ["2023-02-06"]
    assert reportes[0].tramo == DESPUES
    assert reportes[0].origen == "manual"


def test_sin_manuales_no_inventa_nada() -> None:
    assert _cargar().manuales("MSFT") == []


def test_los_arreglos_de_la_fuente_siguen_declarados() -> None:
    modulo = _cargar()
    assert modulo.CIK_DIRECTO["EA"] == "0000712515"
    assert "0001001039" in modulo.CIK_ADICIONAL["DIS"]
    assert "0000034088" in modulo.CIK_ADICIONAL["XOM"]
    assert len(modulo.SIMBOLOS) == 25
