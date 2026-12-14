# -*- coding: utf-8 -*-
"""Pruebas de `src/backtest/reconciliacion_senales.py` (parte B).

Igual que en la parte A: un "0 diferencias" solo vale si el comparador es capaz
de ver una. Cada prueba fabrica una discrepancia concreta —un precio, una
ventana, una señal que falta o que sobra— y exige que salga con su causa. La
primera es la otra mitad: una señal fiel no da NINGUNA diferencia.

La confluencia viene de un analizador doble, porque lo que se prueba aquí es el
comparador y no los indicadores: el doble distingue la ventana del bot de la
historia completa por la primera vela del marco que recibe.
"""

from __future__ import annotations

import math
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Dict, Optional

import pandas as pd
import pytest

from src.analysis.panorama import calcular_niveles_mecanicos
from src.analysis.technical import calcular_atr
from src.backtest.reconciliacion_libro import SIN_EXPLICAR
from src.backtest.reconciliacion_senales import (
    MARCA_ESTUDIO,
    METODO_ANTERIOR,
    NO_VERIFICABLE,
    PENDIENTE,
    VENTANA,
    reconciliar_senales,
    unir_velas,
)
from src.backtest.replay import ParametrosReplay

SESIONES = [str(d.date()) for d in pd.bdate_range("2026-04-01", periods=150)]
INICIO_BOT = SESIONES[30]          # la ventana de 6 M que tenía el bot
SENAL = SESIONES[-3]               # vela de señal
REGISTRO = SESIONES[-2]            # día en que el bot la registró
DESDE = f"{SESIONES[-7]}T05:00:00+00:00"  # el corte: madrugada, antes de la sesión
MARGEN = 0.006
LIMITES = {
    "atr_period": 14,
    "atr_stop_multiple": 2.0,
    "min_stop_distance_pct": 0.015,
    "max_stop_distance_pct": 0.08,
    "min_risk_reward_ratio": 4.0,
}
PARAMS = ParametrosReplay(confluencia_minima=3, multiplo_atr_stop=2.0, ratio_riesgo_beneficio=4.0)


def _velas() -> pd.DataFrame:
    filas = []
    for i, fecha in enumerate(SESIONES):
        cierre = 100.0 + 5.0 * math.sin(i / 7.0) + 0.1 * i
        filas.append({
            "date": fecha,
            "open": cierre - 0.2,
            "high": cierre + 1.0 + 0.3 * math.cos(i),
            "low": cierre - 1.0 - 0.2 * math.sin(i),
            "close": cierre,
            "volume": 1_000_000.0,
        })
    return pd.DataFrame(filas)


VELAS = _velas()


class AnalizadorDoble:
    """Confluencia por fecha, distinta según la ventana que se le pase.

    Args:
        completa: ``{fecha: confluencia}`` con la historia completa.
        ventana: Lo mismo con la ventana del bot; ``None`` = igual que la completa.
    """

    def __init__(self, completa: Dict[str, int], ventana: Optional[Dict[str, int]] = None) -> None:
        self.completa = completa
        self.ventana = completa if ventana is None else ventana

    def analizar(self, simbolo: str, marco: pd.DataFrame) -> Any:
        fecha = str(marco["date"].iloc[-1])
        es_completa = str(marco["date"].iloc[0]) == SESIONES[0]
        tabla = self.completa if es_completa else self.ventana
        return SimpleNamespace(indicadores_alcistas=tabla.get(fecha, 0))


def senal_fiel(fecha: str = SENAL, registro: str = REGISTRO, **cambios: Any) -> Dict[str, Any]:
    """La operación que el bot registraría para esa vela, con su ventana."""
    marco = VELAS[(VELAS["date"] >= INICIO_BOT) & (VELAS["date"] <= fecha)]
    cierre = float(marco["close"].iloc[-1])
    atr = float(calcular_atr(marco, 14).iloc[-1])
    stop, target = calcular_niveles_mecanicos(
        precio_entrada=cierre, atr=atr, multiplo_atr=2.0, distancia_minima_pct=0.015,
        distancia_maxima_pct=0.08, ratio_riesgo_beneficio=4.0,
    )
    detalle = {
        "simbolo": "NVDA",
        "fecha_senal": fecha,
        "senal_utc": f"{registro}T14:00:00+00:00",
        "confluencia": 4,
        "precio_referencia": round(cierre, 4),
        "precio_limite": round(cierre * (1 + MARGEN), 4),
        "stop": round(stop, 4),
        "target": round(target, 4),
        "cantidad": 100,
        "estado": "pendiente_llenado",
        "inicio_ventana": INICIO_BOT,
        "atr": atr,
    }
    detalle.update(cambios)
    return detalle


