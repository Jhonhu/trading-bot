"""Panorama mecánico: la foto gratuita del universo, sin llamar a Claude.

Este módulo existe para separar dos capas que hasta ahora estaban fundidas en
``SwingStrategy``: el filtro mecánico —confluencia, ATR, niveles,
dimensionamiento— no cuesta nada y puede correr cada 30 minutos, mientras que
el juicio de Claude cuesta tokens y solo tiene sentido pedirlo cuando algo
cambia de verdad.

Los niveles se calculan con la MISMA regla que se validó fuera de muestra
(``2 × ATR(14)`` recortado a la banda del validador de riesgo, y el target por
ratio sobre el riesgo ya recortado). Volver a derivarlos aquí con otros números
haría que el panorama enseñara una operación distinta de la que el estudio
midió, que es exactamente la clase de deriva silenciosa que ya nos ha mordido
antes en el prompt y en las pruebas.

Aquí solo vive la aritmética pura, sin IB, sin Telegram y sin estado. La
orquestación —pedir precios, mirar posiciones, dimensionar— la hace
``SwingStrategy.construir_panorama``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Margen, en fracción del recorrido stop→target, que se considera "junto a" un
# nivel. 15% es deliberadamente ancho: la alerta debe llegar con tiempo de
# reaccionar, no cuando el precio ya tocó el nivel y la orden GTC ya se ejecutó.
MARGEN_ZONA_POR_DEFECTO = 0.15

# Cuánto hay que rebasar una frontera para salir de la zona en la que ya se
# estaba. Sin esto, un precio oscilando justo sobre el 15% generaría un mensaje
# cada 30 minutos por un movimiento de centavos: el ruido que hace que el
# usuario deje de leer los avisos, que es el modo en que este sistema falla.
HISTERESIS_ZONA_POR_DEFECTO = 0.03


class Zona(str, Enum):
    """Dónde está el precio dentro del recorrido de ``stop`` a ``target``."""

    BAJO_EL_STOP = "bajo_el_stop"
    JUNTO_AL_STOP = "junto_al_stop"
    CAMINO = "camino"
    JUNTO_AL_TARGET = "junto_al_target"
    SOBRE_EL_TARGET = "sobre_el_target"


def calcular_niveles_mecanicos(
    precio_entrada: float,
    atr: float,
    multiplo_atr: float,
    distancia_minima_pct: float,
    distancia_maxima_pct: float,
    ratio_riesgo_beneficio: float,
) -> Tuple[float, float]:
    """Calcula stop y target mecánicos para una entrada larga.

    Réplica exacta de ``src.backtest.replay.calcular_niveles``. Está duplicada a
    propósito y no importada: ``replay`` es código de simulación, depende de
    pandas y de su propio dataclass de parámetros, mientras que esto corre en
    producción cada 30 minutos. La equivalencia no se deja a la buena fe —
    ``tests/test_panorama.py`` compara las dos implementaciones sobre los mismos
    números, así que si una cambia sin la otra, la prueba se pone roja.

    El stop sale del ATR y se recorta a la banda que exige el validador de
    riesgo: por debajo del suelo se ejecutaría por el ruido normal del mercado,
    por encima del techo rompería el tope de riesgo por operación. El target se
    aplica sobre el riesgo YA recortado, nunca sobre el que pedía el ATR.

    Args:
        precio_entrada: Precio de referencia de la entrada.
        atr: Average True Range de la última vela.
        multiplo_atr: Cuántos ATR de distancia se pone el stop.
        distancia_minima_pct: Suelo del stop, en fracción del precio.
        distancia_maxima_pct: Techo del stop, en fracción del precio.
        ratio_riesgo_beneficio: Cuántas veces el riesgo se pide de beneficio.

    Returns:
        Tupla ``(stop, target)``.

    Raises:
        ValueError: Si el precio de entrada no es positivo.
    """
    if precio_entrada <= 0:
        raise ValueError("El precio de entrada debe ser positivo.")

    distancia = multiplo_atr * atr
    minima = precio_entrada * distancia_minima_pct
    maxima = precio_entrada * distancia_maxima_pct
    distancia = max(minima, min(distancia, maxima))

    stop = precio_entrada - distancia
    target = precio_entrada + distancia * ratio_riesgo_beneficio
    return stop, target


def avance(precio: float, stop: float, target: float) -> Optional[float]:
    """Qué fracción del recorrido ``stop → target`` lleva andada el precio.

    Args:
        precio: Precio actual.
        stop: Nivel de stop.
        target: Nivel de profit target.

    Returns:
        Fracción, que puede salirse de ``[0, 1]`` si el precio rebasó un nivel.
        ``None`` si los niveles son degenerados (``target <= stop``), caso en el
        que la pregunta no tiene respuesta y devolver un número sería inventarlo.
    """
    recorrido = target - stop
    if recorrido <= 0:
        return None
    return (precio - stop) / recorrido


def clasificar_zona(
    precio: float,
    stop: float,
    target: float,
    zona_previa: Optional[Zona] = None,
    margen: float = MARGEN_ZONA_POR_DEFECTO,
    histeresis: float = HISTERESIS_ZONA_POR_DEFECTO,
) -> Optional[Zona]:
    """Clasifica el precio en una zona, con histéresis para no parpadear.

    La histéresis solo dificulta SALIR de la zona en la que ya se estaba; nunca
    dificulta entrar. Así un precio que se acerca de verdad al stop cruza a la
    primera, y uno que vibra sobre la frontera se queda donde estaba.

    Args:
        precio: Precio actual.
        stop: Nivel de stop.
        target: Nivel de profit target.
        zona_previa: Zona en la que estaba este símbolo la vez anterior.
        margen: Fracción del recorrido que cuenta como "junto a" un nivel.
        histeresis: Cuánto hay que rebasar la frontera para cambiar de zona.

    Returns:
        La zona, o ``None`` si los niveles no permiten calcular el avance.
    """
    fraccion = avance(precio, stop, target)
    if fraccion is None:
        return None

    inferior = margen
    superior = 1.0 - margen
    suelo = 0.0
    techo = 1.0

    # Ensanchar la zona previa equivale a exigir que el precio la abandone con
    # convicción. Cada rama mueve solo las fronteras propias de esa zona.
    if zona_previa is Zona.BAJO_EL_STOP:
        suelo += histeresis
    elif zona_previa is Zona.JUNTO_AL_STOP:
        suelo -= histeresis
        inferior += histeresis
    elif zona_previa is Zona.CAMINO:
        inferior -= histeresis
        superior += histeresis
    elif zona_previa is Zona.JUNTO_AL_TARGET:
        superior -= histeresis
        techo += histeresis
    elif zona_previa is Zona.SOBRE_EL_TARGET:
        techo -= histeresis

    if fraccion <= suelo:
        return Zona.BAJO_EL_STOP
    if fraccion >= techo:
        return Zona.SOBRE_EL_TARGET
    if fraccion < inferior:
        return Zona.JUNTO_AL_STOP
    if fraccion > superior:
        return Zona.JUNTO_AL_TARGET
    return Zona.CAMINO


def porcentaje_hasta(precio: float, nivel: Optional[float]) -> Optional[float]:
    """Distancia porcentual del precio a un nivel, con signo.

    Args:
        precio: Precio actual.
        nivel: Nivel de referencia (stop o target).

    Returns:
        Fracción con signo: negativa si el nivel está por debajo del precio.
        ``None`` si falta el nivel o el precio no es positivo.
    """
    if nivel is None or precio <= 0:
        return None
    return (nivel - precio) / precio


@dataclass(frozen=True)
class EvaluacionMecanica:
    """La operación que la regla mecánica propondría, exista o no una posición.

    Se calcula para TODOS los símbolos, también para los que ya tienen posición
    en la cuenta real, y existe por un defecto encontrado el 02/10/2026: el
    libro sombra leía de ``Panorama.candidatos``, que excluye los símbolos con
    posición abierta. Como esa posición depende de qué aprobó el usuario, el
    libro heredaba justo el sesgo que existe para eliminar — y empeoraba con el
    tiempo, porque cada entrada aprobada silenciaba otro símbolo.

    El dimensionamiento se pide con las posiciones VACÍAS, así que salta la
    prevención de apilamiento y el tope de posiciones simultáneas. Es coherente
    con la decisión de que el libro registre el superconjunto: del registro sin
    tope se simula el tope después, y del filtrado no se recupera nada.

    NO entra en :meth:`FilaPanorama.clave_de_cambio`. Si entrara, el panorama
    volvería a parpadear cuando una puerta de riesgo oscilara en un símbolo que
    ni se está enseñando.

    Attributes:
        stop: Nivel de stop que la regla pondría.
        target: Nivel de target que la regla pondría.
        cantidad: Acciones que la regla dimensionaría.
        riesgo_usd: Pérdida si se ejecutara el stop.
        capital_usd: Dinero que comprometería.
        bloqueo: Motivo por el que el dimensionamiento no salió, si no salió.
        codigo_bloqueo: Código de máquina de ese bloqueo.
    """

    stop: Optional[float] = None
    target: Optional[float] = None
    cantidad: int = 0
    riesgo_usd: Optional[float] = None
    capital_usd: Optional[float] = None
    bloqueo: Optional[str] = None
    codigo_bloqueo: Optional[str] = None

    @property
    def utilizable(self) -> bool:
        """``True`` si describe una operación completa que se podría registrar."""
        return (
            self.stop is not None
            and self.target is not None
            and self.cantidad > 0
            and self.bloqueo is None
        )


@dataclass(frozen=True)
class FilaPanorama:
    """Foto mecánica de un símbolo en un instante, calculada sin coste de IA.

    Attributes:
        simbolo: Ticker.
        precio: Último precio, o ``None`` si no se pudo obtener.
        confluencia: Indicadores alcistas de los cinco, o ``None``.
        confluencia_minima: Umbral exigido para este símbolo.
        califica: ``True`` si la confluencia alcanza el umbral.
        operable: Si el bot puede OPERAR este símbolo (``enabled`` en
            `symbols_config.yaml`). El panorama vigila los 16 declarados y el
            ciclo de entrada solo los habilitados, así que una fila vigilada no
            es necesariamente comprable. Por omisión ``True``, que conserva la
            semántica anterior al 20/10/2026 y evita reescribir las pruebas que
            construyen filas a mano; el camino de producción lo fija
            explícitamente y lo garantiza
            `test_el_panorama_marca_operable_en_cada_fila`.
        hay_posicion: Si el símbolo ya tiene posición abierta.
        halted: Si el instrumento está suspendido.
        stop: Stop real de la posición abierta, o el mecánico del candidato.
        target: Target real de la posición abierta, o el mecánico del candidato.
        pct_al_stop: Distancia porcentual del precio al stop (negativa).
        pct_al_target: Distancia porcentual del precio al target (positiva).
        zona: Tramo del recorrido en el que está el precio.
        cantidad: Acciones que se dimensionarían. Solo para candidatos.
        riesgo_usd: Pérdida si se ejecutara el stop. Solo para candidatos.
        capital_usd: Dinero que se comprometería. Solo para candidatos.
        bloqueo: Motivo por el que el gestor de riesgo no permitiría la entrada.
        codigo_bloqueo: Código de máquina de ese bloqueo. Va aparte del texto
            porque el texto lleva cifras que cambian en cada pasada (precio,
            patrimonio) y el código no: sin él, el log diría "bloqueado" sin
            decir por QUÉ puerta, que es la pregunta del 29/09/2026.
        cantidad_abierta: Acciones en cartera, si hay posición.
        precio_entrada: Precio medio de la posición abierta.
        pnl_usd: Resultado no realizado en dólares.
        pnl_pct: Resultado no realizado como fracción del coste.
        nota: Explicación de por qué faltan cifras, cuando faltan.
        mecanica: La operación que la regla propondría, exista o no posición.
            La usa el libro sombra; el mensaje de Telegram no la enseña.
    """

    simbolo: str
    operable: bool = True
    precio: Optional[float] = None
    confluencia: Optional[int] = None
    confluencia_minima: int = 3
    califica: bool = False
    hay_posicion: bool = False
    halted: bool = False
    stop: Optional[float] = None
    target: Optional[float] = None
    pct_al_stop: Optional[float] = None
    pct_al_target: Optional[float] = None
    zona: Optional[Zona] = None
    cantidad: Optional[int] = None
    riesgo_usd: Optional[float] = None
    capital_usd: Optional[float] = None
    bloqueo: Optional[str] = None
    codigo_bloqueo: Optional[str] = None
    cantidad_abierta: Optional[int] = None
    precio_entrada: Optional[float] = None
    pnl_usd: Optional[float] = None
    pnl_pct: Optional[float] = None
    nota: str = ""
    mecanica: Optional[EvaluacionMecanica] = None

    @property
    def es_candidato(self) -> bool:
        """``True`` si es una compra posible Y el bot puede operarla.

        **``operable`` entró el 20/10/2026 y no es cosmético.** Desde esa fecha
        el panorama vigila los 16 símbolos declarados para alimentar el libro
        sombra, mientras el ciclo de entrada solo recorre los habilitados. Sin
        esta condición, los 8 deshabilitados aparecerían en el mensaje como
        *"comprables ahora"* — oportunidades que el bot nunca va a tomar, porque
        jamás generará una recomendación para ellas.
        """
        return (
            self.operable
            and self.califica
            and not self.hay_posicion
            and not self.halted
            and self.bloqueo is None
            and bool(self.cantidad)
        )

    def clave_de_cambio(self) -> Tuple[Any, ...]:
        """Los rasgos cuyo cambio justifica volver a avisar al usuario.

        El precio NO entra, y esa omisión es el corazón del diseño: el precio
        cambia siempre, así que incluirlo convertiría el aviso "cuando cambie
        algo" en un aviso cada 30 minutos, que es justo lo que se quiere evitar.
        Lo que entra es lo discreto: si califica, si hay posición, si está
        detenido, en qué tramo está y si el riesgo lo bloquea.

        Returns:
            Tupla comparable y serializable.
        """
        return (
            self.simbolo,
            self.califica,
            self.hay_posicion,
            self.halted,
            self.zona.value if self.zona else None,
            self.bloqueo is not None,
        )

    def clave_legible(self) -> str:
        """La clave de cambio como texto, para poder diagnosticar por el log.

        La huella es un hash: dice **que** algo cambió y nunca **qué**. Para una
        función cuyo trabajo entero es decidir si algo cambió, eso deja el log
        inútil — el 29/09/2026 el panorama se envió diez veces en una sesión y no
        había manera de saber qué campo se movía.

        Returns:
            Cadena corta y comparable, del estilo
            ``"califica=si halted=no bloqueo=no zona=camino"``.
        """
        return (
            f"califica={'si' if self.califica else 'no'} "
            f"posicion={'si' if self.hay_posicion else 'no'} "
            f"halted={'si' if self.halted else 'no'} "
            f"bloqueo={self.codigo_bloqueo or ('si' if self.bloqueo else 'no')} "
            f"zona={self.zona.value if self.zona else 'ninguna'}"
        )

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa la fila para la bitácora.

        Returns:
            Diccionario con los campos numéricos redondeados.
        """

        def redondear(valor: Optional[float], decimales: int = 2) -> Optional[float]:
            return None if valor is None else round(valor, decimales)

        return {
            "simbolo": self.simbolo,
            "precio": redondear(self.precio),
            "confluencia": self.confluencia,
            "confluencia_minima": self.confluencia_minima,
            "califica": self.califica,
            "hay_posicion": self.hay_posicion,
            "halted": self.halted,
            "stop": redondear(self.stop),
            "target": redondear(self.target),
            "pct_al_stop": redondear(self.pct_al_stop, 4),
            "pct_al_target": redondear(self.pct_al_target, 4),
            "zona": self.zona.value if self.zona else None,
            "cantidad": self.cantidad,
            "riesgo_usd": redondear(self.riesgo_usd),
            "capital_usd": redondear(self.capital_usd),
            "bloqueo": self.bloqueo,
            "codigo_bloqueo": self.codigo_bloqueo,
            "cantidad_abierta": self.cantidad_abierta,
            "precio_entrada": redondear(self.precio_entrada),
            "pnl_usd": redondear(self.pnl_usd),
            "pnl_pct": redondear(self.pnl_pct, 4),
            "mecanica": None
            if self.mecanica is None
            else {
                "stop": redondear(self.mecanica.stop),
                "target": redondear(self.mecanica.target),
                "cantidad": self.mecanica.cantidad,
                "codigo_bloqueo": self.mecanica.codigo_bloqueo,
            },
        }


