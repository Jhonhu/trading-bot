"""Notificaciones y comandos interactivos por Telegram.

Se habla directamente con la API HTTP de Telegram usando ``requests``, en lugar
de ``python-telegram-bot``. Motivo: esa librería está construida sobre asyncio y
quiere ser dueña del bucle de eventos, igual que ``ib_insync``. Hacerlas
convivir exige parches de ``nest_asyncio`` y, cuando falla, el síntoma es que el
bot deja de recibir los avisos de fill de sus órdenes.

Arquitectura
------------
* :class:`TelegramNotifier` — envío de mensajes y catálogo de formatos. Lo usan
  todos los módulos como callback de alerta.
* :class:`TelegramCommands` — un hilo secundario hace *long-polling* de
  ``getUpdates`` y encola los comandos. El hilo principal los desencola con
  :meth:`TelegramCommands.procesar_pendientes` y los ejecuta. **Toda la lógica
  de trading corre en el hilo principal**; este hilo solo hace HTTP.

Seguridad
---------
Solo se atienden mensajes provenientes de ``authorized_chat_id``. Cualquier otro
se **ignora en silencio** (no se responde al remitente, para no confirmarle que
el bot existe) pero se **registra en el log con nivel WARNING**, incluyendo
chat_id, timestamp y contenido. Ese registro es la única forma de enterarse si
el token del bot se filtrara alguna vez.
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import requests

from src.broker.connection_state import EstadoConexion, RegistroDesconexion
from src.logger_config import get_logger
from src.timeutils import (
    a_iso_utc,
    ahora_utc,
    desde_iso_utc,
    formatear_duracion,
    formatear_para_usuario,
)
from src.trading.state_store import EstadoDePausa, EstadoPausa, Recomendacion, TipoRecomendacion

logger = get_logger(__name__)

# Límite duro de la API de Telegram por mensaje.
MAX_CARACTERES_MENSAJE = 4000


@dataclass
class ComandoRecibido:
    """Un comando encolado por el hilo de polling.

    Attributes:
        comando: Nombre sin la barra, en minúsculas.
        argumentos: Argumentos separados por espacio.
        chat_id: Chat de origen (ya validado como autorizado).
        texto_original: Mensaje completo tal como llegó.
        recibido_utc: Cuándo se recibió.
    """

    comando: str
    argumentos: List[str]
    chat_id: str
    texto_original: str
    recibido_utc: str


class TelegramNotifier:
    """Envía mensajes y construye los formatos del catálogo.

    Attributes:
        config: Configuración global.
        chat_autorizado: Único chat que recibe mensajes y puede dar órdenes.
    """

    def __init__(self, config: Any, sesion: Optional[Any] = None) -> None:
        """Inicializa el notificador.

        Args:
            config: Configuración global.
            sesion: Sesión HTTP ya construida. Solo se pasa en tests.
        """
        self.config = config
        self._token = str(config.telegram.get("bot_token", "") or "")
        self.chat_autorizado = str(config.telegram.get("authorized_chat_id", "") or "")
        self._sesion = sesion if sesion is not None else requests.Session()
        self._habilitado = bool(self._token and self.chat_autorizado)

        if not self._habilitado:
            logger.error(
                "Telegram no está configurado (falta TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID). "
                "El bot operará, pero NO podrás recibir recomendaciones ni usar /execute, "
                "/pausar ni ninguna alerta crítica."
            )

    @property
    def _url_base(self) -> str:
        """URL base de la API para este bot."""
        return f"https://api.telegram.org/bot{self._token}"

    # ------------------------------------------------------------------ envío
    def enviar(self, mensaje: str, critica: bool = False) -> bool:
        """Envía un mensaje al chat autorizado.

        Args:
            mensaje: Texto a enviar. Admite Markdown ligero de Telegram.
            critica: Si es ``True``, se registra en el log con nivel CRITICAL
                y el mensaje se marca visualmente.

        Returns:
            ``True`` si se envió al menos un fragmento correctamente.
        """
        if not self._habilitado:
            logger.warning("Mensaje no enviado (Telegram sin configurar): %.200s", mensaje)
            return False

        if critica:
            logger.critical("ALERTA TELEGRAM: %.500s", mensaje)

        enviado_alguno = False
        for fragmento in self._dividir(mensaje):
            if self._enviar_fragmento(fragmento):
                enviado_alguno = True
        return enviado_alguno

    def _enviar_fragmento(self, texto: str) -> bool:
        """Envía un fragmento, con reintento sin formato si el parseo falla.

        Telegram rechaza con HTTP 400 un mensaje cuyo Markdown esté mal
        balanceado (por ejemplo, un guion bajo suelto dentro de un mensaje de
        error de IB). Como una alerta crítica NUNCA debe perderse por un
        problema de formato, si el envío con formato falla se reintenta en
        texto plano.

        Args:
            texto: Fragmento a enviar.

        Returns:
            ``True`` si se envió.
        """
        for parse_mode in ("Markdown", None):
            carga: Dict[str, Any] = {
                "chat_id": self.chat_autorizado,
                "text": texto,
                "disable_web_page_preview": True,
            }
            if parse_mode:
                carga["parse_mode"] = parse_mode

            try:
                respuesta = self._sesion.post(
                    f"{self._url_base}/sendMessage", json=carga, timeout=15
                )
            except requests.RequestException as error:
                logger.error("Fallo de red al enviar a Telegram: %s", error)
                return False

            if respuesta.status_code == 200:
                return True

            if respuesta.status_code == 400 and parse_mode:
                logger.warning(
                    "Telegram rechazó el formato Markdown; se reintenta en texto plano."
                )
                continue

            logger.error(
                "Telegram devolvió %s al enviar: %.200s",
                respuesta.status_code,
                respuesta.text,
            )
            return False

        return False

    @staticmethod
    def _dividir(mensaje: str) -> List[str]:
        """Parte un mensaje largo en fragmentos que Telegram acepte.

        Se corta por líneas para no romper el formato a la mitad de una
        palabra.

        Args:
            mensaje: Texto completo.

        Returns:
            Lista de fragmentos.
        """
        if len(mensaje) <= MAX_CARACTERES_MENSAJE:
            return [mensaje]

        fragmentos: List[str] = []
        actual: List[str] = []
        largo = 0

        for linea in mensaje.split("\n"):
            if largo + len(linea) + 1 > MAX_CARACTERES_MENSAJE and actual:
                fragmentos.append("\n".join(actual))
                actual, largo = [], 0
            actual.append(linea)
            largo += len(linea) + 1

        if actual:
            fragmentos.append("\n".join(actual))
        return fragmentos

    def _ahora_legible(self) -> str:
        """Hora actual formateada en zona del usuario y de mercado.

        Returns:
            Texto listo para insertar en un mensaje.
        """
        return formatear_para_usuario(
            ahora_utc(), self.config.user_timezone, self.config.market_timezone
        )

    # ================================================== CATÁLOGO DE MENSAJES
    def enviar_resultado_estrategia(self, resultado: Any) -> bool:
        """Envía el resultado de un ciclo de análisis para un símbolo.

        Args:
            resultado: ``ResultadoEstrategia`` producido por la estrategia.

        Returns:
            ``True`` si se envió.
        """
        if resultado.recomendacion is not None:
            return self.enviar(self.formatear_recomendacion(resultado.recomendacion, resultado))

        partes = [f"ℹ️ *{resultado.simbolo}* — sin recomendación de entrada"]
        if resultado.motivo_sin_recomendacion:
            partes.append(f"\n{resultado.motivo_sin_recomendacion}")
        if resultado.bloqueos:
            partes.append("\n*Bloqueos aplicados:*")
            partes.extend(f"• {b}" for b in resultado.bloqueos)
        if resultado.advertencias:
            partes.append("\n*Advertencias:*")
            partes.extend(f"• {a}" for a in resultado.advertencias)
        partes.append(f"\n_{self._ahora_legible()}_")

        return self.enviar("\n".join(partes))

    def formatear_recomendacion(self, recomendacion: Recomendacion, resultado: Any = None) -> str:
        """Construye el mensaje de una recomendación.

        El formato distingue con claridad los dos tipos, porque confundirlos es
        justo lo que la prevención de apilamiento busca evitar.

        Args:
            recomendacion: Recomendación a formatear.
            resultado: ``ResultadoEstrategia`` asociado, si se tiene.

        Returns:
            Mensaje listo para enviar.
        """
        vence = desde_iso_utc(recomendacion.valida_hasta_utc)
        vence_texto = (
            formatear_para_usuario(vence, self.config.user_timezone, self.config.market_timezone)
            if vence
            else "desconocido"
        )

        # ---------------------------------------------------- estado actual
        if recomendacion.tipo == TipoRecomendacion.ESTADO_ACTUAL.value:
            partes = [
                f"📊 *{recomendacion.simbolo} — ESTADO DE POSICIÓN ABIERTA*",
                "",
                "_Esto NO es una recomendación de entrada nueva._ Ya tienes una posición "
                "abierta en este símbolo, y el bot nunca sugiere una segunda entrada encima: "
                "apilar exposición rompería el límite de riesgo por operación.",
                "",
                f"*Sugerencia del análisis:* {recomendacion.accion}",
                f"*Confianza:* {recomendacion.confianza:.0%}",
                "",
                recomendacion.razonamiento,
                "",
                f"_{self._ahora_legible()}_",
            ]
            if recomendacion.accion == "CERRAR":
                partes.insert(
                    6,
                    "⚠️ El análisis sugiere CERRAR. El bot no cierra posiciones por decisión "
                    "de análisis: tu stop-loss y profit target siguen activos y son los que "
                    "gobiernan la salida. Si quieres cerrar antes, hazlo tú desde IB.",
                )
            return "\n".join(partes)

        # ---------------------------------------------------- nueva entrada
        riesgo = (recomendacion.metadatos or {}).get("riesgo", {})
        stop = recomendacion.stop_loss or 0.0
        target = recomendacion.profit_target or 0.0
        precio = recomendacion.precio_referencia

        distancia_stop = (precio - stop) / precio * 100 if precio else 0.0
        distancia_target = (target - precio) / precio * 100 if precio else 0.0

        partes = [
            f"🎯 *{recomendacion.simbolo} — RECOMENDACIÓN DE ENTRADA*",
            "",
            f"*Acción:* {recomendacion.accion}",
            f"*Cantidad:* {recomendacion.cantidad} acciones",
            f"*Precio de referencia:* ${precio:.2f}",
            "",
            f"🛑 *Stop-loss:* ${stop:.2f}  (−{distancia_stop:.1f}%)",
            f"🎯 *Profit target:* ${target:.2f}  (+{distancia_target:.1f}%)",
            f"⚖️ *Relación R:B:* {riesgo.get('relacion_riesgo_beneficio', 0):.2f}",
            "",
            f"*Riesgo si salta el stop:* ${riesgo.get('riesgo_total_usd', 0):,.2f} "
            f"({riesgo.get('riesgo_pct_patrimonio', 0):.2%} del patrimonio)",
            f"*Capital comprometido:* ${riesgo.get('capital_comprometido', 0):,.2f}",
            f"*Confianza del análisis:* {recomendacion.confianza:.0%}",
            f"*Indicadores a favor:* {recomendacion.indicadores_a_favor}",
            "",
            f"*Razonamiento:*\n{recomendacion.razonamiento}",
        ]

        if resultado is not None and getattr(resultado, "advertencias", None):
            partes.append("\n*Advertencias:*")
            partes.extend(f"• {a}" for a in resultado.advertencias)

        partes.append("")
        partes.append(f"⏱ *Válida hasta:* {vence_texto}")

        if recomendacion.ejecutable:
            partes.extend(
                [
                    "",
                    f"Para ejecutarla automáticamente vía IB:",
                    f"`/execute {recomendacion.simbolo}`",
                    f"Para descartarla:",
                    f"`/skip {recomendacion.simbolo}`",
                    "",
                    "_Si dejas pasar la ventana de validez, /execute la rechazará y tendrás que "
                    f"pedir un análisis nuevo con `/reanalizar {recomendacion.simbolo}`._",
                ]
            )
        else:
            partes.extend(
                [
                    "",
                    "⚠️ *Este símbolo es de ejecución MANUAL.* El bot no colocará ninguna orden: "
                    "tienes que ejecutarla tú en el broker secundario.",
                    "",
                    f"Cuando la ejecutes, regístrala con:",
                    f"`/ttwo_abierta {recomendacion.cantidad} {precio:.2f}`",
                    "",
                    "_Así el bot sabrá que hay posición abierta y no te sugerirá una entrada "
                    "encima. El stop-loss y el target los administras tú en el broker secundario._",
                ]
            )

        partes.append(f"\n_{self._ahora_legible()}_")
        return "\n".join(partes)

    def enviar_informe_monitoreo(self, informe: Dict[str, Any]) -> bool:
        """Envía el resultado de un ciclo de monitoreo de posiciones.

        Args:
            informe: Diccionario devuelto por ``strategy.monitorear_posiciones``.

        Returns:
            ``True`` si se envió.
        """
        respuesta = informe.get("respuesta")
        if respuesta is None or not getattr(respuesta, "exitosa", False):
            mensaje = getattr(respuesta, "mensaje", "sin detalle")
            return self.enviar(
                f"⚠️ El monitoreo no obtuvo un análisis válido: {mensaje}\n\n"
                f"Tus posiciones siguen protegidas por sus órdenes GTC en IB, que no dependen "
                f"de Claude."
            )

        partes = ["🔍 *Monitoreo de posiciones*", ""]

        for analisis in respuesta.analisis:
            detalle = (informe.get("posiciones") or {}).get(analisis.simbolo, {})

            if detalle.get("precio_obsoleto"):
                partes.extend(
                    [
                        f"⏸ *{analisis.simbolo}* — {analisis.accion}",
                        f"   {detalle.get('cantidad', '?')} acciones a "
                        f"${detalle.get('precio_entrada', 0):.2f}",
                        f"   ⚠️ HALTED: último precio ${detalle.get('precio_actual', 0):.2f} "
                        f"(anterior a la suspensión). P&L no disponible.",
                        f"   {analisis.razonamiento}",
                        "",
                    ]
                )
                continue

            icono = "🔴" if detalle.get("pnl_no_realizado", 0) < 0 else "🟢"
            partes.extend(
                [
                    f"{icono} *{analisis.simbolo}* — {analisis.accion}",
                    f"   {detalle.get('cantidad', '?')} acciones a "
                    f"${detalle.get('precio_entrada', 0):.2f} → ${detalle.get('precio_actual', 0):.2f}",
                    f"   P&L: ${detalle.get('pnl_no_realizado', 0):,.2f} "
                    f"({detalle.get('pnl_no_realizado_pct', 0):+.2f}%)",
                    f"   {analisis.razonamiento}",
                    "",
                ]
            )

        partes.append(f"_{self._ahora_legible()}_")
        return self.enviar("\n".join(partes))

    def formatear_panorama(self, panorama: Any, max_candidatos: int = 6) -> str:
        """Construye el mensaje del panorama mecánico.

        El orden no es decorativo. Primero las posiciones abiertas y, dentro de
        ellas, la más cerca del stop: si el usuario solo lee la primera línea
        desde la pantalla de bloqueo, tiene que ser la que peligra. Los
        candidatos van después porque una compra que no se hace hoy se puede
        hacer mañana, y una posición que toca el stop no.

        Args:
            panorama: El :class:`~src.analysis.panorama.Panorama` a formatear.
            max_candidatos: Cuántos candidatos listar. Con 16 símbolos,
                enseñarlos todos sería una pared de texto que nadie lee.

        Returns:
            El mensaje ya formateado en Markdown.
        """
        if not panorama.filas:
            return f"📊 *Panorama*\n\n{panorama.motivo or 'Sin datos.'}"

        operables = sum(1 for fila in panorama.filas if fila.operable)
        vigilados = len(panorama.filas)
        detalle_universo = (
            f" — {operables} operables de {vigilados} vigilados"
            if vigilados != operables
            else ""
        )
        partes: List[str] = [
            f"📊 *Panorama* (cálculo mecánico, sin IA){detalle_universo}",
            "",
        ]

        posiciones = panorama.posiciones
        if posiciones:
            partes.append("*Posiciones abiertas*")
            for fila in posiciones:
                partes.extend(self._lineas_de_posicion(fila))
            partes.append("")

        candidatos = panorama.candidatos
        if candidatos:
            # No "Comprables ahora": el panorama solo mira la confluencia
            # mecánica, y una entrada pasa además por Claude (paso 5), que
            # rechaza ~87% de las señales que califican (M-10). Prometer
            # "comprable" hacía que /reanalizar pareciera fallar (17/11/2026).
            partes.append("*Candidatos (confluencia mecánica)*")
            partes.append(
                "   _Falta la aprobación de Claude: /reanalizar puede responder ESPERAR._"
            )
            for fila in candidatos[:max_candidatos]:
                partes.extend(self._lineas_de_candidato(fila))
            if len(candidatos) > max_candidatos:
                partes.append(f"   _…y {len(candidatos) - max_candidatos} más._")
            partes.append("")
        elif not posiciones:
            partes.extend(["Ningún símbolo alcanza la confluencia mínima ahora mismo.", ""])

        # Solo los OPERABLES en lo que sigue: el panorama vigila los 16
        # declarados para alimentar el libro sombra, y listar bloqueos o huecos
        # de datos de simbolos que el bot no puede tocar es ruido sobre el que
        # el usuario no puede actuar.
        bloqueados = [
            fila
            for fila in panorama.filas
            if fila.operable and fila.califica and fila.bloqueo
        ]
        if bloqueados:
            partes.append("*Califican pero el riesgo los bloquea*")
            for fila in bloqueados:
                partes.append(f"   • *{fila.simbolo}*: {fila.bloqueo}")
            partes.append("")

        sin_datos = [fila for fila in panorama.filas if fila.operable and fila.nota]
        if sin_datos:
            nombres = ", ".join(f"{fila.simbolo} ({fila.nota})" for fila in sin_datos)
            partes.extend([f"⚠️ Sin cifras: {nombres}", ""])

        # Las dos advertencias van SIEMPRE, no solo la primera vez. Son las dos
        # formas en que este mensaje puede engañar, y un pie de página que se
        # lee cien veces cuesta menos que una compra hecha sobre un supuesto
        # equivocado.
        partes.extend(
            [
                "_Señal sobre velas diarias: apenas cambia durante la sesión. "
                "Lo que se mueve cada media hora son los dólares y los porcentajes._",
                "_Los tamaños son un techo: el ciclo real puede recortarlos por "
                "correlación con la cartera._",
                f"_{self._ahora_legible()}_",
            ]
        )
        return "\n".join(partes)

    @staticmethod
    def _lineas_de_posicion(fila: Any) -> List[str]:
        """Formatea una posición abierta.

        Args:
            fila: Fila del panorama con ``hay_posicion``.

        Returns:
            Las líneas del bloque.
        """
        from src.analysis.panorama import Zona

        iconos = {
            Zona.BAJO_EL_STOP: "🔴",
            Zona.JUNTO_AL_STOP: "🟠",
            Zona.CAMINO: "⚪",
            Zona.JUNTO_AL_TARGET: "🟢",
            Zona.SOBRE_EL_TARGET: "🎯",
        }
        icono = iconos.get(fila.zona, "⚪")
        if fila.halted:
            icono = "⏸"

        lineas = [
            f"{icono} *{fila.simbolo}* — {fila.cantidad_abierta} acciones",
            f"   ${fila.precio_entrada:,.2f} → ${fila.precio:,.2f}"
            + (
                f"  ({fila.pnl_usd:+,.2f} USD, {fila.pnl_pct:+.2%})"
                if fila.pnl_usd is not None and fila.pnl_pct is not None
                else ""
            ),
        ]

        if fila.stop is not None and fila.target is not None:
            lineas.append(TelegramNotifier._linea_de_niveles(fila))
        else:
            lineas.append("   ⚠️ sin niveles conocidos")

        if fila.halted:
            lineas.append("   ⏸ HALTED: el precio está congelado y el P&L no es actual.")

        return lineas

    @staticmethod
    def _lineas_de_candidato(fila: Any) -> List[str]:
        """Formatea un símbolo comprable.

        Args:
            fila: Fila del panorama con ``es_candidato``.

        Returns:
            Las líneas del bloque.
        """
        return [
            f"🔹 *{fila.simbolo}* ${fila.precio:,.2f} — confluencia {fila.confluencia}/5",
            f"   {fila.cantidad} acciones = ${fila.capital_usd or 0:,.2f}  "
            f"(riesgo ${fila.riesgo_usd or 0:,.2f})",
            TelegramNotifier._linea_de_niveles(fila),
        ]

    def formatear_fila_panorama(self, fila: Any, momento: datetime) -> str:
        """Formatea un solo símbolo de la última pasada del panorama.

        Responde a ``/panorama SIMBOLO``. Reutiliza los formateadores del
        panorama completo para que el símbolo se lea igual en los dos mensajes.
        La hora va en la cabecera porque la fila puede tener hasta 30 minutos,
        y el precio, además, llega con ~15 minutos de retraso (dato diferido).

        Args:
            fila: Fila del panorama del símbolo pedido.
            momento: Cuándo se calculó esa pasada, en hora de mercado.

        Returns:
            El mensaje ya formateado.
        """
        partes: List[str] = [
            f"📊 *{fila.simbolo}* — panorama de las {momento:%H:%M} NY "
            f"(cálculo mecánico, sin IA)",
            "",
        ]

        if fila.hay_posicion:
            partes.extend(self._lineas_de_posicion(fila))
        elif fila.es_candidato:
            partes.extend(self._lineas_de_candidato(fila))
            # Igual que en el panorama completo: calificar no es poder comprar,
            # falta Claude (M-10).
            partes.append(
                "   _Falta la aprobación de Claude: /reanalizar puede responder ESPERAR._"
            )
        else:
            precio = f"${fila.precio:,.2f}" if fila.precio is not None else "sin precio"
            confluencia = (
                f"{fila.confluencia}/5" if fila.confluencia is not None else "sin dato"
            )
            partes.append(
                f"⚪ *{fila.simbolo}* {precio} — confluencia {confluencia} "
                f"(mínimo {fila.confluencia_minima})"
            )
            if fila.bloqueo:
                partes.append(f"   Califica, pero el riesgo lo bloquea: {fila.bloqueo}")
            elif not fila.califica:
                partes.append("   No alcanza la confluencia mínima.")
            if not fila.operable:
                partes.append("   _Vigilado, no operable: el bot no lo compra._")
            if fila.halted:
                partes.append("   ⏸ HALTED: el precio está congelado.")

        if fila.nota:
            partes.append(f"   _{fila.nota}_")

        partes.extend(
            [
                "",
                "_Señal sobre velas diarias: en el día solo cambia el precio "
                "(diferido ~15 min). La pasada se repite cada 30 min en sesión._",
            ]
        )
        return "\n".join(partes)

    @staticmethod
    def _linea_de_niveles(fila: Any) -> str:
        """Formatea la línea de stop y target de cualquier fila.

        Compartida entre posiciones y candidatos para que las dos enseñen los
        niveles con el mismo formato. Tolera porcentajes ausentes: un dato que
        falta debe costar un paréntesis vacío, nunca el mensaje entero — este
        aviso puede ser el que diga que una posición está tocando el stop.

        Args:
            fila: Fila del panorama con ``stop`` y ``target``.

        Returns:
            La línea ya formateada.
        """

        def pct(valor: Optional[float]) -> str:
            return "" if valor is None else f" ({valor:+.2%})"

        return (
            f"   stop ${fila.stop:,.2f}{pct(fila.pct_al_stop)}   "
            f"target ${fila.target:,.2f}{pct(fila.pct_al_target)}"
        )

    def enviar_panorama(self, panorama: Any, max_candidatos: int = 6) -> bool:
        """Envía el panorama mecánico.

        Args:
            panorama: El panorama a enviar.
            max_candidatos: Cuántos candidatos listar.

        Returns:
            ``True`` si se envió.
        """
        return self.enviar(self.formatear_panorama(panorama, max_candidatos))

    def formatear_consulta(
        self, respuesta: Any, datos: Optional[Dict[str, Any]] = None
    ) -> str:
        """Construye la respuesta de ``/pregunta`` y ``/analiza``.

        Tres decisiones de formato, y ninguna es estética:

        1. **El aviso de que no es ejecutable va arriba**, antes del texto de
           Claude. Si fuera un pie de página, se leería después de haber creído
           la recomendación.
        2. **El coste va en el propio mensaje.** Un presupuesto solo cambia
           comportamiento si se ve en el momento de gastarlo, no en un
           ``/status`` que nadie abre.
        3. **Los datos mecánicos se enseñan aunque Claude no conteste.** Una
           respuesta degradada útil vale más que un "no hay presupuesto".

        Args:
            respuesta: La ``RespuestaConsulta`` devuelta por el analizador.
            datos: Datos mecánicos de ``/analiza``, si los hubo.

        Returns:
            El mensaje ya formateado en Markdown.
        """
        partes: List[str] = []

        if datos:
            partes.extend(self._lineas_de_datos_externos(datos))

        if respuesta.exitosa:
            partes.extend(
                [
                    "💬 *Consulta informativa* — el bot NO puede ejecutar nada de esto.",
                    "",
                    respuesta.texto,
                    "",
                ]
            )
        else:
            partes.extend([f"⚠️ {respuesta.motivo}", ""])

        if respuesta.costo_usd > 0:
            partes.append(
                f"_Costó ${respuesta.costo_usd:.4f} · quedan ${respuesta.restante_usd:.2f} del "
                f"cupo de consultas y {respuesta.consultas_restantes_hoy} consulta(s) hoy._"
            )
        elif not respuesta.exitosa:
            partes.append(
                f"_Quedan ${respuesta.restante_usd:.2f} del cupo y "
                f"{respuesta.consultas_restantes_hoy} consulta(s) hoy._"
            )

        return "\n".join(partes).strip()

    @staticmethod
    def _lineas_de_datos_externos(datos: Dict[str, Any]) -> List[str]:
        """Formatea los datos mecánicos de un símbolo fuera del universo.

        Args:
            datos: Lo que devolvió ``strategy.datos_de_simbolo_externo``.

        Returns:
            Las líneas del bloque, con la advertencia de parámetros prestados.
        """
        simbolo = datos.get("simbolo", "?")
        precio = datos.get("precio")
        lineas = [f"🔎 *{simbolo}* — fuera del universo del bot", ""]

        if precio is not None:
            lineas.append(f"Precio: ${precio:,.2f} ({datos.get('tipo_de_dato', '?')})")
        else:
            lineas.append("Precio: no disponible")

        tecnico = datos.get("tecnico")
        if tecnico:
            lineas.append(
                f"Confluencia: {tecnico.get('alcistas', '?')}/5 alcistas, "
                f"{tecnico.get('bajistas', '?')}/5 bajistas"
            )

        niveles = datos.get("niveles_mecanicos")
        if niveles:
            lineas.append(
                f"Niveles mecánicos: stop ${niveles['stop']:,.2f} "
                f"({niveles['pct_al_stop']:+.2%}), target ${niveles['target']:,.2f} "
                f"({niveles['pct_al_target']:+.2%})"
            )

        criticas = datos.get("noticias_criticas") or []
        if criticas:
            lineas.append(f"Noticias CRITICAL: {len(criticas)}")

        if datos.get("halted"):
            lineas.append("⏸ HALTED ahora mismo.")

        errores = datos.get("errores") or []
        if errores:
            lineas.append(f"⚠️ Faltó: {'; '.join(errores)}")

        # La advertencia no es un detalle: un RSI y unas Bollinger calibradas
        # para otra acción descolocan la lectura, y sin decirlo el usuario leería
        # la confluencia como si estuviera hecha para este símbolo.
        lineas.extend(
            [
                f"_Indicadores con los parámetros de {datos.get('parametros_prestados_de', '?')}: "
                f"{simbolo} no tiene configuración propia, así que la lectura puede estar "
                f"descolocada si su volatilidad es distinta._",
                f"_El bot NO puede operar {simbolo}: no está en symbols_config.yaml._",
                "",
            ]
        )
        return lineas

    # ------------------------------------------------------------- comandos
    def formatear_health_check(
        self,
        conexion: EstadoConexion,
        pausa: EstadoDePausa,
        ib_conectado: bool,
    ) -> str:
        """Construye la respuesta de ``/health_check``.

        Lee los DOS archivos de estado (conexión y trading) para que el usuario
        no tenga que ejecutar dos comandos distintos para saber si todo está
        bien.

        Args:
            conexion: Estado escrito por health-check.service.
            pausa: Estado de pausa escrito por trading-bot.service.
            ib_conectado: Si la sesión del propio bot con IB está viva.

        Returns:
            Mensaje listo para enviar.
        """
        partes = ["🏥 *Estado de salud*", "", "*Conexión con IBGateway*"]

        if conexion.conectado:
            partes.append("✅ Conectado (Docker `Up` y puerto 4001 responde)")
        else:
            desde = desde_iso_utc(conexion.desconectado_desde_utc)
            duracion = formatear_duracion(ahora_utc() - desde) if desde else "desconocido"
            partes.extend(
                [
                    f"❌ Desconectado desde hace {duracion}",
                    f"   Container Docker: {'✅' if conexion.docker_ok else '❌'}",
                    f"   Puerto 4001: {'✅' if conexion.socket_ok else '❌'}",
                    f"   Motivo: {conexion.ultimo_motivo or 'no registrado'}",
                ]
            )

        partes.append(f"Sesión del bot con IB: {'✅ activa' if ib_conectado else '❌ caída'}")

        ultima = desde_iso_utc(conexion.ultima_verificacion_utc)
        if ultima:
            partes.append(
                f"Última verificación: "
                f"{formatear_para_usuario(ultima, self.config.user_timezone, self.config.market_timezone)}"
            )
        else:
            partes.append(
                "⚠️ Nunca se ha registrado una verificación. ¿Está corriendo "
                "health-check.service?"
            )

        # --- Estado de pausa (segundo archivo) ---------------------------------
        partes.extend(["", "*Estado de trading*"])

        if not pausa.esta_pausado:
            partes.append("✅ Operación normal, sin pausas activas")
        elif pausa.estado == EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA.value:
            partes.extend(
                [
                    "🚨 `pausado_por_discrepancia_cuenta`",
                    f"   {pausa.motivo}",
                    "   Se suspendieron TODAS las consultas de posiciones, no solo las "
                    "entradas nuevas.",
                    "   Tu capital sigue protegido: las órdenes GTC con OCA ya colocadas "
                    "viven en IB.",
                ]
            )
        else:
            origen = {
                "usuario": "activada por ti con /pausar",
                "limite_riesgo": "activada automáticamente al tocar un límite de riesgo",
            }.get(pausa.origen, pausa.origen)
            partes.extend(
                [
                    f"🛑 `pausado_manual` ({origen})",
                    f"   {pausa.motivo}",
                    "   El monitoreo y la protección de posiciones abiertas siguen activos.",
                    "   Usa /reanudar para volver a operar.",
                ]
            )

        partes.append(f"\n_{self._ahora_legible()}_")
        return "\n".join(partes)

    def formatear_reconnect_status(self, conexion: EstadoConexion) -> str:
        """Construye la respuesta de ``/reconnect_status``.

        Args:
            conexion: Estado de conexión.

        Returns:
            Mensaje listo para enviar.
        """
        if conexion.conectado:
            ultima = conexion.historial[0] if conexion.historial else None
            texto = ["✅ *Conectado ahora mismo*"]
            if ultima and ultima.get("fin_utc"):
                fin = desde_iso_utc(ultima["fin_utc"])
                texto.append(
                    f"\nÚltima desconexión: duró {ultima.get('duracion_minutos', 0):.0f} minutos "
                    f"y se resolvió el "
                    f"{formatear_para_usuario(fin, self.config.user_timezone, self.config.market_timezone)}."
                    if fin
                    else ""
                )
            return "\n".join(t for t in texto if t)

        desde = desde_iso_utc(conexion.desconectado_desde_utc)
        if desde is None:
            return "❌ Desconectado, pero no hay registro de cuándo empezó."

        transcurrido = ahora_utc() - desde
        umbral = float(self.config.health_check.get("critical_alert_after_hours", 24))
        horas = transcurrido.total_seconds() / 3600

        partes = [
            "❌ *Desconectado*",
            "",
            f"Desde: {formatear_para_usuario(desde, self.config.user_timezone, self.config.market_timezone)}",
            f"Tiempo caído: {formatear_duracion(transcurrido)}",
            f"Motivo: {conexion.ultimo_motivo or 'no registrado'}",
        ]

        if horas >= umbral:
            partes.extend(
                [
                    "",
                    f"🚨 Lleva más de {umbral:.0f} horas caído. Reconéctate cuanto antes.",
                ]
            )

        partes.extend(
            [
                "",
                "*Cómo reconectar* (requiere GUI, no se puede automatizar por diseño de IB):",
                "1. Conéctate por VNC al puerto 5900 del droplet",
                "2. Haz login en IBGateway y completa el 2FA",
                "3. Verifica que diga `Connected` y que la cuenta sea la correcta",
                "4. El bot revalidará la cuenta solo, sin reiniciar el servicio",
            ]
        )
        return "\n".join(partes)

    def formatear_health_log(self, desconexiones: List[RegistroDesconexion]) -> str:
        """Construye la respuesta de ``/health_log``.

        Args:
            desconexiones: Últimas desconexiones registradas.

        Returns:
            Mensaje listo para enviar.
        """
        if not desconexiones:
            return "📋 No hay desconexiones registradas todavía."

        partes = ["📋 *Últimas desconexiones*", ""]

        for registro in desconexiones:
            inicio = desde_iso_utc(registro.inicio_utc)
            inicio_texto = (
                formatear_para_usuario(
                    inicio, self.config.user_timezone, self.config.market_timezone
                )
                if inicio
                else "?"
            )
            etiqueta = "🟡 esperada (domingo)" if registro.esperada else "🔴 inesperada"

            if registro.duracion_minutos is not None:
                duracion = f"{registro.duracion_minutos:.0f} min"
            else:
                duracion = "sigue caída"

            partes.append(f"{etiqueta} · {inicio_texto} · {duracion}")
            if registro.motivo:
                partes.append(f"   _{registro.motivo}_")

        return "\n".join(partes)

    def formatear_status(
        self,
        posiciones: Dict[str, Any],
        posiciones_manuales: Dict[str, Any],
        resumen_cuenta: Optional[Any],
        pausa: EstadoDePausa,
        recomendaciones: Dict[str, Recomendacion],
        estado_gasto: Optional[Any] = None,
        circuito_abierto: bool = False,
    ) -> str:
        """Construye la respuesta de ``/status``.

        Args:
            posiciones: Posiciones evaluadas por el gestor de posiciones.
            posiciones_manuales: Posiciones registradas a mano.
            resumen_cuenta: Cifras de la cuenta.
            pausa: Estado de pausa.
            recomendaciones: Recomendaciones pendientes.
            estado_gasto: Estado del presupuesto de Claude API.
            circuito_abierto: Si el circuit breaker de entrada está disparado.
                Se muestra porque es un estado que bloquea las entradas sin
                activar ninguna pausa: sin reportarlo aquí, el usuario no
                tendría forma de saber que existe.

        Returns:
            Mensaje listo para enviar.
        """
        partes = ["📈 *Estado actual*", ""]

        # --- Cuenta -------------------------------------------------------------
        if resumen_cuenta is not None:
            partes.extend(
                [
                    f"*Cuenta* (modo `{self.config.trading_mode}`)",
                    f"Patrimonio: ${resumen_cuenta.patrimonio_liquido:,.2f}",
                    f"Poder de compra: ${resumen_cuenta.poder_compra:,.2f}",
                    f"P&L abierto: ${resumen_cuenta.pnl_no_realizado:,.2f}",
                    "",
                ]
            )
        else:
            partes.extend(["⚠️ No se pudieron leer los datos de la cuenta en IB.", ""])

        # --- Posiciones ----------------------------------------------------------
        if not posiciones:
            partes.append("*Posiciones:* ninguna abierta")
        else:
            partes.append("*Posiciones abiertas*")
            for simbolo, posicion in posiciones.items():
                origen = " _(manual, broker secundario)_" if posicion.origen == "manual" else ""

                if posicion.precio_obsoleto:
                    # Durante un halt NO se muestra el P&L como si fuera actual.
                    # El precio que devuelve IB es el último negociado antes de
                    # la suspensión: presentarlo sin marcarlo dejaría al usuario
                    # leyendo "todo normal" sobre un número congelado.
                    desde = desde_iso_utc(posicion.halt_detectado_utc)
                    momento = (
                        formatear_para_usuario(
                            desde, self.config.user_timezone, self.config.market_timezone
                        )
                        if desde
                        else "un momento no registrado"
                    )
                    partes.append(f"⏸ *{simbolo}*{origen}: {posicion.cantidad} acciones a "
                                  f"${posicion.precio_entrada:.2f}")
                    partes.append(f"   ⚠️ *INSTRUMENTO HALTED — precio no actualizado desde "
                                  f"{momento}*")
                    partes.append(
                        f"   Último precio negociado: ${posicion.precio_actual:.2f} "
                        f"(anterior a la suspensión, NO es el precio de ahora)"
                    )
                    partes.append(
                        f"   P&L no disponible: cualquier cifra sobre ese precio sería engañosa"
                    )
                else:
                    icono = "🔴" if posicion.pnl_no_realizado < 0 else "🟢"
                    partes.append(
                        f"{icono} *{simbolo}*{origen}: {posicion.cantidad} acciones a "
                        f"${posicion.precio_entrada:.2f} → ${posicion.precio_actual:.2f}"
                    )
                    partes.append(
                        f"   P&L: ${posicion.pnl_no_realizado:,.2f} "
                        f"({posicion.pnl_no_realizado_pct:+.2f}%)"
                    )
                if posicion.stop_loss:
                    partes.append(
                        f"   Stop ${posicion.stop_loss:.2f} · Target "
                        f"${posicion.profit_target:.2f}"
                    )
                if posicion.origen == "ib":
                    if getattr(posicion, "proteccion_desconocida", False):
                        estado_proteccion = "❓ sin confirmar (no se pudo consultar IB)"
                    elif posicion.tiene_proteccion_activa:
                        estado_proteccion = "✅ activa"
                    else:
                        estado_proteccion = "🚨 NO DETECTADA"
                    partes.append(f"   Protección: {estado_proteccion}")
                for advertencia in posicion.advertencias:
                    partes.append(f"   ⚠️ {advertencia}")

        # --- Símbolos manuales sin posición evaluada -----------------------------
        solo_manuales = set(posiciones_manuales) - set(posiciones)
        for simbolo in sorted(solo_manuales):
            manual = posiciones_manuales[simbolo]
            partes.append(
                f"📝 *{simbolo}* _(registro manual)_: {manual.cantidad} acciones a "
                f"${manual.precio_entrada:.2f}"
            )

        # --- Recomendaciones pendientes -------------------------------------------
        partes.append("")
        if recomendaciones:
            partes.append("*Recomendaciones pendientes*")
            for simbolo, recomendacion in recomendaciones.items():
                if recomendacion.esta_expirada():
                    partes.append(
                        f"⌛ {simbolo}: EXPIRADA — usa `/reanalizar {simbolo}` si la quieres de nuevo"
                    )
                else:
                    partes.append(
                        f"⏱ {simbolo}: {recomendacion.accion} ({recomendacion.tipo}), "
                        f"vigente {recomendacion.minutos_restantes()} min más"
                    )
        else:
            partes.append("*Recomendaciones pendientes:* ninguna")

        # --- Pausa ------------------------------------------------------------------
        partes.append("")
        if pausa.esta_pausado:
            partes.append(f"🛑 *Pausa activa:* `{pausa.estado}`")
            partes.append(f"   {pausa.motivo}")
        else:
            partes.append("✅ *Sin pausas activas*")

        # --- Circuit breaker de entrada -----------------------------------------------
        if circuito_abierto:
            partes.append(
                "⛔ *Circuit breaker de entrada ABIERTO* — las entradas nuevas vía IB están "
                "bloqueadas aunque no haya pausa activa. Resuelve la causa del último fallo "
                "y usa /reanudar para reiniciarlo."
            )

        # --- Presupuesto de IA --------------------------------------------------------
        if estado_gasto is not None:
            partes.extend(
                [
                    "",
                    f"*Claude API ({estado_gasto.mes}):* ${estado_gasto.gastado_usd:.2f} de "
                    f"${estado_gasto.limite_usd:.2f} ({estado_gasto.porcentaje:.0f}%, "
                    f"{estado_gasto.llamadas} llamadas) — modo `{estado_gasto.modo}`",
                ]
            )

        partes.append(f"\n_{self._ahora_legible()}_")
        return "\n".join(partes)

    def texto_ayuda(self) -> str:
        """Catálogo de comandos disponibles.

        Returns:
            Mensaje de ayuda.
        """
        return (
            "🤖 *Comandos disponibles*\n"
            "\n"
            "*Aprobación de operaciones*\n"
            "`/execute NVDA` — aprueba y ejecuta la entrada sugerida vía IB\n"
            "`/skip NVDA` — descarta la sugerencia\n"
            "`/reanalizar NVDA` — fuerza un análisis nuevo (máx. 1 cada 5 min por símbolo)\n"
            "`/panorama NVDA` — cómo va un símbolo en la última pasada del panorama (sin IA)\n"
            "`/sigue NVDA` — te manda esa fila cada 30 min en sesión; `/sigue off` para parar\n"
            "\n"
            "*Lista de seguimiento* (fuera del universo; solo informa, precio de Finnhub)\n"
            "`/seguimiento` — tu lista ahora, con detalle (arrastre, escenarios, 52 sem) y tus cripto\n"
            "`/seguir SOXL 620 MXN -8 +15` — agrega o cambia un símbolo: cada 30 min en "
            "sesión, cierre 16:05 NY y alerta al cruzar un umbral contra tu referencia\n"
            "   opcional: `solo-alertas` (sin mensaje periódico) o `cada 60` (minutos)\n"
            "   ETF 3× (SOXL→SOXX solo): `x2` (títulos), `comp=NVDA,AVGO` (reportes), "
            "`gemelo=X factor=3` para otros\n"
            "`/dejar SOXL` — lo quita de la lista\n"
            "\n"
            "*Cripto en el exchange de cripto* (solo informa; avisos 24/7 en pesos)\n"
            "`/cripto` — tus cripto ahora: valor y resultado contra lo que pagaste\n"
            "`/cripto BTC 1859.30 x0.002 -200 +300` — total pagado, cantidad, y "
            "avisar si pierdes 200 o ganas 300 pesos · `/cripto BTC off` la quita\n"
            "\n"
            "*Consultas a Claude* (informativas: el bot NO puede ejecutarlas)\n"
            "`/pregunta <texto>` — duda de trading, sin símbolo\n"
            "`/analiza AAPL` — símbolo FUERA del universo: precio, confluencia y niveles\n"
            "_Tienen cupo propio para no tocar el presupuesto de los ciclos de entrada. "
            "Cada respuesta dice lo que costó y lo que queda._\n"
            "\n"
            "*Control*\n"
            "`/cerrar NVDA` — cierra la posición a mercado (pide confirmación)\n"
            "`/cerrar_confirmar NVDA` — confirma el cierre (válido 60 s)\n"
            "`/pausar` — kill switch: detiene entradas nuevas, cancela órdenes en curso y "
            "protege cualquier fill parcial\n"
            "`/reanudar` — levanta cualquier tipo de pausa\n"
            "\n"
            "*Consulta*\n"
            "`/status` — posiciones, P&L, pausas y presupuesto de IA\n"
            "`/health_check` — conexión con IB **y** estado de pausa\n"
            "`/reconnect_status` — desde cuándo está caída la conexión\n"
            "`/force_check` — verificación inmediata de conectividad\n"
            "`/health_log` — últimas 10 desconexiones\n"
            "`/reporte` — desempeño de la semana (P&L, win rate, costo de IA)\n"
            "`/reporte cumplimiento` — auditoría: ¿se respetaron todas las reglas?\n"
            "`/reporte mes` — auditoría del mes completo\n"
            "\n"
            "*Posiciones manuales (TTWO en el broker secundario)*\n"
            "`/ttwo_abierta 20 152.30` — registra que abriste la posición\n"
            "`/ttwo_cerrada 158.10` — registra que la cerraste\n"
            "\n"
            "_El bot solo atiende mensajes de este chat. Cualquier otro se ignora y se "
            "registra en el log._"
        )


class TelegramCommands:
    """Recibe comandos de Telegram en un hilo aparte y los encola.

    El hilo secundario **solo** hace HTTP y valida el remitente. La ejecución
    del comando ocurre en el hilo principal, cuando este llama a
    :meth:`procesar_pendientes`. Así ib_insync nunca es tocado desde otro hilo.

    Attributes:
        config: Configuración global.
        notifier: Notificador para responder.
        manejadores: Mapa ``{comando: función(args) -> respuesta}``.
    """

    def __init__(
        self,
        config: Any,
        notifier: TelegramNotifier,
        manejadores: Dict[str, Callable[[List[str]], str]],
        sesion: Optional[Any] = None,
    ) -> None:
        """Inicializa el receptor de comandos.

        Args:
            config: Configuración global.
            notifier: Notificador ya construido.
            manejadores: Funciones que atienden cada comando.
            sesion: Sesión HTTP. Solo se pasa en tests.
        """
        self.config = config
        self.notifier = notifier
        self.manejadores = manejadores

        self._token = str(config.telegram.get("bot_token", "") or "")
        self._chat_autorizado = str(config.telegram.get("authorized_chat_id", "") or "")
        self._loguear_no_autorizados = bool(
            config.telegram.get("log_unauthorized_attempts", True)
        )
        self._sesion = sesion if sesion is not None else requests.Session()

        self._cola: "queue.Queue[ComandoRecibido]" = queue.Queue()
        self._hilo: Optional[threading.Thread] = None
        self._detener = threading.Event()
        self._ultimo_update_id: int = 0

    # ------------------------------------------------------------------ ciclo
    def iniciar(self) -> None:
        """Arranca el hilo de long-polling."""
        if not self._token or not self._chat_autorizado:
            logger.error(
                "No se arranca el receptor de comandos: Telegram no está configurado. "
                "No podrás usar /execute, /pausar ni ningún otro comando."
            )
            return

        self._detener.clear()
        self._hilo = threading.Thread(
            target=self._bucle_polling, name="telegram-poller", daemon=True
        )
        self._hilo.start()
        logger.info("Receptor de comandos de Telegram iniciado.")

    def detener(self) -> None:
        """Detiene el hilo de long-polling de forma ordenada."""
        self._detener.set()
        if self._hilo is not None and self._hilo.is_alive():
            # El timeout del long-polling es de 30 s; se espera un poco más.
            self._hilo.join(timeout=35)
        logger.info("Receptor de comandos de Telegram detenido.")

    def _bucle_polling(self) -> None:
        """Bucle del hilo secundario: consulta ``getUpdates`` y encola."""
        url = f"https://api.telegram.org/bot{self._token}/getUpdates"

        while not self._detener.is_set():
            try:
                respuesta = self._sesion.get(
                    url,
                    params={"offset": self._ultimo_update_id + 1, "timeout": 30},
                    timeout=40,
                )
                if respuesta.status_code != 200:
                    logger.error(
                        "getUpdates devolvió %s: %.200s", respuesta.status_code, respuesta.text
                    )
                    self._detener.wait(10)
                    continue

                for actualizacion in respuesta.json().get("result", []):
                    self._ultimo_update_id = max(
                        self._ultimo_update_id, int(actualizacion.get("update_id", 0))
                    )
                    self._procesar_actualizacion(actualizacion)

            except requests.RequestException as error:
                # Un fallo de red no debe matar el hilo: se espera y se reintenta.
                logger.warning("Fallo de red en el polling de Telegram: %s", error)
                self._detener.wait(10)
            except Exception as error:
                logger.exception("Error inesperado en el polling de Telegram: %s", error)
                self._detener.wait(10)

    def _procesar_actualizacion(self, actualizacion: Dict[str, Any]) -> None:
        """Valida un mensaje entrante y lo encola si procede.

        Args:
            actualizacion: Objeto ``Update`` de la API de Telegram.
        """
        mensaje = actualizacion.get("message") or actualizacion.get("edited_message")
        if not mensaje:
            return

        chat_id = str((mensaje.get("chat") or {}).get("id", ""))
        texto = str(mensaje.get("text", "") or "").strip()

        # --- Validación del remitente -------------------------------------------
        if chat_id != self._chat_autorizado:
            if self._loguear_no_autorizados:
                # Se registra TODO lo necesario para investigar una filtración
                # del token: quién escribió, cuándo y qué. Nunca se responde al
                # remitente: contestar le confirmaría que el bot existe.
                remitente = mensaje.get("from") or {}
                logger.warning(
                    "INTENTO NO AUTORIZADO en Telegram | chat_id=%s | user_id=%s | "
                    "username=%s | timestamp=%s | mensaje=%r",
                    chat_id,
                    remitente.get("id"),
                    remitente.get("username"),
                    a_iso_utc(ahora_utc()),
                    texto[:200],
                )
            return

        if not texto.startswith("/"):
            return

        partes = texto.split()
        comando = partes[0].lstrip("/").split("@")[0].lower()

        self._cola.put(
            ComandoRecibido(
                comando=comando,
                argumentos=[p.upper() if i == 0 else p for i, p in enumerate(partes[1:])],
                chat_id=chat_id,
                texto_original=texto,
                recibido_utc=a_iso_utc(ahora_utc()),
            )
        )
        logger.info("Comando encolado: /%s %s", comando, partes[1:])

    # ------------------------------------------------------------- ejecución
    def procesar_pendientes(self, maximo: int = 10) -> int:
        """Ejecuta los comandos encolados. Se llama desde el HILO PRINCIPAL.

        Args:
            maximo: Cuántos comandos atender como máximo en esta pasada, para
                que una ráfaga no bloquee el bucle principal.

        Returns:
            Número de comandos ejecutados.
        """
        procesados = 0

        while procesados < maximo:
            try:
                comando = self._cola.get_nowait()
            except queue.Empty:
                break

            procesados += 1
            manejador = self.manejadores.get(comando.comando)

            if manejador is None:
                self.notifier.enviar(
                    f"❓ Comando desconocido: `/{comando.comando}`\n\n"
                    f"Usa /ayuda para ver la lista."
                )
                continue

            try:
                respuesta = manejador(comando.argumentos)
            except Exception as error:
                logger.exception("El comando /%s falló: %s", comando.comando, error)
                respuesta = (
                    f"⚠️ El comando `/{comando.comando}` falló: {error}\n\n"
                    f"El bot sigue operando y tus posiciones siguen protegidas por sus "
                    f"órdenes GTC en IB."
                )

            if respuesta:
                self.notifier.enviar(respuesta)

        return procesados

    @property
    def pendientes(self) -> int:
        """Número de comandos encolados sin atender."""
        return self._cola.qsize()
