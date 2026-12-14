"""Libro sombra: qué habría hecho el camino mecánico, sin ejecutar nada.

Existe por una razón de muestra, no de curiosidad. Cada recomendación que caduca
sin respuesta es un dato que se pierde para siempre: la de NVDA del 29/09/2026
caducó sin que nadie la aprobara, y nunca sabremos si habría funcionado. Con dos
ciclos de entrada por semana y 16 símbolos, eso pasa a menudo.

Lo que este módulo da, y que no da ninguna de las otras fuentes:

* El **backtest está contaminado**: el ratio 4.0 se eligió mirando los mismos
  datos con los que se midió.
* La **cuenta de papel** solo registra lo que el usuario aprueba, así que su
  resultado depende de si estaba despierto.
* El libro sombra registra **todas** las señales, hacia adelante, sin que la
  disponibilidad de nadie lo sesgue. Y no cuesta nada: todo sale de velas que el
  panorama ya descarga.

## Por qué guarda los hechos crudos y no un veredicto

Dos preguntas parecían exigir una elección previa:

1. **¿Respeta el tope de 8 posiciones?** Sin tope mide la ventaja de la regla;
   con tope mide lo que el bot habría hecho. Son asimétricas: del registro sin
   tope se puede simular el tope después, y del registro con tope **no se pueden
   recuperar** las señales rechazadas. Se guarda el superconjunto.
2. **¿Cómo se llena la entrada?** Suponer llenado instantáneo infla el resultado
   justo donde la realidad decepciona — medido: el 36,4% de las recomendaciones
   del lunes no se llenarían. Así que se guarda la señal, el precio límite **y**
   si se llenó de verdad, y las dos lecturas quedan disponibles.

## Por qué resuelve con velas diarias

La resolución reutiliza las mismas reglas que ``replay.resolver_salida``: el stop
se asume si una vela toca los dos niveles, y los huecos de apertura se cobran en
ambas direcciones. No es comodidad: es lo que hace que el libro sombra y la
validación walk-forward midan **con la misma regla**. Si el libro resolviera por
el precio que ve cada 30 minutos, sus números no serían comparables con el
``+4.490.705`` del estudio y la medición perdería su referencia.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd

from src.backtest.replay import resolver_llenado, resolver_salida
from src.logger_config import get_logger
from src.timeutils import a_iso_utc, ahora_utc

logger = get_logger(__name__)


class EstadoSombra(str, Enum):
    """Fase en la que está una operación sombra."""

    # Nació la señal y se puso el límite. Todavía no se sabe si llenaría.
    PENDIENTE = "pendiente_llenado"
    # El límite se alcanzó: la operación estaría abierta.
    ABIERTA = "abierta"
    # Tocó stop, target o se agotó el plazo.
    CERRADA = "cerrada"
    # El precio nunca bajó al límite en la sesión. La orden TIF=DAY expiró.
    NO_LLENADA = "no_llenada"


class MotivoCierreSombra(str, Enum):
    """Qué cerró una operación sombra."""

    STOP = "stop"
    TARGET = "target"
    PLAZO = "plazo"


@dataclass
class OperacionSombra:
    """Una señal mecánica seguida hasta su resolución, sin ejecutar nada.

    Attributes:
        simbolo: Ticker.
        fecha_senal: Fecha de mercado en que nació la señal.
        senal_utc: Instante exacto de la señal.
        confluencia: Indicadores alcistas en el momento de la señal.
        precio_referencia: Precio cuando nació la señal.
        precio_limite: Dónde se habría colocado el límite de entrada.
        stop: Nivel de stop mecánico.
        target: Nivel de profit target mecánico.
        cantidad: Acciones que el gestor de riesgo habría dimensionado.
        estado: Fase actual (:class:`EstadoSombra`).
        fecha_llenado: Fecha de mercado en que se habría llenado.
        precio_llenado: Precio al que se habría llenado.
        fecha_cierre: Fecha de mercado en que se habría cerrado.
        precio_cierre: Precio de salida.
        motivo_cierre: Stop, target o plazo.
        velas_sostenida: Sesiones que habría durado abierta.
        inicio_ventana: Fecha de la primera vela del marco con que nació la
            señal. ``None`` en las nacidas antes del 27/10/2026.
        atr: ATR que dio el stop, sin redondear. ``None`` en las mismas.

    ``inicio_ventana`` y ``atr`` existen para la reconciliación de las señales
    (parte B): el ATR es una media exponencial y depende de dónde empieza la
    ventana —medido el 27/10/2026, una sesión de diferencia mueve el stop hasta
    0,0049—, y la caché solo guarda el último marco de cada clave. Sin el inicio
    registrado, el respaldo semanal no puede rehacer el ATR que usó el bot.
    """

    simbolo: str
    fecha_senal: str
    senal_utc: str
    confluencia: int
    precio_referencia: float
    precio_limite: float
    stop: float
    target: float
    cantidad: int
    estado: str = EstadoSombra.PENDIENTE.value
    fecha_llenado: Optional[str] = None
    precio_llenado: Optional[float] = None
    fecha_cierre: Optional[str] = None
    precio_cierre: Optional[float] = None
    motivo_cierre: Optional[str] = None
    velas_sostenida: Optional[int] = None
    inicio_ventana: Optional[str] = None
    atr: Optional[float] = None

    @property
    def viva(self) -> bool:
        """``True`` si todavía puede cambiar de estado."""
        return self.estado in (EstadoSombra.PENDIENTE.value, EstadoSombra.ABIERTA.value)

    @property
    def pnl_bruto(self) -> Optional[float]:
        """Resultado sin costes, o ``None`` si no llegó a cerrarse.

        Bruto a propósito: la comisión y el deslizamiento se aplican en el
        script de análisis, con los mismos parámetros que usó el walk-forward.
        Descontarlos aquí dejaría el registro atado a un escenario de coste
        concreto y habría que reconstruirlo para probar otro.
        """
        if self.precio_llenado is None or self.precio_cierre is None:
            return None
        return (self.precio_cierre - self.precio_llenado) * self.cantidad

    @property
    def riesgo_asumido(self) -> Optional[float]:
        """Pérdida que se habría asumido si el stop se ejecutara en su nivel."""
        if self.precio_llenado is None:
            return None
        return (self.precio_llenado - self.stop) * self.cantidad

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa la operación para el archivo del libro.

        Returns:
            Diccionario con los campos redondeados.
        """
        datos = asdict(self)
        for clave in (
            "precio_referencia",
            "precio_limite",
            "stop",
            "target",
            "precio_llenado",
            "precio_cierre",
        ):
            if datos.get(clave) is not None:
                datos[clave] = round(float(datos[clave]), 4)
        pnl = self.pnl_bruto
        datos["pnl_bruto"] = None if pnl is None else round(pnl, 2)
        return datos

    @classmethod
    def desde_detalle(cls, datos: Dict[str, Any]) -> "OperacionSombra":
        """Reconstruye una operación desde el archivo.

        Args:
            datos: Diccionario leído del disco.

        Returns:
            La operación. Las claves derivadas que no son campos se descartan.
        """
        campos = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in datos.items() if k in campos})


