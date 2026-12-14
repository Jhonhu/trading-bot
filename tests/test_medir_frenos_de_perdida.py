# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_frenos_de_perdida.py` que no necesitan datos.

**Por qué importan:** el script reconstruye a mano una curva de equidad diaria a
precio de mercado y con interés compuesto, y aplica los tres frenos de
produccion con su semántica exacta. Es contabilidad escrita a mano, y un error
aquí no produce un error: produce un hallazgo — "el freno salta" o "no salta" —
sobre si el bot se pausa en el fondo de una caída normal.
"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from src.backtest.replay import MotivoSalida, Operacion

RAIZ = Path(__file__).resolve().parent.parent
RUTA = RAIZ / "scripts" / "medir_frenos_de_perdida.py"


def _cargar() -> Any:
    """Importa el script por ruta: ``scripts/`` no es un paquete.

    Se registra en ``sys.modules`` ANTES de ejecutarlo porque el script define
    un ``@dataclass``, y ``dataclasses`` busca el módulo de la clase ahí. Sin el
    registro revienta con ``'NoneType' object has no attribute '__dict__'``.
    """
    especificacion = importlib.util.spec_from_file_location("frenos", RUTA)
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules["frenos"] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


def _op(
    entrada: str,
    salida: str,
    precio_entrada: float,
    precio_salida: float,
    acciones: int = 10,
    simbolo: str = "AAA",
) -> Operacion:
    """Una operación cerrada mínima, sin comisiones."""
    return Operacion(
        simbolo=simbolo,
        fecha_entrada=entrada,
        precio_entrada=precio_entrada,
        stop=precio_entrada * 0.9,
        target=precio_entrada * 1.4,
        fecha_salida=salida,
        precio_salida=precio_salida,
        motivo_salida=(
            MotivoSalida.TARGET if precio_salida > precio_entrada else MotivoSalida.STOP
        ),
        acciones=acciones,
        confluencia=3,
        comisiones=0.0,
        pnl=(precio_salida - precio_entrada) * acciones,
    )


class TestLaCurvaEsAPrecioDeMercado:
    """Lo que la caída del estudio no ve: las pérdidas todavía abiertas."""

    def test_una_posicion_abierta_que_pierde_ya_es_drawdown(self) -> None:
        """LA RAZÓN DE ESTE SCRIPT. El freno de produccion usa NetLiquidation.

        Una operación que entra en 100, baja a 95 y sale en 110 nunca aparece
        como pérdida en una curva de P&L realizado. A precio de mercado, el día
        que cierra en 95 la cuenta está un 5% bajo su pico — y ahí es donde el
        freno real habría mirado.
        """
        modulo = _cargar()
        cierres = {
            "AAA": {"2020-01-02": 100.0, "2020-01-03": 95.0, "2020-01-06": 110.0}
        }

        curva = modulo.curva_diaria(
            [_op("2020-01-02", "2020-01-06", 100.0, 110.0)], cierres, 1000.0
        )

        assert [round(d.equidad, 6) for d in curva] == [1000.0, 950.0, 1100.0]
        assert curva[1].drawdown == pytest.approx(0.05)
        assert curva[1].abiertas == 1
        assert curva[2].abiertas == 0

    def test_lo_realizado_entra_el_dia_de_la_salida(self) -> None:
        """Ni antes, ni dos veces: lo abierto pasa a realizado al salir."""
        modulo = _cargar()
        cierres = {
            "AAA": {"2020-01-02": 100.0, "2020-01-03": 105.0, "2020-01-06": 110.0}
        }

        curva = modulo.curva_diaria(
            [_op("2020-01-02", "2020-01-06", 100.0, 110.0)], cierres, 1000.0
        )

        assert curva[1].realizado_dia == 0.0
        assert curva[2].realizado_dia == pytest.approx(100.0)
        assert curva[2].no_realizado == 0.0


class TestElInteresCompuesto:
    """Produccion arriesga el 0,5% del patrimonio ACTUAL, no del inicial."""

    def test_una_operacion_tras_doblar_la_cuenta_pesa_el_doble(self) -> None:
        """Sin esto, las caídas del final de la serie salen pequeñas en porcentaje.

        La primera operación dobla la cuenta (1000 -> 2000). La segunda, idéntica
        en ``acciones``, tiene que pesar el doble, porque produccion la habría
        dimensionado sobre 2000.
        """
        modulo = _cargar()
        cierres = {
            "AAA": {
                "2020-01-02": 100.0,
                "2020-01-03": 200.0,
                "2020-01-06": 200.0,
                "2020-01-07": 210.0,
            }
        }
        primera = _op("2020-01-02", "2020-01-03", 100.0, 200.0)  # +1000
        segunda = _op("2020-01-06", "2020-01-07", 200.0, 210.0)  # +100 sin escalar

        curva = modulo.curva_diaria([primera, segunda], cierres, 1000.0)

        assert curva[1].equidad == pytest.approx(2000.0)
        assert curva[-1].equidad == pytest.approx(2000.0 + 200.0), (
            "la segunda operación debe escalar x2: dimensionada con la equidad "
            "del cierre anterior a entrar"
        )


