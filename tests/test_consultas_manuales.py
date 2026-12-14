"""Pruebas de las consultas manuales por Telegram (``/pregunta`` y ``/analiza``).

Este comando añade la única vía por la que el usuario puede gastar presupuesto
de Claude a voluntad, así que las pruebas se concentran en las dos formas en que
puede hacer daño.

**La primera es presupuestaria, y es indirecta.** El contador de gasto es UNO y
su estado degrada el camino de trading: al 95% el bot deja de usar Opus, al 100%
deja de llamar. Sin sub-tope, una tarde de curiosidad haría que el ciclo del
lunes decidiera con Haiku sin que apareciera ningún error en el log. De ahí que
se pruebe que el gasto se acumula en **los dos** contadores y que el sub-tope
corta aunque al global le sobre cupo.

**La segunda es peor: que la respuesta se confunda con una recomendación.** Una
consulta no pasa por confluencia, dimensionamiento, PDT, psicología ni
prevención de apilamiento, y un símbolo fuera de ``symbols_config.yaml`` el bot
no puede operarlo de ninguna forma. Se prueba que no existe ningún camino de
una consulta a un objeto ejecutable.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List, Optional

import pytest

from src.ai.claude_analyzer import ClaudeAnalyzer, RespuestaConsulta
from src.risk.risk_manager import ORIGEN_CONSULTA_MANUAL
from src.timeutils import ahora_utc


class UsoFalso:
    """Imita ``usage`` de la respuesta de la API."""

    def __init__(self, entrada: int, salida: int) -> None:
        """Inicializa el doble."""
        self.input_tokens = entrada
        self.output_tokens = salida
        self.cache_creation_input_tokens = 0
        self.cache_read_input_tokens = 0


class BloqueFalso:
    """Imita un bloque de texto de la respuesta."""

    def __init__(self, texto: str) -> None:
        """Inicializa el doble."""
        self.type = "text"
        self.text = texto


class RespuestaApiFalsa:
    """Imita el objeto que devuelve ``messages.create``."""

    def __init__(self, texto: str, entrada: int = 1_000, salida: int = 300) -> None:
        """Inicializa el doble."""
        self.content = [BloqueFalso(texto)]
        self.usage = UsoFalso(entrada, salida)


class MensajesFalsos:
    """Imita ``cliente.messages``, apuntando cada llamada."""

    def __init__(self, texto: str = "Respuesta de prueba.", fallar: bool = False) -> None:
        """Inicializa el doble."""
        self.texto = texto
        self.fallar = fallar
        self.llamadas: List[Dict[str, Any]] = []

    def create(self, **kwargs: Any) -> RespuestaApiFalsa:
        """Registra la llamada y devuelve la respuesta configurada."""
        self.llamadas.append(kwargs)
        if self.fallar:
            raise TimeoutError("timeout simulado")
        return RespuestaApiFalsa(self.texto)


class ClienteFalso:
    """Imita el cliente de Anthropic."""

    def __init__(self, texto: str = "Respuesta de prueba.", fallar: bool = False) -> None:
        """Inicializa el doble."""
        self.messages = MensajesFalsos(texto, fallar)


@pytest.fixture
def cliente() -> ClienteFalso:
    """Cliente de Anthropic falso."""
    return ClienteFalso()


@pytest.fixture
def analizador(config: Any, risk_manager: Any, cliente: ClienteFalso) -> ClaudeAnalyzer:
    """Analizador con cliente falso, sin red."""
    return ClaudeAnalyzer(config=config, risk_manager=risk_manager, cliente=cliente)


class TestElSubPresupuestoProtegeAlTrading:
    """La restricción más importante del bloque."""

    def test_el_gasto_se_acumula_en_los_dos_contadores(
        self, analizador: ClaudeAnalyzer, risk_manager: Any
    ) -> None:
        """Global y sub-contador, en la misma llamada.

        Solo en el suyo dejaría el gasto global subestimado y el freno del 95%
        se dispararía tarde. Solo en el global dejaría el sub-tope sin acumular
        nada y no frenaría nunca.
        """
        global_antes = risk_manager.estado_gasto_ia().gastado_usd
        sub_antes = risk_manager.estado_consultas_manuales().gastado_usd

        respuesta = analizador.consultar("¿qué es un grupo OCA?")

        assert respuesta.exitosa
        global_despues = risk_manager.estado_gasto_ia().gastado_usd
        sub_despues = risk_manager.estado_consultas_manuales().gastado_usd

        assert global_despues > global_antes, "El gasto global no se acumuló."
        assert sub_despues > sub_antes, "El sub-contador no se acumuló."
        # El mismo importe en los dos: es una sola llamada, no dos cobros.
        assert (global_despues - global_antes) == pytest.approx(sub_despues - sub_antes)

    def test_el_subtope_corta_aunque_al_global_le_sobre_cupo(
        self, analizador: ClaudeAnalyzer, risk_manager: Any, cliente: ClienteFalso
    ) -> None:
        """El caso que da sentido a todo el diseño.

        El presupuesto global son $15 y apenas se usa. Si el sub-tope no
        existiera, nada frenaría las consultas hasta empujar el contador global
        a modo degradado.
        """
        # Gasto que agota los $3 del sub-cupo pero deja el global casi intacto.
        risk_manager.registrar_gasto_ia(3.0, origen=ORIGEN_CONSULTA_MANUAL)

        global_ = risk_manager.estado_gasto_ia()
        assert global_.modo == "normal", "El global debe seguir holgado para que el test valga."

        respuesta = analizador.consultar("¿otra pregunta?")

        assert not respuesta.exitosa
        assert "cupo de consultas de este mes" in respuesta.motivo
        assert cliente.messages.llamadas == [], "Se llamó a la API con el cupo agotado."

    def test_el_tope_diario_corta(
        self, analizador: ClaudeAnalyzer, risk_manager: Any, cliente: ClienteFalso, config: Any
    ) -> None:
        limite = int(config.claude_api["manual_queries"]["max_queries_per_day"])
        for _ in range(limite):
            risk_manager.registrar_gasto_ia(0.001, origen=ORIGEN_CONSULTA_MANUAL)

        respuesta = analizador.consultar("una más")

        assert not respuesta.exitosa
        assert "tope de" in respuesta.motivo
        assert cliente.messages.llamadas == []

    def test_el_enfriamiento_corta_una_rafaga(
        self, analizador: ClaudeAnalyzer, cliente: ClienteFalso
    ) -> None:
        """Dos consultas seguidas: la segunda espera."""
        primera = analizador.consultar("primera")
        segunda = analizador.consultar("segunda")

        assert primera.exitosa
        assert not segunda.exitosa
        assert "Espera" in segunda.motivo
        assert len(cliente.messages.llamadas) == 1

    def test_pasado_el_enfriamiento_se_admite(
        self, analizador: ClaudeAnalyzer, risk_manager: Any, config: Any
    ) -> None:
        """El enfriamiento frena ráfagas, no el uso normal."""
        espera = float(config.claude_api["manual_queries"]["cooldown_seconds"])
        analizador.consultar("primera")

        despues = ahora_utc() + timedelta(seconds=espera + 1)
        permitido, motivo, _ = risk_manager.puede_consultar_manualmente(momento=despues)

        assert permitido, motivo

    def test_el_corte_global_bloquea_las_consultas(
        self, analizador: ClaudeAnalyzer, risk_manager: Any, cliente: ClienteFalso, config: Any
    ) -> None:
        """Con el presupuesto del mes agotado no se llama a Claude para nada."""
        risk_manager.registrar_gasto_ia(float(config.claude_api["max_monthly_spend_usd"]) + 1)

        respuesta = analizador.consultar("¿hola?")

        assert not respuesta.exitosa
        assert "presupuesto mensual de Claude está agotado" in respuesta.motivo
        assert cliente.messages.llamadas == []

    def test_el_modo_degradado_no_bloquea(
        self, analizador: ClaudeAnalyzer, risk_manager: Any, config: Any
    ) -> None:
        """Degradado significa 'solo Haiku', y estas consultas usan Haiku siempre.

        Bloquear aquí sería tratar una restricción de modelo como si fuera de
        presupuesto, y le quitaría al usuario la parte más barata del sistema
        justo cuando más falta le hace ahorrar.
        """
        limite = float(config.claude_api["max_monthly_spend_usd"])
        umbral = float(config.claude_api["degraded_mode_at_percent"]) / 100.0
        risk_manager.registrar_gasto_ia(limite * umbral + 0.01)
        assert risk_manager.estado_gasto_ia().modo == "degradado"

        permitido, motivo, _ = risk_manager.puede_consultar_manualmente()

        assert permitido, motivo


class TestSiempreHaiku:
    """Una consulta nunca debe costar cinco veces más de lo necesario."""

    def test_usa_el_modelo_configurado_y_no_opus(
        self, analizador: ClaudeAnalyzer, cliente: ClienteFalso, config: Any
    ) -> None:
        """Con presupuesto de sobra, `modelo_permitido` dejaría pasar Opus.

        Esta ruta no le pregunta: fija el modelo de `manual_queries` y punto.
        """
        assert risk_modo_normal(analizador)

        analizador.consultar("¿qué es el ATR?")

        modelo = cliente.messages.llamadas[0]["model"]
        assert modelo == config.claude_api["monitoring_model_string"]
        assert "opus" not in modelo.lower()

    def test_respeta_su_propio_tope_de_salida(
        self, analizador: ClaudeAnalyzer, cliente: ClienteFalso, config: Any
    ) -> None:
        """La salida cuesta 5x la entrada, así que tiene tope propio y más bajo."""
        esperado = int(config.claude_api["manual_queries"]["max_output_tokens"])
        general = int(config.claude_api["max_output_tokens"])

        analizador.consultar("¿qué es el ATR?")

        assert cliente.messages.llamadas[0]["max_tokens"] == esperado
        assert esperado < general

    def test_no_reintenta_un_fallo(self, config: Any, risk_manager: Any) -> None:
        """Reintentar cobraría tres veces una pregunta que no decide nada."""
        cliente = ClienteFalso(fallar=True)
        analizador = ClaudeAnalyzer(
            config=config, risk_manager=risk_manager, cliente=cliente
        )

        respuesta = analizador.consultar("¿hola?")

        assert not respuesta.exitosa
        assert len(cliente.messages.llamadas) == 1
        assert "no se reintenta" in respuesta.motivo


def risk_modo_normal(analizador: ClaudeAnalyzer) -> bool:
    """Comprueba que el presupuesto global está en modo normal."""
    return analizador.risk_manager.estado_gasto_ia().modo == "normal"


class TestNoEsUnaRecomendacion:
    """La protección estructural: con texto no se arma una orden."""

    def test_la_respuesta_no_lleva_analisis_estructurado(
        self, analizador: ClaudeAnalyzer
    ) -> None:
        """Si llevara `AnalisisIA`, alguien podría construir una `Recomendacion`.

        La asimetría con `RespuestaIA` es la barrera, no un descuido de diseño.
        """
        respuesta = analizador.consultar("analiza AAPL")

        assert isinstance(respuesta, RespuestaConsulta)
        assert not hasattr(respuesta, "analisis")
        assert not hasattr(respuesta, "para")

    def test_una_consulta_no_escribe_recomendaciones_en_el_estado(
        self, analizador: ClaudeAnalyzer, estado: Any
    ) -> None:
        """`/execute` solo puede actuar sobre lo que esté en el estado."""
        antes = dict(estado.recomendaciones_pendientes())

        analizador.consultar("dime que compre AAPL ahora mismo con stop en 220")

        assert dict(estado.recomendaciones_pendientes()) == antes

    def test_el_prompt_le_prohibe_dar_ordenes_y_precios_de_memoria(
        self, analizador: ClaudeAnalyzer, cliente: ClienteFalso
    ) -> None:
        """Las dos instrucciones que evitan el peor resultado del comando.

        La de los precios no es cosmética: el corte de entrenamiento hace que una
        cifra recordada suene igual de segura que un dato real.
        """
        analizador.consultar("¿a cuánto cotiza AAPL?")

        sistema = cliente.messages.llamadas[0]["system"][0]["text"]
        assert "NO das órdenes ejecutables" in sistema
        assert "NO inventas precios" in sistema
        assert "fecha de corte" in sistema


class BotDeComandos:
    """Lo mínimo que necesitan los dos manejadores de comando.

    Se invocan los métodos reales de ``TradingBot`` sobre este doble en vez de
    construir el bot entero: montarlo exigiría conexión, estado en disco y los
    seis servicios, y ninguno participa en la decisión que se prueba.
    """

    def __init__(
        self,
        config: Any,
        journal: Any,
        analizador: ClaudeAnalyzer,
        telegram: Any,
        conectado: bool = True,
        datos_externos: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Inicializa el doble."""
        from src.main import TradingBot

        self.config = config
        self.journal = journal
        self.claude = analizador
        self.telegram = telegram
        self.ib = type("IBFalsoMinimo", (), {"esta_conectado": conectado})()
        self.strategy = type(
            "EstrategiaFalsa",
            (),
            {
                "datos_de_simbolo_externo": lambda _self, simbolo: (
                    datos_externos or {"simbolo": simbolo, "errores": []}
                )
            },
        )()
        self._cmd_pregunta = TradingBot._cmd_pregunta.__get__(self)
        self._cmd_analiza = TradingBot._cmd_analiza.__get__(self)
        self._registrar_consulta_manual = TradingBot._registrar_consulta_manual.__get__(self)


