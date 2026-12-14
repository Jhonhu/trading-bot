#!/usr/bin/env python3
"""Verificación de campo: ¿de verdad desaparecen las patas de protección?

POR QUÉ EXISTE ESTE SCRIPT
==========================
El cierre manual (`/cerrar` + `/cerrar_confirmar`) descansa sobre una
secuencia que ningún test simulado puede confirmar:

    Al cancelar las dos patas de un bracket OCA y RELEER `openTrades()`,
    ¿IB las hace desaparecer de verdad, o puede quedar una SELL viva que
    una relectura demasiado optimista daría por muerta?

Los 615 tests unitarios simulan la respuesta de IB con dobles de prueba.
Pero la cancelación la ejecuta el servidor de IB, no el bot, y este
proyecto ya aprendió dos veces que esa frontera es donde viven los fallos
que ningún doble reproduce:

* El vínculo OCA solo se pudo confirmar con un fill real, después de
  semanas de tests simulados que no probaban nada.
* `scripts/verificar_modificacion_oca.py` descubrió contra un IBGateway
  real que modificar una pata OCA devuelve `Error 10326: OCA group
  revision is not allowed` **y cancela la orden** — dejando 10 acciones
  con protección cero. Ese hallazgo fue el que forzó el diseño de
  cancelar-y-vender sobre el que se apoya todo el cierre manual.

Si una SELL de protección sobrevive a su cancelación y la venta a mercado
se coloca de todos modos, la cuenta puede quedar CORTA — exactamente el
escenario contra el que `cancelar_ventas_vivas_de` (relectura obligatoria
de `openTrades()`) existe para proteger. Este script es lo que convierte
"los tests pasan" en "lo vi pasar".

QUÉ HACE
========
1. Coloca un bracket real en la cuenta PAPER (compra marketable, se llena,
   más stop y target enlazados por OCA).
2. Lee y anota el `orderId` y el `ocaGroup` de las dos patas.
3. Ejecuta la MISMA secuencia que `cancelar_ventas_vivas_de`: cancela
   ambas patas y relee `openTrades()` para comprobar que ninguna SELL de
   `F` sigue viva.
4. Vende las 10 acciones a mercado.
5. Relee posiciones y órdenes abiertas para confirmar que la cuenta quedó
   plana y sin ninguna orden suelta de `F`.
6. Limpia: deja la cuenta plana y sin órdenes sueltas, pase lo que pase.

SALVAGUARDAS
============
* Aborta si la cuenta conectada no es de tipo paper.
* Usa un símbolo que el bot NO vigila (`F` no está en symbols_config.yaml),
  para no interferir con trading-bot.service.
* Usa un clientId distinto del que usa el bot y del que usa el script de OCA.
* Cantidad mínima.
* La limpieza corre en `finally`: si alguna pata sobrevivió a su
  cancelación o quedó una posición residual, este script la retira
  explícitamente antes de salir.
* Se niega a correr si el mercado regular está cerrado, y lo comprueba
  ANTES de conectar a IB. La entrada es una compra marketable con
  `tif="DAY"`: fuera de horario, IB la retiene hasta la siguiente sesión,
  la espera de fill agota su plazo, la limpieza cancela todo, y la tabla
  de veredictos terminaría imprimiendo un ❌ que no dice nada del diseño.
  Ese ❌ es el más caro de los falsos negativos: bloquea un despliegue
  bueno o, si alguien aprende a ignorarlo, enseña a ignorar también el
  ❌ real. `abortar_si_mercado_cerrado` existe para que un mercado cerrado
  nunca se disfrace de veredicto.

Uso:  python verificar_cierre_manual.py

Códigos de salida:
    0  La prueba corrió completa. El resultado real está en la tabla de
       veredictos y en `verificacion_cierre_manual_resultado.json`.
    1  Abortó antes de completarse (cuenta no-paper, sin precio, entrada
       sin llenar, etc.) o corrió completa y encontró un veredicto ❌.
    2  No llegó a correr: el mercado regular estaba cerrado. No es un
       veredicto sobre la funcionalidad — vuelve a correr la prueba en
       horario regular.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from ib_insync import IB, MarketOrder, Stock

# `scripts/` no es un paquete: hay que añadir la raíz del proyecto a
# sys.path antes de poder reutilizar `src.timeutils`. Sin esto, el import
# de abajo falla según desde qué directorio se invoque este archivo.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.timeutils import ahora_mercado, mercado_abierto  # noqa: E402

# --- Parámetros de la prueba ------------------------------------------------
HOST = "127.0.0.1"
PUERTO = 4001
CLIENT_ID = 78          # distinto del 1 del bot y del 77 del script de OCA
SIMBOLO = "F"            # Ford: barato, líquido, y NO está en symbols_config.yaml
CANTIDAD = 10
PREFIJOS_PAPER = ("DU", "DF")   # cuentas paper de IB
ZONA_MERCADO = ZoneInfo("America/New_York")  # igual que config.market_timezone
EXIT_MERCADO_CERRADO = 2  # distinto de 0 (corrió) y 1 (abortó o encontró ❌)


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
                "accion": trade.order.action,
                "tipo": trade.order.orderType,
                "cantidad": float(trade.order.totalQuantity),
                "ocaGroup": trade.order.ocaGroup,
                "ocaType": trade.order.ocaType,
                "estado": trade.orderStatus.status,
                "ejecutado": float(trade.orderStatus.filled or 0),
            }
    return None


def ventas_vivas_de(ib: IB, simbolo: str) -> List[int]:
    """Lista los `orderId` de toda SELL abierta de ``simbolo`` según IB ahora mismo.

    Es la MISMA relectura que hace `OrderExecutor.cancelar_ventas_vivas_de`:
    no basta con que `cancelOrder` no haya lanzado una excepción, porque IB
    puede aceptar la petición y dejar la orden viva. La única fuente de
    verdad es lo que `openTrades()` reporta después.

    Args:
        ib: Cliente conectado.
        simbolo: Ticker a comprobar.

    Returns:
        Lista de `orderId` de órdenes SELL de ``simbolo`` aún abiertas.
    """
    return sorted(
        int(getattr(t.order, "orderId", 0) or 0)
        for t in ib.openTrades()
        if str(t.order.action).upper() == "SELL" and t.contract.symbol == simbolo
    )


def imprimir_tabla_veredictos(registro: Registro, cuenta_enmascarada: str) -> None:
    """Imprime la tabla final de veredictos, con fecha, cuenta y símbolo.

    Args:
        registro: Bitácora con los veredictos ya anotados.
        cuenta_enmascarada: Cuenta en formato `DU*******` — nunca el número
            completo.
    """
    fecha = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    claves = [
        ("a_patas_desaparecieron", "¿Desaparecieron las dos patas de openTrades()?"),
        ("b_venta_se_lleno", "¿Se llenó la venta a mercado?"),
        ("c_cuenta_plana_sin_ordenes", "¿Queda la cuenta plana y sin órdenes de F?"),
    ]

    print("\n===== VEREDICTO: verificación de campo del cierre manual =====")
    print(f"Fecha    {fecha}")
    print(f"Cuenta   {cuenta_enmascarada}")
    print(f"Símbolo  {SIMBOLO}")
    print()

    todos_ok = True
    for clave, pregunta in claves:
        entrada = registro.veredictos.get(clave)
        valor = entrada["valor"] if entrada else "no_ejecutado"
        marca = "✅" if valor is True else ("❌" if valor is False else "⚠️")
        if valor is not True:
            todos_ok = False
        nota = f" — {entrada['nota']}" if entrada and entrada.get("nota") else ""
        print(f"  {marca}  {pregunta}{nota}")

    print()
    if todos_ok:
        print("Los tres veredictos salieron ✅. El diseño del cierre manual queda")
        print("confirmado contra IB real.")
    else:
        print("Al menos un veredicto NO salió ✅.")
        print(">>> ESTA FUNCIONALIDAD NO DEBE DESPLEGARSE. <<<")
        print("El hallazgo vuelve al diseño: no basta con que los tests simulados pasen.")


def abortar_si_mercado_cerrado() -> Optional[int]:
    """Comprueba que el mercado regular esté abierto antes de tocar IB.

    Se llama antes de `ib.connect()` y antes de colocar ninguna orden, a
    propósito: la entrada de este script es una compra marketable con
    `tif="DAY"`, y fuera de horario regular IB la retiene hasta la
    siguiente sesión. Sin esta comprobación, la espera de fill agotaría su
    plazo, la limpieza cancelaría todo, y la tabla de veredictos imprimiría
    un ❌ indistinguible del ❌ real —"IB no se comportó como el diseño
    asume"—. Confundir ambos es más caro que no correr la prueba: bloquea
    un despliegue bueno o, peor, enseña a ignorar la tabla.

    Returns:
        El código de salida a devolver si el mercado está cerrado, o
        ``None`` si está abierto y la prueba puede continuar.
    """
    momento = ahora_mercado(ZONA_MERCADO)
    if mercado_abierto(momento):
        return None

    hora_texto = momento.strftime("%Y-%m-%d %H:%M %Z")
    print(f"\nNO SE EJECUTÓ: el mercado regular está cerrado ({hora_texto}).")
    print(
        "No se conectó a IB ni se colocó ninguna orden. La entrada de esta "
        "prueba es una compra marketable con tif=\"DAY\": fuera de horario "
        "regular IB la retiene hasta la siguiente sesión, y la espera de "
        "fill agotaría su plazo sin que eso diga nada sobre el diseño del "
        "cierre manual."
    )
    print(
        "Esto NO es un veredicto sobre la funcionalidad. Vuelve a correr "
        "esta prueba en horario regular (9:30-16:00 hora de mercado, ya "
        "descontando festivos y cierres anticipados)."
    )
    return EXIT_MERCADO_CERRADO


def main() -> int:
    """Ejecuta la verificación completa.

    Returns:
        Código de salida: 0 si la prueba corrió completa, 1 si abortó antes
        de completarse o corrió completa y encontró un veredicto ❌, 2 si no
        llegó a correr porque el mercado regular estaba cerrado (ver
        `abortar_si_mercado_cerrado`).
    """
    codigo_mercado_cerrado = abortar_si_mercado_cerrado()
    if codigo_mercado_cerrado is not None:
        return codigo_mercado_cerrado

    registro = Registro()
    ib = IB()
    contrato = None
    cuenta_enmascarada = "??***???"

    try:
        # ── Conexión y salvaguardas ───────────────────────────────────────
        ib.connect(HOST, PUERTO, clientId=CLIENT_ID, timeout=20)
        cuentas = ib.managedAccounts()
        cuenta = cuentas[0] if cuentas else ""
        cuenta_enmascarada = f"{cuenta[:2]}***{cuenta[-3:]}" if len(cuenta) >= 5 else "??***???"
        registro.paso("conexion", cuentas=len(cuentas), cuenta=cuenta_enmascarada)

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

        # ── PASO 1: colocar el bracket real ───────────────────────────────
        # Margen amplio: con datos retrasados el precio puede estar hasta 15
        # minutos viejo, y la entrada TIENE que llenarse para que haya
        # posición que proteger y luego cerrar. En paper el sobrecoste es
        # irrelevante.
        limite_entrada = round(precio * 1.03, 2)
        target = round(precio * 1.15, 2)
        stop = round(precio * 0.85, 2)
        # `%f` (microsegundos) evita colisión de ocaGroup si el script se
        # relanza dentro del mismo segundo (p. ej. tras un aborto rápido).
        oca = f"VERIF-CIERRE-{datetime.now(timezone.utc):%H%M%S%f}"

        # `ib.bracketOrder()` —no construir las tres órdenes a mano— es lo
        # que da a takeProfit/stopLoss su `parentId` hacia la entrada. Sin
        # ese vínculo, `transmit=False` en la entrada no retiene nada: IB
        # trataría las tres como órdenes independientes y las dos SELL
        # saldrían de inmediato, antes de que exista posición que vendan.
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
        # ORDEN DE COLOCACIÓN: ascendente por orderId. IB exige que los
        # orderId lleguen en orden creciente; enviarlos fuera de orden hace
        # que IB rechace el último con "Error 103: Duplicate order id". La
        # última en enviarse es la que transmite y activa todo el grupo.
        bracket.takeProfit.transmit = False
        bracket.stopLoss.transmit = True

        trade_padre = ib.placeOrder(contrato, bracket.parent)
        trade_target = ib.placeOrder(contrato, bracket.takeProfit)
        trade_stop = ib.placeOrder(contrato, bracket.stopLoss)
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
            print("\nABORTADO: la entrada no se llenó; sin posición no hay nada que cerrar.")
            return 1

        # ── PASO 2: leer y anotar las dos patas ───────────────────────────
        ib.sleep(2)
        antes_stop = leer_orden(ib, trade_stop.order.orderId)
        antes_target = leer_orden(ib, trade_target.order.orderId)
        registro.paso("patas_antes", stop=antes_stop, target=antes_target)

        if not antes_stop or not antes_target:
            print("\nABORTADO: no se localizaron ambas patas de protección activas.")
            return 1

        # ── PASO 3: secuencia de cierre — cancelar y RELEER openTrades() ──
        # Esto es literalmente `cancelar_ventas_vivas_de`: se pide la
        # cancelación de las dos patas y, en vez de confiar en que la
        # llamada tuvo éxito, se vuelve a preguntar a IB qué SELL de F
        # sigue viva.
        ids_patas = {trade_stop.order.orderId, trade_target.order.orderId}
        for orden in (trade_stop.order, trade_target.order):
            ib.cancelOrder(orden)
        registro.paso("cancelacion_enviada", orderIds=sorted(ids_patas))
        ib.sleep(3)

        vivas = set(ventas_vivas_de(ib, SIMBOLO))
        supervivientes = sorted(ids_patas & vivas)
        registro.paso("relectura_post_cancelacion", vivas=sorted(vivas))

        if supervivientes:
            # Reintento de cancelación antes de decidir nada: IB puede tardar
            # en propagar la cancelación de una pata. Esto NO imita al bot
            # real — `cancelar_ventas_vivas_de` cancela una vez y relee, sin
            # reintentar — es solo un margen extra que se da aquí antes de
            # comprobar el resultado por segunda vez. Lo que SÍ imita al bot
            # real es lo que pasa si, tras este reintento, la pata sigue
            # viva: abortar sin vender nada, igual que
            # `_abortar_por_cancelacion_incompleta`
            # (src/trading/trade_controller.py) hace en producción, porque
            # vender con una pata viva dejaría la cuenta CORTA.
            print(
                "\nAVISO: sobrevivió al menos una pata tras la cancelación "
                f"({supervivientes}). Reintentando antes de decidir."
            )
            for orden in (trade_stop.order, trade_target.order):
                if orden.orderId in supervivientes:
                    ib.cancelOrder(orden)
            ib.sleep(2)

            vivas = set(ventas_vivas_de(ib, SIMBOLO))
            supervivientes = sorted(ids_patas & vivas)
            registro.paso("relectura_tras_reintento", vivas=sorted(vivas))

        patas_desaparecieron = not supervivientes
        registro.veredicto(
            "a_patas_desaparecieron", patas_desaparecieron,
            f"supervivientes={supervivientes or 'ninguna'}",
        )

        if supervivientes:
            # Fail-closed, no un malfuncionamiento del script: una pata de
            # protección que sobrevive a su cancelación (y a un reintento)
            # es precisamente el hallazgo ❌ del veredicto (a) que este
            # script existe para detectar. Se salta PASO 4 a propósito —
            # vender aquí es exactamente el escenario de cuenta CORTA que
            # motiva todo este script — y el `finally` deja la cuenta plana
            # de todos modos.
            print(
                "\nABORTADO A PROPÓSITO tras el hallazgo: sobrevivió al menos "
                f"una pata de protección ({supervivientes}) pese a cancelarla "
                "y reintentar."
            )
            print(
                "Esto NO es un fallo del script: es el hallazgo ❌ del "
                "veredicto (a), y bloquea el despliegue del cierre manual "
                "hasta que se entienda por qué IB no liberó la orden."
            )
            print(
                "No se coloca la venta de PASO 4 porque hacerlo con una "
                "pata viva dejaría la cuenta CORTA. La limpieza en "
                "`finally` se encarga de dejar la cuenta plana."
            )
            return 1

        # ── PASO 4: vender a mercado ───────────────────────────────────────
        orden_venta = MarketOrder("SELL", CANTIDAD)
        orden_venta.tif = "DAY"
        trade_venta = ib.placeOrder(contrato, orden_venta)
        registro.paso("venta_enviada", cantidad=CANTIDAD, orderId=trade_venta.order.orderId)

        for _ in range(30):
            ib.sleep(1)
            if trade_venta.orderStatus.status == "Filled":
                break
        ejecutado = float(trade_venta.orderStatus.filled or 0)
        registro.paso(
            "venta_estado", estado=trade_venta.orderStatus.status, ejecutado=ejecutado,
        )

        venta_llena = trade_venta.orderStatus.status == "Filled" and ejecutado >= CANTIDAD
        registro.veredicto(
            "b_venta_se_lleno", venta_llena,
            f"estado={trade_venta.orderStatus.status} ejecutado={ejecutado}",
        )

        # ── PASO 5: releer posiciones y órdenes abiertas ──────────────────
        ib.sleep(2)
        posiciones = {p.contract.symbol: float(p.position) for p in ib.positions()}
        ordenes_abiertas_f = [
            t.order.orderId for t in ib.openTrades()
            if t.contract.symbol == SIMBOLO and not t.isDone()
        ]
        posicion_final = posiciones.get(SIMBOLO, 0.0)
        registro.paso(
            "estado_final", posicion=posicion_final, ordenes_abiertas=ordenes_abiertas_f,
        )

        cuenta_plana_sin_ordenes = abs(posicion_final) < 1e-6 and not ordenes_abiertas_f
        registro.veredicto(
            "c_cuenta_plana_sin_ordenes", cuenta_plana_sin_ordenes,
            f"posicion={posicion_final} ordenes_abiertas={ordenes_abiertas_f or 'ninguna'}",
        )

        return 0

    except Exception as error:
        print(f"\nERROR durante la prueba: {type(error).__name__}: {error}")
        registro.paso("error", tipo=type(error).__name__, detalle=str(error))
        return 1

    finally:
        # ── Limpieza: la cuenta no puede quedar con órdenes sueltas ───────
        # Cada fase tiene su propio try/except: si una falla (por ejemplo,
        # la venta de la posición residual lanza una excepción), las demás
        # deben seguir corriendo igual. En particular, la relectura final
        # (fase 3) es lo único que le dice al operador en qué estado quedó
        # la cuenta y si tiene que intervenir a mano — no puede quedar
        # silenciada por un fallo en una fase anterior.
        print("\n--- limpieza ---")

        conectado = False
        try:
            conectado = ib.isConnected()
        except Exception as error:
            print(f"  AVISO: no se pudo comprobar la conexión ({error}). Revisa la cuenta a mano.")

        if conectado:
            # Fase 1: cancelar toda orden abierta de F.
            try:
                for trade in list(ib.openTrades()):
                    if trade.contract.symbol == SIMBOLO and not trade.isDone():
                        ib.cancelOrder(trade.order)
                        print(f"  cancelada orden {trade.order.orderId} ({trade.order.orderType})")
                ib.sleep(3)
            except Exception as error:
                print(f"  AVISO: fallo cancelando órdenes de {SIMBOLO} ({error}). Revisa la cuenta a mano.")

            # Fase 2: cerrar cualquier posición residual de F a mercado.
            try:
                restantes = {p.contract.symbol: float(p.position) for p in ib.positions()}
                sobrante = restantes.get(SIMBOLO, 0)
                if sobrante and contrato is not None:
                    accion = "SELL" if sobrante > 0 else "BUY"
                    cierre = ib.placeOrder(contrato, MarketOrder(accion, abs(sobrante)))
                    for _ in range(15):
                        ib.sleep(1)
                        if cierre.orderStatus.status == "Filled":
                            break
                    print(f"  posicion residual de {sobrante} cerrada a mercado")
            except Exception as error:
                print(f"  AVISO: fallo cerrando posición residual de {SIMBOLO} ({error}). Revisa la cuenta a mano.")

            # Fase 3: relectura y confirmación finales. Debe correr SIEMPRE,
            # incluso si las fases 1 o 2 fallaron.
            try:
                ib.sleep(2)
                finales = {p.contract.symbol: float(p.position) for p in ib.positions()}
                abiertas = [t.order.orderId for t in ib.openTrades()
                            if t.contract.symbol == SIMBOLO and not t.isDone()]
                print(f"  posicion final {SIMBOLO}: {finales.get(SIMBOLO, 0)}")
                print(f"  ordenes abiertas {SIMBOLO}: {abiertas or 'ninguna'}")
                registro.paso(
                    "limpieza", posicion=finales.get(SIMBOLO, 0), ordenes_abiertas=len(abiertas)
                )
            except Exception as error:
                print(f"  AVISO: fallo releyendo el estado final de la cuenta ({error}). Revisa la cuenta a mano.")

            try:
                ib.disconnect()
            except Exception as error:
                print(f"  AVISO: fallo al desconectar de IB ({error}).")

        imprimir_tabla_veredictos(registro, cuenta_enmascarada)

        print("\n===== RESULTADO =====")
        print(json.dumps(registro.veredictos, indent=2, ensure_ascii=False))
        with open("verificacion_cierre_manual_resultado.json", "w", encoding="utf-8") as archivo:
            json.dump(
                {"pasos": registro.pasos, "veredictos": registro.veredictos},
                archivo, indent=2, ensure_ascii=False, default=str,
            )


if __name__ == "__main__":
    sys.exit(main())