def terminada(fecha_senal: str, fecha_cierre: str, estado: str = "cerrada") -> Dict[str, Any]:
    """Una operación anterior del mismo símbolo, ya resuelta."""
    return replace_dict(senal_fiel(), fecha_senal=fecha_senal, senal_utc=f"{fecha_senal}T20:00:00+00:00",
                        estado=estado, fecha_cierre=fecha_cierre)


def replace_dict(base: Dict[str, Any], **cambios: Any) -> Dict[str, Any]:
    nuevo = dict(base)
    nuevo.update(cambios)
    return nuevo


def correr(operaciones: list, analizador: Optional[AnalizadorDoble] = None,
           vigilados: Optional[frozenset] = frozenset({"NVDA"}), params: ParametrosReplay = PARAMS,
           **extra: Any):
    analizador = analizador or AnalizadorDoble({SENAL: 4})
    return reconciliar_senales(
        operaciones=operaciones,
        velas={"NVDA": VELAS},
        analizador_para=lambda simbolo: analizador,
        limites=LIMITES,
        params_gemelo=params,
        margen_entrada=MARGEN,
        vigilados=vigilados,
        inicio_aproximado={"NVDA": SESIONES[35]},
        desde_utc=DESDE,
        **extra,
    )


def campos(resultado: Any, causa: Optional[str] = None) -> list:
    return [d.campo for d in resultado.diferencias if causa is None or d.causa == causa]


class TestUnaSenalFiel:
    def test_no_da_ninguna_diferencia(self) -> None:
        resultado = correr([senal_fiel()])

        assert resultado.diferencias == []
        assert resultado.comparadas == 1
        assert resultado.sin_explicar == 0

    def test_revisa_cada_vela_desde_el_corte_hasta_la_penultima_cerrada(self) -> None:
        """La última cerrada no: el bot la evalúa en la sesión siguiente, que aún no cerró."""
        resultado = correr([senal_fiel()])

        assert resultado.velas_revisadas == {"NVDA": SESIONES[-8:-1]}


