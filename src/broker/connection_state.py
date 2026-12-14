"""Estado compartido de la conexión con IBGateway.

``state/connection_status.json`` lo **escribe únicamente health-check.service**
y lo **leen** el comando ``/health_check`` de Telegram y el bot de trading.

La separación respecto a ``trading_state.json`` es deliberada: son dos procesos
independientes (``trading-bot.service`` y ``health-check.service``) y si ambos
escribieran el mismo archivo tendríamos una condición de carrera con
consecuencias difíciles de depurar. Cada uno escribe el suyo y lee el del otro.

Como en el otro almacén de estado, la escritura es atómica
(*write-to-temp + rename*).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger_config import get_logger
from src.timeutils import a_iso_utc, ahora_utc, desde_iso_utc

logger = get_logger(__name__)


@dataclass
class RegistroDesconexion:
    """Una desconexión registrada en el historial.

    Attributes:
        inicio_utc: Cuándo se detectó la desconexión.
        fin_utc: Cuándo se recuperó la conexión, o ``None`` si sigue caída.
        duracion_minutos: Duración total en minutos, o ``None`` si sigue caída.
        motivo: Qué verificación falló (``docker``, ``socket`` o ambas).
        esperada: ``True`` si ocurrió en la ventana normal del domingo.
    """

    inicio_utc: str
    fin_utc: Optional[str] = None
    duracion_minutos: Optional[float] = None
    motivo: str = ""
    esperada: bool = False


@dataclass
class EstadoConexion:
    """Snapshot completo del estado de conexión.

    Attributes:
        conectado: ``True`` solo si ambas verificaciones pasan.
        docker_ok: ``True`` si el container aparece como "Up".
        socket_ok: ``True`` si el puerto 4001 acepta conexión TCP.
        ultima_verificacion_utc: Cuándo se corrió la última verificación.
        desconectado_desde_utc: Inicio de la desconexión activa, si la hay.
        ultimo_motivo: Descripción del último fallo detectado.
        ultima_alerta_utc: Cuándo se envió la última alerta por Telegram.
        historial: Últimas desconexiones registradas, la más reciente primero.
        servicio_iniciado_utc: Cuándo arrancó health-check.service.
    """

    conectado: bool = False
    docker_ok: bool = False
    socket_ok: bool = False
    ultima_verificacion_utc: Optional[str] = None
    desconectado_desde_utc: Optional[str] = None
    ultimo_motivo: str = ""
    ultima_alerta_utc: Optional[str] = None
    historial: List[Dict[str, Any]] = field(default_factory=list)
    servicio_iniciado_utc: Optional[str] = None

    @property
    def duracion_desconexion(self) -> Optional[float]:
        """Horas que lleva caída la conexión.

        Returns:
            Horas transcurridas, o ``None`` si la conexión está bien.
        """
        inicio = desde_iso_utc(self.desconectado_desde_utc)
        if inicio is None:
            return None
        return (ahora_utc() - inicio).total_seconds() / 3600


class ConnectionStateStore:
    """Lectura y escritura atómica de ``state/connection_status.json``.

    Attributes:
        ruta: Ruta absoluta al archivo de estado de conexión.
        max_historial: Cuántas desconexiones se conservan en el historial.
    """

    def __init__(self, ruta: Path, max_historial: int = 50) -> None:
        """Inicializa el almacén.

        Args:
            ruta: Ruta absoluta a ``connection_status.json``.
            max_historial: Número máximo de desconexiones a conservar.
        """
        self.ruta = ruta
        self.max_historial = max_historial
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self._candado = threading.RLock()

    def leer(self) -> EstadoConexion:
        """Lee el estado de conexión del disco.

        Returns:
            El estado actual. Si el archivo no existe o está corrupto, devuelve
            un estado por defecto (marcado como desconectado, que es la
            suposición conservadora).
        """
        with self._candado:
            if not self.ruta.exists():
                return EstadoConexion()
            try:
                contenido = json.loads(self.ruta.read_text(encoding="utf-8"))
                return EstadoConexion(**contenido)
            except (json.JSONDecodeError, OSError, TypeError) as error:
                logger.error(
                    "No se pudo leer %s (%s). Se asume desconectado por precaución.",
                    self.ruta,
                    error,
                )
                return EstadoConexion()

    def escribir(self, estado: EstadoConexion) -> None:
        """Persiste el estado de conexión de forma atómica.

        Args:
            estado: Estado a guardar.
        """
        with self._candado:
            estado.historial = estado.historial[: self.max_historial]
            descriptor, ruta_temporal = tempfile.mkstemp(
                dir=str(self.ruta.parent), prefix=".connection_", suffix=".tmp"
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
                    json.dump(asdict(estado), archivo, indent=2, ensure_ascii=False)
                    archivo.flush()
                    os.fsync(archivo.fileno())
                os.replace(ruta_temporal, self.ruta)
            except OSError as error:
                logger.error("Fallo al escribir %s: %s", self.ruta, error)
                try:
                    os.unlink(ruta_temporal)
                except OSError:
                    pass
                raise

    def registrar_desconexion(
        self,
        motivo: str,
        esperada: bool,
        momento: Optional[datetime] = None,
    ) -> EstadoConexion:
        """Marca el inicio de una desconexión (si no había una ya activa).

        Args:
            motivo: Qué verificación falló.
            esperada: ``True`` si cae en la ventana normal del domingo.
            momento: Instante de detección. Por defecto, ahora.

        Returns:
            El estado ya actualizado.
        """
        instante = momento or ahora_utc()
        estado = self.leer()

        if estado.desconectado_desde_utc is None:
            estado.desconectado_desde_utc = a_iso_utc(instante)
            estado.historial.insert(
                0,
                asdict(
                    RegistroDesconexion(
                        inicio_utc=a_iso_utc(instante),
                        motivo=motivo,
                        esperada=esperada,
                    )
                ),
            )
            logger.warning(
                "Desconexión detectada (%s). Esperada: %s", motivo, "sí" if esperada else "NO"
            )

        estado.conectado = False
        estado.ultimo_motivo = motivo
        estado.ultima_verificacion_utc = a_iso_utc(instante)
        self.escribir(estado)
        return estado

    def registrar_reconexion(self, momento: Optional[datetime] = None) -> EstadoConexion:
        """Cierra la desconexión activa y marca la conexión como restaurada.

        Args:
            momento: Instante de recuperación. Por defecto, ahora.

        Returns:
            El estado ya actualizado.
        """
        instante = momento or ahora_utc()
        estado = self.leer()

        if estado.desconectado_desde_utc is not None:
            inicio = desde_iso_utc(estado.desconectado_desde_utc)
            duracion = (instante - inicio).total_seconds() / 60 if inicio else None
            if estado.historial:
                estado.historial[0]["fin_utc"] = a_iso_utc(instante)
                estado.historial[0]["duracion_minutos"] = (
                    round(duracion, 1) if duracion is not None else None
                )
            logger.info(
                "Conexión restaurada tras %.1f minutos", duracion if duracion else 0.0
            )

        estado.conectado = True
        estado.docker_ok = True
        estado.socket_ok = True
        estado.desconectado_desde_utc = None
        estado.ultimo_motivo = ""
        estado.ultima_alerta_utc = None
        estado.ultima_verificacion_utc = a_iso_utc(instante)
        self.escribir(estado)
        return estado

    def actualizar_verificacion(
        self,
        docker_ok: bool,
        socket_ok: bool,
        momento: Optional[datetime] = None,
    ) -> EstadoConexion:
        """Guarda el resultado de una verificación sin cambiar el estado global.

        Args:
            docker_ok: Resultado de la verificación de Docker.
            socket_ok: Resultado de la verificación del socket TCP.
            momento: Instante de la verificación. Por defecto, ahora.

        Returns:
            El estado ya actualizado.
        """
        estado = self.leer()
        estado.docker_ok = docker_ok
        estado.socket_ok = socket_ok
        estado.ultima_verificacion_utc = a_iso_utc(momento or ahora_utc())
        self.escribir(estado)
        return estado

    def marcar_alerta_enviada(self, momento: Optional[datetime] = None) -> None:
        """Anota que se acaba de enviar una alerta de desconexión.

        Args:
            momento: Instante del envío. Por defecto, ahora.
        """
        estado = self.leer()
        estado.ultima_alerta_utc = a_iso_utc(momento or ahora_utc())
        self.escribir(estado)

    def ultimas_desconexiones(self, cantidad: int = 10) -> List[RegistroDesconexion]:
        """Devuelve las últimas desconexiones registradas.

        Args:
            cantidad: Cuántas devolver.

        Returns:
            Lista de registros, la más reciente primero.
        """
        estado = self.leer()
        return [RegistroDesconexion(**registro) for registro in estado.historial[:cantidad]]
