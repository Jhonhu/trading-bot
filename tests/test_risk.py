"""Tests del gestor de riesgo.

Cubre las tres responsabilidades del módulo:

1. **Unificación de la pausa** — que tocar un límite active EXACTAMENTE el
   mismo mecanismo que ``/pausar``, no una implementación paralela. Es el test
   más importante del archivo: dos implementaciones distintas divergirían con
   el tiempo y acabarían comportándose diferente ante la misma situación.
2. **Prevención de apilamiento** y cálculo de tamaño de posición.
3. **Freno de gasto de Claude API** con degradación progresiva.
"""

from __future__ import annotations

import copy

from datetime import date
from typing import Any, List

import pytest

from src.compliance.trade_journal import TipoEvento
from src.risk.risk_manager import ModoGastoIA, MotivoBloqueoRiesgo
from src.trading.state_store import EstadoPausa, OrigenPausa

# Los eventos del journal se fechan en zona de MERCADO. Los tests usan la
# fecha de mercado real de hoy (fixture `hoy_mercado`) para que un evento
# registrado sin `momento` explícito caiga en el mismo día que se consulta.


# ===========================================================================
# Unificación del mecanismo de pausa
# ===========================================================================
class TestUnificacionDePausa:
    """Tocar un límite de riesgo debe usar el MISMO mecanismo que ``/pausar``."""

    @pytest.mark.parametrize(
        "limite,pnl_dia,pnl_mes,patrimonio",
        [
            ("daily_loss", -2_600.0, 0.0, 50_000.0),
            ("monthly_loss", 0.0, -7_600.0, 50_000.0),
        ],
    )
    def test_limite_activa_pausado_manual(
        self,
        controller: Any,
        journal: Any,
        estado: Any,
        resumen_cuenta: Any,
        hoy_mercado: date,
        limite: str,
        pnl_dia: float,
        pnl_mes: float,
        patrimonio: float,
    ) -> None:
        """Cada límite de pérdida activa el estado ``pausado_manual``."""
        if pnl_dia:
            journal.registrar(
                TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=pnl_dia
            )
        if pnl_mes:
            journal.registrar(
                TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=pnl_mes
            )

        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        pausa = estado.obtener_pausa()
        assert pausa.estado == EstadoPausa.PAUSADO_MANUAL.value, (
            f"Tocar {limite} debe activar el MISMO estado que /pausar, no uno propio."
        )
        assert pausa.origen == OrigenPausa.LIMITE_RIESGO.value

    def test_drawdown_activa_pausado_manual(
        self, controller: Any, estado: Any, resumen_cuenta: Any, hoy_mercado: date
    ) -> None:
        """El drawdown también usa el mismo mecanismo."""
        # Primera evaluación: registra el pico en 50.000.
        controller.risk_manager.evaluar_limites(resumen_cuenta, hoy_mercado)

        # El patrimonio cae un 22%, por encima del límite del 20%.
        resumen_cuenta.patrimonio_liquido = 39_000.0
        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        pausa = estado.obtener_pausa()
        assert pausa.estado == EstadoPausa.PAUSADO_MANUAL.value
        assert "drawdown" in pausa.motivo.lower()

    def test_el_efecto_es_identico_al_de_pausar(
        self,
        controller: Any,
        ib_falso: Any,
        journal: Any,
        estado: Any,
        resumen_cuenta: Any,
        hoy_mercado: date,
    ) -> None:
        """El límite de riesgo cancela órdenes working, igual que ``/pausar``.

        Si fueran dos implementaciones distintas, esta es la diferencia que se
        colaría: la pausa manual cancelaría las entradas en curso y la
        automática las dejaría vivas, ejecutándose mientras el bot se cree
        pausado.
        """
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=0)
        journal.registrar(TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=-2_600.0)

        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        assert ib_falso.ordenes_canceladas, (
            "Tocar un límite debe cancelar las órdenes de entrada en curso, exactamente "
            "igual que /pausar."
        )

    def test_el_mensaje_indica_el_limite_y_el_mecanismo(
        self, controller: Any, journal: Any, estado: Any, resumen_cuenta: Any, hoy_mercado: date
    ) -> None:
        """El aviso dice qué límite se tocó y que se usó el mecanismo de /pausar."""
        journal.registrar(TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=-2_600.0)

        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        motivo = estado.obtener_pausa().motivo
        assert "pérdida diaria" in motivo
        assert "/pausar" in motivo
        assert "/reanudar" in motivo

    def test_el_limite_reportado_viene_de_la_configuracion(
        self,
        controller: Any,
        journal: Any,
        estado: Any,
        resumen_cuenta: Any,
        config: Any,
        hoy_mercado: date,
    ) -> None:
        """El límite mostrado se lee del YAML, no está escrito en el código.

        Un valor duplicado en el código se desincronizaría al ajustar
        risk_config.yaml, y la alerta mostraría un límite distinto al aplicado.
        """
        config.risk["limits"]["max_daily_loss"] = 0.03
        journal.registrar(TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=-1_600.0)

        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        assert "3.00%" in estado.obtener_pausa().motivo

    def test_sin_limite_tocado_no_pausa(
        self, controller: Any, estado: Any, resumen_cuenta: Any, hoy_mercado: date
    ) -> None:
        """Una pérdida pequeña no activa nada."""
        controller.journal.registrar(
            TipoEvento.POSICION_CERRADA, simbolo="NVDA", pnl_realizado=-100.0
        )

        controller.risk_manager.aplicar_limites(resumen_cuenta, hoy_mercado)

        assert not estado.obtener_pausa().esta_pausado


