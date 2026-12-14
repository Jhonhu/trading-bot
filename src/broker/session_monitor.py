"""Vigilancia de la sesión del bot con IBGateway.

Por qué existe este módulo
--------------------------
Una caída de la sesión con IBGateway **no es, por sí sola, un incidente**.
IBGateway se reinicia todos los días por diseño (medido en producción: 23:45
UTC fijo, porque la pasarela cuenta la hora en UTC; son las 19:45 NY en verano
y las 18:45 NY en invierno), y los servidores de Interactive Brokers hacen su propio
reinicio nocturno alrededor de las 00:05. En ambos casos el socket se cae unos
segundos y el bucle principal reconecta solo en el siguiente ciclo.

El bot original enviaba una alerta CRÍTICA de Telegram en cada caída. Medido
sobre el log de producción: **exactamente una alerta crítica al día, siempre a
la misma hora**, que nunca pedía ninguna acción. Una alerta que siempre se
ignora deja de leerse, y entonces tampoco se lee la que sí importa. Es el mismo
problema de fatiga de alertas que ya se corrigió en las rutas de protección
descuadrada y de halt.

Qué hace en su lugar
--------------------
Distingue **caída** de **caída que no se resuelve**:

* Caída: se anota y se registra como WARNING. Sin Telegram.
* Caída que supera el umbral: **una** alerta crítica, y ninguna más hasta que
  se recupere.
* Recuperación: se avisa solo si se había alertado de la caída. Avisar de una
  recuperación que nadie supo que hacía falta es cambiar un ruido por otro.

Riesgo asumido y por qué es aceptable
-------------------------------------
Silenciar la caída rutinaria significa que una caída real tarda hasta
``umbral_minutos`` en avisar. Es aceptable porque:

1. Las órdenes de protección (stop-loss y profit target, TIF=GTC con vínculo
   OCA) viven en los servidores de IB, **no** en el bot. Una posición abierta
   sigue protegida con el bot desconectado.
2. El servicio ``health-check`` vigila la conectividad en paralelo, con su
   propio estado y su propia escalada.
3. Lo que sí se pierde es la capacidad de ABRIR posiciones, y eso no es una
   emergencia: es una oportunidad no tomada.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

from src.logger_config import get_logger
from src.timeutils import ahora_utc

logger = get_logger(__name__)


@dataclass
class DecisionDeSesion:
    """Qué debe hacer el bucle principal tras evaluar el estado de la sesión.

    Attributes:
        alertar_caida: Hay que enviar la alerta crítica de sesión caída.
        alertar_recuperacion: Hay que avisar de que la sesión volvió.
        minutos_caida: Duración del episodio, en minutos.
        motivo: Texto del error que provocó la caída, si se conoce.
    """

    alertar_caida: bool = False
    alertar_recuperacion: bool = False
    minutos_caida: float = 0.0
    motivo: str = ""


class MonitorDeSesion:
    """Decide cuándo una desconexión de IBGateway merece molestar al usuario.

    No hace entrada/salida: devuelve decisiones. El bucle principal es quien
    envía los mensajes. Así la política se puede probar sin Telegram, sin IB y
    sin esperar minutos reales.

    Attributes:
        umbral_minutos: Minutos de caída continua a partir de los cuales se
            escala a alerta crítica.
    """

    def __init__(
        self,
        umbral_minutos: float = 10.0,
        reloj: Callable[[], datetime] = ahora_utc,
    ) -> None:
        """Construye el monitor.

        Args:
            umbral_minutos: Minutos de caída continua antes de escalar.
            reloj: Fuente de tiempo en UTC. Inyectable para las pruebas.
        """
        self.umbral_minutos = float(umbral_minutos)
        self._reloj = reloj
        self._caida_desde: Optional[datetime] = None
        self._motivo: str = ""
        self._alerta_enviada = False

    @property
    def esta_caida(self) -> bool:
        """``True`` si hay un episodio de caída abierto."""
        return self._caida_desde is not None

    @property
    def alerta_enviada(self) -> bool:
        """``True`` si ya se escaló el episodio actual."""
        return self._alerta_enviada

    def minutos_caida(self) -> float:
        """Duración del episodio abierto.

        Returns:
            Minutos transcurridos desde el inicio de la caída, o ``0.0`` si no
            hay episodio abierto.
        """
        if self._caida_desde is None:
            return 0.0
        return (self._reloj() - self._caida_desde).total_seconds() / 60.0

    def registrar_caida(self, motivo: object = "") -> None:
        """Anota que la sesión se cayó, sin decidir todavía si hay que alertar.

        Se llama desde el ``except ConnectionError`` del bucle principal. Es
        idempotente: si ya había un episodio abierto, no reinicia el reloj (de
        lo contrario una caída larga que lanza excepciones repetidas nunca
        llegaría a superar el umbral).

        Args:
            motivo: Excepción o texto que describe la caída.
        """
        texto = str(motivo).strip()
        if self._caida_desde is not None:
            if texto:
                self._motivo = texto
            return

        self._caida_desde = self._reloj()
        self._motivo = texto
        logger.warning(
            "Sesión con IBGateway caída (%s). Se reintenta en el siguiente ciclo. "
            "Las protecciones GTC siguen activas en IB.",
            texto or "sin detalle",
        )

    def evaluar(self, conectado: bool) -> DecisionDeSesion:
        """Evalúa el estado actual y devuelve qué hay que notificar.

        Pensado para llamarse en **cada** iteración del bucle principal. La
        escalada vive aquí y no en el manejador de la excepción porque
        ``ib_insync`` lanza ``ConnectionError`` una sola vez por caída: si la
        sesión se queda muerta, no hay más excepciones que capturar y una
        escalada basada solo en el ``except`` nunca dispararía.

        Args:
            conectado: Si la sesión con IBGateway está viva ahora mismo.

        Returns:
            La decisión a aplicar. Con todo en orden, todos los campos van en
            falso y el bucle no hace nada.
        """
        if conectado:
            return self._cerrar_episodio()

        if self._caida_desde is None:
            # Caída detectada sin excepción previa: el socket puede morir sin
            # que ninguna llamada del ciclo llegue a lanzar.
            self.registrar_caida("la sesión figura como desconectada")

        minutos = self.minutos_caida()
        if minutos < self.umbral_minutos or self._alerta_enviada:
            return DecisionDeSesion(minutos_caida=minutos, motivo=self._motivo)

        self._alerta_enviada = True
        logger.critical(
            "La sesión con IBGateway lleva %.0f min caída y no se restablece. Motivo: %s",
            minutos,
            self._motivo or "desconocido",
        )
        return DecisionDeSesion(
            alertar_caida=True,
            minutos_caida=minutos,
            motivo=self._motivo,
        )

    def _cerrar_episodio(self) -> DecisionDeSesion:
        """Cierra el episodio abierto, si lo hay, al recuperarse la sesión.

        Returns:
            La decisión resultante: pide avisar de la recuperación solo si se
            había alertado de la caída.
        """
        if self._caida_desde is None:
            return DecisionDeSesion()

        minutos = self.minutos_caida()
        se_habia_alertado = self._alerta_enviada
        motivo = self._motivo

        self._caida_desde = None
        self._motivo = ""
        self._alerta_enviada = False

        logger.info("Sesión con IBGateway restablecida tras %.1f min.", minutos)
        return DecisionDeSesion(
            alertar_recuperacion=se_habia_alertado,
            minutos_caida=minutos,
            motivo=motivo,
        )
