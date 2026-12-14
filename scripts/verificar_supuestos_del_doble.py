#!/usr/bin/env python3
"""Verificación de campo: ¿el doble de IB de las pruebas se porta como IB?

POR QUÉ EXISTE ESTE SCRIPT
==========================
Las pruebas usan `IBFalso` (tests/conftest.py) en lugar de IBGateway. El
26/10/2026 ese doble se separó DOS veces de IB real, y en las dos un mutante
sobrevivió porque la prueba no reproducía el caso:

* Lo que este cliente colocaba NO aparecía en `openTrades()` del doble.
  En IB sí aparece. Hoy es opcional en el doble (`colocadas_en_sesion`).
* Sin conexión, preparar un contrato no fallaba en el doble. En producción
  sí: *"No se pudo calificar el contrato de MSFT: Not connected"*.

Este script confirma contra IB real los supuestos de los que dependen las
pruebas de protección y cancelación, para que el doble se pueda corregir con
hechos y no con memoria.

LOS SUPUESTOS
=============
S1. Una orden colocada por este cliente aparece en `openTrades()`.
S2. `cancelOrder` deja la orden en `PendingCancel` de forma SÍNCRONA (lo
    modela `IBFalso.cancelOrder`, y de eso depende todo `cancelar_ventas_vivas_de`).
S3. Tras ceder el control (`ib.sleep`), la orden llega a `Cancelled`, sale de
    `openTrades()` y sigue en `trades()`.
S4. Sin conexión, calificar un contrato y colocar una orden LANZAN.

SALVAGUARDAS
============
* Aborta si la cuenta no es de paper (`DU`/`DF`).
* Símbolo que el bot NO vigila (`F`), clientId propio, 1 acción.
* La orden es una COMPRA LÍMITE muy por debajo del mercado: no puede llenarse.
  Aborta si el límite no queda por debajo del 30% del último cierre.
* No necesita el mercado abierto: fuera de horario IB retiene la orden, y se
  cancela enseguida.
* La limpieza corre en `finally`: cancela cualquier orden de `F` de este
  cliente que quede viva, pase lo que pase.

Uso (en el droplet, con IBGateway corriendo; lo ejecuta el usuario):
    ~/ib-bot/venv/bin/python scripts/verificar_supuestos_del_doble.py

Salida: 0 si los cuatro supuestos se confirman; 1 si alguno no (el doble debe
ajustarse) o si abortó.
"""

from __future__ import annotations

import sys
from typing import Dict, List, Optional

from ib_insync import IB, LimitOrder, Stock

HOST = "127.0.0.1"
PUERTO = 4001
CLIENT_ID = 84          # libre: ver tests/test_client_ids.py
SIMBOLO = "F"            # Ford: NO está en symbols_config.yaml
PRECIO_LIMITE = 1.00
TOPE_LIMITE_SOBRE_CIERRE = 0.30
PREFIJOS_PAPER = ("DU", "DF")
TERMINALES = {"Cancelled", "ApiCancelled", "Filled"}


def ultimo_cierre(ib: IB, contrato: Stock) -> Optional[float]:
    """Último cierre diario, sin suscripción de datos."""
    velas = ib.reqHistoricalData(
        contrato, endDateTime="", durationStr="5 D", barSizeSetting="1 day",
        whatToShow="TRADES", useRTH=True,
    )
    return float(velas[-1].close) if velas else None


def esperar_terminal(ib: IB, trade, segundos: float = 10.0) -> str:
    """Cede el control al bucle de eventos hasta que la orden muera o venza el plazo."""
    transcurrido = 0.0
    while trade.orderStatus.status not in TERMINALES and transcurrido < segundos:
        ib.sleep(0.5)
        transcurrido += 0.5
    return trade.orderStatus.status


def limpiar(ib: IB) -> None:
    """Cancela cualquier orden de SIMBOLO de este cliente que siga viva."""
    if not ib.isConnected():
        ib.connect(HOST, PUERTO, clientId=CLIENT_ID, timeout=20)
    for trade in ib.openTrades():
        if trade.contract.symbol == SIMBOLO:
            ib.cancelOrder(trade.order)
            print(f"  limpieza: cancelada la orden {trade.order.orderId}")
    ib.sleep(2)


