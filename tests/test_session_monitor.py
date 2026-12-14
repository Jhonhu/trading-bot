"""Pruebas de la política de alerta ante caídas de sesión con IBGateway.

Contexto de estas pruebas
-------------------------
El bucle principal enviaba una alerta CRÍTICA de Telegram en cada caída de
sesión. En producción eso fue **una alerta crítica al día, siempre a las 19:45
hora de mercado**, cuando IBGateway hace su reinicio programado. Ninguna pedía
acción alguna.

Lo que se prueba aquí es la distinción que corrige eso: una caída rutinaria es
silenciosa, una caída que NO se resuelve sí avisa, y avisa **una sola vez**.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional, Tuple

import pytest

from pathlib import Path

from src.broker.session_monitor import MonitorDeSesion
from src.heartbeat import Latido
from src.main import TradingBot


class RelojFalso:
    """Reloj controlable para no depender de esperas reales."""

    def __init__(self) -> None:
        self.momento = datetime(2026, 8, 14, 19, 45, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.momento

    def avanzar(self, minutos: float) -> None:
        """Adelanta el reloj.

        Args:
            minutos: Minutos a sumar.
        """
        self.momento += timedelta(minutes=minutos)


@pytest.fixture
def reloj() -> RelojFalso:
    """Reloj falso compartido por las pruebas."""
    return RelojFalso()


@pytest.fixture
def monitor(reloj: RelojFalso) -> MonitorDeSesion:
    """Monitor con umbral de 10 minutos y reloj controlado."""
    return MonitorDeSesion(umbral_minutos=10.0, reloj=reloj)


class TestCaidaRutinaria:
    """Una caída que se resuelve sola no debe molestar a nadie."""

    def test_la_caida_no_alerta_de_inmediato(self, monitor: MonitorDeSesion) -> None:
        monitor.registrar_caida(ConnectionError("Socket disconnect"))
        decision = monitor.evaluar(conectado=False)

        assert decision.alertar_caida is False
        assert decision.alertar_recuperacion is False

    def test_el_reinicio_diario_de_ibgateway_es_silencioso(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        """El caso medido en producción: cae y vuelve en segundos."""
        monitor.registrar_caida(ConnectionError("Socket disconnect"))
        reloj.avanzar(0.5)

        assert monitor.evaluar(conectado=False).alertar_caida is False

        reloj.avanzar(0.5)
        decision = monitor.evaluar(conectado=True)

        # Ni alerta de caída ni de recuperación: no hubo nada que contar.
        assert decision.alertar_caida is False
        assert decision.alertar_recuperacion is False
        assert monitor.esta_caida is False

    def test_reconexion_sin_alerta_previa_no_avisa_de_la_recuperacion(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        """Avisar de una recuperación que nadie supo que hacía falta es ruido."""
        monitor.registrar_caida("Socket disconnect")
        reloj.avanzar(3)

        assert monitor.evaluar(conectado=True).alertar_recuperacion is False


class TestCaidaProlongada:
    """Si la sesión no vuelve, deja de ser rutina."""

    def test_escala_al_superar_el_umbral(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        monitor.registrar_caida(ConnectionError("Socket disconnect"))

        reloj.avanzar(9)
        assert monitor.evaluar(conectado=False).alertar_caida is False

        reloj.avanzar(2)  # 11 min: por encima del umbral
        decision = monitor.evaluar(conectado=False)

        assert decision.alertar_caida is True
        assert decision.minutos_caida == pytest.approx(11.0)
        assert "Socket disconnect" in decision.motivo

    def test_alerta_una_sola_vez_por_episodio(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        """Sin esto, el bucle mandaría una alerta por segundo durante la caída."""
        monitor.registrar_caida("Socket disconnect")
        reloj.avanzar(11)

        assert monitor.evaluar(conectado=False).alertar_caida is True

        alertas_extra = 0
        for _ in range(60):
            reloj.avanzar(1)
            if monitor.evaluar(conectado=False).alertar_caida:
                alertas_extra += 1

        assert alertas_extra == 0

    def test_avisa_de_la_recuperacion_solo_si_habia_alertado(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        monitor.registrar_caida("Socket disconnect")
        reloj.avanzar(11)
        monitor.evaluar(conectado=False)  # escala

        reloj.avanzar(4)
        decision = monitor.evaluar(conectado=True)

        assert decision.alertar_recuperacion is True
        assert decision.minutos_caida == pytest.approx(15.0)

    def test_un_episodio_nuevo_puede_volver_a_alertar(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        """Cerrar un episodio debe rearmar la alerta, no silenciarla para siempre."""
        monitor.registrar_caida("primera caída")
        reloj.avanzar(11)
        monitor.evaluar(conectado=False)
        monitor.evaluar(conectado=True)  # se recupera

        monitor.registrar_caida("segunda caída")
        reloj.avanzar(11)

        assert monitor.evaluar(conectado=False).alertar_caida is True


class TestRegresiones:
    """Casos que romperían la escalada de forma silenciosa."""

    def test_registrar_caida_repetida_no_reinicia_el_reloj(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        """Si cada excepción reiniciara el reloj, el umbral no se alcanzaría nunca.

        Una caída larga puede lanzar ``ConnectionError`` varias veces mientras
        el bucle sigue girando.
        """
        monitor.registrar_caida("Socket disconnect")
        for _ in range(11):
            reloj.avanzar(1)
            monitor.registrar_caida("Socket disconnect")

        assert monitor.evaluar(conectado=False).alertar_caida is True

    def test_escala_aunque_nunca_se_capture_una_excepcion(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        """ib_insync lanza ConnectionError UNA vez por caída.

        Si la escalada dependiera solo del ``except``, una sesión muerta y
        silenciosa no avisaría jamás.
        """
        assert monitor.evaluar(conectado=False).alertar_caida is False
        reloj.avanzar(11)

        assert monitor.evaluar(conectado=False).alertar_caida is True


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


class IBStub:
    """Solo expone lo que ``_revisar_sesion`` consulta."""

    def __init__(self, conectado: bool) -> None:
        self.esta_conectado = conectado


class TestCableadoDelBucle:
    """El bucle principal debe consumir la decisión del monitor, no inventarla."""

    @staticmethod
    def _bot(conectado: bool, monitor: MonitorDeSesion) -> Any:
        """Arma un TradingBot mínimo, sin construir el sistema completo.

        Args:
            conectado: Estado de la sesión que simulará el cliente de IB.
            monitor: Monitor ya configurado.

        Returns:
            Objeto con lo justo para ejercitar ``_revisar_sesion``.
        """
        bot = TradingBot.__new__(TradingBot)
        bot.ib = IBStub(conectado)  # type: ignore[assignment]
        bot.telegram = TelegramFalso()  # type: ignore[assignment]
        bot.monitor_sesion = monitor
        return bot

    def test_la_caida_rutinaria_no_manda_telegram(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        bot = self._bot(conectado=False, monitor=monitor)
        monitor.registrar_caida(ConnectionError("Socket disconnect"))

        reloj.avanzar(2)
        bot._revisar_sesion()

        assert bot.telegram.mensajes == []

    def test_la_caida_prolongada_manda_una_critica_con_el_motivo(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        bot = self._bot(conectado=False, monitor=monitor)
        monitor.registrar_caida(ConnectionError("Socket disconnect"))

        reloj.avanzar(11)
        bot._revisar_sesion()

        assert len(bot.telegram.mensajes) == 1
        texto, critica = bot.telegram.mensajes[0]
        assert critica is True
        assert "Socket disconnect" in texto
        # El usuario necesita saber que su dinero sigue protegido.
        assert "GTC" in texto and "OCA" in texto

    def test_no_repite_la_critica_en_cada_ciclo(
        self, monitor: MonitorDeSesion, reloj: RelojFalso
    ) -> None:
        bot = self._bot(conectado=False, monitor=monitor)
        monitor.registrar_caida("Socket disconnect")
        reloj.avanzar(11)

        for _ in range(30):
            reloj.avanzar(1)
            bot._revisar_sesion()

        assert len(bot.telegram.mensajes) == 1


class IBQueSeCae:
    """Cliente de IB que pierde la sesión igual que ib_insync: una sola vez."""

    def __init__(self) -> None:
        self.esta_conectado = False
        self.llamadas_a_dormir = 0
        self.al_segundo_dormir: Optional[Any] = None

    def dormir(self, segundos: float) -> None:
        """Lanza en la primera llamada y corta el bucle en la segunda.

        Args:
            segundos: Ignorado.

        Raises:
            ConnectionError: En la primera llamada, como hace ib_insync.
        """
        self.llamadas_a_dormir += 1
        if self.llamadas_a_dormir == 1:
            raise ConnectionError("Socket disconnect")
        if self.al_segundo_dormir is not None:
            self.al_segundo_dormir()

    def asegurar_conexion(self) -> None:
        """No reconecta: simula que IBGateway sigue reiniciándose."""


class ComandosStub:
    """Receptor de Telegram que no hace nada."""

    def procesar_pendientes(self) -> None:
        """No hay comandos pendientes."""


class TestElBucleNoTrataLaCaidaComoErrorNoControlado:
    """Prueba de regresión del síntoma real de producción.

    Antes de este arreglo, ``ConnectionError('Socket disconnect')`` caía en el
    ``except Exception`` genérico y salía como *"Error no controlado en el
    bucle principal"* con ``critica=True``. Ocurría todos los días a las 19:45
    hora de mercado, en el reinicio programado de IBGateway.
    """

    def test_la_caida_no_produce_alerta_de_error_no_controlado(
        self, config: Any, monitor: MonitorDeSesion
    ) -> None:
        bot = TradingBot.__new__(TradingBot)
        bot.config = config
        bot._corriendo = True
        bot.tareas = []
        bot.telegram = TelegramFalso()  # type: ignore[assignment]
        bot.comandos = ComandosStub()  # type: ignore[assignment]
        bot.monitor_sesion = monitor
        # El bucle marca su latido en cada vuelta desde el incidente del
        # 21/08/2026 (11 h bloqueado sin que nada lo detectara).
        bot.latido = Latido(Path(config.state_path("heartbeat")))

        ib = IBQueSeCae()
        ib.al_segundo_dormir = lambda: setattr(bot, "_corriendo", False)
        bot.ib = ib  # type: ignore[assignment]

        bot.ejecutar()

        assert bot.telegram.mensajes == [], (
            "una caída rutinaria de IBGateway no debe generar ningún mensaje"
        )
        assert monitor.esta_caida is True, "la caída sí debe quedar anotada"


class TestClasificacionDeCodigosDeIB:
    """Los avisos de conectividad no deben ocupar el canal de ERROR."""

    @pytest.mark.parametrize(
        ("codigo", "nivel_esperado"),
        [
            (1100, logging.WARNING),  # conectividad perdida: pasa a diario
            (1101, logging.WARNING),  # restaurada, suscripciones perdidas
            (1102, logging.INFO),     # restaurada: no es un error en ningún sentido
            (2103, logging.WARNING),  # granja de datos caída
            (103, logging.ERROR),     # duplicate order id: esto SÍ es un error
            (201, logging.ERROR),     # orden rechazada: esto SÍ es un error
        ],
    )
    def test_nivel_por_codigo(
        self,
        ib: Any,
        caplog: pytest.LogCaptureFixture,
        codigo: int,
        nivel_esperado: int,
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="src.broker.ib_integration"):
            ib._al_error(-1, codigo, "mensaje de prueba")

        registros = [r for r in caplog.records if str(codigo) in r.getMessage()]
        assert registros, f"no se registró nada para el código {codigo}"
        assert registros[-1].levelno == nivel_esperado

    def test_los_avisos_se_siguen_guardando_para_diagnostico(self, ib: Any) -> None:
        """Bajar el nivel no puede significar perder la trazabilidad."""
        ib._al_error(-1, 1100, "Connectivity between IBKR and TWS has been lost.")

        codigos = [entrada["codigo"] for entrada in ib.ultimos_errores]
        assert 1100 in codigos

    def test_un_rechazo_de_orden_sigue_asociandose_a_su_orderId(self, ib: Any) -> None:
        """La ruta que explica un rechazo al ejecutor no debe verse afectada."""
        ib._al_error(42, 201, "Order rejected - reason: margin")

        assert ib.error_de_orden(42) == "IB 201 - Order rejected - reason: margin"
