"""Tests del reporte semanal de desempeño.

El reporte responde a la pregunta que importa tras varias semanas operando:
*¿el sistema está haciendo lo que se suponía?*

Dos detalles de diseño que se comprueban aquí:

* Una semana **sin operaciones** no tiene win rate (``None``), no un win rate
  de 0%.
* **Lo esperado sale de lo medido** (M-66): el acierto de
  ``dolor_esperado.win_rate_esperado`` y el equilibrio del ratio del YAML. Hasta
  el 27/10/2026 el reporte comparaba contra un "baseline" del 60-65% de la época
  del R:B 1.5, y una alerta crítica empujaba a pausar en rachas normales.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from src.compliance.performance_reporter import MetricasPeriodo, PerformanceReporter
from src.compliance.trade_journal import TipoEvento

# Lunes 27 de julio de 2026, 13:00 en Nueva York.
MOMENTO = datetime(2026, 7, 27, 17, 0, tzinfo=timezone.utc)
LUNES = date(2026, 7, 27)


@pytest.fixture
def reporteador(config: Any, journal: Any, risk_manager: Any) -> PerformanceReporter:
    """Reporteador sin estado de conexión (se prueba por separado)."""
    return PerformanceReporter(config, journal, risk_manager, estado_conexion=None)


def cerrar(journal: Any, pnl: float, dias: int = 0) -> None:
    """Registra un cierre de posición en la bitácora.

    Args:
        journal: Bitácora.
        pnl: P&L realizado.
        dias: Desplazamiento en días respecto al lunes de referencia.
    """
    journal.registrar(
        TipoEvento.POSICION_CERRADA,
        simbolo="NVDA",
        pnl_realizado=pnl,
        momento=MOMENTO + timedelta(days=dias),
    )


# ===========================================================================
# Métricas
# ===========================================================================
class TestMetricas:
    """Cálculo de win rate, P&L y extremos."""

    def test_periodo_vacio(self, reporteador: PerformanceReporter) -> None:
        """Sin operaciones, el win rate es None y no cero."""
        metricas = reporteador.calcular_metricas("Semana", LUNES, LUNES + timedelta(days=6))

        assert metricas.trades_cerrados == 0
        assert metricas.win_rate is None, (
            "Cero operaciones no es lo mismo que cero aciertos: devolver 0% dispararía "
            "una alerta falsa en una semana sin actividad."
        )

    def test_win_rate(self, reporteador: PerformanceReporter, journal: Any) -> None:
        """3 ganadoras de 5 = 60%."""
        for pnl in (200.0, 300.0, -150.0, 400.0, -100.0):
            cerrar(journal, pnl)

        metricas = reporteador.calcular_metricas("Semana", LUNES, LUNES + timedelta(days=6))

        assert metricas.trades_cerrados == 5
        assert metricas.ganadores == 3
        assert metricas.perdedores == 2
        assert metricas.win_rate == pytest.approx(60.0)

    def test_pnl_y_extremos(self, reporteador: PerformanceReporter, journal: Any) -> None:
        """Se reportan el total, el mejor y el peor trade."""
        for pnl in (200.0, -150.0, 500.0):
            cerrar(journal, pnl)

        metricas = reporteador.calcular_metricas("Semana", LUNES, LUNES + timedelta(days=6))

        assert metricas.pnl_total == pytest.approx(550.0)
        assert metricas.mejor_trade == pytest.approx(500.0)
        assert metricas.peor_trade == pytest.approx(-150.0)
        assert metricas.pnl_promedio == pytest.approx(550.0 / 3)

    def test_un_trade_en_cero_cuenta_como_perdedor(
        self, reporteador: PerformanceReporter, journal: Any
    ) -> None:
        """Un trade plano no es una victoria: cubrió comisiones y nada más."""
        cerrar(journal, 0.0)

        metricas = reporteador.calcular_metricas("Semana", LUNES, LUNES + timedelta(days=6))

        assert metricas.perdedores == 1
        assert metricas.win_rate == pytest.approx(0.0)

    def test_solo_cuenta_el_periodo_pedido(
        self, reporteador: PerformanceReporter, journal: Any
    ) -> None:
        """Los cierres de otra semana no contaminan el reporte."""
        cerrar(journal, 500.0, dias=0)
        cerrar(journal, -300.0, dias=10)

        metricas = reporteador.calcular_metricas("Semana", LUNES, LUNES + timedelta(days=6))

        assert metricas.trades_cerrados == 1
        assert metricas.pnl_total == pytest.approx(500.0)


# ===========================================================================
# Lo esperado sale de lo medido (M-66)
# ===========================================================================
class TestLoEsperadoSaleDeLoMedido:
    """Una sola fuente de verdad para "lo normal": la medición del YAML.

    El "baseline 60-65%" era de cuando el ratio era 1.5. Con R:B 4.0 el acierto
    medido es ~25%, y una alerta con umbral del 45% sonaba como CRÍTICA en
    rachas que el sobre de dolor declara normales: con una operación por semana,
    tres semanas seguidas bajo el 45% pasan el 42% de las veces (0,75³).
    """

    def test_cita_el_acierto_esperado_de_dolor_esperado(
        self, reporteador: PerformanceReporter, journal: Any, config: Any, resumen_cuenta: Any
    ) -> None:
        cerrar(journal, 300.0)
        esperado = float(config.risk["dolor_esperado"]["win_rate_esperado"])

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert f"{esperado:.0%}" in mensaje
        assert "60-65" not in mensaje and "62%" not in mensaje

    def test_el_equilibrio_sale_del_ratio_del_yaml(
        self, reporteador: PerformanceReporter, journal: Any, config: Any, resumen_cuenta: Any
    ) -> None:
        """Con R:B 6.0 el equilibrio teórico es 1/7 = 14%, no el 20% del 4.0."""
        cerrar(journal, 300.0)
        config.risk["stop_and_target"]["min_risk_reward_ratio"] = 6.0

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "equilibrio teórico: 14%" in mensaje


class TestElReporteSemanalNoAlertaPorWinRate:
    """Tres semanas perdedoras ya no mandan una alerta crítica (M-66)."""

    def test_tres_semanas_perdedoras_mandan_solo_reporte_y_auditoria(
        self, config: Any, journal: Any, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        from types import SimpleNamespace

        from src.main import TradingBot
        from src.timeutils import ahora_utc

        for semanas in (0, 1, 2):
            journal.registrar(
                TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=-100.0,
                momento=ahora_utc() - timedelta(days=7 * semanas),
            )
        enviados: list = []
        bot = TradingBot.__new__(TradingBot)
        bot.config = config
        bot.performance = PerformanceReporter(config, journal, risk_manager, estado_conexion=None)
        bot.ib = SimpleNamespace(obtener_resumen_cuenta=lambda: resumen_cuenta)
        bot.telegram = SimpleNamespace(
            enviar=lambda texto, critica=False: enviados.append((texto, critica))
        )
        bot.compliance = SimpleNamespace(reporte_semanal=lambda: SimpleNamespace(
            como_mensaje=lambda: "cumplimiento", hallazgos_criticos=[]))

        bot._reporte_semanal()

        assert len(enviados) == 2
        assert not any(critica for _, critica in enviados)
        assert not any("Alerta de desempeño" in texto for texto, _ in enviados)


# ===========================================================================
# Reporte completo
# ===========================================================================
class TestReporteCompleto:
    """El mensaje final debe ser legible y honesto con lo que no sabe."""

    def test_incluye_las_secciones_principales(
        self, reporteador: PerformanceReporter, journal: Any, resumen_cuenta: Any
    ) -> None:
        """Semana, mes, riesgo, costo de IA y conexión."""
        cerrar(journal, 300.0)

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "REPORTE SEMANAL" in mensaje
        assert "Semana en curso" in mensaje
        assert "Mes en curso" in mensaje
        assert "Riesgo" in mensaje
        assert "Claude API" in mensaje
        assert "Salud de conexión" in mensaje

    def test_omite_el_drawdown_sin_datos_de_cuenta(
        self, reporteador: PerformanceReporter
    ) -> None:
        """Sin patrimonio no se inventa un drawdown.

        Es una de las cifras sobre las que el usuario decide si sigue
        operando: mostrarla calculada a medias sería peor que omitirla.
        """
        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES, resumen_cuenta=None
        ).como_mensaje()

        assert "se omiten patrimonio y drawdown" in mensaje

    def test_calcula_el_drawdown_con_datos(
        self, reporteador: PerformanceReporter, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Con pico registrado y patrimonio actual, el drawdown sale bien."""
        risk_manager.evaluar_limites(resumen_cuenta, LUNES)  # fija el pico en 50.000
        resumen_cuenta.patrimonio_liquido = 45_000.0

        reporte = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES, resumen_cuenta=resumen_cuenta
        )

        assert reporte.drawdown_actual == pytest.approx(0.10, abs=0.001)

    def test_reporta_el_gasto_de_ia(
        self, reporteador: PerformanceReporter, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """El costo acumulado del mes aparece en el reporte."""
        risk_manager.registrar_gasto_ia(3.75)

        reporte = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES, resumen_cuenta=resumen_cuenta
        )

        assert reporte.gasto_ia_usd == pytest.approx(3.75)
        assert "3.75" in reporte.como_mensaje()

    def test_semana_sin_operaciones_lo_dice(
        self, reporteador: PerformanceReporter, resumen_cuenta: Any
    ) -> None:
        """Sin cierres, el reporte lo indica en vez de mostrar 0%."""
        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES, resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "Sin operaciones cerradas" in mensaje


