"""Cliente de Claude para el análisis de trading.

Estrategia de costos (presupuesto: $15 USD al mes)
--------------------------------------------------
1. ``signal_filter`` decide **localmente** si algo cambió. Si no, no se llama.
2. Ciclos de decisión (pre-análisis del viernes, pre-market del lunes): Opus.
3. Monitoreo rutinario de posiciones abiertas: Haiku.
4. Si Haiku detecta ambigüedad real, escala a Opus — salvo en modo degradado.
5. Varios símbolos con posición abierta: una sola llamada consolidada.
6. La parte fija del system prompt va marcada para **prompt caching**; solo
   precios y noticias del momento viajan como contenido variable.

Sobre la memoria del modelo
---------------------------
Cada llamada a la API es **independiente y sin memoria** de las anteriores.
Claude no recuerda el análisis del viernes cuando se le pregunta el lunes. Por
eso todo el contexto necesario (precios, indicadores, noticias, posiciones
abiertas, estado de la cuenta) se construye y se envía **explícitamente en cada
llamada**. Ningún módulo debe asumir retención entre llamadas.

Manejo de fallos
----------------
Timeout explícito, reintentos limitados y validación estricta del JSON. Si la
respuesta llega malformada o no llega, el resultado se trata como **"sin
señal"** y se alerta por Telegram. Nunca se opera con datos parciales: una
recomendación construida sobre una respuesta truncada es peor que ninguna
recomendación.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from src.logger_config import get_logger
from src.risk.risk_manager import ORIGEN_CONSULTA_MANUAL, RiskManager
from src.timeutils import ahora_utc

logger = get_logger(__name__)

try:  # pragma: no cover - en tests se inyecta un doble de prueba
    import anthropic
except ImportError:  # pragma: no cover
    anthropic = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# System prompt del BOT en producción.
#
# OJO: este es el prompt que el bot le envía a Claude cuando analiza el mercado.
# No tiene relación con el prompt que se usó para generar este proyecto.
#
# Va en una constante separada porque es la parte FIJA que se marca para
# prompt caching: se envía idéntica en cada llamada y el caché evita pagarla
# completa cada vez.
# ---------------------------------------------------------------------------
SYSTEM_PROMPT_BASE = (
    "Eres un analista de trading cuantitativo especializado en swing trading, "
    "con enfoque primario en gestión de riesgo institucional. Tu prioridad es "
    "proteger el capital antes que maximizar ganancia. Exiges confluencia de al "
    "menos 3 de 5 indicadores técnicos antes de sugerir una entrada. Conoces las "
    "reglas de PDT, y sabes que cada recomendación tuya será validada por un "
    "sistema automático de risk management, PDT checker, y psychology checker "
    "antes de ejecutarse - por lo tanto puedes enfocarte en la calidad del "
    "análisis, sabiendo que hay protecciones adicionales detrás de tu "
    "recomendación. Respondes siempre en formato JSON compacto, sin texto adicional."
)

# Instrucciones de formato. Los límites duros van como centinelas <<...>> y se
# sustituyen desde la configuración en `instrucciones_formato()`. No se usa
# str.format porque el bloque incluye un ejemplo JSON lleno de llaves.
#
# Por qué no están escritos a mano: si el prompt anuncia un límite distinto del
# que valida `RiskManager.validar_niveles`, Claude propone niveles que el
# validador rechaza, y un nivel rechazado descarta la recomendación COMPLETA. El
# bot dejaría de operar sin un solo error en el log.
PLANTILLA_INSTRUCCIONES_FORMATO = """
FORMATO DE RESPUESTA OBLIGATORIO

Responde ÚNICAMENTE con un objeto JSON, sin markdown, sin explicación previa ni
posterior. Estructura exacta:

{
  "analisis": [
    {
      "simbolo": "NVDA",
      "tipo": "nueva_entrada" | "estado_actual",
      "accion": "COMPRAR" | "MANTENER" | "ESPERAR" | "CERRAR",
      "confianza": 0.0,
      "stop_loss": 0.0,
      "profit_target": 0.0,
      "indicadores_a_favor": 0,
      "requiere_escalamiento": false,
      "razonamiento": "Máximo 400 caracteres, en español."
    }
  ]
}

REGLAS DE LOS CAMPOS

- "tipo": debe coincidir con el tipo que se te pidió en el contexto. Si el
  contexto indica que YA existe una posición abierta, el tipo es "estado_actual"
  y la acción solo puede ser MANTENER o CERRAR. NUNCA sugieras COMPRAR sobre un
  símbolo con posición abierta: apilar exposición rompería el límite de riesgo
  por operación del sistema.

