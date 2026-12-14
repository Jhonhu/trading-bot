#!/usr/bin/env python
"""Mide el umbral de confluencia sobre histórico real.

Pregunta que contesta
---------------------
¿Es demasiado estricto exigir 3 de 5 indicadores alcistas? Se recorre el
histórico vela a vela con el ``TechnicalAnalyzer`` de producción, y para cada
umbral candidato (2, 3, 4, 5) se simula la operación que habría salido.

Pregunta que NO contesta
------------------------
Cuánto habría ganado el bot. La capa de Claude no se simula: en producción el
filtro técnico solo decide si vale la pena preguntarle, y es Claude quien
propone o descarta la entrada y fija los niveles con el contexto de noticias
del día. Aquí los niveles son mecánicos (múltiplo de ATR y ratio fijo). Los
números son un suelo comparable entre umbrales, no una predicción.

Uso:
    python scripts/backtest_confluencia.py <directorio-con-csv>

Los CSV son los que produce la descarga de ``reqHistoricalData``, con columnas
``date, open, high, low, close, volume``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

# El script se invoca desde `scripts/`, así que la raíz del proyecto no está en
# sys.path y el import de `src` falla con ModuleNotFoundError. Pasó en el droplet
# el 05/10/2026: estos scripts estaban documentados como ejecutables y no lo
# eran. La alternativa —exigir PYTHONPATH en cada invocación— convierte un
# defecto del script en un paso que el usuario tiene que recordar.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analysis.technical import TechnicalAnalyzer
from src.backtest.replay import ParametrosReplay, ResultadoReplay, repetir_senales
from src.config import load_config

UMBRALES = (2, 3, 4, 5)
DIAS_DEL_BOT = frozenset({0, 4})  # lunes y viernes, los ciclos de entrada reales


class AnalizadorCacheado:
    """Confluencia precalculada una vez por vela.

    La confluencia no depende del umbral, así que recalcularla para cada
    umbral multiplicaría por cuatro un trabajo idéntico.

    Attributes:
        por_indice: Mapa ``{índice de vela: indicadores alcistas}``.
    """

    def __init__(self, por_indice: Dict[int, Optional[int]]) -> None:
        """Inicializa con la serie ya calculada.

        Args:
            por_indice: Confluencia por índice de vela.
        """
        self.por_indice = por_indice

    def indicadores_alcistas(self, marco: pd.DataFrame) -> Optional[int]:
        """Devuelve la confluencia de la última vela del marco."""
        return self.por_indice.get(len(marco) - 1)


def calcular_confluencias(
    simbolo: str, barras: pd.DataFrame, analizador: TechnicalAnalyzer
) -> Dict[int, Optional[int]]:
    """Calcula la confluencia de cada vela con el analizador de producción.

    Args:
        simbolo: Ticker.
        barras: Histórico completo.
        analizador: El analizador real, con los parámetros del símbolo.

    Returns:
        Mapa ``{índice: indicadores alcistas}``. El valor es ``None`` en las
        velas iniciales, donde no hay datos para todos los indicadores.
    """
    serie: Dict[int, Optional[int]] = {}
    for indice in range(len(barras)):
        analisis = analizador.analizar(simbolo, barras.iloc[: indice + 1])
        serie[indice] = analisis.indicadores_alcistas if analisis else None
    return serie


def _silenciar_calentamiento() -> None:
    """Sube el nivel del log del analizador durante el recorrido.

    Las primeras ~54 velas de cada símbolo no tienen datos para todos los
    indicadores y el analizador lo avisa, correctamente, una vez por vela. En
    un recorrido son cientos de líneas que tapan el resultado.
    """
    import logging

    logging.getLogger("src.analysis.technical").setLevel(logging.ERROR)


def _fila(etiqueta: str, resultado: ResultadoReplay) -> str:
    """Formatea una línea de la tabla de resultados.

    Args:
        etiqueta: Nombre de la configuración medida.
        resultado: Resultado del recorrido.

    Returns:
        La línea lista para imprimir.
    """
    operaciones = len(resultado.operaciones)
    if operaciones == 0:
        return f"  {etiqueta:<26} {'0':>6}   {'—':>7}  {'—':>12}  {'—':>12}  {'—':>4}"

    tasa = resultado.tasa_acierto or 0.0
    esperanza = resultado.esperanza_por_operacion or 0.0
    return (
        f"  {etiqueta:<26} {operaciones:>6}   {tasa:>6.1f}%  "
        f"{resultado.pnl_total:>12,.0f}  {esperanza:>12,.0f}  "
        f"{resultado.racha_perdedora_maxima:>4}"
    )


def _encabezado() -> str:
    """Devuelve la cabecera de la tabla."""
    return (
        f"  {'configuración':<26} {'oper.':>6}   {'acierto':>7}  "
        f"{'P&L total':>12}  {'esperanza':>12}  {'racha':>4}"
    )


def analizar_simbolo(
    simbolo: str, barras: pd.DataFrame, config: object, base: ParametrosReplay
) -> None:
    """Imprime el barrido de umbrales para un símbolo.

    Args:
        simbolo: Ticker.
        barras: Histórico completo.
        config: Configuración global, para los parámetros del símbolo.
        base: Parámetros mecánicos comunes a todos los umbrales.
    """
    analizador = TechnicalAnalyzer(config.symbol_config(simbolo))  # type: ignore[attr-defined]
    confluencias = calcular_confluencias(simbolo, barras, analizador)
    cacheado = AnalizadorCacheado(confluencias)

    validas = [valor for valor in confluencias.values() if valor is not None]
    reparto = {nivel: validas.count(nivel) for nivel in range(6)}

    print()
    print("=" * 78)
    print(f"  {simbolo}: {len(barras)} velas | {barras['date'].iloc[0]} -> {barras['date'].iloc[-1]}")
    print("=" * 78)
    print(f"  Reparto de confluencia por vela: {reparto}")
    print(f"  Velas con confluencia >=3: {sum(reparto[n] for n in (3, 4, 5))} de {len(validas)}")
    print()
    print("  TODOS LOS DÍAS (lo que ofreció el mercado)")
    print(_encabezado())
    for umbral in UMBRALES:
        params = ParametrosReplay(
            confluencia_minima=umbral,
            multiplo_atr_stop=base.multiplo_atr_stop,
            ratio_riesgo_beneficio=base.ratio_riesgo_beneficio,
            maximo_velas_en_posicion=base.maximo_velas_en_posicion,
        )
        resultado = repetir_senales(simbolo, barras, cacheado, params)
        print(_fila(f"umbral {umbral}/5", resultado))

    print()
    print("  SOLO LUNES Y VIERNES (la cadencia real del bot)")
    print(_encabezado())
    for umbral in UMBRALES:
        params = ParametrosReplay(
            confluencia_minima=umbral,
            multiplo_atr_stop=base.multiplo_atr_stop,
            ratio_riesgo_beneficio=base.ratio_riesgo_beneficio,
            maximo_velas_en_posicion=base.maximo_velas_en_posicion,
            dias_de_evaluacion=DIAS_DEL_BOT,
        )
        resultado = repetir_senales(simbolo, barras, cacheado, params)
        print(_fila(f"umbral {umbral}/5", resultado))


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    if len(argv) < 2:
        print(__doc__)
        return 2

    directorio = Path(argv[1])
    archivos = sorted(directorio.glob("*.csv"))
    if not archivos:
        print(f"ERROR: no hay CSV en {directorio}")
        return 1

    config = load_config()
    base = ParametrosReplay()
    _silenciar_calentamiento()

    print()
    print("REGLAS MECÁNICAS DE LA SIMULACIÓN")
    print(f"  stop:            {base.multiplo_atr_stop}x ATR({base.periodo_atr}), recortado a "
          f"[{base.distancia_stop_minima_pct:.1%}, {base.distancia_stop_maxima_pct:.1%}]")
    print(f"  target:          {base.ratio_riesgo_beneficio}x el riesgo")
    print(f"  plazo máximo:    {base.maximo_velas_en_posicion} velas")
    print(f"  riesgo/operación:{base.riesgo_por_operacion:.1%} de "
          f"${base.patrimonio_inicial:,.0f}")
    print("  entrada:         apertura de la vela SIGUIENTE a la señal")
    print("  vela que toca stop y target: se asume el stop (peor caso)")

    for archivo in archivos:
        barras = pd.read_csv(archivo)
        analizar_simbolo(archivo.stem, barras, config, base)

    print()
    print("Recordatorio: la capa de Claude no está simulada. Estos números comparan")
    print("umbrales entre sí; no predicen el rendimiento del sistema completo.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