# ===========================================================================
# Reporte de cumplimiento
# ===========================================================================
class TestReporteDeCumplimiento:
    """La auditoría detecta capital que pudo quedar desprotegido."""

    def _auditor(self, config: Any, journal: Any) -> Any:
        """Construye el auditor de cumplimiento."""
        from src.compliance.compliance_reporter import ComplianceReporter

        return ComplianceReporter(config, journal)

    def test_entrada_sin_proteccion_es_hallazgo_critico(
        self, config: Any, journal: Any
    ) -> None:
        """Una entrada sin evento de protección posterior se marca como crítica."""
        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=10,
            precio=120.0,
            momento=MOMENTO,
        )

        reporte = self._auditor(config, journal).auditar(
            "Semana", LUNES, LUNES + timedelta(days=6)
        )

        assert reporte.hallazgos_criticos
        assert "protección" in reporte.hallazgos_criticos[0].descripcion

    def test_entrada_con_proteccion_no_genera_hallazgo(
        self, config: Any, journal: Any
    ) -> None:
        """El flujo normal no produce hallazgos."""
        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=10,
            precio=120.0,
            momento=MOMENTO,
        )
        journal.registrar(
            TipoEvento.PROTECCION_COLOCADA,
            simbolo="NVDA",
            cantidad=10,
            momento=MOMENTO + timedelta(seconds=5),
        )

        reporte = self._auditor(config, journal).auditar(
            "Semana", LUNES, LUNES + timedelta(days=6)
        )

        assert not reporte.hallazgos_criticos

    def test_cuenta_el_flujo_de_aprobacion(self, config: Any, journal: Any) -> None:
        """Se contabilizan generadas, aprobadas, rechazadas y expiradas."""
        journal.registrar(TipoEvento.RECOMENDACION_GENERADA, simbolo="NVDA", momento=MOMENTO)
        journal.registrar(TipoEvento.RECOMENDACION_APROBADA, simbolo="NVDA", momento=MOMENTO)
        journal.registrar(TipoEvento.RECOMENDACION_RECHAZADA, simbolo="TTWO", momento=MOMENTO)
        journal.registrar(TipoEvento.RECOMENDACION_EXPIRADA, simbolo="NVDA", momento=MOMENTO)

        reporte = self._auditor(config, journal).auditar(
            "Semana", LUNES, LUNES + timedelta(days=6)
        )

        assert reporte.recomendaciones_generadas == 1
        assert reporte.recomendaciones_aprobadas == 1
        assert reporte.recomendaciones_rechazadas == 1
        assert reporte.recomendaciones_expiradas == 1
        assert reporte.tasa_aprobacion == pytest.approx(100 / 3, abs=0.1)

    def test_registra_las_pausas(self, config: Any, journal: Any) -> None:
        """Las pausas activadas quedan en la auditoría con su origen."""
        journal.registrar(
            TipoEvento.PAUSA_ACTIVADA,
            detalle={"tipo": "pausado_manual", "origen": "limite_riesgo"},
            momento=MOMENTO,
        )

        reporte = self._auditor(config, journal).auditar(
            "Semana", LUNES, LUNES + timedelta(days=6)
        )

        assert len(reporte.pausas_activadas) == 1
        assert reporte.pausas_activadas[0]["origen"] == "limite_riesgo"


