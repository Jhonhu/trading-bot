"""Tests de la variante del libro sombra: régimen + enfriamiento tras stop.

La regla se congeló el 07/10/2026, **antes** de escribir el código: media de 50
sesiones del índice más enfriamiento de 16 sesiones tras stop. Estas pruebas
fijan las tres cosas que la separan del libro base, y una cuarta que es la que
protege la medición:

* El régimen se evalúa con la última sesión **cerrada**. Nunca con la vela de
  hoy a medio formar, porque entonces el régimen podría voltearse entre pasadas
  del mismo día y dos señales del mismo día quedarían bajo regímenes distintos.
* Un símbolo que acaba de salir por stop queda fuera N **sesiones de mercado**,
  no días de calendario.
* Si el índice no se puede leer, **no nace nada y se cuenta**. Nunca se asume el
  último régimen conocido.
* Las operaciones vivas **se avanzan siempre**, incluso sin régimen: el filtro
  gobierna entradas, no salidas.
"""

from __future__ import annotations

from typing import Any, Optional

import pandas as pd
import pytest

from src.analysis.panorama import Panorama
from src.backtest.libro_sombra import (
    EstadoSombra,
    LibroSombraStore,
    MotivoCierreSombra,
    OperacionSombra,
)
from src.trading.strategy import SwingTradingStrategy
from tests.test_libro_sombra_enganche import (
    candidato,
    con_vela_de_hoy,
    panorama_con_cuenta,
)
from tests.test_strategy import (
    ClaudeFalso,
    NoticiasFalsas,
    analisis_tecnico_alcista,
    velas_alcistas,
)

PRECIO = 120.0

# El indice arranca muy atras para que sus 60 sesiones esten todas CERRADAS
# respecto a la fecha de mercado de los tests.
FECHAS_INDICE = pd.bdate_range("2020-01-06", periods=60)


def _indice(alcista: bool, sesiones: int = 60) -> pd.DataFrame:
    """Velas del índice con régimen controlado.

    Args:
        alcista: ``True`` para cierres crecientes —el cierre supera a su media—,
            ``False`` para decrecientes.
        sesiones: Cuántas velas generar.

    Returns:
        Marco con ``date``, ``open``, ``high``, ``low``, ``close``.
    """
    fechas = FECHAS_INDICE[:sesiones]
    cierres = (
        [100.0 + i for i in range(len(fechas))]
        if alcista
        else [100.0 - i * 0.5 for i in range(len(fechas))]
    )
    return pd.DataFrame(
        {
            "date": [f.strftime("%Y-%m-%d") for f in fechas],
            "open": cierres,
            "high": [c + 0.5 for c in cierres],
            "low": [c - 0.5 for c in cierres],
            "close": cierres,
            "volume": [1_000_000.0] * len(fechas),
        }
    )


@pytest.fixture
def variante(config: Any) -> LibroSombraStore:
    """Almacén de la variante, en su archivo propio."""
    return LibroSombraStore(config.state_path("libro_sombra_variante"))


@pytest.fixture
def base(config: Any) -> LibroSombraStore:
    """Almacén del libro base, para comprobar que no se contamina."""
    return LibroSombraStore(config.state_path("libro_sombra"))


