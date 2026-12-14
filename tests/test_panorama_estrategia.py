"""Tests del panorama mecánico construido sobre datos reales de la estrategia.

``tests/test_panorama.py`` cubre la aritmética pura. Aquí se comprueba lo que
esa aritmética no puede saber sola:

* Que el panorama **no llama a Claude**. Es su razón de existir: si gastara,
  ejecutarlo cada 30 minutos costaría lo mismo que el ciclo de entrada.
* Que consulta los precios de los 16 símbolos con **una sola espera**. El bucle
  de tareas del bot es de un hilo; una espera por símbolo lo bloquearía más de
  dos minutos cada media hora y se comería dos pasadas de la tarea de seguridad.
* Que el tamaño que enseña sale del gestor de riesgo REAL, con sus topes, y no
  de una fórmula propia que enseñaría acciones que ``/execute`` nunca compraría.
"""

from __future__ import annotations

import dataclasses

from typing import Any

import pytest

from src.analysis.panorama import Zona
from src.trading.strategy import SwingTradingStrategy
from tests.test_strategy import (
    ClaudeFalso,
    NoticiasFalsas,
    analisis_tecnico_alcista,
    velas_alcistas,
)

# Precio con el que el analizador técnico reporta cada símbolo. NO es el precio
# que usa el panorama para dimensionar: ese lo pide a IB, y esa separación es
# deliberada — las velas son diarias y están cacheadas 4 horas, mientras que las
# cifras en dólares tienen que ser del momento.
PRECIOS_TECNICOS = {"NVDA": 120.0, "TTWO": 150.0}


@pytest.fixture
def claude_falso() -> ClaudeFalso:
    """Doble de Claude. Aquí solo sirve para comprobar que NO se le llama."""
    return ClaudeFalso()