class TestComandos:
    """Las puertas que están en el comando, no en el analizador."""

    @pytest.fixture
    def telegram_real(self, config: Any) -> Any:
        """Notificador real, sin red."""
        from src.notifications.telegram import TelegramNotifier

        return TelegramNotifier(config)

    @pytest.fixture
    def bot(
        self, config: Any, journal: Any, analizador: ClaudeAnalyzer, telegram_real: Any
    ) -> BotDeComandos:
        """Doble con los manejadores reales enganchados."""
        return BotDeComandos(config, journal, analizador, telegram_real)

    def test_un_simbolo_del_universo_se_manda_a_reanalizar(
        self, bot: BotDeComandos, cliente: ClienteFalso
    ) -> None:
        """Dos caminos para lo mismo, uno con puertas y otro sin ellas, sería
        el peor resultado posible de este comando."""
        respuesta = bot._cmd_analiza(["NVDA"])

        assert "/reanalizar NVDA" in respuesta
        assert cliente.messages.llamadas == [], "Se gastó una llamada en un símbolo del universo."

    def test_sin_argumento_explica_el_uso_sin_gastar(
        self, bot: BotDeComandos, cliente: ClienteFalso
    ) -> None:
        assert "Uso:" in bot._cmd_analiza([])
        assert "Uso:" in bot._cmd_pregunta([])
        assert cliente.messages.llamadas == []

    def test_un_ticker_invalido_no_gasta(
        self, bot: BotDeComandos, cliente: ClienteFalso
    ) -> None:
        assert "no parece un ticker" in bot._cmd_analiza(["12345"])
        assert cliente.messages.llamadas == []

    def test_una_pregunta_demasiado_larga_no_gasta(
        self, bot: BotDeComandos, cliente: ClienteFalso, config: Any
    ) -> None:
        """El tope acota el gasto de entrada, que se paga por token."""
        maximo = int(config.claude_api["manual_queries"]["max_question_chars"])
        respuesta = bot._cmd_pregunta(["x" * (maximo + 1)])

        assert "tope son" in respuesta
        assert cliente.messages.llamadas == []

    def test_sin_conexion_a_ib_no_se_analiza_nada(
        self, config: Any, journal: Any, analizador: ClaudeAnalyzer, telegram_real: Any,
        cliente: ClienteFalso
    ) -> None:
        """Sin precio ni velas, Claude contestaría de memoria."""
        bot = BotDeComandos(config, journal, analizador, telegram_real, conectado=False)

        respuesta = bot._cmd_analiza(["AAPL"])

        assert "Sin sesión con IBGateway" in respuesta
        assert cliente.messages.llamadas == []

    def test_la_consulta_se_registra_con_su_tipo_propio(
        self, bot: BotDeComandos, journal: Any
    ) -> None:
        """Nunca como `analisis_de_entrada`.

        Esa muestra existe para medir si Claude aporta sobre el filtro mecánico
        en decisiones de ENTRADA. Una pregunta sobre un símbolo que el bot no
        puede operar contaminaría la única medición honesta que tenemos.
        """
        bot._cmd_pregunta(["¿qué", "es", "el", "ATR?"])

        eventos = journal.eventos()
        tipos = [evento.tipo for evento in eventos]

        assert "consulta_manual" in tipos
        assert "analisis_de_entrada" not in tipos

        consulta = next(e for e in eventos if e.tipo == "consulta_manual")
        assert consulta.detalle["ejecutable"] is False
        assert consulta.detalle["comando"] == "pregunta"

    def test_una_consulta_rechazada_tambien_se_registra(
        self, bot: BotDeComandos, risk_manager: Any, journal: Any
    ) -> None:
        """Saber cuántas veces se topó con el límite es parte de saber si el
        límite está bien puesto."""
        risk_manager.registrar_gasto_ia(3.0, origen=ORIGEN_CONSULTA_MANUAL)

        bot._cmd_pregunta(["¿hola?"])

        eventos = [e for e in journal.eventos() if e.tipo == "consulta_manual"]
        assert eventos
        assert eventos[-1].detalle["exitosa"] is False
        assert eventos[-1].detalle["motivo"]


