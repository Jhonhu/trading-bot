"""Reconciliación de las SEÑALES del libro sombra contra el gemelo (parte B).

La parte A (``reconciliacion_libro``) revisa cómo se RESOLVIÓ cada operación ya
registrada. Esta revisa si las operaciones que existen son las que el gemelo
del estudio habría tenido: misma vela de señal, misma referencia, mismo límite,
misma confluencia, mismos niveles. Y las que faltan: el gemelo dice "nace" con
el símbolo libre en el libro y el libro no la registró. Es la pregunta de marzo
de 2027 (CLAUDE.md, M-10): ¿producción reproduce al gemelo operación por
operación?

Criterios, acordados con el usuario el 26/10/2026
-------------------------------------------------
* Fechas exactas. Precios a 4 decimales, lo que guarda el libro.
* Confluencia exacta contra la VENTANA DEL BOT. Si difiere, se muestra con las
  dos ventanas: la del bot (6 M) y la historia completa del estudio.
* Stop y target exactos (±0,001) recalculados como producción, con la ventana
  de 6 M que tenía el bot. Aparte, su desviación contra el estudio (historia
  completa), marcada si pasa del 0,5%.
* El tamaño no se reconcilia.

Por qué la ventana se REGISTRA y no se reconstruye
--------------------------------------------------
El ATR y tres de los cinco indicadores son medias exponenciales: dependen de
dónde empieza el marco. Medido el 27/10/2026: empezar la ventana una sesión
más tarde mueve el stop hasta 0,0049 (CAT); en 5 de los 16 símbolos pasa de la
milésima. Y la caché del bot solo guarda el ÚLTIMO marco de cada clave, que se
renueva cada 4 horas. Desde el 27/10/2026 cada señal registra
``inicio_ventana`` y ``atr``; las nacidas antes no tienen veredicto exacto en
los niveles (:data:`NO_VERIFICABLE`). La confluencia no tiene ese problema en la
práctica: 0 de 112 cambios al correr la ventana hasta siete sesiones.

Por qué las velas se UNEN de varias fuentes
-------------------------------------------
El gemelo necesita la historia completa —los CSV del estudio, desde 2016— y las
velas recientes, que solo están en la caché del bot. Medido el 27/10/2026 en
8.570 fechas solapadas: el OHLC es idéntico. El volumen no: IB lo revisa los
últimos días (125 fechas, todas en la última semana del CSV; mediana 0%, peor
−4,74%), y en 84 velas revisadas la confluencia no cambió ninguna vez. En una
fecha repetida gana la fuente más nueva.

La regla de liberación
----------------------
El gemelo solo deja nacer una señal en una vela POSTERIOR a la salida de la
operación anterior del símbolo; una NO llenada no ocupa. El libro sigue esa
regla desde el 27/10/2026 (``ultima_salida_por_simbolo``). Aquí se aplica sobre
las operaciones del propio libro, que es lo que "con el símbolo libre en el
libro" quiere decir.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from src.analysis.panorama import calcular_niveles_mecanicos
from src.analysis.technical import calcular_atr
from src.backtest.libro_sombra import EstadoSombra, precio_limite_de_entrada
from src.backtest.reconciliacion_libro import SIN_EXPLICAR, TOLERANCIA_PRECIO
from src.backtest.replay import ParametrosReplay, calcular_niveles

NY = ZoneInfo("America/New_York")

# El arranque de `trading-bot.service` que cargó el método de vela cerrada: el
# paquete subió a las 04:49:06 UTC y el proceso arrancó a las 04:57:45 UTC del
# 27/10/2026, con md5 idéntico a `master` (comprobado el 27/10/2026). Antes de
# este instante las señales nacían con la vela de HOY a medias (M-45) y no se
# reconcilian: solo cuentan para saber si el símbolo estaba ocupado.
DESDE_UTC = "2026-10-27T04:57:45+00:00"

TOLERANCIA_NIVEL = 1e-3
TOLERANCIA_ATR_RELATIVA = 1e-9
DESVIACION_ESTUDIO = 0.005

VENTANA = "difiere la ventana: el bot mira 6 M y el estudio la historia completa (M-45)"
NO_VERIFICABLE = "nació sin inicio de ventana registrado: los niveles no tienen veredicto exacto"
METODO_ANTERIOR = "registrada con el método anterior (vela de hoy a medias): no se reconcilia"
MARCA_ESTUDIO = "se aparta del estudio más de 0,5%"
PENDIENTE = "la vela de señal no está cerrada en estos datos: confirmar con un respaldo más nuevo"

COLUMNAS = ("date", "open", "high", "low", "close", "volume")
OHLC = ("open", "high", "low", "close")


@dataclass(frozen=True)
class DiferenciaSenal:
    """Un campo, o una señal entera, en que el libro y el gemelo no coinciden."""

    simbolo: str
    fecha_senal: str
    campo: str
    libro: Any
    gemelo: Any
    causa: str
    detalle: str = ""


@dataclass
class ResultadoSenales:
    """Lo que encontró la reconciliación de un libro.

    Attributes:
        comparadas: Señales del método nuevo comparadas campo por campo.
        velas_revisadas: ``{simbolo: [fechas]}`` buscadas como señales perdidas.
        diferencias: Todo lo que no coincide, cada cosa con su causa.
        sin_velas: Símbolos que no se pudieron revisar.
        avisos: Problemas de los datos, no del libro.
    """

    comparadas: int = 0
    velas_revisadas: Dict[str, List[str]] = field(default_factory=dict)
    diferencias: List[DiferenciaSenal] = field(default_factory=list)
    sin_velas: List[str] = field(default_factory=list)
    avisos: List[str] = field(default_factory=list)

    @property
    def sin_explicar(self) -> int:
        """Cuántas diferencias son defectos hasta que se expliquen."""
        return sum(1 for d in self.diferencias if d.causa == SIN_EXPLICAR)


def _normalizar(marco: pd.DataFrame) -> pd.DataFrame:
    """Columnas de vela con la fecha como ``YYYY-MM-DD``."""
    normal = marco.loc[:, list(COLUMNAS)].copy()
    normal["date"] = pd.to_datetime(normal["date"]).dt.strftime("%Y-%m-%d")
    return normal.reset_index(drop=True)


def unir_velas(fuentes: Sequence[pd.DataFrame]) -> Tuple[pd.DataFrame, List[str]]:
    """Une velas CERRADAS de un símbolo, de la fuente más vieja a la más nueva.

    En una fecha repetida gana la más nueva: IB revisa el volumen de los
    últimos días, y la fuente nueva lo trae revisado. El OHLC de una fecha
    repetida tiene que coincidir; si no, se avisa, porque entonces las fuentes
    no describen el mismo mercado.

    Args:
        fuentes: Marcos con velas ya cerradas, en orden de antigüedad.

    Returns:
        ``(velas unidas y ordenadas, avisos)``. Un aviso de "hueco" significa
        que una fuente empieza después de donde acaba lo anterior: sin solape no
        se sabe si falta una sesión entre las dos.
    """
    unidas: Optional[pd.DataFrame] = None
    avisos: List[str] = []
    for fuente in fuentes:
        nueva = _normalizar(fuente)
        if nueva.empty:
            continue
        if unidas is None:
            unidas = nueva
            continue
        if nueva["date"].iloc[0] > unidas["date"].iloc[-1]:
            avisos.append(
                f"hueco: una fuente empieza el {nueva['date'].iloc[0]} y lo anterior "
                f"acaba el {unidas['date'].iloc[-1]}, sin solape"
            )
        previas = unidas.set_index("date")
        for fila in nueva.itertuples(index=False):
            if fila.date in previas.index:
                vieja = previas.loc[fila.date]
                if any(abs(float(vieja[c]) - float(getattr(fila, c))) > 1e-9 for c in OHLC):
                    avisos.append(f"OHLC distinto entre fuentes el {fila.date}")
        unidas = (
            pd.concat([unidas[~unidas["date"].isin(nueva["date"])], nueva])
            .sort_values("date")
            .reset_index(drop=True)
        )
    if unidas is None:
        return pd.DataFrame(columns=list(COLUMNAS)), avisos
    return unidas, avisos


def _instante(instante_utc: str) -> datetime:
    return datetime.fromisoformat(str(instante_utc).replace("Z", "+00:00"))


def fecha_de_mercado(instante_utc: str) -> str:
    """Fecha de Nueva York de un instante ISO."""
    return _instante(instante_utc).astimezone(NY).date().isoformat()


def _ultima_sesion_antes(sesiones: Sequence[str], fecha: str) -> Optional[str]:
    anteriores = [s for s in sesiones if s < fecha]
    return anteriores[-1] if anteriores else None


def _atr(marco: pd.DataFrame, periodo: int) -> Optional[float]:
    serie = calcular_atr(marco, periodo)
    valor = float(serie.iloc[-1]) if len(serie) else float("nan")
    return None if valor != valor or valor <= 0 else valor  # (valor != valor) descarta NaN


def _confluencia(analizador: Any, simbolo: str, marco: pd.DataFrame) -> Optional[int]:
    analisis = analizador.analizar(simbolo, marco)
    return None if analisis is None else int(analisis.indicadores_alcistas)


def _niveles_de_produccion(precio: float, atr: float, limites: Mapping[str, Any]) -> Tuple[float, float]:
    """Los niveles como los calcula ``SwingTradingStrategy._niveles_mecanicos``."""
    return calcular_niveles_mecanicos(
        precio_entrada=precio,
        atr=atr,
        multiplo_atr=float(limites["atr_stop_multiple"]),
        distancia_minima_pct=float(limites["min_stop_distance_pct"]),
        distancia_maxima_pct=float(limites["max_stop_distance_pct"]),
        ratio_riesgo_beneficio=float(limites["min_risk_reward_ratio"]),
    )


def ocupado_segun_el_gemelo(
    operaciones: Iterable[Mapping[str, Any]], simbolo: str, fecha: str
) -> Optional[str]:
    """¿Estaba el símbolo ocupado en esa vela, con la regla de liberación del gemelo?

    Ocupa una operación del libro nacida ANTES de la vela que llenó y no salió
    antes de ella (la vela de salida todavía cuenta como ocupada), o que sigue
    pendiente. Una NO llenada no ocupa.

    Returns:
        Por qué está ocupado, o ``None`` si estaba libre.
    """
    for op in operaciones:
        if op["simbolo"] != simbolo or op["fecha_senal"] >= fecha:
            continue
        estado = op.get("estado")
        if estado == EstadoSombra.PENDIENTE.value:
            return f"ocupado: la del {op['fecha_senal']} sigue pendiente de llenado"
        if estado in (EstadoSombra.ABIERTA.value, EstadoSombra.CERRADA.value):
            cierre = op.get("fecha_cierre")
            if cierre is None:
                return f"ocupado: la del {op['fecha_senal']} sigue abierta"
            if fecha <= cierre:
                return f"ocupado: la del {op['fecha_senal']} salió el {cierre}"
    return None


def bloqueo_del_gemelo(
    operaciones: Sequence[Mapping[str, Any]],
    simbolo: str,
    fecha: str,
    sesiones: Sequence[str],
    regimen: Optional[Mapping[str, bool]] = None,
    enfriamiento: int = 0,
) -> Optional[str]:
    """¿Qué impide al gemelo dar señal en esa vela, aunque califique?

    Ocupación (:func:`ocupado_segun_el_gemelo`) siempre. Con ``regimen``, el de
    la variante: el de la vela de SEÑAL, y una fecha sin media no autoriza —el
    estudio la deja fuera de ``fechas_permitidas``—. Con ``enfriamiento``, el de
    ``repetir_senales``: tras una salida por STOP en la vela X, la señal puede
    ser la X + 1 + ``enfriamiento`` como pronto. Salir por target no enfría.

    Args:
        operaciones: Operaciones del libro, del símbolo o todas.
        simbolo: Ticker.
        fecha: Vela de señal.
        sesiones: Calendario de velas del símbolo, en orden.
        regimen: ``{fecha: alcista}`` del índice (``regimen_por_fecha``).
        enfriamiento: Sesiones de enfriamiento tras stop; 0 no enfría.

    Returns:
        Por qué no nace, o ``None`` si el gemelo la deja nacer.
    """
    ocupado = ocupado_segun_el_gemelo(operaciones, simbolo, fecha)
    if ocupado is not None:
        return ocupado
    if regimen is not None:
        alcista = regimen.get(fecha)
        if alcista is None:
            return f"régimen desconocido el {fecha}"
        if not alcista:
            return f"régimen bajista el {fecha} (índice bajo su media)"
    if enfriamiento > 0:
        stops = [op["fecha_cierre"] for op in operaciones
                 if op["simbolo"] == simbolo and op.get("motivo_cierre") == "stop"
                 and op.get("fecha_cierre") and op["fecha_cierre"] < fecha]
        if stops:
            salida = max(stops)
            transcurridas = sum(1 for s in sesiones if salida < s <= fecha)
            if transcurridas <= enfriamiento:
                return (f"enfriando: {transcurridas} sesiones desde el stop del {salida} "
                        f"(la señal puede ser la {enfriamiento + 1}.ª)")
    return None


def reconciliar_senales(
    operaciones: Sequence[Mapping[str, Any]],
    velas: Mapping[str, pd.DataFrame],
    analizador_para: Callable[[str], Any],
    limites: Mapping[str, Any],
    params_gemelo: ParametrosReplay,
    margen_entrada: float,
    vigilados: Optional[Iterable[str]] = None,
    inicio_aproximado: Optional[Mapping[str, str]] = None,
    evaluadas_hasta: Optional[Mapping[str, str]] = None,
    desde_utc: str = DESDE_UTC,
    regimen: Optional[Mapping[str, bool]] = None,
    enfriamiento: int = 0,
) -> ResultadoSenales:
    """Reconcilia las señales de un libro contra el gemelo.

    Args:
        operaciones: Las operaciones del libro, tal como están en el archivo.
        velas: Velas CERRADAS unidas por símbolo (:func:`unir_velas`), con la
            historia completa del estudio delante.
        analizador_para: Devuelve el analizador técnico de producción de un
            símbolo.
        limites: Bloque ``stop_and_target`` de ``risk_config.yaml``.
        params_gemelo: Reglas del gemelo (``parametros_gemelo``).
        margen_entrada: ``entry_limit_slippage_delayed_pct``.
        vigilados: Símbolos en que buscar señales perdidas. ``None`` no las
            busca: así corre la variante, cuyo gemelo necesitaría además el
            régimen y el enfriamiento.
        inicio_aproximado: ``{simbolo: fecha}`` donde empieza el marco de 6 M del
            respaldo. Hace de ventana del bot cuando no hay una registrada: es
            más tardía que la real, y solo sirve para la confluencia, que no lo
            nota (0 de 112).
        evaluadas_hasta: ``{simbolo: fecha}`` de mercado en que el bot guardó
            por última vez su marco de 6 M: prueba que ese día corrió, y con él
            evaluó todas las velas ANTERIORES. Sin ella se usa la cota prudente
            —hasta la penúltima vela cerrada—, que se queda un día corta: la
            caché solo se guarda en sesión, así que la vela de hoy nunca
            aparece cerrada aunque el bot ya haya evaluado la de ayer.
        desde_utc: Corte del método de vela cerrada.
        regimen: ``{fecha: alcista}`` del índice, para el gemelo de la
            VARIANTE. ``None`` es el gemelo del libro base.
        enfriamiento: Sesiones de enfriamiento tras stop de la variante.

    Returns:
        El resultado, con cada diferencia y su causa.
    """
    resultado = ResultadoSenales()
    aproximado = dict(inicio_aproximado or {})
    minima = int(params_gemelo.confluencia_minima)
    corte = fecha_de_mercado(desde_utc)
    # Comparando instantes, no cadenas: "...Z" y "...+00:00" ordenan distinto.
    nuevas = [op for op in operaciones if _instante(op["senal_utc"]) >= _instante(desde_utc)]
    viejas = {(op["simbolo"], op["fecha_senal"]) for op in operaciones
              if _instante(op["senal_utc"]) < _instante(desde_utc)}
    buscar = None if vigilados is None else frozenset(vigilados)

    simbolos = sorted((buscar or frozenset()) | {op["simbolo"] for op in nuevas})
    for simbolo in simbolos:
        if simbolo not in velas or velas[simbolo].empty:
            resultado.sin_velas.append(simbolo)
            continue
        marco = _normalizar(velas[simbolo])
        sesiones = list(marco["date"])
        analizador = analizador_para(simbolo)
        del_simbolo = [op for op in operaciones if op["simbolo"] == simbolo]

        def gemelo_en(fecha: str) -> Tuple[Optional[int], Optional[float]]:
            """Confluencia y ATR con la historia completa, hasta la vela incluida."""
            hasta = marco[marco["date"] <= fecha].reset_index(drop=True)
            return _confluencia(analizador, simbolo, hasta), _atr(hasta, params_gemelo.periodo_atr)

        def ventana_del_bot(fecha: str, inicio: Optional[str]) -> Optional[pd.DataFrame]:
            if inicio is None:
                return None
            return marco[(marco["date"] >= inicio) & (marco["date"] <= fecha)].reset_index(drop=True)

        # --- Señales del método nuevo: campo por campo ----------------------
        registradas: Dict[str, Mapping[str, Any]] = {}
        for op in (o for o in nuevas if o["simbolo"] == simbolo):
            registradas[op["fecha_senal"]] = op
            resultado.comparadas += 1
            resultado.diferencias += _comparar_campos(
                op, marco, sesiones, analizador, limites, params_gemelo, margen_entrada,
                minima, del_simbolo, gemelo_en, ventana_del_bot, aproximado.get(simbolo),
                regimen, enfriamiento,
            )

        # --- Señales perdidas -----------------------------------------------
        if buscar is None or simbolo not in buscar:
            continue
        primera = _ultima_sesion_antes(sesiones, corte)
        hasta = (evaluadas_hasta or {}).get(simbolo)
        if hasta is not None:
            revisables = [s for s in sesiones if primera is not None and primera <= s < hasta]
        else:
            # La última cerrada no: el bot la evalúa durante la sesión
            # SIGUIENTE, y sin más datos no se sabe si ya corrió.
            revisables = [s for s in sesiones[:-1] if primera is not None and s >= primera]
        resultado.velas_revisadas[simbolo] = revisables
        for fecha in revisables:
            if fecha in registradas:
                continue
            confluencia, atr = gemelo_en(fecha)
            if confluencia is None or confluencia < minima or atr is None:
                continue
            if bloqueo_del_gemelo(del_simbolo, simbolo, fecha, sesiones, regimen,
                                  enfriamiento) is not None:
                continue
            if (simbolo, fecha) in viejas:
                resultado.diferencias.append(DiferenciaSenal(
                    simbolo, fecha, "señal", "registrada antes del corte", f"nace (confluencia {confluencia})",
                    METODO_ANTERIOR))
                continue
            ventana = ventana_del_bot(fecha, aproximado.get(simbolo))
            de_la_ventana = None if ventana is None else _confluencia(analizador, simbolo, ventana)
            causa = VENTANA if de_la_ventana is not None and de_la_ventana < minima else SIN_EXPLICAR
            resultado.diferencias.append(DiferenciaSenal(
                simbolo, fecha, "señal", "no nació", f"nace (confluencia {confluencia})", causa,
                f"6 M (aprox.): {de_la_ventana}, completa: {confluencia}. Si sigue sin explicar, "
                "mirar en el log si el riesgo la bloqueó o si el panorama no corrió esa sesión."))
    return resultado


def _comparar_campos(
    op: Mapping[str, Any],
    marco: pd.DataFrame,
    sesiones: Sequence[str],
    analizador: Any,
    limites: Mapping[str, Any],
    params_gemelo: ParametrosReplay,
    margen_entrada: float,
    minima: int,
    del_simbolo: Sequence[Mapping[str, Any]],
    gemelo_en: Callable[[str], Tuple[Optional[int], Optional[float]]],
    ventana_del_bot: Callable[[str, Optional[str]], Optional[pd.DataFrame]],
    inicio_aproximado: Optional[str],
    regimen: Optional[Mapping[str, bool]] = None,
    enfriamiento: int = 0,
) -> List[DiferenciaSenal]:
    """Las diferencias de UNA señal del método nuevo contra el gemelo."""
    simbolo, fecha = op["simbolo"], op["fecha_senal"]
    diferencias: List[DiferenciaSenal] = []

    def anotar(campo: str, libro: Any, gemelo: Any, causa: str = SIN_EXPLICAR, detalle: str = "") -> None:
        diferencias.append(DiferenciaSenal(simbolo, fecha, campo, libro, gemelo, causa, detalle))

    if fecha not in sesiones:
        if not sesiones or fecha > sesiones[-1]:
            anotar("fecha_senal", fecha, f"última cerrada {sesiones[-1] if sesiones else '-'}", PENDIENTE)
        else:
            anotar("fecha_senal", fecha, "no es una sesión de los datos")
        return diferencias

    esperada = _ultima_sesion_antes(sesiones, fecha_de_mercado(str(op["senal_utc"])))
    if esperada != fecha:
        anotar("fecha_senal", fecha, esperada, detalle=f"registrada el {fecha_de_mercado(str(op['senal_utc']))}")

    cierre = float(marco.loc[marco["date"] == fecha, "close"].iloc[0])
    if abs(float(op["precio_referencia"]) - round(cierre, 4)) > TOLERANCIA_PRECIO:
        anotar("precio_referencia", op["precio_referencia"], round(cierre, 4))
    limite = round(precio_limite_de_entrada(cierre, margen_entrada), 4)
    if abs(float(op["precio_limite"]) - limite) > TOLERANCIA_PRECIO:
        anotar("precio_limite", op["precio_limite"], limite)

    confluencia_completa, atr_completo = gemelo_en(fecha)
    inicio = op.get("inicio_ventana")
    exacta = inicio is not None
    ventana = ventana_del_bot(fecha, inicio if exacta else inicio_aproximado)
    if exacta and (ventana is None or ventana.empty or ventana["date"].iloc[0] != inicio):
        anotar("inicio_ventana", inicio, "esa fecha no está en las velas")
        ventana = None

    confluencia_bot = None if ventana is None else _confluencia(analizador, simbolo, ventana)
    if confluencia_bot is not None and confluencia_bot != int(op["confluencia"]):
        anotar("confluencia", op["confluencia"], confluencia_bot,
               detalle=f"6 M{'' if exacta else ' (aprox.)'}: {confluencia_bot}, completa: {confluencia_completa}")

    # --- ¿La habría tenido el gemelo? ---------------------------------------
    bloqueo = bloqueo_del_gemelo(del_simbolo, simbolo, fecha, sesiones, regimen, enfriamiento)
    if bloqueo is not None:
        anotar("señal", "nace", bloqueo)
    elif confluencia_completa is None or confluencia_completa < minima:
        causa = VENTANA if confluencia_bot is not None and confluencia_bot >= minima else SIN_EXPLICAR
        anotar("señal", "nace", f"no nace (confluencia {confluencia_completa})", causa,
               f"6 M: {confluencia_bot}, completa: {confluencia_completa}")

    # --- Niveles como producción, con la ventana registrada -----------------
    periodo = int(limites["atr_period"])
    if not exacta:
        anotar("niveles", f"{op['stop']} / {op['target']}", "sin ventana registrada", NO_VERIFICABLE)
    elif ventana is not None:
        atr_bot = _atr(ventana, periodo)
        registrado = op.get("atr")
        if atr_bot is not None and registrado is not None and (
            abs(float(registrado) - atr_bot) > TOLERANCIA_ATR_RELATIVA * atr_bot
        ):
            anotar("atr", registrado, atr_bot)
        if atr_bot is not None:
            stop, target = _niveles_de_produccion(cierre, atr_bot, limites)
            if abs(float(op["stop"]) - stop) > TOLERANCIA_NIVEL:
                anotar("stop", op["stop"], round(stop, 4))
            if abs(float(op["target"]) - target) > TOLERANCIA_NIVEL:
                anotar("target", op["target"], round(target, 4))

    # --- Desviación contra el estudio (historia completa) -------------------
    if atr_completo is not None:
        stop_estudio, target_estudio = calcular_niveles(cierre, atr_completo, params_gemelo)
        for campo, del_libro, del_estudio in (("stop", op["stop"], stop_estudio),
                                              ("target", op["target"], target_estudio)):
            desviacion = abs(float(del_libro) - del_estudio) / del_estudio
            if desviacion > DESVIACION_ESTUDIO:
                anotar(campo, del_libro, round(del_estudio, 4), MARCA_ESTUDIO, f"{desviacion:.2%}")
    return diferencias
