"""Tests del servicio de vigilancia de conexión.

Dos cosas que comprobar:

1. La **verificación dual** (Docker + socket TCP) y la lógica de alertas
   diferenciadas: una desconexión de domingo dentro de la ventana es normal;
   cualquier otra es crítica.
2. Que este servicio **NO** implemente lógica de cuentas. Es un límite de
   diseño deliberado: si se conectara a la API de IB para consultar cuentas,
   competiría por la conexión con el proceso que sí opera.

También se comprueba que el COMANDO ``/health_check`` de Telegram sí lea los
dos archivos de estado —conexión y pausa— para dar una respuesta completa.
"""

from __future__ import annotations

import socket
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from health_check import HealthCheckService, ResultadoVerificacion, VerificadorConexion
from src.broker.connection_state import ConnectionStateStore
from src.timeutils import a_iso_utc, ahora_utc
from src.trading.state_store import EstadoPausa, OrigenPausa, TradingStateStore


class ProcesoFalso:
    """Imita el resultado de ``subprocess.run``."""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        """Guarda el resultado simulado."""
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


# ===========================================================================
# Verificación de Docker
# ===========================================================================
class TestVerificacionDocker:
    """El container debe aparecer como ``Up``."""

    def test_container_arriba(self, config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Un container en estado ``Up`` pasa la verificación."""
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **k: ProcesoFalso(0, "ib-docker-ib-gateway-1\tUp 3 days"),
        )

        ok, detalle = VerificadorConexion(config).verificar_docker()

        assert ok
        assert "Up 3 days" in detalle

    def test_container_detenido(self, config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Si no aparece en ``docker ps``, está caído."""
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: ProcesoFalso(0, ""))

        ok, detalle = VerificadorConexion(config).verificar_docker()

        assert not ok
        assert "no aparece" in detalle

    def test_container_en_estado_exited(
        self, config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Un container en ``Exited`` no cuenta como conectado."""
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **k: ProcesoFalso(0, "ib-docker-ib-gateway-1\tExited (0) 2 hours ago"),
        )

        ok, detalle = VerificadorConexion(config).verificar_docker()

        assert not ok
        assert "Exited" in detalle

    def test_docker_no_instalado(self, config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Si falta el binario, se explica en vez de reventar."""

        def sin_docker(*args: Any, **kwargs: Any) -> None:
            raise FileNotFoundError()

        monkeypatch.setattr(subprocess, "run", sin_docker)

        ok, detalle = VerificadorConexion(config).verificar_docker()

        assert not ok
        assert "PATH" in detalle

    def test_usa_el_nombre_de_container_de_la_configuracion(self, config: Any) -> None:
        """El nombre viene de ``general.docker_container_name``, no hardcodeado."""
        assert VerificadorConexion(config).nombre_container == "ib-docker-ib-gateway-1"


# ===========================================================================
# Verificación del socket
# ===========================================================================
class TestVerificacionSocket:
    """El puerto 4001 debe aceptar conexiones TCP."""

    def test_puerto_responde(self, config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Una conexión exitosa pasa la verificación."""

        class ConexionFalsa:
            def __enter__(self) -> "ConexionFalsa":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

        monkeypatch.setattr(socket, "create_connection", lambda *a, **k: ConexionFalsa())

        ok, detalle = VerificadorConexion(config).verificar_socket()

        assert ok
        assert "4001" in detalle

    def test_conexion_rechazada(self, config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Un puerto cerrado explica que hace falta login por VNC."""

        def rechazar(*args: Any, **kwargs: Any) -> None:
            raise ConnectionRefusedError()

        monkeypatch.setattr(socket, "create_connection", rechazar)

        ok, detalle = VerificadorConexion(config).verificar_socket()

        assert not ok
        assert "VNC" in detalle

    def test_timeout_sugiere_gateway_colgado(
        self, config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Un timeout apunta al caso de container 'Up' con IBGateway colgado."""

        def expirar(*args: Any, **kwargs: Any) -> None:
            raise socket.timeout()

        monkeypatch.setattr(socket, "create_connection", expirar)

        ok, detalle = VerificadorConexion(config).verificar_socket()

        assert not ok
        assert "colgado" in detalle


# ===========================================================================
# Verificación dual
# ===========================================================================
class TestVerificacionDual:
    """Basta con que falle una de las dos para considerar desconexión."""

    @pytest.mark.parametrize(
        "docker_ok,socket_ok,conectado",
        [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
    )
    def test_combinaciones(
        self,
        config: Any,
        monkeypatch: pytest.MonkeyPatch,
        docker_ok: bool,
        socket_ok: bool,
        conectado: bool,
    ) -> None:
        """Solo se considera conectado si ambas verificaciones pasan."""
        verificador = VerificadorConexion(config)
        monkeypatch.setattr(verificador, "verificar_docker", lambda: (docker_ok, "d"))
        monkeypatch.setattr(verificador, "verificar_socket", lambda: (socket_ok, "s"))

        assert verificador.verificar().conectado is conectado

    def test_motivo_de_fallo(self, config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """El motivo identifica qué verificación falló."""
        verificador = VerificadorConexion(config)
        monkeypatch.setattr(verificador, "verificar_docker", lambda: (True, "d"))
        monkeypatch.setattr(verificador, "verificar_socket", lambda: (False, "s"))

        assert verificador.verificar().motivo_fallo == "socket"


# ===========================================================================
# Alertas diferenciadas
# ===========================================================================
class TestAlertasDiferenciadas:
    """Domingo dentro de la ventana = normal. Cualquier otro momento = crítico."""

    def _servicio(self, config: Any) -> HealthCheckService:
        """Construye el servicio con Telegram desactivado."""
        servicio = HealthCheckService(config)
        servicio.telegram._habilitado = False
        return servicio

    def test_desconexion_de_domingo_es_esperada(self, config: Any) -> None:
        """Domingo 16:00 NY cae dentro de la ventana configurada."""
        from zoneinfo import ZoneInfo

        servicio = self._servicio(config)
        domingo = datetime(2026, 7, 26, 16, 0, tzinfo=ZoneInfo("America/New_York"))

        assert servicio._es_desconexion_esperada(domingo)

    def test_desconexion_entre_semana_es_inesperada(self, config: Any) -> None:
        """Un martes a las 16:00 no es una desconexión normal."""
        from zoneinfo import ZoneInfo

        servicio = self._servicio(config)
        martes = datetime(2026, 7, 28, 16, 0, tzinfo=ZoneInfo("America/New_York"))

        assert not servicio._es_desconexion_esperada(martes)

    def test_mensaje_esperado_es_tranquilizador(self, config: Any) -> None:
        """La alerta de domingo explica que es normal."""
        servicio = self._servicio(config)
        resultado = ResultadoVerificacion(False, False, "detalle", ahora_utc())

        mensaje = servicio._mensaje_desconexion(resultado, esperada=True, duracion_horas=0.5)

        assert "esperada" in mensaje
        assert "cada semana" in mensaje

    def test_mensaje_inesperado_es_critico(self, config: Any) -> None:
        """La alerta fuera de ventana avisa y recuerda que las GTC siguen vivas."""
        servicio = self._servicio(config)
        resultado = ResultadoVerificacion(True, False, "detalle", ahora_utc())

        mensaje = servicio._mensaje_desconexion(resultado, esperada=False, duracion_horas=1.0)

        assert "INESPERADA" in mensaje
        assert "GTC" in mensaje

    def test_mensaje_prolongado_tras_24_horas(self, config: Any) -> None:
        """Más de 24 h caído escala el tono de la alerta."""
        servicio = self._servicio(config)
        resultado = ResultadoVerificacion(False, False, "detalle", ahora_utc())

        mensaje = servicio._mensaje_desconexion(resultado, esperada=True, duracion_horas=30.0)

        assert "PROLONGADA" in mensaje

    def test_no_repite_la_alerta_antes_del_umbral(self, config: Any) -> None:
        """Con menos de 24 h caído, la alerta se envía una sola vez."""
        from src.broker.connection_state import EstadoConexion

        servicio = self._servicio(config)
        estado = EstadoConexion(ultima_alerta_utc=a_iso_utc(ahora_utc()))

        assert not servicio._debe_alertar(estado, duracion_horas=2.0)

    def test_repite_cada_hora_tras_el_umbral(self, config: Any) -> None:
        """Superadas las 24 h, se recuerda cada hora."""
        from src.broker.connection_state import EstadoConexion

        servicio = self._servicio(config)
        estado = EstadoConexion(
            ultima_alerta_utc=a_iso_utc(ahora_utc() - timedelta(hours=2))
        )

        assert servicio._debe_alertar(estado, duracion_horas=30.0)


# ===========================================================================
# Desconexiones breves: el reinicio nocturno de IBGateway
# ===========================================================================
class TestDesconexionesBreves:
    """Un parpadeo no es una caída.

    Origen en producción (07/09/2026 19:45 NY):

        WARNING  | Desconexión detectada (... 'Restarting (0) 1 second ago' ...). Esperada: NO
        CRITICAL | ALERTA TELEGRAM: 🔴 *DESCONEXIÓN INESPERADA*
        INFO     | Conexión restaurada tras 1.0 minutos

    Es el reinicio nocturno de IBGateway, que ocurre a las 19:45 NY casi todos
    los días. El lado del bot ya lo trataba con criterio (``MonitorDeSesion``
    espera ``disconnect_alert_minutes`` antes de escalar); health-check.service
    se quedó fuera y alertaba en el primer muestreo.

    Retrasar el aviso no cuesta capital: el stop y el target son órdenes GTC que
    viven en los servidores de IB, no en el bot.
    """

    def _servicio(self, config: Any) -> HealthCheckService:
        """Construye el servicio con Telegram desactivado."""
        servicio = HealthCheckService(config)
        servicio.telegram._habilitado = False
        return servicio

    def _grabar_telegram(self, servicio: HealthCheckService) -> list:
        """Sustituye el envío por un grabador.

        Args:
            servicio: Servicio a instrumentar.

        Returns:
            Lista que recibirá una tupla ``(mensaje, critica)`` por envío.
        """
        enviados: list = []
        servicio.telegram.enviar = lambda mensaje, critica=False: (  # type: ignore[method-assign]
            enviados.append((mensaje, critica)) or True
        )
        return enviados

    def test_una_desconexion_breve_no_alerta(self, config: Any) -> None:
        """Un minuto caído no merece un mensaje."""
        from src.broker.connection_state import EstadoConexion

        servicio = self._servicio(config)

        assert not servicio._debe_alertar(EstadoConexion(), duracion_horas=1 / 60)

    def test_una_desconexion_que_persiste_si_alerta(self, config: Any) -> None:
        """Pasado el umbral hay que avisar: la corrección no puede ser callarse."""
        from src.broker.connection_state import EstadoConexion

        servicio = self._servicio(config)

        assert servicio._debe_alertar(EstadoConexion(), duracion_horas=15 / 60)

    def _sembrar_episodio_abierto(
        self, servicio: HealthCheckService, avisado: bool
    ) -> None:
        """Deja el estado como si hubiera una desconexión en curso.

        Args:
            servicio: Servicio cuyo almacén se siembra.
            avisado: Si ya se envió alerta por ese episodio.
        """
        from src.broker.connection_state import EstadoConexion

        inicio = ahora_utc() - timedelta(minutes=1)
        servicio.estado.escribir(
            EstadoConexion(
                conectado=False,
                desconectado_desde_utc=a_iso_utc(inicio),
                ultima_alerta_utc=a_iso_utc(inicio) if avisado else None,
                historial=[
                    {
                        "inicio_utc": a_iso_utc(inicio),
                        "fin_utc": None,
                        "duracion_minutos": None,
                        "motivo": "docker+socket",
                        "esperada": False,
                    }
                ],
            )
        )

    def test_la_reconexion_no_se_anuncia_si_no_hubo_alerta(self, config: Any) -> None:
        """Anunciar el final de algo que nunca se anunció confunde más que informa."""
        servicio = self._servicio(config)
        self._sembrar_episodio_abierto(servicio, avisado=False)
        servicio.verificador.verificar = lambda: ResultadoVerificacion(  # type: ignore[method-assign]
            True, True, "todo bien", ahora_utc()
        )
        enviados = self._grabar_telegram(servicio)

        servicio.ejecutar_una_vez()

        assert enviados == []

    def test_la_reconexion_si_se_anuncia_cuando_hubo_alerta(self, config: Any) -> None:
        """Si se avisó de la caída, hay que cerrar el círculo."""
        servicio = self._servicio(config)
        self._sembrar_episodio_abierto(servicio, avisado=True)
        servicio.verificador.verificar = lambda: ResultadoVerificacion(  # type: ignore[method-assign]
            True, True, "todo bien", ahora_utc()
        )
        enviados = self._grabar_telegram(servicio)

        servicio.ejecutar_una_vez()

        assert len(enviados) == 1
        assert "restaurada" in enviados[0][0]

    def test_el_historial_se_cierra_aunque_no_se_avise(self, config: Any) -> None:
        """Sin esto el episodio quedaría abierto para siempre en /health_log."""
        servicio = self._servicio(config)
        self._sembrar_episodio_abierto(servicio, avisado=False)
        servicio.verificador.verificar = lambda: ResultadoVerificacion(  # type: ignore[method-assign]
            True, True, "todo bien", ahora_utc()
        )
        self._grabar_telegram(servicio)

        servicio.ejecutar_una_vez()

        estado = servicio.estado.leer()
        assert estado.conectado
        assert estado.desconectado_desde_utc is None
        assert estado.historial[0]["fin_utc"] is not None

    def test_el_umbral_sale_de_la_configuracion(self, config: Any) -> None:
        """No un número escrito a mano en el código."""
        from src.broker.connection_state import EstadoConexion

        servicio = self._servicio(config)
        servicio.config.health_check["alert_after_minutes"] = 30

        assert not servicio._debe_alertar(EstadoConexion(), duracion_horas=20 / 60)
        assert servicio._debe_alertar(EstadoConexion(), duracion_horas=35 / 60)


# ===========================================================================
# Alcance limitado: sin lógica de cuentas
# ===========================================================================
class TestAlcanceLimitado:
    """health_check.py NUNCA debe tocar cuentas de trading."""

    def test_no_importa_ib_insync(self) -> None:
        """El módulo no depende de la API de IB, solo de docker y sockets."""
        import health_check

        codigo = Path(health_check.__file__).read_text(encoding="utf-8")

        assert "ib_insync" not in codigo
        assert "IBIntegration" not in codigo

    def test_no_menciona_numeros_de_cuenta(self) -> None:
        """No consulta ni valida ``account_number``."""
        import health_check

        codigo = Path(health_check.__file__).read_text(encoding="utf-8")

        assert "managedAccounts" not in codigo
        assert "expected_account_number" not in codigo

    def test_solo_escribe_su_propio_archivo_de_estado(self, config: Any) -> None:
        """No toca ``trading_state.json``, para evitar carreras entre servicios."""
        servicio = HealthCheckService(config)

        assert servicio.estado.ruta.name == "connection_status.json"


# ===========================================================================
# Estado de conexión
# ===========================================================================
class TestEstadoDeConexion:
    """El historial de desconexiones alimenta ``/health_log``."""

    def test_registra_desconexion_una_sola_vez(self, config: Any) -> None:
        """Verificaciones repetidas no duplican la entrada del historial."""
        almacen = ConnectionStateStore(config.state_path("connection_state"))

        almacen.registrar_desconexion("socket", esperada=False)
        almacen.registrar_desconexion("socket", esperada=False)

        assert len(almacen.leer().historial) == 1

    def test_reconexion_cierra_el_registro(self, config: Any) -> None:
        """Al recuperarse se anota la duración."""
        almacen = ConnectionStateStore(config.state_path("connection_state"))
        inicio = ahora_utc() - timedelta(minutes=90)

        almacen.registrar_desconexion("socket", esperada=True, momento=inicio)
        almacen.registrar_reconexion()

        estado = almacen.leer()
        assert estado.conectado
        assert estado.desconectado_desde_utc is None
        assert estado.historial[0]["duracion_minutos"] == pytest.approx(90, abs=1)

    def test_archivo_corrupto_asume_desconectado(self, config: Any) -> None:
        """Ante un estado ilegible se asume lo conservador."""
        ruta = config.state_path("connection_state")
        ruta.write_text("{esto no es json", encoding="utf-8")

        assert not ConnectionStateStore(ruta).leer().conectado


# ===========================================================================
# El COMANDO /health_check lee los dos archivos
# ===========================================================================
class TestComandoHealthCheck:
    """El comando de Telegram sí consulta el estado de pausa.

    Que health-check.service no conozca las pausas no impide que el COMANDO
    ``/health_check`` lea ambos archivos: el usuario no debería tener que
    ejecutar dos comandos para saber si todo está bien.
    """

    def test_reporta_conexion_y_pausa_manual(self, config: Any) -> None:
        """La respuesta incluye las dos secciones."""
        from src.notifications.telegram import TelegramNotifier

        conexion = ConnectionStateStore(config.state_path("connection_state"))
        conexion.registrar_reconexion()

        trading = TradingStateStore(config.state_path("trading_state"))
        trading.establecer_pausa(
            EstadoPausa.PAUSADO_MANUAL, OrigenPausa.LIMITE_RIESGO, "límite diario tocado"
        )

        texto = TelegramNotifier(config).formatear_health_check(
            conexion.leer(), trading.obtener_pausa(), ib_conectado=True
        )

        assert "Conexión con IBGateway" in texto
        assert "Estado de trading" in texto
        assert "pausado_manual" in texto
        assert "límite de riesgo" in texto

    def test_reporta_discrepancia_de_cuenta(self, config: Any) -> None:
        """Una discrepancia se muestra con su explicación completa."""
        from src.notifications.telegram import TelegramNotifier

        conexion = ConnectionStateStore(config.state_path("connection_state"))
        conexion.registrar_reconexion()

        trading = TradingStateStore(config.state_path("trading_state"))
        trading.establecer_pausa(
            EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
            OrigenPausa.VALIDACION_CUENTA,
            "cuenta equivocada",
        )

        texto = TelegramNotifier(config).formatear_health_check(
            conexion.leer(), trading.obtener_pausa(), ib_conectado=True
        )

        assert "pausado_por_discrepancia_cuenta" in texto
        assert "GTC" in texto

    def test_avisa_si_el_servicio_nunca_verifico(self, config: Any) -> None:
        """Si no hay verificaciones, se sugiere revisar el servicio."""
        from src.notifications.telegram import TelegramNotifier
        from src.broker.connection_state import EstadoConexion

        texto = TelegramNotifier(config).formatear_health_check(
            EstadoConexion(), TradingStateStore(config.state_path("trading_state")).obtener_pausa(), False
        )

        assert "health-check.service" in texto
