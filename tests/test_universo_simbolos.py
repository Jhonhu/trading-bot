"""Invariantes del universo de símbolos.

El universo pasó de 2 a 16 el 28/09/2026. Las razones de cada decisión están
medidas, y estos tests existen para que no se pierdan cuando alguien edite el
YAML dentro de seis meses:

* **Máximo 2 por sector.** No es estético. ``high_correlation_threshold`` está en
  0.70: con siete tecnológicas el reductor por correlación se dispararía casi
  siempre y las 8 ranuras del tope de posiciones simultáneas nunca se llenarían
  de verdad. Tendrías 16 símbolos comportándose como 4.
* **Parámetros de indicadores idénticos.** El estudio walk-forward sobre 24
  símbolos y 10 años usó exactamente los mismos para todos, con resultados
  consistentes. Ajustarlos por símbolo sin evidencia sería sobreajuste, y la
  plantilla compartida del YAML lo hace difícil por accidente.
* **Todos ejecutables por el bot.** TTWO dejó ``manual_suggestion_only`` porque
  en ese modo el bot analizaba y recomendaba sin poder ejecutar: sus dos
  recomendaciones de agosto caducaron sin que nadie pudiera actuar desde el bot.
"""

from __future__ import annotations

import collections
from typing import Any, Dict

import pytest

# Los 16 que están DECLARADOS en symbols_config.yaml. Los retirados se dejan
# declarados y solo deshabilitados, para que `symbol_config` siga resolviéndolos
# y el libro sombra pueda terminar lo que tenga abierto.
UNIVERSO_DECLARADO = {
    "NVDA", "AMD", "MSFT", "GOOGL", "KO", "NKE", "JNJ", "UNH",
    "JPM", "BAC", "XOM", "CVX", "CAT", "BA", "TTWO", "DIS",
}

# Los 8 HABILITADOS desde el 05/10/2026: uno por sector.
#
# Con 16 símbolos y tope de 8 posiciones, quién entraba lo decidía el orden de
# llegada — varianza no medida en el centro del sistema, y el backtest nunca se
# enfrentó a ella porque corrió cada símbolo por separado y sin tope. Medido:
# el tope rechazaba el 60% de las señales.
#
# Bajar a uno por sector resuelve el reparto sin añadir ningún parámetro nuevo,
# y ataca de paso la correlación que el 03/10 medimos como causa del 100% de
# las rachas catastróficas: la racha máxima por símbolo es 15 y la de cartera
# 64. Los 8 elegidos no tienen ni un par por encima del umbral de 0,70, así que
# el reductor por correlación no se dispara nunca.
#
# Ninguno se eligió por rendimiento pasado, que habría sido sobreajuste:
#   NVDA, MSFT  posición real abierta
#   CAT, XOM    señal sombra viva
#   UNH, DIS    liquidez muy superior a JNJ y TTWO en su sector
#   KO          correlación -0,04 contra el resto, frente a 0,17 de NKE
#   JPM         empate con BAC; gana por comisión, 6x menos a igual riesgo
UNIVERSO_HABILITADO = {
    "NVDA", "MSFT", "KO", "UNH", "JPM", "XOM", "CAT", "DIS",
}
MAXIMO_POR_SECTOR = 2
CAMPOS_OBLIGATORIOS = (
    "enabled", "nombre", "exchange", "primary_exchange", "currency",
    "sec_type", "execution_mode", "sector", "indicadores",
    "confluencia_minima_indicadores", "historial", "filtro_local",
)


def _simbolos(config: Any) -> Dict[str, Dict[str, Any]]:
    """Devuelve el bloque de símbolos declarados."""
    return config.symbols_detail.get("symbols", {})