class TestCamposDeLaSenal:
    def test_detecta_una_referencia_que_no_es_el_cierre(self) -> None:
        detalle = senal_fiel()
        detalle["precio_referencia"] += 0.01

        assert campos(correr([detalle]), SIN_EXPLICAR) == ["precio_referencia"]

    def test_detecta_un_limite_que_no_sale_del_cierre(self) -> None:
        detalle = senal_fiel()
        detalle["precio_limite"] += 0.01

        assert campos(correr([detalle]), SIN_EXPLICAR) == ["precio_limite"]

    def test_detecta_una_fecha_de_senal_que_no_es_la_ultima_cerrada(self) -> None:
        """Registrada el día de REGISTRO, la vela tiene que ser la sesión anterior."""
        detalle = senal_fiel(registro=SESIONES[-1])

        assert "fecha_senal" in campos(correr([detalle]), SIN_EXPLICAR)

    def test_el_stop_se_compara_a_una_milesima(self) -> None:
        dentro, fuera = senal_fiel(), senal_fiel()
        dentro["stop"] += 0.0009
        fuera["stop"] += 0.0011

        assert campos(correr([dentro])) == []
        assert campos(correr([fuera]), SIN_EXPLICAR) == ["stop"]

    def test_detecta_un_target_movido(self) -> None:
        detalle = senal_fiel()
        detalle["target"] -= 0.002

        assert campos(correr([detalle]), SIN_EXPLICAR) == ["target"]

    def test_una_ventana_registrada_distinta_mueve_el_atr(self) -> None:
        """La ventana se reconstruye desde la fecha registrada, no se supone."""
        detalle = senal_fiel()
        detalle["inicio_ventana"] = SESIONES[10]

        assert "atr" in campos(correr([detalle]), SIN_EXPLICAR)

    def test_un_atr_registrado_distinto_del_recalculado(self) -> None:
        detalle = senal_fiel()
        detalle["atr"] *= 1.01

        assert "atr" in campos(correr([detalle]), SIN_EXPLICAR)

    def test_confluencia_distinta_sale_con_las_dos_ventanas(self) -> None:
        analizador = AnalizadorDoble(completa={SENAL: 5}, ventana={SENAL: 3})

        resultado = correr([senal_fiel(confluencia=4)], analizador)

        diferencia = next(d for d in resultado.diferencias if d.campo == "confluencia")
        assert diferencia.causa == SIN_EXPLICAR
        assert "6 M: 3" in diferencia.detalle and "completa: 5" in diferencia.detalle

    def test_sin_inicio_de_ventana_los_niveles_no_tienen_veredicto(self) -> None:
        """Las nacidas antes del despliegue: se avisa, no se inventa un fallo."""
        detalle = senal_fiel()
        del detalle["inicio_ventana"], detalle["atr"]

        resultado = correr([detalle])

        assert campos(resultado, NO_VERIFICABLE) == ["niveles"]
        assert resultado.sin_explicar == 0

    def test_marca_lo_que_se_aparta_del_estudio_mas_de_medio_punto(self) -> None:
        resultado = correr([senal_fiel()], params=replace(PARAMS, multiplo_atr_stop=2.3))

        assert set(campos(resultado, MARCA_ESTUDIO)) == {"stop", "target"}
        assert resultado.sin_explicar == 0

    def test_una_vela_de_senal_que_aun_no_cerro_queda_pendiente(self) -> None:
        cortas = VELAS.iloc[:-3]
        resultado = reconciliar_senales(
            operaciones=[senal_fiel()], velas={"NVDA": cortas},
            analizador_para=lambda s: AnalizadorDoble({SENAL: 4}), limites=LIMITES,
            params_gemelo=PARAMS, margen_entrada=MARGEN, vigilados=None, desde_utc=DESDE,
        )

        assert campos(resultado, PENDIENTE) == ["fecha_senal"]
        assert resultado.sin_explicar == 0


class TestSenalesPerdidas:
    def test_una_senal_del_gemelo_que_el_libro_no_tiene_sale_sin_explicar(self) -> None:
        resultado = correr([])

        assert [(d.campo, d.fecha_senal, d.causa) for d in resultado.diferencias] == [
            ("señal", SENAL, SIN_EXPLICAR)
        ]

    def test_si_la_ventana_del_bot_no_califica_la_causa_es_la_ventana(self) -> None:
        analizador = AnalizadorDoble(completa={SENAL: 3}, ventana={SENAL: 2})

        assert campos(correr([], analizador), VENTANA) == ["señal"]

    def test_no_es_perdida_si_el_simbolo_estaba_ocupado(self) -> None:
        abierta = terminada(SESIONES[-10], fecha_cierre=SENAL)

        assert correr([abierta]).diferencias == []

    def test_una_viva_tambien_ocupa(self) -> None:
        viva = replace_dict(terminada(SESIONES[-10], fecha_cierre=None), estado="abierta")

        assert correr([viva]).diferencias == []

    def test_si_es_perdida_en_la_vela_siguiente_a_la_salida(self) -> None:
        cerrada = terminada(SESIONES[-10], fecha_cierre=SESIONES[-4])

        assert campos(correr([cerrada]), SIN_EXPLICAR) == ["señal"]

    def test_una_no_llenada_no_ocupa_la_vela_de_su_entrada(self) -> None:
        """Señal en -4, entrada en SENAL que no llena: SENAL puede dar señal."""
        no_llenada = senal_fiel(fecha=SESIONES[-4], registro=SENAL,
                                estado="no_llenada", fecha_cierre=SENAL)
        analizador = AnalizadorDoble({SESIONES[-4]: 4, SENAL: 4})

        resultado = correr([no_llenada], analizador)

        assert [(d.campo, d.fecha_senal) for d in resultado.diferencias] == [("señal", SENAL)]

    def test_la_ultima_vela_cerrada_no_se_busca(self) -> None:
        assert correr([], AnalizadorDoble({SESIONES[-1]: 4})).diferencias == []

    def test_si_el_bot_corrio_el_dia_siguiente_la_ultima_cerrada_si_se_busca(self) -> None:
        """La caché se guarda en sesión: la vela de ese día nunca aparece cerrada."""
        resultado = reconciliar_senales(
            operaciones=[], velas={"NVDA": VELAS},
            analizador_para=lambda s: AnalizadorDoble({SESIONES[-1]: 4}), limites=LIMITES,
            params_gemelo=PARAMS, margen_entrada=MARGEN, vigilados={"NVDA"},
            evaluadas_hasta={"NVDA": "2099-01-01"}, desde_utc=DESDE,
        )

        assert [(d.campo, d.fecha_senal) for d in resultado.diferencias] == [("señal", SESIONES[-1])]

    def test_no_se_busca_una_vela_que_el_bot_aun_no_evaluo(self) -> None:
        resultado = reconciliar_senales(
            operaciones=[], velas={"NVDA": VELAS},
            analizador_para=lambda s: AnalizadorDoble({SENAL: 4}), limites=LIMITES,
            params_gemelo=PARAMS, margen_entrada=MARGEN, vigilados={"NVDA"},
            evaluadas_hasta={"NVDA": SENAL}, desde_utc=DESDE,
        )

        assert resultado.diferencias == []
        assert resultado.velas_revisadas["NVDA"][-1] == SESIONES[-4]

    def test_una_vela_anterior_al_corte_no_se_busca(self) -> None:
        assert correr([], AnalizadorDoble({SESIONES[-9]: 4})).diferencias == []

    def test_registrada_con_el_metodo_anterior_se_explica(self) -> None:
        vieja = senal_fiel(senal_utc=f"{SESIONES[-8]}T14:00:00+00:00")

        assert campos(correr([vieja]), METODO_ANTERIOR) == ["señal"]

    def test_sin_vigilados_no_se_buscan(self) -> None:
        """Así corre la variante: su gemelo necesita además régimen y enfriamiento."""
        assert correr([], vigilados=None).diferencias == []


