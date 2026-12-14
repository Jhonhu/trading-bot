# `/cerrar` — Plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Añadir un cierre manual de posición en dos pasos (`/cerrar` + `/cerrar_confirmar`) que cancele las protecciones de forma verificada antes de vender a mercado.

**Architecture:** `TradeController` orquesta y decide política; `OrderExecutor` habla con IB; `main.py` solo traduce comandos. La confirmación pendiente vive en memoria en el controller. Reutiliza `cerrar_posicion_a_mercado()` y `asegurar_proteccion()`, que ya existen.

**Tech Stack:** Python 3.11, `ib_insync` 0.9.86, pytest, PyYAML.

**Spec:** `docs/superpowers/specs/2026-09-09-cerrar-manual-design.md`

## Global Constraints

- Docstrings Google-style **en español**, type hints en toda firma pública.
- Comentarios que expliquen el **porqué** de cada decisión de riesgo, no el qué.
- Manejo explícito de excepciones. Nada de `except` desnudo.
- Todo módulo nuevo lleva sus tests. Se verifica el rojo antes del verde.
- Cualquier prueba contra el bróker corre **solo en cuenta paper** (`DU`/`DF`).
- **No se sobrescribe `state/` del droplet.** Es estado de producción.
- Sin credenciales ni números de cuenta en archivos versionados.
- Secuencia obligatoria de cierre: **cancelar y verificar → vender**. Nunca al revés (`Error 10326`, ver spec sección 4).
- `cierre_manual` lleva siempre `excluir_de_metricas: true`.

---

## Estructura de archivos

| Archivo | Responsabilidad | Acción |
|---|---|---|
| `src/trading/order_executor.py` | `ResultadoCancelacion` + `cancelar_protecciones_de()` | Modificar |
| `src/trading/trade_controller.py` | `ConfirmacionDeCierre`, `ResultadoCierreManual`, `cerrar_posicion_manual()`, `confirmar_cierre_manual()` | Modificar |
| `src/compliance/trade_journal.py` | `TipoEvento.CIERRE_MANUAL` | Modificar |
| `src/compliance/performance_reporter.py` | Desglose por `motivo_exclusion` | Modificar |
| `src/main.py` | `_cmd_cerrar`, `_cmd_cerrar_confirmar`, tabla y `/ayuda` | Modificar |
| `config.yaml` | `telegram.close_confirmation_seconds` | Modificar |
| `tests/conftest.py` | `IBFalso.cancelOrder` honesto + `cancelaciones_que_fallan` | Modificar |
| `tests/test_cierre_manual.py` | Toda la funcionalidad nueva | Crear |
| `scripts/verificar_cierre_manual.py` | Verificación de campo contra IB real | Crear |

---

## Task 1: Cancelación verificada de protecciones

**Files:**
- Modify: `src/trading/order_executor.py` (añadir tras `cancelar_remanentes_de_entrada`, ~línea 1726)
- Modify: `tests/conftest.py:601-603` (`IBFalso.cancelOrder`)
- Test: `tests/test_cierre_manual.py`

**Interfaces:**
- Consumes: `self.ib.obtener_ordenes_abiertas()`, `self.ib.ib.cancelOrder(orden)`
- Produces: `ResultadoCancelacion(canceladas: List[int], supervivientes: List[int])` con propiedad `completa: bool`; método `OrderExecutor.cancelar_protecciones_de(simbolo: str) -> ResultadoCancelacion`

- [ ] **Step 1: Hacer honesto el doble de IB**

`IBFalso.cancelOrder` hoy solo apunta la orden en una lista; `openTrades()` la sigue devolviendo. Con eso, un test de "verifiqué la cancelación" pasaría sin comprobar nada.

En `tests/conftest.py`, dentro de `IBFalso.__init__`, añade junto a los demás interruptores:

```python
        # Órdenes cuya cancelación IB "acepta" pero que siguen vivas. Modela el
        # fallo F3 del diseño: sin esto no se puede escribir el test que prueba
        # que el bot NO vende con una pata de protección superviviente.
        self.cancelaciones_que_fallan: set = set()
```

Y reemplaza `cancelOrder` entero:

```python
    def cancelOrder(self, orden: OrdenFalsa) -> None:
        """Cancela una orden y la retira de ``openTrades()``.

        IB retira la orden de las abiertas al cancelarla. Modelarlo aquí es lo
        que permite que un test compruebe la cancelación releyendo el estado en
        vez de creerse la llamada.

        Args:
            orden: Orden a cancelar.
        """
        self.ordenes_canceladas.append(orden)
        if getattr(orden, "orderId", None) in self.cancelaciones_que_fallan:
            return
        self.trades_abiertos = [
            t for t in self.trades_abiertos if t.order is not orden
        ]
```

- [ ] **Step 2: Escribir los tests que fallan**

Crea `tests/test_cierre_manual.py`:

```python
"""Pruebas del cierre manual de posiciones (`/cerrar`).

La secuencia obligatoria es cancelar las dos patas de protección, verificar que
se fueron, y solo entonces vender. El orden inverso —vender con una pata viva—
deja una orden SELL contra una posición en cero: si se llena, la cuenta queda
CORTA. Es el escenario de `ORDER_MANAGEMENT_GUIDE.md` sección 2.

No se puede modificar una pata en su sitio: IB responde `Error 10326: OCA group
revision is not allowed` y además cancela la orden (verificado contra IBGateway
real el 14/08/2026).
"""

from __future__ import annotations

from typing import Any

import pytest


class TestCancelacionDeProtecciones:
    """Cancelar no es pedir que se cancele: es comprobar que se fue."""

    def test_cancela_las_dos_patas_y_lo_verifica(
        self, executor: Any, ib_falso: Any
    ) -> None:
        ib_falso.trades_abiertos = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.completa
        assert sorted(resultado.canceladas) == [128, 129]
        assert resultado.supervivientes == []
        assert ib_falso.openTrades() == []

    def test_una_pata_que_sobrevive_se_reporta(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """F3: IB acepta la cancelación pero la orden sigue viva."""
        ib_falso.trades_abiertos = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        ib_falso.cancelaciones_que_fallan = {129}

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert not resultado.completa
        assert resultado.supervivientes == [129]

    def test_no_toca_las_compras(self, executor: Any, ib_falso: Any) -> None:
        """Una orden de entrada viva no es una protección."""
        compra = _trade_compra(ib_falso, "NVDA", 100, order_id=140)
        ib_falso.trades_abiertos = [compra]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.canceladas == []
        assert ib_falso.openTrades() == [compra]

    def test_no_toca_otros_simbolos(self, executor: Any, ib_falso: Any) -> None:
        ajena = _trade_venta(ib_falso, "TTWO", 500, order_id=150)
        ib_falso.trades_abiertos = [ajena]

        resultado = executor.cancelar_protecciones_de("NVDA")

        assert resultado.canceladas == []
        assert ib_falso.openTrades() == [ajena]
```

Añade al final del archivo los dos ayudantes:

