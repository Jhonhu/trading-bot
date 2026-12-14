"""Tests del enfriamiento tras stop en el simulador.

## Por qué existe la regla que se prueba aquí

Medido el 06/10/2026: en la racha de febrero de 2018 el filtro de régimen
bloqueó el 63% de las sesiones (SPY por debajo de su media de 50 en 51 de 81
días) y la racha se quedó **igual, en 63 operaciones**, solo estirada cinco días
más. Un portón por fecha no quita entradas, las desplaza: como el simulador no
apila posiciones, bloquear una señal no gasta la capacidad del símbolo y el
sistema entra el primer día que el portón se abre.

El enfriamiento ataca eso directamente, y no depende de que ninguna señal de
mercado acierte.

Las velas de estos tests son sintéticas y los niveles se pueden calcular a mano:
serie plana en 100, ATR de 3 sesiones = 1.0, así que la distancia del stop es
``max(1,5; min(2×1,0; 8)) = 2,0`` y el stop queda en 98,0.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd
import pytest

from src.backtest.replay import (
    MotivoSalida,
    ParametrosReplay,
    repetir_senales,
)


def _barras(filas: List[Dict[str, Any]]) -> pd.DataFrame:
    """Construye un marco de velas a partir de filas explícitas."""
    for fila in filas:
        fila.setdefault("volume", 1_000_000.0)
    return pd.DataFrame(filas)


def _serie_plana(velas: int, precio: float = 100.0) -> pd.DataFrame:
    """Serie plana con fechas hábiles consecutivas."""
    fechas = pd.bdate_range("2026-01-05", periods=velas)
    return _barras(
        [
            {
                "date": fecha.strftime("%Y-%m-%d"),
                "open": precio,
                "high": precio + 0.5,
                "low": precio - 0.5,
                "close": precio,
            }
            for fecha in fechas
        ]
    )


class AnalizadorFalso:
    """Analizador que devuelve una confluencia predefinida por índice de vela."""

    def __init__(self, por_indice: Dict[int, int]) -> None:
        """Inicializa el doble.

        Args:
            por_indice: Mapa ``{índice de la última vela: indicadores alcistas}``.
        """
        self.por_indice = por_indice

    def indicadores_alcistas(self, marco: pd.DataFrame) -> Optional[int]:
        """Devuelve la confluencia configurada para la última vela del marco."""
        return self.por_indice.get(len(marco) - 1)


def _barras_con_stop(velas: int = 20) -> pd.DataFrame:
    """Serie en la que una entrada en la vela 6 sale por stop en la vela 7.

    La señal nace en la 5, se entra en la apertura de la 6 a 100,0, el stop
    queda en 98,0, y la 7 baja a 97,0 para tocarlo.

    Args:
        velas: Longitud de la serie.

    Returns:
        El marco de velas.
    """
    barras = _serie_plana(velas)
    barras.loc[7, "low"] = 97.0
    barras.loc[7, "close"] = 97.5
    return barras


def _params(**extra: Any) -> ParametrosReplay:
    """Parámetros base de estos tests."""
    base: Dict[str, Any] = {
        "confluencia_minima": 3,
        "maximo_velas_en_posicion": 5,
        "periodo_atr": 3,
    }
    base.update(extra)
    return ParametrosReplay(**base)


class TestLaBaseSinEnfriamiento:
    """Lo que hace el simulador hoy, para que el cambio sea visible."""

    def test_la_entrada_sale_por_stop_en_la_vela_siete(self) -> None:
        """Fija el escenario: si esto cambia, los demas tests no prueban nada."""
        resultado = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(),
            analizador=AnalizadorFalso({5: 4}),
            params=_params(),
        )

        assert len(resultado.operaciones) == 1
        operacion = resultado.operaciones[0]
        assert operacion.motivo_salida is MotivoSalida.STOP
        assert operacion.precio_entrada == pytest.approx(100.0)
        assert operacion.stop == pytest.approx(98.0)

    def test_sin_enfriamiento_reentra_en_la_siguiente_senal(self) -> None:
        """Es el comportamiento que las mediciones publicadas ya registraron.

        Si este test fallara, el enfriamiento habria cambiado retroactivamente
        las cifras de referencia y ninguna comparacion con ellas valdria.
        """
        resultado = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(),
            analizador=AnalizadorFalso({5: 4, 8: 4}),
            params=_params(),
        )

        assert len(resultado.operaciones) == 2
        assert resultado.senales_omitidas_por_enfriamiento == 0


class TestElEnfriamientoBloquea:
    """La regla nueva: tras un stop, el símbolo queda fuera N sesiones."""

    def test_bloquea_la_reentrada_dentro_del_plazo(self) -> None:
        """El stop sale en la 7, así que con 3 sesiones la 8 está bloqueada."""
        resultado = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(),
            analizador=AnalizadorFalso({5: 4, 8: 4}),
            params=_params(enfriamiento_tras_stop=3),
        )

        assert len(resultado.operaciones) == 1
        assert resultado.senales_omitidas_por_enfriamiento == 1

    def test_permite_la_reentrada_cuando_el_plazo_vence(self) -> None:
        """Salida en la 7 más 3 sesiones: la 11 ya puede abrir.

        El límite exacto importa: un error de uno aquí bloquearía una sesión de
        más o de menos en cada stop, y con 1.009 perdedoras en el estudio eso
        son mil decisiones distintas.
        """
        bloqueada = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(),
            analizador=AnalizadorFalso({5: 4, 10: 4}),
            params=_params(enfriamiento_tras_stop=3),
        )
        permitida = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(),
            analizador=AnalizadorFalso({5: 4, 11: 4}),
            params=_params(enfriamiento_tras_stop=3),
        )

        assert len(bloqueada.operaciones) == 1
        assert bloqueada.senales_omitidas_por_enfriamiento == 1
        assert len(permitida.operaciones) == 2
        assert permitida.senales_omitidas_por_enfriamiento == 0

    def test_cuenta_desde_la_salida_y_no_desde_la_entrada(self) -> None:
        """EL CASO QUE DECIDE. La entrada fue en la 6 y la salida en la 7.

        Si el plazo se contara desde la entrada, con 3 sesiones quedaria libre
        en la 10 y la senal de la 10 abriria. Contado desde la salida, que es
        lo correcto -lo que se evita es reentrar recien golpeado-, la 10 sigue
        bloqueada. Una vela de diferencia, y es la que separa las dos reglas.
        """
        resultado = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(),
            analizador=AnalizadorFalso({5: 4, 10: 4}),
            params=_params(enfriamiento_tras_stop=3),
        )

        assert resultado.senales_omitidas_por_enfriamiento == 1, (
            "la senal de la vela 10 debe quedar bloqueada: contar desde la "
            "entrada la habria dejado pasar"
        )

    def test_un_plazo_mas_largo_bloquea_mas_senales(self) -> None:
        """Monotonía: alargar el enfriamiento no puede permitir más entradas."""
        senales = {5: 4, 8: 4, 10: 4, 12: 4, 14: 4}

        corto = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(25),
            analizador=AnalizadorFalso(senales),
            params=_params(enfriamiento_tras_stop=2),
        )
        largo = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(25),
            analizador=AnalizadorFalso(senales),
            params=_params(enfriamiento_tras_stop=10),
        )

        assert largo.senales_omitidas_por_enfriamiento > (
            corto.senales_omitidas_por_enfriamiento
        )
        assert len(largo.operaciones) <= len(corto.operaciones)


class TestQueNoEnfria:
    """Los casos en que la regla NO debe actuar."""

    def test_salir_por_target_no_enfria(self) -> None:
        """Salir por target es la hipótesis confirmándose.

        Bloquear después de acertar sería otra regla, con otra justificación, y
        mezclarla aquí haría imposible saber cuál de las dos produjo el
        resultado.
        """
        barras = _serie_plana(20)
        # Target con ratio 1.5 y distancia 2.0: 100 + 3.0 = 103.0.
        barras.loc[7, "high"] = 104.0
        barras.loc[7, "close"] = 103.5

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4, 8: 4}),
            params=_params(enfriamiento_tras_stop=5),
        )

        assert resultado.operaciones[0].motivo_salida is MotivoSalida.TARGET
        assert resultado.senales_omitidas_por_enfriamiento == 0
        assert len(resultado.operaciones) == 2

    def test_un_enfriamiento_de_cero_no_bloquea_nada(self) -> None:
        """Es el valor por omisión y el de los estudios publicados."""
        resultado = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(),
            analizador=AnalizadorFalso({5: 4, 8: 4}),
            params=_params(enfriamiento_tras_stop=0),
        )

        assert len(resultado.operaciones) == 2
        assert resultado.senales_omitidas_por_enfriamiento == 0


class TestLosContadoresNoSeMezclan:
    """Posición abierta y enfriamiento son dos causas con remedios distintos."""

    def test_una_senal_con_posicion_abierta_no_cuenta_como_enfriamiento(self) -> None:
        """La vela 6 tiene la posición abierta: eso no es enfriamiento.

        Sumar las dos causas en un contador esconderia cual de las dos esta
        actuando, y son arreglos distintos: una se resuelve con el tope de
        posiciones y la otra con el plazo.
        """
        resultado = repetir_senales(
            simbolo="TEST",
            barras=_barras_con_stop(),
            analizador=AnalizadorFalso({5: 4, 6: 4}),
            params=_params(enfriamiento_tras_stop=3),
        )

        assert resultado.senales_omitidas_por_posicion_abierta == 1
        assert resultado.senales_omitidas_por_enfriamiento == 0
