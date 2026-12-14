"""Pruebas de la lista de seguimiento (M-72).

Cada clase fija una garantía que el usuario pidió. Si una falla, el nombre dice
qué se rompió: que un símbolo seguido se cuele en el universo medido, que se
consulte a IB o a Claude, que un precio viejo pase por nuevo, que en pesos se
caiga en silencio a dólares, o que el seguimiento mueva la huella o el suelo
del panorama.
"""

from __future__ import annotations

import ast
import inspect
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import pytest

from src.analysis import seguimiento as mod
from src.main import TradingBot
from src.trading.state_store import TradingStateStore

NY = ZoneInfo("America/New_York")
# Martes 24/11/2026, 10:00 NY: día hábil y en sesión.
AHORA = datetime(2026, 11, 24, 10, 0, tzinfo=NY)
RAIZ = Path(__file__).resolve().parent.parent


def quote(precio: float, momento: datetime = AHORA, dp: float = 1.5) -> Dict[str, Any]:
    """Respuesta de Finnhub ``quote`` con el precio y la hora dados."""
    return {
        "c": precio,
        "dp": dp,
        "h": precio * 1.02,
        "l": precio * 0.97,
        "pc": precio / (1 + dp / 100),
        "o": precio,
        "t": int(momento.timestamp()),
    }


class ClienteFalso:
    """Doble del cliente de Finnhub: responde lo que se le cargue por símbolo."""

    def __init__(self, respuestas: Optional[Dict[str, Any]] = None) -> None:
        """Inicializa con ``{simbolo: dict | Exception}``."""
        self.respuestas: Dict[str, Any] = dict(respuestas or {})
        self.pedidos: List[str] = []

    def quote(self, simbolo: str) -> Dict[str, Any]:
        """Devuelve la respuesta cargada, o lanza la excepción cargada."""
        self.pedidos.append(simbolo)
        respuesta = self.respuestas.get(
            simbolo, Exception("FinnhubAPIException(status_code: 403): no access")
        )
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    def _cargado(self, clave: str) -> Any:
        """Respuesta cargada para métricas o calendario; 403 si no hay."""
        self.pedidos.append(clave)
        respuesta = self.respuestas.get(clave, Exception("403 no access"))
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    def company_basic_financials(self, simbolo: str, metrica: str) -> Dict[str, Any]:
        """``stock/metric``: lo cargado en ``metric:SIMBOLO``."""
        return self._cargado(f"metric:{simbolo}")

    def earnings_calendar(self, _from: str, to: str, symbol: str, international: bool) -> Any:
        """``calendar/earnings``: lo cargado en ``reportes:SIMBOLO``."""
        return self._cargado(f"reportes:{symbol}")


class Trampa:
    """Revienta ante cualquier uso: IB, Claude y la estrategia no se tocan."""

    def __init__(self, nombre: str) -> None:
        """Guarda el nombre para el mensaje."""
        object.__setattr__(self, "_nombre", nombre)

    def __getattr__(self, atributo: str) -> Any:
        """Cualquier atributo es una violación de la garantía."""
        raise AssertionError(f"El seguimiento tocó {self._nombre}.{atributo}")


class TelegramFalso:
    """Registra lo enviado; puede fallar a pedido."""

    def __init__(self) -> None:
        """Inicializa sin mensajes."""
        self.mensajes: List[str] = []
        self.exito = True

    def enviar(self, mensaje: str, critica: bool = False) -> bool:
        """Registra el mensaje si el envío "sale"."""
        if self.exito:
            self.mensajes.append(mensaje)
        return self.exito

    def alertas(self) -> List[str]:
        """Solo los mensajes de alerta."""
        return [m for m in self.mensajes if m.startswith("🔔")]

    def resumenes(self) -> List[str]:
        """Solo los mensajes periódicos."""
        return [m for m in self.mensajes if m.startswith("👁")]


class TipoDeCambioFalso(mod.FuenteTipoDeCambio):
    """Frankfurter falso: responde lo cargado y cuenta los pedidos."""

    def __init__(self, respuesta: Any = None) -> None:
        """``respuesta``: dict de Frankfurter, una excepción, o ``None`` (caído)."""
        self.respuesta = respuesta if respuesta is not None else Exception("caído")
        self.pedidos = 0
        super().__init__(pedir=self._pedir_falso)

    def _pedir_falso(self, url: str) -> Dict[str, Any]:
        """Devuelve la respuesta cargada o lanza la excepción cargada."""
        assert url == mod.URL_USD_MXN
        self.pedidos += 1
        if isinstance(self.respuesta, Exception):
            raise self.respuesta
        return self.respuesta


def bce(valor: float, fecha: str = "2026-11-23") -> Dict[str, Any]:
    """Respuesta de Frankfurter."""
    return {"amount": 1.0, "base": "USD", "date": fecha, "rates": {"MXN": valor}}


class ExchangeCriptoFalso:
    """API pública del exchange de cripto falsa: ``{libro: payload | Exception}``."""

    def __init__(self) -> None:
        """BTC a 945.450 y ETH a 29.112, del 13/12/2026, frescos a ``AHORA``."""
        self.libros: Dict[str, Any] = {}
        self.poner("btc_mxn", 945450.0)
        self.poner("eth_mxn", 29112.0)

    def poner(self, libro: str, ultimo: float, momento: datetime = AHORA) -> None:
        """Carga un ticker."""
        self.libros[libro] = {
            "last": str(ultimo), "high": str(ultimo * 1.02), "low": str(ultimo * 0.98),
            "change_24": "-3470", "created_at": momento.astimezone(ZoneInfo("UTC")).isoformat(),
        }

    def pedir(self, url: str) -> Dict[str, Any]:
        """Responde el libro de la URL; 400 si no existe."""
        libro = url.split("book=")[1]
        respuesta = self.libros.get(libro)
        if respuesta is None:
            error = Exception("HTTP Error 400: Bad Request")
            error.code = 400  # type: ignore[attr-defined]
            raise error
        if isinstance(respuesta, Exception):
            raise respuesta
        return {"success": True, "payload": respuesta}


