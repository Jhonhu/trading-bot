"""Pruebas del arranque resiliente ante una caída de IBGateway o de IBKR.

Contexto de estas pruebas
-------------------------
El bot terminaba el proceso si no lograba establecer la sesión de API al
arrancar. La unidad de systemd tiene ``Restart=always`` con ``RestartSec=10``,
así que eso no era "el bot no arranca": era **un bucle de reinicios con una
alerta crítica de Telegram por vuelta**, aproximadamente una cada 50 segundos,
indefinidamente.

Se reprodujo en producción durante el reinicio de fin de semana de Interactive
Brokers: el container de IBGateway llevaba 5 horas ``Up`` y el socket TCP
abría, pero el handshake de API caducaba porque IBGateway había perdido el
enlace con IBKR (avisos 1100 / 2103 / 2110 en el log).

Lo que NO cambia: una **discrepancia de cuenta** sigue terminando el proceso.
Eso no se arregla esperando, y operar sobre la cuenta equivocada es peor que no
operar.
"""

from __future__ import annotations

from typing import Any, List, Optional, Tuple

import pytest

from src.main import TradingBot


class TelegramFalso:
    """Captura los mensajes en lugar de enviarlos."""

    def __init__(self) -> None:
        self.mensajes: List[Tuple[str, bool]] = []

    def enviar(self, texto: str, critica: bool = False, **_: Any) -> bool:
        """Registra el mensaje.

        Args:
            texto: Cuerpo del mensaje.
            critica: Si iba marcado como crítico.

        Returns:
            Siempre ``True``.
        """
        self.mensajes.append((texto, critica))
        return True


class ValidacionFalsa:
    """Resultado mínimo de validación de cuenta."""

    def __init__(self, coincide: bool = True) -> None:
        self.coincide = coincide
        self.mensaje = "validación de prueba"


class IBIntermitente:
    """Cliente que falla un número dado de veces antes de conectar."""

    def __init__(self, fallos: int, coincide: bool = True) -> None:
        self.fallos_restantes = fallos
        self.intentos = 0
        self._coincide = coincide

    def conectar(self, es_reconexion: bool = False) -> ValidacionFalsa:
        """Simula el intento de conexión.

        Args:
            es_reconexion: Ignorado.

        Returns:
            La validación de cuenta cuando deja de fallar.

        Raises:
            ConnectionError: Mientras queden fallos programados.
        """
        self.intentos += 1
        if self.fallos_restantes > 0:
            self.fallos_restantes -= 1
            raise ConnectionError("No se pudo establecer la sesión de API con IBGateway")
        return ValidacionFalsa(coincide=self._coincide)


def _bot(ib: Any) -> Any:
    """Arma un TradingBot mínimo sin construir el sistema completo.

    Args:
        ib: Cliente de IB a inyectar.

    Returns:
        Objeto con lo justo para ejercitar ``_conectar_con_reintentos``.
    """
    bot = TradingBot.__new__(TradingBot)
    bot.ib = ib
    bot.telegram = TelegramFalso()
    bot._parar_solicitado = False
    bot._corriendo = False
    bot.esperas: List[float] = []
    # Se sustituye la espera real: estas pruebas no deben tardar 30 segundos.
    bot._esperar = bot.esperas.append  # type: ignore[method-assign]
    return bot


class TestReintentosAlArrancar:
    """El bot debe insistir en vez de morir y dejar que systemd lo reinicie."""

    def test_conecta_tras_varios_fallos(self) -> None:
        bot = _bot(IBIntermitente(fallos=3))

        validacion = bot._conectar_con_reintentos()

        assert validacion is not None
        assert validacion.coincide is True
        assert bot.ib.intentos == 4

    def test_avisa_una_sola_vez_aunque_falle_muchas_veces(self) -> None:
        """El síntoma corregido: una alerta crítica por cada reinicio."""
        bot = _bot(IBIntermitente(fallos=40))

        bot._conectar_con_reintentos()

        avisos_de_caida = [t for t, _ in bot.telegram.mensajes if "no puede establecer" in t]
        assert len(avisos_de_caida) == 1

    def test_avisa_de_la_recuperacion(self) -> None:
        bot = _bot(IBIntermitente(fallos=2))

        bot._conectar_con_reintentos()

        assert len(bot.telegram.mensajes) == 2
        assert "establecida" in bot.telegram.mensajes[-1][0]

    def test_no_avisa_de_nada_si_conecta_a_la_primera(self) -> None:
        """El arranque normal debe ser silencioso."""
        bot = _bot(IBIntermitente(fallos=0))

        assert bot._conectar_con_reintentos() is not None
        assert bot.telegram.mensajes == []

    def test_la_espera_crece_y_se_estabiliza(self) -> None:
        """Sondear cada 10 s durante un corte de horas no lo acorta."""
        bot = _bot(IBIntermitente(fallos=6))

        bot._conectar_con_reintentos()

        assert bot.esperas == [30, 60, 120, 300, 300, 300]


