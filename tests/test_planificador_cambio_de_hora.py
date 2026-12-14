# -*- coding: utf-8 -*-
"""El planificador ante el cambio de hora de Nueva York.

Encontrado el 27/10/2026, revisando el cambio del 01/11: `Tarea.debe_ejecutarse`
medía el intervalo restando dos instantes en hora de mercado. Python resta dos
``datetime`` con la MISMA ``ZoneInfo`` como horas de reloj, ignorando el cambio
de desfase —y ``ZoneInfo("America/New_York")`` es siempre el mismo objeto,
porque se cachea—. En la hora repetida de otoño, un minuto real daba −59
minutos, y la tarea periódica de seguridad se quedaba parada una hora. En
primavera, al revés: la hora que falta adelantaba una hora las tareas largas.

Los instantes se construyen en UTC y se pasan a Nueva York como lo hace
``ahora_mercado``, que es lo que pone ``fold`` bien en la hora repetida.
"""

from __future__ import annotations

from datetime import datetime, time, timezone

from zoneinfo import ZoneInfo

from src.main import Tarea

NY = ZoneInfo("America/New_York")
APERTURA, CIERRE = time(9, 30), time(16, 0)


def en_ny(*utc: int) -> datetime:
    """Un instante dado en UTC, expresado en hora de Nueva York."""
    return datetime(*utc, tzinfo=timezone.utc).astimezone(NY)


def _nada() -> None:
    return None


class TestLaHoraRepetidaDeOtono:
    """Domingo 01/11/2026: a las 02:00 EDT el reloj vuelve a las 01:00 EST."""

    def test_la_tarea_de_cada_minuto_sigue_corriendo_al_atrasar_el_reloj(self) -> None:
        tarea = Tarea("seguridad", _nada, cada_minutos=1)
        tarea.marcar_ejecutada(en_ny(2026, 11, 1, 5, 59))  # 01:59 EDT

        un_minuto_despues = en_ny(2026, 11, 1, 6, 0)  # 01:00 EST
        assert un_minuto_despues.hour == 1 and un_minuto_despues.fold == 1

        assert tarea.debe_ejecutarse(un_minuto_despues, APERTURA, CIERRE)

    def test_una_tarea_larga_corre_cuando_se_cumple_su_intervalo_real(self) -> None:
        tarea = Tarea("noticias", _nada, cada_minutos=240, dias_semana=[5, 6])
        tarea.marcar_ejecutada(en_ny(2026, 11, 1, 5, 0))  # 01:00 EDT

        assert not tarea.debe_ejecutarse(en_ny(2026, 11, 1, 8, 30), APERTURA, CIERRE)  # 3,5 h
        assert tarea.debe_ejecutarse(en_ny(2026, 11, 1, 9, 0), APERTURA, CIERRE)  # 4 h reales


class TestLaHoraQueFaltaEnPrimavera:
    """Domingo 14/03/2027: a las 02:00 EST el reloj salta a las 03:00 EDT."""

    def test_una_tarea_larga_no_se_adelanta_una_hora(self) -> None:
        tarea = Tarea("noticias", _nada, cada_minutos=240, dias_semana=[5, 6])
        tarea.marcar_ejecutada(en_ny(2027, 3, 14, 5, 30))  # 00:30 EST

        tres_horas_reales = en_ny(2027, 3, 14, 8, 30)  # 04:30 EDT: cuatro de reloj
        assert not tarea.debe_ejecutarse(tres_horas_reales, APERTURA, CIERRE)
        assert tarea.debe_ejecutarse(en_ny(2027, 3, 14, 9, 30), APERTURA, CIERRE)


class TestLasHorasFijasSiguenEnHoraDeNuevaYork:
    """La otra mitad: una hora fija se mueve en UTC con el cambio, como debe."""

    def test_el_premarket_del_lunes_02_11_corre_a_las_08_20_de_nueva_york(self) -> None:
        tarea = Tarea("pre-market del lunes", _nada, hora=time(8, 20), dias_semana=[0])

        assert tarea.debe_ejecutarse(en_ny(2026, 11, 2, 13, 20), APERTURA, CIERRE)  # 08:20 EST
        assert not tarea.debe_ejecutarse(en_ny(2026, 11, 2, 12, 20), APERTURA, CIERRE)  # 07:20 EST

    def test_el_preanalisis_del_viernes_30_10_sigue_en_horario_de_verano(self) -> None:
        tarea = Tarea("pre-análisis del viernes", _nada, hora=time(15, 0), dias_semana=[4])

        assert tarea.debe_ejecutarse(en_ny(2026, 10, 30, 19, 0), APERTURA, CIERRE)  # 15:00 EDT
        assert not tarea.debe_ejecutarse(en_ny(2026, 10, 30, 20, 0), APERTURA, CIERRE)

    def test_el_monitoreo_solo_con_mercado_abierto_usa_la_apertura_de_nueva_york(self) -> None:
        tarea = Tarea("monitoreo", _nada, cada_minutos=30, solo_mercado_abierto=True)

        assert not tarea.debe_ejecutarse(en_ny(2026, 11, 2, 13, 35), APERTURA, CIERRE)  # 08:35 EST
        assert tarea.debe_ejecutarse(en_ny(2026, 11, 2, 14, 35), APERTURA, CIERRE)  # 09:35 EST