# ===========================================================================
# Prevención de apilamiento
# ===========================================================================
class TestPrevencionDeApilamiento:
    """Nunca una segunda entrada sobre un símbolo con posición abierta."""

    def test_bloquea_si_hay_posicion_en_ib(self, risk_manager: Any) -> None:
        """Una posición reportada por IB bloquea la entrada nueva."""
        resultado = risk_manager.verificar_apilamiento("NVDA", {"NVDA": object()}, {})

        assert not resultado.permitido
        assert resultado.motivo_codigo == MotivoBloqueoRiesgo.POSICION_YA_ABIERTA.value

    def test_bloquea_si_hay_posicion_manual(self, risk_manager: Any) -> None:
        """Una posición registrada a mano (TTWO en el broker secundario) también bloquea."""
        resultado = risk_manager.verificar_apilamiento("TTWO", {}, {"TTWO": object()})

        assert not resultado.permitido
        assert "registro manual" in resultado.motivo

    def test_permite_si_no_hay_posicion(self, risk_manager: Any) -> None:
        """Sin posición abierta, la entrada puede evaluarse."""
        assert risk_manager.verificar_apilamiento("NVDA", {}, {}).permitido

    def test_el_calculo_de_tamano_respeta_el_bloqueo(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """El tamaño ni se calcula si hay apilamiento: devuelve cantidad cero."""
        resultado = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=120.0,
            stop_loss=114.0,
            profit_target=144.0,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib={"NVDA": object()},
            posiciones_manuales={},
        )

        assert not resultado.permitido
        assert resultado.cantidad == 0

    def test_el_motivo_dice_el_riesgo_real_por_operacion(self, risk_manager: Any) -> None:
        """Con `:.0%` el 0,5% salía como "0%": "rompería el límite de 0% por operación"."""
        resultado = risk_manager.verificar_apilamiento("NVDA", {"NVDA": object()}, {})

        assert "0.5% por operación" in resultado.motivo
        assert "de 0% por" not in resultado.motivo