@pytest.fixture
def strategy(
    config: Any,
    ib: Any,
    position_manager: Any,
    risk_manager: Any,
    journal: Any,
    claude_falso: ClaudeFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> SwingTradingStrategy:
    """Estrategia con dobles, igual que la de ``test_strategy.py``.

    Se duplica en vez de importarse porque una fixture importada arrastraría
    también las suyas y ataría este archivo a los cambios del otro.
    """
    from src.data.cache import Cache
    from src.risk.pdt_checker import PDTChecker
    from src.risk.psychology_checker import PsychologyChecker

    estrategia = SwingTradingStrategy(
        config=config,
        ib=ib,
        position_manager=position_manager,
        risk_manager=risk_manager,
        pdt_checker=PDTChecker(journal, config.risk.get("pdt", {})),
        psychology_checker=PsychologyChecker(
            journal, config.risk.get("psychology", {}), config.market_timezone
        ),
        news=NoticiasFalsas(),
        claude=claude_falso,
        journal=journal,
        cache=Cache(config.state_path("cache_directory")),
    )

    monkeypatch.setattr(
        estrategia,
        "_analizar_tecnico",
        lambda simbolo: (
            analisis_tecnico_alcista(simbolo, PRECIOS_TECNICOS.get(simbolo, 120.0)),
            velas_alcistas(precio_final=PRECIOS_TECNICOS.get(simbolo, 120.0)),
        ),
    )
    return estrategia


@pytest.fixture
def universo(config: Any, monkeypatch: pytest.MonkeyPatch) -> list:
    """Reduce el universo a dos símbolos para que los asertos sean legibles.

    Se parchea la CLASE y no la instancia porque ``Config`` es un dataclass
    congelado: escribir en la instancia lanza ``FrozenInstanceError``.

    **Se parchean las DOS listas desde el 20/10/2026.** El panorama vigila
    `simbolos_declarados()` —los 16, para alimentar el libro sombra— y el ciclo
    de entrada recorre `simbolos_habilitados()`. Parchear solo una dejaba el
    panorama sobre los 16 reales y estos asertos ilegibles. Aquí los dos
    símbolos son declarados Y operables; el caso en que difieren lo cubre
    :class:`TestElUniversoVigiladoNoEsElOperable`.
    """
    monkeypatch.setattr(type(config), "simbolos_habilitados", lambda self: ["NVDA", "TTWO"])
    monkeypatch.setattr(type(config), "simbolos_declarados", lambda self: ["NVDA", "TTWO"])
    return ["NVDA", "TTWO"]


class TestElPanoramaEsGratis:
    """La propiedad que justifica todo el diseño."""

    def test_no_llama_a_claude(
        self,
        strategy: SwingTradingStrategy,
        claude_falso: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """Ni una sola llamada, con o sin posiciones abiertas.

        Si esta prueba se pone roja, el panorama dejó de ser gratis y la
        cadencia de 30 minutos pasó a costar dinero sin que nadie lo decidiera.
        """
        strategy.construir_panorama(resumen_cuenta)

        assert claude_falso.llamadas == []

    def test_una_sola_espera_para_todo_el_lote(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """Dos símbolos, una espera.

        `IBIntegration.consultar_mercado` duerme el timeout completo SIEMPRE,
        no hasta que llegan los datos. En bucle, 16 símbolos son 128 segundos
        de hilo bloqueado.
        """
        ib_falso.esperas.clear()

        strategy.construir_panorama(resumen_cuenta)

        assert len(ib_falso.esperas) == 1, (
            f"Se durmió {len(ib_falso.esperas)} veces para {len(universo)} símbolos. "
            f"Debe ser una sola espera para todo el lote."
        )

    def test_suscribe_todos_los_simbolos_antes_de_esperar(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """Los datos solo llegan si la suscripción es anterior a la espera."""
        ib_falso.contratos_suscritos.clear()

        strategy.construir_panorama(resumen_cuenta)

        suscritos = {getattr(c, "symbol", "") for c in ib_falso.contratos_suscritos}
        assert suscritos == set(universo)


class TestCifrasDeLosCandidatos:
    """Lo que el usuario pidió: USD y % de los símbolos comprables."""

    def test_un_simbolo_que_califica_trae_niveles_tamano_y_porcentajes(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        ib_falso.precios_por_simbolo = {"NVDA": 120.0, "TTWO": 150.0}

        panorama = strategy.construir_panorama(resumen_cuenta)
        fila = next(f for f in panorama.filas if f.simbolo == "NVDA")

        assert fila.califica
        assert fila.stop is not None and fila.stop < fila.precio
        assert fila.target is not None and fila.target > fila.precio
        assert fila.pct_al_stop is not None and fila.pct_al_stop < 0
        assert fila.pct_al_target is not None and fila.pct_al_target > 0
        assert fila.cantidad and fila.cantidad > 0
        assert fila.riesgo_usd and fila.riesgo_usd > 0
        assert fila.capital_usd and fila.capital_usd > 0
        # Un candidato no tiene tramo: sus niveles salen del precio de ahora,
        # así que el avance sería la misma constante para todos los símbolos.
        assert fila.zona is None

    def test_los_niveles_respetan_la_banda_del_validador(
        self,
        strategy: SwingTradingStrategy,
        config: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """Un stop fuera de la banda haría que /execute rechazara la entrada.

        Enseñar una operación que el propio validador rechazaría sería peor que
        no enseñar nada: el usuario la aprobaría y el bot la tiraría.
        """
        limites = config.risk["stop_and_target"]
        minimo = float(limites["min_stop_distance_pct"])
        maximo = float(limites["max_stop_distance_pct"])

        panorama = strategy.construir_panorama(resumen_cuenta)

        for fila in panorama.filas:
            if fila.stop is None or fila.precio is None:
                continue
            distancia = (fila.precio - fila.stop) / fila.precio
            assert minimo - 1e-9 <= distancia <= maximo + 1e-9, (
                f"{fila.simbolo}: stop a {distancia:.2%}, fuera de [{minimo:.2%}, {maximo:.2%}]."
            )

    def test_el_ratio_mostrado_es_el_configurado(
        self,
        strategy: SwingTradingStrategy,
        config: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """El panorama debe enseñar el ratio que rige, no uno heredado.

        Es el mismo fallo que ya mordió al prompt: un número escrito a mano que
        sobrevive a un cambio de configuración y nadie nota hasta que las
        cifras dejan de cuadrar.
        """
        esperado = float(config.risk["stop_and_target"]["min_risk_reward_ratio"])

        panorama = strategy.construir_panorama(resumen_cuenta)

        for fila in panorama.filas:
            if fila.stop is None or fila.target is None or fila.precio is None:
                continue
            ratio = (fila.target - fila.precio) / (fila.precio - fila.stop)
            assert ratio == pytest.approx(esperado, rel=1e-6)

    def test_el_tamano_viene_del_gestor_de_riesgo(
        self,
        strategy: SwingTradingStrategy,
        resumen_cuenta: Any,
        universo: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Si el riesgo bloquea, la fila lo dice y no enseña un tamaño.

        Enseñar 1.058 acciones de algo que el tope de 8 posiciones va a rechazar
        es prometer una compra que no va a ocurrir.
        """
        from src.risk.risk_manager import ResultadoRiesgo

        monkeypatch.setattr(
            strategy.risk_manager,
            "calcular_tamano_posicion",
            lambda **kwargs: ResultadoRiesgo(
                permitido=False,
                motivo="Tope de 8 posiciones simultáneas alcanzado.",
                motivo_codigo="tope_posiciones_simultaneas",
            ),
        )

        panorama = strategy.construir_panorama(resumen_cuenta)
        fila = next(f for f in panorama.filas if f.simbolo == "NVDA")

        assert fila.bloqueo == "Tope de 8 posiciones simultáneas alcanzado."
        assert not fila.es_candidato
        assert fila.riesgo_usd is None
        assert panorama.candidatos == []
        # El código de la puerta viaja hasta la fila, no solo el texto: es lo que
        # deja que el log diga cuál de las seis puertas bloqueó.
        assert fila.codigo_bloqueo == "tope_posiciones_simultaneas"
        assert "bloqueo=tope_posiciones_simultaneas" in fila.clave_legible()


class TestPosicionesAbiertas:
    """La rama que contesta 'cómo va lo que ya tengo'."""

    def test_usa_los_niveles_reales_no_los_mecanicos(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        estado: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """Con un stop vivo en IB, el panorama enseña ESE, no uno calculado.

        Enseñar un stop mecánico cuando hay otro colocado sería describir una
        protección que no existe.
        """
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 100, 118.0)]
        estado.guardar_niveles("NVDA", stop_loss=110.0, profit_target=150.0)

        panorama = strategy.construir_panorama(resumen_cuenta)
        fila = next(f for f in panorama.filas if f.simbolo == "NVDA")

        assert fila.hay_posicion
        assert fila.stop == pytest.approx(110.0)
        assert fila.target == pytest.approx(150.0)
        assert fila.cantidad_abierta == 100
        assert fila.precio_entrada == pytest.approx(118.0)

    def test_una_posicion_abierta_no_aparece_como_candidato(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        estado: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """Es la prevención de apilamiento, vista desde el panorama."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 100, 118.0)]
        estado.guardar_niveles("NVDA", stop_loss=110.0, profit_target=150.0)

        panorama = strategy.construir_panorama(resumen_cuenta)

        assert "NVDA" not in [f.simbolo for f in panorama.candidatos]
        assert "NVDA" in [f.simbolo for f in panorama.posiciones]


class TestRobustez:
    """El panorama es informativo: vale incompleto, nunca vale roto."""

    def test_un_simbolo_sin_precio_sale_con_nota_no_desaparece(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """Un símbolo ausente del mensaje se leería como 'aquí no pasa nada'."""
        ib_falso.precios_por_simbolo = {"NVDA": 120.0, "TTWO": None}

        panorama = strategy.construir_panorama(resumen_cuenta)

        simbolos = [f.simbolo for f in panorama.filas]
        assert simbolos == universo

        fila = next(f for f in panorama.filas if f.simbolo == "TTWO")
        assert fila.precio is None
        assert "Sin precio" in fila.nota
        assert not fila.es_candidato

    def test_una_pausa_activa_devuelve_panorama_vacio_con_motivo(
        self,
        strategy: SwingTradingStrategy,
        resumen_cuenta: Any,
        universo: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Durante una pausa no se consultan posiciones, y eso se dice."""
        monkeypatch.setattr(
            strategy.position_manager,
            "consultas_permitidas",
            lambda: (False, "Pausa manual activa."),
        )

        panorama = strategy.construir_panorama(resumen_cuenta)

        assert panorama.filas == []
        assert panorama.motivo == "Pausa manual activa."

    def test_la_zona_previa_se_respeta(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        estado: Any,
        resumen_cuenta: Any,
        universo: list,
    ) -> None:
        """La histéresis llega hasta aquí, no se queda en el módulo puro.

        Sin esto, el panorama recalcularía la zona desde cero en cada pasada y
        un precio quieto en la frontera mandaría un mensaje cada 30 minutos.
        """
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 100, 118.0)]
        ib_falso.precios_por_simbolo = {"NVDA": 116.4}
        # Recorrido 110 -> 150. A 116.4 el avance es 0.16: cruzó el 15%, pero
        # no el 15% + 3% de histéresis.
        estado.guardar_niveles("NVDA", stop_loss=110.0, profit_target=150.0)

        sin_memoria = strategy.construir_panorama(resumen_cuenta)
        con_memoria = strategy.construir_panorama(
            resumen_cuenta, zonas_conocidas={"NVDA": Zona.JUNTO_AL_STOP}
        )

        assert next(f for f in sin_memoria.filas if f.simbolo == "NVDA").zona is Zona.CAMINO
        assert (
            next(f for f in con_memoria.filas if f.simbolo == "NVDA").zona
            is Zona.JUNTO_AL_STOP
        )


class TestElUniversoVigiladoNoEsElOperable:
    """El panorama vigila los 16 declarados; el bot opera los habilitados.

    Entro el 20/10/2026 para acelerar el libro sombra, que come de
    `panorama.filas` y cuyo ritmo lo limita el numero de simbolos vigilados: con
    8 son 1,7 cierres por semana y sus 30 operaciones llegan en febrero de 2027;
    con 16 son 3,5 y llegan en diciembre. El panorama es mecanico y gratis, asi
    que no cuesta ninguna llamada a Claude.

    Lo que NO cambia: el ciclo de entrada recorre `simbolos_habilitados()` por
    su cuenta, asi que el bot sigue operando 8. Habilitar 16 revertiria la
    decision medida del 05/10/2026 -el tope rechazaba el 60% de las senales por
    orden de llegada- y es una decision aparte.
    """

    @pytest.fixture
    def universo_mixto(
        self, config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> Dict[str, list]:
        """Tres declarados, dos operables: el caso que importa."""
        monkeypatch.setattr(
            type(config), "simbolos_declarados", lambda self: ["NVDA", "TTWO", "KO"]
        )
        monkeypatch.setattr(
            type(config), "simbolos_habilitados", lambda self: ["NVDA", "TTWO"]
        )
        return {"declarados": ["NVDA", "TTWO", "KO"], "operables": ["NVDA", "TTWO"]}

    def test_el_panorama_vigila_los_declarados(
        self,
        strategy: SwingTradingStrategy,
        resumen_cuenta: Any,
        universo_mixto: Dict[str, list],
    ) -> None:
        """LA PROPIEDAD QUE SE COMPRA: el libro sombra ve más símbolos.

        `panorama.filas` es de donde registra el libro sombra. Si aquí salieran
        solo los operables, la aceleración no existiría.
        """
        panorama = strategy.construir_panorama(resumen_cuenta)

        assert [f.simbolo for f in panorama.filas] == universo_mixto["declarados"]

    def test_el_panorama_marca_operable_en_cada_fila(
        self,
        strategy: SwingTradingStrategy,
        resumen_cuenta: Any,
        universo_mixto: Dict[str, list],
    ) -> None:
        """ATADURA del camino de producción.

        `FilaPanorama.operable` tiene defecto `True` para no reescribir las
        pruebas que construyen filas a mano. Ese defecto es permisivo, así que
        lo que lo hace seguro es que el camino real lo fije SIEMPRE — y eso lo
        garantiza esta prueba, no el defecto.
        """
        panorama = strategy.construir_panorama(resumen_cuenta)

        operables = {f.simbolo for f in panorama.filas if f.operable}
        assert operables == set(universo_mixto["operables"])

        no_operable = next(f for f in panorama.filas if f.simbolo == "KO")
        assert no_operable.operable is False

    def test_un_simbolo_vigilado_pero_no_operable_NO_es_candidato(
        self,
        strategy: SwingTradingStrategy,
        ib_falso: Any,
        resumen_cuenta: Any,
        universo_mixto: Dict[str, list],
    ) -> None:
        """EL FALLO QUE ESTO EVITA, y es el que toca al usuario.

        Sin la condición en `es_candidato`, los símbolos vigilados pero no
        operables aparecerían en el mensaje como *"comprables ahora"*:
        oportunidades que el bot nunca va a tomar, porque su ciclo de entrada no
        los recorre y jamás generará una recomendación para ellos.

        No es peligroso —no hay nada que `/execute` pudiera ejecutar— pero
        anunciar una compra que el sistema no hará es peor que no decir nada.
        """
        panorama = strategy.construir_panorama(resumen_cuenta)

        fila = next(f for f in panorama.filas if f.simbolo == "KO")
        # Se le fuerza todo lo que haria candidato a un operable.
        comparable = dataclasses.replace(
            fila, operable=True, califica=True, cantidad=10, bloqueo=None,
            hay_posicion=False, halted=False,
        )

        assert comparable.es_candidato, (
            "la prueba no vale si la fila no seria candidata estando operable"
        )
        assert not dataclasses.replace(comparable, operable=False).es_candidato
        assert "KO" not in {f.simbolo for f in panorama.candidatos}
