"""Tests de la estrategia de swing trading.

El test central de este archivo es la **prevención de apilamiento**: que un
símbolo con posición ya abierta NUNCA produzca una recomendación de entrada
nueva, ni en el ciclo del viernes ni en el del lunes.

No es un caso raro: en swing trading lo normal es que una posición abierta el
viernes siga abierta el lunes. Si el ciclo del lunes generara una segunda
entrada, se duplicaría la exposición sobre el mismo factor de riesgo y el
límite del 2% por operación quedaría roto en silencio.
"""

from __future__ import annotations

from datetime import date
from typing import Any, List, Optional

import numpy as np
import pandas as pd
import pytest

from src.ai.claude_analyzer import AnalisisIA, EstadoRespuesta, RespuestaIA
from src.analysis.news import ResumenNoticias
from src.trading.state_store import PosicionManual, TipoRecomendacion
from src.trading.strategy import Ciclo, SwingTradingStrategy

FECHA = date(2026, 7, 27)


def velas_alcistas(n: int = 120, precio_final: float = 120.0) -> pd.DataFrame:
    """Genera un histórico sintético con tendencia alcista.

    Args:
        n: Número de velas.
        precio_final: Precio de cierre de la última vela.

    Returns:
        DataFrame con las columnas que espera el analizador técnico.
    """
    base = np.linspace(precio_final * 0.75, precio_final, n)
    ruido = np.sin(np.linspace(0, 12, n)) * 0.6
    cierres = base + ruido

    return pd.DataFrame(
        {
            "date": pd.date_range("2026-02-01", periods=n, freq="D"),
            "open": cierres - 0.4,
            "high": cierres + 1.0,
            "low": cierres - 1.0,
            "close": cierres,
            "volume": np.full(n, 40_000_000.0),
        }
    )


def analisis_tecnico_alcista(simbolo: str, precio: float) -> Any:
    """Construye un análisis técnico controlado con 4 indicadores alcistas.

    Los tests de esta suite comprueban la **lógica de la estrategia**, no la
    aritmética de los indicadores: esa tiene su propio archivo
    (``test_technical.py``). Fijar el resultado técnico aquí evita que un test
    de prevención de apilamiento falle por el desfase de una media móvil sobre
    datos sintéticos, que sería un fallo sin ninguna relación con lo que se
    pretende verificar.

    Args:
        simbolo: Ticker.
        precio: Precio actual a reportar.

    Returns:
        Un ``AnalisisTecnico`` con confluencia suficiente.
    """
    from src.analysis.technical import AnalisisTecnico, LecturaIndicador, Señal

    lecturas = [
        LecturaIndicador("rsi", Señal.ALCISTA.value, 58.0, "RSI subiendo por encima de 50."),
        LecturaIndicador("medias_moviles", Señal.ALCISTA.value, 1.5, "Cruce dorado reciente."),
        LecturaIndicador("macd", Señal.ALCISTA.value, 0.4, "Histograma positivo y creciendo."),
        LecturaIndicador("bollinger", Señal.ALCISTA.value, 0.65, "Precio sobre la banda media."),
        LecturaIndicador("volumen", Señal.NEUTRAL.value, 1.1, "Volumen en línea con el promedio."),
    ]

    return AnalisisTecnico(
        simbolo=simbolo,
        precio_actual=precio,
        cierre_previo=precio * 0.995,
        cambio_pct=0.5,
        lecturas=lecturas,
        indicadores_alcistas=4,
        indicadores_bajistas=0,
        confluencia_suficiente=True,
        velas_analizadas=120,
    )


class NoticiasFalsas:
    """Doble del analizador de noticias que nunca falla ni gasta cuota."""

    def __init__(self, hay_criticas: bool = False) -> None:
        """Inicializa el doble."""
        self.hay_criticas = hay_criticas
        self.consultas: List[str] = []

    def obtener_noticias(self, simbolo: str, **kwargs: Any) -> ResumenNoticias:
        """Devuelve un resumen vacío."""
        self.consultas.append(simbolo)
        return ResumenNoticias(simbolo=simbolo, hay_criticas=self.hay_criticas)

    def registro_pasivo_fin_de_semana(self, simbolos: List[str]) -> dict:
        """Devuelve resúmenes vacíos por símbolo."""
        return {s: ResumenNoticias(simbolo=s) for s in simbolos}


