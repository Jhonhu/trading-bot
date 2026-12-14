"""Servicio de vigilancia de la conexión con IBGateway.

SERVICIO SEPARADO — se ejecuta como ``health-check.service``, distinto de
``trading-bot.service``. Los dos procesos son independientes y no comparten
memoria: se comunican, si acaso, a través de archivos de estado distintos.

Por qué existe
--------------
IBGateway **se desconecta cada domingo** por diseño de Interactive Brokers. La
reconexión exige interfaz gráfica, login y 2FA: no se puede automatizar, y no
por falta de ganas sino porque IB lo impide a propósito como medida de
seguridad. Este servicio no intenta reconectar. Solo **detecta y avisa**.

Alcance deliberadamente limitado
--------------------------------
Este archivo **NUNCA** debe implementar validación de ``account_number`` ni
ninguna consulta relacionada con cuentas de trading. Esa responsabilidad es
exclusiva de ``trading-bot.service`` (ver ``src/broker/ib_integration.py``).

La razón es de diseño, no de pereza: si este servicio se conectara a la API de
IB para consultar cuentas, tendría que abrir su propia sesión con un
``clientId`` distinto, competiría con el bot por la conexión, y un fallo aquí
podría tumbar la sesión del que sí opera. Se queda en dos comprobaciones que no
requieren sesión: Docker y un socket TCP.

Verificación dual
-----------------
1. ¿``docker ps`` muestra el container como ``Up``?
2. ¿El puerto 4001 acepta una conexión TCP?

Si **cualquiera** de las dos falla, se considera desconexión. Hacen falta las
dos porque fallan de forma distinta: el container puede estar ``Up`` con
IBGateway colgado por dentro (socket muerto), y el socket puede tardar en
cerrarse tras un ``docker stop``.
"""

from __future__ import annotations

import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from types import FrameType
from typing import Optional

from src.broker.connection_state import ConnectionStateStore, EstadoConexion
from src.config import Config, ConfigError, load_config
from src.heartbeat import Latido
from src.logger_config import get_logger, setup_logging
from src.notifications.telegram import TelegramNotifier
from src.watchdog_latido import VigilanteDeLatido
from src.timeutils import (
    a_iso_utc,
    ahora_mercado,
    ahora_utc,
    desde_iso_utc,
    en_ventana_domingo,
    formatear_duracion,
    formatear_para_usuario,
    parsear_hora,
)

logger = get_logger(__name__)


@dataclass
class ResultadoVerificacion:
    """Resultado de una verificación dual de conectividad.

    Attributes:
        docker_ok: ``True`` si el container aparece como ``Up``.
        socket_ok: ``True`` si el puerto 4001 acepta conexión TCP.
        detalle: Explicación legible de lo encontrado.
        momento: Instante de la verificación.
    """

    docker_ok: bool
    socket_ok: bool
    detalle: str
    momento: datetime

    @property
    def conectado(self) -> bool:
        """``True`` solo si ambas verificaciones pasan."""
        return self.docker_ok and self.socket_ok

    @property
    def motivo_fallo(self) -> str:
        """Descripción corta de qué falló.

        Returns:
            ``"docker"``, ``"socket"``, ``"docker+socket"`` o cadena vacía.
        """
        fallos = []
        if not self.docker_ok:
            fallos.append("docker")
        if not self.socket_ok:
            fallos.append("socket")
        return "+".join(fallos)


