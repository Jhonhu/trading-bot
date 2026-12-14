"""Reporte semanal de desempeño real contra lo esperado.

Este módulo responde a la única pregunta que importa después de varias semanas
operando: **¿el sistema está haciendo lo que se suponía que haría?**

**Lo esperado sale de lo medido** (M-66): el win rate de la semana se muestra
junto al acierto de ``dolor_esperado.win_rate_esperado`` y al equilibrio
teórico del ratio del YAML, ``1 / (1 + R:B)``. Con R:B 4.0 el sistema empata
acertando el 20% y el estudio mide ~25-28%: las rachas largas son lo normal, y
el **sobre de dolor** dice cuánto.

Hasta el 27/10/2026 había además una alerta CRÍTICA por win rate bajo el 45%
durante 3 semanas, contra un "baseline" del 60-65% de la época del R:B 1.5. Con
el acierto real, eso pasaba en rachas normales —con una operación por semana,
el 42% de las veces— y empujaba a apagar el bot justo cuando el sobre de dolor
dice que no. Se retiró: dos vigilantes del mismo dato con cifras opuestas son
dos fuentes de verdad.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from src.broker.connection_state import ConnectionStateStore
from src.compliance.trade_journal import TipoEvento, TradeJournal
from src.logger_config import get_logger
from src.risk.risk_manager import RiskManager
from src.timeutils import ahora_utc, desde_iso_utc, formatear_para_usuario

logger = get_logger(__name__)


@dataclass
class MetricasPeriodo:
    """Cifras de desempeño de un periodo.

    Attributes:
        etiqueta: Nombre legible del periodo.
        desde: Fecha inicial, inclusive.
        hasta: Fecha final, inclusive.
        trades_cerrados: Operaciones cerradas en el periodo.
        ganadores: Cierres con P&L positivo.
        perdedores: Cierres con P&L negativo o cero.
        pnl_total: Suma del P&L realizado.
        mejor_trade: Mayor ganancia individual.
        peor_trade: Mayor pérdida individual.
        entradas_ejecutadas: Entradas nuevas abiertas en el periodo.
        trades_excluidos: Cierres apartados de las métricas por venir de una
            entrada ejecutada con precio no en vivo, o por ser una
            intervención manual.
        excluidos_por_motivo: Cuántos de esos cierres cayeron en cada motivo.
        pnl_excluidos: P&L de esos cierres apartados.
        ganadores_excluidos: Cuántos de ellos fueron ganadores.
        slippage_muestras: Entradas con slippage medido y precio en vivo.
        slippage_pct_total: Suma de sus slippages, para el promedio.
        slippage_muestras_diferidas: Ídem, pero con precio diferido.
        slippage_pct_total_diferidas: Suma de sus slippages.
    """

    etiqueta: str
    desde: date
    hasta: date
    trades_cerrados: int = 0
    ganadores: int = 0
    perdedores: int = 0
    pnl_total: float = 0.0
    mejor_trade: float = 0.0
    peor_trade: float = 0.0
    entradas_ejecutadas: int = 0

    # --- Operaciones apartadas de las métricas -----------------------------
    # Mientras `allow_execution_with_delayed_price` esté activo, las entradas
    # hechas con precio diferido son estadísticamente distintas de las hechas
    # con precio en vivo: el límite se pone con ~15 min de retraso, así que su
    # slippage y su tasa de llenado no describen el sistema que se quiere
    # validar. Se cuentan aparte en lugar de descartarlas en silencio.
    trades_excluidos: int = 0
    excluidos_por_motivo: Dict[str, int] = field(default_factory=dict)
    """Cuántos trades se excluyeron por cada motivo.

    Sin esto el reporte solo sabe QUE algo está excluido. Al cerrar los 30 días
    hace falta distinguir "precio diferido" —un problema de infraestructura que
    se arregla— de "intervención manual" —una decisión humana que no mide la
    estrategia.
    """
    pnl_excluidos: float = 0.0
    ganadores_excluidos: int = 0

    slippage_muestras: int = 0
    slippage_pct_total: float = 0.0
    slippage_muestras_diferidas: int = 0
    slippage_pct_total_diferidas: float = 0.0

    @property
    def slippage_medio_pct(self) -> Optional[float]:
        """Slippage medio de las entradas con precio EN VIVO.

        Returns:
            El promedio en porcentaje, o ``None`` si no hubo muestras válidas.
        """
        if self.slippage_muestras == 0:
            return None
        return self.slippage_pct_total / self.slippage_muestras

    @property
    def slippage_medio_diferido_pct(self) -> Optional[float]:
        """Slippage medio de las entradas con precio DIFERIDO.

        Returns:
            El promedio en porcentaje, o ``None`` si no hubo muestras válidas.
        """
        if self.slippage_muestras_diferidas == 0:
            return None
        return self.slippage_pct_total_diferidas / self.slippage_muestras_diferidas

    def calibracion_deslizamiento(
        self, supuesto_fraccion: float, minimo_muestras: int
    ) -> Optional[str]:
        """Compara el deslizamiento real con el que asumió el estudio.

        El ``+4.490.705`` de la validación depende de este supuesto: medido el
        05/10/2026, la estrategia cruza a negativo en **80 puntos básicos** de
        deslizamiento y el estudio asumió 60. El margen entero son 20.

        PERO el deslizamiento realizado NO PUEDE rebasar ese margen, y por eso
        esta comparación no es la que parece. El bot entra con una orden LÍMITE
        en ``precio_referencia × (1 + margen)``, y una límite se ejecuta a su
        precio **o mejor**. El deslizamiento está acotado por construcción.

        Así que esta función hace dos cosas distintas:

        1. **Avisa si el deslizamiento SUPERA el tope.** Eso es estructuralmente
           imposible con una orden límite, así que si pasa es un defecto —una
           orden a mercado colada, un fill parcial mal promediado, o una
           referencia que no es la que se cree.
        2. **Dice dónde dentro del rango se está llenando**, que sí es señal de
           calidad de ejecución: llenar siempre pegado al tope significa que el
           precio corrió durante los 15 minutos de retraso del dato.

        Lo que esta cifra NO mide, y es el coste real del dato diferido: las
        entradas que **no se llenan**. Si el precio corre más que el margen, la
        orden TIF=DAY expira — medido, le pasa al 36,4% de las recomendaciones
        del lunes. Eso lo mide el libro sombra, no esto.

        UNIDADES, que es donde esto se equivoca en silencio: la bitácora guarda
        ``slippage_pct`` en PORCENTAJE —``order_executor`` lo multiplica por
        100— y la configuración usa FRACCIONES como el resto de sus porcentajes.
        La conversión ocurre aquí, en un único sitio, y hay un test que la fija.

        Args:
            supuesto_fraccion: El supuesto del estudio, en fracción (0.006).
            minimo_muestras: Entradas mínimas para que la media signifique algo.

        Returns:
            La línea para el informe, o ``None`` si no hay nada que comparar.
        """
        medido_pct = self.slippage_medio_diferido_pct
        if medido_pct is None:
            return None

        supuesto_pct = supuesto_fraccion * 100.0

        if self.slippage_muestras_diferidas < minimo_muestras:
            return (
                f"   Deslizamiento: {medido_pct:+.3f}% en "
                f"{self.slippage_muestras_diferidas} entrada(s) · el estudio asumió "
                f"{supuesto_pct:.3f}%. Hacen falta {minimo_muestras} para comparar: con "
                f"menos, una sola ejecución mala mueve la media."
            )

        # Medio centavo de redondeo del límite sobre el precio más bajo del
        # universo. Sin tolerancia, un símbolo barato dispararía la alarma por
        # aritmética y no por un defecto.
        tolerancia_pct = 0.05

        if medido_pct > supuesto_pct + tolerancia_pct:
            return (
                f"   🔴 Deslizamiento: {medido_pct:+.3f}% en "
                f"{self.slippage_muestras_diferidas} entradas, por encima del tope de "
                f"{supuesto_pct:.3f}% que impone la orden límite. Eso NO debería poder "
                f"pasar: revisa si se coló una orden a mercado o si el precio de "
                f"referencia no es el que se cree."
            )

        # Dentro del tope, lo informativo es DÓNDE: pegado al tope significa que
        # el precio corrió durante los 15 minutos de retraso del dato.
        uso = medido_pct / supuesto_pct if supuesto_pct else 0.0
        if uso >= 0.8:
            calidad = "pegado al tope: el precio corre durante el retraso del dato"
        elif uso >= 0.4:
            calidad = "a media banda"
        else:
            calidad = "holgado: se está entrando cerca del precio de referencia"

        return (
            f"   Deslizamiento: {medido_pct:+.3f}% de un tope de {supuesto_pct:.3f}% "
            f"en {self.slippage_muestras_diferidas} entradas · {calidad}. "
            f"El coste del dato diferido NO está aquí sino en las entradas que no "
            f"llegan a llenarse; eso lo mide el libro sombra."
        )

    @property
    def metricas_contaminadas(self) -> bool:
        """``True`` si TODO lo cerrado en el periodo quedó apartado.

        Sirve para no presentar un informe vacío como si no hubiera pasado
        nada: "cero operaciones" y "todas las operaciones apartadas" exigen
        mensajes distintos.
        """
        return self.trades_cerrados == 0 and self.trades_excluidos > 0

    @property
    def win_rate(self) -> Optional[float]:
        """Porcentaje de operaciones ganadoras.

        Returns:
            El win rate en porcentaje, o ``None`` si no hubo cierres. Se
            devuelve ``None`` y no cero a propósito: "cero operaciones" y "cero
            aciertos" son cosas muy distintas y confundirlas dispararía alertas
            falsas en semanas sin actividad.
        """
        if self.trades_cerrados == 0:
            return None
        return self.ganadores / self.trades_cerrados * 100

    @property
    def pnl_promedio(self) -> float:
        """P&L promedio por operación cerrada."""
        return self.pnl_total / self.trades_cerrados if self.trades_cerrados else 0.0

    @property
    def pnl_realizado_total(self) -> float:
        """P&L real del periodo: el de estrategia más el apartado.

        `pnl_total` es la cifra analítica — mide solo lo que decidió la
        estrategia, y por diseño dejar algo fuera de esa cifra no lo saca de
        la cuenta. El domingo 13/09/2026 el titular del reporte decía
        "P&L $0.00" en una semana en la que la cuenta perdió $26.268,55
        reales: el cierre que se los llevó (NVDA, entrada a precio diferido)
        estaba correctamente apartado de las métricas, pero no aparecía en
        ningún lado como la cifra principal. `pnl_realizado_total` es la que
        coincide con el estado de cuenta — la que hay que mostrar cuando lo
        que importa es cuánto dinero real se movió, no cuánto midió la
        estrategia.

        Returns:
            La suma de `pnl_total` y `pnl_excluidos`.
        """
        return self.pnl_total + self.pnl_excluidos


# Explicación de cada motivo de exclusión, en el orden en que se muestran. El
# orden es fijo y no el del diccionario para que dos reportes con los mismos
# motivos se lean igual; comparar informes de semanas distintas es la mitad de
# para qué existe este reporte.
_EXPLICACION_POR_MOTIVO: List[tuple[str, str]] = [
    (
        # Cubo compartido por DOS causas distintas, no solo la que da nombre a
        # la clave: una entrada a precio diferido, o un cierre cuyo precio de
        # SALIDA se desconoció (p.ej. el bot se reinició antes de leer la
        # ejecución — ver TestCierresSinPrecioConocido). Ninguna entrada aquí
        # lleva `motivo_exclusion` propio, así que el texto no puede afirmar
        # cuál de las dos pasó: decir siempre "la entrada no fue en vivo"
        # acusaría de un problema de datos de entrada a un cierre cuya entrada
        # fue perfectamente en vivo.
        "precio_diferido",
        "Precio de entrada no en vivo, o precio de salida desconocido: {n}. "
        "En ninguno de los dos casos el resultado refleja una ejecución "
        "normal, así que no miden el sistema que se valida.",
    ),
    (
        "intervencion_manual",
        "Cerradas a mano (`/cerrar`): {n}. Miden la decisión del operador, no la "
        "estrategia.",
    ),
]


def _motivos_de_exclusion(por_motivo: Dict[str, int]) -> List[str]:
    """Explica, motivo a motivo, por qué se apartaron esas operaciones.

    Args:
        por_motivo: Cuántos cierres cayeron en cada motivo.

    Returns:
        Una línea por motivo presente. Vacía si no hay ninguno.
    """
    lineas = [
        f"• {plantilla.format(n=por_motivo[motivo])}"
        for motivo, plantilla in _EXPLICACION_POR_MOTIVO
        if por_motivo.get(motivo)
    ]
    # Un motivo nuevo en la bitácora no puede desaparecer del informe solo por
    # no tener todavía su frase escrita: se muestra en crudo. Callarlo dejaría
    # la suma de motivos por debajo del total sin decir a costa de qué.
    conocidos = {motivo for motivo, _ in _EXPLICACION_POR_MOTIVO}
    lineas.extend(
        f"• Apartadas por «{motivo}»: {cantidad}."
        for motivo, cantidad in sorted(por_motivo.items())
        if motivo not in conocidos and cantidad
    )
    return lineas


@dataclass
class ReporteSemanal:
    """Reporte completo de una semana.

    Attributes:
        generado_utc: Cuándo se generó.
        semana: Métricas de la semana en curso.
        mes: Métricas acumuladas del mes.
        patrimonio: Patrimonio líquido actual, si se conoce.
        drawdown_actual: Caída desde el pico, como fracción.
        drawdown_limite: Límite configurado de drawdown.
        gasto_ia_usd: Gasto acumulado de Claude API este mes.
        gasto_ia_limite: Presupuesto mensual.
        gasto_ia_porcentaje: Porcentaje consumido.
        win_rates_recientes: Win rate de cada una de las últimas semanas.
        win_rate_esperado: Acierto medido de ``dolor_esperado``, como fracción.
        equilibrio: Acierto con el que el sistema empata en teoría,
            ``1 / (1 + ratio)``, con el ratio del YAML.
        desconexiones_semana: Cuántas desconexiones hubo.
        texto_conexion: Resumen de salud de conexión.
        sobre_de_dolor: Comparación del dolor actual contra el medido. Va en el
            reporte semanal porque es el momento en que el operador decide si
            sigue: con 25% de acierto, saber que una racha de siete es rutinaria
            es lo que evita apagar el bot justo antes de la que la paga.
    """

    generado_utc: str
    semana: MetricasPeriodo
    mes: MetricasPeriodo
    patrimonio: Optional[float] = None
    drawdown_actual: float = 0.0
    drawdown_limite: float = 0.20
    gasto_ia_usd: float = 0.0
    gasto_ia_limite: float = 15.0
    gasto_ia_porcentaje: float = 0.0
    win_rates_recientes: List[tuple] = field(default_factory=list)
    win_rate_esperado: Optional[float] = None
    equilibrio: Optional[float] = None
    desconexiones_semana: int = 0
    texto_conexion: str = ""
    zona_usuario: Any = None
    zona_mercado: Any = None
    sobre_de_dolor: Any = None
    referencia_dolor: Dict[str, Any] = field(default_factory=dict)

    def como_mensaje(self) -> str:
        """Construye el mensaje de Telegram del reporte.

        Returns:
            Texto formateado listo para enviar.
        """
        generado = desde_iso_utc(self.generado_utc)
        cabecera = (
            formatear_para_usuario(generado, self.zona_usuario, self.zona_mercado)
            if generado and self.zona_usuario
            else self.generado_utc
        )

        def _apartadas(metricas: MetricasPeriodo) -> List[str]:
            """Detalla las operaciones que no cuentan para las métricas."""
            if metricas.trades_excluidos == 0:
                return []
            perdedoras = metricas.trades_excluidos - metricas.ganadores_excluidos
            lineas = [
                f"⚠️ Apartadas de las métricas: {metricas.trades_excluidos} "
                f"({metricas.ganadores_excluidos} ganadoras / {perdedoras} perdedoras), "
                f"P&L ${metricas.pnl_excluidos:,.2f}",
            ]
            # Una sola frase para todos los motivos acusaba al dato diferido de
            # cierres que decidió el operador. No es un matiz de redacción: los
            # dos motivos llevan a acciones opuestas —arreglar la suscripción de
            # datos, o revisar por qué se está interviniendo a mano— y quien lea
            # el motivo equivocado trabajará sobre el problema equivocado.
            lineas.extend(_motivos_de_exclusion(metricas.excluidos_por_motivo))
            # `slippage_medio_diferido_pct` se calcula sobre TODAS las entradas
            # con dato diferido del periodo, estén o no ya cerradas — no solo
            # sobre las que aparecen en `excluidos_por_motivo`. Mostrarlo sin
            # comprobar que el cubo `precio_diferido` esté realmente presente
            # le colgaría una cifra de entrada diferida a un bloque de
            # apartadas que, por ejemplo, solo contiene un cierre manual: dos
            # motivos sin relación entre sí.
            if (
                metricas.excluidos_por_motivo.get("precio_diferido")
                and metricas.slippage_medio_diferido_pct is not None
            ):
                lineas.append(
                    f"Slippage medio de esas entradas: "
                    f"{metricas.slippage_medio_diferido_pct:+.3f}%"
                )
            return lineas

        def _bloque(metricas: MetricasPeriodo) -> List[str]:
            """Formatea las cifras de un periodo."""
            if metricas.trades_cerrados == 0:
                # "Cero operaciones" y "todas apartadas" son cosas distintas y
                # dan lugar a decisiones distintas: la primera es una semana
                # tranquila, la segunda es un informe sin validez estadística.
                resumen = (
                    "Sin operaciones cerradas que cuenten para las métricas: "
                    "TODAS las del periodo quedaron apartadas."
                    if metricas.metricas_contaminadas
                    else "Sin operaciones cerradas en el periodo."
                )
                lineas = [
                    f"*{metricas.etiqueta}* ({metricas.desde} → {metricas.hasta})",
                    f"Entradas abiertas: {metricas.entradas_ejecutadas}",
                    resumen,
                ]
                if metricas.trades_excluidos > 0:
                    # El 13/09/2026 este bloque no tenía ninguna línea de P&L
                    # y el reporte salió con "P&L $0.00" en una semana con
                    # $-26.268,55 reales: "cero cierres que cuentan" no puede
                    # leerse como "cero dinero se movió".
                    icono_real = "🟢" if metricas.pnl_realizado_total >= 0 else "🔴"
                    lineas.append(
                        f"{icono_real} P&L real: ${metricas.pnl_realizado_total:,.2f} "
                        "(0 cuentan para la estrategia — todo quedó apartado)"
                    )
                lineas.extend(_apartadas(metricas))
                lineas.append("")
                return lineas
            if metricas.trades_excluidos > 0:
                # No basta con no mentir en el bloque de "cero cierres": si
                # HAY cierres de estrategia y ADEMÁS hay apartados, titular
                # solo con `pnl_total` etiquetado como "P&L" a secas es el
                # mismo error que el 13/09/2026 — una cifra parcial
                # presentada como si fuera el total. La cifra que coincide
                # con la cuenta va primero, y la de estrategia se nombra
                # aparte para que no se puedan confundir.
                icono_real = "🟢" if metricas.pnl_realizado_total >= 0 else "🔴"
                primera_linea_pnl = (
                    f"{icono_real} P&L real: ${metricas.pnl_realizado_total:,.2f} "
                    f"(estrategia: ${metricas.pnl_total:,.2f})"
                )
            else:
                icono = "🟢" if metricas.pnl_total >= 0 else "🔴"
                primera_linea_pnl = f"{icono} P&L: ${metricas.pnl_total:,.2f}"
            lineas = [
                f"*{metricas.etiqueta}* ({metricas.desde} → {metricas.hasta})",
                primera_linea_pnl,
                f"Operaciones cerradas: {metricas.trades_cerrados} "
                f"({metricas.ganadores} ganadoras / {metricas.perdedores} perdedoras)",
                f"Win rate: {metricas.win_rate:.1f}%",
                f"Promedio por operación: ${metricas.pnl_promedio:,.2f}",
                f"Mejor: ${metricas.mejor_trade:,.2f} · Peor: ${metricas.peor_trade:,.2f}",
                f"Entradas abiertas: {metricas.entradas_ejecutadas}",
            ]
            if metricas.slippage_medio_pct is not None:
                lineas.append(
                    f"Slippage medio de entrada: {metricas.slippage_medio_pct:+.3f}% "
                    f"({metricas.slippage_muestras} muestras)"
                )
            lineas.extend(_apartadas(metricas))
            lineas.append("")
            return lineas

        partes = ["📊 *REPORTE SEMANAL DE DESEMPEÑO*", ""]
        partes.extend(_bloque(self.semana))
        partes.extend(_bloque(self.mes))

        # --- Comparación contra lo medido ---------------------------------------
        # Las dos cifras salen del YAML y no de un número escrito aquí: hasta el
        # 27/10/2026 decía "baseline esperado: 60-65%", de la época del R:B 1.5,
        # mientras `dolor_esperado` medía un 25% (M-66).
        partes.append("*Contra lo esperado*")
        if self.semana.win_rate is None:
            partes.append("Sin operaciones cerradas esta semana: no hay win rate que comparar.")
        else:
            referencia = []
            if self.win_rate_esperado is not None:
                referencia.append(f"acierto esperado medido: {self.win_rate_esperado:.0%}")
            if self.equilibrio is not None:
                referencia.append(f"equilibrio teórico: {self.equilibrio:.0%}")
            partes.append(
                f"Win rate de la semana: {self.semana.win_rate:.1f}%"
                + (f" ({'; '.join(referencia)})" if referencia else "")
            )
        if self.win_rates_recientes:
            historico = " · ".join(
                f"{etiqueta}: {'—' if valor is None else f'{valor:.0f}%'}"
                for etiqueta, valor in self.win_rates_recientes
            )
            partes.append(f"Últimas semanas: {historico}")
        partes.append("")

        # --- Riesgo -------------------------------------------------------------
        partes.append("*Riesgo*")
        if self.patrimonio is not None:
            partes.append(f"Patrimonio: ${self.patrimonio:,.2f}")
            partes.append(
                f"Drawdown actual: {self.drawdown_actual:.2%} "
                f"(límite: {self.drawdown_limite:.0%})"
            )
        else:
            partes.append(
                "No se pudo leer el patrimonio en IB, así que se omiten patrimonio y drawdown."
            )
        partes.append("")

        # --- Sobre de dolor -------------------------------------------------------
        # Va JUNTO al riesgo y antes del coste, porque responde a la misma
        # pregunta que el operador se hace mirando el drawdown: ¿esto es normal
        # o se rompió algo? Sin esta comparación, una racha rutinaria se lee
        # como avería.
        if self.sobre_de_dolor is not None:
            partes.extend(self.sobre_de_dolor.como_lineas())

            # La calibración del deslizamiento va aquí y no en el bloque del
            # periodo porque contesta la misma pregunta que el sobre: ¿lo que
            # veo encaja con lo que se midió? Y porque el supuesto de coste es
            # lo que sostiene el número de referencia del estudio.
            linea = self.mes.calibracion_deslizamiento(
                float(self.referencia_dolor.get("deslizamiento_supuesto_pct", 0.006)),
                int(self.referencia_dolor.get("minimo_entradas_para_calibrar", 10)),
            )
            if linea:
                partes.append(linea)
            partes.append("")

        # --- Costo de IA ----------------------------------------------------------
        partes.extend(
            [
                "*Costo de Claude API (mes en curso)*",
                f"${self.gasto_ia_usd:.2f} de ${self.gasto_ia_limite:.2f} "
                f"({self.gasto_ia_porcentaje:.0f}%)",
                "",
            ]
        )

        # --- Conexión --------------------------------------------------------------
        partes.extend(["*Salud de conexión*", self.texto_conexion, ""])

        partes.append(f"_{cabecera}_")
        return "\n".join(partes)


class PerformanceReporter:
    """Calcula métricas de desempeño y genera el reporte semanal.

    Attributes:
        config: Configuración global.
        journal: Bitácora de operaciones.
        risk_manager: Gestor de riesgo (para drawdown y gasto de IA).
        estado_conexion: Estado escrito por health-check.service.
    """

    def __init__(
        self,
        config: Any,
        journal: TradeJournal,
        risk_manager: RiskManager,
        estado_conexion: Optional[ConnectionStateStore] = None,
    ) -> None:
        """Inicializa el reporteador.

        Args:
            config: Configuración global.
            journal: Bitácora de operaciones.
            risk_manager: Gestor de riesgo.
            estado_conexion: Almacén del estado de conexión.
        """
        self.config = config
        self.journal = journal
        self.risk_manager = risk_manager
        self.estado_conexion = estado_conexion

    @property
    def _config_reporte(self) -> Dict[str, Any]:
        """Sección ``performance_reporting`` de config.yaml."""
        return self.config.performance_reporting

    # ------------------------------------------------------------- métricas
    def calcular_metricas(self, etiqueta: str, desde: date, hasta: date) -> MetricasPeriodo:
        """Calcula las métricas de desempeño de un rango de fechas.

        Args:
            etiqueta: Nombre legible del periodo.
            desde: Fecha inicial, inclusive.
            hasta: Fecha final, inclusive.

        Returns:
            Las métricas del periodo.
        """
        metricas = MetricasPeriodo(etiqueta=etiqueta, desde=desde, hasta=hasta)

        cierres = self.journal.eventos(
            tipos=[
                TipoEvento.POSICION_CERRADA,
                TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION,
                # Un cierre manual es una operación cerrada como cualquier
                # otra: dejarlo fuera de la consulta lo borraba del informe
                # entero, y una posición liquidada a mano que no aparece por
                # ningún lado se lee como una posición que nunca existió. Entra
                # para poder decir que se aparta —su `excluir_de_metricas`
                # garantiza que jamás llegue al win rate— y con qué P&L.
                TipoEvento.CIERRE_MANUAL,
                # Un parcial manual no cierra la posición, pero mueve dinero
                # real. Fuera de esta consulta su P&L no entra en `pnl_total`
                # (correcto: no lo decidió la estrategia) y tampoco en
                # `pnl_excluidos`, así que se esfumaba de TODOS los agregados y
                # una venta de media posición no dejaba rastro en ningún
                # informe. Entra por lo mismo que `CIERRE_MANUAL`: para poder
                # decir que se aparta y con cuánto.
                TipoEvento.CIERRE_PARCIAL_MANUAL,
            ],
            desde_fecha_mercado=desde,
            hasta_fecha_mercado=hasta,
        )
        entradas = self._entradas_para_atribucion(desde, hasta)

        for evento in cierres:
            # Tres motivos independientes para apartar un cierre: que su
            # entrada se hiciera con precio no en vivo, que del propio cierre no
            # se conozca el precio de salida (y por tanto su P&L sea inventado),
            # o que lo cerrara el operador a mano.
            detalle = evento.detalle or {}
            propio = bool(detalle.get("excluir_de_metricas", False))
            if propio or self._entrada_de_origen_excluida(evento, entradas):
                metricas.trades_excluidos += 1
                # Un cierre apartado por su ENTRADA no lleva motivo escrito: el
                # dato diferido está en el evento de entrada, no aquí. Ese es el
                # caso que cubre el respaldo, y por eso no puede ser un
                # `.get(clave, defecto)` a secas: los motivos ausentes y los
                # vacíos tienen que caer los dos del mismo lado o el desglose
                # dejaría de sumar `trades_excluidos`.
                motivo = str(detalle.get("motivo_exclusion") or "precio_diferido")
                metricas.excluidos_por_motivo[motivo] = (
                    metricas.excluidos_por_motivo.get(motivo, 0) + 1
                )
                metricas.pnl_excluidos += evento.pnl_realizado
                if evento.pnl_realizado > 0:
                    metricas.ganadores_excluidos += 1
                continue

            metricas.trades_cerrados += 1
            metricas.pnl_total += evento.pnl_realizado
            if evento.pnl_realizado > 0:
                metricas.ganadores += 1
                metricas.mejor_trade = max(metricas.mejor_trade, evento.pnl_realizado)
            else:
                metricas.perdedores += 1
                metricas.peor_trade = min(metricas.peor_trade, evento.pnl_realizado)

        self._acumular_slippage(metricas, desde, hasta)
        metricas.entradas_ejecutadas = self.journal.trades_en_rango(desde, hasta)
        return metricas

    def _entradas_para_atribucion(self, desde: date, hasta: date) -> List[Any]:
        """Recupera las entradas que pueden explicar los cierres del periodo.

        Se mira hacia atrás más allá de ``desde`` porque una posición de swing
        se abre una semana y se cierra otra: limitar la búsqueda al periodo
        dejaría sin atribuir precisamente los cierres más largos.

        Args:
            desde: Fecha inicial del periodo.
            hasta: Fecha final del periodo.

        Returns:
            Las entradas ejecutadas, de la más antigua a la más reciente.
        """
        margen = int(self._config_reporte.get("entry_attribution_lookback_days", 120))
        return self.journal.eventos(
            tipos=[TipoEvento.ENTRADA_EJECUTADA],
            desde_fecha_mercado=desde - timedelta(days=margen),
            hasta_fecha_mercado=hasta,
        )

    @staticmethod
    def _entrada_de_origen_excluida(cierre: Any, entradas: List[Any]) -> bool:
        """Decide si un cierre viene de una entrada apartada de las métricas.

        La atribución se apoya en una invariante del sistema: **no hay más de
        una posición abierta por símbolo a la vez** (lo garantiza la prevención
        de apilamiento). Por eso el cierre de un símbolo corresponde
        necesariamente a la última entrada de ese mismo símbolo anterior a él.

        Args:
            cierre: Evento de cierre.
            entradas: Entradas ejecutadas, ordenadas por antigüedad.

        Returns:
            ``True`` si la entrada de origen se hizo con precio no en vivo.
        """
        candidatas = [
            e
            for e in entradas
            if e.simbolo == cierre.simbolo and e.timestamp_utc <= cierre.timestamp_utc
        ]
        if not candidatas:
            # Sin entrada atribuible no se aparta nada: apartar por defecto
            # borraría del informe operaciones anteriores a que este registro
            # existiera, que son válidas.
            return False

        origen = max(candidatas, key=lambda e: e.timestamp_utc)
        return bool((origen.detalle or {}).get("excluir_de_metricas", False))

    def _acumular_slippage(self, metricas: MetricasPeriodo, desde: date, hasta: date) -> None:
        """Suma el slippage de las entradas del periodo, separado por calidad.

        Mezclar ambos grupos haría el promedio inservible: el slippage con dato
        diferido mide el retraso del dato, no la calidad de ejecución.

        Args:
            metricas: Métricas a rellenar, se modifican en el sitio.
            desde: Fecha inicial, inclusive.
            hasta: Fecha final, inclusive.
        """
        for evento in self.journal.eventos(
            tipos=[TipoEvento.ENTRADA_EJECUTADA],
            desde_fecha_mercado=desde,
            hasta_fecha_mercado=hasta,
        ):
            detalle = evento.detalle or {}
            slippage = detalle.get("slippage_pct")
            if slippage is None:
                continue

            if detalle.get("excluir_de_metricas", False):
                metricas.slippage_muestras_diferidas += 1
                metricas.slippage_pct_total_diferidas += float(slippage)
            else:
                metricas.slippage_muestras += 1
                metricas.slippage_pct_total += float(slippage)

    def win_rates_por_semana(self, semanas: int, hasta: date) -> List[tuple]:
        """Calcula el win rate de cada una de las últimas N semanas.

        Args:
            semanas: Cuántas semanas hacia atrás.
            hasta: Fecha de referencia (última semana incluida).

        Returns:
            Lista de tuplas ``(etiqueta, win_rate)``, de la más antigua a la más
            reciente. El win rate es ``None`` en semanas sin cierres.
        """
        resultado: List[tuple] = []
        lunes_actual = hasta - timedelta(days=hasta.weekday())

        for indice in range(semanas - 1, -1, -1):
            inicio = lunes_actual - timedelta(weeks=indice)
            fin = inicio + timedelta(days=6)
            metricas = self.calcular_metricas(f"S-{indice}", inicio, fin)
            etiqueta = "esta" if indice == 0 else f"-{indice}"
            resultado.append((etiqueta, metricas.win_rate))

        return resultado

    # -------------------------------------------------------------- reporte
    def _sobre_de_dolor(self, hoy: date) -> Any:
        """Compara el dolor acumulado de la cuenta contra el medido.

        La racha se calcula sobre el HISTORIAL COMPLETO, no sobre la semana: una
        racha perdedora no se reinicia los lunes, y medirla por semana la
        partiría justo cuando empieza a doler.

        Aparta las mismas operaciones que el win rate —las de precio diferido,
        las de cierre manual y las de P&L desconocido— reutilizando el filtro de
        ``calcular_metricas``. Si la racha contara operaciones que el win rate
        no cuenta, las dos cifras del mismo reporte hablarían de poblaciones
        distintas.

        Args:
            hoy: Fecha de referencia, en zona de mercado.

        Returns:
            El :class:`SobreDeDolor`, o ``None`` si no se pudo construir.
        """
        from src.compliance import sobre_de_dolor

        try:
            # Desde el principio de los tiempos del bot: la racha es acumulada.
            desde = date(2026, 1, 1)
            cierres = self.journal.eventos(
                tipos=[
                    TipoEvento.POSICION_CERRADA,
                    TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION,
                ],
                desde_fecha_mercado=desde,
                hasta_fecha_mercado=hoy,
            )
            entradas = self._entradas_para_atribucion(desde, hoy)

            operaciones: List[Tuple[date, float]] = []
            for evento in cierres:
                detalle = evento.detalle or {}
                if bool(detalle.get("excluir_de_metricas", False)):
                    continue
                if self._entrada_de_origen_excluida(evento, entradas):
                    continue
                try:
                    fecha = date.fromisoformat(evento.fecha_mercado)
                except ValueError:
                    continue
                operaciones.append((fecha, evento.pnl_realizado))

            return sobre_de_dolor.construir(
                operaciones=operaciones,
                referencia=self.config.risk.get("dolor_esperado", {}) or {},
                hoy=hoy,
            )
        except Exception as error:
            # El sobre es informativo. Si falla, el reporte sale sin él en vez
            # de no salir: el usuario necesita el resto más que esta sección.
            logger.exception("No se pudo construir el sobre de dolor: %s", error)
            return None

    def generar_reporte_semanal(
        self,
        fecha_referencia: Optional[date] = None,
        resumen_cuenta: Optional[Any] = None,
    ) -> ReporteSemanal:
        """Genera el reporte completo de la semana.

        Args:
            fecha_referencia: Día de referencia. Por defecto, hoy en zona de
                mercado.
            resumen_cuenta: Cifras actuales de la cuenta. Si no se pasa, el
                reporte omite el patrimonio y el drawdown en vez de inventarlos:
                mostrar un drawdown calculado a medias sería peor que no
                mostrarlo, porque es una de las cifras sobre las que el usuario
                decide si sigue operando.

        Returns:
            El reporte listo para enviarse.
        """
        hoy = fecha_referencia or ahora_utc().astimezone(self.config.market_timezone).date()

        lunes = hoy - timedelta(days=hoy.weekday())
        inicio_mes = hoy.replace(day=1)

        semana = self.calcular_metricas("Semana en curso", lunes, hoy)
        mes = self.calcular_metricas("Mes en curso", inicio_mes, hoy)

        win_rates = self.win_rates_por_semana(6, hoy)
        # Lo "normal" sale de lo MEDIDO, no de un número escrito: el acierto de
        # `dolor_esperado` y el equilibrio teórico del ratio, 1 / (1 + R:B).
        esperado = (self.config.risk.get("dolor_esperado", {}) or {}).get("win_rate_esperado")
        ratio = self.config.risk.get("stop_and_target", {}).get("min_risk_reward_ratio")

        # --- Riesgo y gasto -------------------------------------------------------
        gasto = self.risk_manager.estado_gasto_ia()
        pico = self.risk_manager.pico_patrimonio()

        patrimonio: Optional[float] = None
        drawdown = 0.0
        if resumen_cuenta is not None:
            patrimonio = float(resumen_cuenta.patrimonio_liquido)
            if pico > 0:
                drawdown = max(0.0, (pico - patrimonio) / pico)

        # --- Conexión ---------------------------------------------------------------
        texto_conexion = "No hay datos de conexión (¿corre health-check.service?)."
        desconexiones_semana = 0

        if self.estado_conexion is not None:
            estado = self.estado_conexion.leer()
            for registro in estado.historial:
                inicio = desde_iso_utc(registro.get("inicio_utc"))
                if inicio and inicio.astimezone(self.config.market_timezone).date() >= lunes:
                    desconexiones_semana += 1

            if estado.conectado:
                texto_conexion = (
                    f"✅ Conectado. {desconexiones_semana} desconexión(es) esta semana."
                )
            else:
                texto_conexion = (
                    f"❌ Desconectado ahora mismo. {desconexiones_semana} desconexión(es) "
                    f"esta semana. Usa /reconnect_status para el detalle."
                )

        reporte = ReporteSemanal(
            generado_utc=ahora_utc().isoformat(),
            semana=semana,
            mes=mes,
            patrimonio=patrimonio,
            drawdown_actual=drawdown,
            drawdown_limite=float(self.config.risk["limits"]["max_drawdown"]),
            gasto_ia_usd=gasto.gastado_usd,
            gasto_ia_limite=gasto.limite_usd,
            gasto_ia_porcentaje=gasto.porcentaje,
            win_rates_recientes=win_rates,
            win_rate_esperado=None if esperado is None else float(esperado),
            equilibrio=None if not ratio else 1.0 / (1.0 + float(ratio)),
            desconexiones_semana=desconexiones_semana,
            texto_conexion=texto_conexion,
            zona_usuario=self.config.user_timezone,
            zona_mercado=self.config.market_timezone,
            sobre_de_dolor=self._sobre_de_dolor(hoy),
            referencia_dolor=self.config.risk.get("dolor_esperado", {}) or {},
        )

        # Nombra las dos cifras, no solo la de estrategia: el 13/09/2026 el
        # log decía "P&L $0.00" (pnl_total) en una semana con $-26.268,55
        # reales apartados. Quien revise el log después no puede quedarse
        # con la misma imagen incompleta que tuvo quien leyó el Telegram.
        logger.info(
            "Reporte semanal generado: %s cierres, win rate %s, "
            "P&L estrategia $%.2f, P&L real $%.2f",
            semana.trades_cerrados,
            f"{semana.win_rate:.1f}%" if semana.win_rate is not None else "n/d",
            semana.pnl_total,
            semana.pnl_realizado_total,
        )
        return reporte
