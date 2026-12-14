"""Tests del manejo de zonas horarias.

El sistema usa DOS zonas separadas y confundirlas produciría errores caros:

* ``market_timezone`` (America/New_York) decide **cuándo** se opera.
* ``user_timezone`` (Etc/GMT+6) decide **cómo se muestran** las horas.

zona del usuario (UTC−6, sin horario de verano) no observa horario de verano (UTC−6 todo el año) y Nueva York sí. Eso
significa que la diferencia entre ambas **cambia dos veces al año**: 2 horas en
verano y 1 hora en invierno. Un bot que asumiera un desfase fijo enviaría las
órdenes con una hora de retraso durante medio año.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from src.timeutils import (
    FESTIVOS_MERCADO_EEUU,
    a_iso_utc,
    ahora_mercado,
    ahora_utc,
    desde_iso_utc,
    dias_habiles_hacia_atras,
    en_ventana_domingo,
    es_dia_habil_mercado,
    formatear_duracion,
    formatear_para_usuario,
    hora_cierre_mercado,
    mercado_abierto,
    parsear_hora,
)

NUEVA_YORK = ZoneInfo("America/New_York")
ZONA_USUARIO = ZoneInfo("Etc/GMT+6")


# ===========================================================================
# Horario de verano
# ===========================================================================
class TestHorarioDeVerano:
    """La diferencia entre Nueva York y zona del usuario (UTC−6, sin horario de verano) NO es constante."""

    def test_en_verano_hay_dos_horas_de_diferencia(self) -> None:
        """En julio, Nueva York está en EDT (UTC−4) y zona del usuario (UTC−6, sin horario de verano) en UTC−6."""
        momento = datetime(2026, 7, 15, 18, 0, tzinfo=timezone.utc)

        assert momento.astimezone(NUEVA_YORK).hour == 14
        assert momento.astimezone(ZONA_USUARIO).hour == 12

    def test_en_invierno_hay_una_hora_de_diferencia(self) -> None:
        """En enero, Nueva York está en EST (UTC−5) y zona del usuario (UTC−6, sin horario de verano) sigue en UTC−6."""
        momento = datetime(2026, 1, 15, 18, 0, tzinfo=timezone.utc)

        assert momento.astimezone(NUEVA_YORK).hour == 13
        assert momento.astimezone(ZONA_USUARIO).hour == 12

    def test_zona_usuario_no_cambia_de_offset(self) -> None:
        """zona del usuario (UTC−6, sin horario de verano) se mantiene en UTC−6 todo el año."""
        verano = datetime(2026, 7, 15, 12, 0, tzinfo=ZONA_USUARIO)
        invierno = datetime(2026, 1, 15, 12, 0, tzinfo=ZONA_USUARIO)

        assert verano.utcoffset() == timedelta(hours=-6)
        assert invierno.utcoffset() == timedelta(hours=-6)

    def test_nueva_york_si_cambia_de_offset(self) -> None:
        """Nueva York alterna entre UTC−4 y UTC−5."""
        verano = datetime(2026, 7, 15, 12, 0, tzinfo=NUEVA_YORK)
        invierno = datetime(2026, 1, 15, 12, 0, tzinfo=NUEVA_YORK)

        assert verano.utcoffset() == timedelta(hours=-4)
        assert invierno.utcoffset() == timedelta(hours=-5)

    def test_la_apertura_del_mercado_es_siempre_930_en_ny(self) -> None:
        """La hora de mercado es fija en NY, aunque cambie el UTC equivalente."""
        verano = datetime(2026, 7, 15, 13, 30, tzinfo=timezone.utc)
        invierno = datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)

        assert verano.astimezone(NUEVA_YORK).time() == time(9, 30)
        assert invierno.astimezone(NUEVA_YORK).time() == time(9, 30)


# ===========================================================================
# Configuración
# ===========================================================================
class TestConfiguracionDeZonas:
    """Ambas zonas se leen del ``.env`` y se validan al arrancar."""

    def test_las_zonas_se_cargan_correctamente(self, config: Any) -> None:
        """La configuración expone las dos zonas por separado."""
        assert str(config.market_timezone) == "America/New_York"
        assert str(config.user_timezone) == "Etc/GMT+6"

    def test_una_zona_invalida_impide_arrancar(
        self, proyecto_temporal: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Una zona horaria inexistente hace fallar la carga de configuración."""
        from src.config import ConfigError, load_config

        monkeypatch.setenv("USER_TIMEZONE", "America/Ciudad_Inventada")

        with pytest.raises(ConfigError, match="zona horaria"):
            load_config(ruta_proyecto=proyecto_temporal, forzar_recarga=True)


