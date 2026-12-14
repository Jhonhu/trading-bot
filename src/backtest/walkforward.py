"""Validación walk-forward del simulador de señales.

El problema que resuelve
------------------------
Barrer parámetros sobre todo el histórico y quedarse con el mejor no mide nada:
ese parámetro se eligió *porque* destacó en los mismos datos con los que se
juzga. Sobre tres años y 14-40 operaciones, la diferencia entre el mejor y el
segundo cabe de sobra dentro del azar.

La validación walk-forward separa elegir de medir. El histórico se parte en
pliegues consecutivos; en cada uno los parámetros se eligen mirando SOLO la
ventana de entreno y se miden en la ventana siguiente, que el criterio no vio.
Únicamente lo segundo se reporta.

La comparación que decide
-------------------------
No basta con que el resultado fuera de muestra sea positivo. La pregunta real
es si optimizar le gana a **dejar la configuración que ya está en producción**,
medida sobre las mismas ventanas de prueba. Si no le gana, el trabajo de
optimización no aporta y el parámetro actual se queda.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from src.backtest.replay import (
    Analizador,
    Operacion,
    ParametrosReplay,
    ResultadoReplay,
    repetir_senales,
)
from src.logger_config import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class Pliegue:
    """Una ventana de entreno con su ventana de prueba inmediatamente después.

    Attributes:
        indice: Número de pliegue, desde 0.
        entreno_desde: Primera vela de entreno, inclusive.
        entreno_hasta: Fin del entreno, exclusivo.
        prueba_desde: Primera vela de prueba, inclusive.
        prueba_hasta: Fin de la prueba, exclusivo.
    """

    indice: int
    entreno_desde: int
    entreno_hasta: int
    prueba_desde: int
    prueba_hasta: int


class VentanaAnalizador:
    """Adapta una confluencia indexada en absoluto a un marco recortado.

    La confluencia se calcula una sola vez sobre el histórico completo, con el
    analizador de producción, y vive en índices absolutos. ``repetir_senales``
    recibe el marco recortado de la ventana, así que su última vela cae en un
    índice relativo. Sin traducir, cada pliegue leería la confluencia de otras
    velas.

    Attributes:
        por_indice: Confluencia por índice absoluto.
        desplazamiento: Índice absoluto de la primera vela del marco recortado.
    """

    def __init__(self, por_indice: Dict[int, Optional[int]], desplazamiento: int) -> None:
        """Inicializa el adaptador.

        Args:
            por_indice: Confluencia por índice absoluto.
            desplazamiento: Dónde empieza el recorte dentro del histórico.
        """
        self.por_indice = por_indice
        self.desplazamiento = desplazamiento

    def indicadores_alcistas(self, marco: pd.DataFrame) -> Optional[int]:
        """Devuelve la confluencia de la última vela del marco recortado."""
        return self.por_indice.get(self.desplazamiento + len(marco) - 1)


@dataclass(frozen=True)
class ResultadoPliegue:
    """Lo que salió de un pliegue.

    Attributes:
        pliegue: Las ventanas usadas.
        elegidos: Parámetros que ganaron el entreno, o ``None`` si ninguna
            combinación fue elegible.
        pnl_entreno: Resultado en la ventana de entreno de los elegidos.
        operaciones_entreno: Cuántas operaciones tuvo ese entreno.
        resultado_prueba: Resultado FUERA DE MUESTRA de los elegidos.
        resultado_referencia: Resultado de la configuración de producción en la
            misma ventana de prueba.
    """

    pliegue: Pliegue
    elegidos: Optional[ParametrosReplay]
    pnl_entreno: float
    operaciones_entreno: int
    resultado_prueba: Optional[ResultadoReplay]
    resultado_referencia: Optional[ResultadoReplay]


@dataclass
class ValidacionWalkForward:
    """Resultado agregado de todos los pliegues.

    Attributes:
        simbolo: Ticker validado.
        pliegues: Detalle por pliegue.
    """

    simbolo: str
    pliegues: List[ResultadoPliegue] = field(default_factory=list)

    @property
    def operaciones_fuera_de_muestra(self) -> List[Operacion]:
        """Todas las operaciones de las ventanas de prueba, en orden."""
        operaciones: List[Operacion] = []
        for resultado in self.pliegues:
            if resultado.resultado_prueba is not None:
                operaciones.extend(resultado.resultado_prueba.operaciones)
        return operaciones

    @property
    def pnl_fuera_de_muestra(self) -> float:
        """La única cifra que cuenta: suma de las ventanas no vistas."""
        return sum(operacion.pnl for operacion in self.operaciones_fuera_de_muestra)

    @property
    def pnl_referencia(self) -> Optional[float]:
        """Lo que habría dado la configuración de producción en esas ventanas.

        Returns:
            La suma, o ``None`` si no se pasó una referencia.
        """
        referencias = [
            resultado.resultado_referencia
            for resultado in self.pliegues
            if resultado.resultado_referencia is not None
        ]
        if not referencias:
            return None
        return sum(referencia.pnl_total for referencia in referencias)

    @property
    def tasa_acierto_fuera_de_muestra(self) -> Optional[float]:
        """Porcentaje de ganadoras fuera de muestra, o ``None`` sin operaciones."""
        operaciones = self.operaciones_fuera_de_muestra
        if not operaciones:
            return None
        return sum(1 for operacion in operaciones if operacion.ganadora) / len(operaciones) * 100

    @property
    def pliegues_sin_eleccion(self) -> int:
        """Pliegues en que ninguna combinación fue elegible.

        Un número alto es en sí un resultado: significa que el entreno no da
        para elegir nada con fundamento.
        """
        return sum(1 for resultado in self.pliegues if resultado.elegidos is None)


def generar_pliegues(
    total_velas: int, velas_entreno: int, velas_prueba: int
) -> List[Pliegue]:
    """Parte el histórico en pliegues consecutivos y sin solape en la prueba.

    Cada pliegue avanza el tamaño de una ventana de prueba, de modo que ningún
    dato de prueba se usa dos veces: contarlo dos veces contaría dos veces el
    mismo acierto. El resto final que no completa una ventana se descarta, para
    que todas las muestras sean comparables.

    Args:
        total_velas: Velas disponibles.
        velas_entreno: Tamaño de la ventana de entreno.
        velas_prueba: Tamaño de la ventana de prueba.

    Returns:
        Los pliegues, en orden cronológico. Vacío si no cabe ni uno.
    """
    pliegues: List[Pliegue] = []
    indice = 0
    entreno_desde = 0

    while entreno_desde + velas_entreno + velas_prueba <= total_velas:
        entreno_hasta = entreno_desde + velas_entreno
        pliegues.append(
            Pliegue(
                indice=indice,
                entreno_desde=entreno_desde,
                entreno_hasta=entreno_hasta,
                prueba_desde=entreno_hasta,
                prueba_hasta=entreno_hasta + velas_prueba,
            )
        )
        indice += 1
        entreno_desde += velas_prueba

    return pliegues


def elegir_parametros(
    candidatos: Sequence[ParametrosReplay],
    evaluar: Callable[[ParametrosReplay], Tuple[float, int]],
    minimo_operaciones: int = 5,
) -> Optional[ParametrosReplay]:
    """Elige la mejor combinación de la ventana de entreno.

    Dos filtros antes de comparar, y los dos importan:

    * Mínimo de operaciones. Un P&L enorme con dos operaciones es azar. Sin
      este filtro la validación premiaría justo a los parámetros tan
      restrictivos que casi no operan, los más fáciles de sobreajustar.
    * Resultado positivo. Llevar a la ventana siguiente algo que perdió en su
      propio entreno no tiene defensa.

    Args:
        candidatos: Combinaciones a evaluar.
        evaluar: Función que devuelve ``(pnl, número de operaciones)``.
        minimo_operaciones: Operaciones mínimas para considerar una combinación.

    Returns:
        La ganadora, o ``None`` si ninguna es elegible. Devolver la menos mala
        inventaría una decisión que los datos no respaldan.
    """
    mejor: Optional[ParametrosReplay] = None
    mejor_pnl = 0.0

    for candidato in candidatos:
        pnl, operaciones = evaluar(candidato)
        if operaciones < minimo_operaciones or pnl <= 0:
            continue
        if mejor is None or pnl > mejor_pnl:
            mejor = candidato
            mejor_pnl = pnl

    return mejor


def _correr_ventana(
    simbolo: str,
    barras: pd.DataFrame,
    confluencias: Dict[int, Optional[int]],
    params: ParametrosReplay,
    desde: int,
    hasta: int,
) -> ResultadoReplay:
    """Corre el simulador permitiendo abrir solo dentro de ``[desde, hasta)``.

    El recorte arranca antes de ``desde`` para que el ATR llegue caliente: un
    ATR a medias daría un stop falso y con él un tamaño falso. Y se extiende
    hasta el final del histórico, porque una posición abierta no se cierra
    porque termine una ventana de validación.

    Args:
        simbolo: Ticker.
        barras: Histórico completo.
        confluencias: Confluencia por índice absoluto.
        params: Parámetros a medir.
        desde: Primera vela en que se permite abrir.
        hasta: Fin exclusivo de las velas en que se permite abrir.

    Returns:
        El resultado del recorrido.
    """
    calentamiento = params.periodo_atr + 1
    inicio = max(0, desde - calentamiento)
    recorte = barras.iloc[inicio:].reset_index(drop=True)

    return repetir_senales(
        simbolo=simbolo,
        barras=recorte,
        analizador=VentanaAnalizador(confluencias, inicio),
        params=params,
        desde_indice=desde - inicio,
        hasta_indice=hasta - inicio,
    )


def validar_walkforward(
    simbolo: str,
    barras: pd.DataFrame,
    confluencias: Dict[int, Optional[int]],
    candidatos: Sequence[ParametrosReplay],
    velas_entreno: int,
    velas_prueba: int,
    minimo_operaciones: int = 5,
    referencia: Optional[ParametrosReplay] = None,
) -> ValidacionWalkForward:
    """Corre la validación completa sobre un símbolo.

    Args:
        simbolo: Ticker.
        barras: Histórico completo.
        confluencias: Confluencia por índice absoluto, calculada una vez con el
            analizador de producción.
        candidatos: Rejilla de combinaciones. Cuanto más grande, más margen de
            sobreajuste dentro de muestra, así que conviene corta.
        velas_entreno: Tamaño de la ventana de entreno.
        velas_prueba: Tamaño de la ventana de prueba.
        minimo_operaciones: Operaciones mínimas en entreno para elegir.
        referencia: Configuración de producción, medida en las mismas ventanas
            de prueba para poder comparar contra no hacer nada.

    Returns:
        La validación, con el detalle por pliegue.
    """
    validacion = ValidacionWalkForward(simbolo=simbolo)

    for pliegue in generar_pliegues(len(barras), velas_entreno, velas_prueba):
        resultados_entreno = {
            id(candidato): _correr_ventana(
                simbolo,
                barras,
                confluencias,
                candidato,
                pliegue.entreno_desde,
                pliegue.entreno_hasta,
            )
            for candidato in candidatos
        }

        def evaluar(candidato: ParametrosReplay) -> Tuple[float, int]:
            """Devuelve el resultado de entreno de un candidato."""
            resultado = resultados_entreno[id(candidato)]
            return resultado.pnl_total, len(resultado.operaciones)

        elegidos = elegir_parametros(candidatos, evaluar, minimo_operaciones)

        prueba = None
        if elegidos is not None:
            prueba = _correr_ventana(
                simbolo,
                barras,
                confluencias,
                elegidos,
                pliegue.prueba_desde,
                pliegue.prueba_hasta,
            )

        resultado_referencia = None
        if referencia is not None:
            resultado_referencia = _correr_ventana(
                simbolo,
                barras,
                confluencias,
                referencia,
                pliegue.prueba_desde,
                pliegue.prueba_hasta,
            )

        pnl_entreno, operaciones_entreno = (
            evaluar(elegidos) if elegidos is not None else (0.0, 0)
        )

        validacion.pliegues.append(
            ResultadoPliegue(
                pliegue=pliegue,
                elegidos=elegidos,
                pnl_entreno=pnl_entreno,
                operaciones_entreno=operaciones_entreno,
                resultado_prueba=prueba,
                resultado_referencia=resultado_referencia,
            )
        )

    return validacion