# ===========================================================================
# Validación de niveles propuestos por Claude
# ===========================================================================
class TestValidacionDeNiveles:
    """Claude propone los niveles; el sistema los aprueba o los rechaza enteros."""

    def test_niveles_validos(self, risk_manager: Any) -> None:
        """Un stop del 5% con R:R 4.0 pasa la validación."""
        resultado = risk_manager.validar_niveles(120.0, 114.0, 144.0)

        assert resultado.permitido
        assert resultado.relacion_riesgo_beneficio == pytest.approx(4.0, abs=0.01)

    def test_rechaza_stop_por_encima_de_la_entrada(self, risk_manager: Any) -> None:
        """Un stop por encima del precio se ejecutaría de inmediato."""
        assert not risk_manager.validar_niveles(120.0, 125.0, 140.0).permitido

    def test_rechaza_stop_demasiado_cerca(self, risk_manager: Any) -> None:
        """Un stop a menos del 1.5% salta por ruido normal del mercado."""
        resultado = risk_manager.validar_niveles(120.0, 119.5, 144.0)

        assert not resultado.permitido
        assert "demasiado cerca" in resultado.motivo

    def test_rechaza_stop_demasiado_lejos(self, risk_manager: Any) -> None:
        """Un stop a más del 8% obligaría a un tamaño inviable."""
        resultado = risk_manager.validar_niveles(120.0, 100.0, 200.0)

        assert not resultado.permitido
        assert "demasiado lejos" in resultado.motivo

    def test_rechaza_relacion_riesgo_beneficio_baja(self, risk_manager: Any) -> None:
        """Se exige un R:R mínimo de 1.5."""
        resultado = risk_manager.validar_niveles(120.0, 114.0, 126.0)  # R:R = 1.0

        assert not resultado.permitido
        assert "riesgo/beneficio" in resultado.motivo

    def test_rechaza_si_falta_algun_nivel(self, risk_manager: Any) -> None:
        """Sin ambos niveles no se puede construir el bracket."""
        assert not risk_manager.validar_niveles(120.0, None, 144.0).permitido
        assert not risk_manager.validar_niveles(120.0, 114.0, None).permitido

    def test_nunca_ajusta_los_niveles_en_silencio(self, risk_manager: Any) -> None:
        """Un nivel inválido invalida la recomendación completa.

        Corregir el stop por cuenta propia produciría una operación que ya no
        corresponde al análisis que la justificaba.
        """
        resultado = risk_manager.validar_niveles(120.0, 100.0, 200.0)

        assert not resultado.permitido
        assert resultado.cantidad == 0


