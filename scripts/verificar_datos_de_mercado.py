#!/usr/bin/env python3
"""Verificación de campo: ¿llegan precios con el tipo de dato configurado?

POR QUÉ EXISTE ESTE SCRIPT
==========================
El pre-market del lunes 17/08/2026 corrió entero sin un solo precio. IB
respondía:

    Error 10089: Requested market data requires additional subscription for
                 API. ... Delayed market data is available.

La cuenta no tiene datos en tiempo real. IB ofrece los diferidos pero **no los
entrega si no se piden** con ``reqMarketDataType``. El bot ahora los pide, y
esta suposición hay que confirmarla contra un IBGateway real:

    Con reqMarketDataType(3), ¿IB entrega precio para NVDA y TTWO?

No sirve mirar el log del bot para comprobarlo: si no hay posiciones abiertas,
el bot no consulta mercado, y la ausencia de ``Error 10089`` significa "nadie
preguntó", no "funciona".

QUÉ HACE
========
1. Se conecta a IBGateway con un clientId propio.
2. Pide cada tipo de dato (en vivo y diferido) y compara qué entrega IB.
3. Informa precio, tipo de dato realmente servido y estado de halt (tick 49).

SALVAGUARDAS
============
* **Solo lectura.** No coloca, modifica ni cancela ninguna orden. No hay ninguna
  ruta en este script que pueda mover capital.
* Aborta si la cuenta conectada no es de tipo paper.
* Usa un clientId distinto del que usa el bot, así que no le roba la sesión.
* Cancela sus propias suscripciones de datos en `finally`.

Uso:  python scripts/verificar_datos_de_mercado.py
"""

from __future__ import annotations

import sys
from typing import Any, Dict, List, Optional, Tuple

from ib_insync import IB, Stock

HOST = "127.0.0.1"
PUERTO = 4001
CLIENT_ID = 79          # distinto del 1 del bot y del 77 del script de OCA
SIMBOLOS = ("NVDA", "TTWO")
PREFIJOS_PAPER = ("DU", "DF")
SEGUNDOS_DE_ESPERA = 10.0

NOMBRE_TIPO = {
    0: "no informado",
    1: "en vivo",
    2: "congelado",
    3: "diferido (~15 min)",
    4: "diferido y congelado",
}


def _es_numero_util(valor: Any) -> bool:
    """Comprueba que un tick de IB sea un precio aprovechable.

    Args:
        valor: Valor devuelto por el ticker.

    Returns:
        ``True`` si es un número positivo y no ``NaN``.
    """
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return False
    # (numero == numero) descarta NaN, que es lo que IB manda cuando no hay dato.
    return numero == numero and numero > 0


def _leer_precio(ticker: Any) -> Tuple[Optional[float], str]:
    """Extrae el primer precio utilizable del ticker, igual que el bot.

    Args:
        ticker: Ticker de ib_insync.

    Returns:
        Tupla (precio, nombre del campo del que se obtuvo).
    """
    for nombre in ("last", "close"):
        if _es_numero_util(getattr(ticker, nombre, None)):
            return float(getattr(ticker, nombre)), nombre
    try:
        if _es_numero_util(ticker.marketPrice()):
            return float(ticker.marketPrice()), "marketPrice()"
    except Exception:  # pragma: no cover - ib_insync puede lanzar sin datos
        pass
    return None, "ninguno"


