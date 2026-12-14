#!/usr/bin/env python3
"""Reporta el libro sombra, aplicando costes y el tope de posiciones.

El libro guarda **hechos crudos**: señal, límite, si llenó, y qué la cerró. Los
costes y el tope de 8 posiciones se aplican AQUÍ, no al registrar, porque son las
dos preguntas que no tienen una única respuesta correcta:

* Sin tope se mide la ventaja de la regla; con tope, lo que el bot habría hecho.
* Sin costes se mide la señal; con costes, el resultado.

Del registro crudo se derivan las cuatro lecturas. Del registro ya filtrado no se
recuperaría ninguna.

La comparación de referencia es el estudio con R:B 4.0 y modelo de llenado:
**27,6% de acierto y 1.251 operaciones** (M-67; hasta el 28/10/2026 decía el
24,6% del walk-forward anterior al 13/10). Si el libro converge hacia esas proporciones,
la regla se sostiene fuera del backtest. Si no, el backtest estaba contando una
historia que los datos nuevos no cuentan.

El P&L de esa validación se RETIRÓ el 11/10/2026, y por eso no se cita aquí: los
conteos y las tasas de acierto reproducían dentro del 1%, pero los dólares no
—con R:B 4.0 salían 5,2 veces menores, y con R:B 1,5 cambiaban de signo— y la
causa no se identificó. Enfrentar dólares contra una cifra que no reproduce daría
una falsa confirmación o una falsa alarma.

Uso:
    python scripts/reportar_libro_sombra.py state/libro_sombra.json
    python scripts/reportar_libro_sombra.py state/libro_sombra.json --tope 8
    python scripts/reportar_libro_sombra.py state/libro_sombra_variante.json         --desde 2026-10-09
    python scripts/reportar_libro_sombra.py state/libro_sombra.json         --sin-fuera-de-banda

``--sin-fuera-de-banda`` quita de las estadísticas las operaciones cuyo llenado
quedó a menos del suelo de distancia del stop (ver `nacidas_fuera_de_banda`).
Es la tercera lente del mismo registro crudo, junto al tope y la ventana: sin el
flag se mide **lo que el bot hizo**; con él, **la estrategia sin las entradas
que no debieron existir**. Las dos son legítimas y el script no elige.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# Comisión por acción de IBKR, de los dos lados de la operación. Es el mismo
# número que usó la validación walk-forward; cambiarlo aquí sin cambiarlo allá
# haría que las dos cifras dejaran de ser comparables.
COMISION_POR_ACCION = 0.005
COMISION_MINIMA = 1.0

# Deslizamiento de la salida por stop, en fracción. Un stop se convierte en orden
# a mercado al tocarse y no garantiza precio.
DESLIZAMIENTO_STOP_PCT = 0.001


def cargar(ruta: Path) -> List[Dict[str, Any]]:
    """Lee las operaciones del archivo del libro.

    Args:
        ruta: Ruta al ``libro_sombra.json``.

    Returns:
        Lista de operaciones crudas.

    Raises:
        SystemExit: Si el archivo no existe o no se puede leer.
    """
    if not ruta.exists():
        print(f"No existe {ruta}. El libro todavía no ha registrado nada.")
        raise SystemExit(1)
    try:
        return json.loads(ruta.read_text(encoding="utf-8")).get("operaciones", [])
    except (json.JSONDecodeError, OSError) as error:
        print(f"No se pudo leer {ruta}: {error}")
        raise SystemExit(1)


def desde_fecha(
    operaciones: List[Dict[str, Any]], desde: Optional[str]
) -> List[Dict[str, Any]]:
    """Deja solo las operaciones nacidas en o después de ``desde``.

    Existe por el arranque en frío, detectado el 12/10/2026 al enfrentar los dos
    libros. El antiapilamiento mira las vivas **del propio libro**, así que un
    libro nuevo registra símbolos que el otro ya sostiene: el 09/10 la variante
    nació en XOM, MSFT y DIS porque su libro estaba vacío, mientras la base las
    saltaba por tenerlas abiertas desde el 02/10. Mismos símbolos, entradas de
    fechas distintas, resultados que no se pueden enfrentar.

    Acotar los dos libros a la misma fecha de inicio los vuelve comparables sin
    descartar nada del archivo: la fecha de señal ya está en el registro crudo.

    El filtro se aplica ANTES del tope, y tiene un coste que conviene saber: las
    operaciones anteriores a la ventana ocupaban plaza de verdad, así que un tope
    simulado sobre la ventana sola subestima la presión por plazas. Se acepta
    porque esas operaciones son justo las que no son comparables, y porque el
    reporte se lee sin tope por defecto.

    Una operación sin ``fecha_senal`` queda FUERA de cualquier ventana. Es un
    registro malformado y no hay manera de situarlo en el tiempo; incluirlo
    metería en la ventana algo de fecha desconocida.

    Args:
        operaciones: Operaciones crudas.
        desde: Fecha ``YYYY-MM-DD``, o ``None`` para no filtrar.

    Returns:
        Las operaciones cuya ``fecha_senal`` cae en o después de ``desde``.
    """
    if not desde:
        return list(operaciones)
    return [
        operacion
        for operacion in operaciones
        if str(operacion.get("fecha_senal", "")) >= desde
    ]


# Tolerancia para decidir si un llenado cayo EN el limite. Los dos precios se
# guardan redondeados a 4 decimales, asi que esto es cien veces mas estrecho que
# la precision almacenada: no puede absorber una diferencia real, solo el ruido
# de coma flotante si algun dia cambia el redondeo.
TOLERANCIA_LLENADO = 1e-6


# Suelo de la banda del stop, de `stop_and_target.min_stop_distance_pct` en
# config/risk_config.yaml. Va copiado AQUI y no leido del YAML a proposito: este
# script no importa `yaml` ni `pandas`, y por eso corre con `python3` a secas en
# el droplet. Leerlo obligaria al interprete del venv y rompria el comando que
# se usa a diario. La copia la ata `tests/test_reportar_libro_sombra.py`.
SUELO_DISTANCIA_STOP = 0.015

# Acierto de referencia, de `dolor_esperado.win_rate_esperado` en
# config/risk_config.yaml (M-67: 24 símbolos, 10 años, con modelo de llenado).
# Copiado por la misma razón que el suelo, y atado por la misma prueba. Hasta el
# 28/10/2026 el mensaje decía "24,6%", del walk-forward anterior al 13/10.
ACIERTO_DE_REFERENCIA = 0.276


def esta_fuera_de_banda(operacion: Dict[str, Any]) -> bool:
    """``True`` si el llenado quedó a menos del suelo de distancia del stop.

    Existe como predicado aparte **para poder excluir sin claves**. Filtrar por
    ``(simbolo, fecha_senal)`` parecía suficiente —el antiapilamiento hace que
    ese par sea casi único— pero "casi" no basta cuando el filtro decide qué
    entra en una medición. Con el predicado, la exclusión compara la operación
    consigo misma y la pregunta no se plantea.

    Args:
        operacion: Operación cruda.

    Returns:
        ``True`` si nació fuera de banda. ``False`` si está en banda, o si no
        llenó: sin precio pagado no hay margen que comprobar.
    """
    llenado = operacion.get("precio_llenado")
    stop = operacion.get("stop")
    if llenado is None or stop is None:
        return False
    llenado, stop = float(llenado), float(stop)
    if llenado <= 0:
        return False
    return (llenado - stop) / llenado < SUELO_DISTANCIA_STOP


def nacidas_fuera_de_banda(
    operaciones: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Operaciones cuyo llenado quedó a menos del suelo de distancia del stop.

    **El defecto que detecta, medido el 20/10/2026.** El validador comprueba que
    el stop esté entre el 1,5% y el 8% **de la referencia**, y aprueba. Pero el
    llenado puede llegar muy por debajo del límite —un hueco a la baja en la
    apertura— y entonces la distancia real del precio PAGADO al stop queda fuera
    de esa banda, porque **el stop no se mueve**.

    Contraintuitivo, y por eso no se vio antes: un llenado más bajo parece mejor
    precio, pero el stop está ABAJO, así que llenar más abajo **acerca** al stop.

    El caso: NVDA 14/10/2026, referencia 226,03, límite 227,3862, llenado
    **215,30** (−5,32%), stop 214,8462. Margen real **0,21%**, siete veces bajo
    el suelo. Cerró por stop en **una sesión** perdiendo 176,53 — y el suelo
    existe justo porque *"por debajo se ejecutaría por ruido"*.

    **Solo se comprueba el suelo, NO el techo.** Un llenado en el límite con el
    stop en su distancia máxima da `(0,006 + 0,08) / 1,006 = 8,55%`, por encima
    del 8% y **perfectamente legítimo**: es el margen del límite sumándose a la
    distancia. Avisar de eso sería gritar en el caso normal.

    **El daño no es la pérdida** —176 dólares contra un presupuesto de 4.878—
    sino que contamina la muestra: aporta una derrota a la tasa de acierto y un
    `stop` al reparto de cierres cuando es una entrada que no debió existir, y
    gasta una plaza y la capacidad de no-apilamiento del símbolo.

    Args:
        operaciones: Operaciones crudas, llenadas o no.

    Returns:
        Lista de las que nacieron fuera de banda, cada una con las claves
        ``simbolo``, ``fecha_senal``, ``margen`` y ``vs_limite`` ya calculadas.
    """
    fuera: List[Dict[str, Any]] = []

    for operacion in operaciones:
        if not esta_fuera_de_banda(operacion):
            continue
        llenado = float(operacion["precio_llenado"])
        stop = float(operacion["stop"])
        limite = operacion.get("precio_limite")
        margen = (llenado - stop) / llenado

        fuera.append(
            {
                "simbolo": operacion.get("simbolo", "?"),
                "fecha_senal": operacion.get("fecha_senal", "?"),
                "margen": margen,
                "vs_limite": (
                    (llenado - float(limite)) / float(limite)
                    if limite
                    else None
                ),
            }
        )

    return fuera


