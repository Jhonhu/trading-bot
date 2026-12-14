"""Tests de la validación cruzada de cuenta.

El escenario que estas pruebas protegen es concreto: alguien cambia
``docker-compose.yml`` a la cuenta live pero olvida actualizar el ``.env`` del
bot (o al revés), o se loguea en la cuenta equivocada durante la reconexión
manual del domingo por VNC.

La validación corre en DOS momentos, y la reacción es distinta en cada uno:

* **Al arrancar** → el bot se rehúsa a arrancar.
* **Al reconectar** → el bot entra en ``pausado_por_discrepancia_cuenta``,
  porque matar el proceso en medio de una operación continua sería peor.

Y los dos tipos de pausa se comportan distinto respecto a las consultas de
posiciones, que es la diferencia operativa clave del sistema.
"""

from __future__ import annotations

from typing import Any, List

import pytest

from src.broker.ib_integration import (
    IBIntegration,
    MomentoValidacion,
    enmascarar_cuenta,
)
from src.trading.state_store import EstadoPausa, OrigenPausa


# ===========================================================================
# Validación al arrancar
# ===========================================================================
class TestValidacionAlArranque:
    """Al arrancar, una cuenta distinta debe impedir el arranque."""

    def test_cuenta_correcta_valida(self, ib: Any) -> None:
        """Si la cuenta conectada coincide, la validación pasa."""
        resultado = ib.validar_cuenta(MomentoValidacion.ARRANQUE)

        assert resultado.coincide
        assert resultado.momento == "arranque"
        assert resultado.trading_mode == "paper"

    def test_cuenta_distinta_falla(self, config: Any, ib_falso: Any) -> None:
        """Una cuenta distinta a la esperada produce discrepancia."""
        ib_falso.cuentas = ["U7654321"]  # cuenta live por error
        integracion = IBIntegration(config, ib_cliente=ib_falso)

        resultado = integracion.validar_cuenta(MomentoValidacion.ARRANQUE)

        assert not resultado.coincide
        assert "DISCREPANCIA DE CUENTA" in resultado.mensaje
        assert resultado.momento == "arranque"

    def test_sin_cuentas_falla_con_instrucciones(self, config: Any, ib_falso: Any) -> None:
        """Si IBGateway no reporta cuentas, se explica que falta el login."""
        ib_falso.cuentas = []
        integracion = IBIntegration(config, ib_cliente=ib_falso)

        resultado = integracion.validar_cuenta(MomentoValidacion.ARRANQUE)

        assert not resultado.coincide
        assert "VNC" in resultado.mensaje

    def test_varias_cuentas_se_trata_como_discrepancia(
        self, config: Any, ib_falso: Any
    ) -> None:
        """Con varias cuentas en sesión no se puede garantizar sobre cuál se opera.

        Aunque la cuenta esperada esté entre ellas, se bloquea por precaución:
        no hay forma de asegurar a cuál irían las órdenes.
        """
        ib_falso.cuentas = ["DU1234567", "U7654321"]
        integracion = IBIntegration(config, ib_cliente=ib_falso)

        resultado = integracion.validar_cuenta(MomentoValidacion.ARRANQUE)

        assert not resultado.coincide
        assert "2 cuentas" in resultado.mensaje

    def test_los_numeros_de_cuenta_se_enmascaran(self, config: Any, ib_falso: Any) -> None:
        """El detalle serializado nunca expone el número completo."""
        ib_falso.cuentas = ["U7654321"]
        integracion = IBIntegration(config, ib_cliente=ib_falso)

        detalle = integracion.validar_cuenta(MomentoValidacion.ARRANQUE).como_detalle()

        assert "U7654321" not in str(detalle)
        assert "DU1234567" not in str(detalle)

    def test_enmascarar_cuenta(self) -> None:
        """El enmascarado conserva lo justo para identificar sin exponer."""
        assert enmascarar_cuenta("DU1234567") == "DU***567"
        assert enmascarar_cuenta("") == "(vacía)"
        assert enmascarar_cuenta("AB") == "**"