```python
def _trade_venta(ib_falso: Any, simbolo: str, cantidad: int, order_id: int) -> Any:
    """Construye una orden SELL viva en el doble.

    Args:
        ib_falso: Doble de IB.
        simbolo: Ticker.
        cantidad: Acciones.
        order_id: Identificador de la orden.

    Returns:
        El trade falso, listo para meter en ``trades_abiertos``.
    """
    return _trade(ib_falso, simbolo, cantidad, order_id, "SELL")


def _trade_compra(ib_falso: Any, simbolo: str, cantidad: int, order_id: int) -> Any:
    """Igual que :func:`_trade_venta` pero con acción BUY."""
    return _trade(ib_falso, simbolo, cantidad, order_id, "BUY")


def _trade(
    ib_falso: Any, simbolo: str, cantidad: int, order_id: int, accion: str
) -> Any:
    """Construye un trade falso con contrato y orden coherentes."""
    from tests.conftest import ContratoFalso, EstadoOrdenFalso, OrdenFalsa, TradeFalso

    orden = OrdenFalsa(action=accion, totalQuantity=cantidad)
    orden.orderId = order_id
    return TradeFalso(
        contract=ContratoFalso(symbol=simbolo),
        order=orden,
        orderStatus=EstadoOrdenFalso(status="Submitted", filled=0, avgFillPrice=0.0),
    )
```

Las cuatro clases existen ya en `tests/conftest.py` con esos nombres exactos (`OrdenFalsa:33`, `EstadoOrdenFalso:121`, `ContratoFalso:137`, `TradeFalso:155`). No crees clases nuevas.

- [ ] **Step 3: Ejecutar y confirmar el rojo**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: FAIL — `AttributeError: 'OrderExecutor' object has no attribute 'cancelar_protecciones_de'`

- [ ] **Step 4: Implementar**

En `src/trading/order_executor.py`, junto a las demás dataclasses del módulo:

```python
@dataclass
class ResultadoCancelacion:
    """Qué pasó al intentar retirar las protecciones de un símbolo.

    Attributes:
        canceladas: ``orderId`` de las órdenes que ya no aparecen en IB.
        supervivientes: ``orderId`` de las que siguen vivas pese al intento.
    """

    canceladas: List[int]
    supervivientes: List[int]

    @property
    def completa(self) -> bool:
        """``True`` si no quedó ninguna orden de protección viva."""
        return not self.supervivientes
```

Y el método, tras `cancelar_remanentes_de_entrada`:

```python
    def cancelar_protecciones_de(self, simbolo: str) -> ResultadoCancelacion:
        """Retira las órdenes de protección de un símbolo y lo COMPROBA.

        No basta con llamar a ``cancelOrder``: IB puede aceptar la petición y
        dejar la orden viva. Vender con una pata de protección superviviente
        dejaría una SELL contra una posición en cero y la cuenta acabaría CORTA.
        Por eso se relee el estado en vez de creerse la llamada.

        Args:
            simbolo: Ticker cuyas protecciones hay que retirar.

        Returns:
            Qué se canceló y qué sobrevivió.
        """
        objetivo: Dict[int, Any] = {}
        for trade in self.ib.obtener_ordenes_abiertas():
            orden = trade.order
            if str(orden.action).upper() != "SELL":
                continue
            if trade.contract.symbol != simbolo:
                continue
            objetivo[int(getattr(orden, "orderId", 0) or 0)] = orden

        for order_id, orden in objetivo.items():
            try:
                self.ib.ib.cancelOrder(orden)
            except Exception as error:
                logger.error(
                    "No se pudo cancelar la protección %s de %s: %s",
                    order_id,
                    simbolo,
                    error,
                )

        # Relectura: la fuente de verdad es lo que IB dice ahora, no lo que
        # devolvieron las llamadas anteriores.
        vivas = {
            int(getattr(t.order, "orderId", 0) or 0)
            for t in self.ib.obtener_ordenes_abiertas()
            if str(t.order.action).upper() == "SELL" and t.contract.symbol == simbolo
        }

        supervivientes = sorted(vivas & set(objetivo))
        canceladas = sorted(set(objetivo) - vivas)

        if supervivientes:
            logger.critical(
                "Quedaron protecciones vivas de %s tras el intento de cancelación: %s. "
                "NO se puede vender: una SELL superviviente dejaría la cuenta corta.",
                simbolo,
                supervivientes,
            )

        return ResultadoCancelacion(canceladas=canceladas, supervivientes=supervivientes)
```

- [ ] **Step 5: Ejecutar y confirmar el verde**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: 4 passed

- [ ] **Step 6: Verificar que el test F3 detecta el fallo**

Comenta la relectura y devuelve `ResultadoCancelacion(canceladas=list(objetivo), supervivientes=[])`.
Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: FAIL en `test_una_pata_que_sobrevive_se_reporta`. Deshaz el cambio.

- [ ] **Step 7: Suite completa**

Run: `./venv/Scripts/python.exe -m pytest tests/ -q`
Expected: 558 + 4 = 562 passed

---

## Task 2: La foto y la confirmación armada

**Files:**
- Modify: `src/trading/trade_controller.py`
- Modify: `config.yaml` (sección `telegram:`)
- Test: `tests/test_cierre_manual.py`

**Interfaces:**
- Consumes: `position_manager.consultas_permitidas()`, `position_manager.evaluar_todas()`, `timeutils.mercado_abierto()`, `timeutils.ahora_mercado()`
- Produces: `ConfirmacionDeCierre(simbolo, cantidad, precio_referencia, precio_en_vivo, expira_utc)` con `expirada: bool`; `ResultadoCierreManual(exito: bool, mensaje: str, requiere_confirmacion: bool)`; `TradeController.cerrar_posicion_manual(simbolo: str) -> ResultadoCierreManual`

- [ ] **Step 1: Añadir la ventana de confirmación a la configuración**

En `config.yaml`, dentro de `telegram:`:

```yaml
  # VENTANA DE LA CONFIRMACIÓN DE /cerrar.
  #
  # /cerrar NVDA liquida cientos de miles de dólares de exposición con un
  # mensaje. La confirmación en dos pasos cuesta ~5 segundos y hace imposible el
  # dedazo. Corta a propósito: una autorización para liquidar no debe quedarse
  # armada mientras te distraes.
  close_confirmation_seconds: 60
```

- [ ] **Step 2: Escribir los tests que fallan**

Añade a `tests/test_cierre_manual.py`:

