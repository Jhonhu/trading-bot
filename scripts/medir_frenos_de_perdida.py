#!/usr/bin/env python
"""¿Saltan los frenos de pérdida en la trayectoria NORMAL de la estrategia?

La pregunta, y por qué importa más que una cifra de P&L
-------------------------------------------------------
Producción tiene tres frenos en ``config/risk_config.yaml``: drawdown del 20%
desde el pico, pérdida mensual del 15% y diaria del 5%. Al saltar cualquiera,
``RiskManager.aplicar_limites`` activa ``pausado_manual`` —lo mismo que
``/pausar`` — y el bot **deja de abrir posiciones hasta que el usuario lo
reanude a mano**.

El estudio **supone que se sigue operando a través de cualquier caída**. Si en
producción el freno salta durante una caída normal de la estrategia, el bot se
detiene justo en el fondo y se pierde la recuperación que el estudio sí cuenta:
el P&L del estudio y el del bot divergen exactamente en el peor momento.

Por qué la caída del estudio NO sirve para contestarlo
------------------------------------------------------
``soportabilidad.caida_maxima_pct`` se queda corta frente al freno real en tres
sentidos, y los tres van en la misma dirección —subestimar—:

1. **Mide P&L REALIZADO**; el freno usa ``NetLiquidation``, que incluye las
   pérdidas de las posiciones todavía abiertas.
2. **Dimensiona sobre un patrimonio fijo** de 1M; produccion arriesga el 0,5%
   del patrimonio ACTUAL, así que compone.
3. **El 17,5% que se citó era de 24 símbolos**, y produccion opera 8.

Por eso este script reconstruye una **curva de equidad DIARIA A PRECIO DE
MERCADO, con interés compuesto, sobre los 8 símbolos de produccion**, y aplica
los tres frenos con la semántica exacta de ``RiskManager.evaluar_limites``:

* **drawdown** = ``(pico - patrimonio) / pico``, a precio de mercado.
* **mensual** = P&L **realizado** del mes / patrimonio.
* **diario** = P&L realizado del día **+ TODO el no realizado abierto** /
  patrimonio. No es el movimiento del día: es deliberado —el comentario del
  código dice que *"una posición que va perdiendo un 4% es capital realmente en
  riesgo ahora mismo"*— pero significa que el "diario" puede saltar por pérdidas
  acumuladas de semanas.

PREDICCIONES, DECLARADAS ANTES DE CORRER
----------------------------------------
* **Drawdown: 8-12%, no llega al 20%.** Con un tercio de los símbolos, la caída
  en dólares debería rondar un tercio de la de 24.
* **Mensual: no salta.**
* **Diario: el único que puede saltar**, justo por sumar todo el no realizado:
  con 8 posiciones al 0,5% de riesgo, el riesgo abierto ronda el 4%, y un hueco
  que salte los stops lo empuja por encima del 5%.

La cadencia se ACOTA por los dos lados porque ninguna opción es exacta: sin
filtro evalúa los 5 días (cota alta, ~2,5x la real) y ``CADENCIA_REAL`` modela
uno de los dos ciclos (cota baja). La verdad está entre las dos.

Uso:
    python scripts/medir_frenos_de_perdida.py <dir-velas> <dir-confluencia>
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.backtest.estudio import (  # noqa: E402
    CADENCIA_REAL,
    MARGEN_ENTRADA,
    PATRIMONIO_INICIAL,
    cargar_datos,
    parametros_de_produccion,
    simbolos_de_produccion,
)
from src.backtest.replay import Operacion, repetir_senales  # noqa: E402
from src.backtest.soportabilidad import caida_maxima_pct  # noqa: E402
from src.backtest.walkforward import VentanaAnalizador  # noqa: E402

# Los tres frenos de config/risk_config.yaml -> limits. Copiados aqui y atados al
# YAML por `tests/test_medir_frenos_de_perdida.py`: si alguien los cambia en
# produccion y no aqui, este script mediria otros frenos sin avisar.
MAX_DRAWDOWN = 0.20
MAX_MENSUAL = 0.15
MAX_DIARIO = 0.05


@dataclass
class Dia:
    """El estado de la cuenta simulada al cierre de una sesión.

    Attributes:
        fecha: ``YYYY-MM-DD``.
        equidad: Patrimonio a precio de mercado.
        pico: Máximo histórico de la equidad hasta hoy.
        drawdown: ``(pico - equidad) / pico``.
        realizado_dia: P&L realizado en la sesión.
        realizado_mes: P&L realizado en el mes calendario, hasta hoy.
        no_realizado: P&L no realizado TOTAL de las posiciones abiertas.
        abiertas: Cuántas posiciones había abiertas al cierre.
    """

    fecha: str
    equidad: float
    pico: float
    drawdown: float
    realizado_dia: float
    realizado_mes: float
    no_realizado: float
    abiertas: int


def _fecha(valor: Any) -> str:
    """Normaliza una fecha a ``YYYY-MM-DD``."""
    return str(valor)[:10]


def curva_diaria(
    operaciones: Sequence[Operacion],
    cierres: Dict[str, Dict[str, float]],
    inicial: float = PATRIMONIO_INICIAL,
) -> List[Dia]:
    """Reconstruye la equidad diaria a precio de mercado, con interés compuesto.

    **Por qué a precio de mercado:** el freno de drawdown de produccion usa
    ``NetLiquidation``, que incluye las pérdidas abiertas. Una curva hecha solo
    con P&L realizado ve la caída cuando la operación CIERRA, que puede ser
    semanas después de que el freno ya habría saltado.

    **Por qué compuesta:** produccion arriesga el 0,5% del patrimonio ACTUAL.
    ``repetir_senales`` dimensiona sobre un patrimonio fijo, así que cada
    operación se reescala por ``equidad_al_entrar / inicial``. Sin eso, las
    caídas de la parte final de la serie —con la cuenta ya crecida— saldrían
    más pequeñas en porcentaje de lo que serían.

    Args:
        operaciones: Operaciones de todos los símbolos, en cualquier orden.
        cierres: ``{simbolo: {fecha: cierre}}``.
        inicial: Patrimonio de partida.

    Returns:
        Un ``Dia`` por cada sesión del calendario común, en orden.
    """
    fechas = sorted({fecha for serie in cierres.values() for fecha in serie})
    entradas: Dict[str, List[Operacion]] = {}
    for operacion in operaciones:
        entradas.setdefault(_fecha(operacion.fecha_entrada), []).append(operacion)

    ultimo_cierre: Dict[str, float] = {}
    abiertas: List[Tuple[Operacion, float]] = []
    realizado = 0.0
    realizado_mes = 0.0
    mes_actual = ""
    equidad_previa = inicial
    pico = inicial
    curva: List[Dia] = []

    for fecha in fechas:
        for simbolo, serie in cierres.items():
            if fecha in serie:
                ultimo_cierre[simbolo] = serie[fecha]

        if fecha[:7] != mes_actual:
            mes_actual = fecha[:7]
            realizado_mes = 0.0

        # Entradas: se dimensionan con la equidad del CIERRE ANTERIOR, que es
        # la que el gestor de riesgo veria al calcular el tamano.
        for operacion in entradas.get(fecha, []):
            escala = equidad_previa / inicial
            abiertas.append((operacion, escala))

        # Salidas del dia.
        realizado_dia = 0.0
        siguen: List[Tuple[Operacion, float]] = []
        for operacion, escala in abiertas:
            if _fecha(operacion.fecha_salida) == fecha:
                ganancia = operacion.pnl * escala
                realizado += ganancia
                realizado_dia += ganancia
                realizado_mes += ganancia
            else:
                siguen.append((operacion, escala))
        abiertas = siguen

        no_realizado = 0.0
        for operacion, escala in abiertas:
            precio = ultimo_cierre.get(operacion.simbolo, operacion.precio_entrada)
            no_realizado += (precio - operacion.precio_entrada) * operacion.acciones * escala

        equidad = inicial + realizado + no_realizado
        pico = max(pico, equidad)
        curva.append(
            Dia(
                fecha=fecha,
                equidad=equidad,
                pico=pico,
                drawdown=(pico - equidad) / pico if pico > 0 else 0.0,
                realizado_dia=realizado_dia,
                realizado_mes=realizado_mes,
                no_realizado=no_realizado,
                abiertas=len(abiertas),
            )
        )
        equidad_previa = equidad

    return curva


def tocados(curva: Sequence[Dia]) -> Dict[str, List[Dia]]:
    """Los días en que cada freno habría saltado, con la semántica de produccion.

    Replica ``RiskManager.evaluar_limites``: el diario suma lo realizado HOY más
    TODO el no realizado; el mensual usa solo lo realizado; el drawdown, la
    equidad a precio de mercado.

    Args:
        curva: La curva diaria.

    Returns:
        ``{"drawdown": [...], "mensual": [...], "diario": [...]}``.
    """
    resultado: Dict[str, List[Dia]] = {"drawdown": [], "mensual": [], "diario": []}
    for dia in curva:
        if dia.equidad <= 0:
            continue
        if dia.drawdown >= MAX_DRAWDOWN:
            resultado["drawdown"].append(dia)
        if dia.realizado_mes < 0 and abs(dia.realizado_mes) / dia.equidad >= MAX_MENSUAL:
            resultado["mensual"].append(dia)
        diario = dia.realizado_dia + dia.no_realizado
        if diario < 0 and abs(diario) / dia.equidad >= MAX_DIARIO:
            resultado["diario"].append(dia)
    return resultado


def episodios(dias: Sequence[Dia]) -> List[List[Dia]]:
    """Agrupa días tocados en episodios: rachas de días hábiles consecutivos.

    Un freno que salta tres días seguidos es UN episodio para el usuario —una
    sola pausa—, no tres. Contar días inflaría la cifra que importa.

    Args:
        dias: Días tocados, en orden.

    Returns:
        Lista de episodios.
    """
    grupos: List[List[Dia]] = []
    for dia in dias:
        if grupos and _consecutivos(grupos[-1][-1].fecha, dia.fecha):
            grupos[-1].append(dia)
        else:
            grupos.append([dia])
    return grupos


def _consecutivos(anterior: str, siguiente: str) -> bool:
    """``True`` si dos fechas están a 5 días naturales o menos (cubre fines de semana)."""
    a = date.fromisoformat(anterior)
    b = date.fromisoformat(siguiente)
    return 0 < (b - a).days <= 5


def _cierres(datos: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    """``{simbolo: {fecha: cierre}}`` desde los datos cargados."""
    return {
        simbolo: {
            _fecha(fecha): float(cierre)
            for fecha, cierre in zip(barras["date"], barras["close"])
        }
        for simbolo, (barras, _) in datos.items()
    }


def _operaciones(
    datos: Dict[str, Any], cadencia: Optional[frozenset]
) -> List[Operacion]:
    """Recorre los símbolos con la configuración de produccion."""
    params = parametros_de_produccion(
        deslizamiento=0.0,
        modelo_de_llenado=True,
        margen_entrada=MARGEN_ENTRADA,
        dias_de_evaluacion=cadencia,
    )
    todas: List[Operacion] = []
    for simbolo, (barras, confluencias) in sorted(datos.items()):
        resultado = repetir_senales(
            simbolo=simbolo,
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )
        todas.extend(resultado.operaciones)
    # Por SALIDA: `caida_maxima_pct` suma el P&L en el orden que recibe, y una
    # pérdida se realiza al salir. Hasta el 28/10/2026 decía `fecha_entrada`, y
    # la "caída del estudio" de M-44 salía de otro orden. `curva_diaria` acepta
    # cualquiera.
    todas.sort(key=lambda operacion: (_fecha(operacion.fecha_salida), operacion.simbolo))
    return todas


def _imprimir(nombre: str, operaciones: List[Operacion], curva: List[Dia]) -> None:
    """Imprime el bloque de una cota de cadencia."""
    print()
    print("-" * 90)
    print(f"  {nombre}")
    print("-" * 90)
    if not curva:
        print("    sin datos")
        return

    peor = max(curva, key=lambda dia: dia.drawdown)
    print(f"    operaciones: {len(operaciones)} | sesiones: {len(curva)}")
    print(
        f"    caída del estudio (realizado, patrimonio fijo): "
        f"{caida_maxima_pct(operaciones):.2%}"
    )
    print(
        f"    caída A PRECIO DE MERCADO, compuesta:           "
        f"{peor.drawdown:.2%}  el {peor.fecha}  ({peor.abiertas} abiertas)"
    )
    peor_mes = min(curva, key=lambda dia: dia.realizado_mes / dia.equidad)
    peor_dia = min(curva, key=lambda dia: (dia.realizado_dia + dia.no_realizado) / dia.equidad)
    print(
        f"    peor mes realizado:   {peor_mes.realizado_mes / peor_mes.equidad:+.2%}"
        f"  ({peor_mes.fecha[:7]})"
    )
    print(
        f"    peor 'diario' (realizado hoy + todo lo abierto): "
        f"{(peor_dia.realizado_dia + peor_dia.no_realizado) / peor_dia.equidad:+.2%}"
        f"  el {peor_dia.fecha}"
    )

    print()
    for clave, limite in (
        ("drawdown", MAX_DRAWDOWN),
        ("mensual", MAX_MENSUAL),
        ("diario", MAX_DIARIO),
    ):
        dias = tocados(curva)[clave]
        grupos = episodios(dias)
        if not dias:
            print(f"    freno {clave:<9} ({limite:.0%}): NO salta nunca")
            continue
        print(
            f"    freno {clave:<9} ({limite:.0%}): SALTA — {len(grupos)} episodio(s), "
            f"{len(dias)} sesión(es)"
        )
        for grupo in grupos[:6]:
            print(
                f"        {grupo[0].fecha} -> {grupo[-1].fecha}  "
                f"({len(grupo)} ses, peor drawdown {max(d.drawdown for d in grupo):.1%})"
            )
        if len(grupos) > 6:
            print(f"        ... y {len(grupos) - 6} más")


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

    datos = cargar_datos(
        Path(argv[1]), Path(argv[2]), silencioso=True, simbolos=simbolos_de_produccion()
    )
    if not datos:
        print("ERROR: no hay símbolos de produccion con velas y confluencia")
        return 1

    print()
    print("=" * 90)
    print("¿SALTAN LOS FRENOS DE PÉRDIDA EN LA TRAYECTORIA NORMAL DE LA ESTRATEGIA?")
    print("=" * 90)
    print(f"  símbolos de produccion: {len(datos)} | {', '.join(sorted(datos))}")
    print(
        f"  frenos: drawdown {MAX_DRAWDOWN:.0%} | mensual {MAX_MENSUAL:.0%} | "
        f"diario {MAX_DIARIO:.0%}"
    )
    print("  Modelo de llenado, límite al 0,6%, R:B 4.0 de produccion.")

    cierres = _cierres(datos)
    for nombre, cadencia in (
        ("COTA ALTA — sin filtro de cadencia (~2,5x la real)", None),
        ("COTA BAJA — cadencia real (1 de los 2 ciclos)", CADENCIA_REAL),
    ):
        operaciones = _operaciones(datos, cadencia)
        _imprimir(nombre, operaciones, curva_diaria(operaciones, cierres))

    print()
    print("CÓMO LEERLO, declarado antes de correr:")
    print("  - se predijo drawdown 8-12% (NO salta), mensual NO salta, y el")
    print("    diario como el único candidato, por sumar TODO el no realizado.")
    print("  - un freno que salta en la trayectoria NORMAL significa que el bot")
    print("    se pausa donde el estudio sigue operando: sus P&L divergen ahí.")
    print("  - la caída del estudio y la de precio de mercado se imprimen juntas")
    print("    para ver cuánto subestima la primera.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
