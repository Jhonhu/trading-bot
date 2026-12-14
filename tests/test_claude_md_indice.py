# -*- coding: utf-8 -*-
"""CLAUDE.md y docs/MEDICIONES.md no pueden separarse en silencio.

Desde el 26/10/2026 (decisión del usuario) CLAUDE.md lleva la regla de cada
medición en una línea con su `M-NN`, y `docs/MEDICIONES.md` el texto completo.
El 14/10/2026 se había decidido NO tener dos registros vivos precisamente porque
el que no se carga deriva. Esto es lo que lo impide: cada entrada del detalle
tiene su línea en el índice, y cada referencia del índice existe en el detalle.

Y un tope de tamaño, porque el archivo que se carga en cada sesión llegó a 2.750
líneas creciendo de a una entrada por vez: si vuelve a pasarlo, que la suite lo
diga en vez de descubrirlo otra vez a ojo.
"""

from __future__ import annotations

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CLAUDE = RAIZ / "CLAUDE.md"
MEDICIONES = RAIZ / "docs" / "MEDICIONES.md"

TOPE_DE_LINEAS = 800
ENCABEZADO = re.compile(r"^### (M-\d{2,3}) · ", re.MULTILINE)
REFERENCIA = re.compile(r"\bM-\d{2,3}\b")


def _entradas() -> list:
    return ENCABEZADO.findall(MEDICIONES.read_text(encoding="utf-8"))


def test_toda_entrada_del_detalle_tiene_su_linea_en_claude_md() -> None:
    citadas = set(REFERENCIA.findall(CLAUDE.read_text(encoding="utf-8")))
    sin_linea = [m for m in _entradas() if m not in citadas]
    assert not sin_linea, f"Entradas de MEDICIONES.md sin su línea en CLAUDE.md: {sin_linea}"


def test_toda_referencia_de_claude_md_existe_en_el_detalle() -> None:
    existentes = set(_entradas())
    rotas = sorted(set(REFERENCIA.findall(CLAUDE.read_text(encoding="utf-8"))) - existentes)
    assert not rotas, f"CLAUDE.md cita entradas que no existen en MEDICIONES.md: {rotas}"


def test_los_identificadores_son_unicos_y_consecutivos() -> None:
    """Estables y sin huecos: una entrada nueva toma el siguiente número."""
    numeros = [int(m[2:]) for m in _entradas()]
    assert len(numeros) == len(set(numeros)), "Hay un identificador repetido"
    assert numeros == list(range(1, len(numeros) + 1)), "Faltan números o están desordenados"


def test_claude_md_no_vuelve_a_crecer_sin_limite() -> None:
    lineas = len(CLAUDE.read_text(encoding="utf-8").splitlines())
    assert lineas <= TOPE_DE_LINEAS, (
        f"CLAUDE.md tiene {lineas} líneas (tope {TOPE_DE_LINEAS}). El detalle va en "
        f"docs/MEDICIONES.md; aquí, la regla en una línea con su M-NN."
    )
