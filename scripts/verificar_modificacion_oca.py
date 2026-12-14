#!/usr/bin/env python3
"""Verificación de campo: ¿sobrevive el vínculo OCA a una modificación de cantidad?

POR QUÉ EXISTE ESTE SCRIPT
==========================
El diseño del redimensionamiento in situ descansa sobre una suposición que solo
puede confirmarse contra un IBGateway real:

    Al reenviar una orden con el MISMO orderId y distinta totalQuantity,
    ¿IB acepta la modificación y CONSERVA el ocaGroup?

Si la respuesta es no —si IB rompe el vínculo OCA al modificar— el resultado
serían dos órdenes de protección sueltas sin OCA, que es exactamente el
escenario del stop huérfano que todo el diseño existe para evitar. Se estaría
construyendo el arreglo sobre el fallo que se quiere prevenir.

QUÉ HACE
========
1. Coloca un bracket real en la cuenta PAPER (compra marketable, se llena).
2. Lee el estado de las dos órdenes hijas: cantidades y ocaGroup.
3. Modifica la cantidad de UNA pata (mismo orderId, mismo precio, mismo grupo).
4. Relee desde IB y comprueba (a) aceptación y (b) ocaGroup intacto.
5. Hace ejecutable la otra pata y comprueba (c) si el OCA sigue cancelando
   la pata modificada.
6. Limpia: deja la cuenta plana y sin órdenes sueltas, pase lo que pase.

SALVAGUARDAS
============
* Aborta si la cuenta conectada no es de tipo paper.
* Usa un símbolo que el bot NO vigila, para no interferir con trading-bot.service.
* Usa un clientId distinto del que usa el bot.
* Cantidad mínima.
* La limpieza corre en `finally`: si el OCA no cancela la pata superviviente,
  este script la cancela explícitamente antes de salir.

Uso:  python verificar_modificacion_oca.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ib_insync import IB, LimitOrder, Stock, StopOrder

# --- Parámetros de la prueba ------------------------------------------------
HOST = "127.0.0.1"
PUERTO = 4001
CLIENT_ID = 77          # distinto del 1 que usa el bot
SIMBOLO = "F"           # Ford: barato, líquido, y NO está en symbols_config.yaml
CANTIDAD = 10
CANTIDAD_MODIFICADA = 5
PREFIJOS_PAPER = ("DU", "DF")   # cuentas paper de IB


@dataclass
class Registro:
    """Bitácora de la prueba, para poder documentar el resultado."""

    pasos: List[Dict[str, Any]] = field(default_factory=list)
    veredictos: Dict[str, Any] = field(default_factory=dict)

    def paso(self, nombre: str, **datos: Any) -> None:
        """Anota un paso ejecutado."""
        entrada = {"momento": datetime.now(timezone.utc).isoformat(), "paso": nombre, **datos}
        self.pasos.append(entrada)
        print(f"[{nombre}] " + "  ".join(f"{k}={v}" for k, v in datos.items()))

    def veredicto(self, clave: str, valor: Any, nota: str = "") -> None:
        """Anota un veredicto de la prueba."""
        self.veredictos[clave] = {"valor": valor, "nota": nota}
        marca = {True: "SI", False: "NO"}.get(valor, valor)
        print(f"  >>> {clave}: {marca}  {nota}")


def leer_orden(ib: IB, order_id: int) -> Optional[Dict[str, Any]]:
    """Lee el estado de una orden tal como lo reporta IB.

    Args:
        ib: Cliente conectado.
        order_id: Identificador de la orden.

    Returns:
        Diccionario con cantidad, grupo OCA y estado, o ``None`` si IB ya no la
        lista (lo que normalmente significa que se canceló o se ejecutó).
    """
    for trade in ib.openTrades():
        if trade.order.orderId == order_id:
            return {
                "orderId": trade.order.orderId,
                "tipo": trade.order.orderType,
                "cantidad": float(trade.order.totalQuantity),
                "ocaGroup": trade.order.ocaGroup,
                "ocaType": trade.order.ocaType,
                "precio_lmt": trade.order.lmtPrice,
                "precio_aux": trade.order.auxPrice,
                "estado": trade.orderStatus.status,
                "ejecutado": float(trade.orderStatus.filled or 0),
            }
    return None


def main() -> int:
    """Ejecuta la verificación completa.

    Returns:
        Código de salida: 0 si la prueba se completó, 1 si abortó.
    """
    registro = Registro()
    ib = IB()
    contrato = None
    bracket = None

    try:
        # ── Conexión y salvaguardas ───────────────────────────────────────
        ib.connect(HOST, PUERTO, clientId=CLIENT_ID, timeout=20)
        cuentas = ib.managedAccounts()
        cuenta = cuentas[0] if cuentas else ""
        registro.paso("conexion", cuentas=len(cuentas), cuenta=f"{cuenta[:2]}***{cuenta[-3:]}")

        if not cuenta.startswith(PREFIJOS_PAPER):
            print(f"\nABORTADO: la cuenta '{cuenta[:2]}***' no parece de paper trading.")
            print("Esta prueba coloca órdenes reales. No se ejecuta sobre una cuenta live.")
            return 1

        valores = {v.tag: v.value for v in ib.accountValues(cuenta)}
        registro.paso(
            "cuenta",
            patrimonio=valores.get("NetLiquidation", "?"),
            day_trades_restantes=valores.get("DayTradesRemaining", "?"),
        )

        # ── Precio de referencia ──────────────────────────────────────────
        contrato = ib.qualifyContracts(Stock(SIMBOLO, "SMART", "USD"))[0]

        # La cuenta paper no tiene suscripción de datos en tiempo real para
        # todos los símbolos. Se piden retrasados desde el principio (IB los
        # ofrece sin suscripción) y, si aun así no llegan, se cae al último
        # cierre histórico, que no requiere suscripción de streaming.
        precio = None
        for tipo_datos, etiqueta in ((3, "retrasados"), (4, "retrasados-congelados")):
            try:
                ib.reqMarketDataType(tipo_datos)
                ticker = ib.reqMktData(contrato, "", False, False)
                ib.sleep(6)
                precio = next(
                    (p for p in (ticker.last, ticker.close, ticker.marketPrice())
                     if p and p == p and p > 0),
                    None,
                )
                ib.cancelMktData(contrato)
                if precio:
                    registro.paso("datos_mercado", tipo=etiqueta, precio=round(precio, 2))
                    break
            except Exception as error:
                registro.paso("datos_mercado_fallo", tipo=etiqueta, detalle=str(error)[:80])

        if precio is None:
            velas = ib.reqHistoricalData(
                contrato, endDateTime="", durationStr="2 D", barSizeSetting="1 hour",
                whatToShow="TRADES", useRTH=True, formatDate=1,
            )
            if velas:
                precio = float(velas[-1].close)
                registro.paso("datos_mercado", tipo="historico", precio=round(precio, 2))

        if precio is None:
            print(f"\nABORTADO: no se pudo obtener precio de {SIMBOLO} por ninguna vía.")
            return 1

        registro.paso("precio", simbolo=SIMBOLO, precio=round(precio, 2))

        # ── PASO 1: colocar el bracket ────────────────────────────────────
        # Margen amplio: con datos retrasados el precio puede estar hasta 15
        # minutos viejo, y la entrada TIENE que llenarse para que haya posición
        # que proteger. En paper el sobrecoste es irrelevante.
        limite_entrada = round(precio * 1.03, 2)
        target = round(precio * 1.15, 2)
        stop = round(precio * 0.85, 2)
        oca = f"VERIF-OCA-{datetime.now(timezone.utc):%H%M%S}"

        bracket = ib.bracketOrder(
            action="BUY",
            quantity=CANTIDAD,
            limitPrice=limite_entrada,
            takeProfitPrice=target,
            stopLossPrice=stop,
        )
        bracket.parent.tif = "DAY"
        bracket.parent.transmit = False
        for orden in (bracket.stopLoss, bracket.takeProfit):
            orden.ocaGroup = oca
            orden.ocaType = 1
            orden.tif = "GTC"
        # ORDEN DE COLOCACIÓN: ascendente por orderId.
        #
        # ib_insync asigna parent=N, takeProfit=N+1, stopLoss=N+2. IB exige que
        # los orderId lleguen en orden creciente; enviarlos como N, N+2, N+1
        # hace que IB rechace el último con "Error 103: Duplicate order id".
        # La última en enviarse es la que transmite y activa todo el grupo.
        bracket.takeProfit.transmit = False
        bracket.stopLoss.transmit = True

        trade_padre = ib.placeOrder(contrato, bracket.parent)
        ib.placeOrder(contrato, bracket.takeProfit)
        ib.placeOrder(contrato, bracket.stopLoss)
        registro.paso(
            "bracket_enviado",
            entrada=limite_entrada, stop=stop, target=target, ocaGroup=oca,
        )

        for _ in range(20):
            ib.sleep(1)
            if trade_padre.orderStatus.status == "Filled":
                break
        registro.paso(
            "entrada",
            estado=trade_padre.orderStatus.status,
            ejecutado=float(trade_padre.orderStatus.filled or 0),
        )
        if trade_padre.orderStatus.status != "Filled":
            print("\nABORTADO: la entrada no se llenó; sin posición no hay nada que probar.")
            return 1

        ib.sleep(2)
        antes_stop = leer_orden(ib, bracket.stopLoss.orderId)
        antes_target = leer_orden(ib, bracket.takeProfit.orderId)
        registro.paso("hijas_antes", stop=antes_stop, target=antes_target)

        if not antes_stop or not antes_target:
            print("\nABORTADO: no se localizaron ambas hijas activas.")
            return 1

        # ── PASO 2: modificar la cantidad de UNA pata ─────────────────────
        # Mismo orderId, mismo precio, mismo ocaGroup. Solo cambia totalQuantity.
        bracket.stopLoss.totalQuantity = CANTIDAD_MODIFICADA
        bracket.stopLoss.transmit = True
        ib.placeOrder(contrato, bracket.stopLoss)
        registro.paso(
            "modificacion_enviada",
            orderId=bracket.stopLoss.orderId,
            de=CANTIDAD, a=CANTIDAD_MODIFICADA,
        )
        ib.sleep(4)

        despues_stop = leer_orden(ib, bracket.stopLoss.orderId)
        despues_target = leer_orden(ib, bracket.takeProfit.orderId)
        registro.paso("hijas_despues", stop=despues_stop, target=despues_target)

        # (a) ¿Se aceptó la modificación?
        aceptada = bool(
            despues_stop and abs(despues_stop["cantidad"] - CANTIDAD_MODIFICADA) < 0.001
        )
        registro.veredicto(
            "a_modificacion_aceptada", aceptada,
            f"IB reporta cantidad={despues_stop['cantidad'] if despues_stop else 'orden ausente'}",
        )

        # (b) ¿Sobrevivió el ocaGroup?
        oca_intacto = bool(
            despues_stop and despues_target
            and despues_stop["ocaGroup"] == oca
            and despues_target["ocaGroup"] == oca
            and despues_stop["ocaType"] == 1
        )
        registro.veredicto(
            "b_ocagroup_intacto", oca_intacto,
            f"stop='{despues_stop['ocaGroup'] if despues_stop else '?'}' "
            f"target='{despues_target['ocaGroup'] if despues_target else '?'}' esperado='{oca}'",
        )

        # ── PASO 3: ¿el OCA sigue cancelando tras la modificación? ────────
        # Se hace el profit target inmediatamente ejecutable bajando su límite.
        bracket.takeProfit.lmtPrice = round(precio * 0.85, 2)
        ib.placeOrder(contrato, bracket.takeProfit)
        registro.paso("target_hecho_ejecutable", nuevo_limite=bracket.takeProfit.lmtPrice)

        for _ in range(20):
            ib.sleep(1)
            estado_target = leer_orden(ib, bracket.takeProfit.orderId)
            if estado_target is None:
                break

        ib.sleep(3)
        final_stop = leer_orden(ib, bracket.stopLoss.orderId)
        final_target = leer_orden(ib, bracket.takeProfit.orderId)
        posiciones = {p.contract.symbol: float(p.position) for p in ib.positions()}
        registro.paso(
            "estado_final", stop=final_stop, target=final_target,
            posicion=posiciones.get(SIMBOLO, 0),
        )

        # (c) ¿Se canceló la pata modificada al ejecutarse la otra?
        stop_cancelado = final_stop is None or final_stop["estado"] in (
            "Cancelled", "ApiCancelled", "Inactive",
        )
        # OJO: este veredicto SOLO tiene sentido si (a) pasó. Si la modificación
        # fue rechazada, IB cancela la orden por el propio rechazo, y entonces
        # "el stop desapareció" no demuestra nada sobre el OCA.
        if not aceptada:
            registro.veredicto(
                "c_oca_cancela_tras_modificar", "no_concluyente",
                "La modificación fue rechazada: la desaparición del stop se explica por el "
                "rechazo, no por el vínculo OCA.",
            )
        else:
            registro.veredicto(
                "c_oca_cancela_tras_modificar", stop_cancelado,
                f"estado del stop = "
                f"{final_stop['estado'] if final_stop else 'ya no aparece (cancelada)'}",
            )

        posicion_desprotegida = (
            posiciones.get(SIMBOLO, 0) != 0 and final_stop is None and final_target is None
        )
        registro.veredicto(
            "d_quedo_posicion_desprotegida", posicion_desprotegida,
            f"posición={posiciones.get(SIMBOLO, 0)} con {0 if final_stop is None else 1} "
            f"stop y {0 if final_target is None else 1} target vivos",
        )

        return 0

    except Exception as error:
        print(f"\nERROR durante la prueba: {type(error).__name__}: {error}")
        registro.paso("error", tipo=type(error).__name__, detalle=str(error))
        return 1

    finally:
        # ── Limpieza: la cuenta no puede quedar con órdenes sueltas ───────
        print("\n--- limpieza ---")
        try:
            if ib.isConnected():
                for trade in list(ib.openTrades()):
                    if trade.contract.symbol == SIMBOLO and not trade.isDone():
                        ib.cancelOrder(trade.order)
                        print(f"  cancelada orden {trade.order.orderId} ({trade.order.orderType})")
                ib.sleep(3)

                restantes = {p.contract.symbol: float(p.position) for p in ib.positions()}
                sobrante = restantes.get(SIMBOLO, 0)
                if sobrante:
                    from ib_insync import MarketOrder
                    accion = "SELL" if sobrante > 0 else "BUY"
                    cierre = ib.placeOrder(contrato, MarketOrder(accion, abs(sobrante)))
                    for _ in range(15):
                        ib.sleep(1)
                        if cierre.orderStatus.status == "Filled":
                            break
                    print(f"  posicion residual de {sobrante} cerrada a mercado")

                ib.sleep(2)
                finales = {p.contract.symbol: float(p.position) for p in ib.positions()}
                abiertas = [t.order.orderId for t in ib.openTrades()
                            if t.contract.symbol == SIMBOLO and not t.isDone()]
                print(f"  posicion final {SIMBOLO}: {finales.get(SIMBOLO, 0)}")
                print(f"  ordenes abiertas {SIMBOLO}: {abiertas or 'ninguna'}")
                registro.paso(
                    "limpieza", posicion=finales.get(SIMBOLO, 0), ordenes_abiertas=len(abiertas)
                )
                ib.disconnect()
        except Exception as error:
            print(f"  AVISO: la limpieza falló ({error}). Revisa la cuenta a mano.")

        print("\n===== RESULTADO =====")
        print(json.dumps(registro.veredictos, indent=2, ensure_ascii=False))
        with open("verificacion_oca_resultado.json", "w", encoding="utf-8") as archivo:
            json.dump(
                {"pasos": registro.pasos, "veredictos": registro.veredictos},
                archivo, indent=2, ensure_ascii=False, default=str,
            )


if __name__ == "__main__":
    sys.exit(main())