def main() -> int:
    ib = IB()
    veredictos: Dict[str, bool] = {}
    try:
        ib.connect(HOST, PUERTO, clientId=CLIENT_ID, timeout=20)
        cuentas: List[str] = ib.managedAccounts()
        cuenta = cuentas[0] if cuentas else ""
        if not cuenta.startswith(PREFIJOS_PAPER):
            print(f"ABORTADO: la cuenta '{cuenta[:2]}***' no parece de paper trading.")
            return 1
        print(f"conectado a {cuenta[:2]}***{cuenta[-3:]} con clientId {CLIENT_ID}")

        contrato = ib.qualifyContracts(Stock(SIMBOLO, "SMART", "USD"))[0]
        cierre = ultimo_cierre(ib, contrato)
        if cierre is None or PRECIO_LIMITE > cierre * TOPE_LIMITE_SOBRE_CIERRE:
            print(f"ABORTADO: el límite {PRECIO_LIMITE} no queda lejos del cierre {cierre}.")
            return 1
        print(f"último cierre de {SIMBOLO}: {cierre:.2f}; límite {PRECIO_LIMITE:.2f}: no puede llenarse")

        orden = LimitOrder("BUY", 1, PRECIO_LIMITE)
        orden.tif = "DAY"
        trade = ib.placeOrder(contrato, orden)
        ib.sleep(2)
        abiertas = [t.order.orderId for t in ib.openTrades()]
        veredictos["S1 lo colocado aparece en openTrades()"] = orden.orderId in abiertas
        print(f"orden {orden.orderId}: estado {trade.orderStatus.status}; en openTrades: {orden.orderId in abiertas}")

        ib.cancelOrder(orden)
        estado_inmediato = trade.orderStatus.status
        veredictos["S2 cancelOrder deja PendingCancel al instante"] = estado_inmediato == "PendingCancel"
        print(f"estado justo tras cancelOrder: {estado_inmediato}")

        final = esperar_terminal(ib, trade)
        sigue_abierta = orden.orderId in [t.order.orderId for t in ib.openTrades()]
        en_sesion = orden.orderId in [t.order.orderId for t in ib.trades()]
        veredictos["S3 llega a Cancelled, sale de openTrades y sigue en trades()"] = (
            final in ("Cancelled", "ApiCancelled") and not sigue_abierta and en_sesion
        )
        print(f"estado final: {final}; en openTrades: {sigue_abierta}; en trades(): {en_sesion}")

        ib.disconnect()
        try:
            ib.qualifyContracts(Stock(SIMBOLO, "SMART", "USD"))
            califica_lanza = False
        except Exception as error:  # se espera ConnectionError
            califica_lanza = True
            print(f"sin conexión, qualifyContracts lanza: {type(error).__name__}: {error}")
        try:
            ib.placeOrder(contrato, LimitOrder("BUY", 1, PRECIO_LIMITE))
            coloca_lanza = False
        except Exception as error:
            coloca_lanza = True
            print(f"sin conexión, placeOrder lanza: {type(error).__name__}: {error}")
        veredictos["S4 sin conexión, calificar y colocar lanzan"] = califica_lanza and coloca_lanza

    finally:
        try:
            limpiar(ib)
        finally:
            ib.disconnect()

    print("\nVEREDICTOS")
    for nombre, valor in veredictos.items():
        print(f"  {'SI' if valor else 'NO'}  {nombre}")
    todos = len(veredictos) == 4 and all(veredictos.values())
    print("\n" + ("Los cuatro supuestos del doble se confirman contra IB real." if todos
                  else "ALGÚN SUPUESTO NO SE CONFIRMA: ajustar IBFalso antes de fiarse de sus pruebas."))
    return 0 if todos else 1


if __name__ == "__main__":
    sys.exit(main())