class TestMensaje:
    """Lo que el usuario ve, que es donde el límite cambia comportamiento."""

    @pytest.fixture
    def telegram_real(self, config: Any) -> Any:
        """Notificador real, sin red: solo se usa el formateador."""
        from src.notifications.telegram import TelegramNotifier

        return TelegramNotifier(config)

    def test_avisa_arriba_de_que_no_es_ejecutable(self, telegram_real: Any) -> None:
        """Como pie de página se leería después de haber creído la recomendación."""
        respuesta = RespuestaConsulta(
            exitosa=True, texto="El setup no encaja.", costo_usd=0.004, restante_usd=2.99
        )
        mensaje = telegram_real.formatear_consulta(respuesta)

        posicion_aviso = mensaje.index("NO puede ejecutar")
        posicion_texto = mensaje.index("El setup no encaja.")
        assert posicion_aviso < posicion_texto

    def test_el_mensaje_lleva_su_propio_coste(self, telegram_real: Any) -> None:
        """Un presupuesto solo cambia comportamiento si se ve al gastarlo."""
        respuesta = RespuestaConsulta(
            exitosa=True,
            texto="Respuesta.",
            costo_usd=0.0042,
            restante_usd=2.9,
            consultas_restantes_hoy=7,
        )
        mensaje = telegram_real.formatear_consulta(respuesta)

        assert "$0.0042" in mensaje
        assert "$2.90" in mensaje
        assert "7 consulta" in mensaje

    def test_ensena_los_datos_mecanicos_aunque_claude_no_conteste(
        self, telegram_real: Any
    ) -> None:
        """Una respuesta degradada útil vale más que un 'no hay presupuesto'."""
        datos = {
            "simbolo": "AAPL",
            "precio": 232.15,
            "tipo_de_dato": "diferido (~15 min de retraso)",
            "tecnico": {"alcistas": 4, "bajistas": 1},
            "niveles_mecanicos": {
                "stop": 218.40,
                "target": 287.15,
                "pct_al_stop": -0.0592,
                "pct_al_target": 0.2369,
            },
            "parametros_prestados_de": "NVDA",
            "errores": [],
        }
        respuesta = RespuestaConsulta(
            exitosa=False, motivo="Se agotó el cupo de consultas de este mes.", restante_usd=0.0
        )

        mensaje = telegram_real.formatear_consulta(respuesta, datos=datos)

        assert "$232.15" in mensaje
        assert "4/5 alcistas" in mensaje
        assert "$218.40" in mensaje
        assert "Se agotó el cupo" in mensaje

    def test_advierte_de_los_parametros_prestados(self, telegram_real: Any) -> None:
        """Sin el aviso, la confluencia se leería como si estuviera calibrada."""
        datos = {
            "simbolo": "AAPL",
            "precio": 232.15,
            "tecnico": {"alcistas": 4, "bajistas": 1},
            "parametros_prestados_de": "NVDA",
            "errores": [],
        }
        mensaje = telegram_real.formatear_consulta(
            RespuestaConsulta(exitosa=True, texto="ok"), datos=datos
        )

        assert "parámetros de NVDA" in mensaje
        assert "NO puede operar AAPL" in mensaje

    def test_dice_lo_que_falto_en_vez_de_callarlo(self, telegram_real: Any) -> None:
        datos = {
            "simbolo": "AAPL",
            "precio": None,
            "tecnico": None,
            "parametros_prestados_de": "NVDA",
            "errores": ["precio: no llegó ningún tick", "ATR: no se pudo calcular"],
        }
        mensaje = telegram_real.formatear_consulta(
            RespuestaConsulta(exitosa=True, texto="ok"), datos=datos
        )

        assert "no llegó ningún tick" in mensaje
        assert "ATR: no se pudo calcular" in mensaje
