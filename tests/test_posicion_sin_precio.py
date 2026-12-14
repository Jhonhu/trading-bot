# -*- coding: utf-8 -*-
"""Pruebas de que una posición sin precio avisa en vez de callar.

**EL ESTADO QUE DESARMABA LA ALARMA ERA EL ALARMANTE.** Encontrado el 21/10/2026
tirando de siete `No se pudo calificar el contrato de MSFT` en el log de
producción —MSFT era la única posición abierta, así que la tarea de seguridad lo
consultaba cada ~30 s y era el único símbolo con consultas suficientes para que
un fallo intermitente apareciera—.

La cadena, medida con una sonda y no deducida:

``consultar_mercado`` falla → ``precio_actual = 0.0``
(`position_manager.py`, ``estado_mercado.precio or 0.0``)
→ ``float(0.0) or None`` da ``None`` en el panorama
→ retorno temprano sin ``zona``
→ la fila sale de ``posiciones_en_peligro``
→ la exención del suelo de cadencia **no puede dispararse**.

El mismo símbolo con los mismos niveles daba:

===========================  ==============  ==============
..                           con precio      sin precio
===========================  ==============  ==============
``zona``                     JUNTO_AL_STOP   ``None``
``posiciones_en_peligro``    ``[NVDA]``      ``[]``
``stop`` / ``target``        110,0 / 150,0   ``None`` / ``None``
===========================  ==============  ==============

**Severidad acotada, y conviene no exagerarla:** el stop es una orden GTC con
vínculo OCA que ya vive en IB y se ejecuta sola, mire o no el panorama. Lo que se
perdía era el aviso anticipado, no la protección. Y la huella sí se movía en la
primera pasada (``'junto_al_stop'`` → ``None``), así que el aviso de "Sin precio"
salía una vez; lo que faltaba era que siguiera pasando mientras durase el hueco.

**Lo que fijan estas pruebas es la DISCRIMINACIÓN**, no el aviso. Una prueba de
solo "sin precio exime" seguiría verde si alguien hiciera que todo eximiera
siempre, y entonces el suelo de cadencia no frenaría nada — justo el defecto que
el suelo existe para evitar, y que ya ocurrió el 29/09/2026 cuando la huella
cambió en 10 de 13 pasadas.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.analysis.panorama import FilaPanorama, Panorama, Zona
from src.trading.strategy import SwingTradingStrategy
from tests.test_strategy import (
    ClaudeFalso,
    NoticiasFalsas,
    analisis_tecnico_alcista,
    velas_alcistas,
)

PRECIOS_TECNICOS = {"NVDA": 120.0, "TTWO": 150.0}


@pytest.fixture
def strategy(
    config: Any,
    ib: Any,
    position_manager: Any,
    risk_manager: Any,
    journal: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> SwingTradingStrategy:
    """Estrategia con dobles.

    Se duplica en vez de importarse de ``test_panorama_estrategia.py`` por la
    razón que esa fixture ya declara: una fixture importada arrastraría también
    las suyas y ataría este archivo a los cambios del otro.
    """
    from src.data.cache import Cache
    from src.risk.pdt_checker import PDTChecker
    from src.risk.psychology_checker import PsychologyChecker

    estrategia = SwingTradingStrategy(
        config=config,
        ib=ib,
        position_manager=position_manager,
        risk_manager=risk_manager,
        pdt_checker=PDTChecker(journal, config.risk.get("pdt", {})),
        psychology_checker=PsychologyChecker(
            journal, config.risk.get("psychology", {}), config.market_timezone
        ),
        news=NoticiasFalsas(),
        claude=ClaudeFalso(),
        journal=journal,
        cache=Cache(config.state_path("cache_directory")),
    )

    monkeypatch.setattr(
        estrategia,
        "_analizar_tecnico",
        lambda simbolo: (
            analisis_tecnico_alcista(simbolo, PRECIOS_TECNICOS.get(simbolo, 120.0)),
            velas_alcistas(precio_final=PRECIOS_TECNICOS.get(simbolo, 120.0)),
        ),
    )
    return estrategia


@pytest.fixture(autouse=True)
def universo(config: Any, monkeypatch: pytest.MonkeyPatch) -> list:
    """Reduce el universo a dos símbolos para que los asertos sean legibles.

    Se parchea la CLASE porque ``Config`` es un dataclass congelado, y las DOS
    listas porque el panorama vigila ``simbolos_declarados`` mientras el ciclo
    de entrada recorre ``simbolos_habilitados``.
    """
    monkeypatch.setattr(
        type(config), "simbolos_habilitados", lambda self: ["NVDA", "TTWO"]
    )
    monkeypatch.setattr(
        type(config), "simbolos_declarados", lambda self: ["NVDA", "TTWO"]
    )
    return ["NVDA", "TTWO"]


class TestLaFilaConservaLoQueSabe:
    """El retorno sin precio no debe tirar datos que ya tenía en mano."""

    def test_una_posicion_sin_precio_conserva_sus_niveles(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        estado: Any,
        resumen_cuenta: Any,
    ) -> None:
        """Lo que rompe si falla: el aviso no puede decir qué está en riesgo.

        El retorno temprano por falta de precio ocurre ANTES de la rama de
        posición, así que hasta el 21/10/2026 devolvía ``stop=None`` y
        ``target=None`` aunque la posición los tuviera colocados en IB. El
        usuario leía "Sin precio" sin saber dónde estaba su protección.
        """
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 100, 118.0)]
        estado.guardar_niveles("NVDA", stop_loss=110.0, profit_target=150.0)
        ib_falso.precios_por_simbolo = {"NVDA": None}

        panorama = strategy.construir_panorama(resumen_cuenta)
        fila = next(f for f in panorama.filas if f.simbolo == "NVDA")

        assert fila.precio is None
        assert "Sin precio" in fila.nota
        assert fila.stop == pytest.approx(110.0), (
            "los niveles reales se pierden y el aviso no puede decir qué "
            "protege la posición"
        )
        assert fila.target == pytest.approx(150.0)

    def test_un_simbolo_sin_posicion_y_sin_precio_no_inventa_niveles(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        resumen_cuenta: Any,
    ) -> None:
        """LA OTRA MITAD: solo se conserva lo que de verdad existe.

        Sin posición abierta no hay stop colocado en IB, así que la fila no debe
        traer niveles. Rellenarlos con los mecánicos enseñaría una protección
        que no existe — el mismo error que la rama de posición evita al usar los
        niveles reales y no los calculados.
        """
        ib_falso.precios_por_simbolo = {"TTWO": None}

        panorama = strategy.construir_panorama(resumen_cuenta)
        fila = next(f for f in panorama.filas if f.simbolo == "TTWO")

        assert fila.precio is None
        assert not fila.hay_posicion
        assert fila.stop is None
        assert fila.target is None


class TestElPanoramaDistingueCiegaDeEnPeligro:
    """Dos afirmaciones distintas: "toca el stop" y "no se sabe dónde está"."""

    def _fila(
        self, simbolo: str, hay_posicion: bool, precio: Any, zona: Any = None
    ) -> FilaPanorama:
        """Construye una fila mínima.

        Args:
            simbolo: Ticker.
            hay_posicion: Si tiene posición abierta.
            precio: Precio, o ``None``.
            zona: Tramo, o ``None``.

        Returns:
            La fila.
        """
        return FilaPanorama(
            simbolo=simbolo,
            precio=precio,
            hay_posicion=hay_posicion,
            zona=zona,
        )

    def test_sin_precio_con_posicion_es_ciega(self) -> None:
        """El caso del hueco de datos sobre una posición viva."""
        panorama = Panorama(filas=[self._fila("NVDA", True, None)])

        assert [f.simbolo for f in panorama.posiciones_sin_precio] == ["NVDA"]
        assert panorama.posiciones_en_peligro == [], (
            "sin precio no se puede afirmar que toque el stop; decirlo sería "
            "inventar una medición que no existe"
        )

    def test_con_precio_junto_al_stop_es_peligro_y_no_ciega(self) -> None:
        """LA DISCRIMINACIÓN. Las dos listas no son la misma.

        Si un cambio hiciera que ``posiciones_sin_precio`` devolviera también
        las que sí tienen precio, el aviso diría "no se sabe dónde está" de una
        posición perfectamente medida.
        """
        panorama = Panorama(
            filas=[self._fila("NVDA", True, 111.0, Zona.JUNTO_AL_STOP)]
        )

        assert [f.simbolo for f in panorama.posiciones_en_peligro] == ["NVDA"]
        assert panorama.posiciones_sin_precio == []

    def test_sin_precio_y_sin_posicion_no_es_ninguna_de_las_dos(self) -> None:
        """Un símbolo que solo se vigila no tiene nada que proteger.

        Desde el 20/10/2026 el panorama vigila 16 símbolos y el bot opera 8, así
        que la mayoría de las filas no tienen posición. Si un hueco de datos en
        cualquiera de ellas eximiera del suelo de cadencia, el suelo dejaría de
        existir en la práctica.
        """
        panorama = Panorama(filas=[self._fila("TTWO", False, None)])

        assert panorama.posiciones_sin_precio == []
        assert panorama.posiciones_en_peligro == []
