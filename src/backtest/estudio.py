"""La configuración de producción que usan los estudios, en un solo sitio.

## Por qué existe

Estas constantes estaban copiadas en ``medir_dolor_esperado.py``,
``walkforward_regimen.py`` y ``anatomia_de_racha.py``, y la copia de
``walkforward_multi.py`` llama "producción" a un ratio de **1,5** cuando
``config/risk_config.yaml`` dice **4,0** desde hace semanas. Esa etiqueta lleva
tiempo mintiendo en una salida que se usa para comparar.

Es el defecto recurrente del proyecto en su forma más pura: varias copias de lo
que gobierna, y la que se corrige es la que alguien está leyendo. La primera
versión de ``medir_dolor_esperado.py`` fue falsa por esto mismo —heredó
``riesgo_por_operacion = 0.02``, el valor anterior al 27/09/2026, e infló los
dólares cuatro veces.

## Por qué hay una prueba que lee el YAML

``test_estudio.py`` compara estas constantes contra ``config/risk_config.yaml`` y
falla si divergen. Sin esa prueba, un cambio en producción dejaría los estudios
midiendo una configuración que ya no existe, y nada avisaría: las cifras
seguirían saliendo, solo que de otra estrategia.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, FrozenSet, List, Mapping, Optional, Tuple

import pandas as pd
import yaml

from src.backtest.replay import (
    PERMITIR,
    Operacion,
    ParametrosReplay,
    repetir_senales,
)
from src.backtest.walkforward import VentanaAnalizador

# --- Lo que gobierna en config/risk_config.yaml ----------------------------
CONFLUENCIA_MINIMA = 3
RATIO = 4.0  # stop_and_target.min_risk_reward_ratio
MULTIPLO_ATR_STOP = 2.0  # stop_and_target.atr_stop_multiple
DISTANCIA_STOP_MINIMA_PCT = 0.015  # stop_and_target.min_stop_distance_pct
DISTANCIA_STOP_MAXIMA_PCT = 0.08  # stop_and_target.max_stop_distance_pct
PERIODO_ATR = 14  # stop_and_target.atr_period
RIESGO_POR_OPERACION = 0.005  # capital.risk_per_trade

# Comision de IB por accion, cobrada en las dos puntas.
COMISION_POR_ACCION = 0.005

# SIN TOPE DE PLAZO, que es como se midio el walk-forward citado en el YAML. El
# defecto de ParametrosReplay son 60 velas, y con ratio 4:1 el p90 de
# sostenimiento es de 122 dias: un tope de 60 cerraria por tiempo justo a los
# ganadores que pagan la estrategia. El bot real tampoco tiene tope.
SIN_TOPE_DE_PLAZO = 100_000

# Capital de partida, para expresar las caidas en porcentaje de la EQUIDAD y no
# del beneficio acumulado. Dividir por el pico del acumulado da porcentajes por
# encima del 100% cuando el pico era pequeno.
PATRIMONIO_INICIAL = 1_000_000.0

# Velas de calentamiento antes de permitir la primera entrada. El ATR necesita
# historia; arrancar con un ATR a medias daria un stop falso.
CALENTAMIENTO = 60

# Deslizamiento del escenario que vive esta cuenta: ~15 minutos de retraso.
DESLIZAMIENTO_DIFERIDO = 0.006
DESLIZAMIENTO_LIMPIO = 0.0005

# Deslizamiento de las salidas que NO son el target, o sea stop y plazo.
#
# NO ESTA MEDIDO, y eso es la mitad de lo que esta constante declara. El 0,001
# viene de `scripts/reportar_libro_sombra.py`, donde entro con el argumento de
# que "un stop se convierte en orden a mercado al tocarse y no garantiza
# precio" — cierto, pero ningun numero lo respalda. Queda como SUPUESTO
# explicito en vez de seguir escondido en un `None`.
#
# Why no vale el deslizamiento de ENTRADA, que es lo que pasaba hasta hoy: son
# dos costes de causas distintas. El 0,6% es la deriva del precio de referencia
# con 15 minutos de retraso, y encarece donde se COLOCA el limite de entrada. El
# stop es una orden GTC que ya vive en IB y cuyo deslizamiento es de hueco y
# liquidez, no del retraso del dato. Cobrar el peaje del dato diferido tambien
# en el stop exagera el coste de no tener datos en vivo, que es justo la
# decision que este estudio tiene que informar. El argumento ya estaba escrito
# —en el docstring de `ParametrosReplay` y en
# `tests/test_backtest_replay.py`— y la configuracion llamada "produccion"
# hacia lo contrario.
#
# La copia la ata `test_el_deslizamiento_de_salida_coincide_con_el_reporte`.
# Esta copiado y no importado porque el reporte corre con `python3` a secas en
# el droplet y no puede importar `yaml` ni `pandas`.
DESLIZAMIENTO_SALIDA = 0.001

# La cadencia que el bot corre de verdad, expresada como dia de la vela de
# SENAL. Es `frozenset({4})` y no `{0, 4}`, que es la respuesta intuitiva y es
# falsa.
#
# Produccion tiene dos ciclos (`src/main.py`): pre-analisis el viernes 15:00
# (`dias_semana=[4]`) y pre-market el lunes 08:20 (`dias_semana=[0]`). Pero este
# porton filtra el dia de la SENAL y `repetir_senales` entra en la vela
# SIGUIENTE:
#
#   senal viernes (4) -> entrada lunes  == el ciclo del LUNES, que referencia el
#                                          cierre del viernes. FIEL.
#   senal lunes   (0) -> entrada martes == un ciclo que NO EXISTE.
#
# Y el ciclo del viernes entra el MISMO viernes —el YAML lo dice al medir su
# vigencia: "ref = precio de las 15:00, cierre a las 16:00"— asi que con entrada
# en la vela siguiente no hay dia que lo exprese. Esto modela 1 de los 2 ciclos,
# y es lo mas fiel que la estructura del simulador permite.
#
# NO ES EL DEFECTO, por la misma razon que `--solo-produccion` no lo es: las
# cifras publicadas se midieron evaluando los cinco dias, y filtrar por omision
# haria que una tabla nueva pareciera comparable con una vieja cuando no lo es.
#
# Y con 1/5 de los dias de evaluacion la corrida es MAS RUIDOSA por
# construccion. Una diferencia pequena contra el defecto no significa nada, y
# que esta salga mejor NO es razon para adoptarla.
CADENCIA_REAL = frozenset({4})

# Margen de la orden limite de entrada, y por tanto el peor llenado posible.
# Sale de config.yaml -> interactive_brokers.entry_limit_slippage_delayed_pct,
# la MISMA clave que lee el ejecutor real y, desde el 12/10/2026, el gestor de
# riesgo para dimensionar. Que coincida con DESLIZAMIENTO_DIFERIDO no es
# casualidad ni redundancia: el escenario diferido modela exactamente el peor
# llenado, asi que ahi el riesgo iguala al presupuesto y en el escenario limpio
# queda por debajo. Son dos cosas distintas y por eso son dos constantes.
MARGEN_ENTRADA = 0.006

# Margen del limite en el escenario LIMPIO, y solo tiene sentido con
# `modelo_de_llenado` puesto. Decidido el 22/10/2026: con un modelo de llenado
# real, `deslizamiento_pct` deja de aplicarse a la entrada —una limite se
# ejecuta a su precio o mejor— asi que lo que distingue "tener datos en vivo" de
# "no tenerlos" ya no es un recargo, es DONDE puedes poner la orden y cuantas
# veces falla.
#
# Con datos en vivo pones el limite pegado al precio que estas viendo: 5 pb, el
# mismo numero que era el deslizamiento limpio. Con 15 minutos de retraso
# necesitas 0,6% de holgura, y entonces un tercio de las ordenes no llena.
#
# El coste del dato diferido pasa de ser un 0,6% en cada llenado a ser que el
# 36% de las operaciones NO EXISTA. Son dos cosas muy distintas, y cual de las
# dos es el coste real es la hipotesis abierta mas valiosa del proyecto.
MARGEN_LIMPIO = 0.0005


def parametros_de_produccion(
    deslizamiento: float = DESLIZAMIENTO_DIFERIDO,
    fechas_permitidas: Optional[FrozenSet[str]] = None,
    enfriamiento_tras_stop: int = 0,
    confluencia_minima: Optional[int] = None,
    ratio_riesgo_beneficio: Optional[float] = None,
    dias_de_evaluacion: Optional[FrozenSet[int]] = None,
    modelo_de_llenado: bool = False,
    tratamiento_fuera_de_banda: str = PERMITIR,
    margen_entrada: Optional[float] = None,
    sesiones_de_reaccion: Optional[Mapping[str, FrozenSet[str]]] = None,
    reentrada_tras_reporte: bool = True,
) -> ParametrosReplay:
    """Construye los parámetros de producción, con los añadidos que se midan.

    Cada valor se declara explícitamente, también los que coinciden con el
    defecto de :class:`ParametrosReplay`: confiar en el defecto fue el error que
    hizo falsa la primera versión del sobre de dolor.

    **Y hasta el 21/10/2026 esa frase era falsa en dos campos de dieciséis.**
    ``deslizamiento_salida_pct`` y ``dias_de_evaluacion`` se quedaban sin poner,
    así que heredaban el defecto justo donde el docstring prometía que no. El
    primero cobraba el peaje del dato diferido también en el stop —un factor 6
    de más, contra el argumento que el propio proyecto ya tenía escrito—; el
    segundo dejaba puesto lo que su propia documentación llama *"el escenario
    contrafactual"*. Lo que lo impide ahora no es haberlos puesto, sino
    ``test_produccion_declara_todos_los_campos``: una promesa en prosa no
    verifica nada, y esta la comprueba campo por campo contra la dataclass.

    **Las cifras en dólares anteriores al 21/10/2026 cobran el deslizamiento de
    entrada en las salidas por stop y plazo.** Hace falta una tercera
    remedición para citarlas con esta configuración.

    ``confluencia_minima`` y ``ratio_riesgo_beneficio`` se pueden sobrescribir
    **solo para barrerlos**: es lo que hace la rejilla de
    ``walkforward_multi.py``. Todo lo demás se queda en producción, que es lo
    que faltaba — esa rejilla heredaba ``riesgo 0,02`` y un tope de 60 velas
    mientras el YAML citaba su tabla diciendo "sin tope de plazo".

    Args:
        deslizamiento: Coste de ejecución del escenario.
        fechas_permitidas: Fechas en que el régimen permite abrir, o ``None``.
        enfriamiento_tras_stop: Sesiones de bloqueo tras un stop, o ``0``.
        confluencia_minima: Umbral a barrer, o ``None`` para el de producción.
        ratio_riesgo_beneficio: Ratio a barrer, o ``None`` para el de
            producción.
        dias_de_evaluacion: Días de la vela de señal en que se evalúan entradas,
            o ``None`` para evaluar los cinco. ``None`` es el defecto a
            propósito: ver :data:`CADENCIA_REAL`, que es el valor fiel y no es
            el defecto por comparabilidad con las cifras publicadas.
        modelo_de_llenado: Si es ``True``, la entrada se resuelve contra la vela
            real y **una señal puede no producir operación**. No es el defecto,
            por la misma razón que los dos parámetros anteriores: mide otra
            POBLACIÓN de operaciones, no el mismo conjunto con otro coste.
        tratamiento_fuera_de_banda: Qué hacer con las entradas que nacen fuera
            de la banda del stop: ``PERMITIR`` (el defecto y lo que el bot hace
            hoy), ``DESCARTAR`` o ``RECALCULAR``. **Exige
            ``modelo_de_llenado``** para poder morder.
        margen_entrada: Margen del límite, o ``None`` para el de producción
            (:data:`MARGEN_ENTRADA`, 0,6%). Con ``modelo_de_llenado`` puesto
            **este es el parámetro que distingue los escenarios**, porque
            ``deslizamiento`` deja de aplicarse a la entrada: ver
            :data:`MARGEN_LIMPIO`.
        sesiones_de_reaccion: ``{simbolo: fechas}`` de sesiones de reacción a
            un reporte, para medir la regla "salir antes del reporte", o
            ``None`` para sostener, que es lo que hace el bot.
        reentrada_tras_reporte: Con ``False``, tras vender por reporte el
            símbolo sigue ocupado hasta la salida sostenida (M-54, variante
            C). Sin ``sesiones_de_reaccion`` no hace nada: el bot sostiene.

    Returns:
        Los parámetros de la simulación.
    """
    return ParametrosReplay(
        confluencia_minima=(
            CONFLUENCIA_MINIMA if confluencia_minima is None else confluencia_minima
        ),
        multiplo_atr_stop=MULTIPLO_ATR_STOP,
        ratio_riesgo_beneficio=(
            RATIO if ratio_riesgo_beneficio is None else ratio_riesgo_beneficio
        ),
        distancia_stop_minima_pct=DISTANCIA_STOP_MINIMA_PCT,
        distancia_stop_maxima_pct=DISTANCIA_STOP_MAXIMA_PCT,
        maximo_velas_en_posicion=SIN_TOPE_DE_PLAZO,
        riesgo_por_operacion=RIESGO_POR_OPERACION,
        patrimonio_inicial=PATRIMONIO_INICIAL,
        periodo_atr=PERIODO_ATR,
        comision_por_accion=COMISION_POR_ACCION,
        deslizamiento_pct=deslizamiento,
        deslizamiento_salida_pct=DESLIZAMIENTO_SALIDA,
        margen_entrada_pct=(
            MARGEN_ENTRADA if margen_entrada is None else margen_entrada
        ),
        modelo_de_llenado=modelo_de_llenado,
        tratamiento_fuera_de_banda=tratamiento_fuera_de_banda,
        fechas_permitidas=fechas_permitidas,
        enfriamiento_tras_stop=enfriamiento_tras_stop,
        # `None` A PROPOSITO, y no es el defecto heredado: es el unico valor
        # que el simulador puede representar. Se declara explicito para que
        # `test_produccion_declara_todos_los_campos` lo vea, porque omitirlo es
        # como vivio mintiendo hasta el 21/10/2026.
        #
        # Produccion tiene DOS ciclos (`src/main.py`): pre-analisis el viernes
        # a las 15:00 (`dias_semana=[4]`) y pre-market el lunes a las 08:20
        # (`dias_semana=[0]`). La tentacion es poner `frozenset({0, 4})` y eso
        # es FALSO por dos lados, porque este porton filtra el dia de la vela
        # de SENAL y `repetir_senales` entra siempre en la vela SIGUIENTE:
        #
        #   senal viernes (4) -> entrada lunes  == el ciclo del LUNES, que
        #                                          referencia el cierre del
        #                                          viernes. Fiel.
        #   senal lunes   (0) -> entrada martes == un ciclo que NO EXISTE.
        #
        # Y el ciclo del viernes entra el MISMO viernes —el YAML lo dice al
        # medir su vigencia: "ref = precio de las 15:00, cierre a las 16:00"—
        # asi que con entrada en la vela siguiente no hay dia que lo exprese.
        # Poner {0, 4} anadiria operaciones de martes inventadas y seguiria sin
        # modelar el viernes: cambiaria la poblacion sin ganar fidelidad.
        #
        # Lo que queda es una BRECHA DE FIDELIDAD declarada, no un parametro
        # pendiente: con `None` el simulador evalua los cinco dias y trata cada
        # uno como un ciclo de lunes, o sea ~2,5 veces la cadencia real. La
        # alternativa fiel-pero-parcial es `frozenset({4})`, que modela 1 de los
        # 2 ciclos. Las dos opciones cambian las cifras publicadas y NINGUNA es
        # correcta, asi que la eleccion es del usuario y no de este defecto.
        dias_de_evaluacion=dias_de_evaluacion,
        sesiones_de_reaccion=sesiones_de_reaccion,
        reentrada_tras_reporte=reentrada_tras_reporte,
    )


# Ruta al YAML que declara el universo. Se lee en vez de escribir la lista a
# mano: una lista copiada aqui seria otra copia de lo que gobierna, y el dia que
# el universo cambiara el estudio seguiria midiendo el anterior sin avisar.
RUTA_SIMBOLOS = (
    Path(__file__).resolve().parent.parent.parent / "config" / "symbols_config.yaml"
)


def simbolos_de_produccion(ruta: Optional[Path] = None) -> FrozenSet[str]:
    """Los símbolos con ``enabled: true`` en ``config/symbols_config.yaml``.

    Existe por una brecha de fidelidad que se vio el 13/10/2026: el estudio
    corre **24 símbolos** y producción opera **8** desde el 05/10/2026, uno por
    sector. El ``+863.260`` citado sale de un universo tres veces mayor que el
    que el bot toca, y eso no estaba dicho en ninguna parte — ``CLAUDE.md`` solo
    mencionaba que el backtest corrió sin tope de posiciones.

    **Salvedad al leer cualquier resultado filtrado:** los 8 se eligieron por
    sector y correlación, NO por rendimiento, así que medirlos no es medir la
    selección. Si se hubieran elegido por resultado, esta función serviría para
    engañarse. Y con 8 símbolos hay muchas menos operaciones, así que el
    resultado es más ruidoso por construcción.

    Args:
        ruta: YAML a leer, o ``None`` para el de producción.

    Returns:
        Conjunto de tickers habilitados.

    Raises:
        SystemExit: Si el YAML no existe o no declara ningún símbolo habilitado.
            Un conjunto vacío filtraría TODO y el estudio diría "sin datos" en
            vez de delatar el problema.
    """
    destino = RUTA_SIMBOLOS if ruta is None else ruta
    if not destino.exists():
        print(f"ERROR: no existe {destino}; no se puede saber qué opera producción.")
        raise SystemExit(1)

    declarados = (
        yaml.safe_load(destino.read_text(encoding="utf-8")).get("symbols") or {}
    )
    habilitados = frozenset(
        simbolo
        for simbolo, config in declarados.items()
        if isinstance(config, dict) and config.get("enabled")
    )
    if not habilitados:
        print(f"ERROR: {destino} no declara ningún símbolo con enabled: true.")
        raise SystemExit(1)
    return habilitados


def cargar_datos(
    dir_velas: Path,
    dir_confluencia: Path,
    silencioso: bool = False,
    simbolos: Optional[FrozenSet[str]] = None,
) -> Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]]:
    """Carga velas y confluencias de los símbolos que tengan las dos cosas.

    Args:
        dir_velas: Directorio con los CSV de velas.
        dir_confluencia: Directorio con los CSV de confluencia precalculada.
        silencioso: Si es ``True`` no imprime los símbolos omitidos.
        simbolos: Si se da, solo se cargan ESTOS. Sirve para correr el estudio
            sobre el universo que producción opera de verdad; ver
            :func:`simbolos_de_produccion`.

    Returns:
        Mapa ``{simbolo: (velas, confluencia por índice absoluto)}``.

    Raises:
        SystemExit: Si se pidió un filtro y no quedó ningún símbolo. Seguir con
            cero símbolos imprimiría una tabla vacía que parecería un resultado.
    """
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]] = {}
    pedidos_sin_datos = set(simbolos) if simbolos else set()

    for archivo in sorted(dir_velas.glob("*.csv")):
        simbolo = archivo.stem
        if simbolos is not None and simbolo not in simbolos:
            continue
        pedidos_sin_datos.discard(simbolo)
        ruta = dir_confluencia / f"{simbolo}.csv"
        if not ruta.exists():
            if not silencioso:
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

    if simbolos is not None:
        if not datos:
            print(
                "ERROR: el filtro de universo no dejó ningún símbolo con datos. "
                f"Pedidos: {sorted(simbolos)}"
            )
            raise SystemExit(1)
        if pedidos_sin_datos and not silencioso:
            # Un símbolo habilitado en producción SIN datos de estudio es un
            # hueco que hay que ver, no un detalle: el resultado no lo incluye.
            print(
                "  AVISO: habilitados en producción sin datos de estudio: "
                f"{sorted(pedidos_sin_datos)}"
            )

    return datos


def correr_cartera(
    datos: Dict[str, Tuple[pd.DataFrame, Dict[int, Optional[int]]]],
    params: ParametrosReplay,
) -> Tuple[List[Operacion], Dict[str, int]]:
    """Corre todos los símbolos y devuelve la cartera en orden cronológico.

    Args:
        datos: Velas y confluencias por símbolo.
        params: Parámetros de la simulación.

    Returns:
        Tupla ``(operaciones ordenadas por fecha de salida, contadores de
        señales omitidas por causa)``.
    """
    todas: List[Operacion] = []
    omitidas = {"regimen": 0, "enfriamiento": 0, "posicion_abierta": 0}

    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=CALENTAMIENTO,
        )
        todas.extend(resultado.operaciones)
        omitidas["regimen"] += resultado.senales_omitidas_por_regimen
        omitidas["enfriamiento"] += resultado.senales_omitidas_por_enfriamiento
        omitidas["posicion_abierta"] += (
            resultado.senales_omitidas_por_posicion_abierta
        )

    # El orden cronologico es por fecha de SALIDA: una perdida se siente cuando
    # se materializa, no cuando se abrio la posicion. Es el criterio del sobre
    # de dolor, y cambiarlo haria los numeros incomparables.
    todas.sort(key=lambda operacion: (operacion.fecha_salida, operacion.simbolo))
    return todas, omitidas


def caida_maxima_pct(operaciones: List[Operacion]) -> float:
    """Mayor retroceso de la curva de equidad, en fracción del patrimonio.

    Se divide por la EQUIDAD, no por el pico del P&L acumulado. Dividir por el
    pico del acumulado da porcentajes por encima del 100% cuando el pico era
    pequeño, que es el error que hizo falsa la primera versión del sobre de
    dolor.

    Args:
        operaciones: Operaciones YA ordenadas cronológicamente.

    Returns:
        La caída máxima como fracción positiva.
    """
    equidad = PATRIMONIO_INICIAL
    pico = PATRIMONIO_INICIAL
    peor = 0.0
    for operacion in operaciones:
        equidad += operacion.pnl
        pico = max(pico, equidad)
        peor = max(peor, (pico - equidad) / pico)
    return peor
