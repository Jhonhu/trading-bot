"""Reporte de cumplimiento: rastro auditable de las decisiones del bot.

Mientras ``performance_reporter`` responde *"¿está ganando dinero?"*, este
módulo responde *"¿se respetaron las reglas?"*. Son preguntas distintas: un mes
rentable en el que se saltó un límite de riesgo es un mes en el que el sistema
falló, aunque el resultado fuera bueno.

Qué audita
----------
1. **PDT**: cuántos day trades se registraron y si se llegó a rozar el límite.
2. **Límites de riesgo**: cuántas veces se tocó cada uno y si la pausa se
   activó como debía.
3. **Aprobaciones**: cuántas recomendaciones se generaron, cuántas se
   aprobaron, cuántas se descartaron y cuántas expiraron sin respuesta.
4. **Protección**: si alguna posición quedó desprotegida y cómo se resolvió.
5. **Integridad**: si toda entrada ejecutada tiene su evento de protección
   correspondiente. Es la comprobación más importante del archivo — detecta
   posiciones que pudieron quedar vivas sin bracket.

El reporte se construye únicamente desde ``trade_journal.jsonl``, que es
append-only. Eso lo hace reconstruible a posteriori: se puede auditar un mes
pasado con exactamente los mismos datos que había entonces.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from src.compliance.trade_journal import TipoEvento, TradeJournal
from src.logger_config import get_logger
from src.timeutils import ahora_utc, dias_habiles_hacia_atras, formatear_para_usuario

logger = get_logger(__name__)


@dataclass
class HallazgoIntegridad:
    """Una inconsistencia detectada en la bitácora.

    Attributes:
        severidad: ``"critico"``, ``"advertencia"`` o ``"informativo"``.
        simbolo: Ticker afectado.
        descripcion: Qué se detectó.
        fecha: Día de mercado del evento.
    """

    severidad: str
    simbolo: str
    descripcion: str
    fecha: str


@dataclass
class ReporteCumplimiento:
    """Resultado completo de una auditoría de cumplimiento.

    Attributes:
        etiqueta: Nombre legible del periodo auditado.
        desde: Fecha inicial.
        hasta: Fecha final.
        recomendaciones_generadas: Cuántas se produjeron, de cualquier tipo.
        recomendaciones_ejecutables_generadas: De esas, cuántas se podían
            aprobar. Las de tipo ``estado_actual`` (MANTENER, CERRAR) son
            informativas: no hay ``/execute`` posible, así que compararlas con
            las aprobaciones produce tasas sin sentido.
        recomendaciones_aprobadas: Cuántas se ejecutaron con ``/execute``.
        recomendaciones_rechazadas: Cuántas se descartaron con ``/skip``.
        recomendaciones_expiradas: Cuántas EJECUTABLES caducaron sin que nadie
            respondiera. Son las señales que se dejaron pasar.
        expiraciones_informativas: Cuántas caducaron sin respuesta siendo de tipo
            ``estado_actual``. Se registran para poder auditarlas, pero quedan
            fuera del flujo de aprobación: nunca admitieron un ``/execute``.
        intentos_tardios: Cuántos ``/execute`` se rechazaron por llegar después
            de la ventana de vigencia. NO son lo mismo que las expiradas: aquí
            el usuario respondió, solo que tarde, y esa respuesta ya está
            representada. Contarlas juntas fue el defecto que hacía que el
            reporte publicara "expiradas sin respuesta" contando respuestas.
        entradas_ejecutadas: Entradas que llegaron al mercado.
        entradas_parciales: Fills parciales registrados.
        entradas_fallidas: Entradas que IB rechazó.
        protecciones_colocadas: Brackets de protección activados.
        protecciones_fallidas: Fallos al colocar protección.
        cierres_automaticos: Cierres forzados por fallo de protección.
        day_trades: Day trades del periodo.
        bloqueos_riesgo: Veces que el gestor de riesgo bloqueó algo.
        bloqueos_pdt: Veces que el checker de PDT bloqueó algo.
        bloqueos_psicologia: Veces que el checker psicológico bloqueó algo.
        pausas_activadas: Pausas que se activaron, con su origen.
        llamadas_ia: Llamadas a Claude y su costo acumulado.
        costo_ia_usd: Costo total de las llamadas del periodo.
        hallazgos: Inconsistencias detectadas.
    """

    etiqueta: str
    desde: date
    hasta: date
    recomendaciones_generadas: int = 0
    recomendaciones_ejecutables_generadas: int = 0
    recomendaciones_aprobadas: int = 0
    recomendaciones_rechazadas: int = 0
    recomendaciones_expiradas: int = 0
    expiraciones_informativas: int = 0
    intentos_tardios: int = 0
    entradas_ejecutadas: int = 0
    entradas_parciales: int = 0
    entradas_fallidas: int = 0
    entradas_no_llenadas: int = 0
    protecciones_colocadas: int = 0
    protecciones_fallidas: int = 0
    cierres_automaticos: int = 0
    day_trades: int = 0
    bloqueos_riesgo: int = 0
    bloqueos_pdt: int = 0
    bloqueos_psicologia: int = 0
    pausas_activadas: List[Dict[str, Any]] = field(default_factory=list)
    llamadas_ia: int = 0
    costo_ia_usd: float = 0.0
    hallazgos: List[HallazgoIntegridad] = field(default_factory=list)
    zona_usuario: Any = None
    zona_mercado: Any = None

    @property
    def hallazgos_criticos(self) -> List[HallazgoIntegridad]:
        """Solo los hallazgos de severidad crítica."""
        return [h for h in self.hallazgos if h.severidad == "critico"]

    @property
    def tasa_aprobacion(self) -> Optional[float]:
        """Porcentaje de aprobaciones sobre las recomendaciones que pedían una.

        El denominador son las respondidas más las que caducaron sin respuesta.
        Los intentos tardíos quedan fuera: esa recomendación ya aparece como
        aprobada o rechazada según lo que pasara después, y contarla otra vez la
        castigaría dos veces.

        Returns:
            El porcentaje, o ``None`` si no hubo recomendaciones que responder.
        """
        respondidas = self.recomendaciones_aprobadas + self.recomendaciones_rechazadas
        total = respondidas + self.recomendaciones_expiradas
        if total == 0:
            return None
        return self.recomendaciones_aprobadas / total * 100

    def como_mensaje(self) -> str:
        """Construye el mensaje de Telegram del reporte.

        Returns:
            Texto formateado listo para enviar.
        """
        partes = [
            f"🧾 *REPORTE DE CUMPLIMIENTO*",
            f"_{self.etiqueta}: {self.desde} → {self.hasta}_",
            "",
            "*Flujo de aprobación*",
            f"Recomendaciones generadas: {self.recomendaciones_generadas}",
            f"  Ejecutables (aprobables): {self.recomendaciones_ejecutables_generadas}",
            f"Aprobadas con /execute: {self.recomendaciones_aprobadas}",
            f"Descartadas con /skip: {self.recomendaciones_rechazadas}",
            f"Expiradas sin respuesta: {self.recomendaciones_expiradas}",
        ]

        if self.intentos_tardios:
            partes.append(f"/execute rechazados por llegar tarde: {self.intentos_tardios}")

        if self.tasa_aprobacion is not None:
            partes.append(f"Tasa de aprobación: {self.tasa_aprobacion:.0f}%")

        partes.extend(
            [
                "",
                "*Ejecución*",
                f"Entradas ejecutadas: {self.entradas_ejecutadas}",
                f"Fills parciales: {self.entradas_parciales}",
                f"Entradas fallidas: {self.entradas_fallidas}",
                f"Entradas no llenadas (el mercado no llegó): {self.entradas_no_llenadas}",
                "",
                "*Protección de capital*",
                f"Brackets colocados: {self.protecciones_colocadas}",
                f"Fallos al colocar protección: {self.protecciones_fallidas}",
                f"Cierres automáticos por fallo de protección: {self.cierres_automaticos}",
                "",
                "*Protecciones que actuaron*",
                f"Bloqueos por riesgo: {self.bloqueos_riesgo}",
                f"Bloqueos por PDT: {self.bloqueos_pdt}",
                f"Bloqueos por psicología: {self.bloqueos_psicologia}",
                f"Day trades registrados: {self.day_trades}",
                "",
            ]
        )

        if self.pausas_activadas:
            partes.append("*Pausas activadas*")
            for pausa in self.pausas_activadas:
                partes.append(
                    f"• {pausa.get('fecha', '?')} — `{pausa.get('tipo', '?')}` "
                    f"(origen: {pausa.get('origen', '?')})"
                )
            partes.append("")
        else:
            partes.extend(["*Pausas activadas:* ninguna", ""])

        partes.extend(
            [
                "*Costo de análisis*",
                f"Llamadas a Claude: {self.llamadas_ia}",
                f"Costo acumulado: ${self.costo_ia_usd:.2f}",
                "",
            ]
        )

        # --- Integridad -----------------------------------------------------------
        if not self.hallazgos:
            partes.append("✅ *Integridad:* sin inconsistencias detectadas.")
        else:
            criticos = self.hallazgos_criticos
            if criticos:
                partes.append(f"🚨 *Integridad: {len(criticos)} hallazgo(s) CRÍTICO(s)*")
                for hallazgo in criticos[:10]:
                    partes.append(f"• [{hallazgo.fecha}] {hallazgo.simbolo}: {hallazgo.descripcion}")
            otros = [h for h in self.hallazgos if h.severidad != "critico"]
            if otros:
                partes.append(f"\n⚠️ {len(otros)} advertencia(s):")
                for hallazgo in otros[:10]:
                    partes.append(f"• [{hallazgo.fecha}] {hallazgo.simbolo}: {hallazgo.descripcion}")

        generado = formatear_para_usuario(ahora_utc(), self.zona_usuario, self.zona_mercado) if self.zona_usuario else ""
        if generado:
            partes.append(f"\n_{generado}_")

        return "\n".join(partes)


class ComplianceReporter:
    """Audita la bitácora y verifica que se respetaron las reglas.

    Attributes:
        config: Configuración global.
        journal: Bitácora de operaciones.
        estado: Almacén de estado de trading.
    """

    def __init__(self, config: Any, journal: TradeJournal, estado: Any = None) -> None:
        """Inicializa el auditor.

        Args:
            config: Configuración global.
            journal: Bitácora de operaciones.
            estado: Almacén de estado de trading, opcional.
        """
        self.config = config
        self.journal = journal
        self.estado = estado

    # ---------------------------------------------------------------- auditar
    def auditar(self, etiqueta: str, desde: date, hasta: date) -> ReporteCumplimiento:
        """Audita un rango de fechas de mercado.

        Args:
            etiqueta: Nombre legible del periodo.
            desde: Fecha inicial, inclusive.
            hasta: Fecha final, inclusive.

        Returns:
            El reporte de cumplimiento.
        """
        reporte = ReporteCumplimiento(
            etiqueta=etiqueta,
            desde=desde,
            hasta=hasta,
            zona_usuario=self.config.user_timezone,
            zona_mercado=self.config.market_timezone,
        )

        eventos = self.journal.eventos(desde_fecha_mercado=desde, hasta_fecha_mercado=hasta)

        contadores = {
            TipoEvento.RECOMENDACION_GENERADA.value: "recomendaciones_generadas",
            TipoEvento.RECOMENDACION_APROBADA.value: "recomendaciones_aprobadas",
            TipoEvento.RECOMENDACION_RECHAZADA.value: "recomendaciones_rechazadas",
            TipoEvento.ENTRADA_EJECUTADA.value: "entradas_ejecutadas",
            TipoEvento.ENTRADA_PARCIAL.value: "entradas_parciales",
            TipoEvento.ENTRADA_FALLIDA.value: "entradas_fallidas",
            TipoEvento.ENTRADA_NO_LLENADA.value: "entradas_no_llenadas",
            TipoEvento.PROTECCION_COLOCADA.value: "protecciones_colocadas",
            TipoEvento.PROTECCION_FALLIDA.value: "protecciones_fallidas",
            TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION.value: "cierres_automaticos",
            TipoEvento.BLOQUEO_RIESGO.value: "bloqueos_riesgo",
            TipoEvento.BLOQUEO_PDT.value: "bloqueos_pdt",
            TipoEvento.BLOQUEO_PSICOLOGIA.value: "bloqueos_psicologia",
        }

        for evento in eventos:
            atributo = contadores.get(evento.tipo)
            if atributo:
                setattr(reporte, atributo, getattr(reporte, atributo) + 1)

            if evento.tipo == TipoEvento.RECOMENDACION_GENERADA.value:
                if evento.detalle.get("ejecutable"):
                    reporte.recomendaciones_ejecutables_generadas += 1

            if evento.tipo == TipoEvento.RECOMENDACION_EXPIRADA.value:
                # El valor por omisión es el pesimista a propósito: si un emisor
                # futuro olvidara la marca, el evento cuenta como caducada sin
                # respuesta y empeora la tasa de aprobación. Al revés se
                # ocultaría del denominador y el reporte quedaría halagador, que
                # en un informe de cumplimiento es el fallo peor.
                if not evento.detalle.get("sin_respuesta", True):
                    reporte.intentos_tardios += 1
                elif evento.detalle.get("ejecutable", True):
                    reporte.recomendaciones_expiradas += 1
                else:
                    # Un MANTENER o un CERRAR que caduca no es una señal
                    # desaprovechada: nunca admitió un /execute. Contarlo en el
                    # flujo de aprobación castigaría la tasa por un aviso que no
                    # se podía responder.
                    reporte.expiraciones_informativas += 1

            if evento.es_day_trade:
                reporte.day_trades += 1

            if evento.tipo == TipoEvento.LLAMADA_IA.value:
                reporte.llamadas_ia += 1
                reporte.costo_ia_usd += float(evento.detalle.get("costo_usd", 0.0) or 0.0)

            if evento.tipo == TipoEvento.PAUSA_ACTIVADA.value:
                reporte.pausas_activadas.append(
                    {
                        "fecha": evento.fecha_mercado,
                        "tipo": evento.detalle.get("tipo", "?"),
                        "origen": evento.detalle.get("origen", "?"),
                        "motivo": str(evento.detalle.get("motivo", ""))[:200],
                    }
                )

        reporte.hallazgos = self.verificar_integridad(desde, hasta)
        return reporte

    def verificar_integridad(self, desde: date, hasta: date) -> List[HallazgoIntegridad]:
        """Busca inconsistencias que impliquen capital desprotegido.

        La comprobación central: **toda entrada ejecutada debe tener su evento
        de protección colocada**. Si falta, hubo (o hay) una posición viva sin
        bracket, que es el escenario que todo el sistema existe para evitar.

        Args:
            desde: Fecha inicial, inclusive.
            hasta: Fecha final, inclusive.

        Returns:
            Lista de hallazgos, los críticos primero.
        """
        hallazgos: List[HallazgoIntegridad] = []
        eventos = self.journal.eventos(desde_fecha_mercado=desde, hasta_fecha_mercado=hasta)

        # --- Entradas sin protección ------------------------------------------
        # Se recorre en orden cronológico llevando cuenta de qué símbolos tienen
        # una entrada pendiente de que aparezca su protección.
        entradas_sin_proteger: Dict[str, Any] = {}

        for evento in eventos:
            if evento.tipo in (
                TipoEvento.ENTRADA_EJECUTADA.value,
                TipoEvento.ENTRADA_PARCIAL.value,
            ):
                entradas_sin_proteger[evento.simbolo] = evento

            elif evento.tipo == TipoEvento.PROTECCION_COLOCADA.value:
                entradas_sin_proteger.pop(evento.simbolo, None)

            elif evento.tipo == TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION.value:
                # La posición se cerró porque la protección falló. Está
                # resuelto, pero es un evento que merece constar en la auditoría.
                entradas_sin_proteger.pop(evento.simbolo, None)
                hallazgos.append(
                    HallazgoIntegridad(
                        severidad="advertencia",
                        simbolo=evento.simbolo,
                        fecha=evento.fecha_mercado,
                        descripcion=(
                            f"La posición se cerró automáticamente porque no se pudo colocar la "
                            f"protección tras {evento.detalle.get('intentos', '?')} intentos. "
                            f"Resuelto sin capital desprotegido, pero conviene revisar por qué "
                            f"falló la API de IB."
                        ),
                    )
                )

            elif evento.tipo == TipoEvento.POSICION_CERRADA.value:
                entradas_sin_proteger.pop(evento.simbolo, None)

        for simbolo, evento in entradas_sin_proteger.items():
            hallazgos.append(
                HallazgoIntegridad(
                    severidad="critico",
                    simbolo=simbolo,
                    fecha=evento.fecha_mercado,
                    descripcion=(
                        f"Se registró una entrada de {evento.cantidad} acciones a "
                        f"${evento.precio:.2f} pero NO consta el evento de protección colocada "
                        f"ni un cierre posterior. Verifica en IB que esa posición tenga su "
                        f"stop-loss y profit target activos."
                    ),
                )
            )

        # --- Fallos de protección sin resolución ----------------------------------
        fallos = [e for e in eventos if e.tipo == TipoEvento.PROTECCION_FALLIDA.value]
        for evento in fallos:
            posteriores = [
                e
                for e in eventos
                if e.simbolo == evento.simbolo
                and e.timestamp_utc > evento.timestamp_utc
                and e.tipo
                in (
                    TipoEvento.PROTECCION_COLOCADA.value,
                    TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION.value,
                    TipoEvento.POSICION_CERRADA.value,
                )
            ]
            if not posteriores:
                hallazgos.append(
                    HallazgoIntegridad(
                        severidad="critico",
                        simbolo=evento.simbolo,
                        fecha=evento.fecha_mercado,
                        descripcion=(
                            "Consta un fallo al colocar la protección sin ningún evento "
                            "posterior de protección colocada ni de cierre. Revisa la posición "
                            "en IB de inmediato."
                        ),
                    )
                )

        # --- Marcas de revisión manual pendientes ------------------------------------
        for evento in eventos:
            if evento.tipo == TipoEvento.REQUIERE_REVISION_MANUAL.value:
                hallazgos.append(
                    HallazgoIntegridad(
                        severidad="advertencia",
                        simbolo=evento.simbolo or "(sin símbolo)",
                        fecha=evento.fecha_mercado,
                        descripcion=(
                            f"Marcado para revisión manual. Origen: "
                            f"{evento.detalle.get('origen', 'no registrado')}."
                        ),
                    )
                )

        # --- PDT: comprobar que nunca se rebasó el límite regulatorio -----------------
        config_pdt = self.config.risk.get("pdt", {})
        maximo = int(config_pdt.get("max_day_trades_in_window", 3))
        ventana = int(config_pdt.get("rolling_window_business_days", 5))

        cursor = hasta
        while cursor >= desde:
            fechas = {f.isoformat() for f in dias_habiles_hacia_atras(cursor, ventana)}
            conteo = sum(1 for e in eventos if e.es_day_trade and e.fecha_mercado in fechas)
            if conteo >= maximo:
                hallazgos.append(
                    HallazgoIntegridad(
                        severidad="critico",
                        simbolo="(cuenta)",
                        fecha=cursor.isoformat(),
                        descripcion=(
                            f"Se alcanzaron {conteo} day trades en la ventana de {ventana} días "
                            f"hábiles terminada el {cursor}, igualando o superando el límite "
                            f"regulatorio de {maximo}. Revisa si la cuenta quedó marcada como "
                            f"Pattern Day Trader."
                        ),
                    )
                )
                break
            cursor -= timedelta(days=1)

        hallazgos.sort(key=lambda h: 0 if h.severidad == "critico" else 1)
        return hallazgos

    # ---------------------------------------------------------------- atajos
    def reporte_mensual(self, fecha_referencia: Optional[date] = None) -> ReporteCumplimiento:
        """Audita el mes en curso.

        Args:
            fecha_referencia: Día de referencia. Por defecto, hoy en zona de
                mercado.

        Returns:
            El reporte de cumplimiento del mes.
        """
        hoy = fecha_referencia or ahora_utc().astimezone(self.config.market_timezone).date()
        return self.auditar("Mes en curso", hoy.replace(day=1), hoy)

    def reporte_semanal(self, fecha_referencia: Optional[date] = None) -> ReporteCumplimiento:
        """Audita la semana en curso.

        Args:
            fecha_referencia: Día de referencia. Por defecto, hoy en zona de
                mercado.

        Returns:
            El reporte de cumplimiento de la semana.
        """
        hoy = fecha_referencia or ahora_utc().astimezone(self.config.market_timezone).date()
        lunes = hoy - timedelta(days=hoy.weekday())
        return self.auditar("Semana en curso", lunes, hoy)