class TestUniverso:
    """Qué símbolos hay y que estén completos."""

    def test_los_dieciseis_siguen_declarados(self, config: Any) -> None:
        """Los retirados se deshabilitan, NO se borran.

        Borrarlos haría que `symbol_config` lanzara, y el libro sombra lo llama
        para avanzar operaciones vivas: una huérfana pararía la medición entera.
        """
        assert set(_simbolos(config)) == UNIVERSO_DECLARADO

    def test_hay_ocho_habilitados_uno_por_sector(self, config: Any) -> None:
        """La lista viene del estudio de 24 símbolos: cada uno tiene evidencia."""
        habilitados = set(config.simbolos_habilitados())

        assert habilitados == UNIVERSO_HABILITADO

        sectores = [config.symbol_config(s)["sector"] for s in habilitados]
        assert len(set(sectores)) == len(sectores), (
            f"Dos símbolos habilitados comparten sector: {sectores}. El reparto de "
            f"ranuras vuelve a depender del orden de llegada."
        )

    def test_cada_simbolo_declara_todos_los_campos(self, config: Any) -> None:
        """Un campo ausente se descubriría a las 08:20 de un lunes, no aquí."""
        for simbolo, detalle in _simbolos(config).items():
            faltantes = [campo for campo in CAMPOS_OBLIGATORIOS if campo not in detalle]
            assert not faltantes, f"{simbolo} no declara {faltantes}"

    def test_todos_se_ejecutan_por_el_bot(self, config: Any) -> None:
        """Incluido TTWO, que dejó el modo de solo sugerencia.

        En ese modo el bot analizaba y recomendaba sin poder ejecutar. Sus dos
        recomendaciones de agosto (247,77 y 246,95) caducaron sin que nadie
        pudiera actuar desde el bot.
        """
        for simbolo in config.simbolos_habilitados():
            assert config.puede_ejecutar_via_ib(simbolo), (
                f"{simbolo} genera recomendaciones que el bot no puede ejecutar"
            )


class TestDiversificacion:
    """El límite por sector es lo que hace útil el tope de posiciones."""

    def test_como_maximo_dos_simbolos_por_sector(self, config: Any) -> None:
        """Con correlación alta, muchas ranuras del tope quedan inservibles.

        `high_correlation_threshold` es 0.70. Si el universo se concentra en un
        sector, el reductor por correlación recorta tamaño constantemente y las
        8 posiciones simultáneas del tope no se llenan nunca de verdad.
        """
        por_sector = collections.Counter(
            detalle["sector"] for detalle in _simbolos(config).values()
        )
        excedidos = {s: n for s, n in por_sector.items() if n > MAXIMO_POR_SECTOR}

        assert not excedidos, f"Sectores con más de {MAXIMO_POR_SECTOR}: {excedidos}"

    def test_hay_al_menos_ocho_sectores(self, config: Any) -> None:
        """Con el tope en 8, hacen falta al menos 8 sectores para poder llenarlo.

        Si hubiera menos, el tope sería inalcanzable por correlación y no por
        falta de señales, que es un límite distinto y peor de diagnosticar.
        """
        sectores = {detalle["sector"] for detalle in _simbolos(config).values()}

        assert len(sectores) >= 8, f"Solo {len(sectores)} sectores: {sorted(sectores)}"

    def test_el_universo_cubre_el_tope_de_posiciones(self, config: Any) -> None:
        """Los HABILITADOS contra las ranuras, que es la cuenta que decide.

        Hasta el 13/10/2026 esta prueba medía ``_simbolos(config)`` —los 16
        DECLARADOS— y afirmaba 16 >= 8, así que **no podía detectar la situación
        que su propio docstring describe**: desde el 05/10/2026 hay 8
        habilitados, y los 8 deshabilitados no pueden ocupar ninguna ranura. El
        defecto recurrente del proyecto en pequeño: una prueba que describe una
        cosa y mide otra.

        Se exige IGUALDAD, y los dos lados importan:

        * **Más habilitados que ranuras** devuelve el reparto al orden de
          llegada, que es justo lo que resolvió bajar el universo a 8.
        * **Menos habilitados que ranuras** deja capacidad sin usar y el tope
          deja de poder morder: decorativo, como decía el docstring viejo.
        """
        habilitados = set(config.simbolos_habilitados())
        tope = int(config.risk["capital"]["max_concurrent_positions"])

        assert len(habilitados) == tope, (
            f"{len(habilitados)} habilitados contra {tope} ranuras. Más devuelve "
            f"el reparto al orden de llegada; menos deja el tope decorativo."
        )

    def test_una_posicion_manual_puede_pasar_del_tope(self, config: Any) -> None:
        """EL CASO QUE SÍ MUERDE, y hoy existe de verdad.

        Con 8 habilitados y 8 ranuras el tope no puede morder por el lado de IB:
        no hay novena posición posible. Pero
        ``verificar_posiciones_simultaneas`` cuenta
        ``set(posiciones_ib) | set(posiciones_manuales)``, y una posición
        declarada a mano cuenta **aunque su símbolo esté deshabilitado**. TTWO en
        broker secundario está en ese caso: ocho de IB más TTWO son nueve contra un tope de
        ocho, y ahí el rechazo lo decide otra vez el orden de llegada.

        Esta prueba fija la aritmética para que nadie concluya "con 8 y 8 el tope
        es inalcanzable" al leer la de arriba. No es una hipótesis: TTWO está
        declarada a mano hoy, y por eso cuenta.
        """
        habilitados = set(config.simbolos_habilitados())
        declarados = set(_simbolos(config))
        tope = int(config.risk["capital"]["max_concurrent_positions"])

        # Los deshabilitados siguen declarados a propósito -el libro sombra los
        # resuelve- y cualquiera de ellos puede estar abierto a mano.
        fuera_del_universo = declarados - habilitados

        assert fuera_del_universo, (
            "sin símbolos deshabilitados nadie podría tener una posición manual "
            "en un símbolo declarado, y esta prueba no mediría nada"
        )
        assert len(habilitados) + 1 > tope, (
            "una sola posición manual tiene que poder pasar del tope; si no, "
            "el reparto nunca se ejercita y la regla no está probada"
        )