```python
class TestFotoYConfirmacion:
    """`/cerrar` mira y arma; no toca nada."""

    def test_sin_posicion_se_rechaza(self, controller: Any) -> None:
        resultado = controller.cerrar_posicion_manual("NVDA")

        assert not resultado.exito
        assert "posición" in resultado.mensaje.lower()

    def test_sin_conexion_se_rechaza(self, controller: Any, ib_falso: Any) -> None:
        ib_falso.conectado = False

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert not resultado.exito

    def test_pausado_manual_NO_bloquea(
        self, controller: Any, ib_falso: Any, posicion_nvda: Any
    ) -> None:
        """La pausa frena entradas, no salidas.

        Se rompe si añades PAUSADO_MANUAL a `bloquea_consultas_de_posiciones`.
        """
        controller.activar_pausa_manual(motivo="prueba", origen=OrigenPausa.USUARIO)

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert resultado.exito
        assert resultado.requiere_confirmacion

    def test_discrepancia_de_cuenta_SI_bloquea(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        controller.estado.activar_pausa(
            EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA,
            origen=OrigenPausa.SISTEMA,
            motivo="cuenta equivocada",
        )

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert not resultado.exito

    def test_fuera_de_rth_se_rechaza_y_tranquiliza(
        self, controller: Any, posicion_nvda: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A las 22:00 no se puede cerrar, pero el stop sigue ahí."""
        _fijar_hora_mercado(monkeypatch, 2026, 9, 9, 22, 0)

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert not resultado.exito
        assert "GTC" in resultado.mensaje

    def test_la_foto_lleva_lo_que_vas_a_aprobar(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        resultado = controller.cerrar_posicion_manual("NVDA")

        assert "2147" in resultado.mensaje
        assert "222.5" in resultado.mensaje
        assert "247.5" in resultado.mensaje
        assert "/cerrar_confirmar NVDA" in resultado.mensaje

    def test_el_precio_diferido_se_marca(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Con dato tipo 3 el P&L de la foto es orientativo y hay que decirlo."""
        ib_falso.tipo_dato_mercado = 3

        resultado = controller.cerrar_posicion_manual("NVDA")

        assert "diferido" in resultado.mensaje.lower()

    def test_la_confirmacion_queda_armada_con_caducidad(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        controller.cerrar_posicion_manual("NVDA")

        confirmacion = controller._confirmacion_cierre
        assert confirmacion is not None
        assert confirmacion.simbolo == "NVDA"
        assert confirmacion.cantidad == 2147
        assert not confirmacion.expirada

    def test_un_cerrar_nuevo_reemplaza_la_confirmacion_anterior(
        self, controller: Any, posicion_nvda: Any, posicion_ttwo: Any
    ) -> None:
        """No debe poder haber dos liquidaciones armadas a la vez."""
        controller.cerrar_posicion_manual("NVDA")
        controller.cerrar_posicion_manual("TTWO")

        assert controller._confirmacion_cierre.simbolo == "TTWO"
```

- [ ] **Step 3: Ejecutar y confirmar el rojo**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py::TestFotoYConfirmacion -q`
Expected: FAIL — `AttributeError: 'TradeController' object has no attribute 'cerrar_posicion_manual'`

- [ ] **Step 4: Implementar las dataclasses**

En `src/trading/trade_controller.py`, junto a las demás:

```python
@dataclass
class ConfirmacionDeCierre:
    """Autorización armada por ``/cerrar``, a la espera de confirmación.

    Vive en memoria, NO en el state store. Una autorización para liquidar que
    sobrevive a un reinicio es un peligro, no una prestación: los 60 s de
    validez son más cortos que un `systemctl restart`, así que persistirla solo
    permitiría ejecutar una confirmación que ya no significa lo que significaba.

    Attributes:
        simbolo: Ticker a cerrar.
        cantidad: Acciones vistas al armar la confirmación.
        precio_referencia: Precio mostrado en la foto.
        precio_en_vivo: Si ese precio venía de dato en vivo.
        expira_utc: Instante a partir del cual deja de valer.
    """

    simbolo: str
    cantidad: int
    precio_referencia: float
    precio_en_vivo: bool
    expira_utc: datetime

    @property
    def expirada(self) -> bool:
        """``True`` si ya pasó su ventana de validez."""
        return ahora_utc() >= self.expira_utc


@dataclass
class ResultadoCierreManual:
    """Resultado de un paso del cierre manual.

    Attributes:
        exito: Si el paso hizo lo que se pedía.
        mensaje: Texto listo para Telegram.
        requiere_confirmacion: ``True`` cuando falta el segundo paso.
    """

    exito: bool
    mensaje: str
    requiere_confirmacion: bool = False
```

- [ ] **Step 5: Implementar `cerrar_posicion_manual`**

En `__init__`, tras el resto del cableado:

```python
        # Una sola confirmación armada a la vez: no debe poder haber dos
        # liquidaciones pendientes de un `sí`.
        self._confirmacion_cierre: Optional[ConfirmacionDeCierre] = None
```

Y el método:

```python
    def cerrar_posicion_manual(self, simbolo: str) -> ResultadoCierreManual:
        """Construye la foto de un cierre y arma su confirmación.

        No manda ninguna orden ni cancela nada. Solo mira.

        Args:
            simbolo: Ticker a cerrar.

        Returns:
            La foto para aprobar, o el motivo del rechazo.
        """
        if not self.ib.esta_conectado:
            return ResultadoCierreManual(
                False, "❌ Sin sesión con IBGateway. No puedo consultar ni operar."
            )

        permitidas, motivo = self.position_manager.consultas_permitidas()
        if not permitidas:
            return ResultadoCierreManual(False, f"❌ {motivo}")

        momento = ahora_mercado(self.config.market_timezone)
        if not mercado_abierto(momento):
            return ResultadoCierreManual(
                False,
                "❌ El mercado está cerrado; una orden de mercado no se ejecutaría.\n\n"
                "Tu stop-loss y tu profit target son órdenes *GTC* y siguen vivos en "
                "los servidores de IB: la posición está protegida ahora mismo.\n\n"
                "El mercado regular abre a las 09:30 NY.",
            )

        posicion = self.position_manager.evaluar_todas().get(simbolo)
        if posicion is None or posicion.origen != "ib" or posicion.cantidad <= 0:
            return ResultadoCierreManual(
                False, f"❌ No hay posición abierta de {simbolo} en IB."
            )

        niveles = self.position_manager.niveles_conocidos(simbolo) or {}
        segundos = int(self.config.telegram.get("close_confirmation_seconds", 60))

        self._confirmacion_cierre = ConfirmacionDeCierre(
            simbolo=simbolo,
            cantidad=int(posicion.cantidad),
            precio_referencia=float(posicion.precio_actual or 0.0),
            precio_en_vivo=not bool(getattr(posicion, "precio_obsoleto", False)),
            expira_utc=ahora_utc() + timedelta(seconds=segundos),
        )

        return ResultadoCierreManual(
            True,
            self._mensaje_de_confirmacion(posicion, niveles, segundos),
            requiere_confirmacion=True,
        )