class ClaudeFalso:
    """Doble del cliente de Claude con respuesta configurable."""

    def __init__(
        self,
        accion: str = "COMPRAR",
        tipo: str = "nueva_entrada",
        stop: Optional[float] = 114.0,
        target: Optional[float] = 144.0,
        exitosa: bool = True,
    ) -> None:
        """Inicializa el doble con la respuesta que devolverá."""
        self.accion = accion
        self.tipo = tipo
        self.stop = stop
        self.target = target
        self.exitosa = exitosa
        self.llamadas: List[dict] = []

    def analizar(
        self, contexto: dict, tipo_llamada: Any, tipo_analisis: str, instrucciones_extra: str = ""
    ) -> RespuestaIA:
        """Registra la llamada y devuelve la respuesta configurada."""
        self.llamadas.append({"contexto": contexto, "tipo_analisis": tipo_analisis})

        if not self.exitosa:
            return RespuestaIA(
                estado=EstadoRespuesta.TIMEOUT.value, mensaje="timeout simulado"
            )

        simbolo = contexto["simbolos"][0]["simbolo"]
        return RespuestaIA(
            estado=EstadoRespuesta.OK.value,
            modelo_usado="claude-opus-5",
            analisis=[
                AnalisisIA(
                    simbolo=simbolo,
                    tipo=self.tipo,
                    accion=self.accion,
                    confianza=0.85,
                    stop_loss=self.stop,
                    profit_target=self.target,
                    indicadores_a_favor=4,
                    requiere_escalamiento=False,
                    razonamiento="Confluencia técnica sólida.",
                )
            ],
        )

    def analizar_con_escalamiento(self, contexto: dict, tipo_analisis: str) -> RespuestaIA:
        """Delegación simple al método principal."""
        return self.analizar(contexto, None, tipo_analisis)


@pytest.fixture
def claude_falso() -> ClaudeFalso:
    """Doble de Claude que recomienda comprar."""
    return ClaudeFalso()


@pytest.fixture
def strategy(
    config: Any,
    ib: Any,
    position_manager: Any,
    risk_manager: Any,
    journal: Any,
    claude_falso: ClaudeFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> SwingTradingStrategy:
    """Estrategia completa con dobles de Claude, noticias y datos de mercado."""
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
        claude=claude_falso,
        journal=journal,
        cache=Cache(config.state_path("cache_directory")),
    )

    precios = {"NVDA": 120.0, "TTWO": 150.0}
    monkeypatch.setattr(
        estrategia,
        "_obtener_historico",
        lambda simbolo, **kwargs: velas_alcistas(precio_final=precios.get(simbolo, 120.0)),
    )
    monkeypatch.setattr(
        estrategia,
        "_analizar_tecnico",
        lambda simbolo: (
            analisis_tecnico_alcista(simbolo, precios.get(simbolo, 120.0)),
            velas_alcistas(precio_final=precios.get(simbolo, 120.0)),
        ),
    )
    return estrategia


# ===========================================================================
# Prevención de apilamiento — el test central
# ===========================================================================
class TestPrevencionDeApilamiento:
    """Un símbolo con posición abierta nunca produce una entrada nueva."""

    @pytest.mark.parametrize(
        "ciclo", [Ciclo.VIERNES_PREANALISIS, Ciclo.LUNES_PREMARKET]
    )
    def test_sin_posicion_genera_entrada_nueva(
        self, strategy: SwingTradingStrategy, resumen_cuenta: Any, ciclo: str
    ) -> None:
        """Sin posición abierta, ambos ciclos sí generan una entrada."""
        resultado = strategy.ejecutar_ciclo_de_entrada("NVDA", ciclo, resumen_cuenta, FECHA)

        assert resultado.genero_recomendacion
        assert resultado.recomendacion.tipo == TipoRecomendacion.NUEVA_ENTRADA.value
        assert resultado.recomendacion.ejecutable

    @pytest.mark.parametrize(
        "ciclo", [Ciclo.VIERNES_PREANALISIS, Ciclo.LUNES_PREMARKET]
    )
    def test_con_posicion_en_ib_genera_estado_actual(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        claude_falso: ClaudeFalso,
        resumen_cuenta: Any,
        ciclo: str,
    ) -> None:
        """Con posición abierta en IB, la recomendación es informativa.

        Se comprueba en LOS DOS ciclos: es perfectamente normal que una
        posición abierta el viernes siga abierta el lunes.
        """
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 118.0)]
        claude_falso.tipo = "estado_actual"
        claude_falso.accion = "MANTENER"

        resultado = strategy.ejecutar_ciclo_de_entrada("NVDA", ciclo, resumen_cuenta, FECHA)

        assert resultado.genero_recomendacion
        assert resultado.recomendacion.tipo == TipoRecomendacion.ESTADO_ACTUAL.value
        assert not resultado.recomendacion.ejecutable, (
            "Una recomendación de estado actual jamás debe poder ejecutarse con /execute."
        )
        assert resultado.recomendacion.cantidad == 0

    def test_se_le_pide_a_claude_el_analisis_correcto(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        claude_falso: ClaudeFalso,
        resumen_cuenta: Any,
    ) -> None:
        """Con posición abierta se pide 'mantener o ajustar', no 'nueva entrada'."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 118.0)]
        claude_falso.tipo = "estado_actual"
        claude_falso.accion = "MANTENER"

        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )

        assert claude_falso.llamadas[0]["tipo_analisis"] == "mantener_o_ajustar"

    def test_posicion_manual_tambien_previene_el_apilamiento(
        self,
        strategy: SwingTradingStrategy,
        estado: Any,
        claude_falso: ClaudeFalso,
        resumen_cuenta: Any,
    ) -> None:
        """Una posición de TTWO registrada a mano cuenta igual que una de IB."""
        from src.timeutils import a_iso_utc, ahora_utc

        estado.registrar_posicion_manual(
            PosicionManual("TTWO", 20, 150.0, a_iso_utc(ahora_utc()))
        )
        claude_falso.tipo = "estado_actual"
        claude_falso.accion = "MANTENER"

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "TTWO", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert resultado.recomendacion.tipo == TipoRecomendacion.ESTADO_ACTUAL.value

    def test_el_informe_incluye_el_pnl_no_realizado(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        claude_falso: ClaudeFalso,
        resumen_cuenta: Any,
    ) -> None:
        """El estado actual informa P&L y distancia a los niveles."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 110.0)]
        claude_falso.tipo = "estado_actual"
        claude_falso.accion = "MANTENER"

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )

        assert "P&L no realizado" in resultado.recomendacion.razonamiento