class TestLosFrenosConLaSemanticaDeProduccion:
    """Réplica de `RiskManager.evaluar_limites`, no una versión propia."""

    def test_el_diario_suma_TODO_lo_abierto_no_el_movimiento_del_dia(self) -> None:
        """LA SEMÁNTICA QUE SORPRENDE, y es deliberada en produccion.

        Una posición que pierde un 6% acumulado salta el freno "diario" aunque
        HOY no se haya realizado nada. Si el script midiera el movimiento del
        día, nunca vería este caso, y es justo el que puede pausar el bot.
        """
        modulo = _cargar()
        cierres = {
            "AAA": {
                "2020-01-02": 100.0,
                "2020-01-03": 97.0,
                "2020-01-06": 94.0,
                "2020-01-07": 120.0,
            }
        }

        curva = modulo.curva_diaria(
            [_op("2020-01-02", "2020-01-07", 100.0, 120.0)], cierres, 1000.0
        )
        diario = [d.fecha for d in modulo.tocados(curva)["diario"]]

        assert "2020-01-06" in diario, "−60 abierto sobre 940 es un 6,4%: tiene que saltar"
        assert "2020-01-03" not in diario, "−30 sobre 970 es un 3,1%: no"
        assert modulo.tocados(curva)["drawdown"] == [], "un 6% no llega al 20%"

    def test_el_mensual_se_reinicia_al_cambiar_de_mes(self) -> None:
        """Si no se reiniciara, sería un freno acumulado y saltaría de más."""
        modulo = _cargar()
        cierres = {
            "AAA": {"2020-01-30": 100.0, "2020-01-31": 50.0, "2020-02-03": 50.0}
        }

        curva = modulo.curva_diaria(
            [_op("2020-01-30", "2020-01-31", 100.0, 50.0)], cierres, 1000.0
        )

        assert curva[1].realizado_mes == pytest.approx(-500.0)
        assert curva[2].realizado_mes == 0.0

    def test_el_drawdown_salta_al_20_por_ciento(self) -> None:
        """Y no antes: el 19% del día siguiente ya no cuenta."""
        modulo = _cargar()
        cierres = {
            "AAA": {"2020-01-02": 100.0, "2020-01-03": 79.0, "2020-01-06": 81.0}
        }

        curva = modulo.curva_diaria(
            [_op("2020-01-02", "2020-01-06", 100.0, 81.0, acciones=10)], cierres, 1000.0
        )
        saltos = [d.fecha for d in modulo.tocados(curva)["drawdown"]]

        assert saltos == ["2020-01-03"], "−210 sobre un pico de 1000 es un 21%"


def test_los_episodios_agrupan_dias_seguidos() -> None:
    """Tres días seguidos son UNA pausa para el usuario, no tres."""
    modulo = _cargar()

    def dia(fecha: str) -> Any:
        return modulo.Dia(fecha, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0)

    grupos = modulo.episodios(
        [dia("2020-01-02"), dia("2020-01-03"), dia("2020-01-06"), dia("2020-03-02")]
    )

    assert [len(g) for g in grupos] == [3, 1], "el fin de semana no parte un episodio"


def test_los_frenos_salen_del_yaml_que_gobierna() -> None:
    """LA ATADURA. Si produccion cambia un freno y el script no, mide otros frenos."""
    modulo = _cargar()
    limites = yaml.safe_load(
        io.open(RAIZ / "config" / "risk_config.yaml", encoding="utf-8").read()
    )["limits"]

    assert modulo.MAX_DRAWDOWN == float(limites["max_drawdown"])
    assert modulo.MAX_MENSUAL == float(limites["max_monthly_loss"])
    assert modulo.MAX_DIARIO == float(limites["max_daily_loss"])


def test_la_cartera_va_por_salida(monkeypatch: pytest.MonkeyPatch) -> None:
    """`caida_maxima_pct` suma el P&L en el orden que recibe, y una pérdida se
    realiza al salir. Hasta el 28/10/2026 iba por entrada y la "caída del
    estudio" de M-44 salía de otro orden."""
    modulo = _cargar()
    temprana = _op("2020-03-02", "2020-03-05", 100.0, 90.0, simbolo="BBB")
    tardia = _op("2020-01-02", "2020-06-01", 100.0, 140.0, simbolo="AAA")
    monkeypatch.setattr(
        modulo, "repetir_senales", lambda **kwargs: type("R", (), {"operaciones": [tardia, temprana]})()
    )

    assert modulo._operaciones({"NVDA": (None, {})}, None) == [temprana, tardia]