# ===========================================================================
# Serialización
# ===========================================================================
class TestSerializacion:
    """Internamente todo se guarda en UTC."""

    def test_ida_y_vuelta(self) -> None:
        """Serializar y deserializar conserva el instante."""
        original = datetime(2026, 7, 27, 19, 30, tzinfo=timezone.utc)

        assert desde_iso_utc(a_iso_utc(original)) == original

    def test_convierte_a_utc_al_serializar(self) -> None:
        """Un instante en hora de mercado se guarda como UTC."""
        en_ny = datetime(2026, 7, 27, 15, 0, tzinfo=NUEVA_YORK)

        texto = a_iso_utc(en_ny)

        assert texto.endswith("+00:00")
        assert desde_iso_utc(texto).hour == 19

    def test_rechaza_datetime_sin_zona(self) -> None:
        """Un datetime naive es ambiguo y nunca debe circular por el sistema."""
        with pytest.raises(ValueError, match="sin zona horaria"):
            a_iso_utc(datetime(2026, 7, 27, 15, 0))

    def test_none_devuelve_none(self) -> None:
        """Deserializar ``None`` no falla."""
        assert desde_iso_utc(None) is None
        assert desde_iso_utc("") is None


# ===========================================================================
# Presentación
# ===========================================================================
class TestPresentacion:
    """La zona del usuario solo se usa para mostrar."""

    def test_muestra_ambas_horas(self) -> None:
        """El formato incluye la hora local y la de mercado."""
        momento = datetime(2026, 7, 27, 19, 0, tzinfo=timezone.utc)

        texto = formatear_para_usuario(momento, ZONA_USUARIO, NUEVA_YORK)

        assert "13:00 local" in texto  # zona del usuario (UTC−6, sin horario de verano), UTC−6
        assert "15:00 NY" in texto  # Nueva York, EDT

    def test_formatear_duracion(self) -> None:
        """Las duraciones se leen en español y con la unidad adecuada."""
        assert formatear_duracion(timedelta(minutes=45)) == "45 min"
        assert formatear_duracion(timedelta(hours=2, minutes=15)) == "2 h 15 min"
        assert "día" in formatear_duracion(timedelta(days=3))


# ===========================================================================
# Calendario de mercado
# ===========================================================================
class TestCalendarioDeMercado:
    """Fines de semana, festivos y cierres anticipados."""

    def test_dia_habil_normal(self) -> None:
        """Un lunes corriente es día hábil."""
        assert es_dia_habil_mercado(date(2026, 7, 27))

    def test_fin_de_semana_no_es_habil(self) -> None:
        """Sábado y domingo no lo son."""
        assert not es_dia_habil_mercado(date(2026, 7, 25))
        assert not es_dia_habil_mercado(date(2026, 7, 26))

    def test_festivo_no_es_habil(self) -> None:
        """Thanksgiving 2026 está en la lista de festivos."""
        assert date(2026, 11, 26) in FESTIVOS_MERCADO_EEUU
        assert not es_dia_habil_mercado(date(2026, 11, 26))

    def test_cierre_anticipado(self) -> None:
        """La víspera de Navidad el mercado cierra a las 13:00."""
        assert hora_cierre_mercado(date(2026, 12, 24)) == time(13, 0)
        assert hora_cierre_mercado(date(2026, 7, 27)) == time(16, 0)

    def test_mercado_abierto_en_horario(self) -> None:
        """A las 10:00 de un lunes el mercado está abierto."""
        momento = datetime(2026, 7, 27, 10, 0, tzinfo=NUEVA_YORK)
        assert mercado_abierto(momento)

    def test_mercado_cerrado_antes_de_la_apertura(self) -> None:
        """A las 8:20 (pre-market) el mercado regular aún no abrió."""
        momento = datetime(2026, 7, 27, 8, 20, tzinfo=NUEVA_YORK)
        assert not mercado_abierto(momento)

    def test_mercado_cerrado_tras_el_cierre(self) -> None:
        """A las 16:30 ya cerró."""
        momento = datetime(2026, 7, 27, 16, 30, tzinfo=NUEVA_YORK)
        assert not mercado_abierto(momento)

    def test_mercado_cerrado_en_fin_de_semana(self) -> None:
        """El sábado a media mañana no hay mercado."""
        momento = datetime(2026, 7, 25, 11, 0, tzinfo=NUEVA_YORK)
        assert not mercado_abierto(momento)

    def test_dias_habiles_hacia_atras_salta_el_fin_de_semana(self) -> None:
        """La ventana rodante de PDT cuenta días hábiles, no naturales."""
        # Lunes 27 de julio de 2026 hacia atrás.
        habiles = dias_habiles_hacia_atras(date(2026, 7, 27), 5)

        assert len(habiles) == 5
        assert habiles[0] == date(2026, 7, 27)
        assert all(dia.weekday() < 5 for dia in habiles)
        assert date(2026, 7, 25) not in habiles  # sábado


