# -*- coding: utf-8 -*-
"""`asegurar_proteccion` no duplica ventas y no cierra por una desconexión.

Tres defectos encontrados el 26/10/2026, cada uno con su prueba:

1. **Protección duplicada.** Si un intento fallaba DESPUÉS de enviar el stop,
   el siguiente enviaba un par nuevo encima: dos ventas por las mismas
   acciones, y la cuenta CORTA si se llenaban las dos.
2. **Sin conexión al empezar**, preparar el contrato lanzaba antes de anotar la
   posición como desprotegida: ni alerta repetida ni resultado.
3. **Una desconexión terminaba en cierre a mercado**: cinco intentos en ~25 s
   contra los ~45-50 s que tarda IB en volver.

El usuario decidió el 26/10/2026 que una desconexión NO dispare el cierre
automático; un rechazo real de IB con conexión, sí (eso no cambia).
"""

from __future__ import annotations

from typing import Any, List

import pytest

from tests.test_cierre_manual import _trade_venta

ARGS = dict(simbolo="NVDA", cantidad=100, precio_entrada=120.0, stop_loss=110.0, profit_target=160.0)


@pytest.fixture(autouse=True)
def _ib_recuerda_lo_colocado(ib_falso: Any) -> None:
    """Como IB real: lo colocado aparece en `openTrades()`."""
    ib_falso.colocadas_en_sesion = True


def _ventas_vivas(ib_falso: Any) -> List[Any]:
    return [
        t.order for t in ib_falso.openTrades()
        if t.contract.symbol == "NVDA" and str(t.order.action).upper() == "SELL"
    ]


def _ventas_a_mercado(ib_falso: Any) -> List[Any]:
    return [o for o in ib_falso.intentos_de_envio if o.action == "SELL" and o.orderType == "MKT"]