def precio_limite_de_entrada(precio: float, margen_pct: float) -> float:
    """Dónde se habría colocado el límite de compra.

    El bot no compra a mercado: coloca un límite por encima del precio visto,
    con margen porque el dato es diferido ~15 minutos. Replicar ese margen aquí
    es lo que hace que el libro mida la entrada que el bot habría intentado, no
    una entrada ideal.

    Args:
        precio: Precio de referencia en el momento de la señal.
        margen_pct: Margen del límite, en fracción (0.006 = 0,6%).

    Returns:
        El precio límite.
    """
    return precio * (1.0 + margen_pct)


def ultima_salida_por_simbolo(operaciones: Iterable[OperacionSombra]) -> Dict[str, str]:
    """Fecha de la última salida —stop, target o plazo— de cada símbolo.

    Es la regla de liberación del gemelo: ``repetir_senales`` solo deja nacer
    una señal en una vela POSTERIOR a la de salida (``indice_libre_desde =
    indice_salida + 1``). Hasta el 27/10/2026 el libro liberaba el símbolo en
    cuanto la operación dejaba de estar viva, también a media sesión, y podía
    registrar una entrada pegada a la salida que el estudio nunca tiene.

    Una NO llenada no cuenta, y no es un olvido: el gemelo hace ``continue`` sin
    mover ``indice_libre_desde``, así que la vela de la entrada que no llenó
    puede dar señal.

    Args:
        operaciones: Operaciones del libro.

    Returns:
        ``{simbolo: "YYYY-MM-DD"}`` de las que cerraron. Una señal del símbolo
        nace solo si su vela es posterior a esa fecha.
    """
    salidas: Dict[str, str] = {}
    for operacion in operaciones:
        if operacion.estado != EstadoSombra.CERRADA.value or not operacion.fecha_cierre:
            continue
        if operacion.fecha_cierre > salidas.get(operacion.simbolo, ""):
            salidas[operacion.simbolo] = operacion.fecha_cierre
    return salidas