class VerificadorConexion:
    """Ejecuta la verificación dual de conectividad con IBGateway.

    Attributes:
        config: Configuración global.
    """

    def __init__(self, config: Config) -> None:
        """Inicializa el verificador.

        Args:
            config: Configuración global.
        """
        self.config = config

    @property
    def nombre_container(self) -> str:
        """Nombre del container, leído de ``general.docker_container_name``.

        Declaración única en config.yaml: ningún módulo lo hardcodea.
        """
        return self.config.docker_container_name

    def verificar_docker(self) -> tuple[bool, str]:
        """Comprueba si el container de IBGateway está corriendo.

        Returns:
            Tupla ``(ok, detalle)``.
        """
        timeout = int(self.config.health_check.get("docker_command_timeout_seconds", 10))

        try:
            proceso = subprocess.run(
                [
                    "docker",
                    "ps",
                    "--filter",
                    f"name=^{self.nombre_container}$",
                    "--format",
                    "{{.Names}}\t{{.Status}}",
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError:
            return False, (
                "No se encontró el comando 'docker'. ¿Está instalado y en el PATH del "
                "usuario que corre el servicio?"
            )
        except subprocess.TimeoutExpired:
            return False, f"'docker ps' no respondió en {timeout} segundos."
        except OSError as error:
            return False, f"Error al ejecutar 'docker ps': {error}"

        if proceso.returncode != 0:
            return False, (
                f"'docker ps' devolvió código {proceso.returncode}: "
                f"{proceso.stderr.strip()[:200]}"
            )

        salida = proceso.stdout.strip()
        if not salida:
            return False, (
                f"El container '{self.nombre_container}' no aparece en 'docker ps'. "
                f"Está detenido o no existe."
            )

        # Formato: "nombre\tUp 3 days"
        primera = salida.splitlines()[0]
        partes = primera.split("\t")
        estado = partes[1] if len(partes) > 1 else ""

        if not estado.startswith("Up"):
            return False, f"El container existe pero su estado es '{estado}', no 'Up'."

        return True, f"Container '{self.nombre_container}': {estado}"

    def verificar_socket(self) -> tuple[bool, str]:
        """Comprueba si el puerto de IBGateway acepta conexiones TCP.

        Returns:
            Tupla ``(ok, detalle)``.
        """
        host = str(self.config.interactive_brokers["host"])
        puerto = int(self.config.interactive_brokers["port"])
        timeout = float(self.config.health_check.get("socket_timeout_seconds", 5))

        try:
            with socket.create_connection((host, puerto), timeout=timeout):
                return True, f"Puerto {puerto} acepta conexiones TCP."
        except socket.timeout:
            return False, (
                f"El puerto {puerto} no respondió en {timeout:.0f}s. El container puede estar "
                f"'Up' pero con IBGateway colgado por dentro."
            )
        except ConnectionRefusedError:
            return False, (
                f"El puerto {puerto} rechazó la conexión. IBGateway no está escuchando: "
                f"probablemente la sesión se cerró y hace falta login por VNC."
            )
        except OSError as error:
            return False, f"Error de socket en {host}:{puerto}: {error}"

    def verificar(self) -> ResultadoVerificacion:
        """Ejecuta ambas verificaciones.

        Returns:
            El resultado combinado.
        """
        docker_ok, detalle_docker = self.verificar_docker()
        socket_ok, detalle_socket = self.verificar_socket()

        return ResultadoVerificacion(
            docker_ok=docker_ok,
            socket_ok=socket_ok,
            detalle=f"{detalle_docker} | {detalle_socket}",
            momento=ahora_utc(),
        )


class HealthCheckService:
    """Servicio que vigila la conexión y alerta con criterio diferenciado.

    Attributes:
        config: Configuración global.
        verificador: Verificador dual.
        estado: Almacén de ``connection_status.json``.
        telegram: Notificador.
    """

    def __init__(self, config: Config) -> None:
        """Inicializa el servicio.

        Args:
            config: Configuración global.
        """
        self.config = config
        self.verificador = VerificadorConexion(config)
        self.estado = ConnectionStateStore(
            config.state_path("connection_state"),
            int(config.health_check.get("max_disconnection_history", 50)),
        )
        self.telegram = TelegramNotifier(config)
        # Vigilancia del bucle principal de trading-bot.service. Este servicio
        # solo LEE el latido; escribirlo es cosa del otro proceso.
        self.latido = Latido(config.state_path("heartbeat"))
        self.vigilante_latido = VigilanteDeLatido(
            umbral_minutos=float(config.health_check.get("heartbeat_stale_alert_minutes", 5))
        )
        self._corriendo = False

    def revisar_latido(self) -> None:
        """Comprueba que el bucle principal del bot siga dando vueltas.

        Es una verificación **independiente** de la del socket y el container:
        el 21/08/2026 ambos estaban perfectos mientras el bucle llevaba 11
        horas bloqueado con una posición abierta.
        """
        decision = self.vigilante_latido.evaluar(self.latido.leer())

        if decision.alertar_colgado:
            self.telegram.enviar(
                f"🚨 *El bot está vivo pero NO responde*\n\n"
                f"El bucle principal lleva *{decision.minutos_sin_latido:.0f} minutos* sin "
                f"dar señales de vida (pid {decision.pid}).\n\n"
                f"El proceso existe y `systemctl status` lo dará por bueno, pero no está "
                f"vigilando posiciones, ni ejecutando tareas, ni atendiendo tus comandos "
                f"de Telegram.\n\n"
                f"Las órdenes de protección (stop-loss y profit target, TIF=GTC con "
                f"vínculo OCA) siguen ACTIVAS en Interactive Brokers: viven en sus "
                f"servidores, no en el bot.\n\n"
                f"Para recuperarlo:\n"
                f"`sudo systemctl restart trading-bot`",
                critica=True,
            )

        if decision.alertar_recuperado:
            self.telegram.enviar(
                f"✅ *El bucle principal volvió a responder*\n\n"
                f"Estuvo {decision.minutos_sin_latido:.0f} minutos sin latir.",
                critica=True,
            )

    # ------------------------------------------------------------- alertas
    def _es_desconexion_esperada(self, momento_mercado: datetime) -> bool:
        """Indica si la desconexión cae en la ventana normal del domingo.

        Args:
            momento_mercado: Instante actual, en zona de mercado.

        Returns:
            ``True`` si es domingo dentro de la ventana configurada.
        """
        inicio = parsear_hora(str(self.config.health_check.get("sunday_window_start", "15:00")))
        fin = parsear_hora(str(self.config.health_check.get("sunday_window_end", "17:00")))
        return en_ventana_domingo(momento_mercado, inicio, fin)

    def _mensaje_desconexion(
        self,
        resultado: ResultadoVerificacion,
        esperada: bool,
        duracion_horas: float,
    ) -> str:
        """Construye el mensaje de alerta según la gravedad.

        Args:
            resultado: Resultado de la verificación.
            esperada: Si cae en la ventana normal del domingo.
            duracion_horas: Horas que lleva caída.

        Returns:
            Mensaje listo para Telegram.
        """
        umbral = float(self.config.health_check.get("critical_alert_after_hours", 24))
        ahora = formatear_para_usuario(
            ahora_utc(), self.config.user_timezone, self.config.market_timezone
        )

        instrucciones = (
            "*Cómo reconectar* (requiere GUI — IB no permite automatizarlo):\n"
            "1. Conéctate por VNC al puerto 5900 del droplet\n"
            "2. Haz login en IBGateway y completa el 2FA\n"
            "3. Verifica que el estado diga `Connected`\n"
            "4. ⚠️ Confirma que la cuenta sea la correcta según tu `TRADING_MODE`\n"
            "   (si te logueas en la cuenta equivocada, el bot lo detectará al reconectar "
            "y se auto-pausará, pero es mejor evitarlo)"
        )

        if duracion_horas >= umbral:
            return (
                f"🚨🚨 *DESCONEXIÓN PROLONGADA* 🚨🚨\n\n"
                f"IBGateway lleva *{duracion_horas:.1f} horas* desconectado, por encima del "
                f"umbral de {umbral:.0f} h.\n\n"
                f"Container Docker: {'✅' if resultado.docker_ok else '❌'}\n"
                f"Puerto 4001: {'✅' if resultado.socket_ok else '❌'}\n"
                f"{resultado.detalle}\n\n"
                f"{instrucciones}\n\n"
                f"_{ahora}_"
            )

        if esperada:
            return (
                f"🟡 *Desconexión de domingo (esperada)*\n\n"
                f"IBGateway se desconectó dentro de la ventana normal del domingo. Esto pasa "
                f"cada semana por diseño de Interactive Brokers y no indica ningún problema.\n\n"
                f"{resultado.detalle}\n\n"
                f"{instrucciones}\n\n"
                f"_{ahora}_"
            )

        return (
            f"🔴 *DESCONEXIÓN INESPERADA*\n\n"
            f"IBGateway se desconectó fuera de la ventana normal del domingo.\n\n"
            f"Container Docker: {'✅' if resultado.docker_ok else '❌'}\n"
            f"Puerto 4001: {'✅' if resultado.socket_ok else '❌'}\n"
            f"{resultado.detalle}\n\n"
            f"Mientras esté caído, el bot no puede analizar ni abrir posiciones nuevas. "
            f"Las órdenes de protección (stop-loss y profit target, TIF=GTC con vínculo OCA) "
            f"de tus posiciones abiertas siguen ACTIVAS en los servidores de IB y no dependen "
            f"de esta conexión.\n\n"
            f"{instrucciones}\n\n"
            f"_{ahora}_"
        )

    def _debe_alertar(self, estado: EstadoConexion, duracion_horas: float) -> bool:
        """Decide si toca (re)enviar la alerta de desconexión.

        Se evita spamear en dos frentes. Primero, una desconexión que aún no ha
        durado ``alert_after_minutes`` no se anuncia: el reinicio nocturno de
        IBGateway (23:45 UTC, casi todos los días) tumba el container durante
        aproximadamente un minuto, y avisar de eso es exactamente el ruido que
        hace que se dejen de leer las alertas de verdad. Retrasar el aviso no
        expone capital: el stop y el target son órdenes GTC que viven en los
        servidores de IB, no en el bot.

        Segundo, superado el umbral la alerta sale una sola vez, y después se
        repite cada hora solo si ya se pasó el umbral crítico.

        Args:
            estado: Estado de conexión actual.
            duracion_horas: Horas que lleva caída.

        Returns:
            ``True`` si hay que enviar alerta ahora.
        """
        minimo_minutos = float(self.config.health_check.get("alert_after_minutes", 10))
        if duracion_horas * 60 < minimo_minutos:
            return False

        ultima = desde_iso_utc(estado.ultima_alerta_utc)
        if ultima is None:
            return True

        umbral = float(self.config.health_check.get("critical_alert_after_hours", 24))
        if duracion_horas < umbral:
            return False

        # Superado el umbral: recordatorio cada hora.
        return (ahora_utc() - ultima).total_seconds() >= 3600

    # ------------------------------------------------------------- ciclo
    def ejecutar_una_vez(self) -> ResultadoVerificacion:
        """Corre una verificación y actualiza estado y alertas.

        Returns:
            El resultado de la verificación.
        """
        # Primero el latido, y fuera de las ramas de conexión: son fallos
        # independientes. Un bucle colgado convive perfectamente con un socket
        # sano, que es justo lo que hizo invisible el incidente de 11 horas.
        self.revisar_latido()

        resultado = self.verificador.verificar()
        estado_previo = self.estado.leer()
        momento_mercado = ahora_mercado(self.config.market_timezone)

        # --- Conexión OK ---------------------------------------------------------
        if resultado.conectado:
            if estado_previo.desconectado_desde_utc:
                inicio = desde_iso_utc(estado_previo.desconectado_desde_utc)
                duracion = formatear_duracion(ahora_utc() - inicio) if inicio else "?"

                # Se avisó de la caída solo si llegó a superar el umbral. Cerrar
                # el episodio va SIEMPRE —si no, quedaría abierto para siempre en
                # el historial de /health_log—, pero anunciar el final de algo que
                # nunca se anunció deja al usuario buscando una alerta que no
                # existe.
                hubo_alerta = estado_previo.ultima_alerta_utc is not None
                self.estado.registrar_reconexion()

                if hubo_alerta:
                    self.telegram.enviar(
                        f"✅ *Conexión con IBGateway restaurada*\n\n"
                        f"Estuvo caída {duracion}.\n"
                        f"{resultado.detalle}\n\n"
                        f"El bot de trading revalidará la cuenta automáticamente al reconectar, "
                        f"sin necesidad de reiniciar el servicio."
                    )
            else:
                self.estado.actualizar_verificacion(True, True, resultado.momento)
            return resultado

        # --- Desconexión ---------------------------------------------------------
        esperada = self._es_desconexion_esperada(momento_mercado)
        estado_actual = self.estado.registrar_desconexion(
            motivo=f"{resultado.motivo_fallo}: {resultado.detalle}",
            esperada=esperada,
            momento=resultado.momento,
        )

        duracion_horas = estado_actual.duracion_desconexion or 0.0

        if self._debe_alertar(estado_previo, duracion_horas):
            self.telegram.enviar(
                self._mensaje_desconexion(resultado, esperada, duracion_horas),
                critica=not esperada or duracion_horas >= 24,
            )
            self.estado.marcar_alerta_enviada(resultado.momento)

        return resultado

    def ejecutar(self) -> None:
        """Bucle principal del servicio. Bloquea hasta recibir señal de parada."""
        intervalo = int(self.config.health_check.get("check_interval_minutes", 1)) * 60

        estado_inicial = self.estado.leer()
        estado_inicial.servicio_iniciado_utc = a_iso_utc(ahora_utc())
        self.estado.escribir(estado_inicial)

        logger.info(
            "health-check.service iniciado. Verificando container '%s' y puerto %s cada %s s.",
            self.config.docker_container_name,
            self.config.interactive_brokers["port"],
            intervalo,
        )

        self._corriendo = True
        while self._corriendo:
            try:
                resultado = self.ejecutar_una_vez()
                logger.info(
                    "Verificación: docker=%s socket=%s | %s",
                    "OK" if resultado.docker_ok else "FALLO",
                    "OK" if resultado.socket_ok else "FALLO",
                    resultado.detalle,
                )
            except Exception as error:
                # El servicio de vigilancia nunca debe morir: si muere, nadie
                # avisa de que IBGateway se cayó.
                logger.exception("Error no controlado en la verificación: %s", error)

            # Se duerme en tramos cortos para responder rápido a SIGTERM.
            for _ in range(intervalo):
                if not self._corriendo:
                    break
                time.sleep(1)

    def detener(self, señal: Optional[int] = None, marco: Optional[FrameType] = None) -> None:
        """Detiene el servicio de forma ordenada.

        Args:
            señal: Número de señal recibida.
            marco: Marco de pila. No se usa; lo exige la firma de ``signal``.
        """
        logger.info("Deteniendo health-check.service (señal=%s)...", señal)
        self._corriendo = False


def main() -> int:
    """Arranca el servicio de vigilancia.

    Returns:
        Código de salida del proceso.
    """
    try:
        config = load_config()
    except ConfigError as error:
        print(
            f"ERROR DE CONFIGURACIÓN — health-check no puede arrancar:\n{error}",
            file=sys.stderr,
        )
        return 1

    setup_logging(
        directorio_logs=config.log_directory,
        nivel=str(config.general.get("log_level", "INFO")),
        zona_mercado=config.market_timezone,
        zona_usuario=config.user_timezone,
        nombre_archivo="health_check.log",
    )

    servicio = HealthCheckService(config)
    signal.signal(signal.SIGTERM, servicio.detener)
    signal.signal(signal.SIGINT, servicio.detener)

    servicio.ejecutar()
    logger.info("health-check.service terminado de forma ordenada.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