# ===========================================================================
# Separación de operaciones hechas con precio diferido
# ===========================================================================
class TestSeparacionDePreciosDiferidos:
    """La validación de 30 días no puede mezclar dos poblaciones distintas.

    Mientras `allow_execution_with_delayed_price` está activo (excepción
    temporal aceptada el 17/08/2026 para poder verificar el vínculo OCA), las
    entradas se colocan con un precio de ~15 min de antigüedad. Su slippage
    mide el retraso del dato, no la calidad de ejecución del sistema.
    """

    @staticmethod
    def _entrar(journal: Any, en_vivo: bool, dias: int, slippage: float) -> None:
        """Registra una entrada ejecutada con la procedencia indicada.

        Args:
            journal: Bitácora.
            en_vivo: Si el precio era de tiempo real.
            dias: Desplazamiento respecto al lunes de referencia.
            slippage: Slippage porcentual a registrar.
        """
        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=10,
            precio=120.0,
            momento=MOMENTO + timedelta(days=dias),
            detalle={
                "precio_en_vivo": en_vivo,
                "excluir_de_metricas": not en_vivo,
                "slippage_pct": slippage,
            },
        )

    def test_un_cierre_de_entrada_diferida_no_cuenta_en_el_win_rate(
        self, reporteador: Any, journal: Any
    ) -> None:
        self._entrar(journal, en_vivo=False, dias=0, slippage=0.55)
        cerrar(journal, pnl=500.0, dias=1)

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.trades_cerrados == 0
        assert metricas.win_rate is None, "un ganador apartado no puede dar 100 %"
        assert metricas.trades_excluidos == 1
        assert metricas.pnl_excluidos == pytest.approx(500.0)
        assert metricas.ganadores_excluidos == 1

    def test_un_cierre_de_entrada_en_vivo_si_cuenta(
        self, reporteador: Any, journal: Any
    ) -> None:
        self._entrar(journal, en_vivo=True, dias=0, slippage=0.05)
        cerrar(journal, pnl=300.0, dias=1)

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.trades_cerrados == 1
        assert metricas.win_rate == pytest.approx(100.0)
        assert metricas.trades_excluidos == 0

    def test_los_slippages_no_se_promedian_juntos(
        self, reporteador: Any, journal: Any
    ) -> None:
        """Mezclarlos haría el promedio inservible para ambos."""
        self._entrar(journal, en_vivo=True, dias=0, slippage=0.10)
        self._entrar(journal, en_vivo=False, dias=0, slippage=0.90)

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.slippage_medio_pct == pytest.approx(0.10)
        assert metricas.slippage_medio_diferido_pct == pytest.approx(0.90)

    def test_un_periodo_enteramente_apartado_no_parece_un_periodo_vacio(
        self, reporteador: Any, journal: Any
    ) -> None:
        """"Cero operaciones" y "todas apartadas" exigen mensajes distintos."""
        self._entrar(journal, en_vivo=False, dias=0, slippage=0.55)
        cerrar(journal, pnl=500.0, dias=1)

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.metricas_contaminadas is True

    def test_sin_entrada_atribuible_el_cierre_no_se_aparta(
        self, reporteador: Any, journal: Any
    ) -> None:
        """Apartar por defecto borraría del informe las operaciones
        anteriores a que este registro existiera, que son válidas."""
        cerrar(journal, pnl=250.0, dias=1)

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.trades_cerrados == 1
        assert metricas.trades_excluidos == 0