- "stop_loss" y "profit_target": obligatorios cuando la acción es COMPRAR. Se
  validarán contra límites duros del sistema: distancia del stop entre
  <<STOP_MIN>>% y <<STOP_MAX>>% del precio de entrada, relación riesgo/beneficio
  mínima de <<RR_MIN>>, y target como máximo <<TARGET_MAX>>% por encima de la
  entrada. Apunta al ratio mínimo o por encima: un target más cerca se rechaza.
  Si tu propuesta no cumple, la
  recomendación se descarta COMPLETA (el sistema no la ajusta por su cuenta).
  Para acciones distintas de COMPRAR, usa null en ambos.

- "confianza": 0.0 a 1.0. Sé conservador: 0.8 o más significa que apostarías
  capital propio.

- "requiere_escalamiento": ponlo en true SOLO si detectas ambigüedad real que
  amerite un análisis más profundo con un modelo mayor.

- "razonamiento": en español, conciso, orientado a alguien que va a decidir si
  aprueba la operación.
"""


class TipoLlamada(str, Enum):
    """Propósito de la llamada, que determina el modelo a usar."""

    CICLO_ENTRADA = "ciclo_entrada"
    MONITOREO = "monitoreo"
    ESCALAMIENTO = "escalamiento"


class EstadoRespuesta(str, Enum):
    """Cómo terminó la llamada a Claude."""

    OK = "ok"
    SIN_SEÑAL = "sin_señal"
    ERROR_RED = "error_red"
    TIMEOUT = "timeout"
    JSON_INVALIDO = "json_invalido"
    RATE_LIMIT = "rate_limit"
    PRESUPUESTO_AGOTADO = "presupuesto_agotado"
    NO_LLAMADO = "no_llamado"


@dataclass
class AnalisisIA:
    """Análisis devuelto por Claude para un símbolo.

    Attributes:
        simbolo: Ticker.
        tipo: ``nueva_entrada`` o ``estado_actual``.
        accion: Acción sugerida.
        confianza: Confianza de 0 a 1.
        stop_loss: Nivel de stop propuesto.
        profit_target: Nivel de target propuesto.
        indicadores_a_favor: Confluencia que reporta el modelo.
        requiere_escalamiento: Si el modelo pide un análisis más profundo.
        razonamiento: Explicación en español.
    """

    simbolo: str
    tipo: str
    accion: str
    confianza: float
    stop_loss: Optional[float]
    profit_target: Optional[float]
    indicadores_a_favor: int
    requiere_escalamiento: bool
    razonamiento: str


@dataclass
class RespuestaIA:
    """Resultado completo de una llamada a Claude.

    Attributes:
        estado: Cómo terminó la llamada.
        analisis: Análisis por símbolo, si la llamada tuvo éxito.
        modelo_usado: Modelo que respondió.
        costo_usd: Costo estimado de la llamada.
        tokens_entrada: Tokens de entrada facturados.
        tokens_salida: Tokens generados.
        mensaje: Explicación legible, sobre todo en caso de fallo.
        intentos: Cuántos intentos se consumieron.
    """

    estado: str
    analisis: List[AnalisisIA] = field(default_factory=list)
    modelo_usado: str = ""
    costo_usd: float = 0.0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    mensaje: str = ""
    intentos: int = 0

    @property
    def exitosa(self) -> bool:
        """``True`` si la llamada devolvió análisis utilizable."""
        return self.estado == EstadoRespuesta.OK.value and bool(self.analisis)

    def para(self, simbolo: str) -> Optional[AnalisisIA]:
        """Devuelve el análisis correspondiente a un símbolo.

        Args:
            simbolo: Ticker.

        Returns:
            El análisis, o ``None`` si el modelo no lo incluyó.
        """
        return next((a for a in self.analisis if a.simbolo == simbolo), None)


ACCIONES_VALIDAS = {"COMPRAR", "MANTENER", "ESPERAR", "CERRAR"}
TIPOS_VALIDOS = {"nueva_entrada", "estado_actual"}


@dataclass
class RespuestaConsulta:
    """Resultado de una consulta manual del usuario por Telegram.

    Deliberadamente **no** es un :class:`RespuestaIA` ni contiene
    :class:`AnalisisIA`. Esa asimetría es la protección central del comando: si
    una consulta devolviera análisis estructurado, alguien podría construir una
    ``Recomendacion`` a partir de él y saltarse la confluencia, el
    dimensionamiento, PDT, psicología y la prevención de apilamiento. Aquí solo
    hay texto, y con texto no se puede armar una orden.

    Attributes:
        exitosa: Si Claude respondió.
        texto: La respuesta, tal cual.
        motivo: Por qué no hubo respuesta, cuando no la hubo.
        modelo_usado: Modelo que respondió.
        costo_usd: Costo estimado de la llamada.
        tokens_entrada: Tokens de entrada facturados.
        tokens_salida: Tokens generados.
        restante_usd: Cuánto queda del sub-presupuesto de consultas.
        consultas_restantes_hoy: Cuántas consultas quedan hoy.
    """

    exitosa: bool
    texto: str = ""
    motivo: str = ""
    modelo_usado: str = ""
    costo_usd: float = 0.0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    restante_usd: float = 0.0
    consultas_restantes_hoy: int = 0


SYSTEM_PROMPT_CONSULTA = """
Eres un analista de trading que contesta dudas puntuales del operador de un bot
de swing trading en Interactive Brokers. Respondes en ESPAÑOL, en texto llano,
sin JSON y sin tablas.

