"""Utilidades de zonas horarias y calendario de mercado.

Este módulo concentra TODA la aritmética de fechas y horas del sistema. Existe
para que ningún otro módulo tenga que decidir por su cuenta "¿en qué zona
horaria estoy calculando esto?", que es exactamente el tipo de error que en un
bot de trading se manifiesta como una orden enviada una hora tarde.

Las tres reglas del sistema:

1. **Internamente todo se guarda en UTC.** Los archivos de estado, el journal
   y los timestamps de expiración usan siempre UTC en formato ISO-8601.
2. **Toda decisión de scheduling se toma en zona de MERCADO** (New York).
   Apertura, cierre, pre-análisis del viernes, pre-market del lunes y ventana
   del domingo.
3. **La zona del USUARIO solo se usa para mostrar.** zona del usuario (UTC−6, sin horario de verano) no observa
   horario de verano (UTC-6 todo el año); New York sí. ``zoneinfo`` maneja
   ambas de forma independiente y correcta.

Nota de arquitectura: este archivo no aparecía en la estructura original del
proyecto. Se agregó para evitar duplicar lógica de fechas en seis módulos
distintos. Ver docs/ARCHITECTURE.md, sección "Desviaciones de la estructura
original".
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# Días festivos del mercado estadounidense (NYSE/NASDAQ).
#
# Se mantienen a mano en vez de usar una librería de calendarios porque la
# lista es corta, cambia una vez al año, y una dependencia extra en un sistema
# que maneja dinero es una superficie de riesgo adicional.
#
# IMPORTANTE: revisar y extender esta lista cada enero. Si el bot corre un día
# festivo sin saberlo, intentará analizar datos de un mercado cerrado.
# ---------------------------------------------------------------------------
FESTIVOS_MERCADO_EEUU: frozenset[date] = frozenset(
    {
        # 2026
        date(2026, 1, 1),    # Año Nuevo
        date(2026, 1, 19),   # Martin Luther King Jr. Day
        date(2026, 2, 16),   # Presidents' Day
        date(2026, 4, 3),    # Good Friday
        date(2026, 5, 25),   # Memorial Day
        date(2026, 6, 19),   # Juneteenth
        date(2026, 7, 3),    # Independence Day (observado)
        date(2026, 9, 7),    # Labor Day
        date(2026, 11, 26),  # Thanksgiving
        date(2026, 12, 25),  # Navidad
        # 2027
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),   # Juneteenth (observado)
        date(2027, 7, 5),    # Independence Day (observado)
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),  # Navidad (observado)
    }
)

# Cierres anticipados (mercado cierra a las 13:00 NY en vez de 16:00).
CIERRES_ANTICIPADOS: frozenset[date] = frozenset(
    {
        date(2026, 7, 2),
        date(2026, 11, 27),
        date(2026, 12, 24),
        date(2027, 11, 26),
    }
)

_FORMATO_ISO_UTC = "%Y-%m-%dT%H:%M:%S%z"


# ---------------------------------------------------------------------------
# Momento actual
# ---------------------------------------------------------------------------
def ahora_utc() -> datetime:
    """Momento actual en UTC, siempre con zona horaria explícita.

    Returns:
        ``datetime`` consciente de zona, en UTC.
    """
    return datetime.now(tz=timezone.utc)


def ahora_mercado(zona_mercado: ZoneInfo) -> datetime:
    """Momento actual en la zona horaria de mercado.

    Args:
        zona_mercado: Zona horaria de mercado (America/New_York).

    Returns:
        ``datetime`` consciente de zona, en hora de mercado.
    """
    return ahora_utc().astimezone(zona_mercado)


def a_mercado(momento: datetime, zona_mercado: ZoneInfo) -> datetime:
    """Convierte cualquier ``datetime`` consciente de zona a hora de mercado.

    Args:
        momento: Instante a convertir. Debe tener zona horaria.
        zona_mercado: Zona horaria destino.

    Returns:
        El mismo instante expresado en hora de mercado.

    Raises:
        ValueError: Si ``momento`` es naive (sin zona horaria). Un datetime sin
            zona es ambiguo y en este sistema nunca debe circular.
    """
    _exigir_consciente(momento)
    return momento.astimezone(zona_mercado)


def _exigir_consciente(momento: datetime) -> None:
    """Verifica que un ``datetime`` tenga zona horaria.

    Args:
        momento: Instante a verificar.

    Raises:
        ValueError: Si el ``datetime`` es naive.
    """
    if momento.tzinfo is None or momento.tzinfo.utcoffset(momento) is None:
        raise ValueError(
            "Se recibió un datetime sin zona horaria. En este sistema todos los "
            "instantes deben ser conscientes de zona para evitar interpretar mal "
            "una hora de mercado como hora local."
        )


# ---------------------------------------------------------------------------
# Serialización
# ---------------------------------------------------------------------------
def a_iso_utc(momento: datetime) -> str:
    """Serializa un instante a texto ISO-8601 en UTC.

    Args:
        momento: Instante consciente de zona.

    Returns:
        Cadena ISO-8601, por ejemplo ``"2026-07-27T19:30:00+00:00"``.
    """
    _exigir_consciente(momento)
    return momento.astimezone(timezone.utc).isoformat()


def desde_iso_utc(texto: Optional[str]) -> Optional[datetime]:
    """Deserializa un texto ISO-8601 a ``datetime`` en UTC.

    Args:
        texto: Cadena ISO-8601, o ``None``.

    Returns:
        ``datetime`` en UTC, o ``None`` si la entrada era ``None`` o vacía.

    Raises:
        ValueError: Si el texto no es una fecha ISO-8601 válida.
    """
    if not texto:
        return None
    momento = datetime.fromisoformat(texto)
    if momento.tzinfo is None:
        # Tolerancia con estados escritos por versiones anteriores: se asume UTC.
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Presentación al usuario
# ---------------------------------------------------------------------------
def formatear_para_usuario(
    momento: datetime,
    zona_usuario: ZoneInfo,
    zona_mercado: Optional[ZoneInfo] = None,
    incluir_mercado: bool = True,
) -> str:
    """Formatea un instante para mostrárselo al usuario en Telegram o logs.

    Args:
        momento: Instante consciente de zona.
        zona_usuario: Zona horaria del usuario (solo presentación).
        zona_mercado: Zona horaria de mercado, para mostrarla en paralelo.
        incluir_mercado: Si es ``True`` y se dio ``zona_mercado``, añade la
            hora de mercado entre paréntesis.

    Returns:
        Texto legible, por ejemplo
        ``"2026-07-27 13:30 (zona del usuario) / 15:30 NY"``.
    """
    _exigir_consciente(momento)
    local = momento.astimezone(zona_usuario)
    texto = local.strftime("%Y-%m-%d %H:%M")

    if incluir_mercado and zona_mercado is not None:
        mercado = momento.astimezone(zona_mercado)
        texto = f"{texto} local / {mercado.strftime('%H:%M')} NY"

    return texto


def formatear_duracion(delta: timedelta) -> str:
    """Convierte una duración a texto legible en español.

    Args:
        delta: Duración a formatear.

    Returns:
        Texto como ``"2 h 15 min"`` o ``"3 días 4 h"``.
    """
    total_segundos = int(abs(delta.total_seconds()))
    dias, resto = divmod(total_segundos, 86400)
    horas, resto = divmod(resto, 3600)
    minutos = resto // 60

    if dias:
        return f"{dias} día{'s' if dias != 1 else ''} {horas} h"
    if horas:
        return f"{horas} h {minutos} min"
    return f"{minutos} min"


# ---------------------------------------------------------------------------
# Calendario de mercado
# ---------------------------------------------------------------------------
def es_dia_habil_mercado(dia: date, festivos: Iterable[date] = FESTIVOS_MERCADO_EEUU) -> bool:
    """Indica si una fecha es día hábil de mercado en EE. UU.

    Args:
        dia: Fecha a evaluar (ya en zona de mercado).
        festivos: Conjunto de festivos a considerar.

    Returns:
        ``True`` si no es fin de semana ni festivo.
    """
    if dia.weekday() >= 5:  # 5 = sábado, 6 = domingo
        return False
    return dia not in set(festivos)


def hora_cierre_mercado(dia: date, cierre_normal: time = time(16, 0)) -> time:
    """Hora de cierre del mercado para una fecha dada, en hora de mercado.

    Args:
        dia: Fecha a evaluar.
        cierre_normal: Hora de cierre en un día normal.

    Returns:
        ``time(13, 0)`` en días de cierre anticipado, ``cierre_normal`` si no.
    """
    if dia in CIERRES_ANTICIPADOS:
        return time(13, 0)
    return cierre_normal


def mercado_abierto(
    momento_mercado: datetime,
    apertura: time = time(9, 30),
    cierre: time = time(16, 0),
) -> bool:
    """Indica si el mercado regular está abierto en un instante dado.

    Args:
        momento_mercado: Instante YA convertido a zona de mercado.
        apertura: Hora de apertura regular.
        cierre: Hora de cierre regular (se ajusta en cierres anticipados).

    Returns:
        ``True`` si el mercado regular está abierto en ese momento.
    """
    _exigir_consciente(momento_mercado)
    dia = momento_mercado.date()
    if not es_dia_habil_mercado(dia):
        return False
    cierre_real = hora_cierre_mercado(dia, cierre)
    return apertura <= momento_mercado.time() < cierre_real


def parsear_hora(texto: str) -> time:
    """Convierte una cadena ``"HH:MM"`` de config.yaml a ``time``.

    Args:
        texto: Hora en formato de 24 horas, por ejemplo ``"15:00"``.

    Returns:
        Objeto ``time``.

    Raises:
        ValueError: Si el formato no es ``HH:MM``.
    """
    partes = texto.strip().split(":")
    if len(partes) != 2:
        raise ValueError(f"Hora inválida en configuración: '{texto}'. Se esperaba 'HH:MM'.")
    return time(int(partes[0]), int(partes[1]))


def en_ventana_domingo(
    momento_mercado: datetime,
    inicio: time,
    fin: time,
) -> bool:
    """Indica si el instante cae en la ventana esperada de reconexión dominical.

    IBGateway se desconecta cada domingo por diseño de Interactive Brokers.
    Dentro de esta ventana, una desconexión es NORMAL y la alerta debe ser
    informativa; fuera de ella, es INESPERADA y la alerta debe ser crítica.

    Args:
        momento_mercado: Instante YA convertido a zona de mercado.
        inicio: Hora de inicio de la ventana (hora de mercado).
        fin: Hora de fin de la ventana (hora de mercado).

    Returns:
        ``True`` si es domingo y la hora cae dentro de la ventana.
    """
    _exigir_consciente(momento_mercado)
    if momento_mercado.weekday() != 6:  # 6 = domingo
        return False
    return inicio <= momento_mercado.time() <= fin


def dias_habiles_hacia_atras(
    desde: date,
    cantidad: int,
    festivos: Iterable[date] = FESTIVOS_MERCADO_EEUU,
) -> list[date]:
    """Devuelve los N días hábiles de mercado anteriores o iguales a una fecha.

    Se usa para la ventana rodante de 5 días hábiles de la regla PDT.

    Args:
        desde: Fecha de referencia (incluida si es hábil).
        cantidad: Cuántos días hábiles devolver.
        festivos: Conjunto de festivos a considerar.

    Returns:
        Lista de fechas, de la más reciente a la más antigua.
    """
    resultado: list[date] = []
    cursor = desde
    # Tope defensivo: evita un bucle infinito si la lista de festivos fuera absurda.
    limite_iteraciones = cantidad * 5 + 30
    while len(resultado) < cantidad and limite_iteraciones > 0:
        if es_dia_habil_mercado(cursor, festivos):
            resultado.append(cursor)
        cursor -= timedelta(days=1)
        limite_iteraciones -= 1
    return resultado