def _estrategia(
    config: Any,
    ib: Any,
    position_manager: Any,
    risk_manager: Any,
    journal: Any,
    variante: LibroSombraStore,
    base: LibroSombraStore,
    monkeypatch: pytest.MonkeyPatch,
    indice: Optional[pd.DataFrame],
) -> SwingTradingStrategy:
    """Estrategia con los dos libros y un índice controlado.

    Args:
        indice: Velas que devolverá ``_obtener_historico`` para SPY, o ``None``
            para simular que el índice no se puede obtener.

    Returns:
        La estrategia lista para usar.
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
        libro_sombra=base,
        libro_sombra_variante=variante,
    )
    monkeypatch.setattr(
        estrategia,
        "_analizar_tecnico",
        lambda simbolo: (
            analisis_tecnico_alcista(simbolo, PRECIO),
            velas_alcistas(precio_final=PRECIO),
        ),
    )

    def historico(simbolo: str, **kwargs: Any) -> Optional[pd.DataFrame]:
        """Devuelve el índice para SPY y velas normales para lo demás."""
        if simbolo == "SPY":
            return indice
        return velas_alcistas(precio_final=PRECIO)

    monkeypatch.setattr(estrategia, "_obtener_historico", historico)
    return estrategia


@pytest.fixture
def alcista(
    config: Any,
    ib: Any,
    position_manager: Any,
    risk_manager: Any,
    journal: Any,
    variante: LibroSombraStore,
    base: LibroSombraStore,
    monkeypatch: pytest.MonkeyPatch,
) -> SwingTradingStrategy:
    """Estrategia con el régimen en alcista."""
    return _estrategia(
        config, ib, position_manager, risk_manager, journal, variante, base,
        monkeypatch, _indice(alcista=True),
    )


@pytest.fixture
def bajista(
    config: Any,
    ib: Any,
    position_manager: Any,
    risk_manager: Any,
    journal: Any,
    variante: LibroSombraStore,
    base: LibroSombraStore,
    monkeypatch: pytest.MonkeyPatch,
) -> SwingTradingStrategy:
    """Estrategia con el régimen en bajista."""
    return _estrategia(
        config, ib, position_manager, risk_manager, journal, variante, base,
        monkeypatch, _indice(alcista=False),
    )


class TestElRegimenGobiernaLasEntradas:
    """La primera de las tres diferencias con el libro base."""

    def test_con_regimen_alcista_nace_la_senal(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        """El caso base: sin el filtro actuando, la variante hace lo mismo."""
        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == ["NVDA"]
        assert resultado["bloqueadas_regimen"] == []
        assert len(variante.operaciones()) == 1

    def test_con_regimen_bajista_no_nace_y_queda_contada(
        self, bajista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        """Bloquear sin contar dejaría un hueco indistinguible de "no calificó"."""
        resultado = bajista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == []
        assert resultado["bloqueadas_regimen"] == ["NVDA"]
        assert variante.operaciones() == []

    def test_sin_indice_no_nace_nada_y_se_marca_sin_regimen(
        self,
        config: Any,
        ib: Any,
        position_manager: Any,
        risk_manager: Any,
        journal: Any,
        variante: LibroSombraStore,
        base: LibroSombraStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """EL CASO QUE PROTEGE LA MEDICION.

        Si el indice no se puede leer, asumir el ultimo regimen conocido
        fabricaria datos en silencio. Un hueco contado se audita; uno asumido
        contamina la muestra sin que nadie lo note.
        """
        estrategia = _estrategia(
            config, ib, position_manager, risk_manager, journal, variante, base,
            monkeypatch, None,
        )

        resultado = estrategia.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["sin_regimen"] is True
        assert resultado["nacidas"] == []
        assert resultado["bloqueadas_regimen"] == []
        assert variante.operaciones() == []

    def test_con_indice_corto_tampoco_se_inventa_regimen(
        self,
        config: Any,
        ib: Any,
        position_manager: Any,
        risk_manager: Any,
        journal: Any,
        variante: LibroSombraStore,
        base: LibroSombraStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Con menos de 50 sesiones no hay media, y eso no es "bajista"."""
        estrategia = _estrategia(
            config, ib, position_manager, risk_manager, journal, variante, base,
            monkeypatch, _indice(alcista=True, sesiones=20),
        )

        resultado = estrategia.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["sin_regimen"] is True
        assert resultado["nacidas"] == []


