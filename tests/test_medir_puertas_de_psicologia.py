# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_puertas_de_psicologia.py` que no necesitan datos.

Lo que fijan: que las puertas se apliquen en el orden de llegada del ciclo de
entrada, que una entrada bloqueada no cuente para los topes —como en
produccion—, que la semanal no pueda morder con dos ciclos por semana, y que
los umbrales salgan del YAML que gobierna.
"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

RAIZ = Path(__file__).resolve().parent.parent
RUTA = RAIZ / "scripts" / "medir_puertas_de_psicologia.py"


def _cargar() -> Any:
    """Importa el script por ruta."""
    especificacion = importlib.util.spec_from_file_location("puertas", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["puertas"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


ORDEN = {"NVDA": 0, "MSFT": 1, "KO": 2, "UNH": 3}


def test_el_tope_diario_deja_pasar_las_dos_primeras_en_orden_de_llegada() -> None:
    """Las que llegan primero entran: es el orden de `simbolos_habilitados()`.

    Lo que rompe si falla: el script atribuiría el bloqueo a otras operaciones
    y la comparación de 'target bloq' contra 'target resto' mediría otra cosa.
    """
    modulo = _cargar()
    entradas = [("2020-01-06", s, s) for s in ("KO", "UNH", "NVDA", "MSFT")]

    aceptadas, bloqueadas = modulo.aplicar_puertas(entradas, ORDEN, {})

    assert aceptadas == ["NVDA", "MSFT"]
    assert bloqueadas[modulo.DIARIA] == ["KO", "UNH"]


def test_una_bloqueada_no_cuenta_para_el_tope() -> None:
    """Como en produccion: una entrada que no se ejecuta no ocupa cupo.

    NVDA se bloquea por FOMO, así que MSFT y KO entran sin chocar con el diario.
    """
    modulo = _cargar()
    entradas = [("2020-01-06", s, s) for s in ("NVDA", "MSFT", "KO")]
    retornos = {id("NVDA"): 7.0}

    aceptadas, bloqueadas = modulo.aplicar_puertas(entradas, ORDEN, retornos)

    assert aceptadas == ["MSFT", "KO"]
    assert bloqueadas[modulo.FOMO] == ["NVDA"]
    assert bloqueadas[modulo.DIARIA] == []


def test_el_fomo_bloquea_desde_el_umbral_exacto() -> None:
    """``>=`` como en el checker: +5,0% bloquea, +4,9% no."""
    modulo = _cargar()
    a, b = "a", "b"
    entradas = [("2020-01-06", "NVDA", a), ("2020-01-07", "NVDA", b)]

    aceptadas, bloqueadas = modulo.aplicar_puertas(
        entradas, ORDEN, {id(a): 5.0, id(b): 4.9}
    )

    assert bloqueadas[modulo.FOMO] == [a]
    assert aceptadas == [b]


def test_la_semanal_NO_puede_morder_con_dos_ciclos_por_semana() -> None:
    """LA DEDUCCIÓN, fijada. 2 por día x 2 días = 4 < 5.

    Lunes y viernes llenos hasta el tope diario: la semanal nunca llega a 5. Si
    algún día se añade un tercer ciclo semanal, esta prueba se pone roja y la
    semanal pasa a importar.
    """
    modulo = _cargar()
    entradas = [
        (fecha, s, f"{fecha}-{s}")
        for fecha in ("2020-01-06", "2020-01-10")
        for s in ("NVDA", "MSFT", "KO")
    ]

    _, bloqueadas = modulo.aplicar_puertas(entradas, ORDEN, {})

    assert bloqueadas[modulo.SEMANAL] == []
    assert len(bloqueadas[modulo.DIARIA]) == 2, "el tercero de cada día"


def test_la_semana_empieza_en_lunes() -> None:
    modulo = _cargar()

    assert modulo.lunes_de("2020-01-10") == "2020-01-06"
    assert modulo.lunes_de("2020-01-06") == "2020-01-06"


def test_las_puertas_salen_del_yaml_que_gobierna() -> None:
    """LA ATADURA. Si produccion cambia un umbral, este script mediría otro."""
    modulo = _cargar()
    psico = yaml.safe_load(
        io.open(RAIZ / "config" / "risk_config.yaml", encoding="utf-8").read()
    )["psychology"]

    assert modulo.MAX_POR_DIA == int(psico["max_trades_per_day"])
    assert modulo.MAX_POR_SEMANA == int(psico["max_trades_per_week"])
    assert modulo.FOMO_PCT == float(psico["fomo_price_surge_pct"])


def test_lo_que_se_mide_va_por_salida_aunque_las_puertas_vayan_por_llegada() -> None:
    """`soportabilidad.medir` exige la cartera por SALIDA y no reordena.

    Lo que rompe si falla: las cinco medidas de M-46 salen de otro orden. Hasta
    el 28/10/2026 las dos carteras iban por entrada.
    """
    modulo = _cargar()
    larga = SimpleNamespace(fecha_entrada="2020-01-06", fecha_salida="2020-06-01", simbolo="NVDA")
    corta = SimpleNamespace(fecha_entrada="2020-01-07", fecha_salida="2020-01-20", simbolo="MSFT")
    entradas = [("2020-01-06", "NVDA", larga), ("2020-01-07", "MSFT", corta)]

    base, aceptadas, bloqueadas = modulo.carteras(entradas, ORDEN, {})

    assert base == [corta, larga]
    assert aceptadas == [corta, larga]
    assert all(not lista for lista in bloqueadas.values())
