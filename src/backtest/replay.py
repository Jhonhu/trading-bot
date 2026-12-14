"""Simulador de repetición de señales sobre velas históricas.

Qué contesta y qué no
---------------------
Contesta: sobre histórico real, ¿cuántas veces habría disparado el filtro de
confluencia con cada umbral, y qué habría pasado con el precio después?

**No** contesta cuánto habría ganado el bot. En producción el filtro técnico
solo decide si vale la pena *preguntarle a Claude*; es Claude quien propone o
descarta la entrada y quien fija stop y target, con el contexto de noticias del
día. Reconstruir eso sobre tres años exigiría miles de llamadas y un archivo
de noticias que no existe. El simulador pone en su lugar una regla mecánica
—stop en un múltiplo del ATR, target por ratio riesgo/beneficio— recortada a
los mismos límites duros que aplica ``RiskManager.validar_niveles``.

Por eso sus números son un **suelo mecánico**, útil para comparar umbrales
entre sí, no una predicción del rendimiento del sistema con Claude dentro.

Decisiones que sesgan a la contra, a propósito
----------------------------------------------
* La entrada usa la apertura de la vela SIGUIENTE a la señal. Entrar al cierre
  de la vela que la generó sería mirar al futuro.
* Si una vela toca stop y target, se asume el stop. Sin datos intradía no se
  sabe el orden, y suponer el target inflaría justo las velas más volátiles.
* Una señal con la posición abierta se descarta, como hace
  ``prevent_position_stacking`` en producción.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import AbstractSet, FrozenSet, List, Mapping, Optional, Protocol, Tuple

import pandas as pd

from src.logger_config import get_logger

logger = get_logger(__name__)


class MotivoSalida(Enum):
    """Por qué se cerró una operación simulada."""

    STOP = "stop"
    TARGET = "target"
    PLAZO = "plazo"
    # Cerrada al cierre de la víspera de un reporte, con
    # `ParametrosReplay.sesiones_de_reaccion`.
    REPORTE = "reporte"


class Analizador(Protocol):
    """Lo único que el simulador necesita de un analizador técnico."""

    def indicadores_alcistas(self, marco: pd.DataFrame) -> Optional[int]:
        """Cuántos indicadores apuntan al alza en la última vela del marco."""
        ...


# Los tres tratamientos posibles de un llenado que nace FUERA de la banda del
# stop. Van en un solo parametro y no en dos booleanos a proposito: con dos
# booleanos existe la combinacion "descartar y recalcular", que no significa
# nada, y alguien tendria que acordarse de rechazarla en tiempo de ejecucion.
# Tres valores excluyentes no tienen ese estado imposible.
PERMITIR = "permitir"
DESCARTAR = "descartar"
RECALCULAR = "recalcular"
TRATAMIENTOS = (PERMITIR, DESCARTAR, RECALCULAR)


@dataclass(frozen=True)
class ParametrosReplay:
    """Reglas mecánicas de la simulación.

    Attributes:
        confluencia_minima: Indicadores alcistas exigidos para abrir.
        multiplo_atr_stop: Distancia del stop en múltiplos de ATR.
        ratio_riesgo_beneficio: Target como múltiplo del riesgo asumido.
        distancia_stop_minima_pct: Suelo del stop, como en el validador real.
        distancia_stop_maxima_pct: Techo del stop, como en el validador real.
        maximo_velas_en_posicion: Plazo máximo antes de cerrar al cierre.
        riesgo_por_operacion: Fracción del patrimonio arriesgada por operación.
        patrimonio_inicial: Capital de partida para dimensionar.
        dias_de_evaluacion: Días de la semana en que se evalúan entradas
            (0 = lunes). ``None`` evalúa todos, que es el escenario
            contrafactual: cuántas señales ofreció el mercado frente a cuántas
            pudo ver el bot con su cadencia real.
        fechas_permitidas: Fechas de mercado en que el régimen permite abrir, en
            formato ``YYYY-MM-DD``. ``None`` permite todas, que es el
            comportamiento sin filtro y el que reproduce los estudios ya
            publicados. El conjunto se calcula fuera, en
            :mod:`src.analysis.regimen`, para que la simulación no pueda
            consultar el índice: si pudiera, el filtro dejaría de ser exógeno a
            lo que filtra. Se compara contra la fecha de la vela de **señal**,
            no la de entrada, porque es la información disponible al decidir.
        enfriamiento_tras_stop: Sesiones que un símbolo queda bloqueado
            después de salir por STOP. ``0`` no bloquea nada, que es el
            comportamiento de los estudios ya publicados.

            Existe por una medición: en la racha de febrero de 2018, el
            filtro de régimen bloqueó el 63% de las sesiones y la racha se
            quedó igual en 63 operaciones, solo estirada cinco días. Un
            portón por fecha no quita entradas, las DESPLAZA: como no se
            apila, bloquear una señal no gasta la capacidad del símbolo y
            el sistema entra el primer día que el portón se abre. El
            enfriamiento ataca eso donde nace, y no depende de que ninguna
            señal de mercado acierte.

            Solo cuenta el STOP, no el target ni el plazo: salir por target
            es la hipótesis confirmándose, y bloquear después de acertar
            sería otra regla. Las 63 operaciones de la racha salieron todas
            por stop.
        periodo_atr: Ventana del ATR.
        comision_por_accion: Comisión de IB por acción, cobrada en las dos
            puntas.
        deslizamiento_pct: Cuánto peor se ejecuta de lo teórico. Se aplica a la
            entrada y a las salidas por stop, que se convierten en órdenes a
            mercado. NO se aplica al target, que es una orden límite: se cobra
            ese precio o mejor, y castigarlo inventaría un coste inexistente.
            El bot real opera con datos diferidos y su deriva medida a 15
            minutos es p90 = 0,6%, así que 0.006 es el escenario realista y no
            el pesimista.
        margen_entrada_pct: Cuánto por encima de la referencia se pone la orden
            límite de entrada, y por tanto el PEOR llenado posible. Es la misma
            clave que lee el ejecutor real
            (``entry_limit_slippage_delayed_pct``) y desde ella se dimensiona,
            no desde el precio pagado: así el presupuesto de riesgo es un
            **techo** y no una igualdad, igual que en producción desde el
            12/10/2026.
        tratamiento_fuera_de_banda: Qué hacer cuando el llenado queda a menos
            de ``distancia_stop_minima_pct`` del stop. Uno de
            :data:`TRATAMIENTOS`:

            * :data:`PERMITIR` — el defecto y lo que el bot hace hoy: la
              operación nace con menos sitio del que su propio validador exige.
            * :data:`DESCARTAR` — **la regla del hueco a la baja**. Medida el
              22/10/2026: ``INDISTINGUIBLE`` en los dos ratios, y la razón es el
              volumen —13 a 42 operaciones de 1.251 a 2.620 no mueven una medida
              agregada— no la calidad de lo descartado.
            * :data:`RECALCULAR` — los niveles se recalculan desde el precio
              PAGADO, **solo en estos casos**. Conserva *"los niveles no se
              tocan"* donde el llenado fue normal e interviene solo donde la
              banda aprobada quedó violada.

            La condición se DERIVA y no se elige: sale del suelo que ya está
            medido en ``config/risk_config.yaml``, así que ningún tratamiento
            introduce un parámetro nuevo que barrer.

                fuera de banda  <=>  (llenado - stop) / llenado < suelo

            Viene del caso NVDA 14/10/2026: llenó 5,32% bajo su límite y quedó a
            **0,21%** de su stop, siete veces bajo el suelo. Murió en una sesión.

            **Todo esto exige ``modelo_de_llenado``.** Sin él el llenado deriva
            de la misma referencia que el stop y el margen es algebraico —nunca
            baja de 1,5492%—, así que ningún tratamiento mordería y "cero casos"
            se leería como *"no hace falta"*. Lo demuestra
            ``tests/test_hueco_a_la_baja_no_es_medible_en_replay.py``.

            **RECALCULAR no es gratis y conviene saber qué rompe:** el stop
            ejecutado deja de ser el aprobado. El sistema declara que *"un stop
            fuera de los límites duros invalida la recomendación completa; nunca
            se ajusta en silencio"*, y esto lo ajusta. Aplicarlo a TODAS las
            entradas sería revertir la decisión del 12/10/2026 —y es lo que
            ``replay.py`` hacía hasta el 13/10, identificado como defecto—; aquí
            se limita al 1-1,6% que nace fuera de banda.
        modelo_de_llenado: Si es ``True``, la entrada se resuelve con
            :func:`resolver_llenado` contra la vela real en vez de suponer un
            llenado fijo. **NO es el defecto**, por la misma razón que
            ``--solo-produccion`` y ``--cadencia-real`` tampoco lo son: las
            cifras publicadas se midieron con el llenado determinista, y
            cambiarlo por omisión haría que una tabla nueva pareciera comparable
            con una vieja cuando mide **otra población de operaciones**.

            Con el modelo puesto cambian tres cosas y conviene tenerlas juntas:

            1. La referencia pasa a ser el **cierre de la vela de señal**, que es
               lo que produccion usa en el ciclo del lunes. Con la apertura de la
               vela de entrada como referencia el límite queda siempre por
               encima de ella y el llenado es seguro por construcción: no habría
               huecos al alza y el modelo no modelaría nada.
            2. **Una señal puede no producir operación.** Un hueco al alza deja
               el mínimo de la sesión por encima del límite y la orden TIF=DAY
               expira. Se cuenta en ``senales_no_llenadas``.
            3. ``deslizamiento_pct`` **deja de aplicarse a la entrada**, porque
               una límite se ejecuta a su precio o mejor. El coste del dato
               diferido deja de ser un recargo y pasa a ser que un tercio de las
               órdenes no exista — que es justo lo que este modelo existe para
               medir.
        deslizamiento_salida_pct: Deslizamiento de las salidas por stop, si es
            distinto del de entrada. ``None`` usa el mismo. Existe porque los
            dos costes tienen causas distintas: la deriva del dato diferido
            encarece dónde se COLOCA el límite de entrada, mientras que el stop
            es una orden GTC que ya vive en IB y cuyo deslizamiento es de hueco
            y liquidez. Cobrar el peaje del dato diferido también en el stop
            exageraría el coste de no tener datos en vivo, que es justo la
            decisión que este estudio tiene que informar.
        sesiones_de_reaccion: ``{simbolo: fechas}`` de las sesiones cuya
            apertura incorpora un reporte trimestral (ver
            :func:`src.backtest.reportes.sesion_de_reaccion`). Con él, una
            posición abierta se **cierra al cierre de la víspera** —la regla
            "no sostener a través de un reporte"—, y no se abre una entrada
            cuya propia sesión sea esa víspera: entraría y saldría el mismo
            día. ``None`` es el defecto y lo que hace el bot: sostener. Va al
            final y con defecto por la lección de ``Operacion.precio_limite``.
            Medido por ``scripts/medir_salida_antes_de_reporte.py``.
        reentrada_tras_reporte: Con ``False``, tras vender por reporte el
            símbolo sigue ocupado hasta la vela en que la operación habría
            salido SOSTENIENDO. Mismas entradas que sostener, solo cambia la
            salida: separa el coste de la salida del de las reentradas, que
            M-54 no separaba (+48% de operaciones). ``True`` es el defecto:
            vender libera el símbolo. Sin ``sesiones_de_reaccion`` no hace nada.
    """

    confluencia_minima: int = 3
    multiplo_atr_stop: float = 2.0
    ratio_riesgo_beneficio: float = 1.5
    distancia_stop_minima_pct: float = 0.015
    distancia_stop_maxima_pct: float = 0.08
    maximo_velas_en_posicion: int = 60
    riesgo_por_operacion: float = 0.02
    patrimonio_inicial: float = 1_000_000.0
    dias_de_evaluacion: Optional[frozenset] = None
    fechas_permitidas: Optional[frozenset] = None
    enfriamiento_tras_stop: int = 0
    periodo_atr: int = 14
    comision_por_accion: float = 0.0
    deslizamiento_pct: float = 0.0
    deslizamiento_salida_pct: Optional[float] = None
    margen_entrada_pct: float = 0.006
    modelo_de_llenado: bool = False
    tratamiento_fuera_de_banda: str = PERMITIR
    sesiones_de_reaccion: Optional[Mapping[str, FrozenSet[str]]] = None
    reentrada_tras_reporte: bool = True


@dataclass(frozen=True)
class Operacion:
    """Una operación simulada, ya cerrada.

    Attributes:
        simbolo: Ticker.
        fecha_entrada: Fecha de la vela de entrada.
        precio_entrada: Precio de entrada modelado. Con ``modelo_de_llenado``
            sale de :func:`resolver_llenado` contra la vela real; sin él, la
            referencia por el deslizamiento del escenario.
        stop: Nivel de stop mecánico.
        target: Nivel de target mecánico.
        fecha_salida: Fecha de la vela que cerró la operación.
        precio_salida: Precio al que se cerró.
        motivo_salida: Stop, target o plazo agotado.
        acciones: Tamaño dimensionado por riesgo.
        confluencia: Indicadores alcistas que dispararon la señal.
        comisiones: Comisión total de las dos puntas.
        pnl: Resultado en dólares, ya neto de comisiones.
        precio_limite: El límite desde el que se dimensionó, o sea el **peor
            llenado posible**. Se guarda porque sin él no se puede medir *"llenó
            en el límite exacto"* —el peor caso, medido en el 36% de los
            llenados del libro sombra— y reconstruirlo desde el ``stop`` solo
            sería correcto cuando el recorte de la banda muerde en su suelo: una
            reconstrucción válida solo a veces es peor que no tenerla.

            **Va al final y con defecto ``None`` por una razón aprendida a
            golpes el 22/10/2026:** se añadió en medio y sin defecto, y rompió
            **42 pruebas** que construyen operaciones a mano para medir rachas,
            soportabilidad y tolerancia. Ninguna de ellas tiene por qué conocer
            el límite. ``None`` significa *"no registrado"* y no finge un cero
            que alguien podría comparar por error.
    """

    simbolo: str
    fecha_entrada: str
    precio_entrada: float
    stop: float
    target: float
    fecha_salida: str
    precio_salida: float
    motivo_salida: MotivoSalida
    acciones: int
    confluencia: int
    comisiones: float
    pnl: float
    precio_limite: Optional[float] = None

    @property
    def ganadora(self) -> bool:
        """``True`` si dejó dinero."""
        return self.pnl > 0


@dataclass(frozen=True)
class SenalNoLlenada:
    """Una señal cuya orden límite expiró sin ejecutarse.

    **Existe para poder medir la hipótesis, no para contarla.** El conteo solo
    dice cuántas se perdieron; la pregunta abierta —*"¿las entradas que no se
    llenan eran las ganadoras?"*— necesita **resolverlas** y comparar su reparto
    de cierres contra el de la cohorte que sí llenó.

    Y resolverlas es más fácil de lo que parece: el reparto de cierres depende
    solo de ``stop``, ``target`` y las velas, **no del precio de entrada**. Por
    eso basta guardar los niveles. Es también la razón por la que el proyecto ya
    había decidido leer el REPARTO y no los dólares: con una entrada más alta la
    distancia al stop cambia y produccion habría dimensionado distinto.

    Attributes:
        fecha: Fecha de la vela en que la orden habría estado viva.
        indice_entrada: Índice de esa vela, para resolverla con
            :func:`resolver_salida`.
        referencia: Precio de referencia del que salieron los niveles.
        precio_limite: El límite que no se tocó.
        stop: Stop que la operación habría llevado.
        target: Target que la operación habría llevado.
        apertura: Apertura de la sesión, que es **el precio al que una orden a
            mercado habría entrado**. Es la alternativa real a una límite:
            suponer el límite inventaría un precio que no existió.
    """

    fecha: str
    indice_entrada: int
    referencia: float
    precio_limite: float
    stop: float
    target: float
    apertura: float

    @property
    def hueco_vs_limite(self) -> float:
        """Cuánto por encima del límite abrió la sesión, en fracción."""
        return (self.apertura - self.precio_limite) / self.precio_limite

    @property
    def hueco_vs_referencia(self) -> float:
        """Cuánto por encima de la REFERENCIA abrió, en fracción.

        **Los dos denominadores dan conclusiones opuestas y hay que mirar los
        dos.** El límite ya está 0,6% sobre la referencia, así que contra el
        límite un hueco se lee *"falló por milésimas"*; contra la referencia se
        ve que el precio se fue. Medido el 14/10/2026 con cuatro casos: contra
        el límite 0,03%-1,23%, contra la referencia tres de cuatro por encima
        del 1,4%.
        """
        return (self.apertura - self.referencia) / self.referencia


@dataclass
class ResultadoReplay:
    """Lo que produjo un recorrido completo.

    Attributes:
        simbolo: Ticker recorrido.
        operaciones: Operaciones cerradas, en orden.
        senales: Señales que llegaron a abrir posición.
        senales_omitidas_por_posicion_abierta: Descartadas por no apilar.
        senales_omitidas_por_cadencia: Descartadas por caer en un día en que el
            bot no evalúa entradas.
        senales_omitidas_por_enfriamiento: Descartadas porque el símbolo
            estaba enfriándose tras un stop. Se cuenta aparte de
            ``senales_omitidas_por_posicion_abierta`` porque son dos causas
            distintas con remedios distintos, y sumarlas esconderia cual de
            las dos esta actuando.
        senales_omitidas_por_regimen: Descartadas porque el régimen de mercado
            no permitía abrir ese día. Se cuenta después de la cadencia, así que
            es el número de entradas que el filtro impidió de verdad y no una
            mezcla con las que la cadencia ya descartaba.
        no_llenadas: Señales cuya orden límite expiró sin ejecutarse, por un
            hueco al alza que dejó el mínimo de la sesión por encima del límite.
            **Solo se llena con ``modelo_de_llenado``**; sin él el llenado es
            seguro por construcción y la lista queda vacía.

            Es un dato y no un fallo, y se devuelven ENTERAS en vez de contadas
            porque la hipótesis abierta más valiosa del proyecto —*"¿las
            entradas que no se llenan eran las ganadoras?"*— exige resolverlas,
            no contarlas. ``senales_no_llenadas`` sigue disponible como el
            número.
        descartadas_por_piso: Entradas fuera de banda descartadas con
            ``tratamiento_fuera_de_banda`` en :data:`DESCARTAR`.
        recalculadas_fuera_de_banda: Entradas fuera de banda cuyos niveles se
            recalcularon desde el precio pagado, con el tratamiento en
            :data:`RECALCULAR`. **Los dos contadores son excluyentes** y uno de
            ellos vale cero siempre: tenerlos separados es lo que permite leer
            qué tratamiento actuó sin inferirlo de la configuración.
        velas_evaluadas: Cuántas veces se consultó el analizador.
        senales_omitidas_por_reporte: Entradas no abiertas porque su propia
            sesión era la víspera de un reporte, con ``sesiones_de_reaccion``.
    """

    simbolo: str
    operaciones: List[Operacion] = field(default_factory=list)
    senales: int = 0
    senales_omitidas_por_posicion_abierta: int = 0
    senales_omitidas_por_cadencia: int = 0
    senales_omitidas_por_regimen: int = 0
    no_llenadas: List[SenalNoLlenada] = field(default_factory=list)
    descartadas_por_piso: int = 0
    recalculadas_fuera_de_banda: int = 0
    senales_omitidas_por_enfriamiento: int = 0
    velas_evaluadas: int = 0
    senales_omitidas_por_reporte: int = 0

    @property
    def senales_no_llenadas(self) -> int:
        """Cuántas señales expiraron sin llenarse.

        Es ``len(self.no_llenadas)`` y no un contador aparte: dos sitios que
        cuentan lo mismo acaban divergiendo, y aquí el que importa es la lista
        —el conteo no permite medir la hipótesis—.
        """
        return len(self.no_llenadas)

    @property
    def ganadoras(self) -> int:
        """Operaciones con resultado positivo."""
        return sum(1 for operacion in self.operaciones if operacion.ganadora)

    @property
    def perdedoras(self) -> int:
        """Operaciones con resultado negativo o nulo."""
        return len(self.operaciones) - self.ganadoras

    @property
    def tasa_acierto(self) -> Optional[float]:
        """Porcentaje de ganadoras, o ``None`` si no hubo operaciones.

        Devolver 0% sin operaciones haría pasar "no operé" por "perdí siempre".
        """
        if not self.operaciones:
            return None
        return self.ganadoras / len(self.operaciones) * 100

    @property
    def pnl_total(self) -> float:
        """Suma de resultados."""
        return sum(operacion.pnl for operacion in self.operaciones)

    @property
    def esperanza_por_operacion(self) -> Optional[float]:
        """Resultado medio por operación, o ``None`` si no hubo ninguna."""
        if not self.operaciones:
            return None
        return self.pnl_total / len(self.operaciones)

    @property
    def racha_perdedora_maxima(self) -> int:
        """Mayor número de pérdidas consecutivas.

        Es el dato que decide si una estrategia es *soportable*: una esperanza
        positiva con doce pérdidas seguidas no se aguanta en la práctica.
        """
        peor = 0
        actual = 0
        for operacion in self.operaciones:
            if operacion.ganadora:
                actual = 0
            else:
                actual += 1
                peor = max(peor, actual)
        return peor

    @property
    def caida_maxima(self) -> float:
        """Mayor retroceso acumulado de la curva de resultados, en dólares."""
        pico = 0.0
        acumulado = 0.0
        peor = 0.0
        for operacion in self.operaciones:
            acumulado += operacion.pnl
            pico = max(pico, acumulado)
            peor = min(peor, acumulado - pico)
        return peor


def calcular_niveles(
    precio_entrada: float, atr: float, params: ParametrosReplay
) -> Tuple[float, float]:
    """Calcula stop y target mecánicos para una entrada larga.

    El stop sale del ATR y se recorta a la banda que exige el validador real:
    por debajo del suelo se ejecutaría por ruido, por encima del techo rompería
    el tope de riesgo. El target se aplica sobre el riesgo YA recortado, no
    sobre el que pedía el ATR.

    Args:
        precio_entrada: Precio de entrada.
        atr: ATR de la vela de la señal.
        params: Reglas de la simulación.

    Returns:
        Tupla ``(stop, target)``.
    """
    distancia = params.multiplo_atr_stop * atr
    minima = precio_entrada * params.distancia_stop_minima_pct
    maxima = precio_entrada * params.distancia_stop_maxima_pct
    distancia = max(minima, min(distancia, maxima))

    stop = precio_entrada - distancia
    target = precio_entrada + distancia * params.ratio_riesgo_beneficio
    return stop, target


def resolver_llenado(
    vela: pd.Series, precio_limite: float
) -> Tuple[bool, Optional[float]]:
    """Decide si un límite de compra se habría llenado en una sesión.

    **VIVÍA EN `libro_sombra.py` y se movió aquí el 22/10/2026**, cuando
    `repetir_senales` pasó a poder modelar el llenado. `libro_sombra` ya importa
    `resolver_salida` de este módulo, así que definirla en los dos sitios habría
    dejado dos versiones de la regla que decide qué operaciones existen — el
    defecto recurrente del proyecto en su forma más caroica. `libro_sombra` la
    reexporta para no romper a quien la importe de allí.

    Una orden límite de compra se ejecuta al límite **o mejor**. Si la sesión
    abre por debajo del límite, el llenado ocurre en la apertura, que es un
    precio mejor; regalarlo sería tan sesgado como ignorar los huecos malos.

    Si el mínimo de la sesión nunca llega al límite, la orden TIF=DAY expira sin
    llenarse — y eso es un dato, no un fallo: medido, le pasa al 36,4% de las
    recomendaciones del lunes.

    Args:
        vela: Vela de la sesión, con ``open``, ``high``, ``low``, ``close``.
        precio_limite: Precio límite de la orden.

    Returns:
        Tupla ``(se_lleno, precio_de_llenado)``.
    """
    apertura = float(vela["open"])
    if apertura <= precio_limite:
        return True, apertura
    if float(vela["low"]) <= precio_limite:
        return True, precio_limite
    return False, None


def resolver_salida(
    barras: pd.DataFrame,
    indice_entrada: int,
    stop: float,
    target: float,
    maximo_velas: int,
    velas_de_reaccion: AbstractSet[int] = frozenset(),
) -> Optional[Tuple[int, float, MotivoSalida]]:
    """Busca qué cerró la operación, recorriendo las velas posteriores.

    Args:
        barras: Marco completo de velas.
        indice_entrada: Índice de la vela en que se entró.
        stop: Nivel de stop.
        target: Nivel de target.
        maximo_velas: Plazo máximo en velas.
        velas_de_reaccion: Índices de las velas cuya apertura incorpora un
            reporte. Si la siguiente vela es una de ellas, se cierra al cierre
            de esta. Vacío por omisión: sostener.

    Returns:
        Tupla ``(índice de salida, precio, motivo)``, o ``None`` si el histórico
        se acaba antes de que la operación se resuelva: una operación que sigue
        abierta no tiene resultado y contarla como cero sesgaría el total.
    """
    ultima = min(indice_entrada + maximo_velas, len(barras) - 1)

    for indice in range(indice_entrada + 1, ultima + 1):
        vela = barras.iloc[indice]
        apertura = float(vela["open"])

        # El stop se comprueba primero: si la vela toca ambos niveles, no hay
        # forma de saber el orden sin datos intradía y se asume el peor caso.
        if float(vela["low"]) <= stop:
            # Un stop de IB se convierte en orden a mercado al tocarse; no
            # garantiza precio. Si la vela ABRE bajo el nivel —un hueco por
            # earnings o por una noticia nocturna— la venta ocurre en la
            # apertura. Asumir el nivel exacto subestimaría las pérdidas justo
            # en los eventos que más duelen.
            return indice, min(stop, apertura), MotivoSalida.STOP
        if float(vela["high"]) >= target:
            # Simetría obligatoria: un hueco al alza ejecuta la orden límite
            # mejor que su precio. Cobrar los huecos malos y regalar los buenos
            # sería un sesgo, no prudencia.
            return indice, max(target, apertura), MotivoSalida.TARGET
        # Después del stop y del target: durante la víspera la posición sigue
        # protegida, y si la sesión ya los tocó, salió por ellos. Solo si
        # sobrevive a la víspera se vende a su cierre, antes del hueco.
        if indice + 1 in velas_de_reaccion:
            return indice, float(vela["close"]), MotivoSalida.REPORTE

    if ultima <= indice_entrada:
        return None

    if ultima < indice_entrada + maximo_velas:
        # El histórico se agotó antes del plazo: la operación seguiría abierta.
        return None

    return ultima, float(barras.iloc[ultima]["close"]), MotivoSalida.PLAZO


def repetir_senales(
    simbolo: str,
    barras: pd.DataFrame,
    analizador: Analizador,
    params: ParametrosReplay,
    desde_indice: int = 0,
    hasta_indice: Optional[int] = None,
) -> ResultadoReplay:
    """Recorre el histórico vela a vela aplicando el filtro de confluencia.

    En cada vela se le pasa al analizador únicamente el marco hasta esa vela
    incluida, de modo que no puede ver el futuro. Si la confluencia alcanza el
    umbral, se abre una operación en la apertura de la vela siguiente.

    Args:
        simbolo: Ticker.
        barras: Velas con ``date, open, high, low, close, volume``.
        analizador: Fuente de la confluencia.
        params: Reglas de la simulación.
        desde_indice: Primera vela en la que se permite ABRIR. Las anteriores se
            recorren igual, porque el ATR necesita calentamiento y arrancar con
            un ATR a medias daría un stop falso.
        hasta_indice: Última vela (exclusiva) en la que se permite abrir. Las
            posteriores siguen disponibles para RESOLVER una operación ya
            abierta: una posición no se cierra porque termine una ventana de
            validación, y truncarla ahí inventaría una salida que no ocurrió.

    Returns:
        El resultado del recorrido.
    """
    from src.analysis.technical import calcular_atr

    resultado = ResultadoReplay(simbolo=simbolo)
    atr_serie = calcular_atr(barras, params.periodo_atr)
    fechas = pd.to_datetime(barras["date"])
    indice_libre_desde = -1
    indice_enfriado_hasta = -1

    velas_de_reaccion: FrozenSet[int] = frozenset()
    if params.sesiones_de_reaccion is not None:
        sesiones = params.sesiones_de_reaccion.get(simbolo, frozenset())
        velas_de_reaccion = frozenset(
            i for i, f in enumerate(fechas.dt.strftime("%Y-%m-%d")) if f in sesiones
        )

    limite = len(barras) - 1 if hasta_indice is None else min(hasta_indice, len(barras) - 1)

    for indice in range(desde_indice, limite):
        alcistas = analizador.indicadores_alcistas(barras.iloc[: indice + 1])
        resultado.velas_evaluadas += 1

        if alcistas is None or alcistas < params.confluencia_minima:
            continue

        if params.dias_de_evaluacion is not None:
            if fechas.iloc[indice].weekday() not in params.dias_de_evaluacion:
                resultado.senales_omitidas_por_cadencia += 1
                continue

        # El régimen se consulta con la fecha de la vela de SEÑAL. Usar la de
        # entrada daría al filtro un día de información que el bot no tiene
        # cuando decide, y el estudio mediría una regla que no se puede operar.
        if params.fechas_permitidas is not None:
            fecha_senal = str(fechas.iloc[indice].date())
            if fecha_senal not in params.fechas_permitidas:
                resultado.senales_omitidas_por_regimen += 1
                continue

        if indice < indice_libre_desde:
            resultado.senales_omitidas_por_posicion_abierta += 1
            continue

        if indice < indice_enfriado_hasta:
            resultado.senales_omitidas_por_enfriamiento += 1
            continue

        atr = atr_serie.iloc[indice]
        if pd.isna(atr) or atr <= 0:
            continue

        indice_entrada = indice + 1

        # La sesión de entrada es la víspera de un reporte: la regla obligaría
        # a vender a su cierre, entrar y salir el mismo día. No se abre.
        if indice_entrada + 1 in velas_de_reaccion:
            resultado.senales_omitidas_por_reporte += 1
            continue

        # --- Referencia, niveles y tamaño, en el orden de producción --------
        #
        # Hasta el 13/10/2026 esto calculaba los niveles sobre el precio
        # REALMENTE pagado y dimensionaba con esa misma distancia, así que el
        # riesgo por operación era EXACTAMENTE el presupuesto, siempre.
        # Producción no hace eso desde el 12/10/2026: fija el stop desde la
        # referencia, entra con una orden límite que puede llenar más arriba, y
        # dimensiona desde el PEOR llenado posible. El presupuesto es un techo.
        #
        # Mientras el estudio dimensionara con la distancia pagada, todas sus
        # cifras en dólares salían de posiciones MAYORES que las que el bot
        # toma —entre un 10% y un 28% en el escenario diferido—, y eso es el
        # defecto recurrente del proyecto: algo que mide separándose de algo que
        # gobierna.
        #
        # La referencia es la apertura de la vela siguiente, no el cierre de la
        # vela de la señal. Why: con el cierre de la señal como referencia, un
        # hueco al alza pondría el llenado por encima del límite y en producción
        # la orden NO llenaría — modelar eso cambia la POBLACIÓN de operaciones,
        # no solo su tamaño, y es un cambio distinto del que se pedía aquí.
        if params.modelo_de_llenado:
            # El cierre de la vela de SEÑAL, que es la referencia del ciclo del
            # lunes en produccion. Con la apertura de la vela de entrada el
            # limite quedaria siempre por encima de ella y el llenado seria
            # seguro: no habria huecos al alza y el modelo no modelaria nada.
            referencia = float(barras.iloc[indice]["close"])
        else:
            referencia = float(barras.iloc[indice_entrada]["open"])
        stop, target = calcular_niveles(referencia, float(atr), params)

        # El peor llenado posible es el propio precio límite. Dimensionar desde
        # aquí convierte el presupuesto en un techo: si llena mejor, el riesgo
        # queda por debajo.
        entrada_peor_caso = referencia * (1 + params.margen_entrada_pct)
        riesgo_por_accion = entrada_peor_caso - stop
        if riesgo_por_accion <= 0:  # pragma: no cover - defensivo
            continue
        capital_en_riesgo = params.patrimonio_inicial * params.riesgo_por_operacion
        acciones = int(capital_en_riesgo / riesgo_por_accion)
        if acciones <= 0:  # pragma: no cover - defensivo
            continue

        # El llenado modelado. NO se topa a `entrada_peor_caso`, y la primera
        # versión de este cambio sí lo topaba — un error que se vio al mutar:
        # con el tope, "el riesgo no supera el presupuesto" se cumplía por
        # construcción y la prueba pasaba incluso sin el margen. Tautológica.
        #
        # Y topar habría roto un estudio existente en silencio:
        # `medir_sensibilidad_deslizamiento.py` busca por bisección el
        # deslizamiento de equilibrio, que está POR ENCIMA de 0,006. Con el tope,
        # ningún escenario por encima del margen tendría efecto y la bisección no
        # cruzaría cero nunca.
        #
        # PRECONDICIÓN, por tanto: el techo del presupuesto solo se sostiene
        # mientras `deslizamiento_pct <= margen_entrada_pct`. Es cierto en los
        # dos escenarios publicados (diferido 0,006 = el margen; limpio 0,0005,
        # muy por debajo). Por encima, el llenado supera al límite, y en
        # producción esa orden simplemente NO habría llenado: esas filas miden
        # una población de operaciones que el bot no habría tenido. No es un
        # defecto que introduzca este cambio —replay nunca ha modelado el
        # no-llenado— pero ahora está dicho.
        if params.modelo_de_llenado:
            # `entrada_peor_caso` ES el precio limite: el mismo numero que
            # dimensiona es el que se manda a IB. Por eso el techo del
            # presupuesto deja de necesitar precondicion con el modelo puesto —
            # `resolver_llenado` nunca devuelve peor que el limite, asi que el
            # riesgo nunca puede superar el presupuesto.
            se_lleno, llenado = resolver_llenado(
                barras.iloc[indice_entrada], entrada_peor_caso
            )
            if not se_lleno:
                resultado.no_llenadas.append(
                    SenalNoLlenada(
                        fecha=str(barras.iloc[indice_entrada]["date"]),
                        indice_entrada=indice_entrada,
                        referencia=referencia,
                        precio_limite=entrada_peor_caso,
                        stop=stop,
                        target=target,
                        apertura=float(barras.iloc[indice_entrada]["open"]),
                    )
                )
                continue
            precio_entrada = float(llenado)

            # EL HUECO A LA BAJA. Un llenado mas bajo parece mejor precio, pero
            # el stop esta ABAJO y NO se mueve —se fijo desde la referencia— asi
            # que llenar mas abajo ACERCA al stop y la posicion nace sin sitio.
            # Es el espejo del techo de riesgo.
            if params.tratamiento_fuera_de_banda != PERMITIR:
                margen = (precio_entrada - stop) / precio_entrada
                if margen < params.distancia_stop_minima_pct:
                    if params.tratamiento_fuera_de_banda == DESCARTAR:
                        resultado.descartadas_por_piso += 1
                        continue
                    # RECALCULAR: los niveles salen del precio PAGADO, solo aqui.
                    # El target se recalcula tambien: mover el stop y dejar el
                    # target donde estaba cambiaria el ratio en silencio, que es
                    # justo lo que `calcular_niveles` existe para no hacer.
                    stop, target = calcular_niveles(
                        precio_entrada, float(atr), params
                    )
                    resultado.recalculadas_fuera_de_banda += 1
        else:
            precio_entrada = referencia * (1 + params.deslizamiento_pct)

        salida = resolver_salida(
            barras,
            indice_entrada,
            stop,
            target,
            params.maximo_velas_en_posicion,
            velas_de_reaccion,
        )
        if salida is None:
            continue

        indice_salida, precio_salida, motivo = salida
        if motivo is not MotivoSalida.TARGET:
            desliz_salida = (
                params.deslizamiento_pct
                if params.deslizamiento_salida_pct is None
                else params.deslizamiento_salida_pct
            )
            precio_salida *= 1 - desliz_salida
        comisiones = acciones * params.comision_por_accion * 2
        resultado.senales += 1
        resultado.operaciones.append(
            Operacion(
                simbolo=simbolo,
                fecha_entrada=str(barras.iloc[indice_entrada]["date"]),
                precio_entrada=precio_entrada,
                precio_limite=entrada_peor_caso,
                stop=stop,
                target=target,
                fecha_salida=str(barras.iloc[indice_salida]["date"]),
                precio_salida=precio_salida,
                motivo_salida=motivo,
                acciones=acciones,
                confluencia=alcistas,
                comisiones=comisiones,
                pnl=(precio_salida - precio_entrada) * acciones - comisiones,
            )
        )
        indice_libre_desde = indice_salida + 1
        # Sin reentrada (M-54): el símbolo sigue ocupado como si se hubiera
        # sostenido. La salida sostenida se resuelve sin las velas de reacción;
        # si sosteniendo seguiría abierta al final, queda ocupado hasta el final.
        if motivo is MotivoSalida.REPORTE and not params.reentrada_tras_reporte:
            sostenida = resolver_salida(
                barras, indice_entrada, stop, target, params.maximo_velas_en_posicion
            )
            indice_libre_desde = len(barras) if sostenida is None else sostenida[0] + 1
        # El enfriamiento se cuenta desde la vela de SALIDA, no desde la de
        # entrada: lo que se quiere evitar es reentrar recien golpeado.
        if motivo is MotivoSalida.STOP and params.enfriamiento_tras_stop > 0:
            indice_enfriado_hasta = (
                indice_salida + 1 + params.enfriamiento_tras_stop
            )

    return resultado