# `resolver_llenado` vive en `replay.py` desde el 22/10/2026 y se reexporta por
# el import de arriba: `repetir_senales` tambien la necesita, y tenerla definida
# en los dos sitios habria dejado dos versiones de la regla que decide que
# operaciones existen. Quien la importe de aqui sigue funcionando.


def fechas_de_mercado(barras: pd.DataFrame) -> List[str]:
    """Extrae las fechas de las velas como cadenas ``YYYY-MM-DD``.

    Args:
        barras: Marco con una columna ``date``.

    Returns:
        Lista de fechas en el mismo orden que las velas.
    """
    return [str(pd.Timestamp(valor).date()) for valor in barras["date"]]


def avanzar(
    operacion: OperacionSombra,
    barras: pd.DataFrame,
    maximo_velas: int,
    fecha_mercado_actual: Optional[str] = None,
) -> bool:
    """Lleva una operación sombra hasta donde alcancen las velas disponibles.

    Es la diferencia de fondo con el simulador: el backtest tiene todo el futuro
    delante y resuelve de una vez, mientras que aquí solo hay velas hasta hoy.
    Una operación que las velas no resuelven **se queda abierta**, que es lo
    honesto — contarla como cero sesgaría el total hacia la nada.

    Args:
        operacion: La operación a avanzar. Se modifica en el sitio.
        barras: Velas diarias del símbolo, en orden y con columna ``date``.
        maximo_velas: Plazo máximo en sesiones.
        fecha_mercado_actual: Fecha de mercado de hoy, ``YYYY-MM-DD``. La vela de
            hoy viene INCOMPLETA de ``reqHistoricalData`` —apertura puesta,
            máximo y mínimo todavía creciendo— y el veredicto de llenado es
            permanente, así que decidirlo sobre un minuto de sesión marcaría
            ``no_llenada`` operaciones que llenarían tres horas después. Con esta
            fecha, el llenado solo se decide sobre sesiones CERRADAS.

            La resolución de stop y target sí usa la vela de hoy, y la asimetría
            es deliberada: un nivel tocado ya está tocado, y uno que todavía no
            se toca lo recogerá la pasada siguiente. Lo que no se puede
            deshacer es declarar que una orden no llenó.

    Returns:
        ``True`` si la operación cambió de estado.
    """
    if not operacion.viva or barras is None or barras.empty:
        return False

    fechas = fechas_de_mercado(barras)
    cambio = False

    # --- Fase 1: ¿se habría llenado el límite? ----------------------------
    if operacion.estado == EstadoSombra.PENDIENTE.value:
        siguientes = [
            i
            for i, f in enumerate(fechas)
            if f > operacion.fecha_senal
            and (fecha_mercado_actual is None or f < fecha_mercado_actual)
        ]
        if not siguientes:
            # Todavía no hay una sesión CERRADA posterior a la señal.
            return False

        indice = siguientes[0]
        se_lleno, precio = resolver_llenado(barras.iloc[indice], operacion.precio_limite)

        if not se_lleno:
            # TIF=DAY: la orden expira con la sesión. No se reintenta al día
            # siguiente porque el bot real tampoco lo hace.
            operacion.estado = EstadoSombra.NO_LLENADA.value
            operacion.fecha_cierre = fechas[indice]
            logger.info(
                "Libro sombra: %s no se habría llenado el %s (límite %.2f, mínimo %.2f).",
                operacion.simbolo,
                fechas[indice],
                operacion.precio_limite,
                float(barras.iloc[indice]["low"]),
            )
            return True

        operacion.estado = EstadoSombra.ABIERTA.value
        operacion.fecha_llenado = fechas[indice]
        operacion.precio_llenado = round(float(precio), 4)
        cambio = True
        logger.info(
            "Libro sombra: %s se habría llenado el %s a %.2f.",
            operacion.simbolo,
            operacion.fecha_llenado,
            operacion.precio_llenado,
        )

    # --- Fase 2: ¿tocó stop, target o plazo? ------------------------------
    if operacion.estado != EstadoSombra.ABIERTA.value:
        return cambio

    if operacion.fecha_llenado not in fechas:
        # El histórico ya no alcanza la vela de entrada (la ventana se corrió).
        # No se puede resolver sin ella, y adivinar sería inventar un resultado.
        logger.warning(
            "Libro sombra: la vela de entrada de %s (%s) ya no está en el histórico. "
            "La operación queda abierta sin poder resolverse.",
            operacion.simbolo,
            operacion.fecha_llenado,
        )
        return cambio

    indice_entrada = fechas.index(operacion.fecha_llenado)

    # Las mismas reglas que el walk-forward, reutilizadas y no reimplementadas:
    # el stop se asume si una vela toca los dos niveles, y los huecos de apertura
    # se cobran en las dos direcciones. Las salidas se buscan desde la vela
    # SIGUIENTE a la de entrada, igual que en el estudio.
    salida = resolver_salida(
        barras, indice_entrada, operacion.stop, operacion.target, maximo_velas
    )
    if salida is None:
        return cambio

    indice_salida, precio_salida, motivo = salida
    operacion.estado = EstadoSombra.CERRADA.value
    operacion.fecha_cierre = fechas[indice_salida]
    operacion.precio_cierre = round(float(precio_salida), 4)
    operacion.motivo_cierre = MotivoCierreSombra(motivo.value).value
    operacion.velas_sostenida = indice_salida - indice_entrada

    logger.info(
        "Libro sombra: %s se habría cerrado el %s a %.2f por %s (%s sesiones, "
        "P&L bruto %.2f).",
        operacion.simbolo,
        operacion.fecha_cierre,
        operacion.precio_cierre,
        operacion.motivo_cierre,
        operacion.velas_sostenida,
        operacion.pnl_bruto or 0.0,
    )
    return True


