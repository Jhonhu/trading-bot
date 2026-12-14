# -*- coding: utf-8 -*-
"""Pruebas de que el estudio dimensiona como produccion: el presupuesto es techo.

Hasta el 13/10/2026 `replay.py` calculaba los niveles sobre el precio REALMENTE
pagado y dimensionaba con esa misma distancia, asi que su riesgo por operacion
era exactamente el presupuesto, siempre. Produccion dejo de hacer eso el
12/10/2026: fija el stop desde la referencia, entra con una orden limite que
puede llenar mas arriba, y dimensiona desde el PEOR llenado posible.

La consecuencia de la divergencia era sistematica y en una sola direccion: todas
las cifras en dolares del estudio salian de posiciones MAYORES que las que el bot
toma. El defecto recurrente del proyecto —algo que mide separandose de algo que
gobierna—, esta vez introducido por el propio arreglo del dia anterior.

Lo que NO arregla este cambio, y hay que seguir diciendo: el estudio entra
SIEMPRE a la apertura siguiente, y produccion puede no llenar. El libro sombra
mide ese no-llenado (36,4% de referencia). Aqui se alinea la regla de TAMANO, no
el modelo de llenado.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Dict

import pandas as pd
import pytest
import yaml

from src.backtest.estudio import MARGEN_ENTRADA, parametros_de_produccion
from src.backtest.replay import ParametrosReplay, calcular_niveles, repetir_senales
from src.backtest.walkforward import VentanaAnalizador

RUTA_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


@pytest.fixture(scope="module")
def broker() -> Dict[str, Any]:
    """La seccion de IB de ``config.yaml``, que es lo que gobierna."""
    return yaml.safe_load(io.open(RUTA_CONFIG, encoding="utf-8").read())[
        "interactive_brokers"
    ]


def test_el_margen_del_estudio_sale_de_la_clave_que_gobierna(
    broker: Dict[str, Any]
) -> None:
    """LA ATADURA. Copiar el numero dejaria estudio y produccion divergiendo.

    Es la misma clave que lee el ejecutor real al poner la limite y la que el
    gestor de riesgo usa para dimensionar. Si alguien la cambia en produccion y
    no aqui, el estudio volveria a medir posiciones que el bot no toma — y nada
    avisaria, porque las cifras seguirian saliendo.
    """
    assert MARGEN_ENTRADA == float(broker["entry_limit_slippage_delayed_pct"])


def _barras(precios: list, filas: int = 80) -> pd.DataFrame:
    """Velas sinteticas planas con una subida al final.

    Args:
        precios: Cierres de las ultimas velas, tras el tramo plano.
        filas: Velas del tramo plano de calentamiento.

    Returns:
        Marco con ``date``, ``open``, ``high``, ``low`` y ``close``.
    """
    base = [100.0] * filas + list(precios)
    fechas = pd.date_range("2020-01-01", periods=len(base), freq="B")
    return pd.DataFrame(
        {
            "date": [f.strftime("%Y-%m-%d") for f in fechas],
            "open": base,
            "high": [p * 1.01 for p in base],
            "low": [p * 0.99 for p in base],
            "close": base,
        }
    )


class TestElPresupuestoEsUnTechoEnElEstudio:
    """La propiedad que se compra, medida sobre operaciones simuladas."""

    def test_el_riesgo_nunca_supera_el_presupuesto(self) -> None:
        """LA PROPIEDAD, en el borde donde se puede romper.

        El escenario DIFERIDO modela un llenado exactamente en el precio limite
        (0,006 = el margen), asi que el riesgo IGUALA al presupuesto y no hay
        holgura que absorba un error. Dimensionar sin el margen lo pasa por
        encima de inmediato.

        La primera version de esta prueba pasaba con el dimensionado roto,
        porque el codigo topaba el llenado al limite y la propiedad se cumplia
        por construccion. Se vio al mutar, no al escribirla.
        """
        params = parametros_de_produccion(deslizamiento=0.006)
        barras = _barras([101.0, 103.0, 106.0, 110.0, 115.0, 120.0, 125.0])
        confluencias = {i: 5 for i in range(len(barras))}

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )

        presupuesto = params.patrimonio_inicial * params.riesgo_por_operacion
        assert resultado.operaciones, "la prueba no vale sin operaciones"

        for operacion in resultado.operaciones:
            riesgo = (operacion.precio_entrada - operacion.stop) * operacion.acciones
            assert riesgo <= presupuesto + 1e-6, (
                f"{operacion.simbolo} {operacion.fecha_entrada}: "
                f"riesgo {riesgo:.2f} sobre presupuesto {presupuesto:.2f}"
            )

    def test_llenar_mejor_que_el_limite_deja_el_riesgo_por_debajo(self) -> None:
        """LA DISCRIMINACION. El escenario limpio arriesga MENOS, no igual.

        Es la mitad que una prueba de solo-techo no cubre: si el dimensionado
        volviera a salir de la distancia pagada, el riesgo seria el presupuesto
        tambien aqui, y el techo no se distinguiria de una igualdad.
        """
        barras = _barras([101.0, 103.0, 106.0, 110.0, 115.0, 120.0, 125.0])
        confluencias = {i: 5 for i in range(len(barras))}

        def riesgo_medio(deslizamiento: float) -> float:
            """Riesgo real promedio por operacion en un escenario."""
            params = parametros_de_produccion(deslizamiento=deslizamiento)
            resultado = repetir_senales(
                simbolo="TEST",
                barras=barras,
                analizador=VentanaAnalizador(confluencias, desplazamiento=0),
                params=params,
                desde_indice=60,
            )
            riesgos = [
                (o.precio_entrada - o.stop) * o.acciones for o in resultado.operaciones
            ]
            return sum(riesgos) / len(riesgos)

        presupuesto = 1_000_000.0 * 0.005

        assert riesgo_medio(0.0005) < riesgo_medio(0.006)
        assert riesgo_medio(0.0005) < presupuesto * 0.99

    def test_el_tamano_es_menor_que_con_la_regla_vieja(self) -> None:
        """El recorte existe y va en la direccion medida.

        La regla vieja dimensionaba con ``pagado - stop(pagado)``. Esta prueba
        reconstruye ese numero y exige que el nuevo sea menor, con el recorte
        mordiendo mas donde el stop es estrecho — igual que en produccion, donde
        va del 7% al 40%.
        """
        params = parametros_de_produccion(deslizamiento=0.006)
        presupuesto = params.patrimonio_inicial * params.riesgo_por_operacion
        referencia = 100.0

        # Stop en su minimo (1,5%): el ATR pedia menos y la banda lo recorta.
        atr_estrecho = 0.1
        stop_nuevo, _ = calcular_niveles(referencia, atr_estrecho, params)
        riesgo_nuevo = referencia * (1 + MARGEN_ENTRADA) - stop_nuevo

        pagado = referencia * (1 + params.deslizamiento_pct)
        stop_viejo, _ = calcular_niveles(pagado, atr_estrecho, params)
        riesgo_viejo = pagado - stop_viejo

        acciones_nuevas = int(presupuesto / riesgo_nuevo)
        acciones_viejas = int(presupuesto / riesgo_viejo)

        assert acciones_nuevas < acciones_viejas
        recorte = 1.0 - acciones_nuevas / acciones_viejas
        assert recorte > 0.25, f"con stop minimo el recorte deberia rondar el 28%: {recorte:.1%}"

    def test_por_encima_del_margen_el_techo_DEJA_de_valer(self) -> None:
        """LA PRECONDICION, fijada para que nadie la lea de mas.

        El techo solo se sostiene mientras el llenado no supere al limite. Con un
        deslizamiento por encima del margen el riesgo SI pasa del presupuesto, y
        eso no es un defecto del dimensionado: es que en produccion esa orden no
        habria llenado. Esas filas miden una poblacion de operaciones que el bot
        no habria tenido.

        Se afirma a proposito en esa direccion. La tentacion era topar el llenado
        al limite para que la propiedad valiera siempre, y eso habria hecho dos
        danos: la prueba del techo se vuelve tautologica, y
        `medir_sensibilidad_deslizamiento.py` —que busca por biseccion el
        deslizamiento de equilibrio, por encima de 0,006— deja de poder moverse.
        """
        params = ParametrosReplay(
            confluencia_minima=3,
            riesgo_por_operacion=0.005,
            patrimonio_inicial=1_000_000.0,
            maximo_velas_en_posicion=100_000,
            deslizamiento_pct=0.05,   # ocho veces el margen
            margen_entrada_pct=0.006,
        )
        barras = _barras([101.0, 103.0, 106.0, 110.0, 115.0, 120.0, 125.0])
        confluencias = {i: 5 for i in range(len(barras))}

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )

        presupuesto = params.patrimonio_inicial * params.riesgo_por_operacion
        assert resultado.operaciones

        excesos = [
            (o.precio_entrada - o.stop) * o.acciones
            for o in resultado.operaciones
            if (o.precio_entrada - o.stop) * o.acciones > presupuesto
        ]
        assert excesos, (
            "con el llenado por encima del limite el riesgo TIENE que pasarse; "
            "si no se pasa, alguien volvio a topar el llenado"
        )
