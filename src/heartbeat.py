"""Latido del bucle principal: la única señal de que el bot está VIVO por dentro.

Por qué existe este módulo
--------------------------
El 21/08/2026 el bucle principal se quedó bloqueado **11 horas** con una
posición abierta de 2284 acciones de NVDA. Durante todo ese tiempo:

* no corrió ninguna tarea programada,
* no se monitorizó la posición,
* no se procesó ningún comando de Telegram,
* y ``systemctl status`` decía ``active (running)``.

El proceso estaba vivo. Simplemente no hacía nada: el hilo principal se quedó
esperando una respuesta de IB que nunca llegó, y solo se desbloqueó cuando
entró tráfico nuevo en el socket.

Ninguna de las vigilancias existentes podía verlo:

* ``systemd`` solo sabe si el proceso existe.
* ``health_check.py`` comprueba el container de Docker y el socket TCP a
  IBGateway — que estaban perfectamente bien.

Es decir, **un proceso colgado se veía idéntico a uno sano**. Este módulo
existe para romper esa ambigüedad.

Cómo funciona
-------------
El bucle principal escribe una marca de tiempo en cada vuelta. El servicio
``health-check``, que es un **proceso separado**, la lee y avisa si envejece.
La separación de procesos es el punto entero: un bot colgado no puede
detectarse a sí mismo.

Sobre el archivo
----------------
Va en su propio archivo, no dentro de ``trading_state.json``, por lo mismo que
el resto del estado está separado: ``trading-bot`` escribe aquí y
``health-check`` solo lee, así que no hay dos procesos escribiendo el mismo
archivo. La escritura es atómica (temporal + ``os.replace``) para que el lector
nunca vea un JSON a medias.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from src.logger_config import get_logger
from src.timeutils import a_iso_utc, ahora_utc, desde_iso_utc

logger = get_logger(__name__)


@dataclass
class EstadoLatido:
    """Lo que el vigilante necesita saber del bucle principal.

    Attributes:
        existe: Si el archivo de latido está presente y es legible.
        momento_utc: Instante del último latido.
        pid: Proceso que lo escribió.
        vueltas: Vueltas del bucle acumuladas desde el arranque.
    """

    existe: bool = False
    momento_utc: Optional[datetime] = None
    pid: Optional[int] = None
    vueltas: int = 0

    def antiguedad_segundos(self, ahora: Optional[datetime] = None) -> Optional[float]:
        """Cuánto hace que el bucle no da señales de vida.

        Args:
            ahora: Instante de referencia. Por defecto, ahora mismo.

        Returns:
            Segundos transcurridos, o ``None`` si no hay latido que medir.
        """
        if self.momento_utc is None:
            return None
        return ((ahora or ahora_utc()) - self.momento_utc).total_seconds()


class Latido:
    """Escribe y lee la marca de vida del bucle principal.

    Attributes:
        ruta: Archivo donde vive la marca.
        intervalo_minimo_segundos: Cada cuánto se escribe como mucho.
    """

    def __init__(
        self,
        ruta: Path,
        intervalo_minimo_segundos: float = 15.0,
        reloj: Callable[[], datetime] = ahora_utc,
    ) -> None:
        """Construye el latido.

        Args:
            ruta: Archivo donde escribir la marca.
            intervalo_minimo_segundos: Frecuencia máxima de escritura. El bucle
                gira una vez por segundo; escribir en cada vuelta serían ~86 400
                escrituras al día sin ninguna ganancia, porque el umbral de
                alerta se mide en minutos.
            reloj: Fuente de tiempo en UTC. Inyectable para las pruebas.
        """
        self.ruta = Path(ruta)
        self.intervalo_minimo_segundos = float(intervalo_minimo_segundos)
        self._reloj = reloj
        self._ultimo_escrito: Optional[datetime] = None
        self._vueltas = 0

    def marcar(self, forzar: bool = False) -> bool:
        """Registra una vuelta del bucle.

        Args:
            forzar: Escribir aunque no haya pasado el intervalo mínimo.

        Returns:
            ``True`` si se escribió en disco.
        """
        self._vueltas += 1
        ahora = self._reloj()

        if not forzar and self._ultimo_escrito is not None:
            transcurrido = (ahora - self._ultimo_escrito).total_seconds()
            if transcurrido < self.intervalo_minimo_segundos:
                return False

        datos = {
            "ultimo_latido_utc": a_iso_utc(ahora),
            "pid": os.getpid(),
            "vueltas": self._vueltas,
        }

        try:
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            temporal = self.ruta.with_suffix(self.ruta.suffix + ".tmp")
            temporal.write_text(json.dumps(datos, indent=2), encoding="utf-8")
            os.replace(temporal, self.ruta)
        except OSError as error:
            # No se propaga: quedarse sin latido degrada la vigilancia, pero
            # tumbar el bucle principal por un fallo de disco sería mucho peor
            # — dejaría de vigilar las posiciones abiertas de verdad.
            logger.error("No se pudo escribir el latido en %s: %s", self.ruta, error)
            return False

        self._ultimo_escrito = ahora
        return True

    def leer(self) -> EstadoLatido:
        """Lee la última marca escrita por el bucle principal.

        Returns:
            El estado del latido. Si el archivo no existe o está corrupto,
            devuelve un estado con ``existe=False`` en lugar de lanzar: el
            vigilante nunca debe caerse por culpa de lo que vigila.
        """
        try:
            crudo = json.loads(self.ruta.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return EstadoLatido(existe=False)
        except (OSError, json.JSONDecodeError) as error:
            logger.warning("Latido ilegible en %s: %s", self.ruta, error)
            return EstadoLatido(existe=False)

        if not isinstance(crudo, dict):
            return EstadoLatido(existe=False)

        return EstadoLatido(
            existe=True,
            momento_utc=desde_iso_utc(crudo.get("ultimo_latido_utc")),
            pid=_entero_o_none(crudo.get("pid")),
            vueltas=_entero_o_none(crudo.get("vueltas")) or 0,
        )


def _entero_o_none(valor: Any) -> Optional[int]:
    """Convierte a entero sin lanzar.

    Args:
        valor: Valor crudo leído del JSON.

    Returns:
        El entero, o ``None`` si no se puede convertir.
    """
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None
