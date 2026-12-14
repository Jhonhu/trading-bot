#!/usr/bin/env python
"""¿Las entradas que NO se llenan eran las ganadoras?

``LA HIPÓTESIS MÁS VALIOSA ABIERTA`` de §6 de CLAUDE.md. El libro sombra declara
``no_llenada`` cuando el mínimo de la sesión quedó POR ENCIMA del límite, o sea
cuando hubo un **hueco al alza** — y un hueco al alza es el principio del
movimiento que la señal quería capturar. Si se sostiene, la orden límite está
fallando **justo los ganadores**, y el no-llenado no es una molestia sino el
coste principal de no tener datos en vivo.

Dos intentos anteriores que NO la medían, y por qué
---------------------------------------------------
**Intento 1: comparar el P&L con modelo contra el P&L sin modelo.** Falso: los
dos modelos entran a precios distintos por razones ajenas al no-llenado —el
viejo cobra un recargo del 0,6% en cada entrada, el nuevo llena al límite o
mejor— así que la diferencia medía el precio de entrada. Dio "+2M, la hipótesis
no se sostiene" y no significaba nada.

**Intento 2: comparar el reparto de cierres de las dos cohortes.** Dio la
hipótesis sostenida 4 de 4 con z de +3,2 a +6,5, y **también era un artefacto**.
El stop y el target salen de la REFERENCIA y no se mueven; la cohorte no llenada
entra en una apertura que ya está ~1,75% por encima de ella, así que arranca con
el target más cerca y el stop **más lejos**:

    referencia      ref
    stop            ref x 0,96          target   ref x 1,16     (R:B 4.0, d = 4%)
    llenada         <= ref x 1,006   -> 4,60% de margen al stop
    NO llenada         ref x 1,0175  -> 5,75% de margen al stop   (+25% más sitio)

Con la mayoría de los cierres por stop, ese 25% extra de sitio explica por sí
solo un desplazamiento de esa magnitud. **No son la misma operación en dos
mundos: son dos operaciones con reward:risk distinto contra un target fijo.** Y
el gradiente que parecía confirmar el mecanismo —el diferido separa más que el
limpio— lo explica igual el artefacto: con un límite más ancho solo fallan los
huecos más grandes, así que la cohorte entra aún más arriba.

Lo que mide esta versión
------------------------
**El retorno a futuro desde la REFERENCIA**, el mismo ancla para las dos
cohortes, sin stop ni target ni nada que dependa de dónde se entró. La pregunta
de fondo es si el mercado se mueve más después de una señal con hueco al alza que
después de una sin hueco, y así se contesta sin el artefacto.

**HORIZONTE PRIMARIO: 20 sesiones**, declarado antes de escribir el código,
porque la mediana de sostenimiento del estudio con R:B 4.0 es de **23 sesiones**.
Se imprimen también 5 y 60 y **no deciden**: elegir el horizonte que sale mejor
sería escoger el parámetro mirando el resultado, que es el error del que trata
media sección 6.

**Estadístico: Mann-Whitney**, de rangos, porque los retornos son asimétricos y
una media los deja dominados por las colas. Se acompaña de la mediana y de la
fracción positiva, que son descriptivas.

Sesgo declarado antes de correr: las cohortes no son igual de independientes
----------------------------------------------------------------------------
**Una operación abierta bloquea el símbolo; un no-llenado lo deja libre.** Así
que en una subida sostenida se acumulan varios no-llenados seguidos del mismo
símbolo, mientras la cohorte llenada no puede tener dos entradas consecutivas. La
cohorte no llenada está **más agrupada por construcción**, y Mann-Whitney supone
independencia. Si el veredicto sale a favor, lo primero antes de creerlo es
recontar por símbolo y racha — es el mismo defecto que el 22/10/2026 convirtió un
p de 0,0014 en uno de 0,10.

Uso:
    python scripts/medir_modelo_de_llenado.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.estudio import (  # noqa: E402
    CONFLUENCIA_MINIMA,
    DISTANCIA_STOP_MINIMA_PCT,
    MARGEN_ENTRADA,
    MARGEN_LIMPIO,
    cargar_datos,
    parametros_de_produccion,
)
from src.backtest.replay import repetir_senales  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

RATIOS: Tuple[float, ...] = (1.5, 4.0)

# El horizonte que DECIDE, declarado antes de mirar: la mediana de sostenimiento
# del estudio con R:B 4.0 es de 23 sesiones. Los otros dos se imprimen para ver
# si el efecto depende del horizonte, y NO deciden.
HORIZONTE_PRIMARIO = 20
HORIZONTES: Tuple[int, ...] = (5, 20, 60)

ESCENARIOS: Dict[str, float] = {
    "limpio (límite a 5 pb)": MARGEN_LIMPIO,
    "diferido (límite a 60 pb)": MARGEN_ENTRADA,
}


def mann_whitney_z(a: List[float], b: List[float]) -> Optional[float]:
    """Estadístico z de Mann-Whitney para dos muestras independientes.

    De rangos y no de medias: los retornos son asimétricos y una media queda
    dominada por las colas, que es justo donde una muestra pequeña miente.

    Args:
        a: Primera muestra.
        b: Segunda muestra.

    Returns:
        El z con corrección por empates, o ``None`` si alguna muestra está
        vacía. Positivo significa que ``a`` tiende a ser mayor que ``b``.
    """
    n_a, n_b = len(a), len(b)
    if n_a == 0 or n_b == 0:
        return None

    juntos = sorted([(valor, 0) for valor in a] + [(valor, 1) for valor in b])
    rangos: List[float] = [0.0] * len(juntos)
    empates = 0
    indice = 0
    while indice < len(juntos):
        fin = indice
        while fin + 1 < len(juntos) and juntos[fin + 1][0] == juntos[indice][0]:
            fin += 1
        promedio = (indice + fin) / 2.0 + 1.0
        for posicion in range(indice, fin + 1):
            rangos[posicion] = promedio
        grupo = fin - indice + 1
        if grupo > 1:
            empates += grupo ** 3 - grupo
        indice = fin + 1

    suma_a = sum(
        rango for rango, (_, grupo) in zip(rangos, juntos) if grupo == 0
    )
    u_a = suma_a - n_a * (n_a + 1) / 2.0
    media = n_a * n_b / 2.0
    total = n_a + n_b
    varianza = n_a * n_b / 12.0 * (total + 1 - empates / (total * (total - 1)))
    if varianza <= 0:
        return 0.0
    return (u_a - media) / math.sqrt(varianza)


def _mediana(valores: List[float]) -> Optional[float]:
    """Mediana de una lista, o ``None`` si está vacía."""
    if not valores:
        return None
    ordenados = sorted(valores)
    medio = len(ordenados) // 2
    if len(ordenados) % 2:
        return ordenados[medio]
    return (ordenados[medio - 1] + ordenados[medio]) / 2.0


def _retorno(
    cierres: List[float], indice_ancla: int, horizonte: int
) -> Optional[float]:
    """Retorno desde el cierre de la vela de ENTRADA a ``horizonte`` sesiones.

    **El ancla es el cierre de la vela de entrada, no el de la señal**, y esa
    diferencia de una vela es la que quita el tercer artefacto de esta medición.

    La cohorte "no llenada" se define por ``low[entrada] > límite``, o sea
    **porque el precio subió esa sesión**. Medir desde el cierre de la SEÑAL
    incluiría ese día, y entonces la cohorte estaría seleccionada por parte de
    lo que se mide. Medido: el hueco mediano explicaba entre el 54% y el 68% de
    la diferencia, y la z caía de +8,4 a +1,85 al alargar el horizonte — la firma
    de un sesgo de selección, no de un efecto.

    El cierre de la vela de entrada es el **primer** punto completamente limpio:
    el hueco de apertura y el mínimo que se quedó arriba ya son pasado. La
    apertura no sirve, aunque sea tentadora: el mínimo de esa misma vela entra en
    el criterio de selección, así que su recorrido intradía está parcialmente
    seleccionado.

    Args:
        cierres: Cierres del símbolo.
        indice_ancla: Índice de la vela de ENTRADA.
        horizonte: Sesiones hacia delante.

    Returns:
        El retorno en fracción, o ``None`` si no hay velas suficientes. No se
        recorta al final de la serie: un retorno medido sobre menos sesiones de
        las pedidas sería otra medida con el mismo nombre.
    """
    destino = indice_ancla + horizonte
    if destino >= len(cierres):
        return None
    base = cierres[indice_ancla]
    if base <= 0:
        return None
    return cierres[destino] / base - 1.0


def _recorrer(datos: Dict[str, Any], ratio: float, margen: float) -> Dict[str, Any]:
    """Recorre los símbolos y junta los retornos de las dos cohortes.

    Args:
        datos: Mapa ``{simbolo: (velas, confluencia)}``.
        ratio: Ratio riesgo/beneficio a medir.
        margen: Margen del límite, que es el escenario.

    Returns:
        Retornos por cohorte y horizonte, más la mecánica del llenado.
    """
    params = parametros_de_produccion(
        deslizamiento=0.0,
        ratio_riesgo_beneficio=ratio,
        modelo_de_llenado=True,
        margen_entrada=margen,
    )

    retornos: Dict[int, Dict[str, List[float]]] = {
        horizonte: {"llenadas": [], "no_llenadas": []} for horizonte in HORIZONTES
    }
    llenados = 0
    en_el_limite = 0
    fuera_de_banda = 0
    fuera_de_banda_perdedoras = 0
    huecos: List[float] = []
    sin_horizonte = 0

    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )
        cierres = [float(valor) for valor in barras["close"]]
        # La fecha de entrada da el indice: `Operacion` no lo guarda y anadirle
        # un campo mas a la dataclass ya rompio 42 pruebas una vez. Las fechas
        # son unicas por simbolo.
        indice_de_fecha = {
            str(fecha): posicion for posicion, fecha in enumerate(barras["date"])
        }

        for operacion in resultado.operaciones:
            llenados += 1
            if (
                operacion.precio_limite is not None
                and abs(operacion.precio_entrada - operacion.precio_limite) < 1e-6
            ):
                en_el_limite += 1
            margen_real = (
                operacion.precio_entrada - operacion.stop
            ) / operacion.precio_entrada
            if margen_real < DISTANCIA_STOP_MINIMA_PCT:
                fuera_de_banda += 1
                if operacion.pnl < 0:
                    fuera_de_banda_perdedoras += 1

            indice_entrada = indice_de_fecha.get(str(operacion.fecha_entrada))
            if indice_entrada is None:  # pragma: no cover - defensivo
                continue
            for horizonte in HORIZONTES:
                valor = _retorno(cierres, indice_entrada, horizonte)
                if valor is not None:
                    retornos[horizonte]["llenadas"].append(valor)
                elif horizonte == HORIZONTE_PRIMARIO:
                    sin_horizonte += 1

        for senal in resultado.no_llenadas:
            huecos.append(senal.hueco_vs_referencia)
            for horizonte in HORIZONTES:
                valor = _retorno(cierres, senal.indice_entrada, horizonte)
                if valor is not None:
                    retornos[horizonte]["no_llenadas"].append(valor)
                elif horizonte == HORIZONTE_PRIMARIO:
                    sin_horizonte += 1

    return {
        "retornos": retornos,
        "llenados": llenados,
        "no_llenados": len(huecos),
        "en_el_limite": en_el_limite,
        "fuera_de_banda": fuera_de_banda,
        "fuera_de_banda_perdedoras": fuera_de_banda_perdedoras,
        "hueco_mediano": _mediana(huecos),
        "sin_horizonte": sin_horizonte,
    }


def _imprimir(nombre: str, ratio: float, datos: Dict[str, Any]) -> None:
    """Imprime el bloque de una configuración."""
    print()
    print(f"  {nombre} — R:B {ratio}")

    senales = datos["llenados"] + datos["no_llenados"]
    if senales == 0:
        print("    sin señales")
        return

    linea = (
        f"    señales {senales} | no llenó "
        f"{datos['no_llenados'] / senales * 100.0:.1f}%"
    )
    if datos["llenados"]:
        linea += (
            f" | en el límite "
            f"{datos['en_el_limite'] / datos['llenados'] * 100.0:.1f}% de los llenados"
        )
    print(linea)
    if datos["hueco_mediano"] is not None:
        print(
            f"    hueco mediano de las no llenadas, contra la referencia: "
            f"{datos['hueco_mediano']:+.2%}"
        )
    if datos["fuera_de_banda"] and datos["llenados"]:
        perdedoras = (
            datos["fuera_de_banda_perdedoras"] / datos["fuera_de_banda"] * 100.0
        )
        print(
            f"    nacidas fuera de banda del stop: {datos['fuera_de_banda']} "
            f"({datos['fuera_de_banda'] / datos['llenados'] * 100.0:.1f}% de las "
            f"llenadas), de ellas perdedoras {perdedoras:.0f}%"
        )

    print()
    print(
        f"    {'horizonte':<12} {'n llen':>7} {'n no-ll':>8} "
        f"{'med llen':>10} {'med no-ll':>11} {'z':>7}  veredicto"
    )
    for horizonte in HORIZONTES:
        llenas = datos["retornos"][horizonte]["llenadas"]
        vacias = datos["retornos"][horizonte]["no_llenadas"]
        mediana_llenas = _mediana(llenas)
        mediana_vacias = _mediana(vacias)
        z = mann_whitney_z(vacias, llenas)

        if z is None:
            veredicto = "sin muestra en una cohorte: NO hay comparación"
        elif abs(z) < 1.96:
            veredicto = "INDISTINGUIBLE: la hipótesis NO se sostiene"
        elif z > 0:
            veredicto = "las NO LLENADAS rinden MÁS: la hipótesis se sostiene"
        else:
            veredicto = "las NO LLENADAS rinden MENOS: hallazgo contrario"

        etiqueta = f"{horizonte} ses"
        if horizonte == HORIZONTE_PRIMARIO:
            etiqueta += " *"
        print(
            f"    {etiqueta:<12} {len(llenas):>7} {len(vacias):>8} "
            f"{(f'{mediana_llenas:+.2%}' if mediana_llenas is not None else 'n/d'):>10} "
            f"{(f'{mediana_vacias:+.2%}' if mediana_vacias is not None else 'n/d'):>11} "
            f"{(f'{z:+.2f}' if z is not None else 'n/d'):>7}  {veredicto}"
        )
    if datos["sin_horizonte"]:
        print(
            f"    señales sin {HORIZONTE_PRIMARIO} sesiones por delante: "
            f"{datos['sin_horizonte']} — excluidas, no recortadas"
        )


def main(argv: List[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de línea de comandos.

    Returns:
        Código de salida.
    """
    if len(argv) < 3:
        print(__doc__)
        return 1

    datos = cargar_datos(Path(argv[1]), Path(argv[2]), silencioso=True)
    if not datos:
        print("ERROR: no hay símbolos con velas y confluencia")
        return 1

    print()
    print("=" * 94)
    print("¿LAS ENTRADAS QUE NO SE LLENAN ERAN LAS GANADORAS?")
    print("=" * 94)
    print(f"  símbolos: {len(datos)} | umbral {CONFLUENCIA_MINIMA}/5 | histórico completo")
    print("  RETORNO A FUTURO DESDE EL CIERRE DE LA VELA DE ENTRADA, el mismo")
    print("  ancla para las dos cohortes. Sin stop ni target, y DESPUÉS del hueco:")
    print("  la cohorte no llenada se define porque el precio subió esa sesión, así")
    print("  que medir desde el cierre de la SEÑAL la seleccionaría por parte del")
    print("  resultado. Aquí la pregunta es si el hueco anticipa movimiento ADICIONAL.")
    print(f"  (*) horizonte que DECIDE: {HORIZONTE_PRIMARIO} sesiones, declarado antes")
    print("      de correr porque la mediana de sostenimiento del estudio es 23.")

    for nombre, margen in ESCENARIOS.items():
        for ratio in RATIOS:
            _imprimir(nombre, ratio, _recorrer(datos, ratio, margen))

    print()
    print("CÓMO LEERLO, declarado antes de correr:")
    print(f"  - decide el horizonte de {HORIZONTE_PRIMARIO} sesiones. Si solo uno de")
    print("    los otros dos sale a favor, eso NO es la hipótesis sosteniéndose: es")
    print("    la invitación a elegir el parámetro mirando el resultado.")
    print("  - INDISTINGUIBLE significa que el hueco ERA todo el movimiento:")
    print("    llegar tarde no cuesta nada adicional, y el coste del dato diferido")
    print("    está en otra parte. No es un empate a favor.")
    print("  - si sale a favor, no firmarlo todavía: la cohorte no llenada está más")
    print("    agrupada por construcción —un no-llenado deja el símbolo libre y la")
    print("    señal vuelve cada vela— y Mann-Whitney supone independencia.")
    print()
    print("El no-llenado está SUBESTIMADO 4-6 veces: el 36,4% de produccion se midió")
    print("con velas horarias y vigencia de 2-4 h; aquí la orden tiene la sesión")
    print("entera. Es un techo del método con velas diarias, no un parámetro.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