class TestCierresSinPrecioConocido:
    """Un cierre con P&L inventado falsearía el win rate."""

    def test_un_cierre_marcado_se_aparta_aunque_la_entrada_fuera_en_vivo(
        self, reporteador: Any, journal: Any
    ) -> None:
        """El motivo puede venir del cierre, no solo de la entrada: si el bot
        se reinició antes de leer las ejecuciones, el precio de salida se
        desconoce y el P&L calculado sería falso."""
        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=10,
            precio=120.0,
            momento=MOMENTO,
            detalle={"precio_en_vivo": True, "excluir_de_metricas": False},
        )
        journal.registrar(
            TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION,
            simbolo="NVDA",
            cantidad=10,
            precio=0.0,
            pnl_realizado=0.0,
            momento=MOMENTO + timedelta(days=1),
            detalle={"precio_desconocido": True, "excluir_de_metricas": True},
        )

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.trades_cerrados == 0, "un P&L desconocido no puede contar como perdedor"
        assert metricas.trades_excluidos == 1

    def test_el_aviso_no_culpa_a_la_entrada_cuando_lo_desconocido_es_la_salida(
        self, reporteador: Any, journal: Any, resumen_cuenta: Any
    ) -> None:
        """El cubo `precio_diferido` también recibe cierres cuya ENTRADA fue en
        vivo (ver test anterior): la explicación del reporte no puede seguir
        afirmando "Entrada a precio NO en vivo" para ese caso — es sencillamente
        falso, y manda a buscar un problema de datos de entrada donde lo que
        pasó fue que se desconoció el precio de SALIDA.
        """
        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=10,
            precio=120.0,
            momento=MOMENTO,
            detalle={"precio_en_vivo": True, "excluir_de_metricas": False},
        )
        journal.registrar(
            TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION,
            simbolo="NVDA",
            cantidad=10,
            precio=0.0,
            pnl_realizado=0.0,
            momento=MOMENTO + timedelta(days=1),
            detalle={"precio_desconocido": True, "excluir_de_metricas": True},
        )

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "Entrada a precio NO en vivo" not in mensaje, (
            "la entrada de este cierre fue en vivo: lo que no se conoció fue el precio de salida"
        )
        assert "precio de salida desconocido" in mensaje