CONTEXTO DEL SISTEMA QUE TE PREGUNTA, para que tus respuestas encajen con él:
- Opera solo en largo, con horizonte de swing (mediana de 23 días de
  sostenimiento).
- Exige al menos 3 de 5 indicadores alcistas (RSI, medias móviles, MACD,
  Bollinger, volumen) antes de considerar una entrada.
- El stop sale de 2 x ATR(14), recortado a la banda 1,5%-8% del precio, y el
  target pide una relación riesgo/beneficio de 4 a 1.
- Arriesga 0,5% del patrimonio por operación, con tope de 8 posiciones abiertas.
- Es una cuenta de PAPEL. No hay dinero real en juego.

LÍMITES DE TU RESPUESTA, y son firmes:
1. NO das órdenes ejecutables. Tu respuesta es informativa y el operador lo
   sabe: el bot no puede actuar sobre ella de ninguna forma.
2. NO inventas precios, ni cifras de mercado, ni fechas de resultados. Si en el
   contexto no viene un dato, dices que no lo tienes. Tu entrenamiento tiene una
   fecha de corte y un precio recordado de memoria es peor que ningún precio,
   porque suena igual de seguro.
3. NO das consejo financiero personalizado ni dices qué debería comprar. Explicas
   mecánica, criterios y trade-offs.
4. Si la pregunta pide algo que no puedes contestar con lo que tienes, lo dices
   en una línea en vez de rellenar.
5. Sé breve. Tienes un presupuesto de salida corto y el operador lee esto en el
   teléfono. Ve al grano y no repitas la pregunta.
