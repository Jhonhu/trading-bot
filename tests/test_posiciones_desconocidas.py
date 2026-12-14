# -*- coding: utf-8 -*-
"""Pruebas de que "no pude preguntar" nunca se lee como "no hay nada".

`obtener_posiciones` devolvía un diccionario vacío en sus dos caminos de fallo
—sin sesión y excepción—, idéntico al que devuelve IB cuando de verdad no hay
posiciones. Esa ambigüedad ya produjo un falso cierre en producción: el
21/08/2026 a las 19:45:28 NY, durante el reinicio diario de IBGateway, el bot
registró y notificó el cierre de 2284 acciones de NVDA que seguían abiertas.

Entonces se taparon los dos caminos críticos con guardas de `esta_conectado`.
Quedaba un hueco que esas guardas no pueden cubrir: **la rama de excepción se
toma con la sesión viva**, así que `esta_conectado` es `True` y el llamador
recibe `{}` sin nada que lo delate. Por ahí el vacío permisivo llegaba al
dimensionado, donde el apilamiento no ve la posición que ya existe y el tope de
posiciones simultáneas cuenta cero plazas ocupadas.

El 13/10/2026 el contrato pasó a `Optional`: `None` cuando no se pudo preguntar.
Lo que fijan estas pruebas es la DISCRIMINACIÓN, no solo el rechazo — que `{}` y
`None` lleven a resultados distintos. Una prueba que solo comprobara "con `None`
bloquea" seguiría pasando si alguien hiciera que todo bloqueara siempre.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.risk.risk_manager import MotivoBloqueoRiesgo


class TestLaCapaDeTransporte:
    """`obtener_posiciones` distingue sus tres estados."""

    def test_sin_sesion_devuelve_none(self, ib: Any, ib_falso: Any) -> None:
        """Sin conexión no se puede afirmar nada sobre las posiciones."""
        ib_falso.conectado = False

        assert ib.obtener_posiciones() is None

    def test_con_sesion_viva_pero_ib_lanzando_devuelve_none(
        self, ib: Any, ib_falso: Any
    ) -> None:
        """EL HUECO QUE ESTO CIERRA.

        La sesión está viva —`esta_conectado` es `True`— y aun así no hay datos.
        Es el único camino que las guardas de conexión no pueden ver, y era por
        donde el `{}` permisivo llegaba al dimensionado.
        """
        def explota(account: str = "") -> Any:
            raise RuntimeError("IB no contestó")

        ib_falso.positions = explota

        assert ib.esta_conectado, "la sesión tiene que seguir viva para que valga"
        assert ib.obtener_posiciones() is None

    def test_sin_posiciones_devuelve_diccionario_vacio(self, ib: Any, ib_falso: Any) -> None:
        """LA DISCRIMINACIÓN. Un vacío de verdad sigue siendo un vacío.

        Si esto devolviera `None` se habría cambiado una ambigüedad por otra: el
        bot no podría entrar nunca, porque una cuenta sin posiciones es el estado
        normal al empezar.
        """
        ib_falso.posiciones = []

        posiciones = ib.obtener_posiciones()

        assert posiciones == {}
        assert posiciones is not None


class TestElGestorDeRiesgoRechazaLoDesconocido:
    """La guarda que de verdad protege el apilamiento y el tope."""

    def test_posiciones_desconocidas_no_dimensionan(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Sin saber qué hay abierto no se calcula ningún tamaño."""
        resultado = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=120.0,
            stop_loss=114.0,
            profit_target=144.0,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib=None,
            posiciones_manuales={},
        )

        assert not resultado.permitido
        assert resultado.cantidad == 0
        assert resultado.motivo_codigo == MotivoBloqueoRiesgo.SIN_DATOS_POSICIONES.value

    def test_un_vacio_de_verdad_si_dimensiona(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """LA DISCRIMINACIÓN, del lado del riesgo.

        Con `{}` —IB contestó "no hay ninguna"— el cálculo sigue adelante. Es la
        mitad de la propiedad que una prueba de solo-bloqueo no cubriría: si
        alguien hiciera que el gestor rechazara los dos casos, el bot no abriría
        su primera posición nunca y todas las demás pruebas seguirían verdes.
        """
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
        assert resultado.cantidad > 0

    def test_las_manuales_no_rescatan_a_las_desconocidas(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Tener el registro manual no suple no saber qué dice IB.

        El registro manual cubre lo que el usuario declaró en otro bróker, no lo
        que hay en esta cuenta. Usarlo como sustituto afirmaría que IB no tiene
        nada más, que es la afirmación que falta.
        """
        from src.trading.state_store import PosicionManual
        from src.timeutils import ahora_utc

        resultado = risk_manager.calcular_tamano_posicion(
            simbolo="NVDA",
            precio_entrada=120.0,
            stop_loss=114.0,
            profit_target=144.0,
            resumen_cuenta=resumen_cuenta,
            posiciones_ib=None,
            posiciones_manuales={
                "TTWO": PosicionManual(
                    simbolo="TTWO",
                    cantidad=10,
                    precio_entrada=150.0,
                    abierta_utc=ahora_utc().isoformat(),
                )
            },
        )

        assert not resultado.permitido
        assert resultado.motivo_codigo == MotivoBloqueoRiesgo.SIN_DATOS_POSICIONES.value

    def test_el_motivo_no_se_confunde_con_el_del_patrimonio(
        self, risk_manager: Any, resumen_cuenta: Any
    ) -> None:
        """Dos datos ausentes distintos, dos códigos distintos.

        Los dos bloquean, así que sin códigos separados el registro no diría cuál
        faltó y el diagnóstico tendría que salir de los logs.
        """
        sin_posiciones = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 114.0, 144.0, resumen_cuenta, None, {}
        )
        sin_patrimonio = risk_manager.calcular_tamano_posicion(
            "NVDA", 120.0, 114.0, 144.0, None, {}, {}
        )

        assert sin_posiciones.motivo_codigo != sin_patrimonio.motivo_codigo
        assert sin_posiciones.motivo_codigo == MotivoBloqueoRiesgo.SIN_DATOS_POSICIONES.value
        assert sin_patrimonio.motivo_codigo == MotivoBloqueoRiesgo.SIN_DATOS_CUENTA.value


class TestHayPosicionAbiertaFallaCerrado:
    """Lo desconocido se trata como ocupado, no como libre."""

    def test_sin_sesion_dice_que_si(self, position_manager: Any, ib_falso: Any) -> None:
        """"No lo sé" empuja hacia "ya hay algo ahí".

        Sus tres llamadores deciden con esto si nace una entrada nueva. Un
        `False` por ignorancia abriría una segunda posición en un símbolo que
        quizá ya la tiene.
        """
        ib_falso.conectado = False

        assert position_manager.hay_posicion_abierta("NVDA") is True

    def test_con_sesion_y_sin_posicion_dice_que_no(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """LA DISCRIMINACIÓN, del lado del apilamiento.

        Con datos y sin posición la respuesta vuelve a ser `False`. Si no, el bot
        no generaría una recomendación de entrada nunca.
        """
        ib_falso.posiciones = []

        assert position_manager.hay_posicion_abierta("NVDA") is False


class TestElMonitoreoSobreviveSinDatos:
    """Perder las posiciones de IB no puede apagar el monitoreo."""

    def test_sin_sesion_evaluar_todas_no_revienta(
        self, position_manager: Any, ib_falso: Any
    ) -> None:
        """EL RIESGO DE ESTE CAMBIO, fijado.

        `evaluar_todas` construye su lista de símbolos con
        `set(self.obtener_posiciones_ib())`. Al pasar esa función a `Optional`,
        un `None` sin tratar haría `set(None)` y tumbaría el ciclo de monitoreo
        completo con `TypeError` — cambiar un fallo silencioso por una caída.

        Esta prueba es la que avisa si alguien quita ese tratamiento.
        """
        ib_falso.conectado = False

        resultado = position_manager.evaluar_todas()

        assert isinstance(resultado, dict)


@pytest.mark.parametrize("metodo", ["obtener_posiciones_ib"])
def test_el_contrato_esta_anotado_como_opcional(metodo: str) -> None:
    """La firma tiene que decirlo, no solo el cuerpo.

    Sin la anotación, quien llame desde un editor no recibe aviso de que puede
    venir `None`, y el siguiente `in` o `set()` sobre el resultado reintroduce el
    fallo sin tocar ninguna de las pruebas de arriba.
    """
    import typing

    from src.trading.position_manager import PositionManager

    pistas = typing.get_type_hints(getattr(PositionManager, metodo))

    assert type(None) in typing.get_args(pistas["return"])