def _probar_tipo(ib: IB, tipo: int) -> List[Dict[str, Any]]:
    """Pide un tipo de dato de mercado y mide qué devuelve IB.

    Args:
        ib: Conexión viva.
        tipo: 1 en vivo, 2 congelado, 3 diferido, 4 diferido y congelado.

    Returns:
        Una fila de resultados por símbolo.
    """
    print(f"\n--- reqMarketDataType({tipo}) = {NOMBRE_TIPO[tipo]} ---")
    ib.reqMarketDataType(tipo)

    contratos = {s: Stock(s, "SMART", "USD", primaryExchange="NASDAQ") for s in SIMBOLOS}
    ib.qualifyContracts(*contratos.values())

    tickers = {s: ib.reqMktData(c, "", False, False) for s, c in contratos.items()}
    ib.sleep(SEGUNDOS_DE_ESPERA)

    filas: List[Dict[str, Any]] = []
    try:
        for simbolo, ticker in tickers.items():
            precio, origen = _leer_precio(ticker)
            halted = getattr(ticker, "halted", float("nan"))
            servido = int(getattr(ticker, "marketDataType", 0) or 0)
            filas.append(
                {
                    "simbolo": simbolo,
                    "tipo_pedido": tipo,
                    "tipo_servido": servido,
                    "precio": precio,
                    "origen": origen,
                    "halted": halted,
                }
            )
            print(
                f"  {simbolo:6} precio={precio if precio is not None else 'NINGUNO':>10}"
                f"  (de {origen})"
                f"  tipo servido={servido} ({NOMBRE_TIPO.get(servido, '?')})"
                f"  halted={halted}"
            )
    finally:
        # Sin esto quedan suscripciones colgando en la sesión de IB.
        for contrato in contratos.values():
            try:
                ib.cancelMktData(contrato)
            except Exception as error:  # pragma: no cover
                print(f"  (aviso: no se pudo cancelar la suscripción: {error})")

    return filas


def main() -> int:
    """Ejecuta la verificación.

    Returns:
        ``0`` si al menos un tipo de dato entregó precio para los dos símbolos.
    """
    ib = IB()
    print(f"Conectando a IBGateway {HOST}:{PUERTO} (clientId={CLIENT_ID})...")
    try:
        ib.connect(HOST, PUERTO, clientId=CLIENT_ID, timeout=20)
    except Exception as error:
        print(f"ERROR: no se pudo conectar: {type(error).__name__}: {error}")
        return 1

    try:
        cuentas = list(ib.managedAccounts() or [])
        if not cuentas:
            print("ERROR: IBGateway no reporta ninguna cuenta.")
            return 1

        cuenta = cuentas[0]
        if not cuenta.startswith(PREFIJOS_PAPER):
            print(
                f"ABORTADO: la cuenta conectada ({cuenta[:2]}***) no parece paper. "
                f"Este script solo se ejecuta contra paper."
            )
            return 1
        print(f"Cuenta paper confirmada: {cuenta[:2]}***{cuenta[-3:]}")

        resultados: List[Dict[str, Any]] = []
        for tipo in (1, 3):
            resultados.extend(_probar_tipo(ib, tipo))

        print("\n=== VEREDICTO ===")
        con_precio = [f for f in resultados if f["precio"] is not None]
        if not con_precio:
            print(
                "NINGÚN tipo de dato entregó precio. La cuenta no tiene datos de\n"
                "mercado ni siquiera diferidos: hay que contratarlos en IB antes de\n"
                "que el bot pueda ejecutar una entrada."
            )
            return 2

        for tipo in (1, 3):
            del_tipo = [f for f in resultados if f["tipo_pedido"] == tipo]
            ok = [f for f in del_tipo if f["precio"] is not None]
            print(
                f"  reqMarketDataType({tipo}) → {len(ok)}/{len(del_tipo)} símbolos con precio"
            )

        servidos = {f["tipo_servido"] for f in con_precio}
        print(f"  tipos realmente servidos por IB: {sorted(servidos)}")
        if servidos == {1}:
            print(
                "\n  La cuenta SÍ tiene datos en vivo: se puede dejar\n"
                "  allow_execution_with_delayed_price en false sin bloquear nada."
            )
        elif 1 not in servidos:
            print(
                "\n  Solo hay dato NO en vivo. Con la configuración actual el bot\n"
                "  BLOQUEARÁ las entradas de NVDA a propósito. Para operar hace\n"
                "  falta contratar datos en IB, o asumir el riesgo del desfase."
            )
        return 0
    finally:
        ib.disconnect()
        print("\nDesconectado.")


if __name__ == "__main__":
    sys.exit(main())