""".strip()


def instrucciones_formato(limites: Dict[str, Any]) -> str:
    """Rinde las instrucciones de formato con los límites de la configuración.

    Args:
        limites: El bloque ``stop_and_target`` de la configuración de riesgo.

    Returns:
        El texto del prompt con los límites reales sustituidos.
    """
    sustituciones = {
        "<<STOP_MIN>>": f"{float(limites['min_stop_distance_pct']) * 100:g}",
        "<<STOP_MAX>>": f"{float(limites['max_stop_distance_pct']) * 100:g}",
        # El ratio conserva el decimal a propósito: "4.0" es menos ambiguo que
        # "4" en un prompt donde el resto de las cifras son porcentajes.
        "<<RR_MIN>>": f"{float(limites['min_risk_reward_ratio'])}",
        "<<TARGET_MAX>>": f"{float(limites['max_target_distance_pct']) * 100:g}",
    }
    texto = PLANTILLA_INSTRUCCIONES_FORMATO
    for centinela, valor in sustituciones.items():
        texto = texto.replace(centinela, valor)
    return texto


class ClaudeAnalyzer:
    """Cliente de la API de Claude con lógica híbrida de costos.

    Attributes:
        config: Configuración global.
        risk_manager: Gestor de riesgo, que administra el freno de gasto.
        cliente: Cliente de la librería ``anthropic``.
    """

    def __init__(
        self,
        config: Any,
        risk_manager: RiskManager,
        api_key: str = "",
        cliente: Optional[Any] = None,
    ) -> None:
        """Inicializa el analizador.

        Args:
            config: Configuración global.
            risk_manager: Gestor de riesgo (freno de gasto).
            api_key: Clave de API, leída de ``.env``.
            cliente: Cliente ya construido. Solo se pasa en tests.
        """
        self.config = config
        self.risk_manager = risk_manager
        # Se rinde una vez: el texto es idéntico en todas las llamadas, así que
        # el caché de prompt de la API sigue aplicando igual que antes.
        self._instrucciones_formato = instrucciones_formato(
            config.risk["stop_and_target"]
        )

        if cliente is not None:
            self.cliente = cliente
        elif anthropic is not None and api_key:
            self.cliente = anthropic.Anthropic(api_key=api_key)
        else:
            self.cliente = None
            logger.warning(
                "Cliente de Claude no disponible (falta la librería o ANTHROPIC_API_KEY). "
                "El bot seguirá operando con stop-loss y profit target mecánicos, pero sin "
                "análisis inteligente."
            )

    # ------------------------------------------------------------- modelos
    @property
    def _config_ia(self) -> Dict[str, Any]:
        """Sección ``claude_api`` de config.yaml."""
        return self.config.claude_api

    def _cadena_modelo(self, alias: str) -> str:
        """Traduce un alias de modelo a su identificador de API.

        Args:
            alias: ``"opus"`` o ``"haiku"``.

        Returns:
            El identificador completo, por ejemplo ``"claude-opus-5"``.
        """
        if alias == "opus":
            return str(self._config_ia.get("primary_model_string", "claude-opus-5"))
        return str(self._config_ia.get("monitoring_model_string", "claude-haiku-4-5-20251001"))

    def _modelo_para(self, tipo_llamada: TipoLlamada) -> str:
        """Elige el alias de modelo según el propósito de la llamada.

        Args:
            tipo_llamada: Propósito de la llamada.

        Returns:
            ``"opus"`` o ``"haiku"``.
        """
        if tipo_llamada in (TipoLlamada.CICLO_ENTRADA, TipoLlamada.ESCALAMIENTO):
            return "opus"
        return "haiku"

    # -------------------------------------------------------------- prompts
    def _construir_mensajes(
        self,
        contexto: Dict[str, Any],
        tipo_analisis: str,
        instrucciones_extra: str = "",
    ) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Construye el system prompt cacheable y el mensaje de usuario.

        Args:
            contexto: Contexto ya consolidado (uno o varios símbolos).
            tipo_analisis: ``nueva_entrada`` o ``mantener_o_ajustar``.
            instrucciones_extra: Texto adicional para el mensaje variable.

        Returns:
            Tupla ``(bloques_system, mensajes)``.
        """
        usar_cache = bool(self.config.cost_optimization.get("enable_prompt_caching", True))

        bloque_fijo: Dict[str, Any] = {
            "type": "text",
            "text": f"{SYSTEM_PROMPT_BASE}\n\n{self._instrucciones_formato}",
        }
        if usar_cache:
            # El caché de prompt cobra la escritura una vez y luego las
            # lecturas a una fracción del precio. Como esta parte es idéntica
            # en todas las llamadas, el ahorro es directo.
            bloque_fijo["cache_control"] = {"type": "ephemeral"}

        if tipo_analisis == "nueva_entrada":
            encabezado = (
                "TAREA: evaluar una ENTRADA NUEVA. No hay posición abierta en estos símbolos.\n"
                "Debes proponer stop_loss y profit_target si tu acción es COMPRAR."
            )
        else:
            encabezado = (
                "TAREA: evaluar una POSICIÓN YA ABIERTA. NO se está considerando una entrada "
                "nueva y no debes sugerir COMPRAR bajo ninguna circunstancia. Tu trabajo es "
                "decir si mantener la posición sigue siendo razonable (MANTENER) o si conviene "
                "cerrarla (CERRAR), a la luz de las condiciones actuales."
            )

        cuerpo = (
            f"{encabezado}\n\n"
            f"Momento del análisis (UTC): {ahora_utc().isoformat()}\n\n"
            f"CONTEXTO (todos los datos que necesitas están aquí; no asumas nada de llamadas "
            f"anteriores, cada llamada es independiente):\n"
            f"{json.dumps(contexto, ensure_ascii=False, separators=(',', ':'))}"
        )

        if instrucciones_extra:
            cuerpo += f"\n\nNOTA ADICIONAL: {instrucciones_extra}"

        return [bloque_fijo], [{"role": "user", "content": cuerpo}]

    # ------------------------------------------------------------- llamada
    def analizar(
        self,
        contexto: Dict[str, Any],
        tipo_llamada: TipoLlamada,
        tipo_analisis: str,
        instrucciones_extra: str = "",
    ) -> RespuestaIA:
        """Llama a Claude y devuelve el análisis validado.

        Args:
            contexto: Contexto consolidado con uno o varios símbolos.
            tipo_llamada: Propósito, que determina el modelo.
            tipo_analisis: ``nueva_entrada`` o ``mantener_o_ajustar``.
            instrucciones_extra: Texto adicional para el prompt.

        Returns:
            La respuesta, con ``estado`` indicando cómo terminó.
        """
        if self.cliente is None:
            return RespuestaIA(
                estado=EstadoRespuesta.NO_LLAMADO.value,
                mensaje="Cliente de Claude no disponible.",
            )

        alias_deseado = self._modelo_para(tipo_llamada)
        permitido, alias_usar, explicacion = self.risk_manager.modelo_permitido(alias_deseado)

        if not permitido:
            logger.warning("Llamada a Claude bloqueada por presupuesto: %s", explicacion)
            return RespuestaIA(
                estado=EstadoRespuesta.PRESUPUESTO_AGOTADO.value,
                mensaje=explicacion,
            )

        if explicacion:
            logger.warning(explicacion)

        modelo = self._cadena_modelo(alias_usar)
        bloques_system, mensajes = self._construir_mensajes(
            contexto, tipo_analisis, instrucciones_extra
        )

        max_reintentos = int(self._config_ia.get("max_retries", 2))
        backoff = float(self._config_ia.get("retry_backoff_seconds", 5))
        timeout = float(self._config_ia.get("request_timeout_seconds", 60))
        max_tokens = int(self._config_ia.get("max_output_tokens", 1500))

        ultimo_estado = EstadoRespuesta.ERROR_RED
        ultimo_mensaje = ""

        for intento in range(1, max_reintentos + 2):  # 1 intento + N reintentos
            try:
                respuesta = self.cliente.messages.create(
                    model=modelo,
                    max_tokens=max_tokens,
                    system=bloques_system,
                    messages=mensajes,
                    timeout=timeout,
                )
            except Exception as error:
                nombre_error = type(error).__name__
                ultimo_mensaje = f"{nombre_error}: {error}"

                if "RateLimit" in nombre_error or "429" in str(error):
                    ultimo_estado = EstadoRespuesta.RATE_LIMIT
                elif "Timeout" in nombre_error or "timeout" in str(error).lower():
                    ultimo_estado = EstadoRespuesta.TIMEOUT
                else:
                    ultimo_estado = EstadoRespuesta.ERROR_RED

                logger.error(
                    "Llamada a Claude fallida (intento %s, modelo %s): %s",
                    intento,
                    modelo,
                    ultimo_mensaje,
                )

                if intento <= max_reintentos:
                    import time

                    time.sleep(backoff * intento)
                continue

            # --- Respuesta recibida: contabilizar gasto ------------------------
            uso = getattr(respuesta, "usage", None)
            tokens_entrada = int(getattr(uso, "input_tokens", 0) or 0)
            tokens_salida = int(getattr(uso, "output_tokens", 0) or 0)
            cache_escritura = int(getattr(uso, "cache_creation_input_tokens", 0) or 0)
            cache_lectura = int(getattr(uso, "cache_read_input_tokens", 0) or 0)

            costo = self.risk_manager.estimar_costo_llamada(
                alias_usar, tokens_entrada, tokens_salida, cache_escritura, cache_lectura
            )
            estado_gasto = self.risk_manager.registrar_gasto_ia(costo)

            logger.info(
                "Llamada a Claude OK (%s): %s tokens entrada, %s salida, %s caché leído. "
                "Costo estimado $%.4f. Acumulado del mes: $%.2f (%.0f%% del presupuesto).",
                modelo,
                tokens_entrada,
                tokens_salida,
                cache_lectura,
                costo,
                estado_gasto.gastado_usd,
                estado_gasto.porcentaje,
            )

            # --- Validar el JSON ------------------------------------------------
            texto = self._extraer_texto(respuesta)
            analisis, error_json = self._parsear(texto)

            if error_json:
                ultimo_estado = EstadoRespuesta.JSON_INVALIDO
                ultimo_mensaje = error_json
                logger.error(
                    "Respuesta de Claude malformada (intento %s): %s. Texto recibido: %.300s",
                    intento,
                    error_json,
                    texto,
                )
                if intento <= max_reintentos:
                    continue
                break

            return RespuestaIA(
                estado=EstadoRespuesta.OK.value,
                analisis=analisis,
                modelo_usado=modelo,
                costo_usd=costo,
                tokens_entrada=tokens_entrada,
                tokens_salida=tokens_salida,
                intentos=intento,
                mensaje=explicacion,
            )

        mensaje_final = (
            f"No se obtuvo un análisis válido de Claude tras {max_reintentos + 1} intentos "
            f"({ultimo_estado.value}: {ultimo_mensaje}). Se trata como SIN SEÑAL: no se "
            f"generará ninguna recomendación con datos incompletos."
        )
        logger.error(mensaje_final)

        return RespuestaIA(
            estado=ultimo_estado.value,
            modelo_usado=modelo,
            mensaje=mensaje_final,
            intentos=max_reintentos + 1,
        )

    # -------------------------------------------------- consultas manuales
    def consultar(
        self,
        pregunta: str,
        contexto: Optional[Dict[str, Any]] = None,
    ) -> RespuestaConsulta:
        """Contesta una consulta libre del usuario, con presupuesto propio.

        Es un camino **separado** de :meth:`analizar` y no comparte nada con él
        salvo el cliente HTTP. Las diferencias son las restricciones:

        * Modelo fijo de la configuración (Haiku), sin pasar por
          ``modelo_permitido``: esa función puede devolver Opus, y una consulta
          nunca debe costar cinco veces más.
        * Sin escalamiento. El escalamiento existe para decisiones con dinero
          detrás.
        * Sin reintentos. Un fallo de red en una pregunta curiosa no justifica
          pagar la llamada tres veces.
        * Sin validación de JSON: la respuesta es texto y se entrega tal cual.
        * El gasto se acumula con ``origen="consulta_manual"``, que lo suma al
          contador global **y** al sub-contador que la frena.

        La puerta del presupuesto se comprueba **aquí dentro**, no en el
        llamador. Es a propósito: si cada comando tuviera que acordarse de
        pedirla, bastaría con añadir un comando nuevo y olvidarla para que el
        sub-presupuesto dejara de existir.

        Args:
            pregunta: Texto del usuario, ya validado en longitud.
            contexto: Datos reales que acompañan a la pregunta, si los hay. Para
                ``/analiza`` lleva indicadores, precio y noticias: sin ellos
                Claude contestaría de memoria, y para un precio eso es peor que
                callarse.

        Returns:
            La respuesta, con ``exitosa`` en ``False`` y ``motivo`` explicado si
            no se llegó a llamar.
        """
        permitido, motivo, estado = self.risk_manager.puede_consultar_manualmente()
        if not permitido:
            logger.info("Consulta manual rechazada: %s", motivo)
            return RespuestaConsulta(
                exitosa=False,
                motivo=motivo,
                restante_usd=estado.restante_usd,
                consultas_restantes_hoy=estado.consultas_restantes_hoy,
            )

        if self.cliente is None:
            return RespuestaConsulta(
                exitosa=False,
                motivo="El cliente de Claude no está disponible.",
                restante_usd=estado.restante_usd,
                consultas_restantes_hoy=estado.consultas_restantes_hoy,
            )

        ajustes = self._config_ia.get("manual_queries", {}) or {}
        alias = str(ajustes.get("model", "haiku"))
        modelo = self._cadena_modelo(alias)
        max_tokens = int(ajustes.get("max_output_tokens", 800))
        timeout = float(self._config_ia.get("request_timeout_seconds", 60))

        cuerpo = f"PREGUNTA DEL OPERADOR:\n{pregunta}"
        if contexto:
            cuerpo += (
                f"\n\nDATOS REALES DE AHORA (úsalos; no recuerdes cifras de tu "
                f"entrenamiento):\n"
                f"{json.dumps(contexto, ensure_ascii=False, separators=(',', ':'))}"
            )

        try:
            respuesta = self.cliente.messages.create(
                model=modelo,
                max_tokens=max_tokens,
                system=[{"type": "text", "text": SYSTEM_PROMPT_CONSULTA}],
                messages=[{"role": "user", "content": cuerpo}],
                timeout=timeout,
            )
        except Exception as error:
            # Se captura todo y no se reintenta: una consulta fallida se vuelve a
            # pedir a mano, y reintentar cobraría la llamada dos veces por una
            # pregunta que no decide nada.
            mensaje = f"{type(error).__name__}: {error}"
            logger.error("Consulta manual fallida (%s): %s", modelo, mensaje)
            return RespuestaConsulta(
                exitosa=False,
                motivo=f"La llamada a Claude falló y no se reintenta: {mensaje}",
                modelo_usado=modelo,
                restante_usd=estado.restante_usd,
                consultas_restantes_hoy=estado.consultas_restantes_hoy,
            )

        uso = getattr(respuesta, "usage", None)
        tokens_entrada = int(getattr(uso, "input_tokens", 0) or 0)
        tokens_salida = int(getattr(uso, "output_tokens", 0) or 0)

        costo = self.risk_manager.estimar_costo_llamada(alias, tokens_entrada, tokens_salida, 0, 0)
        self.risk_manager.registrar_gasto_ia(costo, origen=ORIGEN_CONSULTA_MANUAL)
        tras_cobrar = self.risk_manager.estado_consultas_manuales()

        texto = self._extraer_texto(respuesta).strip()

        logger.info(
            "Consulta manual OK (%s): %s tokens entrada, %s salida, costo $%.4f. "
            "Cupo de consultas: $%.2f de $%.2f usados, %s restantes hoy.",
            modelo,
            tokens_entrada,
            tokens_salida,
            costo,
            tras_cobrar.gastado_usd,
            tras_cobrar.limite_usd,
            tras_cobrar.consultas_restantes_hoy,
        )

        if not texto:
            return RespuestaConsulta(
                exitosa=False,
                motivo=(
                    "Claude respondió vacío. La llamada se cobró igual, así que cuenta "
                    "contra tu cupo."
                ),
                modelo_usado=modelo,
                costo_usd=costo,
                tokens_entrada=tokens_entrada,
                tokens_salida=tokens_salida,
                restante_usd=tras_cobrar.restante_usd,
                consultas_restantes_hoy=tras_cobrar.consultas_restantes_hoy,
            )

        return RespuestaConsulta(
            exitosa=True,
            texto=texto,
            modelo_usado=modelo,
            costo_usd=costo,
            tokens_entrada=tokens_entrada,
            tokens_salida=tokens_salida,
            restante_usd=tras_cobrar.restante_usd,
            consultas_restantes_hoy=tras_cobrar.consultas_restantes_hoy,
        )

    def analizar_con_escalamiento(
        self,
        contexto: Dict[str, Any],
        tipo_analisis: str,
    ) -> RespuestaIA:
        """Monitoreo con Haiku que escala a Opus si detecta ambigüedad real.

        El escalamiento se desactiva por completo en modo degradado: cuando el
        presupuesto va al 95%, se prefiere una respuesta de Haiku a quedarse
        sin presupuesto para el ciclo de decisión del lunes.

        Args:
            contexto: Contexto consolidado.
            tipo_analisis: Tipo de análisis solicitado.

        Returns:
            La respuesta de Haiku, o la de Opus si hubo escalamiento.
        """
        respuesta = self.analizar(contexto, TipoLlamada.MONITOREO, tipo_analisis)

        if not respuesta.exitosa:
            return respuesta

        if not any(a.requiere_escalamiento for a in respuesta.analisis):
            return respuesta

        estado_gasto = self.risk_manager.estado_gasto_ia()
        if estado_gasto.modo in ("degradado", "cortado"):
            logger.warning(
                "Haiku pidió escalamiento pero el presupuesto está en modo '%s'. "
                "Se conserva el análisis de Haiku sin escalar a Opus.",
                estado_gasto.modo,
            )
            return respuesta

        simbolos = [a.simbolo for a in respuesta.analisis if a.requiere_escalamiento]
        logger.info("Escalando a Opus por ambigüedad detectada en: %s", simbolos)

        respuesta_opus = self.analizar(
            contexto,
            TipoLlamada.ESCALAMIENTO,
            tipo_analisis,
            instrucciones_extra=(
                f"Un análisis previo con un modelo menor marcó ambigüedad en {simbolos}. "
                f"Analiza con especial cuidado esos símbolos."
            ),
        )

        # Si el escalamiento falla, se conserva lo que sí se obtuvo de Haiku:
        # es peor quedarse sin ninguna lectura que quedarse con la lectura menor.
        return respuesta_opus if respuesta_opus.exitosa else respuesta

    # ------------------------------------------------------------ parseo
    @staticmethod
    def _extraer_texto(respuesta: Any) -> str:
        """Extrae el texto plano de la respuesta de la API.

        Args:
            respuesta: Objeto ``Message`` de la librería ``anthropic``.

        Returns:
            El texto concatenado de los bloques de contenido.
        """
        partes: List[str] = []
        for bloque in getattr(respuesta, "content", []) or []:
            texto = getattr(bloque, "text", None)
            if texto:
                partes.append(str(texto))
        return "\n".join(partes).strip()

    @staticmethod
    def _parsear(texto: str) -> tuple[List[AnalisisIA], str]:
        """Valida y convierte la respuesta JSON del modelo.

        La validación es estricta a propósito. Un campo faltante o un tipo
        inesperado se trata como respuesta inválida, no se rellena con un
        valor por defecto: un ``stop_loss`` que "se asumió" sería un nivel de
        protección inventado sobre dinero real.

        Args:
            texto: Texto crudo devuelto por el modelo.

        Returns:
            Tupla ``(analisis, mensaje_de_error)``. Si el error no está vacío,
            la lista de análisis viene vacía.
        """
        if not texto:
            return [], "La respuesta llegó vacía."

        # Algunos modelos envuelven el JSON en un bloque de código markdown a
        # pesar de la instrucción. Se limpia antes de parsear.
        limpio = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto.strip(), flags=re.MULTILINE)

        try:
            datos = json.loads(limpio)
        except json.JSONDecodeError as error:
            return [], f"JSON inválido: {error}"

        if not isinstance(datos, dict) or "analisis" not in datos:
            return [], "La respuesta no contiene la clave 'analisis'."

        crudos = datos.get("analisis")
        if not isinstance(crudos, list) or not crudos:
            return [], "'analisis' debe ser una lista no vacía."

        resultado: List[AnalisisIA] = []

        for indice, cruda in enumerate(crudos):
            if not isinstance(cruda, dict):
                return [], f"El elemento {indice} de 'analisis' no es un objeto."

            simbolo = str(cruda.get("simbolo", "")).strip().upper()
            if not simbolo:
                return [], f"El elemento {indice} no trae 'simbolo'."

            tipo = str(cruda.get("tipo", "")).strip()
            if tipo not in TIPOS_VALIDOS:
                return [], f"'tipo' inválido en {simbolo}: '{tipo}'."

            accion = str(cruda.get("accion", "")).strip().upper()
            if accion not in ACCIONES_VALIDAS:
                return [], f"'accion' inválida en {simbolo}: '{accion}'."

            # Coherencia dura: nunca aceptar COMPRAR sobre una posición ya
            # abierta, aunque el modelo lo devuelva. La prevención de
            # apilamiento no puede depender de que el modelo obedezca.
            if tipo == "estado_actual" and accion == "COMPRAR":
                return [], (
                    f"{simbolo}: el modelo devolvió accion=COMPRAR sobre un análisis de tipo "
                    f"'estado_actual'. Eso apilaría exposición sobre una posición existente y "
                    f"se rechaza."
                )

            try:
                confianza = float(cruda.get("confianza", 0.0))
            except (TypeError, ValueError):
                return [], f"'confianza' no numérica en {simbolo}."

            if not 0.0 <= confianza <= 1.0:
                return [], f"'confianza' fuera de rango en {simbolo}: {confianza}."

            def _nivel(clave: str) -> Optional[float]:
                """Convierte un nivel de precio a float, admitiendo null."""
                valor = cruda.get(clave)
                if valor is None:
                    return None
                try:
                    numero = float(valor)
                except (TypeError, ValueError):
                    return None
                return numero if numero > 0 else None

            stop = _nivel("stop_loss")
            target = _nivel("profit_target")

            if accion == "COMPRAR" and (stop is None or target is None):
                return [], (
                    f"{simbolo}: accion=COMPRAR sin stop_loss y/o profit_target válidos. "
                    f"Sin ambos niveles no se puede construir el bracket de protección."
                )

            try:
                indicadores = int(cruda.get("indicadores_a_favor", 0))
            except (TypeError, ValueError):
                indicadores = 0

            resultado.append(
                AnalisisIA(
                    simbolo=simbolo,
                    tipo=tipo,
                    accion=accion,
                    confianza=confianza,
                    stop_loss=stop,
                    profit_target=target,
                    indicadores_a_favor=indicadores,
                    requiere_escalamiento=bool(cruda.get("requiere_escalamiento", False)),
                    razonamiento=str(cruda.get("razonamiento", ""))[:600],
                )
            )

        return resultado, ""