@dataclass
class ResumenSombra:
    """Cifras agregadas del libro, para el reporte.

    Attributes:
        total: Operaciones registradas.
        pendientes: Señales esperando saber si llenarían.
        abiertas: Operaciones que seguirían abiertas.
        no_llenadas: Señales cuyo límite nunca se alcanzó.
        cerradas: Operaciones resueltas.
        por_stop: Cerradas en el stop.
        por_target: Cerradas en el target.
        por_plazo: Cerradas por agotar el plazo.
        pnl_bruto: Suma de resultados, sin costes.
        riesgo_total: Suma del riesgo asumido en las llenadas.
    """

    total: int = 0
    pendientes: int = 0
    abiertas: int = 0
    no_llenadas: int = 0
    cerradas: int = 0
    por_stop: int = 0
    por_target: int = 0
    por_plazo: int = 0
    pnl_bruto: float = 0.0
    riesgo_total: float = 0.0

    @property
    def tasa_de_llenado(self) -> Optional[float]:
        """Fracción de señales que llegaron a llenarse.

        ``None`` si ninguna señal ha salido todavía de ``pendiente``: dividir
        entre cero inventaría una cifra, y una tasa basada en dos señales no
        dice nada de todas formas.
        """
        decididas = self.abiertas + self.cerradas + self.no_llenadas
        if decididas == 0:
            return None
        return (self.abiertas + self.cerradas) / decididas

    @property
    def tasa_de_acierto(self) -> Optional[float]:
        """Fracción de operaciones cerradas que acabaron en el target.

        El plazo NO cuenta como acierto ni como fallo: puede cerrar con ganancia
        o con pérdida, y meterlo en cualquiera de los dos cubos distorsionaría la
        cifra. Con R:B 4.0 el estudio mide ~28% de acierto (27,6% con modelo de
        llenado, M-67; 28,3% fuera de muestra, M-42), así que una tasa baja aquí
        no es mala noticia por sí sola.
        """
        resueltas = self.por_stop + self.por_target
        if resueltas == 0:
            return None
        return self.por_target / resueltas

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el resumen.

        Returns:
            Diccionario con las cifras y las tasas derivadas.
        """
        return {
            "total": self.total,
            "pendientes": self.pendientes,
            "abiertas": self.abiertas,
            "no_llenadas": self.no_llenadas,
            "cerradas": self.cerradas,
            "por_stop": self.por_stop,
            "por_target": self.por_target,
            "por_plazo": self.por_plazo,
            "pnl_bruto": round(self.pnl_bruto, 2),
            "riesgo_total": round(self.riesgo_total, 2),
            "tasa_de_llenado": self.tasa_de_llenado,
            "tasa_de_acierto": self.tasa_de_acierto,
        }


class LibroSombraStore:
    """Lectura y escritura del libro en ``state/libro_sombra.json``.

    Archivo **propio**, separado de ``trading_state.json``, y no por orden: el
    estado de trading es del que depende el bot para proteger posiciones
    abiertas, mientras que esto es medición. Un libro corrupto o enorme no debe
    poder llegar a bloquear una orden ni a dejar una pausa sin leer.

    Escribe con el patrón *temporal + rename*, que es atómico en el sistema de
    archivos, igual que el almacén de trading.

    Attributes:
        ruta: Ruta absoluta al archivo del libro.
    """

    def __init__(self, ruta: Path) -> None:
        """Inicializa el almacén.

        Args:
            ruta: Ruta absoluta a ``libro_sombra.json``.
        """
        self.ruta = ruta
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self._candado = threading.RLock()

    def operaciones(self) -> List[OperacionSombra]:
        """Lee todas las operaciones del libro.

        Returns:
            Las operaciones. Si el archivo no existe o está ilegible devuelve
            una lista vacía y lo registra: perder la medición es malo, pero
            impedir que el bot arranque por ella sería peor.
        """
        with self._candado:
            if not self.ruta.exists():
                return []
            try:
                contenido = json.loads(self.ruta.read_text(encoding="utf-8"))
                crudas = contenido.get("operaciones", [])
            except (json.JSONDecodeError, OSError, AttributeError, ValueError) as error:
                logger.error(
                    "No se pudo leer el libro sombra (%s): %s. Se empieza vacío; la "
                    "medición acumulada se perdió, pero el bot sigue operando.",
                    self.ruta,
                    error,
                )
                return []

        recuperadas: List[OperacionSombra] = []
        for cruda in crudas:
            try:
                recuperadas.append(OperacionSombra.desde_detalle(cruda))
            except (TypeError, KeyError) as error:
                # Una operación ilegible se descarta sola; tirar el libro entero
                # por una fila mala perdería meses de muestra.
                logger.error("Operación ilegible en el libro sombra, se descarta: %s", error)
        return recuperadas

    def guardar(self, operaciones: List[OperacionSombra]) -> None:
        """Escribe el libro completo de forma atómica.

        Args:
            operaciones: Las operaciones a persistir.
        """
        datos = {
            "version": 1,
            "actualizado_utc": a_iso_utc(ahora_utc()),
            "resumen": resumir(operaciones).como_detalle(),
            "operaciones": [operacion.como_detalle() for operacion in operaciones],
        }

        with self._candado:
            descriptor, ruta_temporal = tempfile.mkstemp(
                dir=str(self.ruta.parent), prefix=".libro_sombra_", suffix=".tmp"
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
                    json.dump(datos, archivo, indent=2, ensure_ascii=False)
                    archivo.flush()
                    os.fsync(archivo.fileno())
                os.replace(ruta_temporal, self.ruta)
            except OSError as error:
                logger.error("Fallo al escribir el libro sombra en %s: %s", self.ruta, error)
                try:
                    os.unlink(ruta_temporal)
                except OSError:
                    pass

    def simbolos_con_operacion_viva(self) -> set:
        """Símbolos que ya tienen una señal pendiente o una operación abierta.

        Returns:
            Conjunto de tickers.
        """
        return {op.simbolo for op in self.operaciones() if op.viva}


def resumir(operaciones: List[OperacionSombra]) -> ResumenSombra:
    """Agrega las cifras de un conjunto de operaciones sombra.

    Args:
        operaciones: Las operaciones del libro.

    Returns:
        El resumen.
    """
    resumen = ResumenSombra(total=len(operaciones))

    for operacion in operaciones:
        if operacion.estado == EstadoSombra.PENDIENTE.value:
            resumen.pendientes += 1
        elif operacion.estado == EstadoSombra.ABIERTA.value:
            resumen.abiertas += 1
        elif operacion.estado == EstadoSombra.NO_LLENADA.value:
            resumen.no_llenadas += 1
        elif operacion.estado == EstadoSombra.CERRADA.value:
            resumen.cerradas += 1
            if operacion.motivo_cierre == MotivoCierreSombra.STOP.value:
                resumen.por_stop += 1
            elif operacion.motivo_cierre == MotivoCierreSombra.TARGET.value:
                resumen.por_target += 1
            elif operacion.motivo_cierre == MotivoCierreSombra.PLAZO.value:
                resumen.por_plazo += 1

        pnl = operacion.pnl_bruto
        if pnl is not None:
            resumen.pnl_bruto += pnl
        riesgo = operacion.riesgo_asumido
        if riesgo is not None:
            resumen.riesgo_total += riesgo

    return resumen
