"""Bitácora de operaciones (``state/trade_journal.jsonl``).

Registro **append-only** en formato JSON Lines: una línea por evento, nunca se
modifica ni se borra nada. Es la fuente de verdad para:

* el cálculo de pérdida diaria y mensual (``risk_manager``),
* el contador interno de day trades (``pdt_checker``, capa 1),
* los bloqueos por psicología (``psychology_checker``),
* el reporte semanal de desempeño (``performance_reporter``).

Se eligió append-only a propósito: un archivo que solo crece es imposible de
corromper con una escritura parcial (a lo sumo se pierde la última línea, y
las líneas ilegibles se saltan al leer). En un sistema que audita decisiones
sobre dinero, poder confiar en el historial vale más que el ahorro de espacio.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from zoneinfo import ZoneInfo

from src.logger_config import get_logger
from src.timeutils import a_iso_utc, ahora_utc, desde_iso_utc

logger = get_logger(__name__)


class TipoEvento(str, Enum):
    """Tipos de evento que se registran en la bitácora."""

    ANALISIS_DE_ENTRADA = "analisis_de_entrada"
    RECOMENDACION_GENERADA = "recomendacion_generada"
    RECOMENDACION_APROBADA = "recomendacion_aprobada"
    RECOMENDACION_RECHAZADA = "recomendacion_rechazada"
    RECOMENDACION_EXPIRADA = "recomendacion_expirada"
    ENTRADA_EJECUTADA = "entrada_ejecutada"
    ENTRADA_PARCIAL = "entrada_parcial"
    ENTRADA_FALLIDA = "entrada_fallida"
    # Distinto de ENTRADA_FALLIDA: aquí la orden se envió y IB la aceptó, pero
    # el mercado no llegó al precio límite. No es un error del sistema.
    ENTRADA_NO_LLENADA = "entrada_no_llenada"
    PROTECCION_COLOCADA = "proteccion_colocada"
    PROTECCION_FALLIDA = "proteccion_fallida"
    POSICION_CERRADA = "posicion_cerrada"
    CIERRE_AUTOMATICO_POR_PROTECCION = "cierre_automatico_por_proteccion"
    CIERRE_MANUAL = "cierre_manual"
    # Distinto de CIERRE_MANUAL: la posición NO quedó plana. Solo se
    # journalizan las acciones cuya venta IB confirmó. Tiene tipo propio para
    # que las consultas que buscan cierres (P&L del día, últimos cierres,
    # pérdidas consecutivas) no lo cuenten como uno; su razón de existir es
    # `day_trades_en_fechas`, que sí cuenta cualquier evento con `es_day_trade`.
    CIERRE_PARCIAL_MANUAL = "cierre_parcial_manual"
    ORDEN_CANCELADA = "orden_cancelada"
    PAUSA_ACTIVADA = "pausa_activada"
    PAUSA_LEVANTADA = "pausa_levantada"
    REQUIERE_REVISION_MANUAL = "requiere_revision_manual"
    BLOQUEO_RIESGO = "bloqueo_riesgo"
    BLOQUEO_PDT = "bloqueo_pdt"
    BLOQUEO_PSICOLOGIA = "bloqueo_psicologia"
    BLOQUEO_INSTRUMENTO_HALTED = "bloqueo_instrumento_halted"
    BLOQUEO_SIN_PRECIO_EN_VIVO = "bloqueo_sin_precio_en_vivo"
    LLAMADA_IA = "llamada_ia"
    POSICION_MANUAL_ABIERTA = "posicion_manual_abierta"
    POSICION_MANUAL_CERRADA = "posicion_manual_cerrada"
    # Consulta libre del usuario por Telegram (/pregunta, /analiza). Tiene tipo
    # PROPIO y no reutiliza ANALISIS_DE_ENTRADA por una razón de medición: la
    # muestra de `analisis_de_entrada` existe para contestar si Claude aporta
    # sobre el filtro mecánico EN DECISIONES DE ENTRADA. Una pregunta curiosa
    # sobre un símbolo que el bot no puede operar no es una decisión de entrada,
    # y contarla ahí contaminaría la única medición honesta que tenemos.
    CONSULTA_MANUAL = "consulta_manual"


@dataclass
class EventoJournal:
    """Un evento de la bitácora.

    Attributes:
        timestamp_utc: Instante del evento, ISO-8601 UTC.
        fecha_mercado: Fecha en zona de mercado (``YYYY-MM-DD``). Es la que se
            usa para agrupar por día: un trade a las 22:00 de la zona del usuario puede
            pertenecer al día de mercado siguiente o al anterior.
        tipo: Tipo de evento.
        simbolo: Ticker, si aplica.
        cantidad: Acciones involucradas.
        precio: Precio de ejecución o de referencia.
        pnl_realizado: Ganancia o pérdida realizada (solo en cierres).
        es_day_trade: ``True`` si el cierre ocurrió el mismo día de mercado que
            la apertura. Alimenta el contador interno de PDT.
        detalle: Información libre adicional.
    """

    timestamp_utc: str
    fecha_mercado: str
    tipo: str
    simbolo: str = ""
    cantidad: int = 0
    precio: float = 0.0
    pnl_realizado: float = 0.0
    es_day_trade: bool = False
    detalle: Dict[str, Any] = field(default_factory=dict)


class TradeJournal:
    """Escritura y consulta de la bitácora de operaciones.

    Attributes:
        ruta: Ruta absoluta al archivo ``.jsonl``.
        zona_mercado: Zona horaria usada para calcular la fecha de mercado.
    """

    def __init__(self, ruta: Path, zona_mercado: ZoneInfo) -> None:
        """Inicializa la bitácora.

        Args:
            ruta: Ruta absoluta al archivo JSONL.
            zona_mercado: Zona horaria de mercado.
        """
        self.ruta = ruta
        self.zona_mercado = zona_mercado
        self.ruta.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- escritura
    def registrar(
        self,
        tipo: TipoEvento,
        simbolo: str = "",
        cantidad: int = 0,
        precio: float = 0.0,
        pnl_realizado: float = 0.0,
        es_day_trade: bool = False,
        detalle: Optional[Dict[str, Any]] = None,
        momento: Optional[datetime] = None,
    ) -> EventoJournal:
        """Añade un evento a la bitácora.

        Args:
            tipo: Tipo de evento.
            simbolo: Ticker.
            cantidad: Acciones.
            precio: Precio.
            pnl_realizado: P&L realizado (solo cierres).
            es_day_trade: Si el cierre cuenta como day trade.
            detalle: Información adicional.
            momento: Instante del evento. Por defecto, ahora.

        Returns:
            El evento tal como quedó registrado.
        """
        instante = momento or ahora_utc()
        evento = EventoJournal(
            timestamp_utc=a_iso_utc(instante),
            fecha_mercado=instante.astimezone(self.zona_mercado).date().isoformat(),
            tipo=tipo.value,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=precio,
            pnl_realizado=pnl_realizado,
            es_day_trade=es_day_trade,
            detalle=detalle or {},
        )

        try:
            with self.ruta.open("a", encoding="utf-8") as archivo:
                archivo.write(json.dumps(asdict(evento), ensure_ascii=False) + "\n")
        except OSError as error:
            # No se relanza: no poder escribir el journal es grave, pero cortar
            # una operación en curso por ello sería peor. Se deja rastro en el
            # log de errores, que sí va a otro archivo y a journalctl.
            logger.error("No se pudo escribir en la bitácora %s: %s", self.ruta, error)

        return evento

    # -------------------------------------------------------------- lectura
    def _leer_eventos(self) -> Iterator[EventoJournal]:
        """Itera sobre todos los eventos del archivo.

        Las líneas ilegibles se saltan con un aviso en el log, en vez de hacer
        fallar toda la lectura.

        Yields:
            Cada evento válido de la bitácora.
        """
        if not self.ruta.exists():
            return

        try:
            with self.ruta.open("r", encoding="utf-8") as archivo:
                for numero, linea in enumerate(archivo, start=1):
                    linea = linea.strip()
                    if not linea:
                        continue
                    try:
                        yield EventoJournal(**json.loads(linea))
                    except (json.JSONDecodeError, TypeError) as error:
                        logger.warning(
                            "Línea %s de la bitácora ilegible, se omite: %s", numero, error
                        )
        except OSError as error:
            logger.error("No se pudo leer la bitácora %s: %s", self.ruta, error)

    def eventos(
        self,
        tipos: Optional[List[TipoEvento]] = None,
        desde_fecha_mercado: Optional[date] = None,
        hasta_fecha_mercado: Optional[date] = None,
        simbolo: Optional[str] = None,
    ) -> List[EventoJournal]:
        """Consulta eventos con filtros.

        Args:
            tipos: Tipos a incluir. ``None`` incluye todos.
            desde_fecha_mercado: Fecha de mercado mínima, inclusive.
            hasta_fecha_mercado: Fecha de mercado máxima, inclusive.
            simbolo: Filtrar por ticker.

        Returns:
            Lista de eventos en orden cronológico.
        """
        valores_tipo = {tipo.value for tipo in tipos} if tipos else None
        resultado: List[EventoJournal] = []

        for evento in self._leer_eventos():
            if valores_tipo is not None and evento.tipo not in valores_tipo:
                continue
            if simbolo is not None and evento.simbolo != simbolo:
                continue
            try:
                fecha = date.fromisoformat(evento.fecha_mercado)
            except ValueError:
                continue
            if desde_fecha_mercado and fecha < desde_fecha_mercado:
                continue
            if hasta_fecha_mercado and fecha > hasta_fecha_mercado:
                continue
            resultado.append(evento)

        return resultado

    # ----------------------------------------------------------------- P&L
    def pnl_realizado_dia(self, fecha_mercado: date) -> float:
        """Suma del P&L realizado en un día de mercado.

        Args:
            fecha_mercado: Día a consultar, en zona de mercado.

        Returns:
            P&L realizado. Negativo significa pérdida.
        """
        cierres = self.eventos(
            tipos=[TipoEvento.POSICION_CERRADA, TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION],
            desde_fecha_mercado=fecha_mercado,
            hasta_fecha_mercado=fecha_mercado,
        )
        return sum(evento.pnl_realizado for evento in cierres)

    def pnl_realizado_mes(self, año: int, mes: int) -> float:
        """Suma del P&L realizado en un mes calendario.

        Args:
            año: Año de mercado.
            mes: Mes (1-12).

        Returns:
            P&L realizado del mes. Negativo significa pérdida.
        """
        total = 0.0
        for evento in self.eventos(
            tipos=[TipoEvento.POSICION_CERRADA, TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]
        ):
            try:
                fecha = date.fromisoformat(evento.fecha_mercado)
            except ValueError:
                continue
            if fecha.year == año and fecha.month == mes:
                total += evento.pnl_realizado
        return total

    # ---------------------------------------------------------------- conteo
    def trades_en_dia(self, fecha_mercado: date) -> int:
        """Número de ENTRADAS ejecutadas en un día de mercado.

        Args:
            fecha_mercado: Día a consultar.

        Returns:
            Cantidad de entradas (parciales incluidas, contadas una sola vez).
        """
        entradas = self.eventos(
            tipos=[TipoEvento.ENTRADA_EJECUTADA],
            desde_fecha_mercado=fecha_mercado,
            hasta_fecha_mercado=fecha_mercado,
        )
        return len(entradas)

    def trades_en_rango(self, desde: date, hasta: date) -> int:
        """Número de entradas ejecutadas en un rango de fechas de mercado.

        Args:
            desde: Fecha inicial, inclusive.
            hasta: Fecha final, inclusive.

        Returns:
            Cantidad de entradas.
        """
        return len(
            self.eventos(
                tipos=[TipoEvento.ENTRADA_EJECUTADA],
                desde_fecha_mercado=desde,
                hasta_fecha_mercado=hasta,
            )
        )

    def day_trades_en_fechas(self, fechas: List[date]) -> int:
        """Cuenta los day trades registrados en un conjunto de fechas.

        Es la **capa 1** de la protección PDT: el contador propio del bot, que
        no depende de que IB reporte bien ``DayTradesRemaining``.

        Args:
            fechas: Días de mercado a considerar (la ventana rodante).

        Returns:
            Número de day trades en esas fechas.
        """
        objetivo = {fecha.isoformat() for fecha in fechas}
        return sum(
            1
            for evento in self._leer_eventos()
            if evento.es_day_trade and evento.fecha_mercado in objetivo
        )

    # ----------------------------------------------------------- último trade
    def ultimo_cierre(self) -> Optional[EventoJournal]:
        """Devuelve el cierre de posición más reciente.

        Returns:
            El evento de cierre, o ``None`` si nunca se ha cerrado una posición.
        """
        cierres = self.eventos(
            tipos=[TipoEvento.POSICION_CERRADA, TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]
        )
        return cierres[-1] if cierres else None

    def cierres_recientes(self, cantidad: int = 10) -> List[EventoJournal]:
        """Devuelve los últimos cierres de posición.

        Args:
            cantidad: Cuántos devolver.

        Returns:
            Lista de cierres, del más antiguo al más reciente.
        """
        cierres = self.eventos(
            tipos=[TipoEvento.POSICION_CERRADA, TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]
        )
        return cierres[-cantidad:]

    def perdidas_consecutivas(self) -> int:
        """Cuenta cuántas operaciones seguidas se han cerrado en pérdida.

        Returns:
            Número de pérdidas consecutivas hasta el último cierre.
        """
        contador = 0
        for evento in reversed(
            self.eventos(
                tipos=[TipoEvento.POSICION_CERRADA, TipoEvento.CIERRE_AUTOMATICO_POR_PROTECCION]
            )
        ):
            if evento.pnl_realizado < 0:
                contador += 1
            else:
                break
        return contador

    def momento_ultimo_cierre(self) -> Optional[datetime]:
        """Instante del último cierre de posición.

        Returns:
            ``datetime`` en UTC, o ``None`` si no hay cierres.
        """
        ultimo = self.ultimo_cierre()
        return desde_iso_utc(ultimo.timestamp_utc) if ultimo else None