@dataclass
class Panorama:
    """Conjunto de filas de un mismo instante.

    Attributes:
        filas: Una fila por símbolo habilitado.
        motivo: Por qué el panorama viene vacío, si viene vacío.
        resumen_cuenta: Cifras de la cuenta con las que se dimensionó. Viaja
            con el panorama porque el libro sombra dimensiona su propia señal,
            la de la vela CERRADA, y sin esto tendría que reescalar una cifra
            calculada sobre otro precio.
    """

    filas: List[FilaPanorama] = field(default_factory=list)
    motivo: str = ""
    resumen_cuenta: Optional[Any] = None

    @property
    def posiciones(self) -> List[FilaPanorama]:
        """Filas con posición abierta, de la más cerca del stop a la más lejos.

        El orden no es estético: si el mensaje se corta o el usuario solo lee la
        primera línea, lo que tiene que ver es la posición en peligro.
        """

        def distancia_al_stop(fila: FilaPanorama) -> float:
            if fila.precio is None or fila.stop is None or fila.target is None:
                return 99.0
            return avance(fila.precio, fila.stop, fila.target) or 99.0

        return sorted(
            (fila for fila in self.filas if fila.hay_posicion), key=distancia_al_stop
        )

    @property
    def candidatos(self) -> List[FilaPanorama]:
        """Filas comprables, de mayor a menor confluencia."""
        return sorted(
            (fila for fila in self.filas if fila.es_candidato),
            key=lambda fila: (-(fila.confluencia or 0), fila.simbolo),
        )

    def huella(self) -> str:
        """Resumen estable del panorama, para detectar si algo cambió.

        Returns:
            Hash hexadecimal corto de las claves de cambio de todas las filas.
        """
        claves = sorted(list(fila.clave_de_cambio()) for fila in self.filas)
        crudo = json.dumps(claves, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(crudo.encode("utf-8")).hexdigest()[:16]

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el panorama completo para la bitácora.

        Returns:
            Diccionario con las filas y la huella.
        """
        return {
            "huella": self.huella(),
            "simbolos": len(self.filas),
            "con_posicion": len(self.posiciones),
            "candidatos": len(self.candidatos),
            "filas": [fila.como_detalle() for fila in self.filas],
        }


    def claves_legibles(self) -> Dict[str, str]:
        """Mapa ``símbolo → clave legible`` de todas las filas.

        Returns:
            Diccionario listo para guardar en el estado y comparar la vez
            siguiente.
        """
        return {fila.simbolo: fila.clave_legible() for fila in self.filas}

    def diferencias(self, claves_previas: Dict[str, str]) -> List[str]:
        """Qué símbolos cambiaron de clave respecto a la vez anterior.

        Es lo que convierte "algo cambió" en "esto cambió". Sin esta lista, un
        envío inesperado obliga a adivinar entre cinco campos.

        Args:
            claves_previas: Las claves del envío anterior.

        Returns:
            Una línea por símbolo que cambió, con el antes y el después. Los
            símbolos nuevos salen como ``(nuevo)``.
        """
        cambios: List[str] = []
        for simbolo, clave in sorted(self.claves_legibles().items()):
            anterior = claves_previas.get(simbolo)
            if anterior == clave:
                continue
            cambios.append(f"{simbolo}: [{anterior or '(nuevo)'}] -> [{clave}]")
        for simbolo in sorted(set(claves_previas) - set(self.claves_legibles())):
            cambios.append(f"{simbolo}: [{claves_previas[simbolo]}] -> (desaparecido)")
        return cambios

    def cambios_de_cartera(self, claves_previas: Dict[str, str]) -> List[str]:
        """Símbolos que acaban de abrir o cerrar posición desde la vez anterior.

        Medido el 01/10/2026: el suelo de cadencia retrasó dos pasadas el aviso
        de que se habían abierto posiciones en MSFT y NVDA — el mensaje más
        importante de la sesión. La exención cubría las posiciones *junto al
        stop* y no contemplaba las que *acaban de existir*.

        Args:
            claves_previas: Las claves del envío anterior.

        Returns:
            Una línea por símbolo, del estilo ``"NVDA (abre)"``. Un símbolo sin
            clave previa no cuenta: en el primer panorama todo sería "nuevo" y el
            aviso perdería su significado.
        """
        cambios: List[str] = []
        for fila in sorted(self.filas, key=lambda f: f.simbolo):
            anterior = claves_previas.get(fila.simbolo)
            if anterior is None:
                continue
            tenia = "posicion=si" in anterior
            if tenia == fila.hay_posicion:
                continue
            cambios.append(f"{fila.simbolo} ({'abre' if fila.hay_posicion else 'cierra'})")
        return cambios

    @property
    def posiciones_en_peligro(self) -> List[FilaPanorama]:
        """Posiciones abiertas cuyo precio está en el stop o junto a él.

        Sirve para eximirlas de cualquier freno de cadencia: retrasar el aviso
        de que una posición está tocando el stop cuesta dinero, y es el único
        caso en que la urgencia gana al ruido.
        """
        urgentes = {Zona.BAJO_EL_STOP, Zona.JUNTO_AL_STOP}
        return [fila for fila in self.filas if fila.hay_posicion and fila.zona in urgentes]

    @property
    def posiciones_sin_precio(self) -> List["FilaPanorama"]:
        """Posiciones abiertas cuyo precio no se pudo leer.

        **EL ESTADO QUE DESARMABA LA ALARMA ERA EL ALARMANTE**, y eso es lo que
        esta propiedad existe para arreglar. Medido con una sonda el 21/10/2026
        sobre la misma posicion y los mismos niveles:

        ============================  ==============  ==============
        ..                            con precio      sin precio
        ============================  ==============  ==============
        ``zona``                      JUNTO_AL_STOP   ``None``
        ``posiciones_en_peligro``     ``[NVDA]``      ``[]``
        ============================  ==============  ==============

        O sea que :attr:`posiciones_en_peligro` queda VACIA justo cuando el
        precio falta, porque la zona se calcula desde el precio. Una posicion
        cuyo precio no se puede leer no es "aqui no pasa nada": es el unico caso
        en que mas conviene oir algo, y producia un panorama **mas callado** que
        uno sano.

        **Why una propiedad aparte y no meterlas en ``posiciones_en_peligro``:**
        son dos afirmaciones distintas. "Esta junto al stop" es una medicion;
        "no se sabe donde esta" es la ausencia de una. Mezclarlas haria que el
        aviso dijera que una posicion toca el stop cuando lo que pasa es que
        nadie lo sabe — el mismo error que ``None`` contra ``{}`` en las
        posiciones de IB (ver §6 de CLAUDE.md).

        **Lo que esto NO arregla, y conviene no exagerarlo:** el stop es una
        orden GTC con vinculo OCA que ya vive en IB y se ejecuta sola, mire o no
        el panorama. Lo que se recupera es el aviso anticipado, no la
        proteccion.
        """
        return [fila for fila in self.filas if fila.hay_posicion and fila.precio is None]


def zonas_previas(filas: Sequence[FilaPanorama]) -> Dict[str, Zona]:
    """Extrae el mapa ``símbolo → zona`` de un panorama anterior.

    Args:
        filas: Filas del panorama previo.

    Returns:
        Diccionario con las zonas conocidas. Los símbolos sin zona se omiten.
    """
    return {fila.simbolo: fila.zona for fila in filas if fila.zona is not None}
