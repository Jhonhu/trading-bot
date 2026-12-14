"""Pruebas del latido del bucle principal y de su vigilante.

Origen en producción
--------------------
El 21/08/2026 el bucle principal se quedó bloqueado **11 horas** con una
posición abierta de 2284 acciones de NVDA. La tarea de seguridad, que corre
cada minuto, dejó de ejecutarse a las 01:09:41 NY y no volvió hasta las
12:13:24 — y solo volvió porque una conexión externa metió tráfico en el
socket y despertó el bucle de eventos.

Durante esas 11 horas:

* ``systemctl status`` decía ``active (running)``,
* el container de Docker estaba ``Up``,
* el socket TCP a IBGateway respondía,
* y el bot no monitorizó la posición, no ejecutó tareas y no habría atendido
  ningún comando de Telegram.

Ninguna vigilancia existente podía verlo. De ahí el latido.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from src.heartbeat import EstadoLatido, Latido
from src.watchdog_latido import VigilanteDeLatido


class RelojFalso:
    """Reloj controlable, para no esperar minutos reales."""

    def __init__(self) -> None:
        self.momento = datetime(2026, 8, 21, 1, 9, 41, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.momento

    def avanzar(self, minutos: float = 0.0, segundos: float = 0.0) -> None:
        """Adelanta el reloj.

        Args:
            minutos: Minutos a sumar.
            segundos: Segundos a sumar.
        """
        self.momento += timedelta(minutes=minutos, seconds=segundos)


@pytest.fixture
def reloj() -> RelojFalso:
    """Reloj falso compartido."""
    return RelojFalso()


@pytest.fixture
def ruta_latido(tmp_path: Path) -> Path:
    """Archivo de latido en un directorio temporal."""
    return tmp_path / "state" / "bot_heartbeat.json"


class TestEscrituraDelLatido:
    """El bucle marca su paso sin castigar el disco."""

    def test_la_primera_marca_escribe(self, ruta_latido: Path, reloj: RelojFalso) -> None:
        latido = Latido(ruta_latido, intervalo_minimo_segundos=15, reloj=reloj)

        assert latido.marcar() is True
        assert ruta_latido.exists()

    def test_no_escribe_en_cada_vuelta(self, ruta_latido: Path, reloj: RelojFalso) -> None:
        """El bucle gira una vez por segundo; escribir siempre serían ~86 400
        escrituras diarias sin ganar resolución útil."""
        latido = Latido(ruta_latido, intervalo_minimo_segundos=15, reloj=reloj)
        latido.marcar()

        escrituras = 0
        for _ in range(14):
            reloj.avanzar(segundos=1)
            if latido.marcar():
                escrituras += 1

        assert escrituras == 0

    def test_vuelve_a_escribir_pasado_el_intervalo(
        self, ruta_latido: Path, reloj: RelojFalso
    ) -> None:
        latido = Latido(ruta_latido, intervalo_minimo_segundos=15, reloj=reloj)
        latido.marcar()
        reloj.avanzar(segundos=16)

        assert latido.marcar() is True

    def test_cuenta_todas_las_vueltas_aunque_no_escriba(
        self, ruta_latido: Path, reloj: RelojFalso
    ) -> None:
        latido = Latido(ruta_latido, intervalo_minimo_segundos=15, reloj=reloj)
        for _ in range(30):
            latido.marcar()
            reloj.avanzar(segundos=1)

        assert latido.leer().vueltas >= 15

    def test_un_fallo_de_disco_no_tumba_el_bucle(self, tmp_path: Path) -> None:
        """Quedarse sin vigilancia es malo; dejar de vigilar posiciones
        abiertas de verdad es mucho peor."""
        # Un directorio donde el archivo debería ir: `os.replace` fallará.
        ruta = tmp_path / "ocupado"
        ruta.mkdir()
        latido = Latido(ruta)

        assert latido.marcar() is False  # no lanza


class TestLecturaDelLatido:
    """El vigilante nunca debe caerse por culpa de lo que vigila."""

    def test_lee_lo_escrito(self, ruta_latido: Path, reloj: RelojFalso) -> None:
        Latido(ruta_latido, reloj=reloj).marcar()

        estado = Latido(ruta_latido).leer()

        assert estado.existe is True
        assert estado.momento_utc == reloj.momento
        assert estado.pid is not None

    def test_sin_archivo_no_es_un_error(self, ruta_latido: Path) -> None:
        estado = Latido(ruta_latido).leer()

        assert estado.existe is False
        assert estado.antiguedad_segundos() is None

    def test_un_archivo_corrupto_no_lanza(self, ruta_latido: Path) -> None:
        ruta_latido.parent.mkdir(parents=True, exist_ok=True)
        ruta_latido.write_text("{esto no es json", encoding="utf-8")

        assert Latido(ruta_latido).leer().existe is False

    def test_antiguedad_en_segundos(self, ruta_latido: Path, reloj: RelojFalso) -> None:
        Latido(ruta_latido, reloj=reloj).marcar()
        reloj.avanzar(minutos=11 * 60)  # el incidente real

        estado = Latido(ruta_latido).leer()

        assert estado.antiguedad_segundos(reloj.momento) == pytest.approx(39600.0)


class TestVigilante:
    """La política: distinguir un reinicio de un cuelgue."""

    @staticmethod
    def _estado(reloj: RelojFalso, hace_minutos: float) -> EstadoLatido:
        """Construye un estado de latido con la antigüedad pedida.

        Args:
            reloj: Reloj de referencia.
            hace_minutos: Antigüedad deseada.

        Returns:
            El estado del latido.
        """
        return EstadoLatido(
            existe=True,
            momento_utc=reloj.momento - timedelta(minutes=hace_minutos),
            pid=240650,
        )

    def test_un_latido_fresco_no_alerta(self, reloj: RelojFalso) -> None:
        vigilante = VigilanteDeLatido(umbral_minutos=5, reloj=reloj)

        decision = vigilante.evaluar(self._estado(reloj, hace_minutos=0.5))

        assert decision.alertar_colgado is False

    def test_un_reinicio_normal_no_alerta(self, reloj: RelojFalso) -> None:
        """`systemctl restart` deja el latido sin refrescar unos segundos."""
        vigilante = VigilanteDeLatido(umbral_minutos=5, reloj=reloj)

        decision = vigilante.evaluar(self._estado(reloj, hace_minutos=0.7))

        assert decision.alertar_colgado is False

    def test_el_cuelgue_alerta(self, reloj: RelojFalso) -> None:
        vigilante = VigilanteDeLatido(umbral_minutos=5, reloj=reloj)

        decision = vigilante.evaluar(self._estado(reloj, hace_minutos=11 * 60))

        assert decision.alertar_colgado is True
        assert decision.minutos_sin_latido == pytest.approx(660.0)
        assert decision.pid == 240650

    def test_alerta_una_sola_vez_por_episodio(self, reloj: RelojFalso) -> None:
        """El health-check corre cada minuto: sin deduplicación serían 660
        alertas críticas en el incidente real."""
        vigilante = VigilanteDeLatido(umbral_minutos=5, reloj=reloj)
        vigilante.evaluar(self._estado(reloj, hace_minutos=6))

        extras = 0
        for minuto in range(7, 60):
            if vigilante.evaluar(self._estado(reloj, hace_minutos=minuto)).alertar_colgado:
                extras += 1

        assert extras == 0

    def test_avisa_al_recuperarse(self, reloj: RelojFalso) -> None:
        vigilante = VigilanteDeLatido(umbral_minutos=5, reloj=reloj)
        vigilante.evaluar(self._estado(reloj, hace_minutos=11 * 60))

        decision = vigilante.evaluar(self._estado(reloj, hace_minutos=0.1))

        assert decision.alertar_recuperado is True

    def test_un_episodio_nuevo_puede_volver_a_alertar(self, reloj: RelojFalso) -> None:
        vigilante = VigilanteDeLatido(umbral_minutos=5, reloj=reloj)
        vigilante.evaluar(self._estado(reloj, hace_minutos=10))
        vigilante.evaluar(self._estado(reloj, hace_minutos=0.1))

        assert vigilante.evaluar(self._estado(reloj, hace_minutos=10)).alertar_colgado is True

    def test_sin_archivo_no_alerta(self, reloj: RelojFalso) -> None:
        """Pasa en el primer arranque tras desplegar esto; una alerta ahí solo
        enseñaría a ignorarlas."""
        vigilante = VigilanteDeLatido(umbral_minutos=5, reloj=reloj)

        assert vigilante.evaluar(EstadoLatido(existe=False)).alertar_colgado is False


class TestCableadoEnElBucle:
    """El latido tiene que escribirse ANTES de tocar IB."""

    def test_el_bucle_marca_el_latido(self, config: Any) -> None:
        from src.main import TradingBot

        class IBQueSeDetiene:
            """Corta el bucle en la primera vuelta."""

            def __init__(self, bot: Any) -> None:
                self._bot = bot
                self.esta_conectado = True

            def dormir(self, segundos: float) -> None:
                self._bot._corriendo = False

            def asegurar_conexion(self) -> None:
                """No hace falta reconectar."""

        class ComandosStub:
            def procesar_pendientes(self) -> None:
                """Sin comandos."""

        bot = TradingBot.__new__(TradingBot)
        bot.config = config
        bot._corriendo = True
        bot._parar_solicitado = False
        bot.tareas = []
        bot.comandos = ComandosStub()
        bot.ib = IBQueSeDetiene(bot)
        bot.latido = Latido(Path(config.state_path("heartbeat")))
        bot.monitor_sesion = type("M", (), {"evaluar": lambda self, c: type("D", (), {"alertar_caida": False, "alertar_recuperacion": False})()})()

        bot.ejecutar()

        assert bot.latido.leer().existe is True

    def test_el_latido_se_escribe_ANTES_de_tocar_ib(self, config: Any) -> None:
        """La razón por la que el latido va al principio de la vuelta.

        Si se escribiera después de las llamadas a IB, una llamada que se
        cuelga dejaría el latido de la vuelta anterior y el vigilante no vería
        nada — que es exactamente lo que hizo invisible el incidente del
        21/08/2026.

        Aquí IB falla en el PRIMER contacto y el bucle termina en esa misma
        vuelta. El latido solo puede existir si se escribió antes.
        """
        from src.main import TradingBot

        class IBQueFallaAlPrimerContacto:
            """Se cuelga en la primera llamada y corta el bucle."""

            def __init__(self, bot: Any) -> None:
                self._bot = bot
                self.esta_conectado = True
                self.llamadas = 0

            def dormir(self, segundos: float) -> None:
                """Falla la primera vez; siempre detiene el bucle.

                Args:
                    segundos: Ignorado.

                Raises:
                    TimeoutError: En la primera llamada.
                """
                self.llamadas += 1
                self._bot._corriendo = False
                if self.llamadas == 1:
                    raise TimeoutError("cuelgue simulado en IB")

            def asegurar_conexion(self) -> None:
                """No se llega a llamar."""

        class ComandosStub:
            def procesar_pendientes(self) -> None:
                """Sin comandos."""

        class TelegramFalso:
            def enviar(self, texto: str, critica: bool = False, **_: Any) -> bool:
                """Descarta el mensaje.

                Args:
                    texto: Ignorado.
                    critica: Ignorado.

                Returns:
                    Siempre ``True``.
                """
                return True

        bot = TradingBot.__new__(TradingBot)
        bot.config = config
        bot._corriendo = True
        bot._parar_solicitado = False
        bot.tareas = []
        bot.comandos = ComandosStub()
        bot.telegram = TelegramFalso()
        bot.ib = IBQueFallaAlPrimerContacto(bot)
        bot.latido = Latido(Path(config.state_path("heartbeat")))
        bot.monitor_sesion = type(
            "M",
            (),
            {
                "evaluar": lambda self, c: type(
                    "D", (), {"alertar_caida": False, "alertar_recuperacion": False}
                )()
            },
        )()

        bot.ejecutar()

        assert bot.latido.leer().existe is True, (
            "el latido debe escribirse antes de la primera llamada a IB"
        )

    def test_un_latido_congelado_dispara_la_alerta(self, config: Any) -> None:
        """El escenario completo del 21/08: 11 h sin refrescar."""
        reloj = RelojFalso()
        latido = Latido(
            Path(config.state_path("heartbeat")), intervalo_minimo_segundos=0, reloj=reloj
        )
        latido.marcar()

        reloj.avanzar(minutos=11 * 60)
        estado = latido.leer()

        assert estado.antiguedad_segundos(reloj.momento) == pytest.approx(39600.0)
        assert VigilanteDeLatido(umbral_minutos=5, reloj=reloj).evaluar(estado).alertar_colgado