class TestSinConexion:
    def test_sin_conexion_al_empezar_no_lanza_y_queda_anotada(
        self, executor: Any, ib_falso: Any, alertas: list, monkeypatch: Any
    ) -> None:
        # Como en producción el 23/10/2026: calificar el contrato sin conexión
        # lanza ("No se pudo calificar el contrato de MSFT: Not connected"). El
        # doble no lo hacía, y sin esto la prueba no veía el defecto.
        def calificar(simbolo: str) -> Any:
            raise ConnectionError(f"No se pudo calificar el contrato de {simbolo}: Not connected")

        monkeypatch.setattr(executor.ib, "crear_contrato", calificar)
        ib_falso.conectado = False

        resultado = executor.asegurar_proteccion(**ARGS)

        assert not resultado.colocada and not resultado.posicion_cerrada
        assert "NVDA" in executor.posiciones_desprotegidas
        assert ib_falso.intentos_de_envio == []
        assert any("NO se cierra" in m for m, critica in alertas if critica)

    def test_una_caida_a_mitad_no_termina_en_cierre_a_mercado(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """El primer envío corta la conexión: no se gastan los cinco intentos
        ni se manda una venta a mercado."""
        ib_falso.lanzar_en_place_order = True

        resultado = executor.asegurar_proteccion(**ARGS)

        assert not resultado.posicion_cerrada
        assert _ventas_a_mercado(ib_falso) == []
        assert "NVDA" in executor.posiciones_desprotegidas

    def test_si_ib_no_contesta_las_ordenes_no_envia_nada(
        self, executor: Any, ib_falso: Any, monkeypatch: Any
    ) -> None:
        monkeypatch.setattr(executor.ib, "obtener_ordenes_abiertas", lambda: None)

        resultado = executor.asegurar_proteccion(**ARGS)

        assert not resultado.colocada
        assert ib_falso.intentos_de_envio == []


class TestNoDuplica:
    def test_un_stop_huerfano_se_retira_antes_del_par_nuevo(
        self, executor: Any, ib_falso: Any, monkeypatch: Any
    ) -> None:
        """El stop del intento 1 llega a IB y el target falla: el intento 2 tiene
        que retirar ese stop, no ponerle otro encima."""
        original = ib_falso.placeOrder
        envios = {"n": 0}

        def falla_el_primer_target(contrato: Any, orden: Any) -> Any:
            envios["n"] += 1
            if envios["n"] == 2:
                raise RuntimeError("fallo transitorio tras enviar el stop")
            return original(contrato, orden)

        monkeypatch.setattr(ib_falso, "placeOrder", falla_el_primer_target)

        resultado = executor.asegurar_proteccion(**ARGS)

        assert resultado.colocada
        vivas = _ventas_vivas(ib_falso)
        assert sorted(o.orderType for o in vivas) == ["LMT", "STP"]
        assert len({o.ocaGroup for o in vivas}) == 1

    def test_un_fallo_despues_de_colocar_las_dos_no_las_duplica(
        self, executor: Any, ib_falso: Any, monkeypatch: Any
    ) -> None:
        """Las dos patas llegaron y falla la bitácora: el par ya está en IB."""
        from src.compliance.trade_journal import TipoEvento

        original = executor.journal.registrar
        fallos = {"n": 0}

        def bitacora_que_falla_una_vez(tipo: Any, *args: Any, **kwargs: Any) -> Any:
            if tipo == TipoEvento.PROTECCION_COLOCADA and fallos["n"] == 0:
                fallos["n"] += 1
                raise OSError("disco lleno")
            return original(tipo, *args, **kwargs)

        monkeypatch.setattr(executor.journal, "registrar", bitacora_que_falla_una_vez)

        resultado = executor.asegurar_proteccion(**ARGS)

        assert resultado.colocada
        assert len(_ventas_vivas(ib_falso)) == 2

    def test_una_proteccion_completa_ya_en_ib_no_se_reenvia(
        self, executor: Any, ib_falso: Any
    ) -> None:
        executor.asegurar_proteccion(**ARGS)
        enviadas = len(ib_falso.intentos_de_envio)

        segunda = executor.asegurar_proteccion(**ARGS)

        assert segunda.colocada
        assert len(ib_falso.intentos_de_envio) == enviadas

    def test_un_par_completo_mas_un_huerfano_no_cuenta_como_completo(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """El estado exacto que dejaba el defecto: el par bueno y, encima, el
        stop de un intento anterior. Darlo por protegido dejaría las dos ventas."""
        executor.asegurar_proteccion(**ARGS)
        huerfano = _trade_venta(ib_falso, "NVDA", 100, order_id=900)
        huerfano.order.orderType = "STP"
        ib_falso.trades_de_la_sesion.append(huerfano)

        executor.asegurar_proteccion(**ARGS)

        vivas = _ventas_vivas(ib_falso)
        assert sorted(o.orderType for o in vivas) == ["LMT", "STP"]
        assert 900 not in [o.orderId for o in vivas]

    def test_una_proteccion_por_otra_cantidad_se_sustituye(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Un par por 100 no protege 60 acciones: se retira y se pone el de 60."""
        executor.asegurar_proteccion(**ARGS)

        executor.asegurar_proteccion(**{**ARGS, "cantidad": 60})

        vivas = _ventas_vivas(ib_falso)
        assert sorted(int(o.totalQuantity) for o in vivas) == [60, 60]


class TestVentaQueNoSeDejaRetirar:
    def test_no_envia_nada_ni_cierra(self, executor: Any, ib_falso: Any, alertas: list) -> None:
        ib_falso.trades_de_la_sesion = [_trade_venta(ib_falso, "NVDA", 100, order_id=500)]
        ib_falso.cancelaciones_que_fallan = {500}

        resultado = executor.asegurar_proteccion(**ARGS)

        assert not resultado.colocada and not resultado.posicion_cerrada
        assert [o for o in ib_falso.intentos_de_envio if o.orderId != 500] == []
        assert any("Revisa en IB" in m for m, critica in alertas if critica)

    def test_la_restauracion_del_cierre_manual_si_pone_el_par(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """La excepción declarada: tras un cierre manual abortado se acepta la
        pata duplicada antes que dejar la posición desnuda a la baja."""
        ib_falso.trades_de_la_sesion = [_trade_venta(ib_falso, "NVDA", 100, order_id=500)]
        ib_falso.cancelaciones_que_fallan = {500}

        resultado = executor.asegurar_proteccion(**ARGS, encima_de_ventas_vivas=True)

        assert resultado.colocada


class TestElCierreNoVendeEncima:
    def test_retira_el_stop_huerfano_antes_de_vender_a_mercado(
        self, executor: Any, ib_falso: Any, monkeypatch: Any
    ) -> None:
        """Todos los intentos envían el stop y falla el target: el último stop
        sigue vivo cuando toca el cierre. Vender a mercado encima dejaría dos
        ventas por las mismas acciones."""
        original = ib_falso.placeOrder

        def target_siempre_falla(contrato: Any, orden: Any) -> Any:
            if orden.action == "SELL" and orden.orderType == "LMT":
                raise RuntimeError("el target no llega")
            return original(contrato, orden)

        monkeypatch.setattr(ib_falso, "placeOrder", target_siempre_falla)

        resultado = executor.asegurar_proteccion(**ARGS)

        assert resultado.posicion_cerrada
        assert [o for o in _ventas_vivas(ib_falso) if o.orderType == "STP"] == []


class TestElRechazoRealSigueCerrando:
    def test_con_conexion_y_rechazo_de_ib_cierra_como_antes(
        self, executor: Any, ib_falso: Any
    ) -> None:
        """Lo que el usuario decidió en su momento no cambia."""
        ib_falso.rechazar_ordenes_proteccion = True

        resultado = executor.asegurar_proteccion(**ARGS)

        assert resultado.posicion_cerrada
        assert len(_ventas_a_mercado(ib_falso)) == 1