class TestDesgloseDeExclusiones:
    """No basta con saber QUE una operación está apartada: hace falta por qué.

    Al cerrar los 30 días de validación, "precio diferido" es un problema de
    infraestructura que se arregla y "intervención manual" es una decisión
    humana que sencillamente no mide la estrategia. Sumadas en un solo
    contador se leen como el mismo problema y llevan a la conclusión
    equivocada.
    """

    def test_el_reporte_distingue_por_que_se_excluyo_cada_trade(
        self, reporteador: Any, journal: Any
    ) -> None:
        """Al cerrar los 30 días hay que poder separar 'precio diferido' de
        'intervención manual': son problemas distintos."""
        journal.registrar(
            TipoEvento.CIERRE_MANUAL,
            simbolo="NVDA", cantidad=100, precio=224.0, pnl_realizado=-500.0,
            momento=MOMENTO,
            detalle={"excluir_de_metricas": True, "motivo_exclusion": "intervencion_manual"},
        )

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.excluidos_por_motivo["intervencion_manual"] == 1

    def test_un_cierre_manual_no_ensucia_el_win_rate(
        self, reporteador: Any, journal: Any
    ) -> None:
        """Contarlo aparte no vale de nada si además cuenta como operación.

        Un cierre manual entra ahora en el reporte, y lo único que autoriza a
        meterlo es que quede del lado apartado: si llegara a `trades_cerrados`
        el win rate mediría el temple del operador, que es justo lo que la
        exclusión existe para evitar.
        """
        journal.registrar(
            TipoEvento.CIERRE_MANUAL,
            simbolo="NVDA",
            cantidad=100,
            precio=224.0,
            pnl_realizado=-500.0,
            momento=MOMENTO,
            detalle={"excluir_de_metricas": True, "motivo_exclusion": "intervencion_manual"},
        )

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.trades_cerrados == 0
        assert metricas.win_rate is None
        assert metricas.trades_excluidos == 1
        assert metricas.pnl_excluidos == pytest.approx(-500.0)

    def test_un_parcial_manual_se_aparta_en_vez_de_desaparecer(
        self, reporteador: Any, journal: Any
    ) -> None:
        """Vender media posición a mano mueve dinero real: tiene que verse.

        Fuera de la consulta, ese P&L no aparece en `pnl_total` (correcto: no
        lo decidió la estrategia) pero tampoco en `pnl_excluidos`, así que se
        esfuma de todos los agregados: un parcial de 1200 acciones no deja
        rastro en ningún informe y se lee como si nunca hubiera ocurrido. Entra
        por la misma puerta que `CIERRE_MANUAL` —para poder decir que se aparta
        y con cuánto—, y su `excluir_de_metricas` garantiza que jamás toque el
        win rate.
        """
        journal.registrar(
            TipoEvento.CIERRE_PARCIAL_MANUAL,
            simbolo="NVDA",
            cantidad=1200,
            precio=224.0,
            pnl_realizado=-8400.0,
            momento=MOMENTO,
            detalle={"excluir_de_metricas": True, "motivo_exclusion": "intervencion_manual"},
        )

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.trades_cerrados == 0
        assert metricas.win_rate is None
        assert metricas.excluidos_por_motivo["intervencion_manual"] == 1
        assert metricas.pnl_excluidos == pytest.approx(-8400.0)

    def test_el_cierre_de_una_entrada_diferida_cae_en_su_propio_cubo(
        self, reporteador: Any, journal: Any
    ) -> None:
        """El motivo puede no estar en el cierre, sino en su entrada.

        Ese cierre no lleva `motivo_exclusion` —ni siquiera
        `excluir_de_metricas`—: se aparta porque la entrada que lo originó
        venía de precio diferido. Sin el respaldo por defecto, el desglose se
        quedaría corto respecto a `trades_excluidos` y la suma de los motivos
        dejaría de cuadrar con el total, que es la única señal de que a este
        informe le falta algo.
        """
        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=10,
            precio=120.0,
            momento=MOMENTO,
            detalle={"precio_en_vivo": False, "excluir_de_metricas": True},
        )
        cerrar(journal, pnl=500.0, dias=1)

        metricas = reporteador.calcular_metricas(
            "prueba", (MOMENTO - timedelta(days=3)).date(), (MOMENTO + timedelta(days=3)).date()
        )

        assert metricas.excluidos_por_motivo["precio_diferido"] == 1
        assert sum(metricas.excluidos_por_motivo.values()) == metricas.trades_excluidos

    def test_el_aviso_no_le_echa_la_culpa_al_dato_diferido_de_un_cierre_manual(
        self, reporteador: Any, journal: Any, resumen_cuenta: Any
    ) -> None:
        """La explicación del reporte tiene que corresponder con el motivo real.

        El texto único que había —"su entrada se ejecutó con precio NO en
        vivo"— es sencillamente falso aplicado a una posición que cerró el
        operador a mano, y manda a buscar un problema de datos donde no lo
        hay.
        """
        journal.registrar(
            TipoEvento.CIERRE_MANUAL,
            simbolo="NVDA",
            cantidad=100,
            precio=224.0,
            pnl_realizado=-500.0,
            momento=MOMENTO,
            detalle={"excluir_de_metricas": True, "motivo_exclusion": "intervencion_manual"},
        )

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "Cerradas a mano" in mensaje
        assert "dato diferido" not in mensaje

    def test_no_atribuye_a_un_cierre_manual_el_slippage_de_una_entrada_diferida_ajena(
        self, reporteador: Any, journal: Any, resumen_cuenta: Any
    ) -> None:
        """"Slippage medio de esas entradas" es la cifra del cubo `precio_diferido`,
        no de cualquier exclusión: atribuírsela a un bloque de apartadas que solo
        contiene un cierre manual mezcla dos motivos sin relación entre sí.

        La entrada con dato diferido de este test se deja ABIERTA a propósito: no
        genera ningún cierre, así que `excluidos_por_motivo` solo tiene la del
        cierre manual. Pero `_acumular_slippage` mira TODAS las entradas del
        periodo —cerradas o no— así que sin el arreglo la cifra aparecería
        igual, colgada del cierre manual que nada tiene que ver con ella.
        """
        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="TTWO",
            cantidad=5,
            precio=30.0,
            momento=MOMENTO,
            detalle={
                "precio_en_vivo": False,
                "excluir_de_metricas": True,
                "slippage_pct": 0.9,
            },
        )
        journal.registrar(
            TipoEvento.CIERRE_MANUAL,
            simbolo="NVDA",
            cantidad=100,
            precio=224.0,
            pnl_realizado=-500.0,
            momento=MOMENTO,
            detalle={"excluir_de_metricas": True, "motivo_exclusion": "intervencion_manual"},
        )

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "Slippage medio de esas entradas" not in mensaje