class ConfigFalsa:
    """Lo único de la configuración que usa el seguimiento."""

    market_timezone = NY


class BotFalso:
    """Los métodos reales de ``TradingBot`` sobre un objeto mínimo.

    IB, Claude, la estrategia y el controlador son trampas: si el seguimiento
    los tocara, la prueba revienta.
    """

    def __init__(self, estado: TradingStateStore, cliente: ClienteFalso) -> None:
        """Inicializa el doble."""
        self.config = ConfigFalsa()
        self.estado = estado
        self.telegram = TelegramFalso()
        self.tc = TipoDeCambioFalso()
        self.fuente_seguimiento = mod.FuenteFinnhub("", cliente=cliente, tipo_de_cambio=self.tc)
        self._seguimiento_ultimos: Dict[str, datetime] = {}
        self.exchange_cripto = ExchangeCriptoFalso()
        self.fuente_cripto = mod.FuenteExchangeCripto(pedir=self.exchange_cripto.pedir)
        self.ib = Trampa("ib")
        self.claude = Trampa("claude")
        self.strategy = Trampa("strategy")
        self.controller = Trampa("controller")

    _pasada_seguimiento = TradingBot._pasada_seguimiento
    _cierre_seguimiento = TradingBot._cierre_seguimiento
    _cmd_seguir = TradingBot._cmd_seguir
    _cmd_dejar = TradingBot._cmd_dejar
    _cmd_seguimiento = TradingBot._cmd_seguimiento
    _alta_rechazada = TradingBot._alta_rechazada
    _pasada_cripto = TradingBot._pasada_cripto
    _resumen_cripto = TradingBot._resumen_cripto
    _cmd_cripto = TradingBot._cmd_cripto
    _aplicar_eventos_seguimiento = TradingBot._aplicar_eventos_seguimiento


@pytest.fixture
def cliente() -> ClienteFalso:
    """Cliente de Finnhub falso, con SOXL a 32 y su gemelo SOXX en línea (3 × 0,5 = 1,5)."""
    return ClienteFalso({"SOXL": quote(32.0), "SOXX": quote(250.0, dp=0.5)})


@pytest.fixture
def bot(estado: TradingStateStore, cliente: ClienteFalso) -> BotFalso:
    """Bot falso con estado real en disco temporal."""
    return BotFalso(estado, cliente)


# ------------------------------------------------------------------- comando
class TestParseo:
    """``/seguir SIMBOLO [referencia] [MXN] [-baja +sube]``."""

    def test_solo_el_simbolo(self) -> None:
        seguido = mod.parsear_seguir(["soxl"])
        assert (seguido.simbolo, seguido.referencia, seguido.moneda) == ("SOXL", None, "USD")
        assert not seguido.tiene_umbrales()

    def test_referencia_moneda_y_umbrales_del_ejemplo_del_usuario(self) -> None:
        seguido = mod.parsear_seguir(["SOXL", "620", "mxn", "-8", "+15"])
        assert seguido.referencia == 620.0
        assert seguido.moneda == "MXN"
        assert (seguido.baja_pct, seguido.sube_pct) == (-8.0, 15.0)

    def test_umbrales_sin_referencia_se_rechazan(self) -> None:
        with pytest.raises(ValueError, match="referencia"):
            mod.parsear_seguir(["SOXL", "-8"])

    def test_solo_alertas_y_cada_se_leen(self) -> None:
        s = mod.parsear_seguir(["soxl", "30", "-8", "solo-alertas"])
        assert s.solo_alertas and s.cada_min is None
        assert mod.parsear_seguir(["SOXL", "cada", "60"]).cadencia() == 60

    @pytest.mark.parametrize(
        "args",
        [["SOXL", "solo-alertas"], ["SOXL", "cada", "2"], ["SOXL", "cada", "999"], ["SOXL", "cada"]],
    )
    def test_solo_alertas_sin_umbrales_o_cada_fuera_de_rango_se_rechazan(
        self, args: List[str]
    ) -> None:
        with pytest.raises(ValueError):
            mod.parsear_seguir(args)

    def test_palabra_desconocida_se_rechaza(self) -> None:
        with pytest.raises(ValueError, match="No entiendo"):
            mod.parsear_seguir(["SOXL", "treinta"])