def reparto_de_llenados(operaciones: List[Dict[str, Any]]) -> Dict[str, int]:
    """Clasifica cada llenado segun si cayo EN el limite o por debajo.

    **Por qué esta cifra importa aparte de la tasa de llenado.**
    ``resolver_llenado`` devuelve el precio límite exacto SOLO cuando la sesión
    abrió por encima del límite y bajó a tocarlo; si abre por debajo, llena en la
    apertura, que es mejor. Así que *llenado = límite* **es el peor caso
    posible**, y contar cuántas veces ocurre mide la FRECUENCIA con la que el
    techo de riesgo hace falta — no solo su magnitud.

    Medido el 15/10/2026: pasó en **3 de 5** llenados de la variante. Con esa
    muestra no es una tasa, pero establece que el peor llenado es un camino
    frecuente y no un extremo. Tiene sentido estructural: el límite está 0,6%
    sobre la referencia y un símbolo que califica con 3/5 indicadores alcistas
    tiende a abrir arriba.

    **Es la única cifra de este reporte que no necesita 30 operaciones
    cerradas**, porque es mecánica de llenado y no una ventaja de P&L.

    Args:
        operaciones: Operaciones crudas, llenadas o no.

    Returns:
        Mapa con ``en_el_limite``, ``mejor_que_el_limite`` e ``imposibles``.
    """
    reparto = {"en_el_limite": 0, "mejor_que_el_limite": 0, "imposibles": 0}

    for operacion in operaciones:
        llenado = operacion.get("precio_llenado")
        limite = operacion.get("precio_limite")
        if llenado is None or limite is None:
            continue
        llenado, limite = float(llenado), float(limite)

        if llenado > limite + TOLERANCIA_LLENADO:
            # IMPOSIBLE: una limite de compra se ejecuta a su precio o mejor.
            # Si aparece, el registro esta corrupto o `resolver_llenado` cambio,
            # y callarlo dejaria la cifra del peor caso subestimada en silencio.
            reparto["imposibles"] += 1
        elif llenado >= limite - TOLERANCIA_LLENADO:
            reparto["en_el_limite"] += 1
        else:
            reparto["mejor_que_el_limite"] += 1

    return reparto


