# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_ventana_de_confluencia.py` que no necesitan datos.

Lo que fijan: que la ventana se corte **por calendario** —como IB interpreta
``"6 M"``— y no por número de velas, que la duración salga del YAML que
gobierna, y que el conteo distinga "confluencia distinta" de "cambia de
veredicto", que es lo único que altera una decisión.
"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

RAIZ = Path(__file__).resolve().parent.parent
RUTA = RAIZ / "scripts" / "medir_ventana_de_confluencia.py"


def _cargar() -> Any:
    """Importa el script por ruta, registrándolo antes por su ``@dataclass``."""
    especificacion = importlib.util.spec_from_file_location("ventana", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["ventana"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


def test_la_ventana_se_corta_por_calendario() -> None:
    """Seis meses hacia atrás desde la fecha, no 126 velas.

    Con días hábiles desde el 2020-01-01, el 2020-07-01 tiene su corte en el
    2020-01-01: la ventana arranca en la primera vela POSTERIOR, la del día 2.
    """
    modulo = _cargar()
    fechas = pd.Series(pd.date_range("2020-01-01", "2020-07-31", freq="B"))
    indice = int(fechas.searchsorted(pd.Timestamp("2020-07-01")))

    desde = modulo.inicio_de_ventana(indice, fechas)

    assert fechas.iloc[desde] == pd.Timestamp("2020-01-02")


def test_un_mes_con_mas_dias_habiles_da_una_ventana_mas_larga() -> None:
    """La razón de cortar por calendario: el número de velas varía."""
    modulo = _cargar()
    fechas = pd.Series(pd.date_range("2019-01-01", "2021-12-31", freq="B"))

    tamanos = {
        indice + 1 - modulo.inicio_de_ventana(indice, fechas)
        for indice in range(400, 600)
    }

    assert len(tamanos) > 1, "si fuera fijo, el corte no sería por calendario"


def test_un_cambio_de_3_a_4_no_es_un_cambio_de_veredicto() -> None:
    """LA DISCRIMINACIÓN. Solo cruzar el umbral cambia una decisión."""
    modulo = _cargar()
    c = modulo.Comparacion()

    c.registrar(3, 4)

    assert c.distintas == 1
    assert c.califica_solo_en_vivo == 0
    assert c.califica_solo_en_estudio == 0
    assert c.califican_en_estudio == 1


def test_cruzar_el_umbral_se_cuenta_en_su_direccion() -> None:
    """Las dos direcciones son errores distintos y no se suman a ciegas.

    *Solo en vivo* es una señal que el bot opera y el estudio nunca midió.
    *Solo en el estudio* es una señal que el estudio cuenta y el bot no vería.
    """
    modulo = _cargar()
    c = modulo.Comparacion()

    c.registrar(3, 2)
    c.registrar(2, 3)

    assert c.califica_solo_en_estudio == 1
    assert c.califica_solo_en_vivo == 1
    assert c.diferencias == {-1: 1, +1: 1}


def test_sin_dato_en_vivo_no_cuenta_como_acuerdo() -> None:
    """Un hueco no es una coincidencia: se cuenta aparte."""
    modulo = _cargar()
    c = modulo.Comparacion()

    c.registrar(3, None)
    c.registrar(None, 3)

    assert c.comparadas == 0
    assert c.sin_dato_en_vivo == 1


def test_la_duracion_sale_del_yaml_que_gobierna() -> None:
    """LA ATADURA. Si produccion cambia "6 M", este script mediría otra ventana."""
    modulo = _cargar()
    texto = io.open(RAIZ / "config" / "symbols_config.yaml", encoding="utf-8").read()
    datos = yaml.safe_load(texto)

    duraciones = {
        str(cfg.get("historial", {}).get("duracion"))
        for cfg in datos["symbols"].values()
    }

    assert duraciones == {f"{modulo.MESES_DE_VENTANA} M"}, duraciones
