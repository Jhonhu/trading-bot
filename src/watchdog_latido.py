"""Decide cuándo un latido envejecido merece una alerta.

Separado de :mod:`src.heartbeat` a propósito: ese módulo solo sabe leer y
escribir la marca; aquí vive la **política**, que es lo que hay que poder
probar sin tocar disco ni esperar minutos reales.

La regla, igual que en el resto del sistema: distinguir *el suceso* de *el
suceso que no se resuelve*. Un latido de 20 segundos durante un reinicio no es
nada; uno de 11 horas con una posición abierta es el peor fallo silencioso que
ha tenido este bot.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

from src.heartbeat import EstadoLatido
from src.logger_config import get_logger
from src.timeutils import ahora_utc

logger = get_logger(__name__)


@dataclass
class DecisionLatido:
    """Qué debe notificar el vigilante.

    Attributes:
        alertar_colgado: Hay que avisar de que el bucle no da señales.
        alertar_recuperado: Hay que avisar de que volvió.
        minutos_sin_latido: Antigüedad del último latido.
        pid: Proceso que escribió el último latido, si se conoce.
    """

    alertar_colgado: bool = False
    alertar_recuperado: bool = False
    minutos_sin_latido: float = 0.0
    pid: Optional[int] = None


class VigilanteDeLatido:
    """Vigila que el bucle principal siga dando vueltas.

    Attributes:
        umbral_minutos: Antigüedad a partir de la cual se considera colgado.
    """

    def __init__(
        self,
        umbral_minutos: float = 5.0,
        reloj: Callable[[], datetime] = ahora_utc,
    ) -> None:
        """Construye el vigilante.

        Args:
            umbral_minutos: Minutos sin latido antes de alertar. Tiene que ser
                holgadamente mayor que el intervalo de escritura del latido y
                que la duración de un reinicio normal del servicio, o cada
                ``systemctl restart`` generaría una falsa alarma.
            reloj: Fuente de tiempo en UTC. Inyectable para las pruebas.
        """
        self.umbral_minutos = float(umbral_minutos)
        self._reloj = reloj
        self._alerta_enviada = False

    def evaluar(self, estado: EstadoLatido) -> DecisionLatido:
        """Compara la antigüedad del latido contra el umbral.

        Args:
            estado: Lo leído del archivo de latido.

        Returns:
            La decisión a aplicar.
        """
        # Sin archivo no se alerta. Pasa en el primer arranque tras desplegar
        # esta función, y una alerta ahí solo enseñaría a ignorarlas.
        if not estado.existe or estado.momento_utc is None:
            return DecisionLatido()

        segundos = estado.antiguedad_segundos(self._reloj())
        if segundos is None:
            return DecisionLatido()

        minutos = segundos / 60.0

        if minutos < self.umbral_minutos:
            if self._alerta_enviada:
                self._alerta_enviada = False
                logger.info("El bucle principal volvió a latir (%.1f min de retraso).", minutos)
                return DecisionLatido(
                    alertar_recuperado=True, minutos_sin_latido=minutos, pid=estado.pid
                )
            return DecisionLatido(minutos_sin_latido=minutos, pid=estado.pid)

        if self._alerta_enviada:
            # Ya se avisó de este episodio. Repetir cada minuto convertiría el
            # canal crítico en ruido justo cuando más falta hace leerlo.
            return DecisionLatido(minutos_sin_latido=minutos, pid=estado.pid)

        self._alerta_enviada = True
        logger.critical(
            "El bucle principal lleva %.1f min sin latir (pid=%s). Proceso vivo pero colgado.",
            minutos,
            estado.pid,
        )
        return DecisionLatido(
            alertar_colgado=True, minutos_sin_latido=minutos, pid=estado.pid
        )