def comision(cantidad: int) -> float:
    """Comisión de un lado de la operación.

    Args:
        cantidad: Acciones.

    Returns:
        Comisión en dólares.
    """
    return max(COMISION_MINIMA, cantidad * COMISION_POR_ACCION)


def pnl_neto(operacion: Dict[str, Any]) -> Optional[float]:
    """Resultado de una operación con comisión y deslizamiento aplicados.

    Args:
        operacion: Operación cruda del libro.

    Returns:
        El resultado neto, o ``None`` si no llegó a cerrarse.
    """
    entrada = operacion.get("precio_llenado")
    salida = operacion.get("precio_cierre")
    cantidad = int(operacion.get("cantidad") or 0)
    if entrada is None or salida is None or cantidad <= 0:
        return None

    # El deslizamiento se cobra SOLO en las salidas por stop. El target es una
    # orden límite: se ejecuta a su precio o mejor, nunca peor. Cobrarlo en ambas
    # inflaría el coste al doble, que es el error que ya se cometió una vez al
    # estimar el precio del dato diferido.
    if operacion.get("motivo_cierre") == "stop":
        salida = salida * (1.0 - DESLIZAMIENTO_STOP_PCT)

    bruto = (salida - entrada) * cantidad
    return bruto - comision(cantidad) * 2


