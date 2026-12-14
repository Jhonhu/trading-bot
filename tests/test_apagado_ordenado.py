"""Pruebas del apagado ordenado del bot.

Dos defectos observados en producción durante un `systemctl restart`, ambos
solo al apagar y ninguno con riesgo de capital, pero ambos dejando ruido y
comportamiento raro en el momento en que menos se quiere:

1. **El bot reconectaba mientras se apagaba.** El manejador de SIGTERM corre en
   el hilo principal, cierra la conexión, y al volver a la iteración
   interrumpida `asegurar_conexion()` la reabría. Coste medido: ~20 s extra de
   apagado y una validación de cuenta completa para una sesión abandonada acto
   seguido.

2. **`eventkit` emitía el evento de desconexión contra un objeto muerto**::

       TypeError: IBIntegration._al_desconectar() missing 1 required
       positional argument: 'self'

   Guarda una referencia débil a la instancia; al destruirse el objeto, invoca
   la función suelta.
"""

from __future__ import annotations

from typing import Any, List

import pytest

from src.main import TradingBot


class TestBajaDeManejadores:
    """`desconectar` debe soltar los eventos antes de cerrar."""

    def test_desconectar_da_de_baja_los_manejadores(self, ib: Any, ib_falso: Any) -> None:
        ib.conectar(es_reconexion=False)
        assert ib_falso.disconnectedEvent.suscriptores

        ib.desconectar()

        assert ib_falso.disconnectedEvent.suscriptores == []
        assert ib_falso.errorEvent.suscriptores == []

    def test_el_evento_ya_no_alcanza_al_manejador(self, ib: Any, ib_falso: Any) -> None:
        """Regresión directa del TypeError de `eventkit`."""
        ib.conectar(es_reconexion=False)
        ib.desconectar()

        ib_falso.disconnectedEvent.emitir()  # no debe lanzar ni llamar a nadie

    def test_una_reconexion_vuelve_a_suscribir_los_manejadores(
        self, ib: Any, ib_falso: Any
    ) -> None:
        """Dar de baja no puede dejar al bot sordo para siempre."""
        ib.conectar(es_reconexion=False)
        ib.desconectar()

        ib.conectar()

        assert ib_falso.disconnectedEvent.suscriptores
        assert ib_falso.errorEvent.suscriptores

    def test_desconectar_deja_marcada_la_desconexion(self, ib: Any) -> None:
        """El manejador ya no está para marcarla, así que la marca `desconectar`.

        Sin esto, la siguiente conexión se trataría como ARRANQUE y no como
        RECONEXIÓN, y se perdería la revalidación de cuenta.
        """
        ib.conectar(es_reconexion=False)
        ib.desconectar()

        assert ib._hubo_desconexion is True

    def test_los_errores_dejan_de_registrarse_tras_desconectar(
        self, ib: Any, ib_falso: Any
    ) -> None:
        errores_antes = len(ib.ultimos_errores)

        ib.conectar(es_reconexion=False)
        ib.desconectar()
        ib_falso.errorEvent.emitir(-1, 504, "Not connected")

        assert len(ib.ultimos_errores) == errores_antes


class IBQueRecibeLaSenal:
    """Cliente que simula la llegada de SIGTERM durante ``dormir``."""

    def __init__(self, bot: Any) -> None:
        self._bot = bot
        self.reconexiones = 0
        self.esta_conectado = False

    def dormir(self, segundos: float) -> None:
        """La señal llega mientras el hilo principal duerme.

        Args:
            segundos: Ignorado.
        """
        TradingBot.detener(self._bot, señal=15)

    def asegurar_conexion(self) -> None:
        """Cuenta cada reconexión: en el apagado no debería haber ninguna."""
        self.reconexiones += 1


class ComandosStub:
    """Receptor de Telegram que no hace nada."""

    def procesar_pendientes(self) -> None:
        """No hay comandos pendientes."""

    def detener(self) -> None:
        """Nada que detener."""


class TelegramFalso:
    """Captura los mensajes en lugar de enviarlos."""

    def __init__(self) -> None:
        self.mensajes: List[str] = []

    def enviar(self, texto: str, critica: bool = False, **_: Any) -> bool:
        """Registra el mensaje.

        Args:
            texto: Cuerpo del mensaje.
            critica: Ignorado.

        Returns:
            Siempre ``True``.
        """
        self.mensajes.append(texto)
        return True


class TestElBucleNoReconectaAlApagarse:
    """El síntoma medido: 20 s extra de apagado y una validación inútil."""

    def test_no_hay_reconexion_tras_la_senal(self, config: Any) -> None:
        bot = TradingBot.__new__(TradingBot)
        bot.config = config
        bot._corriendo = True
        bot._parar_solicitado = False
        bot.tareas = []
        bot.telegram = TelegramFalso()
        bot.comandos = ComandosStub()

        ib = IBQueRecibeLaSenal(bot)
        bot.ib = ib

        bot.ejecutar()

        assert ib.reconexiones == 0, (
            "el bucle reconectó después de que se pidiera parar"
        )
        assert bot._corriendo is False

    def test_el_bucle_termina_y_no_se_queda_girando(self, config: Any) -> None:
        """Si el `break` no cortara, `ejecutar` no volvería nunca."""
        bot = TradingBot.__new__(TradingBot)
        bot.config = config
        bot._corriendo = True
        bot._parar_solicitado = False
        bot.tareas = []
        bot.telegram = TelegramFalso()
        bot.comandos = ComandosStub()
        bot.ib = IBQueRecibeLaSenal(bot)

        bot.ejecutar()  # debe retornar; si cuelga, la prueba expira

        assert bot._parar_solicitado is True