```

Y el redactor de la foto:

```python
    def _mensaje_de_confirmacion(
        self, posicion: Any, niveles: Dict[str, float], segundos: int
    ) -> str:
        """Redacta la foto que el usuario tiene que aprobar.

        Args:
            posicion: Estado de la posición leído de IB.
            niveles: Stop y target conocidos.
            segundos: Validez de la confirmación.

        Returns:
            Mensaje para Telegram.
        """
        estado_mercado = self.ib.estado_mercado(posicion.simbolo)
        en_vivo = getattr(estado_mercado, "dato_en_vivo", True)
        marca = "" if en_vivo else "   ⚠️ diferido ~15 min"

        return (
            f"🔴 *Confirmar cierre de {posicion.simbolo}*\n\n"
            f"Cantidad  {int(posicion.cantidad)} acciones\n"
            f"Entrada   ${posicion.precio_entrada:.2f}\n"
            f"Precio    ${posicion.precio_actual:.2f}{marca}\n"
            f"P&L est.  ${posicion.pnl_no_realizado:,.2f} "
            f"({posicion.pnl_no_realizado_pct:.2f}%)\n\n"
            f"Se cancelarán primero:\n"
            f"  STOP  SELL {int(posicion.cantidad)} @ {niveles.get('stop_loss', '?')}\n"
            f"  LMT   SELL {int(posicion.cantidad)} @ {niveles.get('profit_target', '?')}\n\n"
            f"Luego: MARKET SELL {int(posicion.cantidad)}, TIF DAY.\n"
            f"El precio de ejecución puede diferir del mostrado.\n\n"
            f"`/cerrar_confirmar {posicion.simbolo}`   (válido {segundos} s)"
        )