# ===========================================================================
# Tamaño de posición
# ===========================================================================
class TestTamanoDePosicion:
    """El riesgo se mide sobre la pérdida si salta el stop, no sobre lo invertido."""

    def test_el_motivo_del_tamano_minimo_dice_el_riesgo_real(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Una cuenta de $1.000 arriesga $5: no alcanza ni para una acción."""
        from dataclasses import replace

        pequena = replace(resumen_cuenta, patrimonio_liquido=1_000.0,
                          efectivo_disponible=1_000.0, poder_compra=1_000.0)

        resultado = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 114.0, 144.0, pequena, {}, {}
        )

        assert resultado.motivo_codigo == MotivoBloqueoRiesgo.TAMANO_INVALIDO.value
        assert "un riesgo del 0.5%" in resultado.motivo

    def test_calculo_basico(
        self, risk_manager: Any, resumen_cuenta: Any, config: Any
    ) -> None:
        """El tamaño es (patrimonio x riesgo) / riesgo por acción, redondeado abajo.

        El riesgo por acción se mide desde el PEOR LLENADO POSIBLE —el precio
        límite—, no desde la referencia. Ver
        ``test_la_perdida_en_el_limite_no_supera_el_presupuesto`` para la razón.

        Las cifras se derivan de la configuración y no se fijan a mano: cuando
        `risk_per_trade` bajó de 2% a 0,5%, la versión anterior de este test
        seguía exigiendo las 166 acciones del 2% y solo delataba el cambio con un
        número suelto, sin decir de dónde salía.
        """
        riesgo_por_operacion = float(config.risk["capital"]["risk_per_trade"])
        margen = risk_manager.margen_entrada()
        esperadas = int(
            resumen_cuenta.patrimonio_liquido
            * riesgo_por_operacion
            / (120.0 * (1.0 + margen) - 114.0)
        )

        resultado = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=120.0,
            stop_loss=114.0,
            profit_target=144.0,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib={},
            posiciones_manuales={},
        )

        assert resultado.permitido
        assert resultado.cantidad == esperadas
        # El riesgo informado es el del PEOR llenado, no el de la referencia.
        # Informar los 6,00 de la referencia diria 222 dolares cuando lo que de
        # verdad se arriesga son 248: seria subestimar justo la cifra que el
        # usuario mira para aprobar.
        assert resultado.riesgo_total_usd == pytest.approx(
            esperadas * (120.0 * (1.0 + margen) - 114.0)
        )

    def test_el_techo_de_exposicion_no_anula_el_dimensionamiento(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Con un stop normal, quien manda es el riesgo, no el techo.

        Si el techo estuviera mal calibrado (por ejemplo al 25% con un riesgo
        del 2%), mandaría en todos los casos y todas las posiciones saldrían
        del mismo tamaño sin importar dónde esté el stop — que es justo lo
        contrario de dimensionar por riesgo.
        """
        cerca = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 115.0, 144.0, resumen_cuenta, {}, {}
        )
        lejos = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 111.0, 140.0, resumen_cuenta, {}, {}
        )

        assert cerca.cantidad > lejos.cantidad, (
            "Un stop más cercano debe permitir MÁS acciones para el mismo riesgo en "
            "dólares. Si salen iguales, el techo de exposición está anulando el cálculo."
        )

    def test_el_techo_actua_con_un_stop_muy_pegado(
        self, config: Any, journal: Any, resumen_cuenta: Any
    ) -> None:
        """Con el stop al mínimo permitido, el techo sí debe frenar.

        La condición se construye a propósito en vez de usar el gestor de la
        configuración desplegada: con `risk_per_trade` en 0,5% el techo ya no es
        alcanzable (manda cuando riesgo/distancia_stop supera el techo, o sea con
        el stop bajo 1%, y el mínimo permitido es 1,5%). El código del techo sigue
        vivo y sigue siendo la protección si algún día se vuelve a subir el
        riesgo por operación, así que se sigue probando aquí.
        """
        from src.risk.risk_manager import RiskManager

        config_riesgo = copy.deepcopy(config.risk)
        config_riesgo["capital"]["risk_per_trade"] = 0.02

        gestor = RiskManager(
            config_riesgo=config_riesgo,
            config_ia=config.claude_api,
            journal=journal,
            ruta_gasto=config.state_path("api_spend"),
        )

        resultado = gestor.calcular_tamano_posicion(
            "NVDA", 120.0, 118.0, 135.0, resumen_cuenta, {}, {}
        )

        assert resultado.permitido
        assert any("techo de exposición" in a for a in resultado.advertencias)
        assert resultado.capital_comprometido <= resumen_cuenta.patrimonio_liquido * 0.50 + 120

    def test_el_riesgo_nunca_supera_el_2_por_ciento(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """La pérdida esperada si salta el stop no excede el límite."""
        resultado = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=120.0,
            stop_loss=114.0,
            profit_target=144.0,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib={},
            posiciones_manuales={},
        )

        assert resultado.riesgo_pct_patrimonio <= 0.02 + 1e-9

    def test_reduccion_por_correlacion(self, risk_manager: Any, resumen_cuenta: Any) -> None:
        """Con correlación alta, el tamaño se reduce a la mitad."""
        completo = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 117.0, 132.0, resumen_cuenta, {}, {}, factor_correlacion=1.0
        )
        reducido = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 117.0, 132.0, resumen_cuenta, {}, {}, factor_correlacion=0.5
        )

        assert reducido.cantidad < completo.cantidad
        assert any("correlación" in a for a in reducido.advertencias)

    def test_sin_datos_de_cuenta_no_calcula(self, risk_manager: Any) -> None:
        """Sin patrimonio no hay porcentaje que aplicar."""
        resultado = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 114.0, 144.0, None, {}, {}
        )

        assert not resultado.permitido
        assert resultado.motivo_codigo == MotivoBloqueoRiesgo.SIN_DATOS_CUENTA.value

    def test_recalculo_tras_fill_parcial(self, risk_manager: Any) -> None:
        """Las cifras se rehacen sobre la cantidad realmente ejecutada."""
        resultado = risk_manager.recalcular_para_fill_parcial(8, 121.30, 114.0, 132.0)

        assert resultado.cantidad == 8
        assert resultado.riesgo_total_usd == pytest.approx(8 * (121.30 - 114.0))


