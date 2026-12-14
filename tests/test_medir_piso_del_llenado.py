# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_piso_del_llenado.py` que no necesitan datos (M-39).

Fija el orden de la cartera: `soportabilidad.medir` la exige por fecha de
SALIDA y no reordena. Hasta el 28/10/2026 el script la entregaba por entrada, y
la peor racha de la referencia en R:B 4.0 salía −169.822 cuando es −293.096.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

RUTA = Path(__file__).resolve().parent.parent / "scripts" / "medir_piso_del_llenado.py"


def _cargar() -> Any:
    """Importa el script por ruta: ``scripts/`` no es un paquete."""
    especificacion = importlib.util.spec_from_file_location("piso_del_llenado", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["piso_del_llenado"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


def test_la_cartera_va_por_salida_y_suma_los_casos_tocados(monkeypatch: pytest.MonkeyPatch) -> None:
    """La que entra antes pero sale después va detrás."""
    modulo = _cargar()
    temprana = SimpleNamespace(fecha_entrada="2020-03-01", fecha_salida="2020-03-05", simbolo="B")
    tardia = SimpleNamespace(fecha_entrada="2020-01-01", fecha_salida="2020-06-01", simbolo="A")

    def repetir(**kwargs: Any) -> Any:
        return SimpleNamespace(
            operaciones=[tardia, temprana], descartadas_por_piso=1, recalculadas_fuera_de_banda=2
        )

    monkeypatch.setattr(modulo, "repetir_senales", repetir)

    operaciones, tocadas = modulo._cartera({"NVDA": (None, {})}, 4.0, modulo.PERMITIR)

    assert operaciones == [temprana, tardia]
    assert tocadas == 3