# ===========================================================================
# P&L real vs. P&L de estrategia
# ===========================================================================
class TestPnlRealVsEstrategia:
    """El defecto que expuso el reporte del domingo 13/09/2026.

    Esa semana el bot generó ``0 cierres, win rate n/d, P&L $0.00`` mientras
    la cuenta real perdía $26.268,55: el cierre de NVDA (entrada a precio
    diferido) estaba correctamente apartado de las métricas de estrategia,
    pero el titular no tiene ningún lugar para una cifra apartada, así que
    quien lo lea se queda pensando que la semana no movió dinero. No es un
    error de cálculo — la exclusión es correcta — es un error de jerarquía:
    la cifra que coincide con el estado de cuenta no puede estar ausente, ni
    disfrazada detrás de la de estrategia.
    """

    def test_pnl_realizado_total_suma_estrategia_y_apartadas(self) -> None:
        """Es la cifra del estado de cuenta: estrategia + apartadas."""
        metricas = MetricasPeriodo(
            etiqueta="prueba",
            desde=LUNES,
            hasta=LUNES,
            pnl_total=500.0,
            pnl_excluidos=-26_268.55,
        )

        assert metricas.pnl_realizado_total == pytest.approx(-25_768.55)

    def test_periodo_solo_con_apartadas_muestra_el_total_real(
        self, reporteador: Any, journal: Any, resumen_cuenta: Any
    ) -> None:
        """La semana del 13/09/2026: 0 cierres que cuenten, $-26.268,55 reales.

        El bloque de "cero cierres" no puede quedarse sin ninguna línea de
        P&L cuando SÍ hubo dinero real apartado: eso es exactamente lo que
        produjo "P&L $0.00" con la cuenta $26k más pobre.
        """
        self._entrada_diferida(journal)
        cerrar(journal, pnl=-26_268.55, dias=1)

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "trades_cerrados" not in mensaje  # sanity: no es un dump de debug
        assert "-26,268.55" in mensaje
        assert "P&L real" in mensaje

    def test_periodo_con_ambos_distingue_estrategia_de_real(
        self, reporteador: Any, journal: Any, resumen_cuenta: Any
    ) -> None:
        """Con cierres de estrategia Y apartados, el titular no puede mostrar
        solo la cifra de estrategia sin decir cuál es cuál.

        +$500 de estrategia con -$1.000 apartado no puede titular
        "🟢 P&L: $500.00": esa cifra sola no es lo que pasó con la cuenta.
        """
        cerrar(journal, pnl=500.0, dias=0)
        journal.registrar(
            TipoEvento.CIERRE_MANUAL,
            simbolo="TTWO",
            cantidad=10,
            precio=30.0,
            pnl_realizado=-1_000.0,
            momento=MOMENTO,
            detalle={"excluir_de_metricas": True, "motivo_exclusion": "intervencion_manual"},
        )

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "P&L real: $-500.00" in mensaje
        assert "estrategia: $500.00" in mensaje

    def test_periodo_sin_exclusiones_no_cambia(
        self, reporteador: Any, journal: Any, resumen_cuenta: Any
    ) -> None:
        """Sin trades apartados no hay ninguna ambigüedad que resolver: el
        titular de siempre, byte a byte, para no forzar un cambio en el
        resto de la suite que no aporta nada."""
        cerrar(journal, pnl=300.0, dias=0)

        mensaje = reporteador.generar_reporte_semanal(
            fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
        ).como_mensaje()

        assert "🟢 P&L: $300.00" in mensaje
        assert "P&L real" not in mensaje

    def test_el_log_nombra_las_dos_cifras(
        self, reporteador: Any, journal: Any, resumen_cuenta: Any, caplog: Any
    ) -> None:
        """El registro en disco no puede repetir el mismo defecto que el
        mensaje de Telegram: si solo nombra la cifra de estrategia, quien
        revise el log se queda con la misma imagen equivocada que produjo
        "P&L $0.00" el 13/09/2026."""
        self._entrada_diferida(journal)
        cerrar(journal, pnl=-26_268.55, dias=1)

        with caplog.at_level("INFO", logger="src.compliance.performance_reporter"):
            reporteador.generar_reporte_semanal(
                fecha_referencia=LUNES + timedelta(days=4), resumen_cuenta=resumen_cuenta
            )

        assert "estrategia" in caplog.text.lower()
        assert "real" in caplog.text.lower()
        assert "-26268.55" in caplog.text

    @staticmethod
    def _entrada_diferida(journal: Any) -> None:
        """Registra la entrada NVDA a precio diferido del caso del 13/09/2026."""
        journal.registrar(
            TipoEvento.ENTRADA_EJECUTADA,
            simbolo="NVDA",
            cantidad=100,
            precio=120.0,
            momento=MOMENTO,
            detalle={"precio_en_vivo": False, "excluir_de_metricas": True},
        )