# ===========================================================================
# Freno de gasto de Claude API
# ===========================================================================
class TestFrenoDeGastoIA:
    """Degradación progresiva: alerta al 80%, solo Haiku al 95%, corte al 100%."""

    def test_modo_normal_al_inicio(self, risk_manager: Any) -> None:
        """Sin gasto acumulado, todo funciona con normalidad."""
        estado = risk_manager.estado_gasto_ia()

        assert estado.modo == ModoGastoIA.NORMAL.value
        assert risk_manager.modelo_permitido("opus")[:2] == (True, "opus")

    def test_alerta_al_80_por_ciento(self, risk_manager: Any) -> None:
        """Al 80% se marca alerta pero no cambia el comportamiento."""
        risk_manager.registrar_gasto_ia(12.10)  # 80.7% de $15

        estado = risk_manager.estado_gasto_ia()
        assert estado.modo == ModoGastoIA.ALERTA.value
        assert risk_manager.modelo_permitido("opus")[1] == "opus"

    def test_modo_degradado_fuerza_haiku(self, risk_manager: Any) -> None:
        """Al 95%, una petición de Opus se sirve con Haiku."""
        risk_manager.registrar_gasto_ia(14.30)  # 95.3%

        permitido, modelo, explicacion = risk_manager.modelo_permitido("opus")

        assert permitido
        assert modelo == "haiku"
        assert "degradado" in explicacion.lower()

    def test_corte_total_al_100_por_ciento(self, risk_manager: Any) -> None:
        """Al 100% no se llama a Claude en absoluto."""
        risk_manager.registrar_gasto_ia(15.50)

        permitido, modelo, explicacion = risk_manager.modelo_permitido("haiku")

        assert not permitido
        assert modelo == ""
        assert "stop-loss" in explicacion, (
            "El mensaje debe tranquilizar: las protecciones mecánicas nunca dependieron "
            "de Claude."
        )

    def test_el_gasto_se_reinicia_al_cambiar_de_mes(self, risk_manager: Any) -> None:
        """El acumulado es mensual, ligado al ciclo de facturación."""
        from datetime import datetime, timezone

        risk_manager.registrar_gasto_ia(
            14.0, momento=datetime(2026, 7, 15, tzinfo=timezone.utc)
        )
        estado_agosto = risk_manager.estado_gasto_ia(
            momento=datetime(2026, 8, 1, tzinfo=timezone.utc)
        )

        assert estado_agosto.gastado_usd == 0.0
        assert estado_agosto.modo == ModoGastoIA.NORMAL.value

    def test_estimacion_de_costo(self, risk_manager: Any) -> None:
        """El costo se calcula con las tarifas de config.yaml."""
        costo = risk_manager.estimar_costo_llamada("haiku", 10_000, 1_000)

        # 10.000 × $1/MTok + 1.000 × $5/MTok = 0.01 + 0.005
        assert costo == pytest.approx(0.015, abs=1e-6)


# ===========================================================================
# Proteger una posición abierta no es lo mismo que aprobar una entrada
# ===========================================================================
class TestValidacionParaProteger:
    """Los niveles de una posición YA ABIERTA se juzgan con otro criterio.

    `validar_niveles` contesta "¿vale la pena abrir esto?" y por eso exige un
    ratio riesgo/beneficio mínimo. Reconstruir el bracket de una posición que ya
    existe es otra pregunta: la exposición está tomada, y la única alternativa a
    unos niveles poco atractivos es **ninguna protección**, que es estrictamente
    peor.

    El caso que lo destapó: subir `min_risk_reward_ratio` a 4.0 hizo que una
    posición llenada a 120.36 —en vez de los 120.00 de referencia— quedara con un
    ratio real de 3.72 sobre sus propios niveles guardados. Con la validación de
    entrada, la tarea periódica se negaba a recolocarle el bracket y la dejaba
    desnuda por un criterio de calidad de entrada.
    """

    def test_acepta_un_ratio_por_debajo_del_minimo_de_entrada(
        self, risk_manager: Any
    ) -> None:
        """Es el caso exacto del fill a 120.36 con niveles de 114 y 144."""
        entrada = risk_manager.validar_niveles(120.36, 114.0, 144.0)
        proteccion = risk_manager.validar_niveles_para_proteger(120.36, 114.0, 144.0)

        assert not entrada.permitido, "Como propuesta de entrada no alcanza el ratio"
        assert proteccion.permitido, (
            "Como protección de una posición abierta sí: la alternativa es dejarla "
            "sin bracket"
        )

    def test_rechaza_un_stop_por_encima_de_la_entrada(self, risk_manager: Any) -> None:
        """Esto sí se rechaza siempre: se ejecutaría de inmediato.

        Es el mecanismo del incidente del 11/09/2026.
        """
        resultado = risk_manager.validar_niveles_para_proteger(120.0, 125.0, 144.0)

        assert not resultado.permitido

    def test_rechaza_un_target_por_debajo_de_la_entrada(self, risk_manager: Any) -> None:
        """Simetría: un target bajo la entrada también se llenaría solo."""
        resultado = risk_manager.validar_niveles_para_proteger(120.0, 114.0, 118.0)

        assert not resultado.permitido

    def test_rechaza_niveles_ausentes(self, risk_manager: Any) -> None:
        """Sin los dos niveles no se puede construir un bracket."""
        assert not risk_manager.validar_niveles_para_proteger(120.0, None, 144.0).permitido
        assert not risk_manager.validar_niveles_para_proteger(120.0, 114.0, None).permitido

    def test_acepta_un_stop_mas_ancho_que_el_maximo_de_entrada(
        self, risk_manager: Any
    ) -> None:
        """La banda del stop es criterio de entrada, no de seguridad.

        Un stop al 12% sería demasiado ancho para ABRIR, pero si la posición ya
        está abierta con esos niveles, colocarlos protege más que no colocar nada.
        """
        resultado = risk_manager.validar_niveles_para_proteger(120.0, 105.6, 200.0)

        assert resultado.permitido


