"""Caché en disco para datos de mercado y noticias.

Objetivo: no volver a pedir lo mismo dos veces. Aplica sobre todo a los
históricos de velas diarias — descargarlos de IB es lento y, dentro del mismo
día de mercado, el resultado no cambia.

La caché es **deliberadamente conservadora**: guarda datos históricos y
noticias, nunca precios en tiempo real ni estado de posiciones. Un precio
cacheado sería un error de diseño con consecuencias de dinero: se calcularía un
tamaño de posición sobre un número viejo.
"""

from __future__ import annotations

import hashlib
import json
import pickle
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from src.logger_config import get_logger
from src.timeutils import a_iso_utc, ahora_utc, desde_iso_utc

logger = get_logger(__name__)


@dataclass
class EntradaCache:
    """Metadatos de una entrada de caché.

    Attributes:
        clave: Identificador de la entrada.
        guardado_utc: Cuándo se guardó.
        vigencia_minutos: Cuántos minutos sigue siendo válida.
    """

    clave: str
    guardado_utc: str
    vigencia_minutos: int


class Cache:
    """Caché sencilla en disco con expiración por tiempo.

    Attributes:
        directorio: Carpeta donde se guardan los archivos de caché.
    """

    def __init__(self, directorio: Path) -> None:
        """Inicializa la caché.

        Args:
            directorio: Carpeta de almacenamiento. Se crea si no existe.
        """
        self.directorio = directorio
        self.directorio.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _hash(clave: str) -> str:
        """Convierte una clave en un nombre de archivo seguro.

        Args:
            clave: Clave lógica, por ejemplo ``"historico:NVDA:6 M:1 day"``.

        Returns:
            Hash hexadecimal corto.
        """
        return hashlib.sha256(clave.encode("utf-8")).hexdigest()[:24]

    def _ruta_datos(self, clave: str) -> Path:
        """Ruta del archivo de datos de una clave.

        Args:
            clave: Clave lógica.

        Returns:
            Ruta al archivo ``.pkl``.
        """
        return self.directorio / f"{self._hash(clave)}.pkl"

    def _ruta_meta(self, clave: str) -> Path:
        """Ruta del archivo de metadatos de una clave.

        Args:
            clave: Clave lógica.

        Returns:
            Ruta al archivo ``.json``.
        """
        return self.directorio / f"{self._hash(clave)}.json"

    def guardar(self, clave: str, valor: Any, vigencia_minutos: int) -> None:
        """Guarda un valor en la caché.

        Args:
            clave: Clave lógica.
            valor: Objeto serializable con ``pickle``.
            vigencia_minutos: Cuántos minutos será válido.
        """
        try:
            with self._ruta_datos(clave).open("wb") as archivo:
                pickle.dump(valor, archivo)
            meta = {
                "clave": clave,
                "guardado_utc": a_iso_utc(ahora_utc()),
                "vigencia_minutos": vigencia_minutos,
            }
            self._ruta_meta(clave).write_text(json.dumps(meta), encoding="utf-8")
        except (OSError, pickle.PicklingError) as error:
            # Un fallo de caché nunca debe romper el flujo: se pierde la
            # optimización, no la funcionalidad.
            logger.warning("No se pudo guardar en caché '%s': %s", clave, error)

    def obtener(self, clave: str) -> Optional[Any]:
        """Recupera un valor de la caché si sigue vigente.

        Args:
            clave: Clave lógica.

        Returns:
            El valor guardado, o ``None`` si no existe o ya expiró.
        """
        ruta_meta = self._ruta_meta(clave)
        ruta_datos = self._ruta_datos(clave)

        if not ruta_meta.exists() or not ruta_datos.exists():
            return None

        try:
            meta = json.loads(ruta_meta.read_text(encoding="utf-8"))
            guardado = desde_iso_utc(meta.get("guardado_utc"))
            vigencia = int(meta.get("vigencia_minutos", 0))

            if guardado is None:
                return None
            if ahora_utc() - guardado > timedelta(minutes=vigencia):
                logger.debug("Entrada de caché '%s' expirada.", clave)
                return None

            with ruta_datos.open("rb") as archivo:
                return pickle.load(archivo)

        except (OSError, json.JSONDecodeError, pickle.UnpicklingError, ValueError) as error:
            logger.warning("No se pudo leer la caché '%s': %s", clave, error)
            return None

    def invalidar(self, clave: str) -> None:
        """Elimina una entrada de la caché.

        Args:
            clave: Clave lógica.
        """
        for ruta in (self._ruta_datos(clave), self._ruta_meta(clave)):
            try:
                ruta.unlink(missing_ok=True)
            except OSError as error:
                logger.warning("No se pudo invalidar la caché '%s': %s", clave, error)

    def limpiar_expiradas(self) -> int:
        """Borra del disco todas las entradas ya expiradas.

        Returns:
            Número de entradas eliminadas.
        """
        eliminadas = 0
        for ruta_meta in self.directorio.glob("*.json"):
            try:
                meta = json.loads(ruta_meta.read_text(encoding="utf-8"))
                guardado = desde_iso_utc(meta.get("guardado_utc"))
                vigencia = int(meta.get("vigencia_minutos", 0))
                if guardado is None or ahora_utc() - guardado > timedelta(minutes=vigencia):
                    self.invalidar(str(meta.get("clave", "")))
                    eliminadas += 1
            except (OSError, json.JSONDecodeError, ValueError):
                continue
        return eliminadas

    # ------------------------------------------------------- ayudas de dominio
    def obtener_historico(
        self,
        simbolo: str,
        duracion: str,
        tamano_vela: str,
    ) -> Optional[pd.DataFrame]:
        """Recupera un histórico de velas cacheado.

        Args:
            simbolo: Ticker.
            duracion: Ventana histórica solicitada.
            tamano_vela: Tamaño de vela solicitado.

        Returns:
            El DataFrame cacheado, o ``None``.
        """
        return self.obtener(f"historico:{simbolo}:{duracion}:{tamano_vela}")

    def guardar_historico(
        self,
        simbolo: str,
        duracion: str,
        tamano_vela: str,
        marco: pd.DataFrame,
        vigencia_minutos: int = 240,
    ) -> None:
        """Guarda un histórico de velas en caché.

        Args:
            simbolo: Ticker.
            duracion: Ventana histórica.
            tamano_vela: Tamaño de vela.
            marco: DataFrame a guardar.
            vigencia_minutos: Vigencia. Cuatro horas por defecto: las velas
                diarias no cambian dentro de la misma sesión, pero se refresca
                lo bastante seguido como para incorporar la vela del día en
                curso durante el horario de mercado.
        """
        self.guardar(f"historico:{simbolo}:{duracion}:{tamano_vela}", marco, vigencia_minutos)