def aplicar_tope(
    operaciones: List[Dict[str, Any]], tope: Optional[int]
) -> List[Dict[str, Any]]:
    """Descarta las operaciones que el tope de posiciones habría rechazado.

    Simula el tope en orden cronológico de llenado: una operación solo entra si
    en ese momento había menos de ``tope`` posiciones abiertas. Es una
    aproximación —no reproduce el reductor por correlación ni los frenos de
    pérdida— pero contesta la pregunta que importa: cuántas señales se habrían
    quedado fuera por falta de sitio.

    Args:
        operaciones: Operaciones crudas, cualquier orden.
        tope: Máximo de posiciones simultáneas. ``None`` no aplica tope.

    Returns:
        Las operaciones admitidas.
    """
    if not tope or tope <= 0:
        return operaciones

    llenadas = sorted(
        (o for o in operaciones if o.get("fecha_llenado")),
        key=lambda o: str(o["fecha_llenado"]),
    )
    sin_llenar = [o for o in operaciones if not o.get("fecha_llenado")]

    admitidas: List[Dict[str, Any]] = []
    abiertas: List[str] = []  # fechas de cierre de las que siguen abiertas

    for operacion in llenadas:
        apertura = str(operacion["fecha_llenado"])
        abiertas = [cierre for cierre in abiertas if cierre > apertura]
        if len(abiertas) >= tope:
            continue
        admitidas.append(operacion)
        # Una operación sin cierre sigue ocupando sitio indefinidamente.
        abiertas.append(str(operacion.get("fecha_cierre") or "9999-12-31"))

    return admitidas + sin_llenar