class TestSenalesSobrantes:
    def test_una_senal_en_la_vela_de_la_salida_sobra(self) -> None:
        """La regla de liberación del 27/10/2026, vista desde el comparador."""
        anterior = terminada(SESIONES[-10], fecha_cierre=SENAL)

        resultado = correr([anterior, senal_fiel()])

        diferencia = next(d for d in resultado.diferencias if d.campo == "señal")
        assert diferencia.causa == SIN_EXPLICAR
        assert "ocupado" in str(diferencia.gemelo)

    def test_si_el_estudio_no_califica_pero_la_ventana_si_es_la_ventana(self) -> None:
        analizador = AnalizadorDoble(completa={SENAL: 2}, ventana={SENAL: 4})

        assert campos(correr([senal_fiel()], analizador), VENTANA) == ["señal"]

    def test_si_ninguna_ventana_califica_sobra_sin_explicar(self) -> None:
        analizador = AnalizadorDoble(completa={SENAL: 2}, ventana={SENAL: 2})

        assert "señal" in campos(correr([senal_fiel()], analizador), SIN_EXPLICAR)


ALCISTA = {fecha: True for fecha in SESIONES}


def stop_en(fecha_cierre: str, motivo: str = "stop") -> Dict[str, Any]:
    """Una operación anterior de NVDA que salió por ``motivo`` en esa vela."""
    return replace_dict(terminada(SESIONES[-40], fecha_cierre=fecha_cierre), motivo_cierre=motivo)