# ===========================================================================
# Modo de ejecución por símbolo
# ===========================================================================
def test_un_simbolo_de_solo_sugerencia_nunca_es_ejecutable(
    strategy: SwingTradingStrategy, resumen_cuenta: Any, config: Any
) -> None:
    """Una entrada en modo manual se sugiere pero nunca se marca ejecutable.

    El modo se fija aquí en vez de apoyarse en que TTWO lo tenga: TTWO pasó a
    ejecutarse por el bot el 28/09/2026 y este test se habría quedado sin
    cobertura por un cambio de configuración, no de código.
    """
    config.symbols_detail["symbols"]["TTWO"]["execution_mode"] = "manual_suggestion_only"
    strategy.claude.stop = 142.0
    strategy.claude.target = 182.0

    resultado = strategy.ejecutar_ciclo_de_entrada(
        "TTWO", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
    )

    assert resultado.genero_recomendacion
    assert not resultado.recomendacion.ejecutable, (
        "En modo 'manual_suggestion_only', marcarla como ejecutable permitiría "
        "que /execute intentara enviarla a IB."
    )
    assert "broker secundario" in resultado.recomendacion.razonamiento


# ===========================================================================
# Validaciones del sistema por encima del criterio de Claude
# ===========================================================================
class TestLosNivelesSonMecanicos:
    """Claude decide QUÉ comprar; el stop y el target los pone la regla validada.

    **Decidido el 24/10/2026.** En las 4 propuestas registradas Claude puso el
    stop a ~0,85 ATR —dentro del rango diario— con el R:B pegado al mínimo.
    Simulado contra los 2 ATR validados: dos tercios menos de ventaja por
    operación, cinco veces más huecos, y una caída que hacía saltar el freno del
    20%. La medición está en `config/risk_config.yaml`, junto a
    `niveles_de_entrada`.
    """

    def _limites(self, config: Any) -> dict:
        return config.risk.get("stop_and_target", {})

    def test_la_fuente_por_omision_es_la_mecanica(self, config: Any) -> None:
        """Lo que rompe si falla: produccion vuelve a ejecutar los niveles de Claude."""
        assert self._limites(config).get("niveles_de_entrada") == "mecanicos"

    def test_la_orden_lleva_los_niveles_MECANICOS_y_no_los_de_Claude(
        self, strategy: SwingTradingStrategy, resumen_cuenta: Any, config: Any
    ) -> None:
        """LA DISCRIMINACIÓN. Claude propone 114/144; la orden tiene que llevar otros.

        Si esta prueba pasara con los niveles de Claude, no distinguiría nada: por
        eso se comprueba contra el cálculo mecánico Y contra lo que propuso Claude.
        """
        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )
        recomendacion = resultado.recomendacion
        esperado = strategy._niveles_mecanicos(
            recomendacion.precio_referencia,
            velas_alcistas(precio_final=120.0),
            self._limites(config),
        )

        assert resultado.genero_recomendacion
        assert esperado is not None
        assert recomendacion.stop_loss == pytest.approx(esperado[0])
        assert recomendacion.profit_target == pytest.approx(esperado[1])
        assert recomendacion.stop_loss != pytest.approx(114.0)
        assert recomendacion.profit_target != pytest.approx(144.0)

    def test_el_panorama_y_la_entrada_comparten_la_regla(
        self, strategy: SwingTradingStrategy, resumen_cuenta: Any, config: Any
    ) -> None:
        """Un solo cálculo para los dos: el libro sombra mide lo que se ejecuta.

        Si un día se separan, el libro sombra mediría una estrategia y produccion
        ejecutaría otra — exactamente la brecha que este cambio cierra.
        """
        velas = velas_alcistas(precio_final=120.0)
        tecnico = analisis_tecnico_alcista("NVDA", 120.0)
        limites = self._limites(config)

        mecanica = strategy._evaluacion_mecanica(
            "NVDA", 120.0, velas, tecnico, resumen_cuenta, limites
        )
        directo = strategy._niveles_mecanicos(120.0, velas, limites)

        assert directo is not None
        assert mecanica.stop == pytest.approx(directo[0])
        assert mecanica.target == pytest.approx(directo[1])

    def test_una_propuesta_absurda_de_Claude_no_bloquea_pero_queda_registrada(
        self,
        strategy: SwingTradingStrategy,
        claude_falso: ClaudeFalso,
        journal: Any,
        resumen_cuenta: Any,
    ) -> None:
        """Sus niveles ya no se ejecutan, así que no deciden nada — pero se guardan.

        La barra pareada de M-47 (docs/MEDICIONES.md) compara los niveles de Claude contra
        los mecánicos de la misma señal. Sin este registro no se podría medir
        nunca.
        """
        from src.compliance.trade_journal import TipoEvento

        claude_falso.stop = 96.0  # 20% por debajo: fuera de la banda
        claude_falso.target = 180.0

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )
        detalle = journal.eventos(tipos=[TipoEvento.ANALISIS_DE_ENTRADA])[0].detalle

        assert resultado.genero_recomendacion
        assert detalle["fuente_niveles"] == "mecanicos"
        assert detalle["stop_claude"] == pytest.approx(96.0)
        assert detalle["target_claude"] == pytest.approx(180.0)
        assert detalle["stop_loss"] != pytest.approx(96.0)

    def test_sin_historico_se_BLOQUEA_y_no_cae_a_los_niveles_de_Claude(
        self,
        strategy: SwingTradingStrategy,
        resumen_cuenta: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """LA OTRA MITAD. Sin ATR no hay niveles mecánicos, y entonces no se entra.

        Caer en silencio a los niveles de Claude sería ejecutar justo la
        estrategia que se midió peor, en el momento en que falta un dato.
        """
        monkeypatch.setattr(
            strategy,
            "_analizar_tecnico",
            lambda simbolo: (analisis_tecnico_alcista(simbolo, 120.0), None),
        )

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert not resultado.genero_recomendacion
        assert any("niveles mecánicos" in b for b in resultado.bloqueos)

    def test_una_fuente_desconocida_falla_hacia_lo_validado(
        self,
        strategy: SwingTradingStrategy,
        resumen_cuenta: Any,
        config: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Un error tipográfico en el YAML no puede reactivar los niveles de Claude."""
        monkeypatch.setitem(config.risk["stop_and_target"], "niveles_de_entrada", "clade")

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert resultado.detalle["fuente_niveles"] == "mecanicos"
        assert resultado.recomendacion.stop_loss != pytest.approx(114.0)

    def test_la_fuente_claude_restaura_el_comportamiento_anterior(
        self,
        strategy: SwingTradingStrategy,
        resumen_cuenta: Any,
        config: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Reversible sin tocar código: "claude" vuelve a ejecutar sus niveles."""
        monkeypatch.setitem(config.risk["stop_and_target"], "niveles_de_entrada", "claude")

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert resultado.recomendacion.stop_loss == pytest.approx(114.0)
        assert resultado.recomendacion.profit_target == pytest.approx(144.0)

    def test_el_mensaje_dice_que_niveles_lleva_la_orden(
        self, strategy: SwingTradingStrategy, resumen_cuenta: Any
    ) -> None:
        """El razonamiento de Claude puede citar SUS niveles; la orden lleva otros.

        Sin esta línea el usuario leería un stop en el texto y vería otro en IB.
        """
        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert "Niveles MECÁNICOS" in resultado.recomendacion.razonamiento
        assert "no se usan" in resultado.recomendacion.razonamiento


class TestValidacionesDelSistema:
    """El sistema puede rechazar lo que Claude recomienda, nunca al revés."""

    def test_rechaza_niveles_fuera_de_los_limites(
        self,
        strategy: SwingTradingStrategy,
        claude_falso: ClaudeFalso,
        resumen_cuenta: Any,
        config: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Con la fuente `claude`, un stop propuesto al 20% se descarta entero.

        Desde el 24/10/2026 la fuente por omisión es la mecánica y los niveles
        de Claude no se ejecutan, así que esta garantía solo tiene sentido
        cuando se restaura la fuente anterior. Ahí sigue valiendo: el sistema
        rechaza, nunca ajusta.
        """
        monkeypatch.setitem(config.risk["stop_and_target"], "niveles_de_entrada", "claude")
        claude_falso.stop = 96.0  # 20% por debajo
        claude_falso.target = 180.0

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert not resultado.genero_recomendacion
        assert resultado.bloqueos

    def test_accion_distinta_de_comprar_no_genera_entrada(
        self, strategy: SwingTradingStrategy, claude_falso: ClaudeFalso, resumen_cuenta: Any
    ) -> None:
        """Si Claude dice ESPERAR, no hay recomendación de entrada."""
        claude_falso.accion = "ESPERAR"

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert not resultado.genero_recomendacion
        assert "no sugiere entrada" in resultado.motivo_sin_recomendacion

    def test_fallo_de_claude_no_produce_recomendacion(
        self, strategy: SwingTradingStrategy, claude_falso: ClaudeFalso, resumen_cuenta: Any
    ) -> None:
        """Un timeout se trata como 'sin señal', nunca se opera con datos a medias."""
        claude_falso.exitosa = False

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert not resultado.genero_recomendacion
        assert "Claude" in resultado.motivo_sin_recomendacion

    def test_sin_datos_de_cuenta_no_genera_entrada(
        self, strategy: SwingTradingStrategy
    ) -> None:
        """Sin patrimonio no se puede dimensionar, así que no se recomienda nada."""
        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, None, FECHA
        )

        assert not resultado.genero_recomendacion


# ===========================================================================
# Instrumento halted
# ===========================================================================
class TestInstrumentoHalted:
    """El halt se comprueba antes de gastar una llamada a Claude."""

    def test_no_genera_entrada_si_esta_halted(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        claude_falso: ClaudeFalso,
        resumen_cuenta: Any,
    ) -> None:
        """Sin posición abierta y con halt, el ciclo se aborta."""
        ib_falso.halted = 1.0

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert not resultado.genero_recomendacion
        assert any("halted" in b for b in resultado.bloqueos)

    def test_no_gasta_presupuesto_de_claude(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        claude_falso: ClaudeFalso,
        resumen_cuenta: Any,
    ) -> None:
        """No tiene sentido pagar un análisis de algo que no se puede negociar."""
        ib_falso.halted = 1.0

        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert claude_falso.llamadas == []

    def test_con_posicion_abierta_el_ciclo_continua(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        claude_falso: ClaudeFalso,
        resumen_cuenta: Any,
    ) -> None:
        """Con posición abierta sí se informa: el halt es contexto relevante.

        Abortar dejaría al usuario sin saber cómo va su posición justo cuando
        algo inusual está pasando con el instrumento.
        """
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 118.0)]
        ib_falso.halted = 1.0
        claude_falso.tipo = "estado_actual"
        claude_falso.accion = "MANTENER"

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )

        assert resultado.genero_recomendacion
        assert any("halted" in a for a in resultado.advertencias)
        assert any("GTC" in a for a in resultado.advertencias)

    def test_el_bloqueo_se_deduplica_entre_ciclos(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        resumen_cuenta: Any,
    ) -> None:
        """Una suspensión larga no repite el aviso cada lunes y cada viernes."""
        ib_falso.halted = 1.0

        primero = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )
        segundo = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )

        assert primero.detalle["notificar"] is True
        assert segundo.detalle["notificar"] is False, (
            "El bloqueo sigue aplicándose, pero el aviso ya se dio en la transición."
        )
        assert not segundo.genero_recomendacion, "Deduplicar el aviso no es dejar de bloquear"


# ===========================================================================
# Monitoreo de posiciones durante un halt
# ===========================================================================
class TestMonitoreoConHalt:
    """El hueco que motivó todo esto: silencio con posición abierta.

    Durante un halt el precio está congelado, así que el filtro local concluye
    "nada relevante cambió" y no llama a Claude. Sin un muestreo explícito de
    halt, el usuario no se enteraría de que su posición está inmovilizada.
    """

    def _con_posicion(self, ib_falso: Any) -> None:
        """Deja una posición abierta de NVDA en el doble de IB."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 118.0)]

    def test_avisa_al_entrar_en_halt(
        self, strategy: SwingTradingStrategy, ib_falso: Any, resumen_cuenta: Any
    ) -> None:
        """El aviso se genera aunque el precio no se haya movido."""
        self._con_posicion(ib_falso)
        ib_falso.halted = 1.0

        informe = strategy.monitorear_posiciones(resumen_cuenta)

        avisos = informe.get("avisos_halt", [])
        assert len(avisos) == 1
        assert avisos[0]["simbolo"] == "NVDA"
        assert avisos[0]["transicion"] == "entro_en_halt"

    def test_el_aviso_explica_las_consecuencias(
        self, strategy: SwingTradingStrategy, ib_falso: Any, resumen_cuenta: Any
    ) -> None:
        """P&L no fiable, órdenes GTC que no pueden ejecutarse, nada que hacer."""
        self._con_posicion(ib_falso)
        ib_falso.halted = 1.0

        mensaje = strategy.monitorear_posiciones(resumen_cuenta)["avisos_halt"][0]["mensaje"]

        assert "no es el precio de ahora" in mensaje
        assert "GTC" in mensaje and "no" in mensaje
        assert "ninguna acción" in mensaje

    def test_NO_se_duplica_en_ciclos_siguientes(
        self, strategy: SwingTradingStrategy, ib_falso: Any, resumen_cuenta: Any
    ) -> None:
        """El requisito central de la deduplicación.

        Con el monitoreo cada 30 min, un halt de un día generaría ~13 avisos
        idénticos por sesión sin esto.
        """
        self._con_posicion(ib_falso)
        ib_falso.halted = 1.0

        primero = strategy.monitorear_posiciones(resumen_cuenta)
        assert len(primero["avisos_halt"]) == 1

        for _ in range(13):  # una sesión completa de monitoreo cada 30 min
            siguiente = strategy.monitorear_posiciones(resumen_cuenta)
            assert siguiente["avisos_halt"] == []

    def test_avisa_al_salir_del_halt(
        self, strategy: SwingTradingStrategy, ib_falso: Any, resumen_cuenta: Any
    ) -> None:
        """La reanudación también es una transición que interesa saber."""
        self._con_posicion(ib_falso)
        ib_falso.halted = 1.0
        strategy.monitorear_posiciones(resumen_cuenta)

        ib_falso.halted = 0.0
        informe = strategy.monitorear_posiciones(resumen_cuenta)

        avisos = informe["avisos_halt"]
        assert len(avisos) == 1
        assert avisos[0]["transicion"] == "salio_de_halt"
        assert "volvió a negociarse" in avisos[0]["mensaje"]

    def test_registra_el_halt_en_la_bitacora(
        self, strategy: SwingTradingStrategy, ib_falso: Any, resumen_cuenta: Any, journal: Any
    ) -> None:
        """Queda auditado que la posición estuvo inmovilizada."""
        from src.compliance.trade_journal import TipoEvento

        self._con_posicion(ib_falso)
        ib_falso.halted = 1.0
        strategy.monitorear_posiciones(resumen_cuenta)

        eventos = journal.eventos(tipos=[TipoEvento.BLOQUEO_INSTRUMENTO_HALTED])
        assert len(eventos) == 1
        assert eventos[0].detalle["posicion_abierta"] is True
        assert eventos[0].detalle["origen"] == "monitoreo_con_posicion_abierta"

    def test_sin_halt_no_genera_avisos(
        self, strategy: SwingTradingStrategy, ib_falso: Any, resumen_cuenta: Any
    ) -> None:
        """Operación normal: ningún aviso."""
        self._con_posicion(ib_falso)
        ib_falso.halted = 0.0

        assert strategy.monitorear_posiciones(resumen_cuenta)["avisos_halt"] == []

    def test_sin_halt_el_ciclo_es_normal(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        resumen_cuenta: Any,
    ) -> None:
        """Con el tick en 0, nada cambia."""
        ib_falso.halted = 0.0

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert resultado.genero_recomendacion


# ===========================================================================
# Bloqueo por discrepancia de cuenta
# ===========================================================================
def test_no_analiza_durante_discrepancia_de_cuenta(
    strategy: SwingTradingStrategy, ib_falso: Any, controller: Any, resumen_cuenta: Any
) -> None:
    """Con la cuenta equivocada, el ciclo se aborta antes de tocar nada."""
    from src.broker.ib_integration import MomentoValidacion

    ib_falso.cuentas = ["U7654321"]
    controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

    resultado = strategy.ejecutar_ciclo_de_entrada(
        "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
    )

    assert not resultado.genero_recomendacion
    assert "discrepancia" in resultado.motivo_sin_recomendacion.lower()


# ===========================================================================
# Registro de comparación: filtro mecánico contra veredicto de Claude
# ===========================================================================
class TestRegistroDeAnalisisDeEntrada:
    """Cada análisis de entrada deja un registro consultable, gane o no.

    Motivo, medido el 27/09/2026: de 56 análisis, 46 terminaron en ESPERAR, y de
    esos solo quedaba una línea de log. Nada consultable. Así no se puede
    contestar la pregunta abierta del sistema —si Claude aporta algo sobre el
    filtro mecánico— porque el 82% de la evidencia no se guarda en ninguna parte.

    Y no se puede recuperar hacia atrás: cada ciclo que corre sin registrar es
    muestra perdida para siempre. Por eso esto va antes de ampliar símbolos.

    El registro NO cambia ninguna decisión. Solo escribe.
    """

    def _eventos(self, journal: Any) -> List[Any]:
        """Devuelve los eventos de análisis de entrada de la bitácora."""
        from src.compliance.trade_journal import TipoEvento

        return journal.eventos(tipos=[TipoEvento.ANALISIS_DE_ENTRADA])

    def test_un_analisis_que_genera_compra_queda_registrado(
        self, strategy: SwingTradingStrategy, journal: Any, resumen_cuenta: Any
    ) -> None:
        """El caso fácil: hubo recomendación y hay rastro de ella."""
        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert resultado.genero_recomendacion
        eventos = self._eventos(journal)
        assert len(eventos) == 1
        detalle = eventos[0].detalle
        assert detalle["veredicto_ia"] == "COMPRAR"
        assert detalle["genero_recomendacion"] is True
        assert detalle["id_recomendacion"] == resultado.recomendacion.id

    def test_registra_la_confluencia_mecanica_como_numero(
        self, strategy: SwingTradingStrategy, journal: Any, resumen_cuenta: Any
    ) -> None:
        """El número es el punto: un texto no se puede agregar ni comparar.

        Hoy `detalle["veredicto_local"]` guarda una frase. Para cruzar el filtro
        con el veredicto de Claude hace falta la cifra.
        """
        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        detalle = self._eventos(journal)[0].detalle
        assert isinstance(detalle["confluencia"], int)
        assert 0 <= detalle["confluencia"] <= 5
        assert isinstance(detalle["confluencia_suficiente"], bool)

    def test_registra_el_ciclo_que_lo_produjo(
        self, strategy: SwingTradingStrategy, journal: Any, resumen_cuenta: Any
    ) -> None:
        """Sin el ciclo no se distingue un pre-análisis de un /reanalizar."""
        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )

        assert self._eventos(journal)[0].detalle["ciclo"] == Ciclo.LUNES_PREMARKET

    def test_un_esperar_tambien_queda_registrado(
        self, strategy: SwingTradingStrategy, journal: Any, resumen_cuenta: Any
    ) -> None:
        """Es el 82% de los casos y el que hoy no deja rastro consultable."""
        strategy.claude.accion = "ESPERAR"

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert not resultado.genero_recomendacion
        detalle = self._eventos(journal)[0].detalle
        assert detalle["veredicto_ia"] == "ESPERAR"
        assert detalle["genero_recomendacion"] is False
        assert detalle["id_recomendacion"] is None

    def test_registra_los_niveles_propuestos_y_su_ratio(
        self, strategy: SwingTradingStrategy, journal: Any, resumen_cuenta: Any
    ) -> None:
        """El ratio es lo que acabamos de cambiar: hay que poder auditarlo.

        Si Claude empieza a proponer ratios pegados al mínimo, o si sus
        propuestas empiezan a ser rechazadas por el validador, el registro tiene
        que permitir verlo sin releer logs.
        """
        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        detalle = self._eventos(journal)[0].detalle
        assert detalle["stop_loss"] is not None
        assert detalle["profit_target"] is not None
        assert detalle["ratio_propuesto"] == pytest.approx(
            (detalle["profit_target"] - detalle["precio_referencia"])
            / (detalle["precio_referencia"] - detalle["stop_loss"]),
            abs=0.01,
        )
        # En una entrada nueva el ratio RESTANTE no aplica, y tiene que venir
        # vacío. Los dos campos poblados a la vez volverían a hacer sumables dos
        # cantidades que no lo son.
        assert detalle["ratio_restante"] is None

    def test_una_posicion_abierta_registra_el_ratio_RESTANTE(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        estado: Any,
        claude_falso: ClaudeFalso,
        journal: Any,
        resumen_cuenta: Any,
    ) -> None:
        """Los dos ratios son cantidades distintas y no se pueden agregar.

        Hasta el 03/10/2026 vivían en un solo campo que el reporte etiquetaba
        "ratio propuesto". Eso produjo un "mínimo propuesto de 1,91" que en
        realidad era una posición de MSFT a medio camino de su target, leída
        como si Claude hubiera propuesto una entrada que el validador debería
        haber rechazado.

        En una posición abierta el ratio restante BAJA conforme el precio sube
        hacia el target, y no cumple ningún mínimo ni debe hacerlo.
        """
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 100, 118.0)]
        estado.guardar_niveles("NVDA", stop_loss=110.0, profit_target=150.0)
        claude_falso.tipo = "estado_actual"
        claude_falso.accion = "MANTENER"

        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        detalle = self._eventos(journal)[0].detalle
        assert detalle["tipo_recomendacion"] == "estado_actual"
        assert detalle["ratio_propuesto"] is None, (
            "Una posición abierta no propone nada; contarla como propuesta hace "
            "que el mínimo del reporte deje de significar lo que dice."
        )
        assert detalle["ratio_restante"] is not None

    def test_un_analisis_sin_llamada_a_la_ia_se_distingue(
        self, strategy: SwingTradingStrategy, journal: Any, ib_falso: Any, resumen_cuenta: Any
    ) -> None:
        """"No le pregunté" y "preguntó y dijo esperar" son hechos distintos.

        Confundirlos arruinaría la medición: un ESPERAR de Claude es evidencia
        sobre Claude, una llamada que nunca se hizo no lo es.

        Se usa el camino del halt porque aborta ANTES de gastar la llamada, que
        es justo el caso que hay que poder distinguir en la bitácora.
        """
        ib_falso.halted = 1.0

        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert not resultado.genero_recomendacion
        detalle = self._eventos(journal)[0].detalle
        assert detalle["hubo_llamada_ia"] is False
        assert detalle["veredicto_ia"] == "sin_llamada"
        assert detalle["bloqueos"], "El bloqueo que abortó el ciclo debe quedar registrado"

    def test_un_bloqueo_temprano_igual_deja_registro(
        self, strategy: SwingTradingStrategy, journal: Any, ib_falso: Any, resumen_cuenta: Any
    ) -> None:
        """El ciclo tiene trece salidas; ninguna puede quedar sin contar.

        Si un camino de salida no registrara, la muestra tendría un sesgo
        invisible: faltarían justo los análisis que se abortaron.
        """
        ib_falso.halted = 1.0

        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert len(self._eventos(journal)) == 1

    def test_registra_un_analisis_por_llamada_no_uno_acumulado(
        self, strategy: SwingTradingStrategy, journal: Any, resumen_cuenta: Any
    ) -> None:
        """Dos ciclos dejan dos registros: la muestra se cuenta por análisis."""
        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )
        strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )

        assert len(self._eventos(journal)) == 2

    def test_el_registro_no_altera_el_resultado_del_ciclo(
        self, strategy: SwingTradingStrategy, journal: Any, resumen_cuenta: Any
    ) -> None:
        """La garantía que hace seguro desplegar esto: solo escribe.

        Si el registro fallara o cambiara algo del resultado, dejaría de ser una
        capa de observación y pasaría a ser un riesgo operativo.
        """
        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert resultado.genero_recomendacion
        assert resultado.recomendacion is not None
        assert resultado.recomendacion.tipo == TipoRecomendacion.NUEVA_ENTRADA.value
        assert resultado.recomendacion.ejecutable


