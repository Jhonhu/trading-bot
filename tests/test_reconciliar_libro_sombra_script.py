# -*- coding: utf-8 -*-
"""Pruebas de extremo a extremo de `scripts/reconciliar_libro_sombra.py`.

Los módulos de las partes A y B tienen sus pruebas. Lo que solo se ve aquí es el
ENGANCHE: que el script entregue al comparador las velas unidas, los símbolos
vigilados y la configuración que gobierna, y que la última línea sea siempre
``SIN EXPLICAR: N`` —es lo que lee ``respaldar_estado.ps1`` para saber que la
reconciliación terminó—. Un script que "corre" sin buscar señales perdidas
saldría con 0 y se leería como "todo cuadra".
"""

from __future__ import annotations

import importlib.util
import json
import logging
import pickle
import sys
from pathlib import Path
from typing import Any, List

import pandas as pd
import pytest

from tests.test_strategy import velas_alcistas

RUTA = Path(__file__).resolve().parent.parent / "scripts" / "reconciliar_libro_sombra.py"


def _cargar() -> Any:
    especificacion = importlib.util.spec_from_file_location("reconciliar_script", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["reconciliar_script"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


M = _cargar()


@pytest.fixture(autouse=True)
def _config_sin_el_env_real(monkeypatch: pytest.MonkeyPatch, proyecto_temporal: Path) -> None:
    """Da al script la configuración del proyecto temporal, no la del ``.env`` real.

    La parte B llama a ``load_config()`` sin ruta, que lee el ``.env`` del
    proyecto y cachea la configuración para toda la sesión. Hasta el 28/10/2026
    estas pruebas pasaban solo donde hay un ``.env`` (el PC y el droplet),
    cargaban los secretos reales en el proceso de pruebas y fallaban en un
    checkout limpio. El proyecto temporal copia los YAML reales con variables
    falsas, y ``forzar_recarga`` evita dejar nada en la caché.

    Args:
        monkeypatch: Fixture de pytest.
        proyecto_temporal: Copia del proyecto con las variables de ``entorno_env``.
    """
    from src import config as modulo_config

    original = modulo_config.load_config

    def cargar(ruta_proyecto: Path | None = None, forzar_recarga: bool = False) -> Any:
        return original(ruta_proyecto=ruta_proyecto or proyecto_temporal, forzar_recarga=True)

    monkeypatch.setattr(modulo_config, "load_config", cargar)


# Velas que terminan DESPUÉS del corte de la parte B (27/10/2026), guardadas tras
# el cierre del último día: todas cerradas.
FECHAS = pd.bdate_range(end="2026-10-30", periods=120)
GUARDADO = "2026-10-30T21:30:00+00:00"


def _estado(tmp_path: Path, operaciones: List[dict], con_indice: bool = False,
            indice_bajista: bool = False) -> Path:
    estado = tmp_path / "state"
    cache = estado / "cache"
    cache.mkdir(parents=True)
    velas = velas_alcistas(n=len(FECHAS), precio_final=120.0).assign(date=FECHAS)
    claves = ["historico:NVDA:6 M:1 day", "historico:NVDA:2 Y:1 day"]
    if con_indice:
        # SPY alcista: el régimen de la variante deja nacer señales.
        claves.append("historico:SPY:2 Y:1 day")
    for clave in claves:
        nombre = clave.replace(":", "_").replace(" ", "")
        marco = velas
        if "SPY" in clave and indice_bajista:
            marco = velas.assign(close=velas["close"].values[::-1])
        with (cache / f"{nombre}.pkl").open("wb") as archivo:
            pickle.dump(marco, archivo)
        (cache / f"{nombre}.json").write_text(
            json.dumps({"clave": clave, "guardado_utc": GUARDADO}), encoding="utf-8"
        )
    for archivo in ("libro_sombra.json", "libro_sombra_variante.json"):
        (estado / archivo).write_text(json.dumps({"operaciones": operaciones}), encoding="utf-8")
    return estado


def _confluencia_al_final() -> int:
    from src.analysis.technical import TechnicalAnalyzer
    from src.config import load_config

    logging.getLogger("src.analysis.technical").setLevel(logging.CRITICAL)
    velas = velas_alcistas(n=len(FECHAS), precio_final=120.0).assign(date=FECHAS)
    analizador = TechnicalAnalyzer(load_config().symbol_config("NVDA"))
    return int(analizador.analizar("NVDA", velas.iloc[:-1]).indicadores_alcistas)


def test_una_senal_del_gemelo_que_falta_hace_salir_con_1(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    assert _confluencia_al_final() >= 3, "Precondición: las velas dobles deben calificar."
    estado = _estado(tmp_path, operaciones=[])

    codigo = M.main(["script", str(estado), str(tmp_path / "sin-estudio")])

    salida = capsys.readouterr().out.strip().splitlines()
    assert codigo == 1
    assert salida[-1].startswith("SIN EXPLICAR: ") and int(salida[-1].split(": ")[1]) > 0
    assert any("no nació" in linea for linea in salida)


def test_la_unica_linea_que_empieza_por_sin_explicar_es_la_ultima(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """``respaldar_estado.ps1`` toma la ÚLTIMA; una por parte la confundiría si cambia el orden."""
    estado = _estado(tmp_path, operaciones=[])

    M.main(["script", str(estado), str(tmp_path / "sin-estudio")])

    salida = capsys.readouterr().out.strip().splitlines()
    assert [i for i, linea in enumerate(salida) if linea.startswith("SIN EXPLICAR:")] == [len(salida) - 1]


def test_sin_csv_del_estudio_lo_avisa(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    estado = _estado(tmp_path, operaciones=[])

    M.main(["script", str(estado), str(tmp_path / "sin-estudio")])

    assert "sin CSV del estudio" in capsys.readouterr().out


def _linea_parte_b(salida: str, libro: str) -> str:
    return next(l for l in salida.splitlines() if l.startswith(f"{libro} (parte B"))


def test_con_el_indice_la_variante_busca_senales_perdidas(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    estado = _estado(tmp_path, operaciones=[], con_indice=True)

    M.main(["script", str(estado), str(tmp_path / "sin-estudio")])

    linea = _linea_parte_b(capsys.readouterr().out, "VARIANTE")
    assert " 0 símbolo-vela revisados" not in linea
    assert "0 diferencias" not in linea


def test_con_el_indice_bajista_la_variante_no_ve_perdidas_y_el_base_si(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """Ata el régimen al script: si no llegara al comparador, la variante vería lo del base."""
    estado = _estado(tmp_path, operaciones=[], con_indice=True, indice_bajista=True)

    M.main(["script", str(estado), str(tmp_path / "sin-estudio")])

    salida = capsys.readouterr().out
    assert "0 diferencias" in _linea_parte_b(salida, "VARIANTE")
    assert "0 diferencias" not in _linea_parte_b(salida, "LIBRO BASE")


def test_sin_el_indice_la_variante_lo_avisa_y_no_busca(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    estado = _estado(tmp_path, operaciones=[], con_indice=False)

    M.main(["script", str(estado), str(tmp_path / "sin-estudio")])

    salida = capsys.readouterr().out
    assert " 0 símbolo-vela revisados" in _linea_parte_b(salida, "VARIANTE")
    assert "sin velas de SPY" in salida


def test_el_script_no_lee_el_env_real(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ni siquiera donde existe: el ``.env`` real es producción y no se carga en pruebas.

    Se registra lo que se pide leer en vez de leerlo, así que esta prueba no
    carga secretos ni cuando falla.
    """
    from src import config as modulo_config

    pedidos: List[Path] = []

    def registrar(ruta: Path, **kwargs: Any) -> bool:
        pedidos.append(Path(ruta).resolve())
        return False

    monkeypatch.setattr(modulo_config, "load_dotenv", registrar)
    estado = _estado(tmp_path, operaciones=[])

    M.main(["script", str(estado), str(tmp_path / "sin-estudio")])

    assert pedidos, "Precondición: la parte B carga la configuración."
    assert (modulo_config.PROJECT_ROOT / ".env").resolve() not in pedidos
