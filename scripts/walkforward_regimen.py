#!/usr/bin/env python
"""Valida el filtro de régimen de mercado contra las rachas que lo justifican.

## Qué pregunta contesta, y cuál es la barra

El sobre de dolor midió, con la configuración de producción y el escenario
diferido, una racha perdedora de cartera de **64 operaciones** y una caída del
31,8%. Las tres peores rachas fueron **2022** (64, -362.788), **febrero de 2018**
(45) y el **COVID** (39), y la racha máxima por símbolo es 15 contra 64 de
cartera: esa diferencia es correlación, no mala suerte repetida.

La barra de aceptación está puesta de antemano: **si el filtro no reduce esas
tres rachas, no sirve para lo que lo queremos.** Subir el P&L total no basta, y
bajarlo no descalifica por sí solo: lo que se compra aquí es soportabilidad.

## Por qué el resultado principal es N FIJO y no una selección

Elegir N maximizando P&L elegiría la ventana que no bloquea nada, y el filtro
desaparecería. Elegirlo minimizando la racha elegiría la que bloquea todo,
porque cero operaciones son cero racha. Las dos degeneran, y la degeneración
sería invisible en el número final.

La regla -SPY sobre su media móvil de N- se eligió **a priori**, fuera de estos
datos, y tiene un solo parámetro. Medir cada N fijo sobre el histórico completo
no tiene sesgo de selección, porque no se está eligiendo nada: es la misma clase
de evidencia que la tabla de parámetros fijos de ``walkforward_multi.py``.

La sección 3 añade la selección walk-forward de N como comprobación secundaria:
responde a "¿se puede elegir N sin ver el futuro y salir mejor que fijándolo?".
Si gana por poco, lo honesto es fijarlo.

## Lo que este script NO mide

* **La capa de Claude.** Valida el camino mecánico, igual que el resto del
  estudio.
* **Salidas.** El filtro gobierna ENTRADAS. Una posición ya abierta sigue su
  stop y su target aunque el régimen cambie; cerrar al cambiar de régimen sería
  otra estrategia, con su propio coste de salida.
* **El coste de no estar dentro.** Un filtro que corta las caídas también corta
  los rebotes que empiezan dentro de ellas. Eso sale en el P&L, no aparte.

Uso:
    python scripts/walkforward_regimen.py <dir-velas> <dir-confluencia> <dir-indice>
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

import pandas as pd

# El script se invoca desde `scripts/`, asi que la raiz del proyecto no esta en
# sys.path y el import de `src` falla con ModuleNotFoundError.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analysis.regimen import (  # noqa: E402
    cobertura_suficiente,
    fechas_permitidas,
    resumir_regimen,
)
from src.backtest.rachas import (  # noqa: E402
    racha_que_empieza_en,
    rachas_con_fechas,
)
from src.backtest.soportabilidad import (  # noqa: E402
    cabecera as cabecera_barra,
    comparar as comparar_soportabilidad,
    fila as fila_barra,
    medir as medir_soportabilidad,
)
from src.backtest.tolerancia import (  # noqa: E402
    REPETICIONES as REPETICIONES_TOLERANCIA,
    bandas_por_azar,
    describir as describir_bandas,
)
from src.backtest.replay import Operacion, ParametrosReplay, repetir_senales  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

# ---------------------------------------------------------------------------
# La configuracion de produccion. CADA valor explicito, tambien los que
# coinciden con el defecto de ParametrosReplay: confiar en el defecto fue el
# error que hizo falsa la primera version de medir_dolor_esperado.py, y estos
# numeros tienen que ser comparables con los de ese script o la barra de
# aceptacion no significa nada.
# ---------------------------------------------------------------------------
CONFLUENCIA_MINIMA = 3
RATIO = 4.0
COMISION_POR_ACCION = 0.005
RIESGO_POR_OPERACION = 0.005
SIN_TOPE_DE_PLAZO = 100_000
PATRIMONIO_INICIAL = 1_000_000.0
CALENTAMIENTO = 60
DESLIZAMIENTO_DIFERIDO = 0.006

# Ventanas candidatas de la media del indice. Pocas y redondas a proposito: una
# rejilla fina sobre un solo parametro es una invitacion a elegir el pico del
# ruido. 200 es la referencia documentada fuera de este proyecto.
VENTANAS = (50, 100, 150, 200, 250)

# Las tres crisis que fijan la barra, por fecha. Una racha cuenta como de la
# crisis si se SOLAPA con la ventana, que es como las nombro el sobre de dolor
# ("64 en 169 dias" cruza el ano).
# Las ventanas son GENEROSAS por el borde de entrada, y no por comodidad: el
# criterio de atribucion es "la racha EMPIEZA dentro", asi que un dia de
# calendario decide. Medido el 07/10/2026: con la ventana del COVID empezando el
# 2020-02-01, los plazos 16 a 19 informaban rachas de 3 a 5 operaciones cuando la
# suya de verdad era de 28 a 30, porque arrancaba el 2020-01-31. Un dia antes.
#
# Casi se cito un "el COVID baja de 39 a 3" que era falso. Lo delato la tabla de
# rachas con fechas de la seccion 3, que existe exactamente para eso.
#
# El remedio no es cambiar el criterio -el solape atribuia a feb-2018 rachas que
# solo la rozaban- sino dar margen al borde: dos semanas antes del inicio
# nominal de cada episodio.
CRISIS = {
    "feb-2018": ("2018-01-01", "2018-04-30"),
    "COVID": ("2020-01-15", "2020-06-30"),
    "2022": ("2021-12-15", "2022-12-31"),
}

# Pliegues del walk-forward, los mismos que walkforward_multi.py.
VELAS_ENTRENO = 504
VELAS_PRUEBA = 126
MINIMO_OPERACIONES = 5


def cargar(
    dir_velas: Path, dir_confluencia: Path
) -> Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]]:
    """Carga velas y confluencias de los símbolos que tengan las dos cosas.

    Args:
        dir_velas: Directorio con los CSV de velas.
        dir_confluencia: Directorio con los CSV de confluencia precalculada.

    Returns:
        Mapa ``{simbolo: (velas, confluencia por índice absoluto)}``.
    """
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]] = {}

    for archivo in sorted(dir_velas.glob("*.csv")):
        simbolo = archivo.stem
        ruta = dir_confluencia / f"{simbolo}.csv"
        if not ruta.exists():
            print(f"  {simbolo}: sin confluencia precalculada, se omite")
            continue

        barras = pd.read_csv(archivo)
        marco = pd.read_csv(ruta)
        datos[simbolo] = (
            barras,
            {
                int(fila.indice): (
                    None if pd.isna(fila.alcistas) else int(fila.alcistas)
                )
                for fila in marco.itertuples()
            },
        )

    return datos


def primera_fecha_evaluada(
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]]
) -> str:
    """Primera fecha en que algún símbolo podría abrir.

    Es la fecha contra la que hay que verificar la cobertura del índice: si la
    media no está definida ahí, el tramo inicial saldría sin operaciones por
    falta de datos y no por decisión del filtro.

    Args:
        datos: Velas y confluencias por símbolo.

    Returns:
        La fecha más temprana, en formato ``YYYY-MM-DD``.
    """
    fechas = [
        str(pd.Timestamp(barras["date"].iloc[CALENTAMIENTO]).date())
        for barras, _ in datos.values()
        if len(barras) > CALENTAMIENTO
    ]
    return min(fechas)


def parametros(permitidas: Optional[FrozenSet[str]]) -> ParametrosReplay:
    """Construye los parámetros de producción con o sin filtro de régimen.

    Args:
        permitidas: Fechas en que el régimen permite abrir, o ``None`` para no
            filtrar.

    Returns:
        Los parámetros de la simulación.
    """
    return ParametrosReplay(
        confluencia_minima=CONFLUENCIA_MINIMA,
        ratio_riesgo_beneficio=RATIO,
        comision_por_accion=COMISION_POR_ACCION,
        deslizamiento_pct=DESLIZAMIENTO_DIFERIDO,
        riesgo_por_operacion=RIESGO_POR_OPERACION,
        maximo_velas_en_posicion=SIN_TOPE_DE_PLAZO,
        patrimonio_inicial=PATRIMONIO_INICIAL,
        fechas_permitidas=permitidas,
    )


def correr_cartera(
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]],
    permitidas: Optional[FrozenSet[str]],
    desde_indice: int = CALENTAMIENTO,
    hasta_indice: Optional[int] = None,
) -> Tuple[List[Operacion], int]:
    """Corre todos los símbolos y devuelve la cartera en orden cronológico.

    Args:
        datos: Velas y confluencias por símbolo.
        permitidas: Fechas permitidas por el régimen, o ``None``.
        desde_indice: Primera vela en que se permite abrir.
        hasta_indice: Última vela (exclusiva) en que se permite abrir.

    Returns:
        Tupla ``(operaciones ordenadas por fecha de salida, señales que el
        régimen impidió)``.
    """
    todas: List[Operacion] = []
    impedidas = 0

    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=parametros(permitidas),
            desde_indice=desde_indice,
            hasta_indice=hasta_indice,
        )
        todas.extend(resultado.operaciones)
        impedidas += resultado.senales_omitidas_por_regimen

    # El orden cronologico es por fecha de SALIDA: una perdida se siente cuando
    # se materializa, no cuando se abrio la posicion. Es el mismo criterio del
    # sobre de dolor, y cambiarlo haria los numeros incomparables.
    todas.sort(key=lambda operacion: (operacion.fecha_salida, operacion.simbolo))
    return todas, impedidas



def caida_maxima_pct(operaciones: Sequence[Operacion]) -> float:
    """Mayor retroceso de la curva de equidad, en porcentaje del patrimonio.

    Se divide por la EQUIDAD, no por el pico del P&L acumulado. Dividir por el
    pico del acumulado da porcentajes por encima del 100% cuando el pico era
    pequeño, que es el error que hizo falsa la primera versión del sobre de
    dolor.

    Args:
        operaciones: Operaciones YA ordenadas cronológicamente.

    Returns:
        La caída máxima como fracción positiva de la equidad.
    """
    equidad = PATRIMONIO_INICIAL
    pico = PATRIMONIO_INICIAL
    peor = 0.0
    for operacion in operaciones:
        equidad += operacion.pnl
        pico = max(pico, equidad)
        peor = max(peor, (pico - equidad) / pico)
    return peor



def pliegues_de_fechas(
    fechas: Sequence[str],
) -> List[Tuple[List[str], List[str]]]:
    """Parte el calendario en pliegues de entreno y prueba, sin solape de prueba.

    Args:
        fechas: Fechas del calendario del índice, en orden.

    Returns:
        Lista de ``(fechas_de_entreno, fechas_de_prueba)``.
    """
    pliegues: List[Tuple[List[str], List[str]]] = []
    inicio = 0
    while inicio + VELAS_ENTRENO + VELAS_PRUEBA <= len(fechas):
        entreno = list(fechas[inicio : inicio + VELAS_ENTRENO])
        prueba = list(
            fechas[inicio + VELAS_ENTRENO : inicio + VELAS_ENTRENO + VELAS_PRUEBA]
        )
        pliegues.append((entreno, prueba))
        inicio += VELAS_PRUEBA
    return pliegues


def seleccionar_ventana(
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]],
    permitidas_por_ventana: Dict[int, FrozenSet[str]],
    entreno: Sequence[str],
) -> Optional[int]:
    """Elige la ventana que más P&L dio en el tramo de entreno.

    El objetivo es P&L y no la racha, y hay que decirlo claro: minimizar la
    racha elegiría la ventana que bloquea todo, porque cero operaciones son cero
    racha. Con P&L el riesgo es el contrario -elegir la que no bloquea nada- y
    por eso esta sección es **secundaria**: la tabla de ventanas fijas es la que
    responde a la pregunta, y esta solo dice si elegir N sin ver el futuro
    aporta algo sobre fijarlo.

    Args:
        datos: Velas y confluencias por símbolo.
        permitidas_por_ventana: Fechas permitidas de cada ventana candidata.
        entreno: Fechas del tramo de entreno.

    Returns:
        La ventana elegida, o ``None`` si ninguna alcanzó el mínimo de
        operaciones. Devolver una elección con 2 operaciones sería inventar una
        preferencia que los datos no sostienen.
    """
    ventana_entreno = frozenset(entreno)
    mejor: Optional[int] = None
    mejor_pnl = float("-inf")

    for ventana, permitidas in permitidas_por_ventana.items():
        operaciones, _ = correr_cartera(datos, permitidas & ventana_entreno)
        if len(operaciones) < MINIMO_OPERACIONES:
            continue
        pnl = sum(operacion.pnl for operacion in operaciones)
        if pnl > mejor_pnl:
            mejor, mejor_pnl = ventana, pnl

    return mejor


def reportar_rachas_largas(
    etiqueta: str, operaciones: Sequence[Operacion], cuantas: int = 8
) -> None:
    """Imprime las rachas más largas con sus fechas, para poder nombrarlas.

    Existe porque la atribución de una racha a una crisis es una decisión de
    medición, no un hecho, y sin las fechas delante no se puede comprobar. La
    primera versión de ``racha_en_crisis`` atribuía a febrero de 2018 una racha
    que solo rozaba la ventana, y nada en la tabla lo delataba.

    Args:
        etiqueta: Nombre de la configuración.
        operaciones: Cartera en orden cronológico.
        cuantas: Cuántas rachas imprimir, de mayor a menor.
    """
    rachas = sorted(rachas_con_fechas(operaciones), key=lambda r: -r[0])[:cuantas]
    print()
    print(f"  rachas mas largas de '{etiqueta}':")
    print(f"    {'largo':>6} {'inicio':>12} {'fin':>12} {'dias':>6} {'pnl':>14}")
    for longitud, inicio, fin, pnl in rachas:
        dias = (pd.Timestamp(fin) - pd.Timestamp(inicio)).days
        print(f"    {longitud:>6} {inicio:>12} {fin:>12} {dias:>6} {pnl:>+14,.0f}")


def reportar_fijo(
    etiqueta: str, operaciones: List[Operacion], impedidas: Optional[int]
) -> Dict[str, object]:
    """Imprime una fila de la tabla de ventanas fijas.

    Args:
        etiqueta: Nombre de la configuración.
        operaciones: Cartera en orden cronológico.
        impedidas: Señales que el régimen impidió, o ``None`` cuando el
            número no es comparable. En la selección walk-forward lo suma
            sobre los 25 pliegues y cada pliegue recorre el histórico
            entero, así que el total no significa nada: imprimirlo como un
            número invitaría a leerlo junto a los de la tabla 2.

    Returns:
        Las métricas de la fila, para poder compararlas después.
    """
    rachas = rachas_con_fechas(operaciones)
    peor = max((longitud for longitud, _, _, _ in rachas), default=0)
    ganadoras = sum(1 for operacion in operaciones if operacion.ganadora)
    pnl = sum(operacion.pnl for operacion in operaciones)
    acierto = ganadoras / len(operaciones) * 100 if operaciones else 0.0
    caida = caida_maxima_pct(operaciones)

    fila: Dict[str, object] = {
        "etiqueta": etiqueta,
        "operaciones": len(operaciones),
        "impedidas": impedidas,
        "pnl": pnl,
        "acierto": acierto,
        "racha": peor,
        "caida": caida,
    }
    for nombre, (desde, hasta) in CRISIS.items():
        longitud, _ = racha_que_empieza_en(rachas, desde, hasta)
        fila[nombre] = longitud

    print(
        f"  {etiqueta:<14} {len(operaciones):>5} {('n/d' if impedidas is None else f'{impedidas:,}'):>7} {pnl:>+14,.0f} "
        f"{acierto:>7.1f}% {peor:>7} {caida * 100:>7.1f}% "
        f"{fila['feb-2018']:>9} {fila['COVID']:>6} {fila['2022']:>5}"
    )
    return fila


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    # Con la salida redirigida a un archivo, Python pasa a bufer de bloque y no
    # escribe nada hasta llenar varios kilobytes. En un trabajo de 20 minutos
    # eso es indistinguible de un cuelgue, y la unica forma de saber si avanza
    # seria esperar a que acabe. `precalcular_confluencia.py` ya lo resolvia con
    # flush=True en cada linea; esto lo hace para todo el script de una vez.
    sys.stdout.reconfigure(line_buffering=True)

    if len(argv) < 4:
        print(__doc__)
        return 2

    datos = cargar(Path(argv[1]), Path(argv[2]))
    if not datos:
        print("ERROR: no hay simbolos con velas y confluencia")
        return 1

    ruta_indice = Path(argv[3]) / "SPY.csv"
    if not ruta_indice.exists():
        print(f"ERROR: no existe {ruta_indice}. Correr descargar_indice.py primero.")
        return 1
    indice = pd.read_csv(ruta_indice)

    primera = primera_fecha_evaluada(datos)

    print()
    print("=" * 96)
    print("  FILTRO DE REGIMEN DE MERCADO - SPY sobre su media movil de N")
    print("=" * 96)
    print(f"  simbolos: {len(datos)} | {', '.join(sorted(datos))}")
    print(f"  escenario: diferido ({DESLIZAMIENTO_DIFERIDO * 10000:.0f} pb), "
          f"confluencia >= {CONFLUENCIA_MINIMA}, ratio {RATIO}:1, "
          f"riesgo {RIESGO_POR_OPERACION:.3%}, sin tope de plazo")
    print(f"  indice: {len(indice)} sesiones | "
          f"{str(pd.Timestamp(indice['date'].iloc[0]).date())} -> "
          f"{str(pd.Timestamp(indice['date'].iloc[-1]).date())}")
    print(f"  primera fecha evaluable de la cartera: {primera}")

    # --- 1. Cobertura: distinguir "filtrado" de "sin datos" -----------------
    print()
    print("  1. COBERTURA DEL INDICE Y CUANTO BLOQUEA CADA VENTANA")
    print()
    print(f"  {'ventana':<9} {'cobertura':>10} {'sesiones':>9} {'alcistas':>9} "
          f"{'% alcista':>10}")
    sin_cobertura: List[int] = []
    for ventana in VENTANAS:
        basta = cobertura_suficiente(indice, ventana, primera)
        resumen = resumir_regimen(indice, ventana)
        fraccion = resumen["fraccion_alcista"]
        if not basta:
            sin_cobertura.append(ventana)
        print(
            f"  {ventana:<9} {'OK' if basta else 'FALTA':>10} "
            f"{resumen['sesiones_con_media']:>9} "
            f"{resumen['sesiones_alcistas']:>9} "
            f"{(fraccion * 100 if fraccion is not None else 0):>9.1f}%"
        )

    if sin_cobertura:
        print()
        print(f"  AVISO: las ventanas {sin_cobertura} no tienen media definida en "
              f"{primera}.")
        print("  Su tramo inicial saldria sin operaciones por falta de datos, no")
        print("  por decision del filtro. Los dos casos dan cero entradas y solo")
        print("  esta comprobacion los separa: NO interpretar sus cifras como un")
        print("  filtro que funciono. Bajar mas historico del indice y repetir.")

    # --- 2. Ventanas fijas, sin seleccion -----------------------------------
    print()
    print("  2. VENTANAS FIJAS SOBRE EL HISTORICO COMPLETO (sin seleccion)")
    print()
    print("  La regla se eligio a priori y N no se elige aqui, asi que estas")
    print("  cifras no tienen sesgo de seleccion. Las tres ultimas columnas son")
    print("  la barra: si no bajan, el filtro no sirve para lo que lo queremos.")
    print()
    print(f"  {'config':<14} {'oper':>5} {'impedi':>7} {'P&L':>14} "
          f"{'acierto':>8} {'racha':>7} {'caida':>8} "
          f"{'feb-2018':>9} {'COVID':>6} {'2022':>5}")

    carteras: List[Tuple[str, List[Operacion]]] = []

    operaciones, _ = correr_cartera(datos, None)
    referencia = reportar_fijo("sin filtro", operaciones, 0)
    carteras.append(("sin filtro", operaciones))

    filas: List[Dict[str, object]] = []
    for ventana in VENTANAS:
        permitidas = fechas_permitidas(indice, ventana)
        operaciones, impedidas = correr_cartera(datos, permitidas)
        filas.append(reportar_fijo(f"media {ventana}", operaciones, impedidas))
        carteras.append((f"media {ventana}", operaciones))

    print()
    print("  Diferencias contra 'sin filtro':")
    print()
    print(f"  {'config':<14} {'d P&L':>14} {'d racha':>9} {'d caida':>9} "
          f"{'d feb-18':>9} {'d COVID':>8} {'d 2022':>7}")
    for fila in filas:
        print(
            f"  {fila['etiqueta']:<14} "
            f"{fila['pnl'] - referencia['pnl']:>+14,.0f} "
            f"{fila['racha'] - referencia['racha']:>+9} "
            f"{(fila['caida'] - referencia['caida']) * 100:>+8.1f}% "
            f"{fila['feb-2018'] - referencia['feb-2018']:>+9} "
            f"{fila['COVID'] - referencia['COVID']:>+8} "
            f"{fila['2022'] - referencia['2022']:>+7}"
        )

    # --- 2b. Las rachas con sus fechas, para poder nombrarlas ---------------
    print()
    print("  2b. LAS RACHAS LARGAS CON SUS FECHAS")
    print()
    print("  Atribuir una racha a una crisis es una decision de medicion, no un")
    print("  hecho. Con las fechas delante se puede comprobar; sin ellas, la")
    print("  primera version de este script atribuyo a feb-2018 una racha que")
    print("  solo rozaba la ventana y nada en la tabla lo delataba.")
    for etiqueta, operaciones in carteras:
        reportar_rachas_largas(etiqueta, operaciones)

    # --- 3. Seleccion walk-forward de N, comprobacion secundaria -----------
    print()
    print("  3. SELECCION WALK-FORWARD DE N (comprobacion secundaria)")
    print()
    print("  Contesta solo a: se puede elegir N sin ver el futuro y salir mejor")
    print("  que fijandolo? Si gana por poco, lo honesto es fijarlo. El objetivo")
    print("  de seleccion es P&L; con la racha se elegiria la ventana que bloquea")
    print("  todo, porque cero operaciones son cero racha.")
    print()

    fechas_indice = [str(pd.Timestamp(valor).date()) for valor in indice["date"]]
    permitidas_por_ventana = {
        ventana: fechas_permitidas(indice, ventana) for ventana in VENTANAS
    }
    pliegues = pliegues_de_fechas(fechas_indice)

    elegidas: Dict[int, int] = {ventana: 0 for ventana in VENTANAS}
    sin_eleccion = 0
    fuera_de_muestra: List[Operacion] = []
    impedidas_fuera = 0

    for numero, (entreno, prueba) in enumerate(pliegues, start=1):
        ventana = seleccionar_ventana(datos, permitidas_por_ventana, entreno)
        print(
            f"  pliegue {numero}/{len(pliegues)}: prueba {prueba[0]} -> "
            f"{prueba[-1]} | N = {ventana if ventana else 'sin eleccion'}"
        )
        if ventana is None:
            sin_eleccion += 1
            continue
        elegidas[ventana] += 1
        operaciones, impedidas = correr_cartera(
            datos, permitidas_por_ventana[ventana] & frozenset(prueba)
        )
        fuera_de_muestra.extend(operaciones)
        impedidas_fuera += impedidas

    fuera_de_muestra.sort(key=lambda operacion: (operacion.fecha_salida, operacion.simbolo))

    print(f"  pliegues: {len(pliegues)} | sin eleccion por falta de "
          f"operaciones: {sin_eleccion}")
    print(f"  ventanas elegidas: "
          f"{', '.join(f'{v}x{n}' for v, n in elegidas.items() if n)}")
    print()
    print(f"  {'config':<14} {'oper':>5} {'impedi':>7} {'P&L':>14} "
          f"{'acierto':>8} {'racha':>7} {'caida':>8} "
          f"{'feb-2018':>9} {'COVID':>6} {'2022':>5}")
    reportar_fijo("N elegido", fuera_de_muestra, None)
    print()
    print("  Esta fila NO es comparable en P&L con la tabla 2: solo acumula los")
    print("  tramos de prueba, que son una fraccion del historico. Lo comparable")
    print("  es el acierto, el reparto de rachas y que la eleccion sea estable -")
    print("  si cada pliegue elige una N distinta, no hay un N que elegir.")

    # --- BARRA DE ACEPTACION: las cuatro medidas, y ninguna decide sola ----
    print()
    print("=" * 104)
    print("  BARRA DE ACEPTACION")
    print("=" * 104)
    print("  Cinco medidas de dolor. PASA si alguna mejora y ninguna empeora.")
    print("  INDISTINGUIBLE es que las cinco diferencias caben en la banda del")
    print("  azar: no es un fracaso, es que no hay nada que afirmar.")
    print("  Si mejora unas y empeora otras es un INTERCAMBIO, y un")
    print("  intercambio lo decides tu, no el script.")
    print()
    print("  Por que cinco: la barra original era el conteo de racha, y un")
    print("  filtro de entrada reduce las operaciones, asi que una racha de")
    print("  longitud fija es una fraccion mayor de una actividad menor.")
    print("  'media 50 + enfr 42' bajo la racha de 64 a 58 y parecia mejor:")
    print("  con 826 operaciones en vez de 1.348 paso del 4,75% al 7,02%.")
    print()
    print("  caida = % de equidad | $ racha = dolares de la peor racha")
    print("  dias = duracion de la peor racha | seca = sequia mas larga")
    print("  r/op = racha maxima / operaciones")
    print()
    print("  La TOLERANCIA no es un numero elegido: se mide. El nulo es")
    print("  'operar menos, al azar' -quitarle a la referencia el mismo NUMERO")
    print("  de operaciones, pero elegidas al azar- y una diferencia dentro de")
    print("  esa banda cuenta como igual. Si una candidata no bate a operar")
    print("  menos al azar, su mejora era el recuento y no la regla.")
    print()
    print(f"  banda del azar ({REPETICIONES_TOLERANCIA} repeticiones, semilla fija),")
    print("  calculada al tamano de cada candidata:")
    print()

    base_operaciones = carteras[0][1]
    base = medir_soportabilidad(base_operaciones)

    # La banda depende solo del NUMERO de operaciones, asi que se calcula una vez
    # por tamano distinto. Con 17 configuraciones eso ahorra la mayor parte del
    # coste, que es el calculo mas caro del estudio.
    bandas_por_tamano: Dict[int, object] = {}
    for _, operaciones in carteras[1:]:
        if len(operaciones) not in bandas_por_tamano:
            bandas_por_tamano[len(operaciones)] = bandas_por_azar(
                base_operaciones, len(operaciones)
            )

    # Se imprime la banda de la candidata mas grande y la de la mas pequena: son
    # los dos extremos, y con ellas se puede juzgar cualquier fila intermedia.
    if bandas_por_tamano:
        for tamano in (max(bandas_por_tamano), min(bandas_por_tamano)):
            print(f"    --- al tamano de {tamano} operaciones ---")
            for linea in describir_bandas(bandas_por_tamano[tamano], base):
                print(linea)
            print()

    print(cabecera_barra())
    print(fila_barra(carteras[0][0], base, None))
    for etiqueta, operaciones in carteras[1:]:
        medidas = medir_soportabilidad(operaciones)
        veredicto, mejoras, empeoramientos = comparar_soportabilidad(
            base, medidas, bandas_por_tamano[len(operaciones)]
        )
        print(fila_barra(etiqueta, medidas, veredicto))
        if mejoras:
            print(f"      {'mejora:':<10} {', '.join(mejoras)}")
        if empeoramientos:
            print(f"      {'empeora:':<10} {', '.join(empeoramientos)}")

    print()
    print("=" * 96)
    print("  COMO LEER ESTO")
    print("=" * 96)
    print("  * El veredicto de la BARRA manda, no las columnas de crisis. Las")
    print("    rachas por crisis dicen DONDE actuo la regla; la barra dice si")
    print("    lo que hizo fue comprar soportabilidad o solo moverla de sitio.")
    print("  * INDISTINGUIBLE tampoco es un no: ninguna de las cinco salio de")
    print("    la banda del azar. Con bandas anchas -y se ensanchan cuando hay")
    print("    menos operaciones- es el resultado mas comun.")
    print("  * INTERCAMBIO no es un no: es que mejora unas medidas y empeora")
    print("    otras, y eso no lo puede resolver un script. Mira que empeora.")
    print("  * PASA sobre el historico completo NO es evidencia suficiente para")
    print("    adoptar. La superficie de este parametro es ruidosa -con el")
    print("    enfriamiento la racha salio 75, 61, 71, 52 para 5, 10, 21 y 42,")
    print("    sin relacion monotona- asi que elegir la mejor celda de una")
    print("    tabla es sobreajuste con otro nombre. Hace falta validar fuera")
    print("    de muestra el parametro que sobreviva.")
    print("  * 'bloq' cerca de 0 significa que la regla casi no actuo, y")
    print("    entonces cualquier mejora es ruido.")
    print("  * La capa de Claude no esta simulada.")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
