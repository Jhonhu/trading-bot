"""Lista de seguimiento: símbolos fuera del universo que el usuario solo mira.

Solo informa. No opera, no consulta a Interactive Brokers (ni cuenta, ni
órdenes, ni datos de mercado) y no llama a Claude: el precio sale de Finnhub
``quote``, la misma clave que ya usan las noticias (M-72).

Está aparte a propósito de todo lo que mide el sistema. El libro sombra, su
gemelo, la reconciliación y la pregunta de marzo de 2027 (M-10) dependen de que
la población vigilada sea el universo de 16 de ``symbols_config.yaml``. Por eso
este módulo no importa nada del panorama ni de la estrategia, y ninguno de
ellos lo importa a él: lo fija ``tests/test_seguimiento.py``.

Una regla del proyecto se aplica aquí dos veces: "no pude preguntar" no es "no
hay nada". Sin dato de Finnhub se dice "sin dato", nunca un precio viejo como
nuevo; sin tipo de cambio USD/MXN se muestra el precio en USD y se dice que
falta, nunca se cae en silencio a USD ni se inventa el tipo. El tipo de cambio
sale de Frankfurter (tasas de referencia del BCE, sin clave), y el mensaje dice
de qué fecha es: el BCE publica una vez por día hábil.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
import time as modulo_tiempo
from collections import deque
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Deque, Dict, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

# Tope de símbolos. El bucle del bot es de UN SOLO HILO: con 10 símbolos y el
# tiempo de espera de abajo, el peor caso (Finnhub colgado) son ~55 s en que la
# tarea de seguridad no corre. Más símbolos alargarían ese hueco.
MAXIMO_SIMBOLOS = 10
# Segundos de espera por petición a Finnhub.
TIEMPO_DE_ESPERA_S = 5.0
# Límite gratis de Finnhub: 60 por minuto. Se deja margen para las noticias,
# que usan la misma clave.
PETICIONES_POR_MINUTO = 50
# Cada cuánto se revisan los umbrales (las alertas van "en el momento") y cada
# cuánto se manda el mensaje con todos los símbolos.
REVISION_MINUTOS = 5
MENSAJE_MINUTOS = 30
# Una cotización con más de esta edad, en sesión, se marca como vieja: Finnhub
# devuelve el último precio que tenga, aunque sea de hace horas.
EDAD_MAXIMA_MINUTOS = 20
# USD/MXN: Finnhub gratis responde 403 (``OANDA:USD_MXN`` y ``forex/rates``,
# comprobado el 25/11 y el 02/12/2026). Frankfurter publica las tasas de
# referencia del BCE sin clave; respondió el 02/12/2026 (19,6104).
URL_USD_MXN = "https://api.frankfurter.app/latest?from=USD&to=MXN"
# El BCE publica una vez por día hábil: se pide una vez por día de mercado y,
# si falla, se reintenta como mucho cada 30 min para no colgar el hilo del bot.
REINTENTO_TC_MINUTOS = 30
# Una tasa del BCE más vieja que esto (fin de semana largo + festivo) ya no se
# usa: se dice que falta en vez de presentar un tipo viejo.
EDAD_MAXIMA_TC_DIAS = 4
# Cadencia del mensaje por símbolo (``cada N``), en minutos. El piso es la
# revisión de 5 min; el techo, una sesión completa.
CADENCIA_MINIMA = REVISION_MINUTOS
CADENCIA_MAXIMA = 390

# Motivo con que ``cotizar`` marca un símbolo que Finnhub no conoce (responde
# con ceros, no con error). ``/seguir`` lo distingue de "no pude preguntar".
MOTIVO_SIMBOLO_DESCONOCIDO = "Finnhub no tiene precio para este símbolo"

# ---------------------------------------------------------- ETF apalancados
# Gemelo sin apalancar y factor diario. Solo índices que el gemelo replica de
# verdad (SOXL y SOXX siguen el mismo índice ICE de semiconductores). Otro par
# se declara a mano con ``gemelo=X factor=N``. La composición de los ETF es de
# pago en Finnhub (403): los componentes con reporte se declaran con ``comp=``.
ETF_APALANCADOS: Dict[str, tuple[str, float]] = {
    "SOXL": ("SOXX", 3.0),
    "TQQQ": ("QQQ", 3.0),
    "TECL": ("XLK", 3.0),
    "UPRO": ("SPY", 3.0),
    "SPXL": ("SPY", 3.0),
    "TNA": ("IWM", 3.0),
    "LABU": ("XBI", 3.0),
}
# Desfase del día entre el ETF y factor × gemelo que merece aviso (una vez al
# día). Un 3× bien replicado se separa décimas; 1,5 pts ya es otra cosa.
DESFASE_AVISO_PTS = 1.5
# Escalones de arrastre acumulado (pts por debajo de factor × gemelo desde el
# alta). Un aviso por escalón, sin rearme.
ESCALONES_ARRASTRE = (5, 10, 15)
# Escenarios del día siguiente: movimiento del sector, en %.
ESCENARIOS_SECTOR = (3.0, -3.0, 5.0, -5.0, -10.0)
# A cuánto de un extremo de 52 semanas se dice "cerca" (y se avisa al entrar).
CERCA_EXTREMO_PCT = 3.0
# Un extremo de 52 semanas más lejos de su cierre del día que esto es un precio
# imposible (SOXL 25/11/2026: cierre 32,02, mínimo 24,605, −23%).
RANGO_DIA_DUDOSO = 0.20
# Un extremo a más de 5× (o menos de 1/5) del precio de hoy huele a split no
# ajustado (SOXL: máximo 302 el 22/06 contra ~32): dudoso hasta comprobarlo.
RAZON_SPLIT_DUDOSO = 5.0
# Extremos que se vieron erróneos con los propios datos de Finnhub, antes de
# que el bot guardara rangos diarios: (símbolo, fecha ISO).
EXTREMOS_DUDOSOS_CONOCIDOS = {("SOXL", "2026-11-25")}
# Rangos diarios guardados por símbolo (para juzgar extremos): ~1 año.
DIAS_GUARDADOS = 260
# Días antes de un reporte de un componente en que se avisa.
AVISO_REPORTE_DIAS = 3

_PATRON_SIMBOLO = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
MONEDAS = ("USD", "MXN")


@dataclass(frozen=True)
class Cotizacion:
    """Lo que Finnhub ``quote`` dice de un símbolo.

    Attributes:
        precio: Último precio, en USD.
        cambio_pct: Cambio del día en %, contra el cierre previo.
        maximo: Máximo del día.
        minimo: Mínimo del día.
        cierre_previo: Cierre de la sesión anterior.
        momento: Hora de la cotización, en UTC.
    """

    precio: float
    cambio_pct: Optional[float]
    maximo: float
    minimo: float
    cierre_previo: float
    momento: datetime


@dataclass
class SimboloSeguido:
    """Un símbolo de la lista, con su referencia y umbrales opcionales.

    Attributes:
        simbolo: Ticker en mayúsculas.
        referencia: Precio de referencia (por ejemplo, el de compra).
        moneda: Moneda de la referencia: ``"USD"`` o ``"MXN"``.
        baja_pct: Umbral de baja en %, negativo (``-8`` = 8% debajo).
        sube_pct: Umbral de subida en %, positivo.
        zona_alerta: Lado de los umbrales en la última lectura con dato.
        solo_alertas: Sin mensaje periódico; solo alertas y el cierre.
        cada_min: Minutos entre mensajes periódicos; ``None`` = ``MENSAJE_MINUTOS``.
        gemelo: ETF sin apalancar que replica el mismo índice (ETF apalancado).
        factor: Apalancamiento diario (3 para SOXL).
        cantidad: Títulos, para los escenarios en dinero.
        componentes: Tickers cuyos reportes se vigilan (declarados a mano).
        precio_alta: Precio del ETF al darlo de alta (base del arrastre).
        gemelo_alta: Precio del gemelo al darlo de alta.
        alta_en: Fecha (ISO, NY) del alta.
        escalon_arrastre: Escalón de arrastre ya avisado (0 = ninguno).
        desfase_avisado: Fecha (ISO) del último aviso de desfase.
        sesiones: Cierres de día hábil vistos desde el alta.
        ultima_sesion: Fecha (ISO) del último cierre contado.
        max_alta: Máximo visto desde el alta (lecturas cada 5 min).
        min_alta: Mínimo visto desde el alta.
        reportes_avisados: Claves ``COMP:fecha:tipo`` ya avisadas.
        zona_extremo: ``"max"``, ``"min"`` o ``"medio"`` frente a las 52 semanas.
        dias: ``{fecha ISO: [máx, mín, último]}`` vistos, para juzgar extremos.
    """

    simbolo: str
    referencia: Optional[float] = None
    moneda: str = "USD"
    baja_pct: Optional[float] = None
    sube_pct: Optional[float] = None
    zona_alerta: Optional[str] = None
    solo_alertas: bool = False
    cada_min: Optional[int] = None
    gemelo: Optional[str] = None
    factor: Optional[float] = None
    cantidad: Optional[float] = None
    componentes: List[str] = field(default_factory=list)
    precio_alta: Optional[float] = None
    gemelo_alta: Optional[float] = None
    alta_en: Optional[str] = None
    escalon_arrastre: int = 0
    desfase_avisado: Optional[str] = None
    sesiones: int = 0
    ultima_sesion: Optional[str] = None
    max_alta: Optional[float] = None
    min_alta: Optional[float] = None
    reportes_avisados: List[str] = field(default_factory=list)
    zona_extremo: Optional[str] = None
    dias: Dict[str, List[float]] = field(default_factory=dict)

    def a_dict(self) -> Dict[str, Any]:
        """Serializa para ``trading_state.json`` (sin el símbolo, que es la clave)."""
        datos = asdict(self)
        datos.pop("simbolo")
        return datos

    def cadencia(self) -> int:
        """Minutos entre mensajes periódicos de este símbolo."""
        return self.cada_min or MENSAJE_MINUTOS

    @classmethod
    def desde_dict(cls, simbolo: str, datos: Dict[str, Any]) -> "SimboloSeguido":
        """Reconstruye desde ``trading_state.json``.

        Args:
            simbolo: Ticker.
            datos: Lo guardado por ``a_dict``.

        Returns:
            El símbolo seguido.
        """
        # Solo los campos conocidos: un estado escrito por otra versión no
        # rompe la lectura (lo de M-72 no traía ``solo_alertas`` ni ``cada_min``).
        conocidos = {f.name for f in fields(cls)} - {"simbolo"}
        valores = {k: v for k, v in datos.items() if k in conocidos and v is not None}
        return cls(simbolo=simbolo, **valores)

    def tiene_umbrales(self) -> bool:
        """Indica si hay algún umbral de alerta."""
        return self.baja_pct is not None or self.sube_pct is not None

    def es_apalancado(self) -> bool:
        """Indica si se sigue como ETF apalancado (con gemelo y factor)."""
        return bool(self.gemelo) and bool(self.factor)


# Lo que se arrastra de un alta anterior del mismo símbolo al cambiar la
# referencia o los umbrales: la base del arrastre y lo ya visto o avisado.
CAMPOS_DE_SEGUIMIENTO = (
    "precio_alta", "gemelo_alta", "alta_en", "escalon_arrastre", "desfase_avisado",
    "sesiones", "ultima_sesion", "max_alta", "min_alta", "reportes_avisados",
    "zona_extremo", "dias",
)


def parsear_seguir(argumentos: List[str]) -> SimboloSeguido:
    """Interpreta ``/seguir SIMBOLO [referencia] [MXN] [-baja +sube] [solo-alertas] [cada N]``.

    Args:
        argumentos: Palabras tras el comando, en cualquier orden después del
            símbolo. Un número sin signo es la referencia; ``-N`` el umbral de
            baja; ``+N`` el de subida; ``MXN`` o ``USD`` la moneda;
            ``solo-alertas`` quita el mensaje periódico; ``cada N`` lo manda
            cada N minutos.

    Returns:
        El símbolo seguido, sin zona de alerta.

    Raises:
        ValueError: Con un mensaje para el usuario si algo no se entiende.
    """
    if not argumentos:
        raise ValueError("Falta el símbolo.")
    simbolo = argumentos[0].upper()
    if not _PATRON_SIMBOLO.match(simbolo):
        raise ValueError(f"`{argumentos[0]}` no parece un símbolo.")

    seguido = SimboloSeguido(simbolo=simbolo)
    palabras = list(argumentos[1:])
    while palabras:
        palabra = palabras.pop(0)
        texto = palabra.strip().replace(",", ".")
        if texto.upper() in MONEDAS:
            seguido.moneda = texto.upper()
            continue
        if texto.lower() in ("solo-alertas", "soloalertas", "solo_alertas"):
            seguido.solo_alertas = True
            continue
        clave, _, valor = palabra.strip().partition("=")
        if valor and clave.lower() in ("gemelo", "factor", "comp"):
            if clave.lower() == "gemelo":
                if not _PATRON_SIMBOLO.match(valor.upper()):
                    raise ValueError(f"`{valor}` no parece un símbolo.")
                seguido.gemelo = valor.upper()
            elif clave.lower() == "factor":
                try:
                    seguido.factor = float(valor)
                except ValueError:
                    raise ValueError(f"No entiendo `{palabra}`.") from None
                if not 1 < abs(seguido.factor) <= 5:
                    raise ValueError("`factor` va de 1 a 5 (3 para un 3×).")
            else:
                comps = sorted({c for c in valor.upper().split(",") if c})
                if not comps or not all(_PATRON_SIMBOLO.match(c) for c in comps):
                    raise ValueError("`comp=` lleva tickers separados por coma: `comp=NVDA,AVGO`.")
                seguido.componentes = comps
            continue
        if texto.lower().startswith("x") and texto[1:].replace(".", "", 1).isdigit():
            seguido.cantidad = float(texto[1:])
            if seguido.cantidad <= 0:
                raise ValueError("La cantidad (`x2`) tiene que ser mayor que cero.")
            continue
        if texto.lower() == "cada":
            if not palabras or not palabras[0].isdigit():
                raise ValueError("`cada` lleva los minutos: `cada 60`.")
            minutos = int(palabras.pop(0))
            if not CADENCIA_MINIMA <= minutos <= CADENCIA_MAXIMA:
                raise ValueError(
                    f"`cada` va de {CADENCIA_MINIMA} a {CADENCIA_MAXIMA} minutos."
                )
            seguido.cada_min = minutos
            continue
        try:
            numero = float(texto.rstrip("%"))
        except ValueError:
            raise ValueError(f"No entiendo `{palabra}`.") from None
        if texto.startswith("-"):
            if numero >= 0:
                raise ValueError("El umbral de baja tiene que ser menor que cero.")
            seguido.baja_pct = numero
        elif texto.startswith("+"):
            if numero <= 0:
                raise ValueError("El umbral de subida tiene que ser mayor que cero.")
            seguido.sube_pct = numero
        else:
            if numero <= 0:
                raise ValueError("La referencia tiene que ser un precio mayor que cero.")
            seguido.referencia = numero

    if seguido.tiene_umbrales() and seguido.referencia is None:
        raise ValueError("Los umbrales se miden contra la referencia: pon también el precio.")
    if seguido.moneda == "MXN" and seguido.referencia is None:
        raise ValueError("`MXN` es la moneda de la referencia: pon también el precio.")
    if seguido.solo_alertas and seguido.cada_min is not None:
        raise ValueError("`solo-alertas` no manda mensaje periódico: sobra `cada`.")
    if seguido.solo_alertas and not seguido.tiene_umbrales():
        raise ValueError("`solo-alertas` sin umbrales no avisaría nunca: pon `-baja` o `+sube`.")
    if (seguido.gemelo is None) != (seguido.factor is None):
        if seguido.gemelo is None and seguido.simbolo in ETF_APALANCADOS:
            seguido.gemelo = ETF_APALANCADOS[seguido.simbolo][0]
        else:
            raise ValueError("`gemelo=` y `factor=` van juntos: `gemelo=SOXX factor=3`.")
    if seguido.gemelo is None and seguido.simbolo in ETF_APALANCADOS:
        seguido.gemelo, seguido.factor = ETF_APALANCADOS[seguido.simbolo]
    if seguido.gemelo == seguido.simbolo:
        raise ValueError("El gemelo no puede ser el mismo símbolo.")
    return seguido


@dataclass(frozen=True)
class TipoDeCambio:
    """Pesos por dólar según el BCE.

    Attributes:
        valor: MXN por USD.
        fecha: Día de la tasa de referencia del BCE.
    """

    valor: float
    fecha: date


def _pedir_json(url: str) -> Dict[str, Any]:
    """GET con tiempo de espera; ``json`` de la respuesta.

    Args:
        url: Dirección a pedir.

    Returns:
        El JSON decodificado.
    """
    pedido = urllib.request.Request(url, headers={"User-Agent": "trading-bot-seguimiento/1.0"})
    with urllib.request.urlopen(pedido, timeout=TIEMPO_DE_ESPERA_S) as respuesta:
        return json.loads(respuesta.read().decode("utf-8"))


class FuenteTipoDeCambio:
    """USD/MXN de Frankfurter (BCE), cacheado por día.

    Sin dato se devuelve ``None`` y quien llama dice que falta: nunca un valor
    inventado. Una tasa en caché de un día anterior se usa con SU fecha (el
    mensaje la muestra) mientras no pase de ``EDAD_MAXIMA_TC_DIAS``.
    """

    def __init__(self, pedir: Callable[[str], Dict[str, Any]] = _pedir_json) -> None:
        """Inicializa la fuente.

        Args:
            pedir: Función que hace el GET y devuelve el JSON (inyectable).
        """
        self._pedir = pedir
        self._cache: Optional[TipoDeCambio] = None
        self._dia_pedido: Optional[date] = None
        self._ultimo_intento: Optional[datetime] = None
        self.ultimo_motivo = ""

    def obtener(self, ahora: datetime) -> Optional[TipoDeCambio]:
        """Tipo de cambio vigente, o ``None`` si no hay uno usable.

        Args:
            ahora: Instante (con zona); su fecha decide si se vuelve a pedir.

        Returns:
            El tipo de cambio, o ``None``.
        """
        hoy = ahora.date()
        intento_reciente = self._ultimo_intento is not None and (
            ahora - self._ultimo_intento
        ) < timedelta(minutes=REINTENTO_TC_MINUTOS)
        if self._dia_pedido != hoy and not intento_reciente:
            self._ultimo_intento = ahora
            nuevo = self._pedir_y_validar()
            if nuevo is not None:
                self._cache = nuevo
                self._dia_pedido = hoy
        if self._cache is None:
            return None
        if (hoy - self._cache.fecha).days > EDAD_MAXIMA_TC_DIAS:
            self.ultimo_motivo = f"la última tasa del BCE es del {self._cache.fecha:%d/%m}"
            return None
        return self._cache

    def _pedir_y_validar(self) -> Optional[TipoDeCambio]:
        """Pide a Frankfurter y valida la respuesta."""
        try:
            datos = self._pedir(URL_USD_MXN)
            valor = float(datos["rates"]["MXN"])
            fecha = date.fromisoformat(str(datos["date"]))
        except Exception as error:  # red, JSON roto, campo ausente: sin dato
            self.ultimo_motivo = f"Frankfurter falló ({type(error).__name__})"
            logger.warning("Frankfurter USD/MXN falló: %s", str(error)[:200])
            return None
        if valor <= 0:
            self.ultimo_motivo = "Frankfurter dio un USD/MXN no positivo"
            return None
        self.ultimo_motivo = ""
        return TipoDeCambio(valor=valor, fecha=fecha)


class LimitadorDeRitmo:
    """Ventana deslizante de peticiones por minuto.

    No espera: si no hay cupo, la petición no se hace y el símbolo sale "sin
    dato". Dormir bloquearía el único hilo del bot.
    """

    def __init__(
        self,
        maximo_por_minuto: int = PETICIONES_POR_MINUTO,
        reloj: Callable[[], float] = modulo_tiempo.monotonic,
    ) -> None:
        """Inicializa el limitador.

        Args:
            maximo_por_minuto: Peticiones permitidas en 60 s.
            reloj: Fuente de tiempo en segundos (inyectable en pruebas).
        """
        self.maximo = maximo_por_minuto
        self._reloj = reloj
        self._marcas: Deque[float] = deque()

    def permitir(self) -> bool:
        """Consume un cupo si lo hay.

        Returns:
            ``True`` si la petición puede hacerse.
        """
        ahora = self._reloj()
        while self._marcas and ahora - self._marcas[0] >= 60:
            self._marcas.popleft()
        if len(self._marcas) >= self.maximo:
            return False
        self._marcas.append(ahora)
        return True


class FuenteFinnhub:
    """Cotizaciones y tipo de cambio desde Finnhub. Nunca toca IB.

    Attributes:
        cliente: Cliente de ``finnhub`` (o un doble en pruebas); ``None`` sin
            clave, y entonces todo sale "sin dato".
    """

    def __init__(
        self,
        api_key: str,
        cliente: Optional[Any] = None,
        limitador: Optional[LimitadorDeRitmo] = None,
        tipo_de_cambio: Optional[FuenteTipoDeCambio] = None,
    ) -> None:
        """Inicializa la fuente.

        Args:
            api_key: Clave de Finnhub, leída del entorno por quien llama.
            cliente: Cliente ya construido (pruebas).
            limitador: Control de ritmo; uno propio si no se da.
            tipo_de_cambio: Fuente de USD/MXN; Frankfurter si no se da.
        """
        self.limitador = limitador or LimitadorDeRitmo()
        self.fuente_tc = tipo_de_cambio or FuenteTipoDeCambio()
        # Métricas de 52 semanas y calendario de reportes: una vez por día.
        self._cache_diaria: Dict[str, tuple[date, Any]] = {}
        self.ultimo_motivo: Dict[str, str] = {}
        if cliente is not None:
            self.cliente = cliente
        elif api_key:
            try:
                import finnhub

                self.cliente = finnhub.Client(api_key=api_key)
                self.cliente.DEFAULT_TIMEOUT = TIEMPO_DE_ESPERA_S
            except ImportError:
                logger.error("Falta el paquete finnhub: el seguimiento saldrá sin dato.")
                self.cliente = None
        else:
            logger.warning("Sin FINNHUB_API_KEY: el seguimiento saldrá sin dato.")
            self.cliente = None

    def _quote(self, simbolo: str) -> Optional[Dict[str, Any]]:
        """Pide ``quote`` y registra el motivo si no hay respuesta útil."""
        self.ultimo_motivo.pop(simbolo, None)
        if self.cliente is None:
            self.ultimo_motivo[simbolo] = "sin clave de Finnhub"
            return None
        if not self.limitador.permitir():
            self.ultimo_motivo[simbolo] = "límite de peticiones de Finnhub"
            return None
        try:
            respuesta = self.cliente.quote(simbolo)
        except Exception as error:  # red, 403, 429, JSON roto: todo es "sin dato"
            texto = str(error)
            self.ultimo_motivo[simbolo] = (
                "Finnhub gratis no lo da" if "403" in texto else f"Finnhub falló ({type(error).__name__})"
            )
            logger.warning("Finnhub quote %s falló: %s", simbolo, texto[:200])
            return None
        if not isinstance(respuesta, dict):
            self.ultimo_motivo[simbolo] = "respuesta ilegible de Finnhub"
            return None
        return respuesta

    def cotizar(self, simbolo: str) -> Optional[Cotizacion]:
        """Cotización de un símbolo, o ``None`` si no hay dato.

        Finnhub responde a un símbolo que no conoce con ceros, no con error:
        un precio o una hora en cero es "sin dato", no un precio de cero.

        Args:
            simbolo: Ticker.

        Returns:
            La cotización, o ``None``.
        """
        respuesta = self._quote(simbolo)
        if respuesta is None:
            return None
        try:
            precio = float(respuesta.get("c") or 0)
            marca = int(respuesta.get("t") or 0)
            if precio <= 0 or marca <= 0:
                self.ultimo_motivo[simbolo] = MOTIVO_SIMBOLO_DESCONOCIDO
                return None
            cambio = respuesta.get("dp")
            return Cotizacion(
                precio=precio,
                cambio_pct=float(cambio) if cambio is not None else None,
                maximo=float(respuesta.get("h") or 0),
                minimo=float(respuesta.get("l") or 0),
                cierre_previo=float(respuesta.get("pc") or 0),
                momento=datetime.fromtimestamp(marca, tz=timezone.utc),
            )
        except (TypeError, ValueError):
            self.ultimo_motivo[simbolo] = "respuesta ilegible de Finnhub"
            return None

    def _diario(self, clave: str, hoy: date, pedir: Callable[[], Any]) -> Optional[Any]:
        """Pide una vez por día; un fallo no se cachea y se reintenta después.

        Args:
            clave: Clave de la caché.
            hoy: Día de mercado.
            pedir: Llamada al cliente.

        Returns:
            La respuesta, o ``None`` si no se pudo preguntar.
        """
        guardado = self._cache_diaria.get(clave)
        if guardado is not None and guardado[0] == hoy:
            return guardado[1]
        if self.cliente is None or not self.limitador.permitir():
            return None
        try:
            valor = pedir()
        except Exception as error:  # 403, red, JSON roto: sin dato, sin caché
            logger.warning("Finnhub %s falló: %s", clave, str(error)[:200])
            return None
        self._cache_diaria[clave] = (hoy, valor)
        return valor

    def metricas(self, simbolo: str, hoy: date) -> Optional[Dict[str, Any]]:
        """``stock/metric`` (52 semanas con fechas), una vez por día.

        Args:
            simbolo: Ticker.
            hoy: Día de mercado.

        Returns:
            El diccionario ``metric``, o ``None``.
        """
        respuesta = self._diario(
            f"metric:{simbolo}", hoy, lambda: self.cliente.company_basic_financials(simbolo, "all")
        )
        metric = respuesta.get("metric") if isinstance(respuesta, dict) else None
        return metric if isinstance(metric, dict) else None

    def reportes(self, simbolo: str, hoy: date) -> Optional[List[Dict[str, Any]]]:
        """Reportes de ``simbolo`` en los próximos 7 días, una vez por día.

        Args:
            simbolo: Ticker del componente.
            hoy: Día de mercado.

        Returns:
            Las entradas de ``earningsCalendar`` (quizá vacía), o ``None`` si no
            se pudo preguntar: "no pude preguntar" no es "no hay reporte".
        """
        respuesta = self._diario(
            f"reportes:{simbolo}",
            hoy,
            lambda: self.cliente.earnings_calendar(
                _from=hoy.isoformat(),
                to=(hoy + timedelta(days=7)).isoformat(),
                symbol=simbolo,
                international=False,
            ),
        )
        if not isinstance(respuesta, dict):
            return None
        entradas = respuesta.get("earningsCalendar") or []
        return [e for e in entradas if isinstance(e, dict)]

    def tipo_de_cambio_usd_mxn(self, ahora: datetime) -> Optional[TipoDeCambio]:
        """Pesos por dólar del BCE, o ``None`` si no hay uno usable.

        Args:
            ahora: Instante de la pasada.

        Returns:
            El tipo de cambio con su fecha, o ``None``.
        """
        return self.fuente_tc.obtener(ahora)


@dataclass
class Lectura:
    """Un símbolo seguido leído en un instante.

    Attributes:
        seguido: El símbolo y su referencia.
        cotizacion: ``None`` si no hubo dato.
        motivo_sin_dato: Por qué no hubo dato.
        vieja: La cotización es más vieja que ``EDAD_MAXIMA_MINUTOS``.
        tipo_de_cambio: Pesos por dólar, si se necesitaba y hubo.
        fecha_tc: Día de la tasa del BCE usada.
        precio_en_moneda: Precio en la moneda de la referencia.
        pct_vs_referencia: Cambio contra la referencia, en %.
        motivo_sin_pct: Por qué no se pudo calcular ese %.
    """

    seguido: SimboloSeguido
    cotizacion: Optional[Cotizacion]
    motivo_sin_dato: str = ""
    vieja: bool = False
    tipo_de_cambio: Optional[float] = None
    fecha_tc: Optional[date] = None
    precio_en_moneda: Optional[float] = None
    pct_vs_referencia: Optional[float] = None
    motivo_sin_pct: str = ""
    gemelo_cot: Optional[Cotizacion] = None
    desfase_pts: Optional[float] = None
    arrastre_pts: Optional[float] = None
    maximo_52: Optional["Extremo"] = None
    minimo_52: Optional["Extremo"] = None
    reportes: Optional[List[tuple[str, date, str]]] = None

    def zona(self) -> Optional[str]:
        """Lado de los umbrales: ``"bajo"``, ``"dentro"``, ``"sobre"`` o ``None``.

        ``None`` es "no se sabe" (sin dato o sin tipo de cambio), y no se
        confunde con "dentro": no mueve la zona guardada.
        """
        if self.pct_vs_referencia is None or not self.seguido.tiene_umbrales():
            return None
        pct = self.pct_vs_referencia
        if self.seguido.baja_pct is not None and pct <= self.seguido.baja_pct:
            return "bajo"
        if self.seguido.sube_pct is not None and pct >= self.seguido.sube_pct:
            return "sobre"
        return "dentro"


def leer(
    seguido: SimboloSeguido,
    cotizacion: Optional[Cotizacion],
    tipo_de_cambio: Optional[TipoDeCambio],
    ahora: datetime,
    motivo_sin_dato: str = "",
) -> Lectura:
    """Combina la cotización con la referencia del usuario.

    Args:
        seguido: Símbolo y referencia.
        cotizacion: Lo que dio Finnhub, o ``None``.
        tipo_de_cambio: Pesos por dólar con su fecha, o ``None``.
        ahora: Instante de la lectura (con zona).
        motivo_sin_dato: Por qué no hay cotización.

    Returns:
        La lectura.
    """
    lectura = Lectura(seguido=seguido, cotizacion=cotizacion, motivo_sin_dato=motivo_sin_dato)
    if cotizacion is None:
        lectura.motivo_sin_pct = "sin dato"
        return lectura

    edad_min = (ahora.astimezone(timezone.utc) - cotizacion.momento).total_seconds() / 60
    lectura.vieja = edad_min > EDAD_MAXIMA_MINUTOS

    if seguido.moneda == "MXN":
        if tipo_de_cambio is None:
            lectura.motivo_sin_pct = "falta el tipo de cambio USD/MXN"
        else:
            lectura.tipo_de_cambio = tipo_de_cambio.valor
            lectura.fecha_tc = tipo_de_cambio.fecha
            lectura.precio_en_moneda = cotizacion.precio * tipo_de_cambio.valor
    else:
        lectura.precio_en_moneda = cotizacion.precio

    if seguido.referencia is not None and lectura.precio_en_moneda is not None:
        lectura.pct_vs_referencia = (lectura.precio_en_moneda / seguido.referencia - 1) * 100
    return lectura


@dataclass(frozen=True)
class Extremo:
    """Un extremo de 52 semanas de Finnhub, con lo que se sabe de él.

    Attributes:
        valor: Precio del extremo.
        fecha: Día (ISO) del extremo.
        estado: ``"ok"``, ``"sin verificar"`` o ``"dudoso (...)"``.
    """

    valor: float
    fecha: str
    estado: str

    def usable(self) -> bool:
        """Un extremo dudoso no dispara avisos ni entra en la posición del rango."""
        return not self.estado.startswith("dudoso")


def juzgar_extremo(
    simbolo: str,
    valor: float,
    fecha: str,
    precio: float,
    dias: Dict[str, List[float]],
    es_maximo: bool,
) -> str:
    """Decide si un extremo de 52 semanas es creíble.

    Finnhub dio para SOXL un mínimo de 24,605 el 25/11/2026, el mismo día en
    que su ``quote`` cerró en 32,02: −23% dentro del día, casi seguro un precio
    erróneo. Y un máximo de 302 con el precio en ~32 huele a split no ajustado.

    Args:
        simbolo: Ticker.
        valor: Precio del extremo.
        fecha: Día (ISO) del extremo.
        precio: Precio de ahora.
        dias: Rangos diarios guardados ``{fecha: [máx, mín, último]}``.
        es_maximo: ``True`` para el máximo, ``False`` para el mínimo.

    Returns:
        ``"ok"``, ``"sin verificar"`` (no se guardó ese día) o ``"dudoso (...)"``.
    """
    if (simbolo, fecha) in EXTREMOS_DUDOSOS_CONOCIDOS:
        return "dudoso (precio erróneo de Finnhub ese día)"
    if valor <= 0 or precio <= 0:
        return "dudoso (valor no positivo)"
    razon = valor / precio if es_maximo else precio / valor
    if razon > RAZON_SPLIT_DUDOSO:
        return "dudoso (¿split no ajustado?)"
    dia = dias.get(fecha)
    if not dia or len(dia) < 3 or dia[2] <= 0:
        return "sin verificar"
    cierre = dia[2]
    distancia = (valor - cierre) / cierre if es_maximo else (cierre - valor) / cierre
    if distancia > RANGO_DIA_DUDOSO:
        return "dudoso (rango imposible ese día)"
    return "ok"


def _extremos(
    seguido: SimboloSeguido, metric: Dict[str, Any], precio: float
) -> tuple[Optional[Extremo], Optional[Extremo]]:
    """Máximo y mínimo de 52 semanas, juzgados."""
    resultado: List[Optional[Extremo]] = []
    for clave, es_maximo in (("52WeekHigh", True), ("52WeekLow", False)):
        try:
            valor = float(metric.get(clave) or 0)
        except (TypeError, ValueError):
            valor = 0.0
        fecha = str(metric.get(f"{clave}Date") or "")[:10]
        if valor <= 0 or not fecha:
            resultado.append(None)
            continue
        estado = juzgar_extremo(seguido.simbolo, valor, fecha, precio, seguido.dias, es_maximo)
        resultado.append(Extremo(valor, fecha, estado))
    return resultado[0], resultado[1]


def cruce_nuevo(lectura: Lectura) -> Optional[str]:
    """Zona a la que cruzó el símbolo, si es un cruce que hay que avisar.

    Una sola alerta por cruce: se avisa al ENTRAR en ``bajo`` o ``sobre``
    desde otra zona (o desde ninguna conocida). Quedarse fuera no repite;
    volver a ``dentro`` rearma la alerta sin avisar.

    Args:
        lectura: Lectura recién hecha.

    Returns:
        ``"bajo"`` o ``"sobre"`` si hay que avisar; ``None`` si no.
    """
    zona = lectura.zona()
    if zona in ("bajo", "sobre") and zona != lectura.seguido.zona_alerta:
        return zona
    return None


def _num(valor: float) -> str:
    """Formatea un precio con dos decimales."""
    return f"{valor:,.2f}"


def _pct(valor: float) -> str:
    """Formatea un porcentaje con signo."""
    return f"{valor:+.2f}%"


def _hora(momento: datetime, zona: ZoneInfo) -> str:
    """Hora HH:MM en la zona dada."""
    return momento.astimezone(zona).strftime("%H:%M")


def formatear_lectura(lectura: Lectura, zona_mercado: ZoneInfo) -> str:
    """Bloque de texto de un símbolo.

    Args:
        lectura: La lectura.
        zona_mercado: Zona de Nueva York, para la hora de la cotización.

    Returns:
        Texto Markdown de Telegram.
    """
    s = lectura.seguido
    c = lectura.cotizacion
    if c is None:
        motivo = f" ({lectura.motivo_sin_dato})" if lectura.motivo_sin_dato else ""
        return f"*{s.simbolo}* — sin dato{motivo}"

    cambio = f" ({_pct(c.cambio_pct)} hoy)" if c.cambio_pct is not None else ""
    lineas = [
        f"*{s.simbolo}* {_num(c.precio)} USD{cambio}",
        f"   máx {_num(c.maximo)} · mín {_num(c.minimo)}",
    ]
    if lectura.vieja:
        lineas.append(f"   ⚠️ dato de las {_hora(c.momento, zona_mercado)} NY, no es de ahora")

    if s.moneda == "MXN":
        if lectura.tipo_de_cambio is None:
            lineas.append(
                "   en pesos: *falta el tipo de cambio USD/MXN* (sin tasa del BCE); "
                "el precio de arriba es en USD"
            )
        else:
            fecha = f" BCE del {lectura.fecha_tc:%d/%m}" if lectura.fecha_tc else ""
            lineas.append(
                f"   ≈ {_num(lectura.precio_en_moneda or 0)} MXN "
                f"(USD/MXN {lectura.tipo_de_cambio:.4f}{fecha})"
            )

    if s.referencia is not None:
        ref = f"{_num(s.referencia)} {s.moneda}"
        if lectura.pct_vs_referencia is None:
            lineas.append(f"   vs ref {ref}: no calculable, {lectura.motivo_sin_pct}")
        else:
            nota = " _(incluye el movimiento del tipo de cambio)_" if s.moneda == "MXN" else ""
            lineas.append(f"   vs ref {ref}: {_pct(lectura.pct_vs_referencia)}{nota}")
        if s.tiene_umbrales():
            partes = [
                _pct(u).replace(".00", "") for u in (s.baja_pct, s.sube_pct) if u is not None
            ]
            lineas.append(f"   alertas: {' / '.join(partes)}")
    if s.es_apalancado():
        lineas.append(_linea_gemelo(lectura))
    return "\n".join(lineas)


def _linea_gemelo(lectura: Lectura) -> str:
    """Una línea: el sector sin apalancar, lo que daría el factor y lo real."""
    s = lectura.seguido
    g = lectura.gemelo_cot
    if g is None or g.cambio_pct is None:
        return f"   sector ({s.gemelo}): sin dato"
    esperado = (s.factor or 0) * g.cambio_pct
    linea = f"   sector ({s.gemelo}) {_pct(g.cambio_pct)} ⇒ {s.factor:g}× {_pct(esperado)}"
    if lectura.desfase_pts is not None:
        marca = "✓" if abs(lectura.desfase_pts) <= DESFASE_AVISO_PTS else "⚠️"
        linea += f" · real {_pct(lectura.cotizacion.cambio_pct or 0)} ({lectura.desfase_pts:+.2f} pts {marca})"
    return linea


def _fecha_corta(iso: Optional[str]) -> str:
    """``AAAA-MM-DD`` → ``DD/MM``."""
    return f"{iso[8:10]}/{iso[5:7]}" if iso and len(iso) >= 10 else "?"


def formatear_detalle(lectura: Lectura) -> str:
    """Líneas del cierre: arrastre, escenarios, sesiones, rango y reportes.

    Args:
        lectura: La lectura.

    Returns:
        Texto (vacío si no hay nada que añadir).
    """
    s = lectura.seguido
    c = lectura.cotizacion
    lineas: List[str] = []
    if s.alta_en:
        lineas.append(f"   sesiones desde el alta ({_fecha_corta(s.alta_en)}): {s.sesiones}")
    if s.max_alta is not None and s.min_alta is not None:
        lineas.append(f"   desde el alta: máx {_num(s.max_alta)} · mín {_num(s.min_alta)}")
    if not s.es_apalancado() or c is None:
        return "\n".join(lineas)

    if lectura.arrastre_pts is not None:
        lineas.append(
            f"   arrastre del {s.factor:g}× desde el alta: {lectura.arrastre_pts:+.2f} pts "
            f"_(contra {s.factor:g}× {s.gemelo}; se mide desde el alta, no desde tu compra)_"
        )
    else:
        lineas.append("   arrastre: sin base (falta el precio del alta o del gemelo)")

    lineas.append(f"   escenarios mañana (aprox., el {s.factor:g}× es diario):")
    for mov in ESCENARIOS_SECTOR:
        etf = (s.factor or 0) * mov
        precio = c.precio * (1 + etf / 100)
        texto = f"     sector {mov:+g}% ⇒ {_pct(etf)} ≈ {_num(max(precio, 0))} USD"
        if s.cantidad:
            delta = s.cantidad * c.precio * etf / 100
            texto += f" · x{s.cantidad:g}: {delta:+,.2f} USD"
            if lectura.tipo_de_cambio:
                texto += f" ≈ {delta * lectura.tipo_de_cambio:+,.0f} MXN"
        lineas.append(texto)

    for nombre, ext in (("máx", lectura.maximo_52), ("mín", lectura.minimo_52)):
        if ext is not None:
            lineas.append(
                f"   52 sem {nombre}: {_num(ext.valor)} ({_fecha_corta(ext.fecha)}, {ext.estado})"
            )
    alto, bajo = lectura.maximo_52, lectura.minimo_52
    if alto and bajo and alto.usable() and bajo.usable() and alto.valor > bajo.valor:
        posicion = (c.precio - bajo.valor) / (alto.valor - bajo.valor) * 100
        lineas.append(f"   en el rango de 52 sem: {posicion:.0f}% (0 = mínimo, 100 = máximo)")

    if s.componentes:
        if lectura.reportes is None:
            lineas.append("   reportes de componentes: calendario no disponible")
        elif not lectura.reportes:
            lineas.append(f"   reportes ({', '.join(s.componentes)}): ninguno en 7 días")
        else:
            partes = [f"{comp} {f:%d/%m} {hora}".strip() for comp, f, hora in lectura.reportes]
            lineas.append(f"   reportes: {' · '.join(partes)}")
    return "\n".join(lineas)


def formatear_mensaje(
    titulo: str,
    lecturas: List[Lectura],
    momento: datetime,
    zona_mercado: ZoneInfo,
    detalle: bool = False,
) -> str:
    """Mensaje con todos los símbolos seguidos.

    Args:
        titulo: Encabezado (``"Seguimiento"`` o ``"Cierre del seguimiento"``).
        lecturas: Una por símbolo.
        momento: Instante del mensaje.
        zona_mercado: Zona de Nueva York.
        detalle: Añadir arrastre, escenarios, sesiones, rango y reportes.

    Returns:
        Texto Markdown de Telegram.
    """
    bloques = []
    for lectura in lecturas:
        bloque = formatear_lectura(lectura, zona_mercado)
        extra = formatear_detalle(lectura) if detalle and lectura.cotizacion else ""
        bloques.append(f"{bloque}\n{extra}" if extra else bloque)
    cuerpo = "\n\n".join(bloques)
    return (
        f"👁 *{titulo}* · {_hora(momento, zona_mercado)} NY\n"
        f"_Solo informa; fuera del universo del bot. Precio de Finnhub, no de IB._\n\n"
        f"{cuerpo}"
    )


def formatear_alerta(lectura: Lectura, zona: str, zona_mercado: ZoneInfo) -> str:
    """Aviso de un cruce de umbral.

    Args:
        lectura: Lectura que cruzó.
        zona: ``"bajo"`` o ``"sobre"``.
        zona_mercado: Zona de Nueva York.

    Returns:
        Texto Markdown de Telegram.
    """
    s = lectura.seguido
    umbral = s.baja_pct if zona == "bajo" else s.sube_pct
    verbo = "bajó de" if zona == "bajo" else "subió de"
    nota = "\n_En MXN: incluye el movimiento del tipo de cambio._" if s.moneda == "MXN" else ""
    return (
        f"🔔 *{s.simbolo}* {verbo} {_pct(umbral or 0).replace('.00', '')} contra tu referencia\n\n"
        f"{formatear_lectura(lectura, zona_mercado)}{nota}\n\n"
        f"_Aviso único para este cruce. Solo informa: el bot no opera {s.simbolo}._"
    )


@dataclass
class Evento:
    """Un aviso del bloque de ETF, con lo que se guarda si sale.

    Attributes:
        simbolo: Ticker.
        texto: Mensaje.
        campos: Campos del símbolo a persistir solo si el mensaje salió.
    """

    simbolo: str
    texto: str
    campos: Dict[str, Any]


@dataclass
class ResultadoPasada:
    """Lo que hizo una pasada, para pruebas y log.

    Attributes:
        lecturas: Una por símbolo seguido.
        alertas: Mensajes de alerta generados, con su símbolo y zona.
        eventos: Avisos del bloque de ETF (una vez cada uno).
        actualizaciones: Campos a persistir sin mensaje, por símbolo.
    """

    lecturas: List[Lectura] = field(default_factory=list)
    alertas: List[tuple[str, str, str]] = field(default_factory=list)
    eventos: List[Evento] = field(default_factory=list)
    actualizaciones: Dict[str, Dict[str, Any]] = field(default_factory=dict)


def _aviso(simbolo: str, titulo: str, cuerpo: str) -> str:
    """Formato común de los avisos del bloque de ETF."""
    return (
        f"🔔 *{simbolo}* {titulo}\n\n{cuerpo}\n\n"
        f"_Aviso único. Solo informa: el bot no opera {simbolo}._"
    )


def _bloque_etf(
    lectura: Lectura,
    fuente: FuenteFinnhub,
    hoy: date,
    gemelos: Dict[str, Optional[Cotizacion]],
    resultado: ResultadoPasada,
    campos: Dict[str, Any],
) -> None:
    """Gemelo, desfase, arrastre, extremos y reportes de un ETF apalancado.

    Args:
        lectura: Lectura del ETF, con cotización.
        fuente: Fuente de Finnhub.
        hoy: Día de mercado.
        gemelos: Caché de cotizaciones de gemelos en esta pasada.
        resultado: Donde se añaden los eventos.
        campos: Actualizaciones silenciosas del símbolo.
    """
    s = lectura.seguido
    c = lectura.cotizacion
    assert c is not None and s.gemelo and s.factor
    hoy_iso = hoy.isoformat()
    if s.gemelo not in gemelos:
        gemelos[s.gemelo] = fuente.cotizar(s.gemelo)
    g = gemelos[s.gemelo]
    lectura.gemelo_cot = g

    if g is not None:
        # Un dato viejo de cualquiera de los dos no es un desfase: es un hueco.
        frescos = not lectura.vieja and (c.momento.date() == g.momento.date())
        if frescos and c.cambio_pct is not None and g.cambio_pct is not None:
            lectura.desfase_pts = c.cambio_pct - s.factor * g.cambio_pct
        if s.precio_alta and s.gemelo_alta:
            propio = (c.precio / s.precio_alta - 1) * 100
            del_gemelo = (g.precio / s.gemelo_alta - 1) * 100
            lectura.arrastre_pts = propio - s.factor * del_gemelo

    if lectura.desfase_pts is not None and abs(lectura.desfase_pts) > DESFASE_AVISO_PTS:
        if s.desfase_avisado != hoy_iso:
            resultado.eventos.append(Evento(
                s.simbolo,
                _aviso(
                    s.simbolo,
                    f"se separa de {s.factor:g}× {s.gemelo} hoy: {lectura.desfase_pts:+.2f} pts",
                    _linea_gemelo(lectura).strip(),
                ),
                {"desfase_avisado": hoy_iso},
            ))

    if lectura.arrastre_pts is not None:
        nivel = max([e for e in ESCALONES_ARRASTRE if lectura.arrastre_pts <= -e], default=0)
        if nivel > s.escalon_arrastre:
            resultado.eventos.append(Evento(
                s.simbolo,
                _aviso(
                    s.simbolo,
                    f"arrastre del {s.factor:g}× pasa de −{nivel} pts",
                    f"Desde el alta ({_fecha_corta(s.alta_en)}) va {lectura.arrastre_pts:+.2f} pts "
                    f"contra {s.factor:g}× {s.gemelo}. Se mide desde el alta, no desde tu compra.",
                ),
                {"escalon_arrastre": nivel},
            ))

    metric = fuente.metricas(s.simbolo, hoy)
    if metric:
        lectura.maximo_52, lectura.minimo_52 = _extremos(s, metric, c.precio)
        zona = "medio"
        alto, bajo = lectura.maximo_52, lectura.minimo_52
        if alto and c.precio >= alto.valor * (1 - CERCA_EXTREMO_PCT / 100):
            zona = "max"
        elif bajo and c.precio <= bajo.valor * (1 + CERCA_EXTREMO_PCT / 100):
            zona = "min"
        if zona != s.zona_extremo:
            extremo = alto if zona == "max" else bajo if zona == "min" else None
            if extremo is not None and extremo.usable():
                nombre = "máximo" if zona == "max" else "mínimo"
                resultado.eventos.append(Evento(
                    s.simbolo,
                    _aviso(
                        s.simbolo,
                        f"cerca del {nombre} de 52 semanas",
                        f"{_num(c.precio)} USD contra {_num(extremo.valor)} del "
                        f"{_fecha_corta(extremo.fecha)} ({extremo.estado}). Sin juicio de "
                        f"caro o barato: solo dónde está.",
                    ),
                    {"zona_extremo": zona},
                ))
            else:
                campos["zona_extremo"] = zona

    if s.componentes:
        proximos: List[tuple[str, date, str]] = []
        sin_calendario = False
        for comp in s.componentes:
            entradas = fuente.reportes(comp, hoy)
            if entradas is None:
                sin_calendario = True
                continue
            for e in entradas:
                try:
                    fecha = date.fromisoformat(str(e.get("date"))[:10])
                except ValueError:
                    continue
                if fecha >= hoy:
                    proximos.append((comp, fecha, str(e.get("hour") or "")))
        lectura.reportes = None if sin_calendario and not proximos else sorted(proximos, key=lambda r: r[1])
        nuevas = list(s.reportes_avisados)
        avisos = []
        for comp, fecha, hora in lectura.reportes or []:
            dias = (fecha - hoy).days
            if not 0 < dias <= AVISO_REPORTE_DIAS:
                continue
            # Víspera: no queda ninguna sesión entre hoy y el reporte.
            vispera = all((hoy + timedelta(days=k)).weekday() >= 5 for k in range(1, dias))
            clave = f"{comp}:{fecha.isoformat()}:{'vispera' if vispera else 'aviso'}"
            if clave in nuevas:
                continue
            nuevas.append(clave)
            if vispera:
                nuevas.append(f"{comp}:{fecha.isoformat()}:aviso")
            cuando = "mañana (última sesión antes)" if vispera else f"en {dias} días"
            avisos.append(f"{comp} reporta el {fecha:%d/%m} {hora}".strip() + f": {cuando}")
        if avisos:
            resultado.eventos.append(Evento(
                s.simbolo,
                _aviso(
                    s.simbolo,
                    "reportes de componentes",
                    "\n".join(avisos) + "\n_Componentes declarados a mano con `comp=`._",
                ),
                {"reportes_avisados": sorted(set(nuevas))[-50:]},
            ))


def hacer_pasada(
    lista: Dict[str, Dict[str, Any]],
    fuente: FuenteFinnhub,
    ahora: datetime,
    zona_mercado: ZoneInfo,
    cierre: bool = False,
) -> ResultadoPasada:
    """Lee todos los símbolos y detecta cruces y avisos nuevos.

    No envía ni guarda nada: quien llama decide, para persistir lo avisado
    solo si el aviso salió.

    Args:
        lista: Lo guardado en ``trading_state.json``.
        fuente: Fuente de Finnhub.
        ahora: Instante de la pasada.
        zona_mercado: Zona de Nueva York.
        cierre: Es el cierre de un día hábil: cuenta la sesión y guarda el
            rango del día (para juzgar extremos de 52 semanas).

    Returns:
        Las lecturas, las alertas ``(simbolo, zona, texto)``, los eventos y
        las actualizaciones silenciosas.
    """
    seguidos = [SimboloSeguido.desde_dict(s, d) for s, d in sorted(lista.items())]
    resultado = ResultadoPasada()
    hoy = ahora.astimezone(zona_mercado).date()
    tipo_de_cambio = (
        fuente.tipo_de_cambio_usd_mxn(ahora) if any(s.moneda == "MXN" for s in seguidos) else None
    )
    gemelos: Dict[str, Optional[Cotizacion]] = {}
    for seguido in seguidos:
        cotizacion = fuente.cotizar(seguido.simbolo)
        lectura = leer(
            seguido,
            cotizacion,
            tipo_de_cambio,
            ahora,
            motivo_sin_dato=fuente.ultimo_motivo.get(seguido.simbolo, ""),
        )
        resultado.lecturas.append(lectura)
        zona = cruce_nuevo(lectura)
        if zona is not None:
            resultado.alertas.append(
                (seguido.simbolo, zona, formatear_alerta(lectura, zona, zona_mercado))
            )

        campos: Dict[str, Any] = {}
        if cierre and seguido.alta_en and seguido.ultima_sesion != hoy.isoformat():
            campos["sesiones"] = seguido.sesiones + 1
            campos["ultima_sesion"] = hoy.isoformat()
        if cotizacion is not None and not lectura.vieja:
            if seguido.max_alta is None or cotizacion.precio > seguido.max_alta:
                campos["max_alta"] = cotizacion.precio
            if seguido.min_alta is None or cotizacion.precio < seguido.min_alta:
                campos["min_alta"] = cotizacion.precio
            if cierre and cotizacion.momento.astimezone(zona_mercado).date() == hoy:
                dias = dict(seguido.dias)
                dias[hoy.isoformat()] = [cotizacion.maximo, cotizacion.minimo, cotizacion.precio]
                campos["dias"] = dict(sorted(dias.items())[-DIAS_GUARDADOS:])
        if cotizacion is not None and seguido.es_apalancado():
            # Con un dato viejo se muestra todo (marcado), pero no se avisa
            # nada ni se mueve la zona: un precio de ayer no es un cruce de hoy.
            antes = len(resultado.eventos)
            _bloque_etf(lectura, fuente, hoy, gemelos, resultado, campos)
            if lectura.vieja:
                del resultado.eventos[antes:]
                campos.pop("zona_extremo", None)
        if campos:
            resultado.actualizaciones[seguido.simbolo] = campos
    return resultado


# =================================================================== CRIPTO
# BTC y ETH comprados por el usuario en el exchange de cripto, en pesos (13/12/2026). Precio de
# la API PÚBLICA del exchange de cripto (``v3/ticker``, sin clave): el mismo libro MXN en que
# compró, así que no hace falta tipo de cambio. Comprobado el 13/12/2026: daba
# lo mismo que la app (BTC 945.450, ETH 29.112). Cotiza 24/7: la revisión corre
# todos los días, a diferencia de la lista de acciones.
URL_EXCHANGE_CRIPTO = "https://<EXCHANGE_CRIPTO>/v3/ticker?book={libro}"
MAXIMO_CRIPTOS = 5
# Un ticker del exchange de cripto más viejo que esto no dispara alertas (exchange de cripto caído o
# libro sin operaciones): "no pude preguntar" no es "no se movió".
EDAD_MAXIMA_CRIPTO_MINUTOS = 20
# Resumen dos veces al día, en hora de NY (09:00 y 21:00 NY son 08:00 y 20:00
# en la zona del usuario en invierno; en verano, 07:00 y 19:00).
HORAS_RESUMEN_CRIPTO = ("09:00", "21:00")
# exchange de cripto responde HTTP 400 a un libro que no existe.
MOTIVO_LIBRO_DESCONOCIDO = "exchange de cripto no tiene ese libro en pesos"
_PATRON_CRIPTO = re.compile(r"^[A-Z0-9]{2,10}$")


@dataclass
class CriptoSeguida:
    """Una cripto comprada en pesos, con su costo y avisos en pesos.

    Attributes:
        simbolo: ``BTC``, ``ETH``... (libro ``btc_mxn`` del exchange de cripto).
        costo_mxn: Pesos pagados en total (lo que dice el exchange de cripto en "Total").
        cantidad: Unidades compradas en total.
        pierde_mxn: Aviso si la pérdida contra el costo llega a estos pesos.
        gana_mxn: Aviso si la ganancia llega a estos pesos.
        zona_alerta: Lado de los umbrales en la última lectura con dato.
    """

    simbolo: str
    costo_mxn: Optional[float] = None
    cantidad: Optional[float] = None
    pierde_mxn: Optional[float] = None
    gana_mxn: Optional[float] = None
    zona_alerta: Optional[str] = None

    def libro(self) -> str:
        """Libro del exchange de cripto en pesos."""
        return f"{self.simbolo.lower()}_mxn"

    def a_dict(self) -> Dict[str, Any]:
        """Serializa para ``trading_state.json`` (sin el símbolo, que es la clave)."""
        datos = asdict(self)
        datos.pop("simbolo")
        return datos

    @classmethod
    def desde_dict(cls, simbolo: str, datos: Dict[str, Any]) -> "CriptoSeguida":
        """Reconstruye desde ``trading_state.json``, ignorando campos desconocidos."""
        conocidos = {f.name for f in fields(cls)} - {"simbolo"}
        return cls(simbolo=simbolo, **{k: v for k, v in datos.items() if k in conocidos})

    def tiene_umbrales(self) -> bool:
        """Indica si hay algún aviso en pesos."""
        return self.pierde_mxn is not None or self.gana_mxn is not None


def parsear_cripto(argumentos: List[str]) -> CriptoSeguida:
    """Interpreta ``/cripto BTC [costo] [xCANTIDAD] [-pesos] [+pesos]``.

    Args:
        argumentos: Símbolo y, en cualquier orden, el costo total en pesos (un
            número sin signo), la cantidad (``x0.002``), la pérdida en
            pesos que avisa (``-200``) y la ganancia que avisa (``+300``).

    Returns:
        La cripto seguida, sin zona de alerta.

    Raises:
        ValueError: Con un mensaje para el usuario si algo no se entiende.
    """
    if not argumentos:
        raise ValueError("Falta el símbolo.")
    simbolo = argumentos[0].upper().replace("/MXN", "")
    if not _PATRON_CRIPTO.match(simbolo):
        raise ValueError(f"`{argumentos[0]}` no parece una cripto (BTC, ETH...).")
    cripto = CriptoSeguida(simbolo=simbolo)
    for palabra in argumentos[1:]:
        texto = palabra.strip().replace(",", "")
        try:
            if texto.lower().startswith("x"):
                cripto.cantidad = float(texto[1:])
                if cripto.cantidad <= 0:
                    raise ValueError("La cantidad (`x0.0017`) tiene que ser mayor que cero.")
                continue
            numero = float(texto)
        except ValueError as error:
            if "cantidad" in str(error):
                raise
            raise ValueError(f"No entiendo `{palabra}`.") from None
        if texto.startswith("-"):
            if numero >= 0:
                raise ValueError("La pérdida que avisa va con signo menos: `-200`.")
            cripto.pierde_mxn = -numero
        elif texto.startswith("+"):
            if numero <= 0:
                raise ValueError("La ganancia que avisa va con signo más: `+300`.")
            cripto.gana_mxn = numero
        else:
            if numero <= 0:
                raise ValueError("El costo tiene que ser un monto mayor que cero.")
            cripto.costo_mxn = numero
    if (cripto.costo_mxn is None) != (cripto.cantidad is None):
        raise ValueError("Costo y cantidad van juntos: `/cripto BTC 1859.30 x0.002`.")
    if cripto.tiene_umbrales() and cripto.costo_mxn is None:
        raise ValueError("Los avisos en pesos se miden contra tu costo: pon costo y cantidad.")
    return cripto


@dataclass(frozen=True)
class TickerCripto:
    """Lo que dice el exchange de cripto de un libro en pesos.

    Attributes:
        ultimo: Último precio, en MXN por unidad.
        maximo: Máximo de 24 h.
        minimo: Mínimo de 24 h.
        cambio_24_pct: Cambio de 24 h en %, o ``None``.
        momento: Hora del ticker, en UTC.
    """

    ultimo: float
    maximo: float
    minimo: float
    cambio_24_pct: Optional[float]
    momento: datetime


class FuenteExchangeCripto:
    """Tickers del exchange de cripto, API pública sin clave. Nunca toca IB."""

    def __init__(self, pedir: Callable[[str], Dict[str, Any]] = _pedir_json) -> None:
        """Inicializa la fuente.

        Args:
            pedir: Función que hace el GET y devuelve el JSON (inyectable).
        """
        self._pedir = pedir
        self.ultimo_motivo: Dict[str, str] = {}

    def ticker(self, cripto: CriptoSeguida) -> Optional[TickerCripto]:
        """Ticker del libro en pesos, o ``None`` si no hay dato.

        Args:
            cripto: La cripto.

        Returns:
            El ticker, o ``None`` (con su motivo en ``ultimo_motivo``).
        """
        simbolo = cripto.simbolo
        self.ultimo_motivo.pop(simbolo, None)
        try:
            datos = self._pedir(URL_EXCHANGE_CRIPTO.format(libro=cripto.libro()))
            payload = datos["payload"]
            ultimo = float(payload["last"])
            momento = datetime.fromisoformat(str(payload["created_at"]))
            cambio = payload.get("change_24")
            cambio_pct = None
            if cambio is not None and ultimo - float(cambio) > 0:
                cambio_pct = float(cambio) / (ultimo - float(cambio)) * 100
        except Exception as error:  # 400, red, JSON roto: sin dato con su motivo
            codigo = getattr(error, "code", None)
            self.ultimo_motivo[simbolo] = (
                MOTIVO_LIBRO_DESCONOCIDO if codigo == 400 else f"exchange de cripto falló ({type(error).__name__})"
            )
            logger.warning("exchange de cripto %s falló: %s", cripto.libro(), str(error)[:200])
            return None
        if ultimo <= 0:
            self.ultimo_motivo[simbolo] = MOTIVO_LIBRO_DESCONOCIDO
            return None
        return TickerCripto(
            ultimo=ultimo,
            maximo=float(payload.get("high") or 0),
            minimo=float(payload.get("low") or 0),
            cambio_24_pct=cambio_pct,
            momento=momento.astimezone(timezone.utc),
        )


@dataclass
class LecturaCripto:
    """Una cripto leída en un instante.

    Attributes:
        cripto: La cripto y su costo.
        ticker: ``None`` si no hubo dato.
        motivo_sin_dato: Por qué no hubo dato.
        vieja: El ticker es más viejo que ``EDAD_MAXIMA_CRIPTO_MINUTOS``.
        valor_mxn: Lo que vale la cantidad a precio de ahora.
        resultado_mxn: Valor menos costo (sin la comisión de una venta).
    """

    cripto: CriptoSeguida
    ticker: Optional[TickerCripto]
    motivo_sin_dato: str = ""
    vieja: bool = False
    valor_mxn: Optional[float] = None
    resultado_mxn: Optional[float] = None

    def zona(self) -> Optional[str]:
        """``"bajo"``, ``"dentro"``, ``"sobre"``, o ``None`` si no se sabe.

        Un ticker viejo es "no se sabe": ni avisa ni rearma.
        """
        c = self.cripto
        if self.resultado_mxn is None or self.vieja or not c.tiene_umbrales():
            return None
        if c.pierde_mxn is not None and self.resultado_mxn <= -c.pierde_mxn:
            return "bajo"
        if c.gana_mxn is not None and self.resultado_mxn >= c.gana_mxn:
            return "sobre"
        return "dentro"


def leer_cripto(
    cripto: CriptoSeguida, ticker: Optional[TickerCripto], ahora: datetime, motivo: str = ""
) -> LecturaCripto:
    """Combina el ticker con el costo del usuario.

    Args:
        cripto: La cripto.
        ticker: Lo que dio el exchange de cripto, o ``None``.
        ahora: Instante de la lectura (con zona).
        motivo: Por qué no hay ticker.

    Returns:
        La lectura.
    """
    lectura = LecturaCripto(cripto=cripto, ticker=ticker, motivo_sin_dato=motivo)
    if ticker is None:
        return lectura
    edad = (ahora.astimezone(timezone.utc) - ticker.momento).total_seconds() / 60
    lectura.vieja = edad > EDAD_MAXIMA_CRIPTO_MINUTOS
    if cripto.cantidad is not None and cripto.costo_mxn is not None:
        lectura.valor_mxn = cripto.cantidad * ticker.ultimo
        lectura.resultado_mxn = lectura.valor_mxn - cripto.costo_mxn
    return lectura


def formatear_lectura_cripto(lectura: LecturaCripto, zona_mercado: ZoneInfo) -> str:
    """Bloque de texto de una cripto.

    Args:
        lectura: La lectura.
        zona_mercado: Zona de Nueva York.

    Returns:
        Texto Markdown de Telegram.
    """
    c = lectura.cripto
    t = lectura.ticker
    if t is None:
        motivo = f" ({lectura.motivo_sin_dato})" if lectura.motivo_sin_dato else ""
        return f"*{c.simbolo}/MXN* — sin dato{motivo}"
    cambio = f" ({_pct(t.cambio_24_pct)} en 24 h)" if t.cambio_24_pct is not None else ""
    lineas = [
        f"*{c.simbolo}/MXN* {t.ultimo:,.0f} MXN{cambio}",
        f"   24 h: máx {t.maximo:,.0f} · mín {t.minimo:,.0f}",
    ]
    if lectura.vieja:
        lineas.append(f"   ⚠️ dato de las {_hora(t.momento, zona_mercado)} NY, no es de ahora")
    if lectura.resultado_mxn is not None and c.costo_mxn and c.cantidad:
        pct = lectura.resultado_mxn / c.costo_mxn * 100
        lineas.append(
            f"   tus {c.cantidad:g}: valen {_num(lectura.valor_mxn or 0)} MXN, pagaste "
            f"{_num(c.costo_mxn)} ⇒ *{lectura.resultado_mxn:+,.2f} MXN* ({pct:+.1f}%)"
        )
        avisos = []
        if c.pierde_mxn is not None:
            avisos.append(f"−{c.pierde_mxn:,.0f}")
        if c.gana_mxn is not None:
            avisos.append(f"+{c.gana_mxn:,.0f}")
        if avisos:
            lineas.append(f"   avisos en pesos: {' / '.join(avisos)} MXN")
    return "\n".join(lineas)


def formatear_mensaje_cripto(
    titulo: str, lecturas: List[LecturaCripto], momento: datetime, zona_mercado: ZoneInfo
) -> str:
    """Mensaje con todas las cripto seguidas.

    Args:
        titulo: Encabezado.
        lecturas: Una por cripto.
        momento: Instante del mensaje.
        zona_mercado: Zona de Nueva York.

    Returns:
        Texto Markdown de Telegram.
    """
    cuerpo = "\n\n".join(formatear_lectura_cripto(l, zona_mercado) for l in lecturas)
    return (
        f"🪙 *{titulo}* · {_hora(momento, zona_mercado)} NY\n"
        f"_Solo informa; precio del exchange de cripto. El resultado no descuenta la comisión de "
        f"vender._\n\n{cuerpo}"
    )


def formatear_alerta_cripto(lectura: LecturaCripto, zona: str, zona_mercado: ZoneInfo) -> str:
    """Aviso de un cruce de umbral en pesos.

    Args:
        lectura: Lectura que cruzó.
        zona: ``"bajo"`` o ``"sobre"``.
        zona_mercado: Zona de Nueva York.

    Returns:
        Texto Markdown de Telegram.
    """
    c = lectura.cripto
    if zona == "bajo":
        titulo = f"pierde {c.pierde_mxn:,.0f} MXN o más contra lo que pagaste"
    else:
        titulo = f"gana {c.gana_mxn:,.0f} MXN o más contra lo que pagaste"
    return (
        f"🔔 *{c.simbolo}/MXN* {titulo}\n\n{formatear_lectura_cripto(lectura, zona_mercado)}\n\n"
        f"_Aviso único para este cruce. Solo informa: el bot no opera cripto._"
    )


def hacer_pasada_cripto(
    lista: Dict[str, Dict[str, Any]],
    fuente: FuenteExchangeCripto,
    ahora: datetime,
    zona_mercado: ZoneInfo,
) -> ResultadoPasada:
    """Lee todas las cripto y detecta cruces nuevos. No envía ni guarda.

    Args:
        lista: Lo guardado en ``trading_state.json``.
        fuente: Fuente del exchange de cripto.
        ahora: Instante de la pasada.
        zona_mercado: Zona de Nueva York.

    Returns:
        Las lecturas (en ``lecturas``) y las alertas ``(simbolo, zona, texto)``.
    """
    resultado = ResultadoPasada()
    for simbolo, datos in sorted(lista.items()):
        cripto = CriptoSeguida.desde_dict(simbolo, datos)
        ticker = fuente.ticker(cripto)
        lectura = leer_cripto(cripto, ticker, ahora, fuente.ultimo_motivo.get(simbolo, ""))
        resultado.lecturas.append(lectura)  # type: ignore[arg-type]
        zona = lectura.zona()
        if zona in ("bajo", "sobre") and zona != cripto.zona_alerta:
            resultado.alertas.append(
                (simbolo, zona, formatear_alerta_cripto(lectura, zona, zona_mercado))
            )
    return resultado