class TestParametrosCompartidos:
    """Los indicadores son los mismos para todos, y eso es deliberado."""

    def test_los_indicadores_son_identicos_entre_simbolos(self, config: Any) -> None:
        """Ajustarlos por símbolo sin evidencia sería sobreajuste.

        El estudio walk-forward sobre 24 símbolos y 10 años usó exactamente estos
        parámetros para todos. Si algún día hay evidencia para diferenciarlos,
        este test es el lugar donde consta que hoy no la hay.
        """
        indicadores = {
            simbolo: detalle["indicadores"] for simbolo, detalle in _simbolos(config).items()
        }
        referencia = indicadores["NVDA"]
        distintos = {s: v for s, v in indicadores.items() if v != referencia}

        assert not distintos, f"Parámetros distintos en {sorted(distintos)}"

    def test_la_confluencia_minima_es_tres_en_todos(self, config: Any) -> None:
        """3/5 le ganó a 4/5 en las 28 elecciones de pliegue del walk-forward."""
        for simbolo, detalle in _simbolos(config).items():
            assert detalle["confluencia_minima_indicadores"] == 3, simbolo

    def test_el_historico_alcanza_para_los_indicadores(self, config: Any) -> None:
        """El analizador exige 55 velas; "6 M" son ~126 días de bolsa.

        Con una ventana más corta el análisis devolvería None en silencio y el
        símbolo no generaría señales nunca, sin error visible.
        """
        for simbolo, detalle in _simbolos(config).items():
            duracion = detalle["historial"]["duracion"]
            assert duracion.endswith(("M", "Y")), f"{simbolo}: {duracion}"
            meses = int(duracion.split()[0]) * (12 if duracion.endswith("Y") else 1)
            assert meses >= 6, f"{simbolo} pide {duracion}, insuficiente para 55 velas"