class TestComandos:
    """Persistencia en ``trading_state.json`` y los tres comandos."""

    def test_seguir_sobrevive_a_un_reinicio(self, bot: BotFalso, estado: Any) -> None:
        """Al contrario que ``/sigue``: un almacén nuevo sobre el mismo archivo lo ve."""
        bot._cmd_seguir(["SOXL", "32.50", "-8", "+15"])

        releido = TradingStateStore(estado.ruta).leer_lista_seguimiento()

        assert releido["SOXL"]["referencia"] == 32.5
        assert releido["SOXL"]["baja_pct"] == -8.0

    def test_dejar_quita_el_simbolo(self, bot: BotFalso) -> None:
        bot._cmd_seguir(["SOXL"])
        assert "Dejé" in bot._cmd_dejar(["SOXL"])
        assert bot.estado.leer_lista_seguimiento() == {}
        assert "no estaba" in bot._cmd_dejar(["SOXL"])

    def test_el_tope_de_simbolos_se_respeta(self, bot: BotFalso) -> None:
        """El bucle es de un hilo: más símbolos alargan el hueco sin seguridad."""
        for i in range(mod.MAXIMO_SIMBOLOS):
            bot.fuente_seguimiento.cliente.respuestas[f"S{i}"] = quote(10.0)
            bot._cmd_seguir([f"S{i}"])
        respuesta = bot._cmd_seguir(["SOXL"])
        assert "tope" in respuesta
        assert "SOXL" not in bot.estado.leer_lista_seguimiento()

    def test_seguir_en_mxn_avisa_que_el_tipo_de_cambio_es_del_bce(self, bot: BotFalso) -> None:
        assert "BCE" in bot._cmd_seguir(["SOXL", "620", "MXN"])

    def test_alta_de_un_simbolo_que_finnhub_no_conoce_se_rechaza(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        cliente.respuestas["ANT"] = {"c": 0, "d": None, "dp": None, "h": 0, "l": 0, "pc": 0, "t": 0}
        respuesta = bot._cmd_seguir(["ANT"])
        assert "Finnhub no conoce *ANT*" in respuesta
        assert "ANT" not in bot.estado.leer_lista_seguimiento()

    def test_alta_sin_poder_preguntar_no_guarda_y_no_dice_que_no_existe(
        self, bot: BotFalso
    ) -> None:
        """"No pude preguntar" no es "no existe": el mensaje es otro."""
        respuesta = bot._cmd_seguir(["MU"])  # el doble responde 403
        assert "No pude comprobar *MU*" in respuesta
        assert "no conoce" not in respuesta
        assert "MU" not in bot.estado.leer_lista_seguimiento()

    def test_un_estado_escrito_por_la_version_anterior_se_lee(self) -> None:
        viejo = {"referencia": 30.0, "moneda": "USD", "baja_pct": None, "sube_pct": None,
                 "zona_alerta": None, "campo_de_otra_version": 1}
        seguido = mod.SimboloSeguido.desde_dict("SOXL", viejo)
        assert seguido.referencia == 30.0
        assert not seguido.solo_alertas and seguido.cadencia() == mod.MENSAJE_MINUTOS

    def test_seguimiento_lista_con_lectura_de_ahora(self, bot: BotFalso) -> None:
        assert "No sigues" in bot._cmd_seguimiento([])
        bot._cmd_seguir(["SOXL", "30"])
        assert "SOXL" in bot._cmd_seguimiento([])


# -------------------------------------------------------------------- fuente
class TestSinDatoEsSinDato:
    """"No pude preguntar" nunca se lee como un precio."""

    def test_los_ceros_de_finnhub_son_sin_dato(self) -> None:
        """Finnhub responde a un símbolo desconocido con ceros, no con error."""
        fuente = mod.FuenteFinnhub(
            "", cliente=ClienteFalso({"ZZZZQ": {"c": 0, "t": 0, "h": 0, "l": 0, "pc": 0}})
        )
        assert fuente.cotizar("ZZZZQ") is None
        assert "no tiene precio" in fuente.ultimo_motivo["ZZZZQ"]

    def test_un_error_de_finnhub_es_sin_dato_con_su_motivo(self) -> None:
        fuente = mod.FuenteFinnhub("", cliente=ClienteFalso())
        assert fuente.cotizar("SOXL") is None
        assert fuente.ultimo_motivo["SOXL"] == "Finnhub gratis no lo da"

    def test_sin_dato_nunca_repite_el_precio_anterior(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        """La segunda pasada no tiene dato: el mensaje dice "sin dato", no 32."""
        bot._cmd_seguir(["SOXL"])
        bot._pasada_seguimiento(AHORA)
        cliente.respuestas["SOXL"] = Exception("timeout")

        bot._pasada_seguimiento(AHORA + timedelta(minutes=30))

        ultimo = bot.telegram.resumenes()[-1]
        assert "sin dato" in ultimo
        assert "32.00" not in ultimo

    def test_una_cotizacion_vieja_se_marca(self, bot: BotFalso, cliente: ClienteFalso) -> None:
        cliente.respuestas["SOXL"] = quote(32.0, momento=AHORA - timedelta(hours=2))
        bot._cmd_seguir(["SOXL"])

        bot._pasada_seguimiento(AHORA)

        assert "no es de ahora" in bot.telegram.resumenes()[-1]

    def test_el_limitador_corta_sin_esperar(self) -> None:
        reloj = [0.0]
        limitador = mod.LimitadorDeRitmo(2, reloj=lambda: reloj[0])
        assert limitador.permitir() and limitador.permitir()
        assert not limitador.permitir()
        reloj[0] = 61.0
        assert limitador.permitir()


class TestPesos:
    """En MXN: convertir si hay tipo de cambio; decir que falta si no."""

    def test_sin_tipo_de_cambio_lo_dice_y_no_cae_a_usd_en_silencio(self, bot: BotFalso) -> None:
        bot._cmd_seguir(["SOXL", "620", "MXN", "-8"])

        bot._pasada_seguimiento(AHORA)

        texto = bot.telegram.resumenes()[-1]
        assert "falta el tipo de cambio USD/MXN" in texto
        assert "32.00 USD" in texto
        assert "no calculable" in texto
        # Sin % no hay zona: ni alerta ni rearme.
        assert bot.telegram.alertas() == []
        assert bot.estado.leer_lista_seguimiento()["SOXL"]["zona_alerta"] is None

    def test_con_tipo_de_cambio_convierte_y_avisa_que_lo_incluye(self, bot: BotFalso) -> None:
        bot.tc.respuesta = bce(20.0)
        bot._cmd_seguir(["SOXL", "620", "MXN"])

        bot._pasada_seguimiento(AHORA)

        texto = bot.telegram.resumenes()[-1]
        assert "640.00 MXN" in texto  # 32 × 20
        assert "BCE del 23/11" in texto
        assert "+3.23%" in texto  # 640 / 620 − 1
        assert "incluye el movimiento del tipo de cambio" in texto

    def test_con_tipo_de_cambio_las_alertas_en_pesos_funcionan(self, bot: BotFalso) -> None:
        bot.tc.respuesta = bce(20.0)
        bot._cmd_seguir(["SOXL", "700", "MXN", "-8"])  # 640 / 700 = −8,6%
        bot._pasada_seguimiento(AHORA)
        assert len(bot.telegram.alertas()) == 1

    def test_el_tipo_de_cambio_se_pide_una_vez_por_dia(self, bot: BotFalso) -> None:
        bot.tc.respuesta = bce(20.0)
        bot._cmd_seguir(["SOXL", "620", "MXN"])
        for minuto in range(0, 60, 5):
            bot._pasada_seguimiento(AHORA + timedelta(minutes=minuto))
        assert bot.tc.pedidos == 1
        bot._pasada_seguimiento(AHORA + timedelta(days=1))
        assert bot.tc.pedidos == 2

    def test_si_frankfurter_falla_reintenta_a_los_30_min_no_antes(self) -> None:
        tc = TipoDeCambioFalso()
        assert tc.obtener(AHORA) is None
        assert tc.obtener(AHORA + timedelta(minutes=25)) is None
        assert tc.pedidos == 1
        tc.respuesta = bce(20.0)
        assert tc.obtener(AHORA + timedelta(minutes=30)) == mod.TipoDeCambio(
            20.0, datetime(2026, 11, 23).date()
        )

    def test_una_tasa_del_bce_demasiado_vieja_no_se_usa(self) -> None:
        tc = TipoDeCambioFalso(bce(20.0, fecha="2026-11-13"))
        assert tc.obtener(AHORA) is None
        assert "13/11" in tc.ultimo_motivo


# ------------------------------------------------------------------- alertas
class TestAlertaUnaVezPorCruce:
    """Se avisa al cruzar, una sola vez; volver a dentro rearma."""

    def _pasadas(self, bot: BotFalso, cliente: ClienteFalso, precios: List[Optional[float]]) -> None:
        for i, precio in enumerate(precios):
            momento = AHORA + timedelta(minutes=5 * i)
            cliente.respuestas["SOXL"] = (
                quote(precio, momento) if precio is not None else Exception("caído")
            )
            bot._pasada_seguimiento(momento)

    def test_un_cruce_un_aviso_y_volver_lo_rearma(self, bot: BotFalso, cliente: ClienteFalso) -> None:
        bot._cmd_seguir(["SOXL", "100", "-8", "+15"])

        # dentro, bajo (aviso), bajo, dentro, bajo (aviso), sobre (aviso)
        self._pasadas(bot, cliente, [95, 91, 90, 99, 91, 116])

        alertas = bot.telegram.alertas()
        assert len(alertas) == 3
        assert "bajó de -8%" in alertas[0]
        assert "subió de +15%" in alertas[2]

    def test_un_reinicio_no_repite_el_aviso(
        self, bot: BotFalso, cliente: ClienteFalso, estado: Any
    ) -> None:
        bot._cmd_seguir(["SOXL", "100", "-8"])
        self._pasadas(bot, cliente, [91])

        reiniciado = BotFalso(TradingStateStore(estado.ruta), cliente)
        self._pasadas(reiniciado, cliente, [90])

        assert len(bot.telegram.alertas()) == 1
        assert reiniciado.telegram.alertas() == []

    def test_sin_dato_no_rearma_la_alerta(self, bot: BotFalso, cliente: ClienteFalso) -> None:
        bot._cmd_seguir(["SOXL", "100", "-8"])
        self._pasadas(bot, cliente, [91, None, 90])
        assert len(bot.telegram.alertas()) == 1

    def test_si_telegram_falla_la_alerta_se_reintenta(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        bot._cmd_seguir(["SOXL", "100", "-8"])
        bot.telegram.exito = False
        self._pasadas(bot, cliente, [91])
        bot.telegram.exito = True
        self._pasadas(bot, cliente, [90])
        assert len(bot.telegram.alertas()) == 1


class TestCadencia:
    """Mensaje cada 30 min en sesión; cierre solo en día hábil."""

    def test_un_mensaje_cada_treinta_minutos(self, bot: BotFalso) -> None:
        bot._cmd_seguir(["SOXL"])
        for minuto in range(0, 35, 5):  # 0, 5, ..., 30
            bot._pasada_seguimiento(AHORA + timedelta(minutes=minuto))
        assert len(bot.telegram.resumenes()) == 2

    def test_cada_sesenta_manda_cada_hora(self, bot: BotFalso) -> None:
        bot._cmd_seguir(["SOXL", "cada", "60"])
        for minuto in range(0, 125, 5):  # 0 ... 120
            bot._pasada_seguimiento(AHORA + timedelta(minutes=minuto))
        assert len(bot.telegram.resumenes()) == 3

    def test_solo_alertas_no_manda_periodico_pero_si_la_alerta_y_el_cierre(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        bot._cmd_seguir(["SOXL", "100", "-8", "solo-alertas"])
        for minuto in range(0, 65, 5):
            bot._pasada_seguimiento(AHORA + timedelta(minutes=minuto))
        assert bot.telegram.resumenes() == []
        assert len(bot.telegram.alertas()) == 1  # 32 contra 100
        bot._cierre_seguimiento(AHORA.replace(hour=16, minute=5))
        assert len(bot.telegram.resumenes()) == 1

    def test_el_cierre_sale_en_dia_habil_y_no_en_festivo(self, bot: BotFalso) -> None:
        bot._cmd_seguir(["SOXL"])
        bot._cierre_seguimiento(AHORA.replace(hour=16, minute=5))
        # Jueves 26/11/2026: Acción de Gracias, mercado cerrado.
        bot._cierre_seguimiento(datetime(2026, 11, 26, 16, 5, tzinfo=NY))
        resumenes = bot.telegram.resumenes()
        assert len(resumenes) == 1
        assert "Cierre del seguimiento" in resumenes[0]


# ----------------------------------------------------------------- garantías
ARCHIVOS_PERMITIDOS = {
    "src/analysis/seguimiento.py",
    "src/main.py",
    "src/trading/state_store.py",
}
MARCAS_DE_LA_LISTA = (
    "lista_seguimiento",
    "leer_lista_seguimiento",
    "src.analysis.seguimiento",
    "cripto_seguida",
    "leer_cripto_seguida",
    "import seguimiento",
    "modulo_seguimiento",
)


class TestApartadoDelUniversoMedido:
    """La garantía central: el libro sombra, su gemelo, la reconciliación y los
    ciclos de entrada nunca ven un símbolo seguido (M-10, M-72)."""

    def test_un_simbolo_seguido_no_entra_a_las_listas_del_universo(
        self, config: Any, estado: Any
    ) -> None:
        declarados = list(config.simbolos_declarados())
        habilitados = list(config.simbolos_habilitados())
        estado.guardar_simbolo_seguido("SOXL", mod.SimboloSeguido("SOXL").a_dict())
        estado.guardar_simbolo_seguido("NVDA", mod.SimboloSeguido("NVDA").a_dict())

        assert config.simbolos_declarados() == declarados
        assert config.simbolos_habilitados() == habilitados
        assert "SOXL" not in declarados + habilitados

    def test_solo_main_y_el_estado_conocen_la_lista(self) -> None:
        """Ni el libro sombra, ni el gemelo, ni la reconciliación, ni la
        estrategia, ni los scripts de medición pueden leerla."""
        culpables = []
        for ruta in list((RAIZ / "src").rglob("*.py")) + list((RAIZ / "scripts").rglob("*.py")):
            relativa = ruta.relative_to(RAIZ).as_posix()
            if relativa in ARCHIVOS_PERMITIDOS:
                continue
            texto = ruta.read_text(encoding="utf-8")
            culpables += [f"{relativa}: {m}" for m in MARCAS_DE_LA_LISTA if m in texto]
        assert culpables == []

    def test_el_panorama_y_los_ciclos_de_entrada_de_main_no_la_usan(self) -> None:
        for metodo in (
            TradingBot._enviar_panorama,
            TradingBot._monitorear,
            TradingBot._ciclo_de_entrada,
            TradingBot._enviar_seguimiento,
        ):
            fuente = inspect.getsource(metodo)
            assert not [m for m in MARCAS_DE_LA_LISTA if m in fuente], metodo.__name__

    def test_el_modulo_no_importa_nada_del_bot(self) -> None:
        """Sin importar la estrategia ni el panorama no hay por dónde colarse."""
        arbol = ast.parse((RAIZ / "src/analysis/seguimiento.py").read_text(encoding="utf-8"))
        importados = [
            n.module or "" for n in ast.walk(arbol) if isinstance(n, ast.ImportFrom)
        ] + [a.name for n in ast.walk(arbol) if isinstance(n, ast.Import) for a in n.names]
        assert [m for m in importados if m.startswith("src")] == []


class TestNoTocaNadaMas:
    """Sin IB, sin Claude, sin la estrategia, y sin mover el panorama."""

    def test_la_pasada_no_toca_ib_ni_claude_ni_la_estrategia(self, bot: BotFalso) -> None:
        """Los cuatro son trampas en ``BotFalso``: tocarlos revienta aquí."""
        bot._cmd_seguir(["SOXL", "100", "-8"])
        bot._pasada_seguimiento(AHORA)
        bot._cierre_seguimiento(AHORA.replace(hour=16, minute=5))
        bot._cmd_seguimiento([])
        assert bot.telegram.mensajes

    def test_la_pasada_no_altera_la_huella_ni_el_suelo_del_panorama(
        self, bot: BotFalso, estado: Any
    ) -> None:
        estado.guardar_panorama_enviado("huella-x", {"NVDA": "camino"}, {"NVDA": "k"})
        antes = estado.obtener_panorama_enviado()
        bot._cmd_seguir(["SOXL", "100", "-8"])

        for minuto in range(0, 65, 5):
            bot._pasada_seguimiento(AHORA + timedelta(minutes=minuto))

        assert estado.obtener_panorama_enviado() == antes

    def test_la_tarea_es_propia_y_solo_en_sesion(self, config: Any) -> None:
        """Va fuera de la pasada del panorama, con su propio reloj."""

        class Cualquiera:
            def __init__(self) -> None:
                self.config = config

            def __getattr__(self, nombre: str) -> Any:
                return lambda *a, **k: None

        falso = Cualquiera()
        TradingBot._registrar_tareas(falso)  # type: ignore[arg-type]
        tareas = {t.nombre: t for t in falso.tareas}

        revision = tareas["lista de seguimiento"]
        assert revision.cada_minutos == mod.REVISION_MINUTOS
        assert revision.solo_mercado_abierto
        cierre = tareas["cierre de la lista de seguimiento"]
        assert (cierre.hora.hour, cierre.hora.minute) == (16, 5)


# ---------------------------------------------------------------- ETF apalancados
def metric(alto: float, f_alto: str, bajo: float, f_bajo: str) -> Dict[str, Any]:
    """Respuesta de ``stock/metric`` con los extremos de 52 semanas."""
    return {"metric": {"52WeekHigh": alto, "52WeekHighDate": f_alto,
                       "52WeekLow": bajo, "52WeekLowDate": f_bajo}}


class TestEtfApalancado:
    """SOXL con su gemelo SOXX: arrastre, desfase, escenarios, extremos y reportes."""

    def _pasada(self, bot: BotFalso, cliente: ClienteFalso, momento: datetime,
                soxl: float = 32.0, soxx: float = 250.0, dp_soxl: float = 1.5,
                dp_soxx: float = 0.5) -> None:
        cliente.respuestas["SOXL"] = quote(soxl, momento, dp=dp_soxl)
        cliente.respuestas["SOXX"] = quote(soxx, momento, dp=dp_soxx)
        bot._pasada_seguimiento(momento)

    def test_soxl_toma_soxx_de_gemelo_y_guarda_la_base_del_arrastre(self, bot: BotFalso) -> None:
        respuesta = bot._cmd_seguir(["SOXL", "30"])
        guardado = bot.estado.leer_lista_seguimiento()["SOXL"]
        assert (guardado["gemelo"], guardado["factor"]) == ("SOXX", 3.0)
        assert (guardado["precio_alta"], guardado["gemelo_alta"]) == (32.0, 250.0)
        assert "Gemelo sin apalancar: *SOXX*" in respuesta
        assert "no tu compra" in respuesta

    def test_sin_poder_leer_el_gemelo_el_alta_no_se_guarda(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        del cliente.respuestas["SOXX"]
        respuesta = bot._cmd_seguir(["SOXL"])
        assert "No pude comprobar *SOXX* (gemelo de SOXL)" in respuesta
        assert "SOXL" not in bot.estado.leer_lista_seguimiento()

    def test_cambiar_la_referencia_conserva_la_base_del_arrastre(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        bot._cmd_seguir(["SOXL"])
        cliente.respuestas["SOXL"] = quote(20.0)
        bot._cmd_seguir(["SOXL", "25", "-8"])
        assert bot.estado.leer_lista_seguimiento()["SOXL"]["precio_alta"] == 32.0

    def test_los_umbrales_se_traducen_a_escala_del_sector(self, bot: BotFalso) -> None:
        respuesta = bot._cmd_seguir(["SOXL", "30", "-9", "+15"])
        assert "-9% en el 3× ≈ -3.0% del sector" in respuesta
        assert "+15% en el 3× ≈ +5.0% del sector" in respuesta

    def test_el_desfase_con_el_gemelo_avisa_una_vez_al_dia(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        bot._cmd_seguir(["SOXL"])
        for minuto in (0, 5, 10):  # 1,5 − 3 × (−0,5) = 3 pts
            self._pasada(bot, cliente, AHORA + timedelta(minutes=minuto), dp_soxx=-0.5)
        self._pasada(bot, cliente, AHORA + timedelta(days=1), dp_soxx=-0.5)
        avisos = [m for m in bot.telegram.alertas() if "se separa" in m]
        assert len(avisos) == 2
        assert "+3.00 pts" in avisos[0]

    def test_un_gemelo_viejo_no_es_un_desfase(self, bot: BotFalso, cliente: ClienteFalso) -> None:
        bot._cmd_seguir(["SOXL"])
        cliente.respuestas["SOXL"] = quote(32.0, AHORA, dp=1.5)
        cliente.respuestas["SOXX"] = quote(250.0, AHORA - timedelta(days=1), dp=-3.0)
        bot._pasada_seguimiento(AHORA)
        assert [m for m in bot.telegram.alertas() if "se separa" in m] == []

    def test_el_arrastre_avisa_una_vez_por_escalon(self, bot: BotFalso, cliente: ClienteFalso) -> None:
        bot._cmd_seguir(["SOXL"])  # base 32 / 250
        for i, soxl in enumerate([31.0, 30.4, 30.0, 28.8, 28.0]):  # −3, −5, −6,25, −10, −12,5
            self._pasada(bot, cliente, AHORA + timedelta(minutes=5 * i), soxl=soxl)
        avisos = [m for m in bot.telegram.alertas() if "arrastre" in m]
        assert len(avisos) == 2
        assert "−5 pts" in avisos[0] and "−10 pts" in avisos[1]
        assert "no desde tu compra" in avisos[0]

    def test_si_telegram_falla_el_aviso_de_arrastre_se_reintenta(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        bot._cmd_seguir(["SOXL"])
        bot.telegram.exito = False
        self._pasada(bot, cliente, AHORA, soxl=30.0)
        bot.telegram.exito = True
        self._pasada(bot, cliente, AHORA + timedelta(minutes=5), soxl=30.0)
        assert len([m for m in bot.telegram.alertas() if "arrastre" in m]) == 1

    def test_el_minimo_dudoso_de_soxl_no_avisa_y_se_marca(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        cliente.respuestas["metric:SOXL"] = metric(60.0, "2026-06-22", 24.605, "2026-11-25")
        bot._cmd_seguir(["SOXL"])
        self._pasada(bot, cliente, AHORA, soxl=25.0, soxx=200.0)
        assert [m for m in bot.telegram.alertas() if "52 semanas" in m] == []
        assert "precio erróneo de Finnhub" in bot._cmd_seguimiento([])

    def test_un_extremo_creible_avisa_al_acercarse_una_vez(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        cliente.respuestas["metric:SOXL"] = metric(32.5, "2026-06-22", 20.0, "2026-03-02")
        bot._cmd_seguir(["SOXL"])
        for minuto in (0, 5):
            self._pasada(bot, cliente, AHORA + timedelta(minutes=minuto))
        avisos = [m for m in bot.telegram.alertas() if "cerca del máximo" in m]
        assert len(avisos) == 1
        assert "sin verificar" in avisos[0]

    @pytest.mark.parametrize(
        "valor, fecha, dias, es_maximo, esperado",
        [
            (302.0, "2026-06-22", {}, True, "dudoso (¿split"),
            (24.605, "2026-12-01", {"2026-12-01": [33.0, 24.605, 32.02]}, False, "dudoso (rango"),
            (31.0, "2026-12-01", {"2026-12-01": [33.0, 31.0, 32.0]}, False, "ok"),
            (31.0, "2026-12-02", {}, False, "sin verificar"),
        ],
    )
    def test_juzgar_extremo(
        self, valor: float, fecha: str, dias: Dict[str, List[float]], es_maximo: bool, esperado: str
    ) -> None:
        estado = mod.juzgar_extremo("SOXL", valor, fecha, 32.0, dias, es_maximo)
        assert estado.startswith(esperado)

    def test_reportes_de_componentes_a_tres_dias_y_en_la_vispera(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        cliente.respuestas["reportes:AVGO"] = {
            "earningsCalendar": [{"symbol": "AVGO", "date": "2026-11-27", "hour": "amc"}]
        }
        bot._cmd_seguir(["SOXL", "comp=AVGO,NVDA"])  # NVDA: 403, se dice
        self._pasada(bot, cliente, AHORA)  # martes 24: faltan 3 días
        self._pasada(bot, cliente, AHORA + timedelta(minutes=5))
        jueves = AHORA + timedelta(days=2)  # el miércoles 25 aún hay sesión en medio
        bot.fuente_seguimiento._cache_diaria.clear()
        self._pasada(bot, cliente, jueves)
        self._pasada(bot, cliente, jueves + timedelta(minutes=5))
        avisos = [m for m in bot.telegram.alertas() if "reportes" in m]
        assert len(avisos) == 2
        assert "en 3 días" in avisos[0] and "mañana" in avisos[1]

    def test_sin_calendario_se_dice_que_no_esta_disponible(self, bot: BotFalso) -> None:
        bot._cmd_seguir(["SOXL", "comp=NVDA"])
        assert "calendario no disponible" in bot._cmd_seguimiento([])

    def test_el_cierre_cuenta_la_sesion_una_vez_y_da_escenarios_en_dinero(
        self, bot: BotFalso
    ) -> None:
        bot.tc.respuesta = bce(20.0)
        bot._cmd_seguir(["SOXL", "620", "MXN", "x2"])
        cierre = AHORA.replace(hour=16, minute=5)
        bot.fuente_seguimiento.cliente.respuestas["SOXL"] = quote(32.0, cierre)
        bot.fuente_seguimiento.cliente.respuestas["SOXX"] = quote(250.0, cierre, dp=0.5)
        bot._cierre_seguimiento(cierre)
        bot._cierre_seguimiento(cierre + timedelta(minutes=1))
        guardado = bot.estado.leer_lista_seguimiento()["SOXL"]
        assert guardado["sesiones"] == 1
        assert guardado["dias"]["2026-11-24"][2] == 32.0
        texto = bot.telegram.resumenes()[-1]
        assert "sector -10% ⇒ -30.00% ≈ 22.40 USD · x2: -19.20 USD ≈ -384 MXN" in texto
        assert "arrastre del 3× desde el alta: +0.00 pts" in texto

    def test_con_dato_viejo_se_muestra_pero_no_avisa(
        self, bot: BotFalso, cliente: ClienteFalso
    ) -> None:
        cliente.respuestas["metric:SOXL"] = metric(32.5, "2026-06-22", 20.0, "2026-03-02")
        bot._cmd_seguir(["SOXL"])
        viejo = AHORA - timedelta(hours=3)
        cliente.respuestas["SOXL"] = quote(28.0, viejo)  # −12,5% contra la base: escalón 10
        cliente.respuestas["SOXX"] = quote(250.0, viejo, dp=0.5)
        bot._pasada_seguimiento(AHORA)
        assert bot.telegram.alertas() == []
        assert "arrastre" in bot._cmd_seguimiento([])

    def test_un_soxl_de_la_version_anterior_toma_la_base_al_volver_a_darlo_de_alta(
        self, bot: BotFalso
    ) -> None:
        """El SOXL del usuario se guardó el 25/11 sin gemelo ni fecha de alta."""
        bot.estado.guardar_simbolo_seguido(
            "SOXL", {"referencia": 620.0, "moneda": "MXN", "baja_pct": -8.0, "sube_pct": None,
                     "zona_alerta": "dentro"}
        )
        bot._cmd_seguir(["SOXL", "620", "MXN", "-8"])
        guardado = bot.estado.leer_lista_seguimiento()["SOXL"]
        assert (guardado["precio_alta"], guardado["gemelo_alta"]) == (32.0, 250.0)
        assert guardado["alta_en"] is not None


class TestLaAyudaDiceCadaComando:
    """``/ayuda`` se separaba en silencio de los comandos: ``/seguimiento`` iba
    escondido al final de la línea de ``/dejar`` (visto el 13/12/2026)."""

    def _ayuda(self) -> str:
        from src.notifications.telegram import TelegramNotifier

        return TelegramNotifier.texto_ayuda(None)  # type: ignore[arg-type]

    def test_cada_comando_registrado_abre_su_propia_linea_en_la_ayuda(self) -> None:
        class Cualquiera:
            def __getattr__(self, nombre: str) -> Any:
                return lambda *a, **k: None

        comandos = set(TradingBot._construir_manejadores(Cualquiera())) - {"ayuda", "start"}  # type: ignore[arg-type]
        inicios = {linea.split("`")[1].split()[0] for linea in self._ayuda().splitlines()
                   if linea.startswith("`/")}
        assert {f"/{c}" for c in comandos} - inicios == set()


# ---------------------------------------------------------------------- cripto
# Valores de ejemplo (no son compras reales).
COSTO_BTC = "1859.30"
CANTIDAD_BTC = "x0.002"


class TestCripto:
    """BTC y ETH en el exchange de cripto: avisos en pesos 24/7, una vez por cruce."""

    def _pasadas(self, bot: BotFalso, precios: List[Optional[float]],
                 inicio: datetime = AHORA) -> None:
        for i, precio in enumerate(precios):
            momento = inicio + timedelta(minutes=5 * i)
            if precio is None:
                bot.exchange_cripto.libros["btc_mxn"] = Exception("caído")
            else:
                bot.exchange_cripto.poner("btc_mxn", precio, momento)
            bot._pasada_cripto(momento)

    def test_parseo_del_ejemplo(self) -> None:
        c = mod.parsear_cripto(["btc/mxn", "1,859.30", "x0.002", "-200", "+300"])
        assert (c.simbolo, c.costo_mxn, c.cantidad, c.pierde_mxn, c.gana_mxn) == (
            "BTC", 1859.30, 0.002, 200.0, 300.0
        )

    @pytest.mark.parametrize("args", [["BTC", "-200"], ["BTC", "1859.30"], ["BTC", "x0"]])
    def test_avisos_sin_costo_o_cantidad_se_rechazan(self, args: List[str]) -> None:
        with pytest.raises(ValueError):
            mod.parsear_cripto(args)

    def test_alta_muestra_el_resultado_en_pesos(self, bot: BotFalso) -> None:
        respuesta = bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC, "-200"])
        assert "1,890.90 MXN" in respuesta  # 0,002 × 945.450
        assert "+31.60 MXN" in respuesta
        assert "BTC" in bot.estado.leer_cripto_seguida()

    def test_un_libro_que_exchange_cripto_no_tiene_no_se_guarda(self, bot: BotFalso) -> None:
        assert "exchange de cripto no tiene *ZZZ/MXN*" in bot._cmd_cripto(["ZZZ"])
        assert bot.estado.leer_cripto_seguida() == {}

    def test_sin_poder_preguntar_no_se_guarda_y_no_dice_que_no_existe(self, bot: BotFalso) -> None:
        bot.exchange_cripto.libros["btc_mxn"] = Exception("timeout")
        respuesta = bot._cmd_cripto(["BTC"])
        assert "No pude comprobar" in respuesta and "no tiene" not in respuesta
        assert bot.estado.leer_cripto_seguida() == {}

    def test_aviso_de_perdida_en_pesos_una_vez_por_cruce(self, bot: BotFalso) -> None:
        bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC, "-200", "+300"])
        # 830.000 × 0,002 = 1.660 ⇒ −199,30 (dentro); 829.000 ⇒ −201,3 (bajo)
        self._pasadas(bot, [830000, 829000, 800000, 900000, 820000, 1120000])
        alertas = bot.telegram.alertas()
        assert len(alertas) == 3
        assert "pierde 200 MXN" in alertas[0] and "pierde 200 MXN" in alertas[1]
        assert "gana 300 MXN" in alertas[2]

    def test_un_ticker_viejo_no_avisa_ni_rearma(self, bot: BotFalso) -> None:
        bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC, "-200"])
        bot.exchange_cripto.poner("btc_mxn", 700000, AHORA - timedelta(hours=1))
        bot._pasada_cripto(AHORA)
        assert bot.telegram.alertas() == []
        assert bot.estado.leer_cripto_seguida()["BTC"]["zona_alerta"] is None

    def test_sin_dato_no_rearma(self, bot: BotFalso) -> None:
        bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC, "-200"])
        self._pasadas(bot, [800000, None, 790000])
        assert len(bot.telegram.alertas()) == 1

    def test_si_telegram_falla_el_aviso_se_reintenta(self, bot: BotFalso) -> None:
        bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC, "-200"])
        bot.telegram.exito = False
        self._pasadas(bot, [800000])
        bot.telegram.exito = True
        self._pasadas(bot, [790000], AHORA + timedelta(minutes=5))
        assert len(bot.telegram.alertas()) == 1

    def test_avisa_en_fin_de_semana(self, bot: BotFalso) -> None:
        bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC, "-200"])
        sabado = datetime(2026, 11, 28, 3, 0, tzinfo=NY)
        self._pasadas(bot, [800000], sabado)
        assert len(bot.telegram.alertas()) == 1

    def test_el_resumen_y_la_lista(self, bot: BotFalso) -> None:
        assert "No sigues ninguna cripto" in bot._cmd_cripto([])
        bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC])
        bot._cmd_cripto(["ETH", "400.00", "x0.01350000"])
        bot._resumen_cripto(AHORA)
        texto = bot.telegram.mensajes[-1]
        assert texto.startswith("🪙") and "BTC/MXN" in texto and "ETH/MXN" in texto
        assert "no descuenta la comisión" in texto
        assert "Dejé de seguir *ETH/MXN*" in bot._cmd_cripto(["ETH", "off"])

    def test_las_tareas_corren_24_7_y_el_resumen_dos_veces(self, config: Any) -> None:
        class Cualquiera:
            def __init__(self) -> None:
                self.config = config

            def __getattr__(self, nombre: str) -> Any:
                return lambda *a, **k: None

        falso = Cualquiera()
        TradingBot._registrar_tareas(falso)  # type: ignore[arg-type]
        tareas = {t.nombre: t for t in falso.tareas}
        alertas = tareas["alertas de cripto"]
        assert alertas.cada_minutos == mod.REVISION_MINUTOS
        assert not alertas.solo_mercado_abierto and alertas.dias_semana is None
        horas = sorted((t.hora.hour, t.hora.minute) for n, t in tareas.items()
                       if n.startswith("resumen de cripto"))
        assert horas == [(9, 0), (21, 0)]

    def test_la_pasada_cripto_no_toca_ib_ni_claude_ni_el_panorama(
        self, bot: BotFalso, estado: Any
    ) -> None:
        estado.guardar_panorama_enviado("huella-x", {"NVDA": "camino"}, {"NVDA": "k"})
        antes = estado.obtener_panorama_enviado()
        bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC, "-200"])
        self._pasadas(bot, [800000, 900000])
        bot._resumen_cripto(AHORA)
        assert estado.obtener_panorama_enviado() == antes

    def test_la_pasada_no_propone_un_aviso_ya_dado(self, bot: BotFalso) -> None:
        """Sin depender del filtro de ``main``: quedarse en "bajo" no es un cruce."""
        lista = {"BTC": {"costo_mxn": 1859.30, "cantidad": 0.002, "pierde_mxn": 200.0,
                         "zona_alerta": "bajo"}}
        bot.exchange_cripto.poner("btc_mxn", 800000)
        resultado = mod.hacer_pasada_cripto(lista, bot.fuente_cripto, AHORA, NY)
        assert resultado.alertas == []
        lista["BTC"]["zona_alerta"] = "dentro"
        assert len(mod.hacer_pasada_cripto(lista, bot.fuente_cripto, AHORA, NY).alertas) == 1

    def test_seguimiento_muestra_tambien_las_cripto(self, bot: BotFalso) -> None:
        """El 13/12 el usuario buscó sus cripto en ``/seguimiento`` y no estaban."""
        bot._cmd_cripto(["BTC", COSTO_BTC, CANTIDAD_BTC])
        solo_cripto = bot._cmd_seguimiento([])
        assert "BTC/MXN" in solo_cripto and "No sigues" not in solo_cripto
        bot._cmd_seguir(["SOXL"])
        juntos = bot._cmd_seguimiento([])
        assert "*SOXL*" in juntos and "BTC/MXN" in juntos