# ===========================================================================
# Tope de posiciones simultáneas
# ===========================================================================
class TestPosicionesSimultaneas:
    """Cuántas posiciones puede tener abiertas el bot a la vez.

    No existía. Con dos símbolos era casi irrelevante: el bot no tenía con qué
    llenarse. Medido sobre 24 símbolos y 10 años con la configuración actual
    (3/5, R:B 4.0), el sistema habría tenido 19 o más posiciones abiertas el 53%
    de los días, y las 24 a la vez el 3% — hasta el 48% del patrimonio en riesgo
    simultáneo. El ratio 4.0 alarga el sostenimiento (mediana 23 días, p90 122),
    así que la cartera vive llena.

    Los frenos de pérdida agregada existen, pero actúan DESPUÉS de la pérdida.
    Esta puerta actúa antes de tomar la exposición.
    """

    def test_permite_entrar_por_debajo_del_tope(self, risk_manager: Any) -> None:
        """Con hueco disponible no bloquea nada."""
        resultado = risk_manager.verificar_posiciones_simultaneas(
            posiciones_ib={}, posiciones_manuales={}
        )

        assert resultado.permitido

    def test_bloquea_al_alcanzar_el_tope(self, risk_manager: Any, config: Any) -> None:
        """Al tope, una entrada más se rechaza antes de dimensionarla."""
        tope = int(config.risk.get("capital", {}).get("max_concurrent_positions", 2))
        posiciones = {f"SIM{i}": object() for i in range(tope)}

        resultado = risk_manager.verificar_posiciones_simultaneas(
            posiciones_ib=posiciones, posiciones_manuales={}
        )

        assert not resultado.permitido
        assert resultado.motivo_codigo == "tope_posiciones_simultaneas"

    def test_las_posiciones_manuales_cuentan_para_el_tope(
        self, risk_manager: Any, config: Any
    ) -> None:
        """TTWO en el broker secundario consume riesgo real aunque el bot no la ejecute.

        Si no contaran, el tope se podría rebasar por la puerta de atrás y el
        riesgo agregado dejaría de estar acotado.
        """
        tope = int(config.risk.get("capital", {}).get("max_concurrent_positions", 2))
        manuales = {f"MAN{i}": object() for i in range(tope)}

        resultado = risk_manager.verificar_posiciones_simultaneas(
            posiciones_ib={}, posiciones_manuales=manuales
        )

        assert not resultado.permitido

    def test_un_simbolo_en_las_dos_fuentes_cuenta_una_vez(
        self, risk_manager: Any
    ) -> None:
        """La misma posición vista por IB y registrada a mano es una sola.

        Contarla dos veces bloquearía entradas con hueco disponible de verdad.
        """
        resultado = risk_manager.verificar_posiciones_simultaneas(
            posiciones_ib={"NVDA": object()}, posiciones_manuales={"NVDA": object()}
        )

        assert resultado.permitido

    def test_el_dimensionamiento_aplica_el_tope(
        self, risk_manager: Any, resumen_cuenta: Any, config: Any
    ) -> None:
        """La puerta tiene que estar en el camino real, no solo disponible.

        Si `calcular_tamano_posicion` no la llamara, el tope existiría en el
        código y no en el comportamiento.
        """
        tope = int(config.risk.get("capital", {}).get("max_concurrent_positions", 2))
        posiciones = {f"SIM{i}": object() for i in range(tope)}

        resultado = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 114.0, 144.0, resumen_cuenta, posiciones, {}
        )

        assert not resultado.permitido
        assert resultado.cantidad == 0

    def test_el_tope_es_coherente_con_el_freno_de_perdida_diaria(
        self, risk_manager: Any, config: Any
    ) -> None:
        """Aritmética que no se puede desalinear en silencio.

        Cada posición arriesga `risk_per_trade`. Si `tope x risk_per_trade`
        supera `max_daily_loss`, una jornada en la que salten todos los stops
        rebasa el freno diario — el freno se activaría DESPUÉS, con una pérdida
        mayor que la que el diseño contempla.

        Subir el tope es legítimo, pero entonces hay que bajar el riesgo por
        operación o subir el freno diario, y esa es una decisión consciente. Este
        test obliga a tomarla en vez de descubrirla un martes malo.
        """
        capital = config.risk.get("capital", {})
        limites = config.risk.get("limits", {})

        # Se leen sin valor por omisión a propósito. Con `.get(clave, default)`
        # una ruta equivocada devolvería el default y el test pasaría por
        # coincidencia — que es exactamente lo que le pasó a este test en su
        # primera versión: leía `config.risk["risk_per_trade"]`, que es None
        # porque vive bajo `capital`, y comparaba contra el 0.02 del default.
        assert "max_concurrent_positions" in capital, "ruta de configuración equivocada"
        assert "risk_per_trade" in capital, "ruta de configuración equivocada"
        assert "max_daily_loss" in limites, "ruta de configuración equivocada"

        tope = int(capital["max_concurrent_positions"])
        riesgo_por_operacion = float(capital["risk_per_trade"])
        perdida_diaria = float(limites["max_daily_loss"])

        assert tope * riesgo_por_operacion <= perdida_diaria, (
            f"Tope {tope} x riesgo {riesgo_por_operacion:.1%} = "
            f"{tope * riesgo_por_operacion:.1%} de riesgo simultáneo, por encima "
            f"del freno diario de {perdida_diaria:.1%}"
        )