class TestCosteDelUniverso:
    """Ampliar tiene un precio en llamadas a la API y en tiempo de ciclo."""

    def test_el_gasto_proyectado_cabe_en_el_presupuesto(self, config: Any) -> None:
        """Una llamada por símbolo y ciclo, dos ciclos por semana.

        Medido: ~$0,021 por llamada sin caché, ~$0,015 con él. 16 símbolos son
        ~138 llamadas al mes. Si el universo creciera hasta no caber en el
        presupuesto, el síntoma en producción sería "no veo recomendaciones" sin
        ningún error en el log, porque el freno de presupuesto corta las llamadas.
        """
        simbolos = len(_simbolos(config))
        presupuesto = float(config.claude_api["max_monthly_spend_usd"])
        proyectado = simbolos * 2 * 4.35 * 0.021

        assert proyectado < presupuesto * 0.5, (
            f"{simbolos} símbolos proyectan ${proyectado:.2f}/mes sobre un "
            f"presupuesto de ${presupuesto:.2f}"
        )

    def test_el_ciclo_cabe_antes_de_la_apertura(self, config: Any) -> None:
        """El ciclo llama a Claude una vez por símbolo, secuencialmente.

        Con `request_timeout_seconds` por llamada, el peor caso es
        símbolos x timeout. El ciclo del lunes arranca a las 08:20 NY y el
        mercado abre a las 09:30: hay 70 minutos.
        """
        simbolos = len(_simbolos(config))
        timeout = float(config.claude_api["request_timeout_seconds"])
        peor_caso_minutos = simbolos * timeout / 60

        assert peor_caso_minutos < 70, (
            f"{simbolos} símbolos x {timeout}s dan {peor_caso_minutos:.0f} min, "
            f"y solo hay 70 entre las 08:20 y la apertura"
        )


# ===========================================================================
# Vigencia de la recomendación, por ciclo
# ===========================================================================
class TestVigenciaPorCiclo:
    """Cada ciclo necesita su propia ventana, y está medido por qué.

    El ciclo del lunes nace a las 08:20 NY —06:20 en la zona del usuario— y con 2 horas
    caduca a las 08:20 locales: la ventana entera cae de madrugada. Medido sobre
    16 símbolos y 2 años de velas horarias, alargarla a 4 horas cuesta 1,1 puntos
    porcentuales de no-llenado (36,4% -> 37,5%), porque el hueco de apertura ya
    cae dentro de las 2 primeras horas y de ahí en adelante solo se añade deriva
    intradía.

    El ciclo del viernes es el caso contrario y por eso NO se toca: nace a las
    15:00 con el mercado cerrando a las 16:00, así que una ventana más larga no
    compra tiempo de aprobación —el mercado ya está cerrado— y sí empeora el
    no-llenado de 6,8% a 26,1%, porque la orden acabaría ejecutándose contra la
    apertura del lunes.
    """

    def test_el_ciclo_del_lunes_tiene_cuatro_horas(self, config: Any) -> None:
        """Es el único que nace de madrugada para el usuario."""
        assert config.horas_validez_recomendacion("lunes_premarket") == 4.0

    def test_el_ciclo_del_viernes_conserva_dos_horas(self, config: Any) -> None:
        """Alargarlo cuadruplicaría el no-llenado sin ganar tiempo real."""
        assert config.horas_validez_recomendacion("viernes_preanalisis") == 2.0

    def test_un_ciclo_sin_override_usa_el_valor_general(self, config: Any) -> None:
        """`/reanalizar` nace cuando el usuario lo pide, así que no necesita más."""
        general = float(config.risk["recommendations"]["recommendation_validity_hours"])

        assert config.horas_validez_recomendacion("reanalisis") == general

    def test_un_ciclo_desconocido_no_revienta(self, config: Any) -> None:
        """Un ciclo nuevo debe heredar el valor general, no fallar.

        Si lanzara, añadir un ciclo rompería el arranque en vez de estrenar con
        la vigencia por omisión.
        """
        general = float(config.risk["recommendations"]["recommendation_validity_hours"])

        assert config.horas_validez_recomendacion("ciclo_que_no_existe") == general

    def test_ninguna_vigencia_sobrevive_al_cierre_del_mercado(self, config: Any) -> None:
        """Una recomendación viva con el mercado cerrado no se puede ejecutar.

        El ciclo del lunes arranca a las 08:20 y el mercado cierra a las 16:00:
        caben 7h40. El del viernes arranca a las 15:00 y solo caben 60 minutos,
        así que sus 2 horas actuales YA sobreviven al cierre — está anotado en el
        roadmap y no se corrige aquí, pero este test impide que alguien lo
        empeore subiéndolo más.
        """
        horas_viernes = config.horas_validez_recomendacion("viernes_preanalisis")

        assert horas_viernes <= 2.0, (
            "El ciclo del viernes ya caduca con el mercado cerrado; subirlo "
            "aumentaría las órdenes que se ejecutan contra la apertura del lunes"
        )
