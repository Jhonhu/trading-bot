"""Configuración centralizada de logging.

Todo el sistema loguea a través de :func:`get_logger`. Nunca se usa ``print()``
en código de producción: un bot que corre como servicio systemd durante semanas
necesita un rastro persistente y con marca de tiempo de cada decisión.

Cada línea de log lleva DOS horas:

* la hora de **mercado** (New York), que es con la que se razona sobre trading,
* la hora del **usuario** (zona del usuario), que es la que le sirve al humano.

Esto evita el error clásico de leer un log a las "3 de la tarde" sin saber de
qué ciudad se está hablando.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from src.log_filters import FiltroDeIbInsync

# Formato: hora de mercado | hora de usuario | nivel | módulo | mensaje
_FORMATO = (
    "%(hora_mercado)s NY | %(hora_usuario)s local | %(levelname)-8s | "
    "%(name)-28s | %(message)s"
)

_configurado: bool = False


class _FormateadorDobleZona(logging.Formatter):
    """Formateador que añade la hora en zona de mercado y en zona de usuario.

    Attributes:
        zona_mercado: Zona horaria usada para la lógica de trading.
        zona_usuario: Zona horaria de presentación para el humano.
    """

    def __init__(self, zona_mercado: ZoneInfo, zona_usuario: ZoneInfo) -> None:
        """Inicializa el formateador.

        Args:
            zona_mercado: Zona horaria de mercado (normalmente America/New_York).
            zona_usuario: Zona horaria del usuario (normalmente Etc/GMT+6).
        """
        super().__init__(_FORMATO)
        self.zona_mercado = zona_mercado
        self.zona_usuario = zona_usuario

    def format(self, record: logging.LogRecord) -> str:
        """Añade los campos de doble zona horaria antes de formatear.

        Args:
            record: Registro de log a formatear.

        Returns:
            Línea de log ya formateada.
        """
        momento_utc = datetime.fromtimestamp(record.created, tz=timezone.utc)
        record.hora_mercado = momento_utc.astimezone(self.zona_mercado).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        record.hora_usuario = momento_utc.astimezone(self.zona_usuario).strftime("%H:%M:%S")
        return super().format(record)


def setup_logging(
    directorio_logs: Path,
    nivel: str = "INFO",
    zona_mercado: Optional[ZoneInfo] = None,
    zona_usuario: Optional[ZoneInfo] = None,
    nombre_archivo: str = "trading_bot.log",
) -> None:
    """Configura el logging global del proceso.

    Debe llamarse una sola vez, lo antes posible en ``main.py`` o
    ``health_check.py``. Las llamadas posteriores se ignoran.

    Se instalan tres destinos:

    1. ``stdout`` — para que ``journalctl -u trading-bot`` muestre todo.
    2. Un archivo rotativo con todo el detalle.
    3. Un archivo rotativo separado solo con ``ERROR`` y ``CRITICAL``, para
       poder revisar incidentes sin tener que filtrar miles de líneas.

    Args:
        directorio_logs: Carpeta donde se escriben los archivos de log.
        nivel: Nivel mínimo a registrar (``DEBUG``, ``INFO``, ``WARNING``,
            ``ERROR``).
        zona_mercado: Zona horaria de mercado. Por defecto America/New_York.
        zona_usuario: Zona horaria del usuario. Por defecto Etc/GMT+6.
        nombre_archivo: Nombre base del archivo de log principal.
    """
    global _configurado
    if _configurado:
        return

    zona_mercado = zona_mercado or ZoneInfo("America/New_York")
    zona_usuario = zona_usuario or ZoneInfo("Etc/GMT+6")
    directorio_logs.mkdir(parents=True, exist_ok=True)

    formateador = _FormateadorDobleZona(zona_mercado, zona_usuario)
    raiz = logging.getLogger()
    raiz.setLevel(getattr(logging, nivel.upper(), logging.INFO))

    # Limpiar handlers previos (útil al re-inicializar en tests).
    for handler in list(raiz.handlers):
        raiz.removeHandler(handler)

    # Los filtros van en los HANDLERS, no en los loggers: un filtro puesto en
    # el logger `ib_insync` no vería los registros de `ib_insync.wrapper`,
    # porque al propagar Python solo reaplica los filtros de los handlers.
    consola = logging.StreamHandler(stream=sys.stdout)
    consola.setFormatter(formateador)
    consola.addFilter(FiltroDeIbInsync())
    raiz.addHandler(consola)

    archivo = logging.handlers.RotatingFileHandler(
        directorio_logs / nombre_archivo,
        maxBytes=10 * 1024 * 1024,
        backupCount=10,
        encoding="utf-8",
    )
    archivo.setFormatter(formateador)
    archivo.addFilter(FiltroDeIbInsync())
    raiz.addHandler(archivo)

    archivo_errores = logging.handlers.RotatingFileHandler(
        directorio_logs / "errores.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    archivo_errores.setLevel(logging.ERROR)
    archivo_errores.setFormatter(formateador)
    # `nivel_minimo` aquí y no en los otros: la comprobación de nivel del
    # handler ocurre ANTES que sus filtros, así que un 1102 degradado a INFO
    # llegaría igualmente a errores.log si no se descarta explícitamente.
    archivo_errores.addFilter(FiltroDeIbInsync(nivel_minimo=logging.ERROR))
    raiz.addHandler(archivo_errores)

    # ib_insync es muy verboso en DEBUG y llenaría el disco sin aportar nada.
    logging.getLogger("ib_insync").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)

    _configurado = True


def get_logger(nombre: str) -> logging.Logger:
    """Devuelve un logger con el nombre del módulo que lo pide.

    Args:
        nombre: Normalmente ``__name__``.

    Returns:
        Logger listo para usar.
    """
    return logging.getLogger(nombre)


def reset_logging() -> None:
    """Permite volver a configurar el logging. Uso exclusivo de los tests."""
    global _configurado
    _configurado = False
