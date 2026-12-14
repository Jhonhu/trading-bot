"""Pruebas del envío del panorama: cuándo habla el bot y cuándo se calla.

Es la parte del diseño que decide si la función sirve o estorba. Un panorama
cada 30 minutos entre apertura y cierre son 13 mensajes al día y 65 a la
semana; a la tercera semana el usuario deja de abrirlos y la función que se
construyó para darle visibilidad acaba quitándosela.

Por eso el bot calcula siempre y envía solo cuando cambia algo discreto. Lo que
se comprueba aquí:

* que un cambio de precio, por grande que sea, no genera mensaje;
* que un cambio de tramo, de confluencia o de halt sí lo genera;
* que un envío fallido NO se registra como enviado, para que el aviso no se
  pierda en silencio;
* que el panorama se calcula aunque no haya ninguna posición abierta, que era
  justamente el caso en que el bot se quedaba mudo.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List, Optional

import pytest

from src.analysis.panorama import FilaPanorama, Panorama, Zona
from src.main import TradingBot


class TelegramFalso:
    """Doble del notificador que solo apunta lo que se le pidió enviar."""

    def __init__(self, exito: bool = True) -> None:
        """Inicializa el doble.

        Args:
            exito: Qué devolverá ``enviar_panorama``.
        """
        self.exito = exito
        self.panoramas: List[Panorama] = []
        self.mensajes: List[str] = []

    def enviar_panorama(self, panorama: Panorama, max_candidatos: int = 6) -> bool:
        """Registra el panorama y devuelve el éxito configurado."""
        self.panoramas.append(panorama)
        return self.exito

    def enviar(self, mensaje: str, critica: bool = False) -> bool:
        """Registra un mensaje suelto."""
        self.mensajes.append(mensaje)
        return True

    def formatear_fila_panorama(self, fila: FilaPanorama, momento: Any) -> str:
        """Marca reconocible de la fila de un símbolo seguido."""
        return f"SEGUIMIENTO {fila.simbolo}"


class EstrategiaFalsa:
    """Doble que devuelve un panorama fijo y recuerda con qué zonas se le llamó."""

    def __init__(self, panorama: Panorama) -> None:
        """Inicializa el doble."""
        self.panorama = panorama
        self.zonas_recibidas: List[Dict[str, Zona]] = []

    def construir_panorama(
        self,
        resumen_cuenta: Any,
        zonas_conocidas: Optional[Dict[str, Zona]] = None,
        posiciones: Optional[Dict[str, Any]] = None,
    ) -> Panorama:
        """Registra las zonas previas recibidas y devuelve el panorama fijo."""
        self.zonas_recibidas.append(dict(zonas_conocidas or {}))
        return self.panorama


class ConfigFalsa:
    """Doble mínimo con el bloque de configuración del panorama."""

    def __init__(self, **ajustes: Any) -> None:
        """Inicializa el doble con los ajustes indicados."""
        base = {
            "enabled": True,
            "send_only_on_change": True,
            "max_candidates_shown": 6,
            # Cero por defecto en los tests: el suelo tiene su propia clase y
            # dejarlo activo aquí haría que las demás pruebas midieran dos cosas.
            "min_minutes_between_sends": 0,
        }
        base.update(ajustes)
        self.risk = {"panorama": base}
        # La pasada anota su hora de mercado para `/panorama SIMBOLO`.
        from zoneinfo import ZoneInfo

        self.market_timezone = ZoneInfo("America/New_York")


class BotFalso:
    """Lo mínimo que necesita ``TradingBot._enviar_panorama``.

    Se usa el método real sobre este objeto en vez de construir un
    ``TradingBot`` entero: montar el bot completo exigiría conexión, estado en
    disco y los seis servicios, y ninguno de ellos participa en la decisión que
    se está probando.
    """

    def __init__(self, panorama: Panorama, estado: Any, **ajustes: Any) -> None:
        """Inicializa el doble."""
        self.config = ConfigFalsa(**ajustes)
        self.strategy = EstrategiaFalsa(panorama)
        self.telegram = TelegramFalso()
        self.estado = estado
        self._simbolos_seguidos: set = set()
        self._ultimo_panorama: Optional[Panorama] = None
        self._ultimo_panorama_en: Any = None

    def enviar_panorama(self) -> None:
        """Invoca el método real de ``TradingBot`` sobre este doble."""
        self._enviar_panorama(None)

    # Los métodos reales, atados a la clase para que `_monitorear` también los
    # encuentre cuando se le invoque sobre este doble.
    _enviar_panorama = TradingBot._enviar_panorama
    _cadencia_permite_enviar = TradingBot._cadencia_permite_enviar
    _enviar_seguimiento = TradingBot._enviar_seguimiento


def fila(**cambios: Any) -> FilaPanorama:
    """Construye una fila de candidato con valores por defecto razonables."""
    base = dict(
        simbolo="NVDA",
        precio=120.0,
        confluencia=4,
        confluencia_minima=3,
        califica=True,
        stop=110.0,
        target=150.0,
        zona=Zona.CAMINO,
        pct_al_stop=-0.0833,
        pct_al_target=0.25,
        cantidad=100,
        riesgo_usd=1_000.0,
        capital_usd=12_000.0,
    )
    base.update(cambios)
    return FilaPanorama(**base)


class TestSoloHablaCuandoCambiaAlgo:
    """El criterio que separa una función útil de 65 notificaciones semanales."""

    def test_el_primer_panorama_siempre_se_envia(self, estado: Any) -> None:
        """Sin nada con lo que comparar, callarse sería suponer que nada cambió."""
        bot = BotFalso(Panorama(filas=[fila()]), estado)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_el_mismo_panorama_no_se_repite(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado)

        bot.enviar_panorama()
        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_un_cambio_de_precio_no_genera_mensaje(self, estado: Any) -> None:
        """Es la propiedad central: el precio cambia siempre.

        Si esta prueba se pone roja, el bot pasa a mandar un mensaje cada
        30 minutos y la función se vuelve ruido.
        """
        bot = BotFalso(Panorama(filas=[fila(precio=120.0)]), estado)
        bot.enviar_panorama()

        bot.strategy.panorama = Panorama(filas=[fila(precio=137.5)])
        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_un_cambio_de_tramo_si_genera_mensaje(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila(zona=Zona.CAMINO)]), estado)
        bot.enviar_panorama()

        bot.strategy.panorama = Panorama(filas=[fila(zona=Zona.JUNTO_AL_STOP)])
        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 2

    def test_dejar_de_calificar_si_genera_mensaje(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila(califica=True, confluencia=4)]), estado)
        bot.enviar_panorama()

        bot.strategy.panorama = Panorama(filas=[fila(califica=False, confluencia=2)])
        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 2

    def test_con_send_only_on_change_apagado_se_envia_siempre(self, estado: Any) -> None:
        """La cadencia fija sigue disponible para quien la quiera."""
        bot = BotFalso(Panorama(filas=[fila()]), estado, send_only_on_change=False)

        bot.enviar_panorama()
        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 2

    def test_deshabilitado_no_calcula_ni_envia(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado, enabled=False)

        bot.enviar_panorama()

        assert bot.telegram.panoramas == []
        assert bot.strategy.zonas_recibidas == []


class TestElPanoramaCorreAunqueNoHayaPosiciones:
    """El hueco concreto que motivó todo esto.

    ``monitorear_posiciones`` sale con ``{"monitoreado": False}`` en cuanto la
    cartera está vacía, y ``_monitorear`` salía ahí mismo. Resultado: la tarea
    de cada 30 minutos existía, corría, y no decía absolutamente nada — solo
    hablaba cuando decidía gastar en Claude.
    """

    class IBFalsoMinimo:
        """Doble que solo sabe dar un resumen de cuenta."""

        def obtener_resumen_cuenta(self) -> None:
            """Devuelve ``None``; el panorama lo acepta."""
            return None

    class EstrategiaSinPosiciones(EstrategiaFalsa):
        """Doble cuya cartera está vacía."""

        def monitorear_posiciones(self, resumen_cuenta: Any) -> Dict[str, Any]:
            """Reproduce la salida temprana real."""
            return {"monitoreado": False, "motivo": "No hay posiciones abiertas."}

    def test_sin_posiciones_el_bot_sigue_mandando_el_panorama(
        self, estado: Any
    ) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        bot.strategy = self.EstrategiaSinPosiciones(Panorama(filas=[fila()]))
        bot.ib = self.IBFalsoMinimo()

        TradingBot._monitorear(bot)

        assert len(bot.telegram.panoramas) == 1, (
            "Con la cartera vacía el bot volvió a quedarse mudo: es exactamente "
            "el hueco que el panorama vino a tapar."
        )


def ultimo_log(caplog: pytest.LogCaptureFixture, texto: str) -> str:
    """Devuelve el ÚLTIMO mensaje capturado que contenga `texto`.

    El último y no el primero: varias de estas pruebas envían dos panoramas para
    comparar el segundo con el primero, y `next()` devolvía el del primero.

    Args:
        caplog: Fixture de captura de logs.
        texto: Subcadena a buscar.

    Returns:
        El mensaje.
    """
    coincidencias = [mensaje for mensaje in caplog.messages if texto in mensaje]
    assert coincidencias, f"Ningún log contiene {texto!r}. Capturados: {caplog.messages}"
    return coincidencias[-1]


class TestElLogDejaSeguirElDia:
    """El envío tiene que dejar rastro, no solo el silencio.

    El 29/09/2026 el panorama corrió todo el día y el log solo tenía tres líneas,
    todas de "sin cambios". Los envíos no escribían nada, así que el día era
    ilegible: la única pista de que hubo uno fue que la huella de una línea no
    coincidía con la anterior. Estas pruebas fijan que eso no vuelva a pasar.
    """

    def test_un_envio_deja_rastro_en_el_log(
        self, estado: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado)

        with caplog.at_level("INFO"):
            bot.enviar_panorama()

        texto = caplog.text
        assert "Panorama CAMBIÓ" in texto
        assert "Panorama ENVIADO" in texto

    def test_el_log_del_cambio_lleva_las_dos_huellas(
        self, estado: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Sin la vieja no se puede reconstruir la secuencia del día."""
        bot = BotFalso(Panorama(filas=[fila(zona=Zona.CAMINO)]), estado)
        bot.enviar_panorama()
        primera = estado.obtener_panorama_enviado()["huella"]

        bot.strategy.panorama = Panorama(filas=[fila(zona=Zona.JUNTO_AL_STOP)])
        with caplog.at_level("INFO"):
            bot.enviar_panorama()

        segunda = estado.obtener_panorama_enviado()["huella"]
        assert f"{primera} -> {segunda}" in caplog.text

    def test_se_registra_la_duracion_de_la_pasada(
        self, estado: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """La pasada consulta 16 símbolos y bloquea el único hilo de tareas.

        Sin este número no hay forma de saber si el timeout aprieta.
        """
        bot = BotFalso(Panorama(filas=[fila()]), estado)

        with caplog.at_level("INFO"):
            bot.enviar_panorama()
            bot.enviar_panorama()  # la segunda sale por "sin cambios"

        import re

        # La duración tiene que estar en LAS DOS líneas: una pasada que se calla
        # también consulta los 16 símbolos y también bloquea el hilo.
        cambio = ultimo_log(caplog, "CAMBIÓ")
        silencio = ultimo_log(caplog, "sin cambios")
        assert re.search(r"candidatos, \d+\.\d+s", cambio), cambio
        assert re.search(r"candidatos, \d+\.\d+s", silencio), silencio


class TestElLogDiceQueCambio:
    """Una huella es un hash: dice que algo cambió, nunca qué.

    El 29/09/2026 el panorama se envió en 10 de 13 pasadas y no había forma de
    saber qué campo se movía. Para una función cuyo trabajo entero es detectar
    cambios, eso es lo único que el log tiene que decir.
    """

    def test_el_log_nombra_el_simbolo_y_el_campo_que_cambio(
        self, estado: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        bot = BotFalso(Panorama(filas=[fila(califica=True)]), estado)
        bot.enviar_panorama()

        bot.strategy.panorama = Panorama(filas=[fila(califica=False)])
        caplog.clear()
        with caplog.at_level("INFO"):
            bot.enviar_panorama()

        cambio = ultimo_log(caplog, "CAMBIÓ")
        assert "NVDA" in cambio
        assert "califica=si" in cambio
        assert "califica=no" in cambio

    def test_un_simbolo_nuevo_se_marca_como_nuevo(
        self, estado: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Ampliar el universo no debe leerse como un cambio de estado."""
        bot = BotFalso(Panorama(filas=[fila(simbolo="NVDA")]), estado)
        bot.enviar_panorama()

        bot.strategy.panorama = Panorama(
            filas=[fila(simbolo="NVDA"), fila(simbolo="AMD")]
        )
        caplog.clear()
        with caplog.at_level("INFO"):
            bot.enviar_panorama()

        cambio = ultimo_log(caplog, "CAMBIÓ")
        assert "AMD: [(nuevo)]" in cambio
        assert "NVDA" not in cambio.split("Cambios:")[1]

    def test_las_claves_se_guardan_para_la_comparacion_siguiente(
        self, estado: Any
    ) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        bot.enviar_panorama()

        guardado = estado.obtener_panorama_enviado()
        assert "NVDA" in guardado["claves"]
        assert "califica=si" in guardado["claves"]["NVDA"]


class TestSueloDeCadencia:
    """La red que acota el daño mientras no se sepa qué campo se mueve."""

    @staticmethod
    def _con_envio_hace(estado: Any, minutos: float, clave_distinta: bool = True) -> None:
        """Deja el estado como si se hubiera enviado hace N minutos."""
        from src.timeutils import a_iso_utc, ahora_utc

        datos = estado.snapshot()
        datos["panorama_enviado"] = {
            "huella": "huella_vieja" if clave_distinta else "",
            "zonas": {},
            "claves": {},
            "enviado_utc": a_iso_utc(ahora_utc() - timedelta(minutes=minutos)),
        }
        estado._escribir_bruto(datos)

    def test_un_cambio_dentro_del_suelo_se_frena(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado, min_minutes_between_sends=90)
        self._con_envio_hace(estado, 30)

        bot.enviar_panorama()

        assert bot.telegram.panoramas == []

    def test_pasado_el_suelo_se_envia(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado, min_minutes_between_sends=90)
        self._con_envio_hace(estado, 120)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    @pytest.mark.parametrize("zona", [Zona.JUNTO_AL_STOP, Zona.BAJO_EL_STOP])
    def test_una_posicion_junto_al_stop_exime_el_suelo(
        self, estado: Any, zona: Zona
    ) -> None:
        """Retrasar este aviso cuesta dinero.

        El suelo protege de la molestia, nunca de la pérdida: si esta prueba se
        pone roja, el bot puede callarse mientras una posición toca el stop.
        """
        en_peligro = fila(hay_posicion=True, cantidad_abierta=100, zona=zona)
        bot = BotFalso(Panorama(filas=[en_peligro]), estado, min_minutes_between_sends=90)
        self._con_envio_hace(estado, 5)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_una_posicion_sin_precio_exime_el_suelo(self, estado: Any) -> None:
        """EL ESTADO QUE DESARMABA LA ALARMA ERA EL ALARMANTE (21/10/2026).

        La zona se calcula desde el precio, así que sin precio la fila sale de
        `posiciones_en_peligro` y la exención de arriba **no puede dispararse**.
        Medido con una sonda: la misma posición con stop 110 y precio 111 daba
        `zona=JUNTO_AL_STOP` y `en_peligro=[NVDA]`; sin precio daba `zona=None`
        y `en_peligro=[]`.

        Lo encontró un hueco real de datos: siete `No se pudo calificar el
        contrato de MSFT` el 21/10/2026, sobre el único símbolo con posición
        abierta — que por eso mismo era el único consultado cada ~30 s.

        Si esta prueba se pone roja, el bot vuelve a callarse durante un hueco
        de datos sobre una posición viva, que es cuando menos se sabe de ella.
        """
        ciega = fila(hay_posicion=True, cantidad_abierta=100, precio=None, zona=None)
        bot = BotFalso(Panorama(filas=[ciega]), estado, min_minutes_between_sends=90)
        self._con_envio_hace(estado, 5)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_un_candidato_sin_precio_NO_exime_el_suelo(self, estado: Any) -> None:
        """LA DISCRIMINACIÓN, y es lo que hace util la exencion anterior.

        Sin esta prueba, hacer que *cualquier* hueco de datos eximiera dejaría
        verde la de arriba y el suelo de cadencia no frenaría nada — justo el
        defecto que el suelo existe para evitar, y que ya ocurrió el 29/09/2026
        cuando la huella cambió en 10 de 13 pasadas.

        Desde el 20/10/2026 el panorama vigila 16 símbolos y el bot opera 8, así
        que la mayoría de las filas no tienen posición: un hueco en cualquiera
        de ellas no tiene nada que proteger.
        """
        bot = BotFalso(
            Panorama(filas=[fila(hay_posicion=False, precio=None, zona=None)]),
            estado,
            min_minutes_between_sends=90,
        )
        self._con_envio_hace(estado, 5)

        bot.enviar_panorama()

        assert bot.telegram.panoramas == []

    def test_abrir_una_posicion_exime_el_suelo(self, estado: Any) -> None:
        """Lo que el suelo de 90 minutos retrasó el 01/10/2026.

        Se abrieron posiciones en MSFT y NVDA y el aviso esperó dos pasadas. Es
        el hecho más importante que el panorama puede reportar.
        """
        bot = BotFalso(
            Panorama(filas=[fila(hay_posicion=True, cantidad_abierta=100, zona=Zona.CAMINO)]),
            estado,
            min_minutes_between_sends=45,
        )
        self._con_envio_hace(estado, 5)
        # El estado previo tenía el símbolo SIN posición: es la transición.
        datos = estado.snapshot()
        datos["panorama_enviado"]["claves"] = {
            "NVDA": "califica=si posicion=no halted=no bloqueo=no zona=ninguna"
        }
        estado._escribir_bruto(datos)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_cerrar_una_posicion_tambien_exime(self, estado: Any) -> None:
        bot = BotFalso(
            Panorama(filas=[fila(hay_posicion=False)]), estado, min_minutes_between_sends=45
        )
        self._con_envio_hace(estado, 5)
        datos = estado.snapshot()
        datos["panorama_enviado"]["claves"] = {
            "NVDA": "califica=si posicion=si halted=no bloqueo=no zona=camino"
        }
        estado._escribir_bruto(datos)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_un_simbolo_nuevo_no_cuenta_como_cambio_de_cartera(
        self, estado: Any
    ) -> None:
        """En el primer panorama todo sería "nuevo" y la exención no significaría nada."""
        bot = BotFalso(
            Panorama(filas=[fila(hay_posicion=True, cantidad_abierta=100, zona=Zona.CAMINO)]),
            estado,
            min_minutes_between_sends=45,
        )
        self._con_envio_hace(estado, 5)  # sin claves previas

        bot.enviar_panorama()

        assert bot.telegram.panoramas == []

    def test_un_candidato_no_exime_el_suelo(self, estado: Any) -> None:
        """Una compra que no se hace hoy se puede hacer mañana."""
        bot = BotFalso(
            Panorama(filas=[fila(zona=None)]), estado, min_minutes_between_sends=90
        )
        self._con_envio_hace(estado, 5)

        bot.enviar_panorama()

        assert bot.telegram.panoramas == []

    def test_frenar_no_actualiza_el_estado(self, estado: Any) -> None:
        """El cambio sigue pendiente de contar, no se pierde.

        Si al frenar se guardara la huella nueva, el cambio quedaría marcado
        como avisado sin que el usuario lo hubiera visto nunca.
        """
        bot = BotFalso(Panorama(filas=[fila()]), estado, min_minutes_between_sends=90)
        self._con_envio_hace(estado, 30)

        bot.enviar_panorama()
        assert estado.obtener_panorama_enviado()["huella"] == "huella_vieja"

        # Pasado el suelo, el cambio pendiente se envía en lugar de haberse
        # perdido en el freno.
        self._con_envio_hace(estado, 120)
        bot.enviar_panorama()
        assert len(bot.telegram.panoramas) == 1

    def test_con_el_suelo_en_cero_no_frena_nada(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado, min_minutes_between_sends=0)
        self._con_envio_hace(estado, 1)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1


class TestPersistencia:
    """Lo que sobrevive a un reinicio, y lo que no debe sobrevivir a un fallo."""

    def test_un_envio_fallido_no_se_registra_como_enviado(self, estado: Any) -> None:
        """Si se registrara, el aviso se perdería hasta el cambio siguiente."""
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        bot.telegram.exito = False

        bot.enviar_panorama()
        bot.telegram.exito = True
        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 2
        assert estado.obtener_panorama_enviado()["huella"]

    def test_las_zonas_enviadas_alimentan_la_histeresis_siguiente(
        self, estado: Any
    ) -> None:
        """Sin esto, tras un reinicio se perdería la memoria de los tramos."""
        bot = BotFalso(Panorama(filas=[fila(zona=Zona.JUNTO_AL_TARGET)]), estado)
        bot.enviar_panorama()

        otro = BotFalso(Panorama(filas=[fila(zona=Zona.JUNTO_AL_TARGET)]), estado)
        otro.enviar_panorama()

        assert otro.strategy.zonas_recibidas[0] == {"NVDA": Zona.JUNTO_AL_TARGET}

    def test_una_zona_desconocida_se_ignora_sin_reventar(self, estado: Any) -> None:
        """Perder la histéresis cuesta un mensaje; una excepción cuesta el panorama."""
        estado.guardar_panorama_enviado("abc123", {"NVDA": "zona_que_ya_no_existe"})
        bot = BotFalso(Panorama(filas=[fila()]), estado)

        bot.enviar_panorama()

        assert bot.strategy.zonas_recibidas[0] == {}
        assert len(bot.telegram.panoramas) == 1

    def test_un_panorama_vacio_no_se_envia_ni_se_registra(self, estado: Any) -> None:
        """Durante una pausa no hay nada que contar, y el estado previo se conserva."""
        bot = BotFalso(Panorama(filas=[], motivo="Pausa manual activa."), estado)

        bot.enviar_panorama()

        assert bot.telegram.panoramas == []
        assert estado.obtener_panorama_enviado() == {}


class TestMensaje:
    """El formato tiene que decir las dos cosas que el usuario pidió: USD y %."""

    @pytest.fixture
    def telegram_real(self, config: Any) -> Any:
        """Notificador real, sin red: solo se usa el formateador."""
        from src.notifications.telegram import TelegramNotifier

        return TelegramNotifier(config)

    def test_un_candidato_muestra_dolares_y_porcentajes(self, telegram_real: Any) -> None:
        mensaje = telegram_real.formatear_panorama(Panorama(filas=[fila()]))

        assert "NVDA" in mensaje
        assert "$12,000.00" in mensaje  # capital comprometido
        assert "$1,000.00" in mensaje  # riesgo
        assert "100 acciones" in mensaje
        assert "-8.33%" in mensaje  # 110 desde 120
        assert "+25.00%" in mensaje  # 150 desde 120

    def test_una_posicion_abierta_muestra_pnl_y_distancias(
        self, telegram_real: Any
    ) -> None:
        abierta = fila(
            hay_posicion=True,
            cantidad_abierta=100,
            precio_entrada=115.0,
            pnl_usd=500.0,
            pnl_pct=0.0435,
            pct_al_stop=-0.0833,
            pct_al_target=0.25,
        )
        mensaje = telegram_real.formatear_panorama(Panorama(filas=[abierta]))

        assert "Posiciones abiertas" in mensaje
        assert "+500.00 USD" in mensaje
        assert "+4.35%" in mensaje

    def test_un_candidato_no_se_anuncia_como_comprable_sin_claude(
        self, telegram_real: Any
    ) -> None:
        """El panorama es mecánico; la entrada pasa además por Claude (M-10).

        Con "Comprables ahora" el usuario leía una promesa que /reanalizar
        después no cumplía: 8 de 9 reanálisis del 09-16/11 salieron ESPERAR.
        """
        mensaje = telegram_real.formatear_panorama(Panorama(filas=[fila()]))

        assert "comprable" not in mensaje.lower()
        assert "Candidatos" in mensaje
        assert "aprobación de Claude" in mensaje

    def test_el_mensaje_advierte_que_la_senal_es_diaria(self, telegram_real: Any) -> None:
        """Sin esta línea, el usuario leería 13 mensajes al día como 13 señales.

        La confluencia se calcula sobre velas diarias y apenas se mueve durante
        la sesión: lo que cambia cada media hora son las cifras de precio.
        """
        mensaje = telegram_real.formatear_panorama(Panorama(filas=[fila()]))

        assert "diarias" in mensaje

    def test_el_mensaje_advierte_que_el_tamano_es_un_techo(
        self, telegram_real: Any
    ) -> None:
        """El panorama dimensiona sin factor de correlación; el ciclo real no."""
        mensaje = telegram_real.formatear_panorama(Panorama(filas=[fila()]))

        assert "correlación" in mensaje

    def test_un_bloqueo_de_riesgo_se_explica_en_vez_de_desaparecer(
        self, telegram_real: Any
    ) -> None:
        """Un símbolo que califica pero no se puede comprar es información."""
        bloqueado = fila(bloqueo="Tope de 8 posiciones simultáneas alcanzado.")
        mensaje = telegram_real.formatear_panorama(Panorama(filas=[bloqueado]))

        assert "Tope de 8 posiciones simultáneas alcanzado." in mensaje

    def test_sin_candidatos_ni_posiciones_lo_dice(self, telegram_real: Any) -> None:
        """Callarse se leería como un fallo del bot, no como 'no hay nada'."""
        mensaje = telegram_real.formatear_panorama(
            Panorama(filas=[fila(califica=False, confluencia=1, cantidad=0)])
        )

        assert "Ningún símbolo alcanza la confluencia mínima" in mensaje

    def test_los_candidatos_se_recortan_con_aviso(self, telegram_real: Any) -> None:
        filas = [fila(simbolo=f"S{i}", confluencia=5 - (i % 3)) for i in range(9)]
        mensaje = telegram_real.formatear_panorama(Panorama(filas=filas), max_candidatos=4)

        assert "y 5 más" in mensaje


class TestElLatidoDeUrgencia:
    """La urgencia atraviesa "nada cambió", pero NO el suelo de cadencia.

    **El "pasa siempre" no era siempre (encontrado el 21/10, arreglado el
    22/10/2026).** Las exenciones viven en ``_cadencia_permite_enviar``, que se
    llama DESPUÉS del ``return`` por huella sin cambios. Así que una posición
    tres pasadas seguidas en ``JUNTO_AL_STOP`` se quedaba callada: su huella no
    se movía, y la exención que debía protegerla nunca se consultaba.

    **Why la urgencia NO salta además el suelo:** sin el suelo, una posición
    parada junto a su stop mandaría un mensaje cada 30 minutos —48 al día—, que
    es exactamente la molestia para la que el suelo existe. El salto del suelo
    sigue reservado a que algo haya cambiado de verdad; esto convierte el
    silencio en un **latido** de 90 minutos.
    """

    @staticmethod
    def _mismo_panorama_hace(estado: Any, panorama: Panorama, minutos: float) -> None:
        """Deja el estado como si se hubiera enviado ESTE panorama hace N minutos.

        Guarda la huella REAL, que es lo que hace que la pasada siguiente entre
        por la rama de "nada cambió". Guarda también las claves, para que
        ``cambios_de_cartera`` no exima por su cuenta y la prueba mida lo que
        dice medir.
        """
        from src.timeutils import a_iso_utc, ahora_utc

        datos = estado.snapshot()
        datos["panorama_enviado"] = {
            "huella": panorama.huella(),
            "zonas": {},
            "claves": panorama.claves_legibles(),
            "enviado_utc": a_iso_utc(ahora_utc() - timedelta(minutes=minutos)),
        }
        estado._escribir_bruto(datos)

    @pytest.mark.parametrize("zona", [Zona.JUNTO_AL_STOP, Zona.BAJO_EL_STOP])
    def test_sin_cambios_una_posicion_en_el_stop_LATE(
        self, estado: Any, zona: Zona
    ) -> None:
        """EL ARREGLO. Si esto se pone rojo, el bot vuelve a callarse.

        Nada cambió desde el último envío y el suelo ya se cumplió: la posición
        sigue junto a su stop y el usuario tiene que seguir sabiéndolo.
        """
        panorama = Panorama(
            filas=[fila(hay_posicion=True, cantidad_abierta=100, zona=zona)]
        )
        bot = BotFalso(panorama, estado, min_minutes_between_sends=90)
        self._mismo_panorama_hace(estado, panorama, 120)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_sin_cambios_una_posicion_sin_precio_tambien_LATE(
        self, estado: Any
    ) -> None:
        """La ceguera de datos es el otro caso urgente, y también late.

        Una posición cuyo precio no se puede leer sale de
        ``posiciones_en_peligro`` —la zona se calcula del precio—, así que sin
        esta rama el hueco de datos sería el estado MÁS silencioso de todos.
        """
        panorama = Panorama(
            filas=[fila(hay_posicion=True, cantidad_abierta=100, precio=None, zona=None)]
        )
        bot = BotFalso(panorama, estado, min_minutes_between_sends=90)
        self._mismo_panorama_hace(estado, panorama, 120)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1

    def test_el_latido_RESPETA_el_suelo(self, estado: Any) -> None:
        """LA MITAD QUE EVITA LAS 48 ALERTAS AL DÍA.

        Sin esta condición el latido saldría en cada pasada del panorama —cada
        30 minutos— y el suelo de cadencia dejaría de existir para cualquier
        posición abierta cerca de su stop.
        """
        panorama = Panorama(
            filas=[fila(hay_posicion=True, cantidad_abierta=100, zona=Zona.JUNTO_AL_STOP)]
        )
        bot = BotFalso(panorama, estado, min_minutes_between_sends=90)
        self._mismo_panorama_hace(estado, panorama, 30)

        bot.enviar_panorama()

        assert bot.telegram.panoramas == []

    def test_sin_cambios_y_sin_urgencia_sigue_callado(self, estado: Any) -> None:
        """LA DISCRIMINACIÓN. Es lo que impide que todo atraviese la puerta.

        Una prueba de solo "la urgencia late" seguiría verde si alguien hiciera
        que cualquier panorama atravesara la puerta de la huella, y entonces el
        bot mandaría un mensaje en cada pasada tuviera algo que decir o no — el
        defecto del 29/09/2026, cuando se envió en 10 de 13 pasadas.
        """
        panorama = Panorama(filas=[fila()])
        bot = BotFalso(panorama, estado, min_minutes_between_sends=90)
        self._mismo_panorama_hace(estado, panorama, 120)

        bot.enviar_panorama()

        assert bot.telegram.panoramas == []

    def test_con_cambios_la_urgencia_sigue_saltando_el_suelo(
        self, estado: Any
    ) -> None:
        """La exención original no se rompió al añadir el latido.

        Huella distinta y suelo sin cumplir: aquí sí se salta el suelo, porque
        hay algo nuevo que contar. Es la conducta documentada desde antes.
        """
        panorama = Panorama(
            filas=[fila(hay_posicion=True, cantidad_abierta=100, zona=Zona.JUNTO_AL_STOP)]
        )
        bot = BotFalso(panorama, estado, min_minutes_between_sends=90)
        TestSueloDeCadencia._con_envio_hace(estado, 30)

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1


class TestPanoramaDeUnSimbolo:
    """``/panorama SIMBOLO`` lee la última pasada, se haya enviado o no."""

    @pytest.fixture
    def telegram_real(self, config: Any) -> Any:
        """Notificador real, sin red: solo se usa el formateador."""
        from src.notifications.telegram import TelegramNotifier

        return TelegramNotifier(config)

    def test_la_pasada_se_guarda_aunque_la_huella_frene_el_envio(
        self, estado: Any
    ) -> None:
        """Si solo se guardara al enviar, el comando mostraría datos de horas atrás.

        La segunda pasada es idéntica: la huella la calla (M-59), y aun así
        tiene que quedar como la última que ve ``/panorama``.
        """
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        bot.enviar_panorama()
        primera = bot._ultimo_panorama_en

        segundo = Panorama(filas=[fila(precio=121.0)])
        bot.strategy = EstrategiaFalsa(segundo)
        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1  # la huella frenó el segundo
        assert bot._ultimo_panorama is segundo
        assert bot._ultimo_panorama_en is not None and bot._ultimo_panorama_en >= primera

    def test_sin_pasada_dice_que_no_hay_pasada_y_no_que_falta_el_simbolo(
        self, estado: Any
    ) -> None:
        """"No hay pasada" y "no lo vigilo" tienen remedios distintos (M-35)."""
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        bot._ultimo_panorama = None
        bot._ultimo_panorama_en = None

        respuesta = TradingBot._cmd_panorama(bot, ["nvda"])

        assert "Todavía no hay una pasada" in respuesta
        assert "no está entre" not in respuesta

    def test_un_simbolo_no_vigilado_lo_dice_y_sugiere_analiza(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        bot.enviar_panorama()

        respuesta = TradingBot._cmd_panorama(bot, ["aapl"])

        assert "AAPL no está entre" in respuesta
        assert "/analiza AAPL" in respuesta

    def test_un_simbolo_vigilado_devuelve_su_fila_formateada(
        self, estado: Any, telegram_real: Any
    ) -> None:
        bot = BotFalso(Panorama(filas=[fila(), fila(simbolo="KO", califica=False, confluencia=2)]), estado)
        bot.enviar_panorama()
        bot.telegram = telegram_real

        respuesta = TradingBot._cmd_panorama(bot, ["nvda"])

        assert "*NVDA*" in respuesta
        assert "KO" not in respuesta
        assert "confluencia 4/5" in respuesta
        assert "aprobación de Claude" in respuesta
        assert "sin IA" in respuesta

    def test_un_simbolo_que_no_califica_lo_dice(self, telegram_real: Any) -> None:
        from datetime import datetime

        texto = telegram_real.formatear_fila_panorama(
            fila(califica=False, confluencia=2), datetime(2026, 11, 18, 10, 0)
        )

        assert "confluencia 2/5" in texto
        assert "No alcanza la confluencia mínima" in texto
        assert "10:00 NY" in texto
        assert "comprable" not in texto.lower()


class TestSigue:
    """``/sigue SIMBOLO`` manda la fila en cada pasada, sin tocar el panorama."""

    def test_cada_pasada_manda_la_fila_aunque_la_huella_calle_el_panorama(
        self, estado: Any
    ) -> None:
        """Lo que pidió el usuario: ver NVDA cada media hora.

        La segunda pasada es idéntica: el panorama no se envía (huella, M-59),
        pero el seguimiento sí, una vez por pasada.
        """
        bot = BotFalso(Panorama(filas=[fila(), fila(simbolo="KO")]), estado)
        TradingBot._cmd_sigue(bot, ["nvda"])

        bot.enviar_panorama()
        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1
        assert bot.telegram.mensajes == ["SEGUIMIENTO NVDA", "SEGUIMIENTO NVDA"]

    def test_off_para_el_seguimiento(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        TradingBot._cmd_sigue(bot, ["NVDA"])
        respuesta = TradingBot._cmd_sigue(bot, ["off"])

        bot.enviar_panorama()

        assert "NVDA" in respuesta
        assert bot.telegram.mensajes == []

    def test_sin_argumentos_dice_que_se_sigue(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado)

        assert "No sigues" in TradingBot._cmd_sigue(bot, [])
        TradingBot._cmd_sigue(bot, ["nvda"])
        assert "NVDA" in TradingBot._cmd_sigue(bot, [])

    def test_un_simbolo_no_vigilado_se_rechaza(self, estado: Any) -> None:
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        bot.enviar_panorama()

        respuesta = TradingBot._cmd_sigue(bot, ["aapl"])

        assert "AAPL no está entre" in respuesta
        assert bot._simbolos_seguidos == set()

    def test_activar_avisa_que_un_reinicio_lo_apaga(self, estado: Any) -> None:
        """Vive en memoria: el usuario tiene que saberlo al activarlo."""
        bot = BotFalso(Panorama(filas=[fila()]), estado)

        assert "reinicia" in TradingBot._cmd_sigue(bot, ["NVDA"])

    def test_si_el_seguimiento_falla_la_pasada_sigue(self, estado: Any) -> None:
        """Un fallo de /sigue no puede costar el panorama ni el libro sombra."""
        bot = BotFalso(Panorama(filas=[fila()]), estado)
        TradingBot._cmd_sigue(bot, ["NVDA"])

        def revienta(*_: Any, **__: Any) -> str:
            raise RuntimeError("formato roto")

        bot.telegram.formatear_fila_panorama = revienta  # type: ignore[method-assign]

        bot.enviar_panorama()

        assert len(bot.telegram.panoramas) == 1