class TestElEnfriamientoTrasStop:
    """La segunda diferencia: no reentrar recién golpeado."""

    def _cerrada(self, motivo: str, fecha_cierre: str) -> OperacionSombra:
        """Operación ya cerrada de NVDA, para poblar el historial."""
        return OperacionSombra(
            simbolo="NVDA",
            fecha_senal="2020-01-06",
            senal_utc="2020-01-06T15:00:00+00:00",
            confluencia=4,
            precio_referencia=100.0,
            precio_limite=100.6,
            stop=95.0,
            target=120.0,
            cantidad=10,
            estado=EstadoSombra.CERRADA.value,
            fecha_llenado="2020-01-07",
            precio_llenado=100.6,
            fecha_cierre=fecha_cierre,
            precio_cierre=95.0,
            motivo_cierre=motivo,
            velas_sostenida=5,
        )

    def test_un_stop_reciente_bloquea_la_reentrada(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        """Faltan sesiones para los 16, así que no nace y queda contado."""
        # Penultima sesion del indice: solo UNA sesion cerrada despues.
        reciente = str(FECHAS_INDICE[-2].date())
        variante.guardar([self._cerrada(MotivoCierreSombra.STOP.value, reciente)])

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == []
        assert resultado["bloqueadas_enfriamiento"] == ["NVDA:1"]

    def test_pasado_el_plazo_vuelve_a_nacer(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        """Dieciséis sesiones después, el símbolo vuelve a estar disponible."""
        # 20 sesiones antes del final: sobran para los 16.
        antiguo = str(FECHAS_INDICE[-21].date())
        variante.guardar([self._cerrada(MotivoCierreSombra.STOP.value, antiguo)])

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == ["NVDA"]
        assert resultado["bloqueadas_enfriamiento"] == []

    def test_a_16_sesiones_del_stop_todavia_enfria(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        """El borde, como el gemelo: 16 sesiones de enfriamiento ENTERAS.

        ``repetir_senales`` bloquea hasta ``indice_salida + 1 + 16``: la vela de
        señal puede ser la X+17, no la X+16. Hasta el 27/10/2026 la variante
        exigía ``sesiones < 16`` y reentraba una sesión antes que la regla
        congelada el 07/10 (M-29). Lo encontró el gemelo de la variante (M-62).
        """
        # 16 sesiones cerradas del indice despues del stop.
        borde = str(FECHAS_INDICE[-17].date())
        variante.guardar([self._cerrada(MotivoCierreSombra.STOP.value, borde)])

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == []
        assert resultado["bloqueadas_enfriamiento"] == ["NVDA:16"]

    def test_a_17_sesiones_del_stop_vuelve_a_nacer(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        """La otra mitad del borde."""
        variante.guardar(
            [self._cerrada(MotivoCierreSombra.STOP.value, str(FECHAS_INDICE[-18].date()))]
        )

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == ["NVDA"]

    def test_salir_por_target_no_enfria(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        """Salir por target es la hipótesis confirmándose.

        Bloquear despues de acertar seria otra regla, con otra justificacion, y
        mezclarla haria imposible saber cual de las dos produjo el resultado.
        """
        reciente = str(FECHAS_INDICE[-2].date())
        variante.guardar([self._cerrada(MotivoCierreSombra.TARGET.value, reciente)])

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == ["NVDA"]
        assert resultado["bloqueadas_enfriamiento"] == []

    def test_un_simbolo_sin_stops_previos_no_esta_enfriando(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        """``None`` no es cero: significa que no hay nada que enfriar."""
        assert (
            alcista._sesiones_enfriando("NVDA", [], _indice(alcista=True), "2026-10-08")
            is None
        )


class TestLosDosLibrosNoSeMezclan:
    """La protección de la muestra acumulada del libro base."""

    def test_la_variante_no_escribe_en_el_libro_base(
        self,
        alcista: SwingTradingStrategy,
        variante: LibroSombraStore,
        base: LibroSombraStore,
    ) -> None:
        """Archivos separados a propósito.

        El base lleva muestra acumulada que no hay que perturbar, y dos
        poblaciones en un archivo invitan a promediarlas — cuando NO son
        comparables operacion a operacion: la variante tiene menos senales por
        construccion.
        """
        alcista.actualizar_libro_sombra_variante(panorama_con_cuenta(filas=[candidato()]))

        assert len(variante.operaciones()) == 1
        assert base.operaciones() == []

    def test_el_libro_base_no_escribe_en_la_variante(
        self,
        bajista: SwingTradingStrategy,
        variante: LibroSombraStore,
        base: LibroSombraStore,
    ) -> None:
        """Y al revés: el base ignora el régimen, así que nace aunque sea bajista."""
        bajista.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        assert len(base.operaciones()) == 1
        assert variante.operaciones() == []


class TestAvanzarNoDependeDelRegimen:
    """La cuarta: el filtro gobierna entradas, no salidas."""

    def test_sin_regimen_las_vivas_se_avanzan_igual(
        self,
        config: Any,
        ib: Any,
        position_manager: Any,
        risk_manager: Any,
        journal: Any,
        variante: LibroSombraStore,
        base: LibroSombraStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Una posicion abierta sigue su stop y su target pase lo que pase.

        Pararla porque hoy no se pudo leer el indice inventaria una salida que
        no ocurrio, y con ratio 4:1 las que mas tardan son justo las ganadoras.
        """
        pendiente = OperacionSombra(
            simbolo="NVDA",
            fecha_senal="2020-01-06",
            senal_utc="2020-01-06T15:00:00+00:00",
            confluencia=4,
            precio_referencia=100.0,
            precio_limite=1_000.0,  # limite altisimo: llena seguro
            stop=50.0,
            target=2_000.0,
            cantidad=10,
        )
        variante.guardar([pendiente])

        estrategia = _estrategia(
            config, ib, position_manager, risk_manager, journal, variante, base,
            monkeypatch, None,
        )

        resultado = estrategia.actualizar_libro_sombra_variante(panorama_con_cuenta(filas=[]))

        assert resultado["sin_regimen"] is True
        assert resultado["avanzadas"] != [], (
            "sin regimen no nacen senales, pero las vivas tienen que avanzar"
        )


class TestDesactivada:
    """Apagarla no debe costar nada."""

    def test_con_enabled_falso_no_hace_nada(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore, config: Any
    ) -> None:
        """Y sobre todo, no debe tocar el archivo."""
        config.risk["libro_sombra_variante"] = {"enabled": False}

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado == {}
        assert variante.operaciones() == []


class TestLaVarianteUsaLaVelaCerrada:
    """La señal de la variante es la del libro base: vela CERRADA.

    Si la variante volviera a la fila del panorama, diferiría del base en algo
    más que el régimen y el enfriamiento, y compararlas dejaría de medir el
    filtro. Medido el 26/10/2026: la fila mira la vela de hoy a medio formar.
    """

    def test_nace_aunque_la_fila_no_califique(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato(califica=False, confluencia=2)])
        )
        assert [op.simbolo for op in variante.operaciones()] == ["NVDA"]

    def test_fecha_y_referencia_de_la_vela_cerrada(
        self,
        alcista: SwingTradingStrategy,
        variante: LibroSombraStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cerradas = velas_alcistas(precio_final=PRECIO)
        anterior = alcista._obtener_historico

        def historico(simbolo: str, **kwargs: Any) -> Optional[pd.DataFrame]:
            if simbolo == "SPY":
                return anterior(simbolo, **kwargs)
            return con_vela_de_hoy(cerradas, cierre=PRECIO * 2)

        monkeypatch.setattr(alcista, "_obtener_historico", historico)

        alcista.actualizar_libro_sombra_variante(panorama_con_cuenta(filas=[candidato()]))

        operacion = variante.operaciones()[0]
        assert operacion.fecha_senal == str(cerradas["date"].iloc[-1].date())
        assert operacion.precio_referencia == pytest.approx(
            float(cerradas["close"].iloc[-1]), abs=1e-4
        )

    def test_la_misma_senal_no_renace(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        fecha = str(velas_alcistas(precio_final=PRECIO)["date"].iloc[-1].date())
        variante.guardar(
            [
                OperacionSombra(
                    simbolo="NVDA",
                    fecha_senal=fecha,
                    senal_utc="2026-10-01T14:00:00+00:00",
                    confluencia=4,
                    precio_referencia=PRECIO,
                    precio_limite=PRECIO * 1.006,
                    stop=110.0,
                    target=160.0,
                    cantidad=10,
                    estado=EstadoSombra.NO_LLENADA.value,
                )
            ]
        )

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == []
        assert len(variante.operaciones()) == 1


class TestLaVarianteLiberaYRegistraComoElBase:
    """Las dos reglas del 27/10/2026 valen igual para la variante.

    Si solo las tuviera el base, los dos libros diferirían en algo más que el
    régimen y el enfriamiento. Detalle en ``test_libro_sombra_enganche.py``.
    """

    def test_no_nace_en_la_vela_de_la_salida(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        from tests.test_libro_sombra_enganche import fecha_de_vela, operacion_terminada

        # Por TARGET, para que el enfriamiento tras stop no sea quien bloquee.
        terminada = operacion_terminada(fecha_cierre=fecha_de_vela(-1))
        terminada.motivo_cierre = MotivoCierreSombra.TARGET.value
        variante.guardar([terminada])

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == []

    def test_nace_en_la_vela_siguiente_a_la_salida(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        from tests.test_libro_sombra_enganche import fecha_de_vela, operacion_terminada

        terminada = operacion_terminada(fecha_cierre=fecha_de_vela(-2))
        terminada.motivo_cierre = MotivoCierreSombra.TARGET.value
        variante.guardar([terminada])

        resultado = alcista.actualizar_libro_sombra_variante(
            panorama_con_cuenta(filas=[candidato()])
        )

        assert resultado["nacidas"] == ["NVDA"]

    def test_registra_el_inicio_de_la_ventana_y_el_atr(
        self, alcista: SwingTradingStrategy, variante: LibroSombraStore
    ) -> None:
        from tests.test_libro_sombra_enganche import fecha_de_vela

        alcista.actualizar_libro_sombra_variante(panorama_con_cuenta(filas=[candidato()]))

        operacion = variante.operaciones()[0]
        assert operacion.inicio_ventana == fecha_de_vela(0)
        assert operacion.atr is not None and operacion.atr > 0