class TestElPresupuestoDeRiesgoEsUnTecho:
    """El riesgo real nunca puede superar al presupuestado.

    Detectado el 09/10/2026 con la PRIMERA operacion cerrada del libro sombra en
    nueve dias, y por dos cifras que no encajaban: el target no salia del precio
    pagado. Al tirar de ahi aparecio que el tamano se calculaba con una
    distancia y la perdida ocurria con otra.

    CAT: referencia 839,91, stop 794,71 (distancia 45,20), llenado a 843,17.
    Presupuestado 107 x 45,20 = 4.836 dolares. Perdido 107 x 48,46 = 5.185. El
    exceso es exactamente deslizamiento / distancia.
    """

    def test_la_perdida_en_el_limite_no_supera_el_presupuesto(
        self, risk_manager: Any, resumen_cuenta: Any, config: Any
    ) -> None:
        """LA PROPIEDAD QUE SE COMPRA. Si llena al limite, el riesgo cuadra.

        La entrada es una orden limite por ENCIMA de la referencia y el stop se
        fija al nacer la recomendacion, asi que el peor llenado posible es el
        propio precio limite. Dimensionar desde ahi convierte el presupuesto en
        un techo.
        """
        margen = risk_manager.margen_entrada()
        presupuesto = resumen_cuenta.patrimonio_liquido * float(
            config.risk["capital"]["risk_per_trade"]
        )

        resultado = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=120.0,
            stop_loss=114.0,
            profit_target=144.0,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib={},
            posiciones_manuales={},
        )

        perdida_en_el_peor_llenado = resultado.cantidad * (
            120.0 * (1.0 + margen) - 114.0
        )

        assert resultado.permitido
        assert perdida_en_el_peor_llenado <= presupuesto, (
            "llenar al precio limite no puede costar mas que el presupuesto"
        )

    def test_llenar_mejor_que_el_limite_deja_el_riesgo_por_debajo(
        self, risk_manager: Any, resumen_cuenta: Any, config: Any
    ) -> None:
        """Dimensionar por el peor caso solo puede equivocarse a la baja.

        Si la limite se ejecuta en la apertura por debajo de su precio -lo que
        paso en dos de las cuatro primeras del libro sombra- el riesgo queda por
        DEBAJO del presupuesto. Es la direccion correcta del error.
        """
        presupuesto = resumen_cuenta.patrimonio_liquido * float(
            config.risk["capital"]["risk_per_trade"]
        )

        resultado = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=120.0,
            stop_loss=114.0,
            profit_target=144.0,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib={},
            posiciones_manuales={},
        )

        # Llenado en la referencia, sin deslizamiento ninguno.
        perdida_si_llena_en_la_referencia = resultado.cantidad * (120.0 - 114.0)

        assert perdida_si_llena_en_la_referencia < presupuesto

    def test_un_stop_mas_estrecho_recorta_mas_el_tamano(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """El recorte muerde donde el riesgo era peor.

        El exceso es deslizamiento / distancia, asi que con el stop en su
        distancia minima (1,5%) y el margen amplio (0,6%) llegaba al 40%. Con un
        stop ancho apenas se nota. Esta prueba fija esa relacion: si alguien
        hace el recorte proporcional al precio en vez de a la distancia, cae.
        """
        def cantidad(stop: float) -> int:
            return risk_manager.calcular_tamano_posicion(
                simbolo="NVDA",
                precio_entrada=120.0,
                stop_loss=stop,
                profit_target=120.0 + (120.0 - stop) * 4.0,
                resumen_cuenta=resumen_cuenta,
                posiciones_ib={},
                posiciones_manuales={},
            ).cantidad

        margen = risk_manager.margen_entrada()
        # Stop estrecho (1,5% = 118,20) contra stop ancho (8% = 110,40).
        estrecho_sin_margen = 120.0 - 118.2
        estrecho_con_margen = 120.0 * (1.0 + margen) - 118.2
        ancho_sin_margen = 120.0 - 110.4
        ancho_con_margen = 120.0 * (1.0 + margen) - 110.4

        recorte_estrecho = 1.0 - estrecho_sin_margen / estrecho_con_margen
        recorte_ancho = 1.0 - ancho_sin_margen / ancho_con_margen

        assert recorte_estrecho > recorte_ancho * 3, (
            "el recorte tiene que ser mucho mayor con el stop estrecho"
        )
        assert cantidad(118.2) > 0 and cantidad(110.4) > 0

    def test_sin_configuracion_de_broker_usa_el_margen_amplio(
        self, journal: Any, config: Any
    ) -> None:
        """Olvidarse de cablear el broker deja el sistema MAS conservador.

        Es la direccion correcta del fallo: un defecto permisivo habria dejado
        el riesgo descubierto justo cuando nadie estaba mirando.
        """
        from src.risk.risk_manager import RiskManager

        sin_broker = RiskManager(
            config_riesgo=config.risk,
            config_ia=config.claude_api,
            journal=journal,
            ruta_gasto=config.state_path("api_spend"),
        )

        assert sin_broker.margen_entrada() == 0.006

    def test_el_margen_sale_de_la_misma_clave_que_lee_el_ejecutor(
        self, risk_manager: Any, config: Any
    ) -> None:
        """Copiar el numero dejaria el tamano y la orden midiendo cosas distintas.

        Es la deriva que este proyecto arrastra: dos copias de lo que gobierna, y
        la que se corrige es la que alguien esta leyendo.
        """
        esperado = float(
            config.interactive_brokers["entry_limit_slippage_delayed_pct"]
        )

        assert risk_manager.margen_entrada() == esperado