class TestElGemeloDeLaVariante:
    """Régimen (SPY sobre su media de 50) y enfriamiento de 16 tras stop.

    El gemelo es el del estudio: el régimen de la vela de SEÑAL, y el
    enfriamiento de ``repetir_senales``, que bloquea hasta ``indice_salida + 1
    + 16``: la vela de señal puede ser la X+17.
    """

    def test_con_regimen_alcista_una_senal_que_falta_sale(self) -> None:
        resultado = correr([], regimen=ALCISTA, enfriamiento=16)

        assert campos(resultado, SIN_EXPLICAR) == ["señal"]

    def test_con_regimen_bajista_no_hay_senal_perdida(self) -> None:
        bajista = dict(ALCISTA, **{SENAL: False})

        assert correr([], regimen=bajista, enfriamiento=16).diferencias == []

    def test_sin_regimen_conocido_tampoco(self) -> None:
        """Ausente no es alcista: el estudio deja fuera las fechas sin media."""
        sin_dato = {f: v for f, v in ALCISTA.items() if f != SENAL}

        assert correr([], regimen=sin_dato, enfriamiento=16).diferencias == []

    def test_a_16_sesiones_del_stop_todavia_enfria(self) -> None:
        # SENAL es SESIONES[-3]; el stop en SESIONES[-19] deja 16 sesiones.
        assert correr([stop_en(SESIONES[-19])], regimen=ALCISTA, enfriamiento=16).diferencias == []

    def test_a_17_sesiones_del_stop_ya_falta(self) -> None:
        resultado = correr([stop_en(SESIONES[-20])], regimen=ALCISTA, enfriamiento=16)

        assert campos(resultado, SIN_EXPLICAR) == ["señal"]

    def test_salir_por_target_no_enfria(self) -> None:
        resultado = correr([stop_en(SESIONES[-10], motivo="target")], regimen=ALCISTA,
                           enfriamiento=16)

        assert campos(resultado, SIN_EXPLICAR) == ["señal"]

    def test_una_senal_registrada_con_regimen_bajista_sobra(self) -> None:
        bajista = dict(ALCISTA, **{SENAL: False})

        resultado = correr([senal_fiel()], regimen=bajista, enfriamiento=16)

        diferencia = next(d for d in resultado.diferencias if d.campo == "señal")
        assert diferencia.causa == SIN_EXPLICAR and "régimen" in str(diferencia.gemelo)

    def test_una_senal_registrada_sin_regimen_conocido_dice_desconocido_no_bajista(self) -> None:
        """"No sé el régimen" y "el régimen es bajista" se arreglan distinto (M-35)."""
        sin_dato = {f: v for f, v in ALCISTA.items() if f != SENAL}

        resultado = correr([senal_fiel()], regimen=sin_dato, enfriamiento=16)

        diferencia = next(d for d in resultado.diferencias if d.campo == "señal")
        assert "desconocido" in str(diferencia.gemelo) and "bajista" not in str(diferencia.gemelo)

    def test_una_senal_registrada_enfriando_sobra(self) -> None:
        resultado = correr([stop_en(SESIONES[-19]), senal_fiel()], regimen=ALCISTA, enfriamiento=16)

        diferencia = next(d for d in resultado.diferencias if d.campo == "señal")
        assert diferencia.causa == SIN_EXPLICAR and "enfriando" in str(diferencia.gemelo)

    def test_sin_regimen_ni_enfriamiento_es_el_gemelo_del_base(self) -> None:
        """Los parámetros nuevos no cambian nada si no se pasan."""
        assert campos(correr([stop_en(SESIONES[-19])])) == ["señal"]


class TestUnirVelas:
    def test_en_una_fecha_repetida_gana_la_fuente_mas_nueva(self) -> None:
        """IB revisa el volumen de los últimos días; el OHLC no cambia."""
        vieja = VELAS.iloc[:100].copy()
        nueva = VELAS.iloc[90:].copy()
        nueva.loc[nueva["date"] == SESIONES[95], "volume"] = 7.0

        unidas, avisos = unir_velas([vieja, nueva])

        assert len(unidas) == len(SESIONES)
        assert float(unidas.loc[unidas["date"] == SESIONES[95], "volume"].iloc[0]) == 7.0
        assert avisos == []

    def test_avisa_si_el_ohlc_de_una_fecha_repetida_no_coincide(self) -> None:
        vieja = VELAS.iloc[:100].copy()
        nueva = VELAS.iloc[90:].copy()
        nueva.loc[nueva["date"] == SESIONES[95], "close"] += 0.01

        _, avisos = unir_velas([vieja, nueva])

        assert any(SESIONES[95] in aviso for aviso in avisos)

    def test_avisa_si_una_fuente_no_solapa_con_lo_anterior(self) -> None:
        """Sin solape no se sabe si falta una sesión entre las dos."""
        _, avisos = unir_velas([VELAS.iloc[:100], VELAS.iloc[101:]])

        assert any("hueco" in aviso for aviso in avisos)

    def test_acepta_fechas_como_timestamp(self) -> None:
        """La caché del bot guarda fechas de IB, no cadenas."""
        con_timestamp = VELAS.assign(date=pd.to_datetime(VELAS["date"]))

        unidas, _ = unir_velas([con_timestamp])

        assert list(unidas["date"]) == SESIONES