def reportar(
    operaciones: List[Dict[str, Any]],
    tope: Optional[int],
    desde: Optional[str] = None,
    sin_fuera_de_banda: bool = False,
) -> None:
    """Imprime el reporte del libro.

    Args:
        operaciones: Operaciones crudas, YA acotadas por ``desde_fecha``.
        tope: Tope de posiciones a simular, o ``None``.
        desde: La ventana que se aplicó, solo para declararla en la cabecera. No
            filtra nada aquí: quien imprime no debe poder discrepar de quien
            filtró.
        sin_fuera_de_banda: Si es ``True``, las operaciones que nacieron fuera
            de la banda del stop **no cuentan en las estadísticas**. Sigue
            diciendo cuántas quitó: un filtro que no se anuncia esconde lo que
            excluye.
    """
    filtradas = aplicar_tope(operaciones, tope)
    descartadas = len(operaciones) - len(filtradas)

    # El orden importa y es DISTINTO del de `--desde`, a proposito. Estas
    # operaciones ocuparon plaza de verdad, asi que se excluyen DESPUES del
    # tope: el tope las cuenta -que es lo cierto- y las estadisticas no -que es
    # lo que se quiere-. `--desde` filtra antes y por eso subestima la presion
    # por plazas; aqui no hace falta ese compromiso.
    excluidas_por_banda = 0
    if sin_fuera_de_banda:
        antes = len(filtradas)
        filtradas = [o for o in filtradas if not esta_fuera_de_banda(o)]
        excluidas_por_banda = antes - len(filtradas)

    estados: Dict[str, int] = {}
    motivos: Dict[str, int] = {}
    bruto = neto = riesgo = 0.0
    sostenimientos: List[int] = []
    peor = 0.0

    for operacion in filtradas:
        estados[str(operacion.get("estado"))] = estados.get(str(operacion.get("estado")), 0) + 1
        if operacion.get("motivo_cierre"):
            clave = str(operacion["motivo_cierre"])
            motivos[clave] = motivos.get(clave, 0) + 1

        if operacion.get("pnl_bruto") is not None:
            bruto += float(operacion["pnl_bruto"])
        resultado = pnl_neto(operacion)
        if resultado is not None:
            neto += resultado
            peor = min(peor, resultado)
        if operacion.get("precio_llenado") is not None:
            riesgo += (float(operacion["precio_llenado"]) - float(operacion["stop"])) * int(
                operacion["cantidad"]
            )
        if operacion.get("velas_sostenida") is not None:
            sostenimientos.append(int(operacion["velas_sostenida"]))

    print("=" * 72)
    print("LIBRO SOMBRA — qué habría hecho el camino mecánico")
    print("=" * 72)
    if tope:
        print(f"Tope de {tope} posiciones simultáneas SIMULADO.")
        print(f"Señales descartadas por falta de sitio: {descartadas}")
    else:
        print("SIN tope de posiciones: mide la ventaja de la regla, no la del bot.")
    if desde:
        print(f"VENTANA: solo señales nacidas desde {desde}.")
    if sin_fuera_de_banda:
        print(f"SIN LAS QUE NACIERON FUERA DE BANDA: {excluidas_por_banda} "
              f"excluidas de las estadísticas.")
        print("  Mide la estrategia sin las entradas que no debieron existir.")
        print("  Ocuparon plaza igual, así que el tope sí las contó.")
    print()

    print(f"Operaciones registradas: {len(filtradas)}")
    for estado, cuantas in sorted(estados.items()):
        print(f"  {estado:>18}: {cuantas}")

    decididas = sum(
        estados.get(e, 0) for e in ("abierta", "cerrada", "no_llenada")
    )
    if decididas:
        llenadas = estados.get("abierta", 0) + estados.get("cerrada", 0)
        print(f"\nTasa de llenado: {llenadas / decididas:.1%} ({llenadas} de {decididas})")
        print("  Referencia: el 36,4% de las recomendaciones del lunes no llenarían.")

        reparto = reparto_de_llenados(filtradas)
        total_clasificados = reparto["en_el_limite"] + reparto["mejor_que_el_limite"]
        if total_clasificados:
            peor = reparto["en_el_limite"]
            print(f"  en el límite exacto: {peor} "
                  f"({peor / total_clasificados:.0%}) — el PEOR llenado: la "
                  f"sesión abrió arriba y bajó a tocarlo")
            print(f"  mejor que el límite: {reparto['mejor_que_el_limite']} — "
                  f"abrió por debajo")
            print("  Esta es la ÚNICA cifra del reporte que no necesita 30")
            print("  cerradas: mide cada cuánto el techo de riesgo hace falta.")
        fuera_de_banda = nacidas_fuera_de_banda(filtradas)
        if fuera_de_banda and not sin_fuera_de_banda:
            print()
            print(f"  ⚠ {len(fuera_de_banda)} NACIÓ FUERA DE LA BANDA DEL STOP "
                  f"(suelo {SUELO_DISTANCIA_STOP:.1%}):")
            for caso in fuera_de_banda:
                vs = (f", llenó {caso['vs_limite']:+.2%} vs su límite"
                      if caso["vs_limite"] is not None else "")
                print(f"    {caso['simbolo']} {caso['fecha_senal']}: "
                      f"margen {caso['margen']:.2%}{vs}")
            print("    El stop se aprobó contra la REFERENCIA; un hueco a la")
            print("    baja acerca el llenado al stop y la posición nace sin")
            print("    sitio. Su resultado contamina la tasa de acierto y el")
            print("    reparto de cierres. Ver §6 de CLAUDE.md.")

        if reparto["imposibles"]:
            print(f"  ⚠ {reparto['imposibles']} LLENADAS POR ENCIMA DEL LÍMITE, "
                  f"que es imposible:")
            print("    una límite de compra se ejecuta a su precio o mejor. El")
            print("    registro está corrupto o `resolver_llenado` cambió.")

    resueltas = motivos.get("stop", 0) + motivos.get("target", 0)
    if resueltas:
        print(f"\nCerradas por: ", end="")
        print(", ".join(f"{m} {c}" for m, c in sorted(motivos.items())))
        print(f"Tasa de acierto: {motivos.get('target', 0) / resueltas:.1%}")
        print(f"  Referencia: el estudio con R:B 4.0 y modelo de llenado mide "
              f"{ACIERTO_DE_REFERENCIA:.1%} (cuenta el plazo con ganancia; aquí no cuenta).")
        print("  Con R:B 4.0 una tasa baja NO es mala noticia por sí sola.")

    if sostenimientos:
        ordenados = sorted(sostenimientos)
        p90 = ordenados[int(len(ordenados) * 0.9)] if len(ordenados) > 1 else ordenados[0]
        print(
            f"\nSostenimiento: mediana {ordenados[len(ordenados) // 2]} sesiones, "
            f"p90 {p90}, máximo {ordenados[-1]}"
        )
        print("  Referencia: el estudio midió mediana 23 y p90 122.")

    print()
    print("Comparable con el estudio: el reparto de cierres, la tasa de acierto")
    print("entre las resueltas, y el sostenimiento. NO el P&L total ni el número")
    print("de operaciones — el estudio entra SIEMPRE a la apertura siguiente y el")
    print("libro modela una orden límite que puede no llenarse.")

    print(f"\nP&L bruto:            ${bruto:>14,.2f}")
    print(f"P&L neto (con costes):${neto:>14,.2f}")
    if riesgo > 0:
        print(f"Riesgo asumido total: ${riesgo:>14,.2f}")
        print(f"Neto sobre riesgo:     {neto / riesgo:>14.2f}x")
    if peor < 0:
        print(f"Peor operación:       ${peor:>14,.2f}")

    cerradas = estados.get("cerradas", estados.get("cerrada", 0))
    if cerradas < 30:
        print()
        print("⚠ MUESTRA INSUFICIENTE. Con menos de 30 operaciones cerradas estas")
        print("  cifras no distinguen una ventaja real del azar. El estudio usó 1.298.")
        print("  No tomar ninguna decisión con esto todavía.")

    print("=" * 72)


def main() -> None:
    """Punto de entrada."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ruta", type=Path, help="Ruta a libro_sombra.json")
    parser.add_argument(
        "--tope",
        type=int,
        default=None,
        help="Simula un tope de posiciones simultáneas (el del bot son 8).",
    )
    parser.add_argument(
        "--desde",
        type=str,
        default=None,
        help=(
            "Solo operaciones con fecha_senal en o después de esta fecha "
            "(YYYY-MM-DD). Hace falta para enfrentar dos libros que arrancaron "
            "en fechas distintas."
        ),
    )
    parser.add_argument(
        "--sin-fuera-de-banda",
        action="store_true",
        help=(
            "Excluye de las estadisticas las operaciones cuyo llenado quedo a "
            "menos del suelo de distancia del stop. Del registro CRUDO se "
            "derivan las dos lecturas; del filtrado, ninguna."
        ),
    )
    args = parser.parse_args()

    reportar(
        desde_fecha(cargar(args.ruta), args.desde),
        args.tope,
        args.desde,
        args.sin_fuera_de_banda,
    )


if __name__ == "__main__":
    sys.exit(main())
