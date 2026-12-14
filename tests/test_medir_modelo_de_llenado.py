# -*- coding: utf-8 -*-
"""Pruebas de `scripts/medir_modelo_de_llenado.py` que no necesitan datos.

**Por qué existe este archivo, y son dos razones distintas.**

**1. Las rutas de impresión.** La primera versión del script murió con
``ValueError: unsupported format character ','`` **después** de cargar los 24
símbolos y recorrerlos. El coste no fue el bug —de un minuto— sino una corrida
entera perdida, con su despliegue y su reinicio por delante. El script solo se
puede ejercitar con diez años de velas, que viven en el droplet; estas pruebas
lo ejercitan con diccionarios.

**2. La estadística escrita a mano, que es lo más peligroso del script.**
``mann_whitney_z`` decide si la hipótesis más valiosa del proyecto se sostiene.
Un error ahí no da un error: da un hallazgo. Y este script ya produjo **dos
conclusiones falsas** antes de llegar aquí —comparar dos modelos de precio de
entrada, y comparar cohortes con niveles comunes pero entradas distintas— así
que el historial no invita a confiar en el tercero sin atarlo.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Dict, List

import pytest

RUTA = (
    Path(__file__).resolve().parent.parent
    / "scripts"
    / "medir_modelo_de_llenado.py"
)


def _cargar() -> Any:
    """Importa el script por ruta.

    ``scripts/`` no es un paquete y no está en ``sys.path``.

    Returns:
        El módulo del script.
    """
    especificacion = importlib.util.spec_from_file_location(
        "medir_modelo_de_llenado", RUTA
    )
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)
    return modulo


class TestMannWhitney:
    """La estadística que decide. Un error aquí no da un error: da un hallazgo."""

    def test_dos_muestras_identicas_dan_cero(self) -> None:
        """Si esto falla, el script puede inventar una diferencia de la nada."""
        modulo = _cargar()

        assert modulo.mann_whitney_z([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]) == pytest.approx(
            0.0, abs=1e-9
        )

    def test_separacion_total_con_tres_contra_tres_apenas_llega(self) -> None:
        """LA CALIBRACIÓN, verificada a mano contra la fórmula.

        ``a = [4,5,6]`` contra ``b = [1,2,3]``: rangos 4+5+6 = 15, ``U = 9``,
        media 4,5, varianza ``3·3/12·7 = 5,25`` → ``z = 4,5/2,291 = 1,964``.

        Que la separación COMPLETA con tres contra tres apenas roce el 1,96 es la
        propiedad que importa: impide que seis observaciones produzcan un
        hallazgo. Es el error que ya se cometió hoy proyectando una tasa de n=3.
        """
        modulo = _cargar()

        z = modulo.mann_whitney_z([4.0, 5.0, 6.0], [1.0, 2.0, 3.0])

        assert z == pytest.approx(1.964, abs=0.01)

    def test_el_signo_dice_quien_rinde_mas(self) -> None:
        """Positivo = el PRIMER argumento rinde más. Si se invierte, el veredicto miente.

        El script pasa ``(no_llenadas, llenadas)``, así que un signo al revés
        convertiría "rinden menos" en "la hipótesis se sostiene".
        """
        modulo = _cargar()

        assert modulo.mann_whitney_z([10.0, 11.0], [1.0, 2.0]) > 0
        assert modulo.mann_whitney_z([1.0, 2.0], [10.0, 11.0]) < 0

    def test_con_muestras_grandes_una_separacion_clara_se_detecta(self) -> None:
        """Y con muestra suficiente, una diferencia real tiene que verse."""
        modulo = _cargar()

        z = modulo.mann_whitney_z(
            [float(valor) for valor in range(50, 150)],
            [float(valor) for valor in range(100)],
        )

        assert z > 1.96

    def test_todo_empatado_no_revienta_por_varianza_cero(self) -> None:
        """Con todos los valores iguales la varianza corregida se anula.

        Pasa si un símbolo no se movió en el horizonte. Dividir por cero ahí
        mataría la corrida.
        """
        modulo = _cargar()

        assert modulo.mann_whitney_z([0.0, 0.0], [0.0, 0.0]) == pytest.approx(0.0)

    def test_una_muestra_vacia_no_produce_juicio(self) -> None:
        """Sin muestra no hay comparación, y hay que decirlo en vez de calcular."""
        modulo = _cargar()

        assert modulo.mann_whitney_z([], [1.0, 2.0]) is None
        assert modulo.mann_whitney_z([1.0], []) is None


class TestElRetorno:
    """El ancla común, que es lo que quita el artefacto de los niveles."""

    def test_se_mide_desde_el_cierre_de_la_senal(self) -> None:
        """Si el ancla fuera el precio de entrada, volvería el artefacto.

        Lo que rompe si falla: la cohorte no llenada vuelve a medirse desde una
        apertura más alta, y su ventaja es aritmética otra vez.
        """
        modulo = _cargar()
        cierres = [100.0, 101.0, 102.0, 110.0]

        assert modulo._retorno(cierres, 0, 3) == pytest.approx(0.10)
        assert modulo._retorno(cierres, 1, 2) == pytest.approx(110.0 / 101.0 - 1.0)

    def test_sin_velas_suficientes_devuelve_None_y_no_recorta(self) -> None:
        """Un retorno sobre menos sesiones sería otra medida con el mismo nombre.

        Recortar al final de la serie mezclaría horizontes y el 20 dejaría de
        ser 20 justo en las señales más recientes.
        """
        modulo = _cargar()
        cierres = [100.0, 101.0, 102.0]

        assert modulo._retorno(cierres, 1, 5) is None
        assert modulo._retorno(cierres, 2, 1) is None

    def test_un_precio_base_no_positivo_no_divide(self) -> None:
        """Dato corrupto: se devuelve ``None`` en vez de un retorno inventado."""
        modulo = _cargar()

        assert modulo._retorno([0.0, 50.0], 0, 1) is None


class TestLaMediana:
    """Descriptiva, pero se imprime y tiene que cuadrar."""

    def test_impar_y_par(self) -> None:
        modulo = _cargar()

        assert modulo._mediana([3.0, 1.0, 2.0]) == pytest.approx(2.0)
        assert modulo._mediana([4.0, 1.0, 3.0, 2.0]) == pytest.approx(2.5)

    def test_vacia_es_None(self) -> None:
        modulo = _cargar()

        assert modulo._mediana([]) is None


class TestLaSalidaSeImprime:
    """Las rutas de impresión, que es lo que mató una corrida entera."""

    @staticmethod
    def _datos(**cambios: Any) -> Dict[str, Any]:
        """Agregados con la forma que devuelve ``_recorrer``."""
        modulo = _cargar()
        retornos: Dict[int, Dict[str, List[float]]] = {
            horizonte: {
                "llenadas": [0.01 * valor for valor in range(1, 60)],
                "no_llenadas": [0.02 * valor for valor in range(1, 25)],
            }
            for horizonte in modulo.HORIZONTES
        }
        base: Dict[str, Any] = {
            "retornos": retornos,
            "llenados": 1251,
            "no_llenados": 100,
            "en_el_limite": 234,
            "fuera_de_banda": 13,
            "fuera_de_banda_perdedoras": 9,
            "hueco_mediano": 0.0175,
            "sin_horizonte": 15,
        }
        base.update(cambios)
        return base

    def test_un_bloque_completo_no_revienta(self, capsys: Any) -> None:
        """LA PRUEBA QUE FALTABA, y falla al final de la corrida si no está."""
        modulo = _cargar()

        modulo._imprimir("diferido (límite a 60 pb)", 4.0, self._datos())
        salida = capsys.readouterr().out

        assert "+1.75%" in salida, "el hueco contra la referencia tiene que verse"
        assert f"{modulo.HORIZONTE_PRIMARIO} ses *" in salida, (
            "el horizonte que decide tiene que estar marcado"
        )
        assert "fuera de banda" in salida
        assert "excluidas, no recortadas" in salida

    def test_sin_senales_lo_dice_y_no_divide(self, capsys: Any) -> None:
        """Una configuración puede no producir ninguna señal."""
        modulo = _cargar()

        modulo._imprimir(
            "limpio", 6.0, self._datos(llenados=0, no_llenados=0, fuera_de_banda=0)
        )

        assert "sin señales" in capsys.readouterr().out

    def test_sin_cohorte_no_llenada_NO_dice_indistinguible(self, capsys: Any) -> None:
        """"No hay datos" y "no hay diferencia" son afirmaciones distintas.

        Es el mismo error que ``{}`` contra ``None`` en las posiciones de IB: un
        hueco de muestra leído como una medición. Si todas las señales llenaron,
        el bloque tiene que decir que no hay comparación, no que es
        indistinguible.
        """
        modulo = _cargar()
        vacio = {
            horizonte: {"llenadas": [0.01, 0.02], "no_llenadas": []}
            for horizonte in modulo.HORIZONTES
        }

        modulo._imprimir("limpio", 1.5, self._datos(retornos=vacio))
        salida = capsys.readouterr().out

        assert "NO hay comparación" in salida
        assert "INDISTINGUIBLE" not in salida


def test_los_escenarios_usan_margenes_no_deslizamientos() -> None:
    """La decisión del 22/10/2026, atada al código.

    Con un modelo de llenado real, ``deslizamiento_pct`` deja de aplicarse a la
    entrada —una límite se ejecuta a su precio o mejor— así que lo que distingue
    los escenarios es **dónde se pone el límite**.
    """
    from src.backtest.estudio import MARGEN_ENTRADA, MARGEN_LIMPIO

    modulo = _cargar()

    assert sorted(modulo.ESCENARIOS.values()) == sorted([MARGEN_LIMPIO, MARGEN_ENTRADA])
    assert MARGEN_LIMPIO < MARGEN_ENTRADA


def test_el_horizonte_que_decide_esta_entre_los_que_se_imprimen() -> None:
    """Una incoherencia aquí dejaría el veredicto sin fila que lo respalde."""
    modulo = _cargar()

    assert modulo.HORIZONTE_PRIMARIO in modulo.HORIZONTES


def test_el_ancla_es_la_VELA_DE_ENTRADA_y_no_la_de_senal() -> None:
    """EL TERCER ARTEFACTO, fijado para que no vuelva.

    La cohorte "no llenada" se define por ``low[entrada] > límite``, o sea
    **porque el precio subió esa sesión**. Anclar el retorno en el cierre de la
    SEÑAL incluye ese día y selecciona la cohorte por parte de lo que se mide.

    Medido antes del arreglo: el hueco mediano explicaba del 54% al 68% de la
    diferencia, y la z caía de +8,4 a +1,85 al alargar el horizonte — la firma de
    un sesgo de selección y no de un efecto.

    Esta prueba lee el ``ast`` y exige que ninguna llamada a ``_retorno`` reste
    nada al índice. Es estructural y no de comportamiento a propósito: un
    ``- 1`` ahí no produce ningún error, produce un hallazgo. Y este script ya
    produjo **tres** conclusiones falsas antes de llegar aquí.
    """
    import ast

    arbol = ast.parse(RUTA.read_text(encoding="utf-8"))
    llamadas = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Name)
        and nodo.func.id == "_retorno"
    ]
    assert llamadas, "no se encontró ninguna llamada a _retorno"

    for llamada in llamadas:
        assert len(llamada.args) >= 2, "se esperaba (cierres, indice, horizonte)"
        indice = llamada.args[1]
        assert not (
            isinstance(indice, ast.BinOp) and isinstance(indice.op, ast.Sub)
        ), (
            "la llamada de la línea %d resta al índice: el ancla volvió a la "
            "vela de SEÑAL y la cohorte queda seleccionada por parte del "
            "resultado" % llamada.lineno
        )
