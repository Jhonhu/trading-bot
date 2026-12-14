# -*- coding: utf-8 -*-
"""Pruebas del filtro de universo del estudio.

Brecha de fidelidad vista el 13/10/2026, al leer la cabecera de una corrida:

    simbolos: 24 | AAPL, AMD, AMZN, BA, BAC, CAT, CSCO, CVX, DIS, GOOGL, ...

El estudio corre **24 simbolos** y produccion opera **8** desde el 05/10/2026,
uno por sector. El `+863.260` citado en M-15 de `docs/MEDICIONES.md` sale de un universo tres
veces mayor que el que el bot toca, y eso no estaba dicho en ninguna parte — solo
se mencionaba que el backtest corrio sin tope de posiciones.

El filtro lee `config/symbols_config.yaml` en vez de llevar la lista escrita: una
lista copiada seria otra copia de lo que gobierna, y el dia que el universo
cambiara el estudio seguiria midiendo el anterior sin avisar. Es el defecto
recurrente del proyecto, y estas pruebas son la atadura.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Dict

import pandas as pd
import pytest
import yaml

from src.backtest.estudio import (
    RUTA_SIMBOLOS,
    cargar_datos,
    simbolos_de_produccion,
)


@pytest.fixture(scope="module")
def declarados() -> Dict[str, Any]:
    """La sección ``symbols`` de ``config/symbols_config.yaml``."""
    return yaml.safe_load(io.open(RUTA_SIMBOLOS, encoding="utf-8").read())["symbols"]


class TestElUniversoSaleDelYAML:
    """La atadura entre el estudio y lo que gobierna."""

    def test_coincide_con_los_habilitados_del_yaml(
        self, declarados: Dict[str, Any]
    ) -> None:
        """LA ATADURA. El conjunto se deriva, no se escribe.

        El esperado se calcula aquí a partir del YAML en vez de listarse: si se
        listara, la prueba y el código serían dos copias y habría que acordarse
        de cambiar las dos.
        """
        esperado = {
            simbolo
            for simbolo, config in declarados.items()
            if isinstance(config, dict) and config.get("enabled")
        }

        assert simbolos_de_produccion() == esperado

    def test_los_deshabilitados_quedan_fuera(
        self, declarados: Dict[str, Any]
    ) -> None:
        """LA DISCRIMINACIÓN. No devuelve simplemente todo lo declarado.

        Sin esto, una función que devolviera el YAML entero pasaría la prueba de
        arriba el día que todos estuvieran habilitados, y el filtro no filtraría
        nada sin que nada avisara.
        """
        apagados = {
            simbolo
            for simbolo, config in declarados.items()
            if isinstance(config, dict) and not config.get("enabled")
        }

        assert apagados, "la prueba no vale si no hay ninguno deshabilitado"
        assert not (simbolos_de_produccion() & apagados)

    def test_un_yaml_sin_habilitados_no_pasa_en_silencio(
        self, tmp_path: Path
    ) -> None:
        """Un conjunto vacío filtraría TODO y el estudio diría "sin datos".

        Es el fallo que hay que hacer ruidoso: una tabla vacía parece un
        resultado, y el motivo real —nadie habilitado— quedaría invisible.
        """
        ruta = tmp_path / "symbols_config.yaml"
        ruta.write_text(
            yaml.safe_dump({"symbols": {"NVDA": {"enabled": False}}}),
            encoding="utf-8",
        )

        with pytest.raises(SystemExit):
            simbolos_de_produccion(ruta)

    def test_un_yaml_que_falta_no_pasa_en_silencio(self, tmp_path: Path) -> None:
        """Sin el archivo no se puede saber qué opera producción."""
        with pytest.raises(SystemExit):
            simbolos_de_produccion(tmp_path / "no-existe.yaml")


class TestElFiltroAlCargarDatos:
    """``cargar_datos`` respeta el universo que se le pide."""

    @staticmethod
    def _escribir(dir_velas: Path, dir_confluencia: Path, simbolos: Any) -> None:
        """Crea un CSV de velas y otro de confluencia por símbolo.

        Args:
            dir_velas: Destino de las velas.
            dir_confluencia: Destino de la confluencia.
            simbolos: Tickers a crear.
        """
        dir_velas.mkdir(exist_ok=True)
        dir_confluencia.mkdir(exist_ok=True)
        for simbolo in simbolos:
            pd.DataFrame(
                {
                    "date": ["2020-01-02", "2020-01-03"],
                    "open": [100.0, 101.0],
                    "high": [101.0, 102.0],
                    "low": [99.0, 100.0],
                    "close": [100.5, 101.5],
                }
            ).to_csv(dir_velas / f"{simbolo}.csv", index=False)
            pd.DataFrame({"indice": [0, 1], "alcistas": [3, 4]}).to_csv(
                dir_confluencia / f"{simbolo}.csv", index=False
            )

    def test_sin_filtro_carga_todo(self, tmp_path: Path) -> None:
        """El comportamiento por omisión no cambia.

        Importa: las cifras publicadas se midieron sin filtro, y si el filtro
        fuera el defecto una tabla nueva parecería comparable con una vieja
        cuando no lo es.
        """
        velas, confluencia = tmp_path / "v", tmp_path / "c"
        self._escribir(velas, confluencia, ["NVDA", "AAPL", "KO"])

        assert set(cargar_datos(velas, confluencia, silencioso=True)) == {
            "NVDA",
            "AAPL",
            "KO",
        }

    def test_con_filtro_deja_solo_los_pedidos(self, tmp_path: Path) -> None:
        """Lo que no está en el universo no se carga."""
        velas, confluencia = tmp_path / "v", tmp_path / "c"
        self._escribir(velas, confluencia, ["NVDA", "AAPL", "KO"])

        datos = cargar_datos(
            velas, confluencia, silencioso=True, simbolos=frozenset({"NVDA", "KO"})
        )

        assert set(datos) == {"NVDA", "KO"}

    def test_un_filtro_que_no_deja_nada_no_pasa_en_silencio(
        self, tmp_path: Path
    ) -> None:
        """Cero símbolos imprimiría una tabla vacía que parecería un resultado."""
        velas, confluencia = tmp_path / "v", tmp_path / "c"
        self._escribir(velas, confluencia, ["NVDA"])

        with pytest.raises(SystemExit):
            cargar_datos(
                velas, confluencia, silencioso=True, simbolos=frozenset({"TSLA"})
            )

    def test_avisa_de_un_habilitado_sin_datos_de_estudio(
        self, tmp_path: Path, capsys: Any
    ) -> None:
        """Un símbolo que producción opera y el estudio no mide es un hueco.

        No es un detalle: el resultado simplemente no lo incluye, y sin aviso
        nadie sabría que la cartera medida es más pequeña que la real.
        """
        velas, confluencia = tmp_path / "v", tmp_path / "c"
        self._escribir(velas, confluencia, ["NVDA"])

        datos = cargar_datos(
            velas, confluencia, simbolos=frozenset({"NVDA", "FALTA"})
        )

        assert set(datos) == {"NVDA"}
        assert "FALTA" in capsys.readouterr().out


def test_los_ocho_de_produccion_tienen_datos_de_estudio() -> None:
    """Los 8 habilitados están entre los 24 que el estudio puede medir.

    Si alguno faltara, correr con ``--solo-produccion`` mediría una cartera más
    chica que la real sin que el número lo dijera. Se comprueba contra la lista
    de los 24 que salió de la corrida del 13/10/2026, no contra el disco: los
    CSV viven en el droplet y esta prueba corre en local.
    """
    veinticuatro = {
        "AAPL", "AMD", "AMZN", "BA", "BAC", "CAT", "CSCO", "CVX",
        "DIS", "GOOGL", "INTC", "JNJ", "JPM", "KO", "META", "MSFT",
        "NKE", "NVDA", "PFE", "PG", "SBUX", "TTWO", "UNH", "XOM",
    }

    faltantes = simbolos_de_produccion() - veinticuatro

    assert not faltantes, f"habilitados sin datos de estudio: {sorted(faltantes)}"
