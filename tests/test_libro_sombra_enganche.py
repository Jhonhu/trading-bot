"""Tests del enganche del libro sombra al panorama y de su almacén en disco.

``test_libro_sombra.py`` cubre la aritmética. Aquí se prueba lo que esa
aritmética no puede saber sola, y que es donde el libro perdería muestra sin que
nadie lo notara:

* Que **una señal por símbolo** a la vez. Sin ese límite, un símbolo que califica
  trece pasadas seguidas crearía trece operaciones idénticas y el libro mediría
  la cadencia del reloj en vez de la estrategia.
* Que el libro **no aplica el tope de 8 posiciones**. Del registro sin tope se
  simula el tope después; del registro con tope no se recuperan las señales
  rechazadas.
* Que el archivo **sobrevive a un reinicio** y que un archivo corrupto no impide
  arrancar: perder la medición es malo, impedir que el bot proteja posiciones
  sería peor.
* Que la medición **no se salta** cuando el panorama decide callarse.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from src.analysis.panorama import EvaluacionMecanica, FilaPanorama, Panorama
from src.backtest.libro_sombra import (
    EstadoSombra,
    LibroSombraStore,
    OperacionSombra,
)
from src.trading.strategy import SwingTradingStrategy
from tests.test_strategy import (
    ClaudeFalso,
    NoticiasFalsas,
    analisis_tecnico_alcista,
    velas_alcistas,
)

PRECIOS = {"NVDA": 120.0, "TTWO": 150.0}


def _resumen_cuenta() -> Any:
    from src.broker.ib_integration import ResumenCuenta

    return ResumenCuenta(
        cuenta="DU1234567",
        patrimonio_liquido=50_000.0,
        efectivo_disponible=45_000.0,
        poder_compra=100_000.0,
        pnl_no_realizado=0.0,
        pnl_realizado_dia=0.0,
        day_trades_restantes=-1,
    )


def panorama_con_cuenta(filas: Any) -> Panorama:
    """Panorama con la cuenta: el libro dimensiona su propia señal CERRADA."""
    return Panorama(filas=filas, resumen_cuenta=_resumen_cuenta())


def velas_bajistas(n: int = 120, precio_final: float = 120.0) -> Any:
    """Espejo de `velas_alcistas`: tendencia a la baja, no califica."""
    alcistas = velas_alcistas(n=n, precio_final=precio_final)
    bajistas = alcistas.copy()
    for columna in ("open", "high", "low", "close"):
        bajistas[columna] = alcistas[columna].values[::-1]
    return bajistas


def con_vela_de_hoy(marco: Any, cierre: float) -> Any:
    """Añade una vela fechada HOY, como la que IB devuelve en sesión."""
    from zoneinfo import ZoneInfo

    import pandas as pd

    from src.timeutils import ahora_mercado

    hoy = pd.Timestamp(ahora_mercado(ZoneInfo("America/New_York")).date())
    fila = {"date": hoy, "open": cierre, "high": cierre, "low": cierre,
            "close": cierre, "volume": 1_000.0}
    return pd.concat([marco, pd.DataFrame([fila])], ignore_index=True)


def cierre_de_senal(simbolo: str = "NVDA") -> float:
    """Cierre de la última vela del histórico doble: la referencia del libro."""
    return float(velas_alcistas(precio_final=PRECIOS.get(simbolo, 120.0))["close"].iloc[-1])


@pytest.fixture
def libro(config: Any) -> LibroSombraStore:
    """Almacén del libro apuntando al directorio temporal."""
    return LibroSombraStore(config.state_path("libro_sombra"))


@pytest.fixture
def strategy(
    config: Any,
    ib: Any,
    position_manager: Any,
    risk_manager: Any,
    journal: Any,
    libro: LibroSombraStore,
    monkeypatch: pytest.MonkeyPatch,
) -> SwingTradingStrategy:
    """Estrategia con dobles y el libro sombra enganchado."""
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
        libro_sombra=libro,
    )
    monkeypatch.setattr(
        estrategia,
        "_analizar_tecnico",
        lambda simbolo: (
            analisis_tecnico_alcista(simbolo, PRECIOS.get(simbolo, 120.0)),
            velas_alcistas(precio_final=PRECIOS.get(simbolo, 120.0)),
        ),
    )
    monkeypatch.setattr(
        estrategia,
        "_obtener_historico",
        # Acepta **kwargs porque el libro sombra pide su propia ventana y
        # tolerancia a símbolos retirados; un doble con firma rígida fallaría
        # por el doble, no por el código.
        lambda simbolo, **kwargs: velas_alcistas(precio_final=PRECIOS.get(simbolo, 120.0)),
    )
    return estrategia


def candidato(**cambios: Any) -> FilaPanorama:
    """Fila con una evaluación mecánica utilizable.

    La `mecanica` es lo que el libro lee; `stop`, `target` y `cantidad` del
    nivel superior son lo que el panorama ENSEÑA. Se pueblan las dos porque en
    producción coinciden cuando no hay posición abierta, y un test que solo
    poblara una escondería el acoplamiento que acabamos de romper.
    """
    mecanica = cambios.pop(
        "mecanica",
        EvaluacionMecanica(
            stop=110.4, target=158.4, cantidad=100, riesgo_usd=960.0, capital_usd=12_000.0
        ),
    )
    base = dict(
        simbolo="NVDA",
        precio=120.0,
        confluencia=4,
        confluencia_minima=3,
        califica=True,
        stop=110.4,
        target=158.4,
        cantidad=100,
        riesgo_usd=960.0,
        capital_usd=12_000.0,
        mecanica=mecanica,
    )
    base.update(cambios)
    return FilaPanorama(**base)


class TestNacenLasSenales:
    """Qué entra al libro y qué no."""

    def test_un_candidato_crea_una_senal_con_su_limite(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore, config: Any
    ) -> None:
        resultado = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        assert resultado["nacidas"] == ["NVDA"]
        operaciones = libro.operaciones()
        assert len(operaciones) == 1

        # La referencia es el CIERRE de la última vela cerrada, no el precio en
        # vivo de la fila (120.0): así lo hace el estudio.
        margen = float(config.interactive_brokers["entry_limit_slippage_delayed_pct"])
        assert cierre_de_senal() != pytest.approx(120.0)
        assert operaciones[0].precio_referencia == pytest.approx(cierre_de_senal(), abs=1e-4)
        assert operaciones[0].precio_limite == pytest.approx(
            cierre_de_senal() * (1 + margen), abs=1e-3
        )
        assert operaciones[0].estado == EstadoSombra.PENDIENTE.value
        assert operaciones[0].cantidad > 0

    def test_un_simbolo_con_operacion_viva_no_crea_otra(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """Es la prevención de apilamiento, vista desde el libro.

        Sin esto, un símbolo que califica trece pasadas seguidas crearía trece
        operaciones idénticas y el libro mediría el reloj, no la estrategia.
        """
        panorama = panorama_con_cuenta(filas=[candidato()])
        strategy.actualizar_libro_sombra(panorama)
        segunda = strategy.actualizar_libro_sombra(panorama)

        assert segunda["nacidas"] == []
        assert len(libro.operaciones()) == 1

    def test_si_la_vela_cerrada_no_califica_no_crea_senal(
        self,
        strategy: SwingTradingStrategy,
        libro: LibroSombraStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Aunque la fila diga que califica: la fila mira la vela a medias."""
        monkeypatch.setattr(
            strategy, "_obtener_historico", lambda simbolo, **kwargs: velas_bajistas()
        )
        strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato(califica=True)]))
        assert libro.operaciones() == []

    def test_si_la_vela_cerrada_califica_nace_aunque_la_fila_no(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """El caso de MSFT del 07/10/2026: 3 en vivo, 4 con la vela cerrada."""
        strategy.actualizar_libro_sombra(
            panorama_con_cuenta(filas=[candidato(califica=False, confluencia=2)])
        )
        assert [op.simbolo for op in libro.operaciones()] == ["NVDA"]

    def test_sin_cuenta_no_se_puede_dimensionar_y_no_nace(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """La misma regla que el panorama: sin patrimonio no hay tamaño."""
        strategy.actualizar_libro_sombra(Panorama(filas=[candidato()]))
        assert libro.operaciones() == []

    def test_si_el_riesgo_bloquea_la_senal_cerrada_no_nace(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """Si el riesgo la bloquea, el bot no la habría tomado.

        El bloqueo sale del dimensionamiento de la señal CERRADA —aquí, una
        cuenta de 100 dólares—, no de `fila.mecanica`, que se calculó sobre
        otro precio.
        """
        from dataclasses import replace

        pobre = replace(_resumen_cuenta(), patrimonio_liquido=100.0,
                        efectivo_disponible=100.0, poder_compra=100.0)
        strategy.actualizar_libro_sombra(Panorama(filas=[candidato()], resumen_cuenta=pobre))
        assert libro.operaciones() == []

    def test_el_libro_no_aplica_el_tope_de_posiciones_simultaneas(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """Registra el superconjunto a propósito.

        Del registro sin tope se puede simular el tope después; del registro con
        tope no se recuperan las señales rechazadas. El tope del bot son 8.
        """
        simbolos = list(strategy.config.simbolos_declarados())
        assert len(simbolos) > 8, "Hacen falta más de 8 símbolos para probar el tope."
        filas = [candidato(simbolo=s) for s in simbolos]
        resultado = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=filas))

        assert len(resultado["nacidas"]) == len(simbolos)
        assert len(libro.operaciones()) == len(simbolos)

    def test_un_simbolo_con_posicion_real_si_genera_senal(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """El defecto del 02/10/2026, y la razón de ser del libro entero.

        El libro leía de `Panorama.candidatos`, que excluye los símbolos con
        posición abierta en la cuenta REAL. Esa posición existe porque el usuario
        la aprobó, así que el libro heredaba justo el sesgo que existe para
        eliminar — y empeoraba con el tiempo: cada entrada aprobada silenciaba
        otro símbolo, hasta medir solo los que el usuario NO operó.

        Si esta prueba se pone roja, el libro vuelve a depender de quién estaba
        despierto.
        """
        con_posicion = candidato(
            hay_posicion=True,
            cantidad_abierta=100,
            precio_entrada=115.0,
            # El panorama ENSEÑA los niveles reales de la posición, no los
            # mecánicos, así que el nivel superior no sirve para el libro.
            stop=105.0,
            target=140.0,
            cantidad=None,
        )
        assert not con_posicion.es_candidato, "La fila debe seguir fuera de los candidatos."

        resultado = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[con_posicion]))

        assert resultado["nacidas"] == ["NVDA"]
        operacion = libro.operaciones()[0]
        # Los niveles registrados son los MECÁNICOS sobre el cierre de la vela
        # de señal, no los de la posición real (105 / 140).
        stop, target = strategy._niveles_mecanicos(
            cierre_de_senal(),
            velas_alcistas(precio_final=120.0),
            strategy.config.risk["stop_and_target"],
        )
        assert operacion.stop == pytest.approx(stop, abs=1e-3)
        assert operacion.target == pytest.approx(target, abs=1e-3)
        assert operacion.stop != pytest.approx(105.0)

    def test_una_senal_viva_del_libro_si_bloquea_la_siguiente(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """El único estado que decide es el del propio libro.

        Complemento del test anterior: se quita la dependencia de la cuenta real
        pero NO el apilamiento, que ahora lo impone el libro por su cuenta.
        """
        con_posicion = candidato(hay_posicion=True, cantidad_abierta=100, cantidad=None)
        strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[con_posicion]))
        segunda = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[con_posicion]))

        assert segunda["nacidas"] == []
        assert len(libro.operaciones()) == 1

    def test_desactivado_no_registra_nada(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore, config: Any
    ) -> None:
        config.risk["libro_sombra"]["enabled"] = False
        try:
            assert strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()])) == {}
            assert libro.operaciones() == []
        finally:
            config.risk["libro_sombra"]["enabled"] = True

    def test_sin_almacen_la_estrategia_funciona_igual(
        self, strategy: SwingTradingStrategy
    ) -> None:
        """El libro es opcional: su ausencia no puede romper nada."""
        strategy.libro_sombra = None
        assert strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()])) == {}


