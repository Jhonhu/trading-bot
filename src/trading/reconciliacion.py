"""Detección de posiciones que se cerraron sin que el bot las cerrara.

Por qué existe este módulo
--------------------------
Cuando el stop-loss o el profit target se ejecutan, **quien cierra la posición
es Interactive Brokers**, no el bot. El bot se entera solo si mira.

Y hasta el 21/08/2026 no miraba. El tipo de evento
``CIERRE_AUTOMATICO_POR_PROTECCION`` existía y lo consumían los informes, pero
**nadie lo escribía**: el único productor de un cierre en toda la bitácora era
el comando manual ``/ttwo_cerrada``. Consecuencias, todas silenciosas:

* Ninguna operación cerrada por IB llegaba a la bitácora, así que el win rate y
  el P&L del informe de rendimiento no las veían. La validación de 30 días se
  habría construido sobre un conjunto vacío.
* El contador de PDT se alimenta de los cierres registrados, así que una
  entrada y salida el mismo día no habría contado como *day trade* — y eso es
  una protección regulatoria.
* Los niveles de stop/target seguían en memoria para una posición que ya no
  existía.

Qué hace
--------
Compara la foto de posiciones del ciclo anterior con la actual y deduce qué
pasó. La lógica de comparación vive aquí, separada de la entrada/salida, para
poder probarla sin IB, sin bitácora y sin Telegram.

Qué NO hace
-----------
No inventa precios. Si no se puede determinar a qué precio se cerró, el cierre
se registra igualmente —vale mucho más que el silencio— pero marcado como
``precio_desconocido`` y **excluido de las métricas**, para no contaminar el
win rate con un P&L inventado.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.logger_config import get_logger

logger = get_logger(__name__)


@dataclass
class PosicionVista:
    """Foto de una posición tal como se vio en un ciclo anterior.

    Attributes:
        simbolo: Ticker.
        cantidad: Acciones en cartera.
        precio_entrada: Coste medio informado por IB.
        fecha_apertura: Fecha de mercado en que se detectó por primera vez.
    """

    simbolo: str
    cantidad: float
    precio_entrada: float
    fecha_apertura: str = ""


@dataclass
class CierreDetectado:
    """Una posición que estaba y ya no está, total o parcialmente.

    Attributes:
        simbolo: Ticker.
        cantidad_cerrada: Acciones que dejaron de estar en cartera.
        cantidad_restante: Acciones que siguen abiertas (0 si cerró del todo).
        precio_entrada: Coste medio de la posición cerrada.
        fecha_apertura: Fecha de mercado de apertura, para el cálculo de PDT.
        total: ``True`` si la posición desapareció por completo.
    """

    simbolo: str
    cantidad_cerrada: float
    cantidad_restante: float
    precio_entrada: float
    fecha_apertura: str = ""
    total: bool = True


def detectar_cierres(
    previas: Dict[str, PosicionVista],
    actuales: Dict[str, float],
    confirmados: Optional[Dict[str, float]] = None,
) -> List[CierreDetectado]:
    """Compara dos fotos de posiciones y deduce qué se cerró.

    Solo mira en una dirección: posiciones que **encogieron o desaparecieron**.
    Un aumento de cantidad es una entrada nueva, y de esa ya se encarga el
    ejecutor, que la registra cuando la envía.

    Confirmación en dos ciclos
    --------------------------
    Una reducción tiene que verse **dos veces seguidas** antes de darla por
    buena. La razón es un falso positivo real, en producción, el 21/08/2026 a
    las 19:45:28 NY: durante el reinicio diario de IBGateway la consulta de
    posiciones devolvió vacío por no haber conexión, y el bot registró y avisó
    de un cierre de 2284 acciones de NVDA que no había ocurrido.

    "IB no contestó" y "IB dice que no hay posiciones" llegaban como el mismo
    diccionario vacío. Exigir dos observaciones consecutivas elimina cualquier
    parpadeo de ese tipo a cambio de un minuto de retraso en la detección, que
    para posiciones de swing no cuesta nada.

    Args:
        previas: Posiciones vistas en el ciclo anterior, por símbolo.
        actuales: Cantidades actuales según IB, por símbolo. Un símbolo
            ausente significa cantidad cero.
        confirmados: Cantidades observadas en la comprobación ANTERIOR. Un
            cierre solo se acepta si también aparecía ahí. ``None`` desactiva
            la confirmación (útil para probar la comparación aislada).

    Returns:
        Los cierres detectados, uno por símbolo afectado.
    """
    cierres: List[CierreDetectado] = []

    for simbolo, previa in previas.items():
        cantidad_ahora = float(actuales.get(simbolo, 0.0))
        cantidad_antes = float(previa.cantidad)

        if cantidad_antes <= 0:
            continue

        # Solo interesa la reducción. Si creció, es una entrada nueva y el
        # ejecutor ya la registró al enviarla.
        if cantidad_ahora >= cantidad_antes:
            continue

        if confirmados is not None:
            # Ausente del mapa anterior = observado en cero, que SÍ confirma.
            # Por eso "todavía no he observado nada" se representa con `None`
            # y no con un diccionario vacío: son cosas distintas.
            pendiente = float(confirmados.get(simbolo, 0.0))
            if pendiente >= cantidad_antes:
                # Primera vez que se ve la reducción: se anota y se espera al
                # siguiente ciclo para confirmarla.
                logger.info(
                    "Posible cierre de %s (%s → %s). Se confirmará en el siguiente ciclo.",
                    simbolo,
                    cantidad_antes,
                    cantidad_ahora,
                )
                continue

        cerrada = cantidad_antes - cantidad_ahora
        cierres.append(
            CierreDetectado(
                simbolo=simbolo,
                cantidad_cerrada=cerrada,
                cantidad_restante=cantidad_ahora,
                precio_entrada=float(previa.precio_entrada),
                fecha_apertura=previa.fecha_apertura,
                total=cantidad_ahora <= 0,
            )
        )

    return cierres


@dataclass
class SalidaEncontrada:
    """Precio y causa de una salida, deducidos de las ejecuciones de IB.

    Attributes:
        precio: Precio medio de salida, o ``None`` si no se pudo determinar.
        cantidad: Acciones vendidas que se pudieron atribuir.
        causa: ``"stop_loss"``, ``"profit_target"`` o ``"desconocida"``.
        order_ids: Órdenes de IB que aportaron las ejecuciones.
    """

    precio: Optional[float] = None
    cantidad: float = 0.0
    causa: str = "desconocida"
    order_ids: List[int] = field(default_factory=list)


def clasificar_salida(
    precio_salida: Optional[float],
    stop_loss: Optional[float],
    profit_target: Optional[float],
) -> str:
    """Deduce por qué pata salió la posición, comparando precios.

    Se usa como respaldo cuando no se puede identificar la orden concreta. Es
    una inferencia, no un hecho: se elige la pata más cercana al precio de
    salida. Con stop y target separados por varios puntos porcentuales —el
    sistema exige R:B ≥ 1,5— la ambigüedad es improbable, pero existe.

    Args:
        precio_salida: Precio al que se cerró.
        stop_loss: Nivel de stop conocido, si lo hay.
        profit_target: Nivel de target conocido, si lo hay.

    Returns:
        ``"stop_loss"``, ``"profit_target"`` o ``"desconocida"``.
    """
    if precio_salida is None:
        return "desconocida"

    distancias = {}
    if stop_loss:
        distancias["stop_loss"] = abs(precio_salida - float(stop_loss))
    if profit_target:
        distancias["profit_target"] = abs(precio_salida - float(profit_target))

    if not distancias:
        return "desconocida"

    return min(distancias, key=lambda clave: distancias[clave])


def calcular_pnl(
    precio_entrada: float,
    precio_salida: Optional[float],
    cantidad: float,
) -> Optional[float]:
    """Calcula el P&L realizado de un cierre.

    Args:
        precio_entrada: Coste medio de entrada.
        precio_salida: Precio medio de salida.
        cantidad: Acciones cerradas.

    Returns:
        El P&L en dólares, o ``None`` si falta el precio de salida. Devolver
        ``None`` y no cero es deliberado: un cierre con P&L desconocido no es
        un cierre en tablas, y confundirlos falsearía el win rate.
    """
    if precio_salida is None or precio_entrada <= 0 or cantidad <= 0:
        return None
    return (float(precio_salida) - float(precio_entrada)) * float(cantidad)