class TestLimitesDeLaInsistencia:
    """Insistir no puede convertirse en ignorar."""

    def test_una_discrepancia_de_cuenta_no_se_reintenta(self) -> None:
        """No se arregla esperando: debe volver de inmediato para que
        ``arrancar`` aplique la regla dura y termine el proceso."""
        bot = _bot(IBIntermitente(fallos=0, coincide=False))

        validacion = bot._conectar_con_reintentos()

        assert validacion is not None
        assert validacion.coincide is False
        assert bot.ib.intentos == 1
        assert bot.esperas == []

    def test_una_senal_de_parada_corta_los_reintentos(self) -> None:
        """Sin esto, `systemctl stop` se quedaría colgado hasta el SIGKILL."""
        bot = _bot(IBIntermitente(fallos=99))

        def parar(_segundos: float) -> None:
            bot._parar_solicitado = True

        bot._esperar = parar  # type: ignore[method-assign]

        assert bot._conectar_con_reintentos() is None
        assert bot.ib.intentos == 1

    def test_detener_marca_la_bandera_aunque_no_este_corriendo(self) -> None:
        """`detener` tiene un early return por `_corriendo`; la bandera va antes."""
        bot = _bot(IBIntermitente(fallos=0))

        TradingBot.detener(bot, señal=15)

        assert bot._parar_solicitado is True


class TestLaEsperaReal:
    """`_esperar` debe ejecutarse de verdad en alguna prueba.

    Las pruebas de reintento sustituyen `_esperar` por un doble para no tardar
    30 segundos. Eso dejó el cuerpo real sin ejercitar, y ahí vivía este fallo
    en producción::

        AttributeError: type object 'datetime.time' has no attribute 'sleep'

    `src/main.py` hace `from datetime import ... time ...`, que pisa el módulo
    estándar `time`. El proceso moría en el primer reintento y systemd lo
    reiniciaba: exactamente el bucle que el arreglo pretendía eliminar.
    """

    def test_esperar_no_revienta(self) -> None:
        bot = _bot(IBIntermitente(fallos=0))
        del bot._esperar  # se recupera el método real de la clase

        bot._esperar(0.01)  # no debe lanzar

    def test_esperar_se_corta_con_la_bandera_de_parada(self) -> None:
        bot = _bot(IBIntermitente(fallos=0))
        del bot._esperar
        bot._parar_solicitado = True

        bot._esperar(3600)  # no debe colgarse una hora


class TestMensajeDeDiagnostico:
    """El aviso debe apuntar a la causa real, no mandar a mirar donde no es."""

    def test_distingue_ibgateway_caido_de_enlace_ibkr_perdido(self, ib: Any) -> None:
        """En producción el container llevaba 5 h `Up` y el socket abría: el
        mensaje que culpaba al container y al VNC hacía perder el tiempo."""

        class ClienteQueCaduca:
            def isConnected(self) -> bool:
                return False

            def connect(self, *_: Any, **__: Any) -> None:
                raise TimeoutError()  # ib_insync: mensaje vacío

        ib.ib = ClienteQueCaduca()

        with pytest.raises(ConnectionError) as excinfo:
            ib.conectar(es_reconexion=False)

        texto = str(excinfo.value)
        # El tipo de la excepción no puede perderse: `TimeoutError()` se
        # convierte en cadena vacía y dejaba el aviso como "Detalle: ".
        assert "TimeoutError" in texto
        assert "enlace con IBKR" in texto
        assert "1100" in texto