# ===========================================================================
# Validación al reconectar
# ===========================================================================
class TestValidacionAlReconectar:
    """En una reconexión, la discrepancia auto-pausa en vez de matar el proceso."""

    def test_dispara_el_callback_de_discrepancia(self, config: Any, ib_falso: Any) -> None:
        """El callback registrado recibe el resultado fallido."""
        ib_falso.cuentas = ["U7654321"]
        integracion = IBIntegration(config, ib_cliente=ib_falso)

        recibidos: List[Any] = []
        integracion.registrar_callback_discrepancia(recibidos.append)

        integracion.validar_cuenta(MomentoValidacion.RECONEXION)

        assert len(recibidos) == 1
        assert recibidos[0].momento == "reconexion"

    def test_activa_pausado_por_discrepancia(
        self, controller: Any, ib_falso: Any, estado: Any
    ) -> None:
        """La reconexión con cuenta equivocada activa el estado correcto."""
        ib_falso.cuentas = ["U7654321"]

        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        pausa = estado.obtener_pausa()
        assert pausa.estado == EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA.value
        assert pausa.origen == OrigenPausa.VALIDACION_CUENTA.value

    def test_una_discrepancia_al_arranque_no_auto_pausa(
        self, controller: Any, ib_falso: Any, estado: Any
    ) -> None:
        """Al arrancar la decisión la toma main.py (no arrancar), no el controller."""
        ib_falso.cuentas = ["U7654321"]

        controller.ib.validar_cuenta(MomentoValidacion.ARRANQUE)

        assert not estado.obtener_pausa().esta_pausado

    def test_alerta_critica_al_usuario(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """Se envía una alerta crítica explicando qué pasó y qué hacer."""
        ib_falso.cuentas = ["U7654321"]

        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        criticas = [m for m, critica in alertas if critica]
        assert criticas
        assert "pausado_por_discrepancia_cuenta" in criticas[0]
        assert "/reanudar" in criticas[0]

    def test_explica_que_el_capital_sigue_protegido(
        self, controller: Any, ib_falso: Any, alertas: List[tuple]
    ) -> None:
        """El mensaje aclara que las órdenes GTC siguen vivas en IB.

        Es importante para que el usuario no entre en pánico y cierre
        posiciones a mano innecesariamente: el riesgo de una discrepancia es
        de integridad de datos, no de exposición financiera.
        """
        ib_falso.cuentas = ["U7654321"]

        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        texto = " ".join(m for m, _ in alertas)
        assert "GTC" in texto
        assert "no está desprotegido" in texto.lower() or "NO está desprotegido" in texto


# ===========================================================================
# Diferencia de comportamiento entre los dos tipos de pausa
# ===========================================================================
class TestDiferenciaEntreTiposDePausa:
    """La distinción operativa clave del sistema.

    * ``pausado_manual``: se paran las entradas nuevas, pero el monitoreo de
      posiciones abiertas sigue funcionando (la cuenta conectada es correcta).
    * ``pausado_por_discrepancia_cuenta``: se suspende TODA consulta de
      posiciones (los datos vendrían de la cuenta equivocada).
    """

    def test_pausado_manual_permite_consultar_posiciones(
        self, controller: Any, position_manager: Any
    ) -> None:
        """En pausa manual, el monitoreo sigue activo."""
        controller.activar_pausa_manual("prueba", OrigenPausa.USUARIO)

        permitido, _ = position_manager.consultas_permitidas()
        assert permitido, (
            "En pausado_manual la conexión sigue siendo la cuenta correcta: parar el "
            "monitoreo dejaría posiciones reales sin vigilancia sin ninguna razón."
        )

    def test_discrepancia_bloquea_consultas_de_posiciones(
        self, controller: Any, ib_falso: Any, position_manager: Any
    ) -> None:
        """En discrepancia de cuenta, no se consulta nada de posiciones."""
        ib_falso.cuentas = ["U7654321"]
        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        permitido, motivo = position_manager.consultas_permitidas()

        assert not permitido
        assert "cuenta equivocada" in motivo

    def test_discrepancia_devuelve_none_no_diccionario_vacio(
        self, controller: Any, ib_falso: Any, position_manager: Any
    ) -> None:
        """Ni se llama a IB, y el resultado dice "no lo sé", no "no hay nada".

        Hasta el 13/10/2026 esto devolvía ``{}``, que afirma "observé cero
        posiciones" — y aquí hay una posición de NVDA en la cuenta equivocada,
        así que la afirmación era falsa además de imposible. ``None`` es lo que
        impide que el apilamiento y el tope de posiciones lean esa ignorancia
        como vía libre.

        Si alguien vuelve a poner ``{}`` aquí, esta prueba cae y la de
        ``RiskManager`` también.
        """
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("U7654321", "NVDA", 10, 120.0)]
        ib_falso.cuentas = ["U7654321"]
        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        posiciones = position_manager.obtener_posiciones_ib()

        assert posiciones is None, "en discrepancia no se puede afirmar nada"
        # `evaluar_todas` sí devuelve un diccionario vacío, y es correcto: la
        # pregunta que contesta es "qué posiciones pude evaluar", y la respuesta
        # honesta es ninguna.
        assert position_manager.evaluar_todas() == {}

    def test_en_discrepancia_el_riesgo_no_dimensiona(
        self, controller: Any, ib_falso: Any, position_manager: Any, risk_manager: Any,
        resumen_cuenta: Any
    ) -> None:
        """LA PROPIEDAD QUE SE COMPRA, de punta a punta.

        Que ``obtener_posiciones_ib`` devuelva ``None`` solo sirve si quien
        dimensiona lo rechaza. Esta prueba une los dos extremos: discrepancia de
        cuenta activa, posiciones desconocidas, y el gestor de riesgo negándose
        a calcular un tamaño.

        Antes del 13/10/2026 esto habría devuelto una cantidad: el apilamiento
        no veía la posición de NVDA y el tope contaba cero plazas ocupadas.
        """
        from src.risk.risk_manager import MotivoBloqueoRiesgo
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("U7654321", "NVDA", 10, 120.0)]
        ib_falso.cuentas = ["U7654321"]
        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        resultado = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=120.0,
            stop_loss=114.0,
            profit_target=144.0,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib=position_manager.obtener_posiciones_ib(),
            posiciones_manuales=position_manager.obtener_posiciones_manuales(),
        )

        assert not resultado.permitido
        assert resultado.cantidad == 0
        assert (
            resultado.motivo_codigo
            == MotivoBloqueoRiesgo.SIN_DATOS_POSICIONES.value
        )

    def test_pausado_manual_si_devuelve_posiciones(
        self, controller: Any, ib_falso: Any, position_manager: Any
    ) -> None:
        """En pausa manual las posiciones sí se leen con normalidad."""
        from tests.conftest import PosicionFalsa

        ib_falso.posiciones = [PosicionFalsa("DU1234567", "NVDA", 10, 120.0)]
        controller.activar_pausa_manual("prueba", OrigenPausa.USUARIO)

        posiciones = position_manager.obtener_posiciones_ib()
        assert "NVDA" in posiciones
        assert posiciones["NVDA"].cantidad == 10

    def test_posiciones_manuales_sobreviven_a_la_discrepancia(
        self, controller: Any, ib_falso: Any, position_manager: Any, estado: Any
    ) -> None:
        """El registro manual de TTWO vive en el bot, no en IB: sigue siendo fiable."""
        from src.timeutils import a_iso_utc, ahora_utc
        from src.trading.state_store import PosicionManual

        estado.registrar_posicion_manual(
            PosicionManual("TTWO", 20, 150.0, a_iso_utc(ahora_utc()))
        )
        ib_falso.cuentas = ["U7654321"]
        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        manuales = position_manager.obtener_posiciones_manuales()
        assert "TTWO" in manuales


# ===========================================================================
# Reanudar tras una discrepancia
# ===========================================================================
class TestReanudarTrasDiscrepancia:
    """``/reanudar`` revalida la cuenta antes de dar por buena la reanudación."""

    def test_no_reanuda_si_la_cuenta_sigue_mal(
        self, controller: Any, ib_falso: Any, estado: Any
    ) -> None:
        """Si el usuario no corrigió nada, el bot se vuelve a pausar."""
        ib_falso.cuentas = ["U7654321"]
        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        mensaje = controller.reanudar()

        assert "SIGUE sin coincidir" in mensaje
        assert (
            estado.obtener_pausa().estado
            == EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA.value
        )

    def test_reanuda_si_la_cuenta_ya_es_correcta(
        self, controller: Any, ib_falso: Any, estado: Any
    ) -> None:
        """Corregida la cuenta, la reanudación funciona."""
        ib_falso.cuentas = ["U7654321"]
        controller.ib.validar_cuenta(MomentoValidacion.RECONEXION)

        ib_falso.cuentas = ["DU1234567"]  # el usuario se logueó bien por VNC
        mensaje = controller.reanudar()

        assert "Discrepancia resuelta" in mensaje
        assert not estado.obtener_pausa().esta_pausado