class TestLaVelaDeHoyNoEntraEnLaSenal:
    """Medido el 26/10/2026: 7 de 17 señales nacían de la vela de hoy a medias.

    IB devuelve en sesión la vela del día en curso. El libro la tiene que
    ignorar: la señal es la de la última vela CERRADA, con su fecha y su
    cierre, porque así la ve el estudio contra el que se compara.
    """

    def test_fecha_y_referencia_son_las_de_la_vela_cerrada(
        self,
        strategy: SwingTradingStrategy,
        libro: LibroSombraStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cerradas = velas_alcistas(precio_final=120.0)
        monkeypatch.setattr(
            strategy,
            "_obtener_historico",
            lambda simbolo, **kwargs: con_vela_de_hoy(cerradas, cierre=200.0),
        )

        strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        operacion = libro.operaciones()[0]
        ultima_cerrada = str(cerradas["date"].iloc[-1].date())
        assert operacion.fecha_senal == ultima_cerrada
        assert operacion.precio_referencia == pytest.approx(
            float(cerradas["close"].iloc[-1]), abs=1e-4
        )
        assert operacion.precio_referencia != pytest.approx(200.0)

    def test_la_misma_senal_no_renace_tras_cerrarse(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """Una señal ya registrada para esa vela no vuelve a nacer.

        Hoy no puede cerrarse en el mismo día —su entrada es la vela siguiente—,
        pero si algún día cambiara cómo se resuelve, el libro contaría dos veces
        la misma señal sin que nada lo dijera.
        """
        fecha = str(velas_alcistas(precio_final=120.0)["date"].iloc[-1].date())
        libro.guardar(
            [
                OperacionSombra(
                    simbolo="NVDA",
                    fecha_senal=fecha,
                    senal_utc="2026-10-01T14:00:00+00:00",
                    confluencia=4,
                    precio_referencia=120.0,
                    precio_limite=120.7,
                    stop=110.0,
                    target=160.0,
                    cantidad=10,
                    estado=EstadoSombra.NO_LLENADA.value,
                )
            ]
        )

        resultado = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        assert resultado["nacidas"] == []
        assert len(libro.operaciones()) == 1


def fecha_de_vela(posicion: int) -> str:
    """Fecha de una vela del histórico doble; ``-1`` es la última cerrada."""
    return str(velas_alcistas(precio_final=120.0)["date"].iloc[posicion].date())


def operacion_terminada(fecha_cierre: str, estado: str = EstadoSombra.CERRADA.value) -> OperacionSombra:
    """Una operación de NVDA ya terminada, que nació mucho antes."""
    return OperacionSombra(
        simbolo="NVDA",
        fecha_senal="2026-02-20",
        senal_utc="2026-02-23T14:00:00+00:00",
        confluencia=3,
        precio_referencia=100.0,
        precio_limite=100.6,
        stop=95.0,
        target=120.0,
        cantidad=10,
        estado=estado,
        fecha_cierre=fecha_cierre,
    )


class TestNoReentraAntesQueElGemelo:
    """El gemelo libera el símbolo desde la vela SIGUIENTE a la de salida.

    ``repetir_senales`` hace ``indice_libre_desde = indice_salida + 1``: la vela
    de señal tiene que ser posterior a la de salida, y la entrada, la siguiente.
    Hasta el 27/10/2026 el libro liberaba el símbolo en cuanto la operación
    cerraba, también a media sesión, así que podía nacer una señal en la vela de
    la salida —o en la anterior, si cerró hoy— con la entrada pegada a la
    salida: una operación que el estudio no tiene nunca. Se encontró leyendo el
    código para la parte B de la reconciliación, antes de que ocurriera.

    Una NO llenada no bloquea: el gemelo hace ``continue`` sin mover
    ``indice_libre_desde``, y la vela de la entrada que no llenó puede dar señal.
    """

    def test_no_nace_en_la_vela_de_la_salida(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        libro.guardar([operacion_terminada(fecha_cierre=fecha_de_vela(-1))])

        resultado = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        assert resultado["nacidas"] == []

    def test_no_nace_en_la_vela_anterior_a_una_salida_de_hoy(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """Cerró hoy a media sesión: la vela de señal (ayer) es anterior a la salida."""
        from zoneinfo import ZoneInfo

        from src.timeutils import ahora_mercado

        hoy = str(ahora_mercado(ZoneInfo("America/New_York")).date())
        libro.guardar([operacion_terminada(fecha_cierre=hoy)])

        resultado = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        assert resultado["nacidas"] == []

    def test_nace_en_la_vela_siguiente_a_la_salida(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """La otra mitad: si esto se pone rojo, el bloqueo se pasó de largo."""
        libro.guardar([operacion_terminada(fecha_cierre=fecha_de_vela(-2))])

        resultado = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        assert resultado["nacidas"] == ["NVDA"]

    def test_una_no_llenada_no_bloquea_la_vela_de_su_entrada(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        libro.guardar(
            [operacion_terminada(fecha_cierre=fecha_de_vela(-1), estado=EstadoSombra.NO_LLENADA.value)]
        )

        resultado = strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        assert resultado["nacidas"] == ["NVDA"]


class TestLaSenalGuardaSuVentana:
    """Lo que la parte B necesita para rehacer stop y target a ±0,001.

    Medido el 27/10/2026: empezar la ventana de 6 M una sesión más tarde mueve el
    stop hasta 0,0049 (CAT), y la caché solo guarda el ÚLTIMO marco de cada
    clave. Sin el inicio registrado, el respaldo del domingo no puede rehacer el
    ATR que usó el bot el martes.
    """

    def test_registra_el_inicio_de_la_ventana(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        assert libro.operaciones()[0].inicio_ventana == fecha_de_vela(0)

    def test_el_atr_registrado_es_el_de_la_vela_cerrada_y_da_los_niveles(
        self,
        strategy: SwingTradingStrategy,
        libro: LibroSombraStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Con la vela de hoy desmesurada: si entrara en el ATR, se notaría."""
        from src.analysis.panorama import calcular_niveles_mecanicos
        from src.analysis.technical import calcular_atr

        cerradas = velas_alcistas(precio_final=120.0)
        monkeypatch.setattr(
            strategy,
            "_obtener_historico",
            lambda simbolo, **kwargs: con_vela_de_hoy(cerradas, cierre=200.0),
        )

        strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[candidato()]))

        operacion = libro.operaciones()[0]
        assert operacion.atr == pytest.approx(float(calcular_atr(cerradas, 14).iloc[-1]), rel=1e-12)
        limites = strategy.config.risk["stop_and_target"]
        stop, target = calcular_niveles_mecanicos(
            precio_entrada=float(cerradas["close"].iloc[-1]),
            atr=float(operacion.atr),
            multiplo_atr=float(limites["atr_stop_multiple"]),
            distancia_minima_pct=float(limites["min_stop_distance_pct"]),
            distancia_maxima_pct=float(limites["max_stop_distance_pct"]),
            ratio_riesgo_beneficio=float(limites["min_risk_reward_ratio"]),
        )
        assert operacion.stop == pytest.approx(stop, abs=1e-4)
        assert operacion.target == pytest.approx(target, abs=1e-4)

    def test_un_registro_anterior_sin_los_campos_se_sigue_leyendo(self) -> None:
        """Las señales nacidas antes del 27/10/2026 no tienen ventana: quedan en ``None``."""
        detalle = operacion_terminada(fecha_cierre="2026-03-02").como_detalle()
        del detalle["inicio_ventana"], detalle["atr"]

        leida = OperacionSombra.desde_detalle(detalle)

        assert leida.inicio_ventana is None and leida.atr is None


class TestLaEstrategiaPasaLaFechaDeHoy:
    """El cableado del guardia contra la vela incompleta.

    `avanzar` sabe protegerse, pero solo si la estrategia le dice qué día es.
    Sin este test, quitar ese argumento dejaba las 16 pruebas del enganche en
    verde y el llenado volvía a decidirse sobre un minuto de sesión.
    """

    def test_el_llenado_no_se_decide_sobre_la_sesion_en_curso(
        self,
        config: Any,
        strategy: SwingTradingStrategy,
        libro: LibroSombraStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import pandas as pd
        from src.backtest.libro_sombra import EstadoSombra, OperacionSombra
        from src.timeutils import ahora_mercado

        hoy = ahora_mercado(config.market_timezone).date()
        ayer = hoy - pd.Timedelta(days=1)

        # Dos velas: la de la señal (ayer) y la de HOY, que abre muy por encima
        # del límite y todavía no ha bajado.
        marco = pd.DataFrame(
            {
                "date": [pd.Timestamp(ayer), pd.Timestamp(hoy)],
                "open": [100.0, 140.0],
                "high": [101.0, 141.0],
                "low": [99.0, 139.0],
                "close": [100.5, 140.5],
                "volume": [1_000_000.0, 1_000_000.0],
            }
        )
        monkeypatch.setattr(
            strategy, "_obtener_historico", lambda simbolo, **kwargs: marco
        )

        libro.guardar(
            [
                OperacionSombra(
                    simbolo="NVDA",
                    fecha_senal=str(ayer),
                    senal_utc="2026-10-02T13:35:00+00:00",
                    confluencia=4,
                    precio_referencia=100.0,
                    precio_limite=100.6,
                    stop=92.0,
                    target=124.0,
                    cantidad=100,
                )
            ]
        )

        strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[]))

        assert libro.operaciones()[0].estado == EstadoSombra.PENDIENTE.value, (
            "El llenado se decidió sobre la vela de hoy, que está incompleta. "
            "El veredicto es permanente."
        )


class TestElLibroSobreviveAlUniverso:
    """Dos defectos encontrados el 05/10/2026 al bajar el universo a 8 símbolos.

    Los dos borraban medición en silencio, que es la peor forma de fallar para
    algo cuyo único trabajo es medir.
    """

    def test_pide_una_ventana_mas_larga_que_el_panorama(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore, config: Any
    ) -> None:
        """Con la ventana estándar las operaciones largas no se resuelven NUNCA.

        El panorama usa 6 meses, ~126 velas. Una operación de más de 126
        sesiones pierde su vela de entrada de esa ventana y queda abierta para
        siempre. Con p90 de 122 sesiones eso dejaría sin resolver ~10% de las
        operaciones, y con ratio 4:1 las largas son desproporcionadamente las
        GANADORAS: llegar al target tarda más que saltar el stop.

        Un sesgo que subestima la estrategia justo en lo que más importa.
        """
        pedidos: list = []

        def espiar(simbolo: str, **kwargs: Any):
            pedidos.append(kwargs)
            return velas_alcistas()

        strategy._obtener_historico = espiar  # type: ignore[assignment]
        libro.guardar(
            [
                OperacionSombra(
                    simbolo="NVDA",
                    fecha_senal="2026-10-02",
                    senal_utc="2026-10-02T13:35:00+00:00",
                    confluencia=4,
                    precio_referencia=120.0,
                    precio_limite=120.72,
                    stop=110.4,
                    target=158.4,
                    cantidad=100,
                )
            ]
        )

        strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[]))

        assert pedidos, "El libro no pidió histórico para avanzar."
        esperada = config.risk["libro_sombra"]["history_duration"]
        assert pedidos[0]["duracion_minima"] == esperada
        assert esperada != "6 M", (
            "La ventana del libro no puede ser la del panorama: el plazo máximo "
            "de 250 sesiones no cabe en 126 velas."
        )

    def test_avanza_un_simbolo_que_salio_del_universo(
        self, strategy: SwingTradingStrategy, libro: LibroSombraStore
    ) -> None:
        """Sacar un símbolo del YAML no puede parar el libro entero.

        `_obtener_historico` llama a `symbol_config`, que LANZA si el símbolo no
        está declarado. Esa excepción la captura `main`, así que el bot
        sobrevive — pero el libro deja de avanzar TODAS sus operaciones en cada
        pasada, mientras exista una huérfana. Podrían ser meses.
        """
        pedidos: list = []

        def espiar(simbolo: str, **kwargs: Any):
            pedidos.append((simbolo, kwargs.get("permitir_no_declarado")))
            return velas_alcistas()

        strategy._obtener_historico = espiar  # type: ignore[assignment]
        libro.guardar(
            [
                OperacionSombra(
                    simbolo="AMD",  # supongamos que ya no está en el universo
                    fecha_senal="2026-10-02",
                    senal_utc="2026-10-02T13:35:00+00:00",
                    confluencia=3,
                    precio_referencia=633.49,
                    precio_limite=637.29,
                    stop=585.92,
                    target=823.76,
                    cantidad=102,
                )
            ]
        )

        strategy.actualizar_libro_sombra(panorama_con_cuenta(filas=[]))

        assert ("AMD", True) in pedidos, (
            "El libro no pidió tolerancia para un símbolo retirado. Sacar un "
            "símbolo del YAML con una operación viva pararía la medición entera."
        )


class TestElAlmacen:
    """El libro vive meses en disco; tiene que aguantar."""

    def test_sobrevive_a_un_reinicio(self, config: Any, libro: LibroSombraStore) -> None:
        operacion = OperacionSombra(
            simbolo="NVDA",
            fecha_senal="2026-10-01",
            senal_utc="2026-10-01T13:35:00+00:00",
            confluencia=4,
            precio_referencia=120.0,
            precio_limite=120.72,
            stop=110.4,
            target=158.4,
            cantidad=100,
        )
        libro.guardar([operacion])

        otro = LibroSombraStore(config.state_path("libro_sombra"))
        assert otro.operaciones() == [operacion]

    def test_el_archivo_lleva_un_resumen_legible(
        self, config: Any, libro: LibroSombraStore
    ) -> None:
        """Para poder mirar el estado sin correr ningún script."""
        libro.guardar(
            [
                OperacionSombra(
                    simbolo="NVDA",
                    fecha_senal="2026-10-01",
                    senal_utc="2026-10-01T13:35:00+00:00",
                    confluencia=4,
                    precio_referencia=120.0,
                    precio_limite=120.72,
                    stop=110.4,
                    target=158.4,
                    cantidad=100,
                )
            ]
        )

        contenido = json.loads(config.state_path("libro_sombra").read_text(encoding="utf-8"))
        assert contenido["resumen"]["total"] == 1
        assert contenido["resumen"]["pendientes"] == 1
        assert contenido["actualizado_utc"]

    def test_un_archivo_corrupto_no_impide_arrancar(
        self, config: Any, libro: LibroSombraStore
    ) -> None:
        """Perder la medición es malo; impedir que el bot proteja posiciones
        abiertas sería peor."""
        config.state_path("libro_sombra").write_text("{no es json", encoding="utf-8")

        assert libro.operaciones() == []

    def test_una_operacion_ilegible_no_tira_el_libro_entero(
        self, config: Any, libro: LibroSombraStore
    ) -> None:
        """Tirar meses de muestra por una fila mala sería desproporcionado."""
        config.state_path("libro_sombra").write_text(
            json.dumps(
                {
                    "operaciones": [
                        {"basura": True},
                        {
                            "simbolo": "NVDA",
                            "fecha_senal": "2026-10-01",
                            "senal_utc": "2026-10-01T13:35:00+00:00",
                            "confluencia": 4,
                            "precio_referencia": 120.0,
                            "precio_limite": 120.72,
                            "stop": 110.4,
                            "target": 158.4,
                            "cantidad": 100,
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )

        operaciones = libro.operaciones()
        assert len(operaciones) == 1
        assert operaciones[0].simbolo == "NVDA"

    def test_simbolos_con_operacion_viva(self, libro: LibroSombraStore) -> None:
        def op(simbolo: str, estado: str) -> OperacionSombra:
            return OperacionSombra(
                simbolo=simbolo,
                fecha_senal="2026-10-01",
                senal_utc="2026-10-01T13:35:00+00:00",
                confluencia=4,
                precio_referencia=120.0,
                precio_limite=120.72,
                stop=110.4,
                target=158.4,
                cantidad=100,
                estado=estado,
            )

        libro.guardar(
            [
                op("VIVA", EstadoSombra.ABIERTA.value),
                op("PEND", EstadoSombra.PENDIENTE.value),
                op("CERR", EstadoSombra.CERRADA.value),
                op("NOLL", EstadoSombra.NO_LLENADA.value),
            ]
        )

        assert libro.simbolos_con_operacion_viva() == {"VIVA", "PEND"}


class TestLaMedicionNoSeSalta:
    """El hueco de muestra más fácil de introducir sin notarlo."""

    def test_se_actualiza_aunque_el_panorama_no_se_envie(
        self, estado: Any, config: Any
    ) -> None:
        """El envío depende de que algo cambie y de un suelo de cadencia.

        Atar la medición a eso dejaría huecos justo en las sesiones tranquilas,
        que son la mayoría.
        """
        from src.main import TradingBot
        from tests.test_panorama_envio import BotFalso, fila

        bot = BotFalso(panorama_con_cuenta(filas=[fila()]), estado)
        llamadas: list = []
        bot.strategy.actualizar_libro_sombra = lambda panorama: llamadas.append(panorama)

        bot.enviar_panorama()  # primera: envía
        bot.enviar_panorama()  # segunda: "sin cambios", no envía

        assert len(bot.telegram.panoramas) == 1, "La segunda pasada no debía enviar."
        assert len(llamadas) == 2, (
            "El libro sombra solo se actualizó en la pasada que envió. Las sesiones "
            "tranquilas quedarían sin muestra."
        )

    def test_un_fallo_del_libro_no_deja_al_usuario_sin_panorama(
        self, estado: Any
    ) -> None:
        """El libro es medición, no operación."""
        from tests.test_panorama_envio import BotFalso, fila

        def explotar(panorama: Any) -> None:
            raise RuntimeError("disco lleno")

        bot = BotFalso(panorama_con_cuenta(filas=[fila()]), estado)
        bot.strategy.actualizar_libro_sombra = explotar

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1