# ===========================================================================
# La vigencia por ciclo, en el comportamiento y no solo en la configuración
# ===========================================================================
class TestVigenciaAplicadaPorElCiclo:
    """Una recomendación nace con la vigencia de SU ciclo.

    `Config.horas_validez_recomendacion` puede devolver el valor correcto y la
    estrategia ignorarlo igual. Pasó: la primera versión de estos tests solo
    comprobaba la configuración, y una mutación que hacía a `strategy` leer el
    valor general dejaba las 49 pruebas en verde.
    """

    def test_una_recomendacion_del_lunes_vive_cuatro_horas(
        self, strategy: SwingTradingStrategy, resumen_cuenta: Any, config: Any
    ) -> None:
        """Es el ciclo que nace de madrugada para el usuario."""
        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )

        assert resultado.genero_recomendacion
        assert resultado.recomendacion.horas_de_validez == pytest.approx(
            config.horas_validez_recomendacion(Ciclo.LUNES_PREMARKET), abs=0.01
        )
        assert resultado.recomendacion.horas_de_validez == pytest.approx(4.0, abs=0.01)

    def test_una_recomendacion_del_viernes_vive_dos_horas(
        self, strategy: SwingTradingStrategy, resumen_cuenta: Any
    ) -> None:
        """El viernes no se toca: el mercado cierra 60 minutos después."""
        resultado = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert resultado.genero_recomendacion
        assert resultado.recomendacion.horas_de_validez == pytest.approx(2.0, abs=0.01)

    def test_los_dos_ciclos_no_producen_la_misma_vigencia(
        self, strategy: SwingTradingStrategy, resumen_cuenta: Any
    ) -> None:
        """La prueba que mata la mutación: si se ignora el ciclo, son iguales."""
        lunes = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.LUNES_PREMARKET, resumen_cuenta, FECHA
        )
        viernes = strategy.ejecutar_ciclo_de_entrada(
            "NVDA", Ciclo.VIERNES_PREANALISIS, resumen_cuenta, FECHA
        )

        assert lunes.recomendacion.horas_de_validez != viernes.recomendacion.horas_de_validez