# ===========================================================================
# Ventana de reconexión del domingo
# ===========================================================================
class TestVentanaDelDomingo:
    """IBGateway se desconecta cada domingo: dentro de la ventana es normal."""

    def test_dentro_de_la_ventana(self) -> None:
        """Domingo a las 16:00 NY está dentro de la ventana 15:00-17:00."""
        momento = datetime(2026, 7, 26, 16, 0, tzinfo=NUEVA_YORK)

        assert en_ventana_domingo(momento, time(15, 0), time(17, 0))

    def test_fuera_de_la_ventana_el_mismo_domingo(self) -> None:
        """Domingo a las 10:00 es una desconexión inesperada."""
        momento = datetime(2026, 7, 26, 10, 0, tzinfo=NUEVA_YORK)

        assert not en_ventana_domingo(momento, time(15, 0), time(17, 0))

    def test_otro_dia_nunca_esta_en_la_ventana(self) -> None:
        """Un martes a las 16:00 no es una desconexión esperada."""
        momento = datetime(2026, 7, 28, 16, 0, tzinfo=NUEVA_YORK)

        assert not en_ventana_domingo(momento, time(15, 0), time(17, 0))

    def test_la_ventana_se_evalua_en_hora_de_mercado(self) -> None:
        """Un instante que en la zona del usuario es domingo 14:00 es 16:00 en NY.

        Si la ventana se evaluara en hora del usuario, una desconexión normal
        se reportaría como crítica y viceversa.
        """
        momento_utc = datetime(2026, 7, 26, 20, 0, tzinfo=timezone.utc)

        assert momento_utc.astimezone(ZONA_USUARIO).hour == 14
        assert momento_utc.astimezone(NUEVA_YORK).hour == 16
        assert en_ventana_domingo(
            momento_utc.astimezone(NUEVA_YORK), time(15, 0), time(17, 0)
        )


# ===========================================================================
# Utilidades
# ===========================================================================
class TestUtilidades:
    """Parseo de horas de configuración y momento actual."""

    def test_parsear_hora(self) -> None:
        """Las horas del YAML llegan como ``"HH:MM"``."""
        assert parsear_hora("15:00") == time(15, 0)
        assert parsear_hora("08:20") == time(8, 20)

    def test_parsear_hora_invalida(self) -> None:
        """Un formato incorrecto falla de forma explícita."""
        with pytest.raises(ValueError, match="Hora inválida"):
            parsear_hora("15h00")

    def test_ahora_utc_tiene_zona(self) -> None:
        """El momento actual siempre es consciente de zona."""
        assert ahora_utc().tzinfo is not None

    def test_ahora_mercado_usa_la_zona_correcta(self) -> None:
        """``ahora_mercado`` devuelve el instante en hora de Nueva York."""
        assert str(ahora_mercado(NUEVA_YORK).tzinfo) == "America/New_York"
