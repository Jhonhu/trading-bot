#!/usr/bin/env python3
"""¿Las entradas que NO se llenan eran justo las ganadoras?

## La hipótesis, y por qué es la más valiosa que el proyecto tiene abierta

El bot entra con una orden **límite** en `referencia × (1 + margen)`. Una límite
de compra se ejecuta a su precio o **mejor**, así que el deslizamiento está
acotado por construcción — eso ya está medido y cerrado.

El coste del dato diferido no está ahí: está en las entradas que **no se
llenan**, el 36,4% de las del lunes. Y el mecanismo sugiere que ese coste es
**adverso**:

* El libro declara `no_llenada` cuando el **mínimo** de la sesión quedó por
  encima del límite.
* Un mínimo por encima del límite es un **hueco al alza**: el precio abrió
  arriba y nunca volvió a bajar.
* Un hueco al alza es el principio del movimiento que la señal quería capturar.

Si eso es cierto, la orden límite está **fallando precisamente los ganadores**, y
el 36,4% de no-llenado no es una molestia sino el coste principal de no tener
datos en vivo.

## Qué mide este script, y las dos decisiones de diseño

Para cada `no_llenada` simula **la operación que no ocurrió**: entrada en la
apertura de esa sesión, con el stop y el target que el libro ya registró, y
resuelta con el mismo `resolver_salida` que usa el libro sombra.

**1. La entrada va en la APERTURA, no en el límite.** El límite nunca se tocó
—por eso no llenó—, así que suponer que llenó ahí sería inventar un precio que no
existió y además favorecería al contrafactual. La alternativa real a una orden
límite es una **orden a mercado**, y eso es la apertura.

**2. El resultado se lee en el REPARTO DE CIERRES, no en dólares.** Con una
entrada más alta la distancia al stop es mayor, así que el gestor de riesgo
habría dimensionado una cantidad distinta. Los dólares no son comparables entre
las dos cohortes; el desenlace —target, stop o plazo— sí.

## El umbral, declarado ANTES de mirar

El script **se niega a emitir veredicto** con menos de ``--minimo`` no-llenadas
resueltas, igual que `reportar_libro_sombra.py` se niega por debajo de 30
operaciones cerradas. El defecto son **30**, el mismo número que el proyecto ya
declaró como su barra de "esto distingue una ventaja del azar".

**Why 30 y no un número más amigable:** al escribir este script había **cuatro**
no-llenadas registradas. Inventar un umbral menor con los datos en la mano es
exactamente la presión que la disciplina existe para resistir. Y 30 no-llenadas
con una tasa del 36,4% son unas 82 señales — tres o cuatro meses. Ese es el
coste, y se acepta.

Por debajo del umbral sí imprime lo **descriptivo**, que no necesita veredicto:
cuántas, de qué símbolos, y **cuánto hueco** hubo entre el límite y el mínimo.

Uso. **Necesita el intérprete del venv**, no el del sistema: este script usa
pandas, a diferencia de `reportar_libro_sombra.py`, que es solo stdlib y por eso
corre con `python3` a secas. En el droplet:

    cd /home/trader/ib-bot/app
    ~/ib-bot/venv/bin/python scripts/medir_no_llenadas.py         state/libro_sombra.json /home/trader/ib-bot/datos-estudio

    # y para acotar el umbral, que deja el veredicto sin respaldo:
    ~/ib-bot/venv/bin/python scripts/medir_no_llenadas.py         state/libro_sombra.json /home/trader/ib-bot/datos-estudio --minimo 15
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

# El script se invoca desde `scripts/`, asi que la raiz del proyecto no esta en
# sys.path y el import de `src` falla con ModuleNotFoundError.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.libro_sombra import fechas_de_mercado  # noqa: E402
from src.backtest.replay import MotivoSalida, resolver_salida  # noqa: E402

# Mismo tope que `libro_sombra.max_holding_sessions` en risk_config.yaml. Si
# alguien lo cambia alla y no aqui, las dos mediciones dejan de ser comparables;
# por eso es un flag con este defecto y no una constante escondida.
MAXIMO_VELAS = 250

# Umbral declarado antes de mirar los datos. Ver el docstring del modulo.
MINIMO_PARA_VEREDICTO = 30


def cargar(ruta: Path) -> List[Dict[str, Any]]:
    """Lee las operaciones crudas del libro.

    Args:
        ruta: Ruta al JSON del libro sombra.

    Returns:
        Lista de operaciones.

    Raises:
        SystemExit: Si el archivo no existe o no se puede leer.
    """
    if not ruta.exists():
        print(f"No existe {ruta}.")
        raise SystemExit(1)
    try:
        return json.loads(ruta.read_text(encoding="utf-8")).get("operaciones", [])
    except (json.JSONDecodeError, OSError) as error:
        print(f"No se pudo leer {ruta}: {error}")
        raise SystemExit(1)


def velas_de(dir_velas: Path, simbolo: str) -> Optional[pd.DataFrame]:
    """Carga las velas diarias de un símbolo.

    Args:
        dir_velas: Directorio con un CSV por símbolo.
        simbolo: Ticker.

    Returns:
        El marco de velas, o ``None`` si no hay archivo.
    """
    ruta = dir_velas / f"{simbolo}.csv"
    if not ruta.exists():
        return None
    return pd.read_csv(ruta)


def simular_la_que_no_ocurrio(
    operacion: Dict[str, Any], barras: pd.DataFrame, maximo_velas: int
) -> Tuple[Optional[str], Optional[float], Optional[float]]:
    """Resuelve la operación contrafactual: entrada a mercado en la apertura.

    Args:
        operacion: La operación ``no_llenada`` cruda.
        barras: Velas diarias del símbolo.
        maximo_velas: Plazo máximo en sesiones.

    **Distingue "no hay datos" de "sigue abierta", y la distinción importa:**
    la primera se arregla refrescando la descarga, la segunda solo esperando. La
    primera versión de este script devolvía lo mismo para las dos y las imprimía
    como `sin velas`, con tres operaciones etiquetadas así **teniendo los datos
    completos**. Es el mismo defecto que ya tuvieron `{}` en
    `obtener_posiciones` y `NO PASA` en `soportabilidad`: un valor que colapsa
    dos estados con acciones opuestas.

    Returns:
        Tupla ``(motivo, precio_entrada, pnl_por_accion)``, donde ``motivo`` es
        el de :class:`MotivoSalida`, o la cadena ``"sin velas"`` si la sesión no
        está en el histórico, o ``"abierta"`` si las velas llegan pero no la
        resuelven. **Una operación sin resolver no tiene resultado, y contarla
        como cero sesgaría el reparto de cierres.**
    """
    fecha = operacion.get("fecha_cierre")
    if not fecha:
        return "sin velas", None, None

    fechas = fechas_de_mercado(barras)
    if fecha not in fechas:
        return "sin velas", None, None

    indice = fechas.index(fecha)
    entrada = float(barras.iloc[indice]["open"])

    salida = resolver_salida(
        barras,
        indice,
        float(operacion["stop"]),
        float(operacion["target"]),
        maximo_velas,
    )
    if salida is None:
        # Los datos estan; el precio todavia no ha tocado ni stop ni target.
        return "abierta", entrada, None

    _, precio_salida, motivo = salida
    return motivo.value, entrada, precio_salida - entrada


def huecos_pct(
    operacion: Dict[str, Any], barras: Optional[pd.DataFrame]
) -> Tuple[Optional[float], Optional[float]]:
    """Cuánto quedó el mínimo por encima del límite Y de la referencia.

    **Se devuelven los dos porque contra el límite solo se lee mal.** El límite
    ya está un 0,6% POR ENCIMA de la referencia, así que un hueco del 0,03%
    contra el límite es del 0,63% contra el precio donde nació la señal. Mirando
    solo la primera columna, cuatro no-llenadas con huecos de 0,03% a 1,23%
    parecen "falló por milésimas"; contra la referencia, tres de las cuatro
    pasaron la sesión entera por encima del 1,4%, que es "el precio se fue".

    La segunda es la que habla del mecanismo: mide cuánto se movió el precio
    desde donde se calculó la señal. La primera mide solo cuánto le faltó a la
    orden para ser ejecutable.

    Args:
        operacion: La operación ``no_llenada`` cruda.
        barras: Velas del símbolo, o ``None``.

    Returns:
        Tupla ``(contra el límite, contra la referencia)``, cada una como
        fracción o ``None`` si no se puede calcular.
    """
    if barras is None:
        return None, None
    fecha = operacion.get("fecha_cierre")
    fechas = fechas_de_mercado(barras)
    if not fecha or fecha not in fechas:
        return None, None
    minimo = float(barras.iloc[fechas.index(fecha)]["low"])
    limite = float(operacion["precio_limite"])
    referencia = float(operacion["precio_referencia"])
    return (minimo - limite) / limite, (minimo - referencia) / referencia


def reparto_de_cierres(operaciones: List[Dict[str, Any]]) -> Dict[str, int]:
    """Cuenta los motivos de cierre de una cohorte.

    Args:
        operaciones: Operaciones cerradas.

    Returns:
        Mapa ``{motivo: cuántas}``.
    """
    reparto: Dict[str, int] = {}
    for operacion in operaciones:
        motivo = str(operacion.get("motivo_cierre") or "sin_motivo")
        reparto[motivo] = reparto.get(motivo, 0) + 1
    return reparto


def reportar(
    operaciones: List[Dict[str, Any]],
    dir_velas: Path,
    maximo_velas: int,
    minimo: int,
) -> None:
    """Imprime la medición.

    Args:
        operaciones: Todas las del libro.
        dir_velas: Directorio con las velas.
        maximo_velas: Plazo máximo.
        minimo: No-llenadas resueltas mínimas para emitir veredicto.
    """
    no_llenadas = [o for o in operaciones if o.get("estado") == "no_llenada"]
    cerradas = [o for o in operaciones if o.get("estado") == "cerrada"]

    print("=" * 72)
    print("LAS QUE NO SE LLENARON — ¿eran las ganadoras?")
    print("=" * 72)
    print("Contrafactual: entrada A MERCADO en la apertura de la sesión que no")
    print("llenó, con el stop y el target que el libro ya registró.")
    print()
    print(f"No llenadas: {len(no_llenadas)} | cerradas (llenaron): {len(cerradas)}")

    if not no_llenadas:
        print()
        print("Sin no-llenadas registradas: nada que medir todavía.")
        print("=" * 72)
        return

    # --- Descriptivo: el hueco, que no necesita veredicto ----------------
    print()
    print("  El hueco va contra el LÍMITE y contra la REFERENCIA. El límite ya")
    print("  está 0,6% sobre la referencia, así que la segunda es la que dice")
    print("  cuánto se movió el precio desde donde nació la señal.")
    print()
    print("  simbolo  senal        vs lim   vs ref   contrafactual   $/accion")
    resueltas: List[Tuple[str, float]] = []
    sin_velas = 0
    todavia_abiertas = 0

    for operacion in no_llenadas:
        simbolo = str(operacion["simbolo"])
        barras = velas_de(dir_velas, simbolo)
        contra_limite, contra_referencia = huecos_pct(operacion, barras)
        if barras is None:
            motivo, pnl = "sin velas", None
        else:
            motivo, _, pnl = simular_la_que_no_ocurrio(
                operacion, barras, maximo_velas
            )

        if motivo == "sin velas":
            sin_velas += 1
        elif motivo == "abierta":
            todavia_abiertas += 1
        else:
            resueltas.append((motivo, float(pnl) if pnl is not None else 0.0))

        print(
            "  {:<8} {:<11} {:>7} {:>8} {:>15} {:>10}".format(
                simbolo,
                str(operacion.get("fecha_senal", "?")),
                f"{contra_limite * 100:+.2f}%" if contra_limite is not None else "n/d",
                f"{contra_referencia * 100:+.2f}%" if contra_referencia is not None else "n/d",
                motivo,
                f"{pnl:+.2f}" if pnl is not None else "—",
            )
        )

    # Dos causas distintas de no contar, con acciones OPUESTAS.
    if sin_velas:
        print()
        print(f"  {sin_velas} SIN VELAS: la sesión no está en el histórico.")
        print("  Se arregla refrescando la descarga:")
        print("  `scripts/descargar_historico.py <destino> '1 Y'`")
    if todavia_abiertas:
        print()
        print(f"  {todavia_abiertas} TODAVÍA ABIERTAS: hay velas, pero el precio")
        print("  no ha tocado ni stop ni target. No se arregla con datos — se")
        print("  arregla esperando. Con R:B 4.0 el p90 de sostenimiento son 122")
        print("  sesiones, así que tardarán.")
    if sin_velas or todavia_abiertas:
        print()
        print("  Ninguna de las dos se cuenta: contarlas como cero sesgaría el")
        print("  reparto de cierres.")

    # --- El veredicto, solo por encima del umbral ------------------------
    print()
    print("-" * 72)
    if len(resueltas) < minimo:
        print(f"SIN VEREDICTO: {len(resueltas)} no-llenadas resueltas de {minimo}")
        print("necesarias. El umbral se declaró ANTES de mirar los datos, cuando")
        print("había cuatro, y bajarlo ahora sería elegir la barra que da la")
        print("respuesta que se quiere. Lo de arriba es descriptivo, no concluye.")
        print("=" * 72)
        return

    aciertos = sum(1 for motivo, _ in resueltas if motivo == MotivoSalida.TARGET.value)
    tasa_contrafactual = aciertos / len(resueltas)

    reparto_llenadas = reparto_de_cierres(cerradas)
    aciertos_llenadas = reparto_llenadas.get("target", 0)
    tasa_llenadas = aciertos_llenadas / len(cerradas) if cerradas else None

    print(f"Contrafactual (no llenaron): {tasa_contrafactual:.1%} de acierto "
          f"sobre {len(resueltas)}")
    if tasa_llenadas is None:
        print("Llenadas: ninguna cerrada todavía, no hay con qué comparar.")
    else:
        print(f"Llenadas y cerradas:        {tasa_llenadas:.1%} de acierto "
              f"sobre {len(cerradas)}")
        print()
        if tasa_contrafactual > tasa_llenadas:
            print("LA HIPÓTESIS SE SOSTIENE en esta muestra: las que no llenaron")
            print("habrían acertado MÁS que las que llenaron. La orden límite")
            print("estaría fallando justo los ganadores.")
        else:
            print("LA HIPÓTESIS NO SE SOSTIENE en esta muestra: las que no")
            print("llenaron no habrían acertado más. El no-llenado sería una")
            print("molestia, no el coste principal del dato diferido.")

    print("=" * 72)


def main() -> None:
    """Punto de entrada."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ruta", type=Path, help="Ruta al JSON del libro sombra")
    parser.add_argument("dir_velas", type=Path, help="Directorio con un CSV por símbolo")
    parser.add_argument(
        "--maximo-velas",
        type=int,
        default=MAXIMO_VELAS,
        help=f"Plazo máximo en sesiones (defecto {MAXIMO_VELAS}, el de producción).",
    )
    parser.add_argument(
        "--minimo",
        type=int,
        default=MINIMO_PARA_VEREDICTO,
        help=(
            f"No-llenadas resueltas mínimas para emitir veredicto "
            f"(defecto {MINIMO_PARA_VEREDICTO}). Bajarlo deja el veredicto sin "
            f"respaldo; el script lo dirá igual."
        ),
    )
    args = parser.parse_args()

    reportar(cargar(args.ruta), args.dir_velas, args.maximo_velas, args.minimo)


if __name__ == "__main__":
    sys.exit(main())
