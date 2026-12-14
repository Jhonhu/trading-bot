"""Tests del cliente de Claude.

Lo que se comprueba aquí no es la calidad del análisis (eso no es testeable),
sino que **un fallo del modelo nunca se convierta en una operación**:

* timeout y errores de red → se trata como "sin señal",
* JSON malformado → se rechaza entero, no se rellenan campos,
* ``COMPRAR`` sobre una posición abierta → se rechaza aunque lo diga el modelo,
* presupuesto agotado → no se llama en absoluto.

La regla de fondo: la prevención de apilamiento no puede depender de que el
modelo obedezca las instrucciones del prompt.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest

from src.ai.claude_analyzer import (
    SYSTEM_PROMPT_BASE,
    ClaudeAnalyzer,
    EstadoRespuesta,
    TipoLlamada,
)


class UsoFalso:
    """Imita el objeto ``usage`` de la respuesta de la API."""

    def __init__(self) -> None:
        """Inicializa contadores de tokens plausibles."""
        self.input_tokens = 2_000
        self.output_tokens = 300
        self.cache_creation_input_tokens = 0
        self.cache_read_input_tokens = 1_500


class BloqueTexto:
    """Imita un bloque de contenido de tipo texto."""

    def __init__(self, texto: str) -> None:
        """Guarda el texto del bloque."""
        self.text = texto


class RespuestaFalsa:
    """Imita el objeto ``Message`` que devuelve la API."""

    def __init__(self, texto: str) -> None:
        """Construye una respuesta con un solo bloque de texto."""
        self.content = [BloqueTexto(texto)]
        self.usage = UsoFalso()


class ClienteFalso:
    """Imita ``anthropic.Anthropic`` con comportamiento configurable."""

    def __init__(
        self,
        respuestas: Optional[List[Any]] = None,
        excepcion: Optional[Exception] = None,
    ) -> None:
        """Configura las respuestas o la excepción a lanzar."""
        self.respuestas = respuestas or []
        self.excepcion = excepcion
        self.llamadas: List[Dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        """Registra la llamada y devuelve la siguiente respuesta configurada."""
        self.llamadas.append(kwargs)
        if self.excepcion is not None:
            raise self.excepcion
        if not self.respuestas:
            raise AssertionError("El cliente falso se quedó sin respuestas configuradas")
        return self.respuestas.pop(0)


def respuesta_json(
    simbolo: str = "NVDA",
    tipo: str = "nueva_entrada",
    accion: str = "COMPRAR",
    stop: Optional[float] = 114.0,
    target: Optional[float] = 132.0,
    escalar: bool = False,
) -> RespuestaFalsa:
    """Construye una respuesta bien formada del modelo.

    Args:
        simbolo: Ticker.
        tipo: Tipo de análisis.
        accion: Acción sugerida.
        stop: Nivel de stop.
        target: Nivel de target.
        escalar: Si el modelo pide escalamiento.

    Returns:
        La respuesta falsa.
    """
    return RespuestaFalsa(
        json.dumps(
            {
                "analisis": [
                    {
                        "simbolo": simbolo,
                        "tipo": tipo,
                        "accion": accion,
                        "confianza": 0.82,
                        "stop_loss": stop,
                        "profit_target": target,
                        "indicadores_a_favor": 4,
                        "requiere_escalamiento": escalar,
                        "razonamiento": "Confluencia sólida.",
                    }
                ]
            }
        )
    )


CONTEXTO = {"simbolos": [{"simbolo": "NVDA", "precio_actual": 120.0}], "total_simbolos": 1}


@pytest.fixture
def analizador(config: Any, risk_manager: Any) -> Any:
    """Fábrica de analizadores con cliente falso inyectado."""

    def construir(cliente: ClienteFalso) -> ClaudeAnalyzer:
        return ClaudeAnalyzer(config, risk_manager, cliente=cliente)

    return construir


# ===========================================================================
# Camino feliz
# ===========================================================================
class TestRespuestaValida:
    """Una respuesta bien formada se convierte en análisis utilizable."""

    def test_parsea_correctamente(self, analizador: Any) -> None:
        """Los campos llegan al objeto de dominio."""
        cliente = ClienteFalso([respuesta_json()])

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        )

        assert respuesta.exitosa
        analisis = respuesta.para("NVDA")
        assert analisis.accion == "COMPRAR"
        assert analisis.stop_loss == 114.0
        assert analisis.confianza == 0.82

    def test_usa_opus_en_los_ciclos_de_entrada(self, analizador: Any) -> None:
        """Las decisiones importantes van con el modelo principal."""
        cliente = ClienteFalso([respuesta_json()])

        analizador(cliente).analizar(CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada")

        assert cliente.llamadas[0]["model"] == "claude-opus-5"

    def test_usa_haiku_en_el_monitoreo(self, analizador: Any) -> None:
        """El monitoreo rutinario usa el modelo barato."""
        cliente = ClienteFalso([respuesta_json(accion="MANTENER", tipo="estado_actual")])

        analizador(cliente).analizar(CONTEXTO, TipoLlamada.MONITOREO, "mantener_o_ajustar")

        assert "haiku" in cliente.llamadas[0]["model"]

    def test_el_system_prompt_lleva_el_rol_correcto(self, analizador: Any) -> None:
        """El prompt establece el rol de analista con enfoque en riesgo."""
        cliente = ClienteFalso([respuesta_json()])

        analizador(cliente).analizar(CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada")

        system = cliente.llamadas[0]["system"]
        assert SYSTEM_PROMPT_BASE in system[0]["text"]
        assert "proteger el capital" in system[0]["text"]

    def test_marca_el_prompt_para_cacheo(self, analizador: Any) -> None:
        """La parte fija del prompt se marca para el caché."""
        cliente = ClienteFalso([respuesta_json()])

        analizador(cliente).analizar(CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada")

        assert cliente.llamadas[0]["system"][0]["cache_control"] == {"type": "ephemeral"}

    def test_el_contexto_va_completo_en_cada_llamada(self, analizador: Any) -> None:
        """Cada llamada es independiente: no se asume memoria del modelo."""
        cliente = ClienteFalso([respuesta_json()])

        analizador(cliente).analizar(CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada")

        mensaje = cliente.llamadas[0]["messages"][0]["content"]
        assert "NVDA" in mensaje
        assert "cada llamada es independiente" in mensaje

    def test_registra_el_gasto(self, analizador: Any, risk_manager: Any) -> None:
        """Cada llamada acumula su costo estimado en el presupuesto mensual."""
        cliente = ClienteFalso([respuesta_json()])

        analizador(cliente).analizar(CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada")

        assert risk_manager.estado_gasto_ia().llamadas == 1
        assert risk_manager.estado_gasto_ia().gastado_usd > 0


# ===========================================================================
# Fallos
# ===========================================================================
class TestManejoDeFallos:
    """Ningún fallo puede acabar en una operación."""

    def test_timeout_se_trata_como_sin_senal(self, analizador: Any) -> None:
        """Un timeout no produce análisis."""

        class ErrorTimeout(Exception):
            pass

        ErrorTimeout.__name__ = "APITimeoutError"
        cliente = ClienteFalso(excepcion=ErrorTimeout("se agotó el tiempo"))

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        )

        assert not respuesta.exitosa
        assert respuesta.estado == EstadoRespuesta.TIMEOUT.value
        assert "SIN SEÑAL" in respuesta.mensaje

    def test_rate_limit_se_detecta(self, analizador: Any) -> None:
        """Un 429 se clasifica como rate limit."""

        class ErrorRate(Exception):
            pass

        ErrorRate.__name__ = "RateLimitError"
        cliente = ClienteFalso(excepcion=ErrorRate("429 too many requests"))

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        )

        assert respuesta.estado == EstadoRespuesta.RATE_LIMIT.value

    def test_reintenta_antes_de_rendirse(self, analizador: Any, config: Any) -> None:
        """Se agotan los reintentos configurados antes de dar por perdida la llamada."""
        cliente = ClienteFalso(excepcion=RuntimeError("error de red"))

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        )

        esperado = int(config.claude_api["max_retries"]) + 1
        assert len(cliente.llamadas) == esperado
        assert respuesta.intentos == esperado

    def test_json_malformado_se_rechaza(self, analizador: Any) -> None:
        """Un texto que no es JSON no se aprovecha a medias."""
        cliente = ClienteFalso([RespuestaFalsa("lo siento, no puedo responder"), RespuestaFalsa("otra vez mal"), RespuestaFalsa("y otra")])

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        )

        assert not respuesta.exitosa
        assert respuesta.estado == EstadoRespuesta.JSON_INVALIDO.value

    def test_limpia_el_markdown_alrededor_del_json(self, analizador: Any) -> None:
        """Si el modelo envuelve el JSON en un bloque de código, se limpia."""
        payload = json.dumps(
            {
                "analisis": [
                    {
                        "simbolo": "NVDA",
                        "tipo": "nueva_entrada",
                        "accion": "ESPERAR",
                        "confianza": 0.4,
                        "stop_loss": None,
                        "profit_target": None,
                        "indicadores_a_favor": 2,
                        "requiere_escalamiento": False,
                        "razonamiento": "Sin confluencia.",
                    }
                ]
            }
        )
        cliente = ClienteFalso([RespuestaFalsa(f"```json\n{payload}\n```")])

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        )

        assert respuesta.exitosa
        assert respuesta.para("NVDA").accion == "ESPERAR"

    def test_accion_invalida_se_rechaza(self, analizador: Any) -> None:
        """Una acción fuera del catálogo invalida la respuesta."""
        malo = RespuestaFalsa(
            json.dumps(
                {
                    "analisis": [
                        {
                            "simbolo": "NVDA",
                            "tipo": "nueva_entrada",
                            "accion": "VENDER_TODO",
                            "confianza": 0.9,
                            "stop_loss": 114.0,
                            "profit_target": 132.0,
                            "indicadores_a_favor": 4,
                            "requiere_escalamiento": False,
                            "razonamiento": "x",
                        }
                    ]
                }
            )
        )
        cliente = ClienteFalso([malo, malo, malo])

        assert not analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        ).exitosa

    def test_comprar_sin_niveles_se_rechaza(self, analizador: Any) -> None:
        """Sin stop ni target no se puede construir el bracket de protección."""
        malo = respuesta_json(accion="COMPRAR", stop=None, target=None)
        cliente = ClienteFalso([malo, malo, malo])

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        )

        assert not respuesta.exitosa

    def test_comprar_sobre_posicion_abierta_se_rechaza(self, analizador: Any) -> None:
        """La prevención de apilamiento no depende de que el modelo obedezca.

        Si el modelo devuelve ``COMPRAR`` en un análisis de tipo
        ``estado_actual``, el cliente lo rechaza aunque el prompt le haya dicho
        explícitamente que no lo hiciera.
        """
        malo = respuesta_json(tipo="estado_actual", accion="COMPRAR")
        cliente = ClienteFalso([malo, malo, malo])

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.MONITOREO, "mantener_o_ajustar"
        )

        assert not respuesta.exitosa
        assert respuesta.estado == EstadoRespuesta.JSON_INVALIDO.value

    def test_confianza_fuera_de_rango_se_rechaza(self, analizador: Any) -> None:
        """La confianza debe estar entre 0 y 1."""
        malo = RespuestaFalsa(
            json.dumps(
                {
                    "analisis": [
                        {
                            "simbolo": "NVDA",
                            "tipo": "nueva_entrada",
                            "accion": "COMPRAR",
                            "confianza": 4.5,
                            "stop_loss": 114.0,
                            "profit_target": 132.0,
                            "indicadores_a_favor": 4,
                            "requiere_escalamiento": False,
                            "razonamiento": "x",
                        }
                    ]
                }
            )
        )
        cliente = ClienteFalso([malo, malo, malo])

        assert not analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        ).exitosa


# ===========================================================================
# Freno de gasto
# ===========================================================================
class TestFrenoDeGasto:
    """El presupuesto manda sobre el modelo deseado."""

    def test_presupuesto_agotado_no_llama(
        self, analizador: Any, risk_manager: Any
    ) -> None:
        """Al 100% del presupuesto no se hace ninguna petición."""
        risk_manager.registrar_gasto_ia(16.0)
        cliente = ClienteFalso([respuesta_json()])

        respuesta = analizador(cliente).analizar(
            CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada"
        )

        assert respuesta.estado == EstadoRespuesta.PRESUPUESTO_AGOTADO.value
        assert cliente.llamadas == []

    def test_modo_degradado_sustituye_opus_por_haiku(
        self, analizador: Any, risk_manager: Any
    ) -> None:
        """Al 95% se fuerza Haiku incluso en un ciclo de entrada."""
        risk_manager.registrar_gasto_ia(14.4)
        cliente = ClienteFalso([respuesta_json()])

        analizador(cliente).analizar(CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada")

        assert "haiku" in cliente.llamadas[0]["model"]


# ===========================================================================
# Escalamiento
# ===========================================================================
class TestEscalamiento:
    """Haiku puede pedir una segunda opinión a Opus, salvo en modo degradado."""

    def test_escala_cuando_hay_ambiguedad(self, analizador: Any) -> None:
        """Si Haiku marca ambigüedad, se repite el análisis con Opus."""
        cliente = ClienteFalso(
            [
                respuesta_json(tipo="estado_actual", accion="MANTENER", escalar=True),
                respuesta_json(tipo="estado_actual", accion="CERRAR"),
            ]
        )

        respuesta = analizador(cliente).analizar_con_escalamiento(
            CONTEXTO, "mantener_o_ajustar"
        )

        assert len(cliente.llamadas) == 2
        assert cliente.llamadas[1]["model"] == "claude-opus-5"
        assert respuesta.para("NVDA").accion == "CERRAR"

    def test_no_escala_sin_ambiguedad(self, analizador: Any) -> None:
        """Sin ambigüedad, una sola llamada."""
        cliente = ClienteFalso(
            [respuesta_json(tipo="estado_actual", accion="MANTENER", escalar=False)]
        )

        analizador(cliente).analizar_con_escalamiento(CONTEXTO, "mantener_o_ajustar")

        assert len(cliente.llamadas) == 1

    def test_no_escala_en_modo_degradado(
        self, analizador: Any, risk_manager: Any
    ) -> None:
        """Con el presupuesto al 95%, se conserva la lectura de Haiku.

        Es preferible una respuesta de Haiku a quedarse sin presupuesto para el
        ciclo de decisión del lunes.
        """
        risk_manager.registrar_gasto_ia(14.4)
        cliente = ClienteFalso(
            [respuesta_json(tipo="estado_actual", accion="MANTENER", escalar=True)]
        )

        analizador(cliente).analizar_con_escalamiento(CONTEXTO, "mantener_o_ajustar")

        assert len(cliente.llamadas) == 1


# ===========================================================================
# Sin cliente configurado
# ===========================================================================
def test_sin_cliente_no_falla(config: Any, risk_manager: Any) -> None:
    """Sin API key, el bot sigue operando con protecciones mecánicas."""
    analizador = ClaudeAnalyzer(config, risk_manager, api_key="", cliente=None)

    respuesta = analizador.analizar(CONTEXTO, TipoLlamada.CICLO_ENTRADA, "nueva_entrada")

    assert respuesta.estado == EstadoRespuesta.NO_LLAMADO.value


# ===========================================================================
# El prompt no puede divergir de los límites que valida el sistema
# ===========================================================================
class TestPromptLigadoALaConfiguracion:
    """Los límites duros que anuncia el prompt salen de la configuración.

    Estaban escritos a mano en el texto. Eso es una trampa silenciosa: subir
    `min_risk_reward_ratio` en el YAML sin editar el prompt haría que Claude
    siguiera proponiendo el ratio viejo, que `validar_niveles` rechazaría — y un
    nivel rechazado descarta la recomendación COMPLETA. El bot dejaría de operar
    sin un solo error en el log, solo recomendaciones que nunca pasan.
    """

    def _instrucciones(self, analizador: Any, cliente_falso: Any) -> str:
        """Devuelve el bloque de system prompt que se manda a la API."""
        instancia = analizador(cliente_falso)
        bloques, _ = instancia._construir_mensajes(CONTEXTO, "nueva_entrada")
        return bloques[0]["text"]

    def test_el_prompt_anuncia_el_ratio_de_la_configuracion(
        self, analizador: Any, config: Any
    ) -> None:
        """Si el prompt y el validador no dicen lo mismo, el bot se paraliza."""
        texto = self._instrucciones(analizador, ClienteFalso([respuesta_json()]))
        esperado = config.risk.get("stop_and_target", {}).get("min_risk_reward_ratio")

        assert esperado is not None, "La configuración debe declarar el ratio mínimo"
        assert f"{esperado}" in texto, (
            f"El prompt debe anunciar el ratio mínimo configurado ({esperado}), "
            f"no un valor escrito a mano"
        )

    def test_el_prompt_anuncia_los_limites_del_stop_de_la_configuracion(
        self, analizador: Any, config: Any
    ) -> None:
        """Mismo razonamiento para la banda del stop."""
        texto = self._instrucciones(analizador, ClienteFalso([respuesta_json()]))
        limites = config.risk.get("stop_and_target", {})
        minimo = limites.get("min_stop_distance_pct") * 100
        maximo = limites.get("max_stop_distance_pct") * 100

        assert f"{minimo:g}%" in texto
        assert f"{maximo:g}%" in texto

    def test_el_prompt_anuncia_el_tope_del_target_de_la_configuracion(
        self, analizador: Any, config: Any
    ) -> None:
        """El tope del target interactúa con el ratio y tiene que ser coherente."""
        texto = self._instrucciones(analizador, ClienteFalso([respuesta_json()]))
        tope = config.risk.get("stop_and_target", {}).get("max_target_distance_pct") * 100

        assert f"{tope:g}%" in texto

    def test_el_tope_del_target_admite_el_ratio_con_el_stop_mas_ancho(
        self, config: Any
    ) -> None:
        """Coherencia aritmética entre los tres límites.

        El target de una propuesta válida es ``ratio x distancia_stop``. Si el
        tope del target es menor que ``ratio x stop_maximo``, las entradas con el
        stop más ancho —las de los símbolos más volátiles— se rechazan siempre,
        y nadie se enteraría: el motivo del rechazo habla del target, no del
        stop.
        """
        limites = config.risk.get("stop_and_target", {})
        ratio = limites.get("min_risk_reward_ratio")
        stop_maximo = limites.get("max_stop_distance_pct")
        tope_target = limites.get("max_target_distance_pct")

        assert ratio * stop_maximo <= tope_target, (
            f"Con ratio {ratio} y stop máximo {stop_maximo:.1%}, el target "
            f"necesario es {ratio * stop_maximo:.1%}, por encima del tope "
            f"{tope_target:.1%}: esas entradas se rechazarían siempre"
        )