```

- [ ] **Step 6: Ejecutar y confirmar el verde**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: 13 passed

- [ ] **Step 7: Verificar que el test de la pausa detecta el fallo**

En `src/trading/state_store.py`, cambia `bloquea_consultas_de_posiciones` para que también devuelva `True` en `PAUSADO_MANUAL`.
Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: FAIL en `test_pausado_manual_NO_bloquea`. Deshaz el cambio.

- [ ] **Step 8: Suite completa**

Run: `./venv/Scripts/python.exe -m pytest tests/ -q`
Expected: 571 passed

---

## Task 3: Ejecución del cierre — camino feliz

**Files:**
- Modify: `src/trading/trade_controller.py`
- Modify: `src/compliance/trade_journal.py` (`TipoEvento`)
- Test: `tests/test_cierre_manual.py`

**Interfaces:**
- Consumes: `ResultadoCancelacion` y `cancelar_protecciones_de()` de Task 1; `ConfirmacionDeCierre` de Task 2
- Produces: `TradeController.confirmar_cierre_manual(simbolo: str) -> ResultadoCierreManual`; `TipoEvento.CIERRE_MANUAL = "cierre_manual"`

- [ ] **Step 1: Escribir los tests que fallan**

```python
class TestEjecucionDelCierre:
    """El orden importa: cancelar, verificar, vender."""

    def test_sin_confirmacion_previa_se_rechaza(self, controller: Any) -> None:
        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito

    def test_confirmacion_expirada_se_rechaza(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        controller.cerrar_posicion_manual("NVDA")
        controller._confirmacion_cierre.expira_utc = ahora_utc() - timedelta(seconds=1)

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "caduc" in resultado.mensaje.lower()

    def test_simbolo_distinto_se_rechaza(
        self, controller: Any, posicion_nvda: Any
    ) -> None:
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("TTWO")

        assert not resultado.exito

    def test_si_la_cantidad_cambio_aborta_y_descarta(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """El stop pudo saltar durante los 60 s. Aprobaste otro cuadro."""
        controller.cerrar_posicion_manual("NVDA")
        ib_falso.posiciones[0].position = 1000

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert controller._confirmacion_cierre is None
        assert ib_falso.ordenes_colocadas == []

    def test_cancela_antes_de_vender(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Se rompe si inviertes las dos llamadas."""
        ib_falso.trades_abiertos = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        primera_venta = ib_falso.ordenes_colocadas[0]
        assert ib_falso.ordenes_canceladas
        assert ib_falso.momento_cancelacion < ib_falso.momento_colocacion(primera_venta)

    def test_el_cierre_se_registra_en_la_bitacora(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, journal: Any
    ) -> None:
        ib_falso.precio_fill = 224.31
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        evento = [e for e in journal.eventos() if e.tipo == "cierre_manual"][-1]
        assert evento.detalle["excluir_de_metricas"] is True
        assert evento.detalle["motivo_exclusion"] == "intervencion_manual"
        assert evento.detalle["precio_salida"] == pytest.approx(224.31)

    def test_la_confirmacion_se_consume_y_no_vende_dos_veces(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """F6: un segundo /cerrar_confirmar no puede volver a vender."""
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")
        ventas_tras_el_primero = len(ib_falso.ordenes_colocadas)
        controller.confirmar_cierre_manual("NVDA")

        assert len(ib_falso.ordenes_colocadas) == ventas_tras_el_primero

    def test_limpia_niveles_recomendacion_y_foto(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        assert controller.estado.leer_niveles("NVDA") is None
        assert controller.estado.obtener_recomendacion("NVDA") is None
        assert "NVDA" not in controller.estado.leer_posiciones_vistas()
```

- [ ] **Step 2: Ejecutar y confirmar el rojo**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py::TestEjecucionDelCierre -q`
Expected: FAIL — `AttributeError: ... 'confirmar_cierre_manual'`

- [ ] **Step 3: Añadir el tipo de evento**

En `src/compliance/trade_journal.py`, en `TipoEvento`, junto a `CIERRE_AUTOMATICO_POR_PROTECCION`:

```python
    CIERRE_MANUAL = "cierre_manual"
```

- [ ] **Step 4: Implementar `confirmar_cierre_manual`**

```python
    def confirmar_cierre_manual(self, simbolo: str) -> ResultadoCierreManual:
        """Ejecuta el cierre que ``/cerrar`` dejó armado.

        Secuencia obligatoria: cancelar las protecciones, COMPROBAR que se
        fueron, y solo entonces vender. Al revés, una SELL superviviente contra
        una posición en cero dejaría la cuenta corta.

        Args:
            simbolo: Ticker a cerrar.

        Returns:
            El resultado del cierre.
        """
        confirmacion = self._confirmacion_cierre
        if confirmacion is None or confirmacion.simbolo != simbolo:
            return ResultadoCierreManual(
                False, f"❌ No hay ningún cierre pendiente de confirmar para {simbolo}."
            )
        if confirmacion.expirada:
            self._confirmacion_cierre = None
            return ResultadoCierreManual(
                False, f"❌ La confirmación caducó. Vuelve a empezar con `/cerrar {simbolo}`."
            )

        revalidacion = self.cerrar_posicion_manual(simbolo)
        if not revalidacion.exito:
            self._confirmacion_cierre = None
            return revalidacion

        # `cerrar_posicion_manual` acaba de rearmar la confirmación con la foto
        # de AHORA. Si la cantidad cambió, el cuadro que aprobaste ya no existe.
        actual = self._confirmacion_cierre
        if actual is None or actual.cantidad != confirmacion.cantidad:
            self._confirmacion_cierre = None
            return ResultadoCierreManual(
                False,
                f"⚠️ La posición de {simbolo} cambió mientras confirmabas "
                f"({confirmacion.cantidad} → {actual.cantidad if actual else 0} acciones).\n\n"
                f"No se ha tocado nada. Vuelve a empezar con `/cerrar {simbolo}`.",
            )

        cantidad = actual.cantidad
        # Se consume ANTES de mandar nada: si el proceso muere en mitad, se
        # pierde la confirmación y hay que repetir. Al revés, un reintento
        # podría vender dos veces.
        self._confirmacion_cierre = None

        cancelacion = self.executor.cancelar_protecciones_de(simbolo)
        if not cancelacion.completa:
            return self._abortar_por_cancelacion_incompleta(simbolo, cantidad, cancelacion)

        exito, precio = self.executor.cerrar_posicion_a_mercado(simbolo, cantidad)
        if not exito:
            return self._recuperar_de_venta_fallida(simbolo, cantidad)

        # `cerrar_posicion_a_mercado` devuelve `True` con un fill parcial: para
        # saber si quedaste plano hay que preguntárselo a IB, no a la llamada.
        restante = self._acciones_restantes(simbolo)
        if restante > 0:
            return self._reintentar_remanente(simbolo, cantidad, restante, precio, cancelacion)

        return self._registrar_cierre_manual(simbolo, cantidad, precio, cancelacion)
```

Y el registro:

```python
    def _registrar_cierre_manual(
        self,
        simbolo: str,
        cantidad: int,
        precio_salida: float,
        cancelacion: ResultadoCancelacion,
    ) -> ResultadoCierreManual:
        """Deja constancia del cierre, limpia el estado y avisa.

        Args:
            simbolo: Ticker cerrado.
            cantidad: Acciones vendidas.
            precio_salida: Precio medio de la venta.
            cancelacion: Qué protecciones se retiraron.

        Returns:
            El resultado, ya con el mensaje para el usuario.
        """
        foto = self.estado.leer_posiciones_vistas().get(simbolo, {})
        precio_entrada = float(foto.get("precio_entrada", 0.0))
        fecha_apertura = foto.get("fecha_apertura")
        niveles = self.position_manager.niveles_conocidos(simbolo) or {}

        pnl = calcular_pnl(precio_entrada, precio_salida, cantidad)
        pnl_pct = ((precio_salida / precio_entrada) - 1) * 100 if precio_entrada else 0.0

        fecha_hoy = self.position_manager.fecha_mercado_actual()
        es_day_trade = bool(fecha_apertura) and fecha_apertura == fecha_hoy.isoformat()

        self.journal.registrar(
            TipoEvento.CIERRE_MANUAL,
            simbolo=simbolo,
            cantidad=cantidad,
            precio=float(precio_salida),
            pnl_realizado=float(pnl or 0.0),
            es_day_trade=es_day_trade,
            detalle={
                "origen": "comando_telegram",
                "precio_entrada": precio_entrada,
                "precio_salida": precio_salida,
                "pnl_usd": pnl,
                "pnl_pct": round(pnl_pct, 2),
                "stop_loss_conocido": niveles.get("stop_loss"),
                "profit_target_conocido": niveles.get("profit_target"),
                "fecha_apertura": fecha_apertura,
                "protecciones_canceladas": cancelacion.canceladas,
                # Un cierre manual es una decisión humana, no de la estrategia.
                # Meterlo en el win rate mediría el temple del operador.
                "excluir_de_metricas": True,
                "motivo_exclusion": "intervencion_manual",
            },
        )

        # Limpieza en la MISMA operación: sin esto la reconciliación vería
        # desaparecer la posición y registraría un segundo cierre, con una causa
        # deducida que sería falsa.
        self.position_manager.olvidar_niveles(simbolo)
        self.estado.eliminar_recomendacion(simbolo)
        foto_nueva = self.estado.leer_posiciones_vistas()
        foto_nueva.pop(simbolo, None)
        self.estado.guardar_posiciones_vistas(foto_nueva)

        mensaje = (
            f"✅ *Posición cerrada a petición tuya — {simbolo}*\n\n"
            f"Vendidas  {cantidad} acciones a ${precio_salida:.2f}\n"
            f"Entrada   ${precio_entrada:.2f}\n"
            f"P&L       ${pnl:,.2f} ({pnl_pct:.2f}%)\n\n"
            f"Canceladas: {len(cancelacion.canceladas)} órdenes de protección.\n"
            f"Excluida de métricas de estrategia (cierre manual)."
        )
        self._enviar_alerta(mensaje, False)
        return ResultadoCierreManual(True, mensaje)
```

- [ ] **Step 5: Ejecutar y confirmar el verde**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: 21 passed

- [ ] **Step 6: Verificar que el test de limpieza detecta el fallo**

Comenta las tres líneas de `foto_nueva`.
Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: FAIL en `test_limpia_niveles_recomendacion_y_foto`. Deshaz.

- [ ] **Step 7: Suite completa**

Run: `./venv/Scripts/python.exe -m pytest tests/ -q`
Expected: 579 passed

---

## Task 4: Los cuatro modos de fallo

**Files:**
- Modify: `src/trading/trade_controller.py`
- Test: `tests/test_cierre_manual.py`

**Interfaces:**
- Consumes: `executor.asegurar_proteccion()`, `executor.cerrar_posicion_a_mercado()`
- Produces: `_abortar_por_cancelacion_incompleta(simbolo, cantidad, cancelacion) -> ResultadoCierreManual`; `_recuperar_de_venta_fallida(simbolo, cantidad) -> ResultadoCierreManual`

- [ ] **Step 1: Escribir los tests que fallan**

```python
class TestFallosDelCierre:
    """Lo que pasa con las protecciones ya canceladas."""

    def test_F3_cancelacion_a_medias_no_vende_y_restaura(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Se rompe si quitas la relectura de openTrades()."""
        ib_falso.trades_abiertos = [
            _trade_venta(ib_falso, "NVDA", 2147, order_id=128),
            _trade_venta(ib_falso, "NVDA", 2147, order_id=129),
        ]
        ib_falso.cancelaciones_que_fallan = {129}
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert not any(
            str(o.action).upper() == "SELL" and o.orderType == "MKT"
            for o in ib_falso.ordenes_colocadas
        )

    def test_F1_venta_que_no_se_llena_restaura_y_alerta(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, alertas: Any
    ) -> None:
        ib_falso.fill_entrada_cero = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert any(critica for _, critica in alertas)

    def test_F1_la_restauracion_usa_los_niveles_guardados(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        ib_falso.fill_entrada_cero = True
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        niveles = controller.estado.leer_niveles("NVDA")
        assert niveles["stop_loss"] == 222.5

    def test_F2_fill_parcial_reintenta_una_vez(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Quedaste a medias: la intención era quedar plano."""
        ib_falso.cantidad_fill_parcial = 1200
        controller.cerrar_posicion_manual("NVDA")

        controller.confirmar_cierre_manual("NVDA")

        ventas = [o for o in ib_falso.ordenes_colocadas if str(o.action).upper() == "SELL"]
        assert len(ventas) == 2
        assert int(ventas[1].totalQuantity) == 947

    def test_F2_si_el_reintento_falla_protege_el_remanente(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, alertas: Any
    ) -> None:
        """Un reintento, no un bucle: perseguir el mercado empeora el precio."""
        ib_falso.cantidad_fill_parcial = 1200
        ib_falso.fill_parcial_persistente = True
        controller.cerrar_posicion_manual("NVDA")

        resultado = controller.confirmar_cierre_manual("NVDA")

        ventas = [o for o in ib_falso.ordenes_colocadas if str(o.action).upper() == "SELL"]
        assert len(ventas) == 2
        assert not resultado.exito
        assert any(critica for _, critica in alertas)

    def test_F4_sin_conexion_el_mensaje_dice_que_no_sabe(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any
    ) -> None:
        """Cuando no se puede determinar el estado, se dice."""
        controller.cerrar_posicion_manual("NVDA")
        ib_falso.lanzar_en_place_order = True

        resultado = controller.confirmar_cierre_manual("NVDA")

        assert not resultado.exito
        assert "NO confirmado" in resultado.mensaje
```

- [ ] **Step 2: Ejecutar y confirmar el rojo**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py::TestFallosDelCierre -q`
Expected: FAIL

- [ ] **Step 3: Implementar los dos recuperadores**

```python
    def _abortar_por_cancelacion_incompleta(
        self, simbolo: str, cantidad: int, cancelacion: ResultadoCancelacion
    ) -> ResultadoCierreManual:
        """Restaura el bracket cuando solo se pudo cancelar una pata.

        Abortar sin más dejaría la posición protegida al alza y desnuda a la
        baja: peor que como estaba antes de tocar nada.

        Args:
            simbolo: Ticker afectado.
            cantidad: Acciones en cartera.
            cancelacion: Qué se canceló y qué sobrevivió.

        Returns:
            El resultado, siempre fallido.
        """
        self._restaurar_proteccion(simbolo, cantidad)
        mensaje = (
            f"🚨 *No se pudo retirar la protección de {simbolo}*\n\n"
            f"Sobrevivieron las órdenes {cancelacion.supervivientes}.\n"
            f"NO se ha vendido nada: hacerlo con una pata viva dejaría la cuenta CORTA.\n\n"
            f"Se ha intentado restaurar el bracket completo. Verifica en IB."
        )
        self._enviar_alerta(mensaje, True)
        return ResultadoCierreManual(False, mensaje)

    def _recuperar_de_venta_fallida(
        self, simbolo: str, cantidad: int
    ) -> ResultadoCierreManual:
        """Reacciona a una orden de cierre que no se llenó.

        La posición está SIN protección en este punto. Se intenta restaurarla y
        se alerta pase lo que pase con ese intento: si la venta no se llenó por
        mercado halted o iliquidez, la protección tampoco se llenará, y el suelo
        honesto es una posición desnuda con aviso crítico.

        Args:
            simbolo: Ticker afectado.
            cantidad: Acciones en cartera.

        Returns:
            El resultado, siempre fallido.
        """
        conectado = self.ib.esta_conectado
        restaurada = self._restaurar_proteccion(simbolo, cantidad) if conectado else False

        if not conectado:
            mensaje = (
                f"🚨 *CIERRE MANUAL EN ESTADO INDETERMINADO — {simbolo}*\n\n"
                f"Confirmado:    las protecciones se cancelaron\n"
                f"NO confirmado: si la venta se ejecutó\n"
                f"Sesión con IB: caída\n\n"
                f"Entra a IB AHORA y verifica posición y órdenes."
            )
        else:
            mensaje = (
                f"🚨 *La orden de cierre de {simbolo} no se llenó*\n\n"
                f"Las protecciones ya estaban canceladas.\n"
                f"Restauración del bracket: {'✅ hecha' if restaurada else '❌ FALLÓ'}\n\n"
                f"{'Verifica en IB.' if restaurada else 'La posición está DESPROTEGIDA. Entra a IB AHORA.'}"
            )

        self._enviar_alerta(mensaje, True)
        return ResultadoCierreManual(False, mensaje)

    def _acciones_restantes(self, simbolo: str) -> int:
        """Pregunta a IB cuántas acciones quedan tras la venta.

        Args:
            simbolo: Ticker.

        Returns:
            Acciones aún en cartera. ``0`` si la posición se cerró entera.
        """
        try:
            posicion = self.position_manager.evaluar_todas().get(simbolo)
        except Exception as error:
            logger.error("No se pudo releer la posición de %s: %s", simbolo, error)
            return 0
        return int(posicion.cantidad) if posicion is not None else 0

    def _reintentar_remanente(
        self,
        simbolo: str,
        cantidad_pedida: int,
        restante: int,
        precio_primer_fill: float,
        cancelacion: ResultadoCancelacion,
    ) -> ResultadoCierreManual:
        """Vuelve a intentar cerrar lo que quedó de un fill parcial.

        UN solo reintento, no un bucle: perseguir un mercado en caída con
        órdenes de mercado sucesivas empeora el precio en cada vuelta. Si el
        segundo intento tampoco deja la posición plana, se protege el remanente
        y se avisa.

        Args:
            simbolo: Ticker.
            cantidad_pedida: Acciones que se pidió vender.
            restante: Acciones que siguen en cartera.
            precio_primer_fill: Precio medio del primer fill.
            cancelacion: Qué protecciones se retiraron.

        Returns:
            El resultado del cierre.
        """
        logger.warning(
            "Fill parcial al cerrar %s: quedan %s de %s acciones. Un reintento.",
            simbolo,
            restante,
            cantidad_pedida,
        )
        exito, precio = self.executor.cerrar_posicion_a_mercado(simbolo, restante)

        if exito and self._acciones_restantes(simbolo) == 0:
            return self._registrar_cierre_manual(
                simbolo, cantidad_pedida, precio or precio_primer_fill, cancelacion
            )

        aun_quedan = self._acciones_restantes(simbolo)
        restaurada = self._restaurar_proteccion(simbolo, aun_quedan)
        mensaje = (
            f"⚠️ *Cierre parcial de {simbolo}*\n\n"
            f"Vendidas {cantidad_pedida - aun_quedan} de {cantidad_pedida} acciones.\n"
            f"Quedan {aun_quedan} en cartera tras dos intentos.\n"
            f"Protección del remanente: {'✅ recolocada' if restaurada else '❌ FALLÓ'}\n\n"
            f"{'Verifica en IB.' if restaurada else 'El remanente está DESPROTEGIDO. Entra a IB AHORA.'}"
        )
        self._enviar_alerta(mensaje, True)
        return ResultadoCierreManual(False, mensaje)

    def _restaurar_proteccion(self, simbolo: str, cantidad: int) -> bool:
        """Recoloca el bracket con los niveles guardados.

        Args:
            simbolo: Ticker.
            cantidad: Acciones a proteger.

        Returns:
            ``True`` si la protección quedó puesta.
        """
        niveles = self.position_manager.niveles_conocidos(simbolo)
        if not niveles:
            logger.critical(
                "No hay niveles guardados para restaurar la protección de %s.", simbolo
            )
            return False

        foto = self.estado.leer_posiciones_vistas().get(simbolo, {})
        try:
            resultado = self.executor.asegurar_proteccion(
                simbolo,
                cantidad,
                float(foto.get("precio_entrada", 0.0)),
                float(niveles["stop_loss"]),
                float(niveles["profit_target"]),
            )
        except Exception as error:
            logger.critical("Fallo al restaurar la protección de %s: %s", simbolo, error)
            return False
        # `ResultadoProteccion` expone `colocada`, no `exito`.
        return bool(resultado.colocada)
```

- [ ] **Step 4: Ejecutar y confirmar el verde**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: 27 passed

- [ ] **Step 5: Añadir al doble el fill parcial**

Los tests de F2 necesitan que `IBFalso` sepa llenar solo una parte. En `IBFalso.__init__`:

```python
        # Fill parcial de una orden de venta: IB llena 1200 de 2147 y para.
        # Sin esto no se puede probar el reintento único del cierre.
        self.cantidad_fill_parcial: Optional[int] = None
        self.fill_parcial_persistente = False
```

En el punto de `placeOrder` donde se decide cuánto se llena, si la orden es SELL y `cantidad_fill_parcial` está puesto, llena esa cantidad, descuenta de `self.posiciones` y —salvo que `fill_parcial_persistente` sea `True`— limpia `cantidad_fill_parcial` para que el siguiente intento se llene entero.

- [ ] **Step 6: Verificar que el reintento es UNO, no un bucle**

Cambia `_reintentar_remanente` para que llame a `cerrar_posicion_a_mercado` en un `while restante > 0`.
Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -k F2 -q`
Expected: FAIL en `test_F2_si_el_reintento_falla_protege_el_remanente` (`len(ventas) == 2` deja de cumplirse). Deshaz.

- [ ] **Step 7: Suite completa**

Run: `./venv/Scripts/python.exe -m pytest tests/ -q`
Expected: 585 passed

---

## Task 5: La reconciliación no debe duplicar el cierre

**Files:**
- Test: `tests/test_cierre_manual.py`

**Interfaces:**
- Consumes: `TradeController.reconciliar_posiciones()`, `confirmar_cierre_manual()`

Esta tarea no añade producción: comprueba que la limpieza de Task 3 basta. Si el test sale rojo, el arreglo va en `_registrar_cierre_manual`.

- [ ] **Step 1: Escribir el test**

```python
class TestIntegracionConReconciliacion:
    """F7: el cierre manual no puede aparecer dos veces en la bitácora."""

    def test_tras_un_cierre_manual_la_reconciliacion_no_registra_nada(
        self, controller: Any, posicion_nvda: Any, ib_falso: Any, journal: Any
    ) -> None:
        """Se rompe si quitas la actualización de posiciones_ib_vistas."""
        controller.cerrar_posicion_manual("NVDA")
        controller.confirmar_cierre_manual("NVDA")
        ib_falso.posiciones = []

        controller.reconciliar_posiciones()
        controller.reconciliar_posiciones()

        automaticos = [
            e for e in journal.eventos()
            if e.tipo == "cierre_automatico_por_proteccion"
        ]
        manuales = [e for e in journal.eventos() if e.tipo == "cierre_manual"]
        assert automaticos == []
        assert len(manuales) == 1
```

Se llama dos veces a propósito: la reconciliación confirma los cierres en dos ciclos, y un solo paso no probaría nada.

- [ ] **Step 2: Ejecutar**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py::TestIntegracionConReconciliacion -q`
Expected: PASS (la limpieza de Task 3 ya lo cubre). Si sale rojo, corrige `_registrar_cierre_manual` y vuelve a correr.

- [ ] **Step 3: Verificar que el test detecta el fallo**

Comenta las tres líneas de `foto_nueva` en `_registrar_cierre_manual`.
Expected: FAIL. Deshaz.

- [ ] **Step 4: Commit**

```bash
git add -A && git commit -m "test: la reconciliación no duplica un cierre manual"
```

---

## Task 6: Desglose de exclusiones en el reporte

**Files:**
- Modify: `src/compliance/performance_reporter.py`
- Test: `tests/test_performance_reporter.py`

**Interfaces:**
- Consumes: `detalle["motivo_exclusion"]` de Task 3
- Produces: `MetricasPeriodo.excluidos_por_motivo: Dict[str, int]`

- [ ] **Step 1: Escribir el test que falla**

```python
def test_el_reporte_distingue_por_que_se_excluyo_cada_trade(
    reporter: Any, journal: Any
) -> None:
    """Al cerrar los 30 días hay que poder separar 'precio diferido' de
    'intervención manual': son problemas distintos."""
    journal.registrar(
        TipoEvento.CIERRE_MANUAL,
        simbolo="NVDA", cantidad=100, precio=224.0, pnl_realizado=-500.0,
        detalle={"excluir_de_metricas": True, "motivo_exclusion": "intervencion_manual"},
    )

    metricas = reporter.calcular_metricas(desde=None, hasta=None)

    assert metricas.excluidos_por_motivo["intervencion_manual"] == 1
```

- [ ] **Step 2: Ejecutar y confirmar el rojo**

Run: `./venv/Scripts/python.exe -m pytest tests/test_performance_reporter.py -k motivo -q`
Expected: FAIL — `AttributeError: 'MetricasPeriodo' object has no attribute 'excluidos_por_motivo'`

- [ ] **Step 3: Implementar**

En `MetricasPeriodo`, junto a `trades_excluidos`:

```python
    excluidos_por_motivo: Dict[str, int] = field(default_factory=dict)
    """Cuántos trades se excluyeron por cada motivo.

    Sin esto el reporte solo sabe QUE algo está excluido. Al cerrar los 30 días
    hace falta distinguir "precio diferido" —un problema de infraestructura que
    se arregla— de "intervención manual" —una decisión humana que no mide la
    estrategia.
    """
```

En `calcular_metricas`, donde hoy se incrementa `trades_excluidos`:

```python
            motivo = str(detalle.get("motivo_exclusion") or "precio_diferido")
            metricas.excluidos_por_motivo[motivo] = (
                metricas.excluidos_por_motivo.get(motivo, 0) + 1
            )
```

- [ ] **Step 4: Ejecutar y confirmar el verde**

Run: `./venv/Scripts/python.exe -m pytest tests/test_performance_reporter.py -q`
Expected: PASS

- [ ] **Step 5: Suite completa**

Run: `./venv/Scripts/python.exe -m pytest tests/ -q`
Expected: 587 passed

---

## Task 7: Los comandos de Telegram

**Files:**
- Modify: `src/main.py:304-318` (tabla), `src/main.py:1139` (`_cmd_ayuda`)
- Test: `tests/test_cierre_manual.py`

**Interfaces:**
- Consumes: `controller.cerrar_posicion_manual()`, `controller.confirmar_cierre_manual()`

- [ ] **Step 1: Escribir los tests que fallan**

```python
class TestComandos:
    """`main.py` solo traduce: la política vive en el controller."""

    def test_cerrar_sin_simbolo_se_rechaza(self, bot: Any) -> None:
        respuesta = bot._cmd_cerrar([])

        assert "símbolo" in respuesta.lower()

    def test_cerrar_simbolo_no_vigilado_se_rechaza(self, bot: Any) -> None:
        respuesta = bot._cmd_cerrar(["AAPL"])

        assert "AAPL" in respuesta

    def test_los_comandos_estan_registrados(self, bot: Any) -> None:
        assert "cerrar" in bot._comandos
        assert "cerrar_confirmar" in bot._comandos

    def test_la_ayuda_los_menciona(self, bot: Any) -> None:
        assert "/cerrar" in bot._cmd_ayuda([])
```

- [ ] **Step 2: Ejecutar y confirmar el rojo**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py::TestComandos -q`
Expected: FAIL

- [ ] **Step 3: Implementar**

En la tabla de `src/main.py`, tras `"skip"`:

```python
            "cerrar": self._cmd_cerrar,
            "cerrar_confirmar": self._cmd_cerrar_confirmar,
```

Y los dos manejadores, junto a `_cmd_pausar`:

```python
    def _cmd_cerrar(self, args: List[str]) -> str:
        """Maneja ``/cerrar <SÍMBOLO>`` (primer paso, no ejecuta nada).

        Args:
            args: El símbolo a cerrar.

        Returns:
            Respuesta para el usuario.
        """
        simbolo = self._simbolo_de(args)
        if simbolo is None:
            return (
                "❌ Falta el símbolo. Uso: `/cerrar NVDA`\n\n"
                "El símbolo es obligatorio a propósito: cerrar liquida la posición entera."
            )
        return self.controller.cerrar_posicion_manual(simbolo).mensaje

    def _cmd_cerrar_confirmar(self, args: List[str]) -> str:
        """Maneja ``/cerrar_confirmar <SÍMBOLO>`` (segundo paso, ejecuta).

        Args:
            args: El símbolo a cerrar.

        Returns:
            Respuesta para el usuario.
        """
        simbolo = self._simbolo_de(args)
        if simbolo is None:
            return "❌ Falta el símbolo. Uso: `/cerrar_confirmar NVDA`"
        return self.controller.confirmar_cierre_manual(simbolo).mensaje

    def _simbolo_de(self, args: List[str]) -> Optional[str]:
        """Extrae y valida el símbolo de los argumentos de un comando.

        Args:
            args: Argumentos recibidos.

        Returns:
            El ticker en mayúsculas, o ``None`` si falta o no se vigila.
        """
        if not args:
            return None
        simbolo = args[0].upper()
        if simbolo not in self.config.simbolos_habilitados():
            return None
        return simbolo
```

En `_cmd_ayuda`, en la sección de operación:

```
/cerrar SÍMBOLO — cierra la posición a mercado (pide confirmación)
/cerrar_confirmar SÍMBOLO — confirma el cierre (válido 60 s)
```

- [ ] **Step 4: Ejecutar y confirmar el verde**

Run: `./venv/Scripts/python.exe -m pytest tests/test_cierre_manual.py -q`
Expected: 32 passed

- [ ] **Step 5: Suite completa**

Run: `./venv/Scripts/python.exe -m pytest tests/ -q`
Expected: 591 passed

---

## Task 8: Verificación de campo contra IB real

**Files:**
- Create: `scripts/verificar_cierre_manual.py`

Los tests simulan; **la cancelación real la hace el servidor de IB**. Es la misma situación del vínculo OCA, que ninguna prueba simulada pudo cerrar.

- [ ] **Step 1: Escribir el script**

Calca `scripts/verificar_modificacion_oca.py` — su estructura, sus dataclasses de registro y sus salvaguardas — cambiando solo el experimento. Constantes idénticas:

```python
HOST = "127.0.0.1"
PUERTO = 4001
CLIENT_ID = 78          # distinto del 1 del bot y del 77 del script de OCA
SIMBOLO = "F"           # Ford: barato, líquido, y NO está en symbols_config.yaml
CANTIDAD = 10
PREFIJOS_PAPER = ("DU", "DF")
```

Salvaguardas obligatorias, sin excepción:

1. Aborta si la cuenta conectada no empieza por `DU` o `DF`.
2. `clientId` distinto del que usa el bot.
3. Limpieza en `finally`: deja la cuenta plana y sin órdenes sueltas pase lo que pase.

Experimento:

1. Coloca un bracket real sobre `F` (compra marketable + stop + target con OCA).
2. Lee y anota los `orderId` y el `ocaGroup` de las dos patas.
3. Ejecuta la secuencia de cierre: cancela ambas patas, **relee `openTrades()`** y comprueba que no queda ninguna SELL de `F`.
4. Vende a mercado las 10 acciones.
5. Relee posiciones y órdenes abiertas.

Veredictos a imprimir:

| | Comprobación |
|---|---|
| (a) | ¿Desaparecieron las dos patas de `openTrades()`? |
| (b) | ¿Se llenó la venta? |
| (c) | ¿Queda la cuenta plana y sin órdenes de `F`? |

- [ ] **Step 2: Revisar las salvaguardas antes de ejecutarlo**

Léelo entero y confirma las tres salvaguardas. **No lo ejecutes sin aprobación explícita del usuario:** coloca órdenes reales, aunque sea en paper.

- [ ] **Step 3: Ejecutar en el droplet, con aprobación**

```bash
ssh usuario@<IP_SERVIDOR> "cd /home/trader/ib-bot/app && ../venv/bin/python scripts/verificar_cierre_manual.py"
```

- [ ] **Step 4: Registrar el resultado en el roadmap**

Añade a `docs/ROADMAP.md` una sección con la tabla de veredictos, la fecha, la cuenta enmascarada y el símbolo — igual que la entrada de `Error 10326`. Si algún veredicto sale ❌, **no despliegues**: documenta el hallazgo y vuelve al diseño.

---

## Despliegue

Solo tras el verde de la suite completa y los tres veredictos ✅.

1. Diff previo de cada archivo contra el droplet, para descartar deriva local.
2. Backup en `backups/$(date -u +%Y%m%d-%H%M%S)/`.
3. `scp` de los archivos modificados. **Nunca `state/`.**
4. `python -c "from src.config import load_config; load_config()"`.
5. Suite completa en el droplet.
6. Reinicio de `trading-bot.service` — lo pide el usuario, requiere su contraseña.
7. Verificación: servicio `active`, `NRestarts=0`, latido fresco, posición y niveles intactos.

---

## Notas de auto-revisión

- **Cobertura de la spec:** secciones 5-8 cubiertas por Tasks 1-4 y 7; sección 9 por Tasks 5, 6 y 8. Las secciones 2, 3, 4, 10 y 11 son contexto y decisiones, sin código asociado.
- **Cantidades de tests esperadas** son acumulativas partiendo de 558 (estado tras la corrección de health-check del 09/09).
- **Dependencia entre tareas:** 1 → 2 → 3 → 4; la 5 depende de la 3; la 6 depende de la 3; la 7 depende de la 2 y la 3; la 8 depende de todo lo anterior.
- **Nombres a verificar contra el código real** al implementar: los dobles de `tests/conftest.py` (`ContratoFalso`, `OrdenFalsa`, `EstadoOrdenFalso`, `TradeFalso`), el accesor de símbolos en `main.py`, y el atributo de éxito de `ResultadoProteccion`.
