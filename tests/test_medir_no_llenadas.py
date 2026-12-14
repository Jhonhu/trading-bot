# -*- coding: utf-8 -*-
"""Pruebas de la medicion de las entradas que no se llenaron.

La hipotesis que mide: una limite de compra se declara `no_llenada` cuando el
MINIMO de la sesion quedo por encima del limite, o sea cuando hubo un hueco al
alza — y un hueco al alza es el principio del movimiento que la senal queria
capturar. Si eso es cierto, la orden limite falla justo los ganadores.

Lo que estas pruebas fijan, en orden de importancia:

1. **Que el script se NIEGUE a concluir por debajo del umbral.** El umbral se
   declaro cuando habia cuatro no-llenadas registradas, y es la unica defensa
   contra leer ruido como hallazgo.
2. Que la entrada contrafactual vaya en la APERTURA y no en el limite — suponer
   el limite inventaria un precio que no existio y favoreceria al contrafactual.
3. Que una operacion sin resolver NO se cuente, porque contarla como cero
   sesgaria el reparto de cierres.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import pytest

RUTA_SCRIPT = (
    Path(__file__).resolve().parent.parent / "scripts" / "medir_no_llenadas.py"
)


@pytest.fixture(scope="module")
def medidor() -> Any:
    """Importa el script por ruta.

    ``scripts/`` no es un paquete, asi que la unica forma de probar su contenido
    es cargarlo por ruta.

    Returns:
        El modulo ya ejecutado.
    """
    especificacion = importlib.util.spec_from_file_location(
        "medir_no_llenadas", RUTA_SCRIPT
    )
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)
    return modulo


def _operacion(
    simbolo: str = "NVDA",
    fecha_senal: str = "2026-01-05",
    fecha_cierre: str = "2026-01-06",
    limite: float = 100.0,
    stop: float = 96.0,
    target: float = 116.0,
    estado: str = "no_llenada",
) -> Dict[str, Any]:
    """Una operacion cruda del libro, con lo que el medidor necesita."""
    return {
        "simbolo": simbolo,
        "fecha_senal": fecha_senal,
        "precio_referencia": limite / 1.006,
        "precio_limite": limite,
        "stop": stop,
        "target": target,
        "cantidad": 100,
        "estado": estado,
        "fecha_cierre": fecha_cierre,
    }


def _velas(ruta: Path, simbolo: str, filas: List[Dict[str, float]]) -> None:
    """Escribe un CSV de velas para un simbolo."""
    ruta.mkdir(exist_ok=True)
    pd.DataFrame(filas).to_csv(ruta / f"{simbolo}.csv", index=False)


class TestElUmbralSeRespeta:
    """La defensa contra leer ruido como hallazgo."""

    def test_por_debajo_del_minimo_no_hay_veredicto(
        self, medidor: Any, tmp_path: Path, capsys: Any
    ) -> None:
        """LA PROPIEDAD QUE SE COMPRA. Con pocas, describe y no concluye.

        Si esta prueba cae, el script puede emitir un veredicto sobre cuatro
        operaciones — que es exactamente el error del que nacio el umbral.
        """
        velas = tmp_path / "v"
        _velas(
            velas,
            "NVDA",
            [
                {"date": "2026-01-05", "open": 99.0, "high": 100.0, "low": 98.0, "close": 99.5},
                {"date": "2026-01-06", "open": 104.0, "high": 106.0, "low": 103.0, "close": 105.0},
                {"date": "2026-01-07", "open": 110.0, "high": 118.0, "low": 109.0, "close": 117.0},
            ],
        )

        medidor.reportar([_operacion()], velas, 250, minimo=30)
        salida = capsys.readouterr().out

        assert "SIN VEREDICTO" in salida
        assert "1 no-llenadas resueltas de 30" in salida
        # Y NO debe aparecer ninguna de las dos conclusiones.
        assert "LA HIPÓTESIS SE SOSTIENE" not in salida
        assert "LA HIPÓTESIS NO SE SOSTIENE" not in salida

    def test_con_el_minimo_cumplido_si_concluye(
        self, medidor: Any, tmp_path: Path, capsys: Any
    ) -> None:
        """LA DISCRIMINACIÓN. Con muestra suficiente sí emite veredicto.

        Sin esta mitad, un script que nunca concluyera pasaria la prueba de
        arriba y el umbral no estaria haciendo nada.
        """
        velas = tmp_path / "v"
        _velas(
            velas,
            "NVDA",
            [
                {"date": "2026-01-05", "open": 99.0, "high": 100.0, "low": 98.0, "close": 99.5},
                {"date": "2026-01-06", "open": 104.0, "high": 106.0, "low": 103.0, "close": 105.0},
                {"date": "2026-01-07", "open": 110.0, "high": 118.0, "low": 109.0, "close": 117.0},
            ],
        )
        # Una cerrada por stop, para que haya con qué comparar.
        cerrada = _operacion(estado="cerrada")
        cerrada["motivo_cierre"] = "stop"

        medidor.reportar([_operacion(), cerrada], velas, 250, minimo=1)
        salida = capsys.readouterr().out

        assert "SIN VEREDICTO" not in salida
        assert "LA HIPÓTESIS" in salida


class TestElContrafactual:
    """La operación que no ocurrió, simulada sin inventarle precios."""

    def test_la_entrada_va_en_la_apertura_no_en_el_limite(
        self, medidor: Any, tmp_path: Path
    ) -> None:
        """EL SESGO QUE SE EVITA.

        El límite nunca se tocó —por eso no llenó—, así que suponer que llenó
        ahí inventaría un precio que no existió Y favorecería al contrafactual:
        con el límite a 100 y la apertura a 104, entrar a 100 regalaría cuatro
        dólares por acción que nadie habría obtenido.
        """
        velas = tmp_path / "v"
        _velas(
            velas,
            "NVDA",
            [
                {"date": "2026-01-05", "open": 99.0, "high": 100.0, "low": 98.0, "close": 99.5},
                {"date": "2026-01-06", "open": 104.0, "high": 106.0, "low": 103.0, "close": 105.0},
                {"date": "2026-01-07", "open": 110.0, "high": 118.0, "low": 109.0, "close": 117.0},
            ],
        )
        barras = medidor.velas_de(velas, "NVDA")

        motivo, entrada, _ = medidor.simular_la_que_no_ocurrio(
            _operacion(limite=100.0), barras, 250
        )

        assert entrada == pytest.approx(104.0), "la apertura, no el límite"
        assert entrada != pytest.approx(100.0)
        assert motivo == "target"

    def test_una_operacion_sin_resolver_no_cuenta(
        self, medidor: Any, tmp_path: Path, capsys: Any
    ) -> None:
        """Contarla como cero sesgaría el reparto de cierres.

        Es la misma regla que el libro sombra aplica a sus operaciones vivas: una
        que las velas no resuelven **se queda sin resultado**, no vale cero.
        """
        velas = tmp_path / "v"
        # Las velas se acaban sin tocar ni stop ni target.
        _velas(
            velas,
            "NVDA",
            [
                {"date": "2026-01-06", "open": 104.0, "high": 105.0, "low": 103.0, "close": 104.5},
                {"date": "2026-01-07", "open": 104.0, "high": 105.0, "low": 103.0, "close": 104.5},
            ],
        )
        barras = medidor.velas_de(velas, "NVDA")

        motivo, entrada, pnl = medidor.simular_la_que_no_ocurrio(
            _operacion(), barras, 250
        )

        assert motivo == "abierta", "hay velas; lo que falta es que se resuelva"
        assert motivo != "sin velas", (
            "no es falta de datos, y la accion para arreglarlo es la opuesta: "
            "esta se arregla esperando, la otra refrescando la descarga"
        )
        assert entrada == pytest.approx(104.0)
        assert pnl is None

        medidor.reportar([_operacion()], velas, 250, minimo=1)
        salida = capsys.readouterr().out
        assert "1 TODAVÍA ABIERTAS" in salida
        assert "SIN VELAS" not in salida
        assert "SIN VEREDICTO" in salida

    def test_sin_velas_del_simbolo_no_revienta(
        self, medidor: Any, tmp_path: Path, capsys: Any
    ) -> None:
        """Un símbolo sin CSV se reporta, no tumba la medición.

        Las velas del estudio van por detrás de los libros sombra —se descargan
        a mano— así que faltar datos es el caso normal, no la excepción.
        """
        velas = tmp_path / "v"
        velas.mkdir()

        medidor.reportar([_operacion(simbolo="FALTA")], velas, 250, minimo=1)
        salida = capsys.readouterr().out

        assert "1 SIN VELAS" in salida
        assert "TODAVÍA ABIERTAS" not in salida
        assert "SIN VEREDICTO" in salida


class TestElHueco:
    """La medida descriptiva del mecanismo."""

    def test_mide_el_hueco_contra_el_limite_Y_contra_la_referencia(
        self, medidor: Any, tmp_path: Path
    ) -> None:
        """LOS DOS, porque contra el límite solo se lee mal.

        El límite está 0,6% sobre la referencia, así que el mismo mínimo da dos
        cifras muy distintas. Con límite 100,6, referencia 100 y mínimo 103: un
        +2,39% contra el límite y un **+3,00%** contra la referencia.

        Pasó de verdad el 14/10/2026: cuatro no-llenadas con huecos de 0,03% a
        1,23% contra el límite parecían "falló por milésimas"; contra la
        referencia, tres de las cuatro habían pasado la sesión entera por encima
        del 1,4%. Leer solo la primera columna invertía la conclusión.
        """
        velas = tmp_path / "v"
        _velas(
            velas,
            "NVDA",
            [{"date": "2026-01-06", "open": 104.0, "high": 106.0, "low": 103.0, "close": 105.0}],
        )
        barras = medidor.velas_de(velas, "NVDA")
        operacion = _operacion(limite=100.6)
        operacion["precio_referencia"] = 100.0

        contra_limite, contra_referencia = medidor.huecos_pct(operacion, barras)

        assert contra_limite == pytest.approx((103.0 - 100.6) / 100.6)
        assert contra_referencia == pytest.approx(0.03)
        assert contra_referencia > contra_limite, (
            "el hueco contra la referencia SIEMPRE es mayor: el límite ya está "
            "por encima de ella"
        )

    def test_sin_velas_ningun_hueco_se_inventa(self, medidor: Any) -> None:
        """Sin datos no se inventa un hueco de cero, ni uno ni el otro."""
        assert medidor.huecos_pct(_operacion(), None) == (None, None)


def test_el_umbral_por_defecto_es_el_del_proyecto(medidor: Any) -> None:
    """30, el mismo que el libro sombra exige para decidir.

    No se inventó un número: se reusó el que el proyecto ya declaró como su barra
    de "esto distingue una ventaja del azar". Inventar uno menor con cuatro
    no-llenadas en la mano era la tentación que el umbral existe para resistir.
    """
    assert medidor.MINIMO_PARA_VEREDICTO == 30


def test_el_tope_de_plazo_coincide_con_produccion(medidor: Any) -> None:
    """ATADURA. Si `max_holding_sessions` cambia allá y no aquí, las dos
    mediciones dejan de ser comparables sin que nada avise.
    """
    import yaml

    ruta = Path(__file__).resolve().parent.parent / "config" / "risk_config.yaml"
    riesgo = yaml.safe_load(ruta.read_text(encoding="utf-8"))

    assert medidor.MAXIMO_VELAS == int(
        riesgo["libro_sombra"]["max_holding_sessions"]
    )
