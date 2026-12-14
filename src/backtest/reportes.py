"""Fechas de reportes trimestrales (earnings) a partir de los 8-K de la SEC.

Para qué: medir si conviene sostener una posición a través de un reporte o
salir antes (CLAUDE.md §9, política decidida el 25/10/2026: en papel se sigue
al sistema, y antes de dinero real se decide con esta medición). Finnhub gratis
no da histórico; la SEC sí, gratis y oficial.

Un reporte es un 8-K con **Item 2.02** ("Results of Operations and Financial
Condition"). Lo que importa de él no es la fecha del formulario sino la
**sesión de reacción**: la primera apertura que ya incorpora el resultado,
porque ahí cae el hueco que salta el stop. Publicado antes de la apertura, es
ese mismo día; tras el cierre, la sesión siguiente.

Comprobado sobre los 25 símbolos del estudio el 26/10/2026; los arreglos que
necesita la fuente están documentados junto a cada constante del descargador
(`scripts/descargar_reportes_sec.py`).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
APERTURA = time(9, 30)
CIERRE = time(16, 0)

ANTES = "antes"
SESION = "sesion"
DESPUES = "despues"

# NKE presenta un segundo 2.02 a los 2-7 días de cada reporte; JNJ, PFE y BA
# tienen casos sueltos. Dos 2.02 tan juntos son UN evento para el mercado: el
# hueco lo produjo el primero.
DIAS_PARA_FUSIONAR = 10


@dataclass(frozen=True)
class Reporte:
    """Un reporte trimestral.

    Attributes:
        simbolo: Ticker.
        publicado_ny: Instante de aceptación en la SEC, en hora de NY (ISO).
        tramo: ``antes`` / ``sesion`` / ``despues`` de la sesión regular.
        origen: CIK del que salió, o ``manual``.
    """

    simbolo: str
    publicado_ny: str
    tramo: str
    origen: str

    @property
    def fecha(self) -> str:
        """Fecha de publicación en NY, ``YYYY-MM-DD``."""
        return self.publicado_ny[:10]


def a_hora_ny(aceptacion_utc: str) -> datetime:
    """Convierte el ``acceptanceDateTime`` de la SEC (UTC) a hora de NY.

    La SEC lo da en UTC con sufijo ``Z``. Convertir con un desfase fijo fallaría
    medio año: las 21:04Z son las 16:04 NY en enero, pero las 17:04 en julio.

    Args:
        aceptacion_utc: Por ejemplo ``"2026-07-29T20:04:53.000Z"``.

    Returns:
        El instante en la zona de NY.
    """
    return datetime.fromisoformat(aceptacion_utc.replace("Z", "+00:00")).astimezone(NY)


def clasificar_tramo(instante_ny: datetime) -> str:
    """Antes de la apertura, en sesión, o tras el cierre.

    Args:
        instante_ny: Hora de publicación en NY.

    Returns:
        ``ANTES``, ``SESION`` o ``DESPUES``.
    """
    hora = instante_ny.time()
    if hora < APERTURA:
        return ANTES
    if hora >= CIERRE:
        return DESPUES
    return SESION


def extraer_reportes(
    simbolo: str, bloques: Iterable[Dict[str, Any]], origen: str, desde: str
) -> List[Reporte]:
    """Los 8-K con Item 2.02 de los bloques de ``submissions`` de la SEC.

    Las enmiendas (``8-K/A``) no cuentan: corrigen un reporte que ya movió el
    precio el día del original.

    Args:
        simbolo: Ticker.
        bloques: ``filings.recent`` y las páginas de ``filings.files``.
        origen: CIK, para dejar constancia.
        desde: Fecha mínima de publicación, ``YYYY-MM-DD``.

    Returns:
        Los reportes, sin ordenar ni fusionar.
    """
    reportes: List[Reporte] = []
    for bloque in bloques:
        for forma, items, aceptacion in zip(
            bloque.get("form", []), bloque.get("items", []), bloque.get("acceptanceDateTime", [])
        ):
            if forma != "8-K" or "2.02" not in str(items).split(","):
                continue
            instante = a_hora_ny(aceptacion)
            if instante.date().isoformat() < desde:
                continue
            reportes.append(
                Reporte(simbolo, instante.isoformat(), clasificar_tramo(instante), origen)
            )
    return reportes


def fusionar_cercanos(
    reportes: Iterable[Reporte], dias: int = DIAS_PARA_FUSIONAR
) -> List[Reporte]:
    """Une los reportes a menos de ``dias`` del último conservado.

    Se compara contra el último CONSERVADO, no contra el anterior: una cadena de
    presentaciones cada 7 días no se funde entera en una sola.

    Args:
        reportes: De un mismo símbolo, en cualquier orden.
        dias: Separación mínima para contar como reportes distintos.

    Returns:
        Los reportes conservados, en orden cronológico.
    """
    conservados: List[Reporte] = []
    for reporte in sorted(set(reportes), key=lambda r: r.publicado_ny):
        if conservados:
            previo = date.fromisoformat(conservados[-1].fecha)
            if (date.fromisoformat(reporte.fecha) - previo).days < dias:
                continue
        conservados.append(reporte)
    return conservados


def sesion_de_reaccion(reporte: Reporte, sesiones: Sequence[str]) -> Optional[str]:
    """La primera sesión cuya apertura ya incorpora el reporte.

    Antes de la apertura o en sesión: ese mismo día, si fue sesión. Tras el
    cierre: la siguiente. Un reporte publicado un día sin sesión (fin de semana,
    festivo) reacciona en la siguiente sesión.

    Args:
        reporte: El reporte.
        sesiones: Fechas de sesión ``YYYY-MM-DD``, en orden.

    Returns:
        La fecha de la sesión de reacción, o ``None`` si cae después de la
        última sesión conocida.
    """
    fecha = reporte.fecha
    for sesion in sesiones:
        if sesion > fecha or (sesion == fecha and reporte.tramo != DESPUES):
            return sesion
    return None


def guardar(reportes: Dict[str, List[Reporte]], ruta: Path) -> None:
    """Escribe los reportes por símbolo en JSON.

    Args:
        reportes: ``{simbolo: [Reporte, ...]}``.
        ruta: Archivo destino.
    """
    datos = {simbolo: [asdict(r) for r in lista] for simbolo, lista in sorted(reportes.items())}
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(datos, indent=1, ensure_ascii=False), encoding="utf-8")


def cargar(ruta: Path) -> Dict[str, List[Reporte]]:
    """Lee lo escrito por :func:`guardar`.

    Args:
        ruta: Archivo JSON.

    Returns:
        ``{simbolo: [Reporte, ...]}``.
    """
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    return {simbolo: [Reporte(**r) for r in lista] for simbolo, lista in datos.items()}
