# -*- coding: utf-8 -*-
"""Lo que la configuración no puede callar al arrancar (M-66).

Dos defectos del mismo tipo, encontrados el 27/10/2026:

* ``risk_manager.risk_per_trade`` caía a **0.02** si faltaba la clave: cuatro
  veces lo validado (0.005). La regla del proyecto es que lo desconocido falle
  hacia lo validado; para el riesgo por operación, lo único seguro es no
  arrancar.
* ``config.yaml`` declaraba ``risk_management`` (con ``risk_per_trade: 0.02``) y
  ``symbols`` (solo NVDA y TTWO), obligatorias y cargadas, pero que **ningún
  módulo leía**: lo que gobierna vive en ``risk_config.yaml`` y
  ``symbols_config.yaml``. Quien abriera el archivo creería que se arriesga el
  2%. Lo mismo la alerta de win rate (baseline 62%), retirada con ellas.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from src.config import CLAVES_DE_RIESGO, CLAVES_DOLOR_ESPERADO, ConfigError, load_config

RAIZ = Path(__file__).resolve().parent.parent


def _cambiar_riesgo(proyecto: Path, valor: object) -> None:
    """Reescribe ``capital.risk_per_trade`` del risk_config del proyecto temporal.

    ``valor`` ``None`` quita la clave.
    """
    ruta = proyecto / "config" / "risk_config.yaml"
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    if valor is None:
        del datos["capital"]["risk_per_trade"]
    else:
        datos["capital"]["risk_per_trade"] = valor
    ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")


class TestElRiesgoPorOperacionNoTieneValorPorOmision:
    def test_sin_la_clave_no_arranca(self, proyecto_temporal: Path) -> None:
        _cambiar_riesgo(proyecto_temporal, None)

        with pytest.raises(ConfigError, match="risk_per_trade"):
            load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)

    @pytest.mark.parametrize("valor", [0, -0.005, "medio"])
    def test_un_valor_no_positivo_o_no_numerico_no_arranca(
        self, proyecto_temporal: Path, valor: object
    ) -> None:
        _cambiar_riesgo(proyecto_temporal, valor)

        with pytest.raises(ConfigError, match="risk_per_trade"):
            load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)

    def test_el_gestor_usa_el_del_yaml(self, risk_manager: object, config: object) -> None:
        assert risk_manager.risk_per_trade == config.risk["capital"]["risk_per_trade"] == 0.005


def _cambiar_dolor(proyecto: Path, clave: str, valor: object) -> None:
    """Reescribe una clave de ``dolor_esperado``; ``valor`` ``None`` la quita."""
    ruta = proyecto / "config" / "risk_config.yaml"
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    if valor is None:
        del datos["dolor_esperado"][clave]
    else:
        datos["dolor_esperado"][clave] = valor
    ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")


class TestElSobreDeDolorNoTieneValoresPorOmision:
    """M-67: `sobre_de_dolor` caía a las cifras del 03/10 si faltaba una clave.

    Eran las de un simulador que ya no existe (antes del 13/10). Con la clave
    ausente, el reporte habría comparado la cuenta contra ellas sin decirlo.
    La procedencia cuenta igual: el mensaje la cita junto a las cifras.
    """

    @pytest.mark.parametrize("clave", CLAVES_DOLOR_ESPERADO)
    def test_sin_una_clave_no_arranca(self, proyecto_temporal: Path, clave: str) -> None:
        _cambiar_dolor(proyecto_temporal, clave, None)

        with pytest.raises(ConfigError, match=clave):
            load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)

    @pytest.mark.parametrize("valor", ["", "   ", 1251])
    def test_una_poblacion_vacia_o_no_textual_no_arranca(
        self, proyecto_temporal: Path, valor: object
    ) -> None:
        _cambiar_dolor(proyecto_temporal, "poblacion_de_referencia", valor)

        with pytest.raises(ConfigError, match="poblacion_de_referencia"):
            load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)


class TestConfigYamlNoDeclaraLoQueNadieLee:
    def test_sin_secciones_retiradas(self) -> None:
        principal = yaml.safe_load((RAIZ / "config.yaml").read_text(encoding="utf-8"))

        assert "risk_management" not in principal
        assert "symbols" not in principal
        retiradas = {"win_rate_baseline_pct", "win_rate_alert_threshold_pct",
                     "win_rate_alert_min_weeks"}
        assert not retiradas & set(principal["performance_reporting"])


def _cambiar(proyecto: Path, seccion: str, clave: str, valor: object) -> None:
    """Reescribe ``seccion.clave`` del risk_config temporal; ``None`` la quita."""
    ruta = proyecto / "config" / "risk_config.yaml"
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    if valor is None:
        del datos[seccion][clave]
    else:
        datos[seccion][clave] = valor
    ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")


class TestLosLimitesDeRiesgoNoTienenValorPorOmision:
    """M-69: el código tenía su propia copia de cada límite, y cuatro no
    coincidían con el YAML: R:B 1.5 (contra 4.0), 2 posiciones (contra 8), 25%
    de exposición (contra 50%) y target del 30% (contra 35%). Tres de ellas no
    las validaba nadie: sin la clave, el bot operaba otra regla en silencio."""

    @pytest.mark.parametrize("seccion,clave", [(s, c) for s, c, _ in CLAVES_DE_RIESGO])
    def test_sin_la_clave_no_arranca(self, proyecto_temporal: Path, seccion: str, clave: str) -> None:
        _cambiar(proyecto_temporal, seccion, clave, None)

        with pytest.raises(ConfigError, match=f"{seccion}.{clave}"):
            load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)

    @pytest.mark.parametrize("seccion,clave,valor", [
        ("limits", "max_daily_loss", 0),
        ("limits", "max_drawdown", 1.5),
        ("limits", "max_monthly_loss", "15%"),
        ("capital", "max_position_size_pct_of_equity", 50),
        ("capital", "max_concurrent_positions", 0),
        ("capital", "max_concurrent_positions", 2.5),
        ("capital", "min_shares_per_order", True),
        ("stop_and_target", "max_target_distance_pct", -0.35),
        ("stop_and_target", "atr_stop_multiple", 0),
    ])
    def test_un_valor_fuera_de_rango_no_arranca(
        self, proyecto_temporal: Path, seccion: str, clave: str, valor: object
    ) -> None:
        """Una fracción escrita en porcentaje (50 por 0.5) es el error típico."""
        _cambiar(proyecto_temporal, seccion, clave, valor)

        with pytest.raises(ConfigError, match=f"{seccion}.{clave}"):
            load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)

    def test_la_tabla_cubre_cada_limite_que_gobierna(self) -> None:
        """Escrita aparte a propósito: quitar una clave de la tabla la quitaría a
        la vez de la validación, del barrido y de las pruebas parametrizadas."""
        assert {(s, c) for s, c, _ in CLAVES_DE_RIESGO} == {
            ("capital", "risk_per_trade"),
            ("capital", "max_position_size_pct_of_equity"),
            ("capital", "max_concurrent_positions"),
            ("capital", "min_shares_per_order"),
            ("limits", "max_daily_loss"),
            ("limits", "max_monthly_loss"),
            ("limits", "max_drawdown"),
            ("stop_and_target", "min_stop_distance_pct"),
            ("stop_and_target", "max_stop_distance_pct"),
            ("stop_and_target", "max_target_distance_pct"),
            ("stop_and_target", "min_risk_reward_ratio"),
            ("stop_and_target", "atr_stop_multiple"),
            ("stop_and_target", "atr_period"),
        }

    @pytest.mark.parametrize("clave,valor,mensaje", [
        ("min_stop_distance_pct", 0.08, "menor que max_stop_distance_pct"),
        ("min_risk_reward_ratio", 0.5, "menor que 1.0"),
        ("atr_period", 1, "al menos 2"),
    ])
    def test_las_reglas_entre_limites_siguen_mordiendo(
        self, proyecto_temporal: Path, clave: str, valor: object, mensaje: str
    ) -> None:
        """Valores válidos sueltos que juntos no tienen sentido: los ve la
        coherencia de stop/target, no la tabla."""
        _cambiar(proyecto_temporal, "stop_and_target", clave, valor)

        with pytest.raises(ConfigError, match=mensaje):
            load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)

    def test_la_configuracion_real_arranca(self, config: object) -> None:
        """Control: lo que se exige es lo que el YAML ya tiene."""
        for seccion, clave, _ in CLAVES_DE_RIESGO:
            assert clave in config.risk[seccion]

    def test_el_codigo_no_tiene_su_propia_copia_de_ningun_limite(self) -> None:
        """Una sola fuente: el código lee cada límite sin valor por omisión.

        Si alguien vuelve a escribir ``.get("min_risk_reward_ratio", 1.5)``, el
        número del código vuelve a poder separarse del YAML sin que nada lo vea.
        """
        claves = "|".join(clave for _, clave, _ in CLAVES_DE_RIESGO)
        patron = re.compile(r"\.get\(\s*[\"'](" + claves + r")[\"']\s*,")
        hallazgos = [
            f"{ruta.relative_to(RAIZ)}:{numero}: {linea.strip()}"
            for ruta in sorted((RAIZ / "src").rglob("*.py"))
            for numero, linea in enumerate(ruta.read_text(encoding="utf-8").splitlines(), 1)
            if patron.search(linea)
        ]

        assert not hallazgos, "Límites con valor por omisión:\n" + "\n".join(hallazgos)
