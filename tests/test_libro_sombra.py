"""Tests del libro sombra.

El libro existe para producir la primera medición honesta del sistema hacia
adelante, así que un sesgo aquí no sería un bug cualquiera: sería una medición
que dice lo que queremos oír. Las pruebas se concentran en los tres sitios donde
podría mentir a favor.

1. **El llenado.** Suponer que toda señal se llena infla el resultado justo
   donde la realidad decepciona: medido, el 36,4% de las recomendaciones del
   lunes no se llenarían porque la referencia es el cierre del viernes.
2. **Las reglas de salida.** Tienen que ser EXACTAMENTE las del walk-forward, o
   sus números dejan de ser comparables con el +4.490.705 del estudio y la
   medición pierde su referencia.
3. **Las operaciones sin resolver.** Una que las velas no cierran se queda
   abierta. Contarla como cero sesgaría el total hacia la nada.

Las velas son sintéticas y deterministas a propósito: cada resultado esperado se
puede calcular a mano.
"""

from __future__ import annotations

from typing import List, Optional

import pandas as pd
import pytest

from src.backtest.libro_sombra import (
    EstadoSombra,
    MotivoCierreSombra,
    OperacionSombra,
    avanzar,
    precio_limite_de_entrada,
    resolver_llenado,
    resumir,
)

MAXIMO_VELAS = 60


def velas(filas: List[tuple], primera: str = "2026-10-01") -> pd.DataFrame:
    """Construye un marco de velas desde tuplas ``(open, high, low, close)``.

    Args:
        filas: Una tupla por sesión.
        primera: Fecha de la primera vela.

    Returns:
        DataFrame con las columnas que espera el libro.
    """
    fechas = pd.bdate_range(primera, periods=len(filas))
    return pd.DataFrame(
        {
            "date": fechas,
            "open": [f[0] for f in filas],
            "high": [f[1] for f in filas],
            "low": [f[2] for f in filas],
            "close": [f[3] for f in filas],
            "volume": [1_000_000.0] * len(filas),
        }
    )


def senal(**cambios) -> OperacionSombra:
    """Construye una señal pendiente con niveles redondos.

    Entrada de referencia 100, límite 100,60 (0,6% de margen), stop 92 y target
    124: un riesgo de 8 y un beneficio de 24 sobre el precio de referencia.
    """
    base = dict(
        simbolo="NVDA",
        fecha_senal="2026-10-01",
        senal_utc="2026-10-01T13:35:00+00:00",
        confluencia=4,
        precio_referencia=100.0,
        precio_limite=100.6,
        stop=92.0,
        target=124.0,
        cantidad=100,
    )
    base.update(cambios)
    return OperacionSombra(**base)


class TestElLimiteDeEntrada:
    """El libro mide la entrada que el bot habría INTENTADO, no una ideal."""

    def test_el_limite_lleva_el_margen_del_dato_diferido(self) -> None:
        """El bot no compra a mercado: pone un límite por encima del precio visto."""
        assert precio_limite_de_entrada(100.0, 0.006) == pytest.approx(100.6)

    def test_una_sesion_que_abre_bajo_el_limite_llena_en_la_apertura(self) -> None:
        """Un límite de compra se ejecuta al límite O MEJOR.

        Regalar la mejora sería tan sesgado como ignorar los huecos malos.
        """
        se_lleno, precio = resolver_llenado(
            velas([(99.0, 101.0, 98.0, 100.0)]).iloc[0], 100.6
        )
        assert se_lleno
        assert precio == pytest.approx(99.0)

    def test_una_sesion_que_solo_toca_el_limite_llena_en_el_limite(self) -> None:
        se_lleno, precio = resolver_llenado(
            velas([(102.0, 103.0, 100.0, 101.5)]).iloc[0], 100.6
        )
        assert se_lleno
        assert precio == pytest.approx(100.6)

    def test_una_sesion_que_nunca_baja_al_limite_no_llena(self) -> None:
        """El 36,4% de las recomendaciones del lunes acaban así. Es un dato."""
        se_lleno, precio = resolver_llenado(
            velas([(102.0, 105.0, 101.0, 104.0)]).iloc[0], 100.6
        )
        assert not se_lleno
        assert precio is None


class TestElCicloDeVida:
    """De señal a resolución, con las velas disponibles."""

    def test_sin_sesion_posterior_la_senal_sigue_pendiente(self) -> None:
        """La señal nace durante la sesión; su llenado se decide al día siguiente."""
        operacion = senal()
        cambio = avanzar(operacion, velas([(100.0, 101.0, 99.0, 100.5)]), MAXIMO_VELAS)

        assert not cambio
        assert operacion.estado == EstadoSombra.PENDIENTE.value

    def test_un_limite_no_alcanzado_cierra_la_senal_como_no_llenada(self) -> None:
        """TIF=DAY: la orden expira con la sesión y no se reintenta.

        No reintentar no es pereza: el bot real tampoco lo hace.
        """
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),  # día de la señal
                (102.0, 106.0, 101.5, 105.0),  # nunca baja a 100,60
                (106.0, 108.0, 100.0, 107.0),  # aquí SÍ bajaría, pero ya expiró
            ]
        )
        operacion = senal()
        assert avanzar(operacion, marco, MAXIMO_VELAS)

        assert operacion.estado == EstadoSombra.NO_LLENADA.value
        assert operacion.pnl_bruto is None

    def test_una_operacion_que_toca_el_target_se_cierra_con_ganancia(self) -> None:
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (102.0, 102.5, 100.0, 101.0),  # abre sobre el límite y baja a tocarlo
                (101.0, 110.0, 100.5, 109.0),
                (109.0, 125.0, 108.0, 124.5),  # toca el target de 124
            ]
        )
        operacion = senal()
        avanzar(operacion, marco, MAXIMO_VELAS)

        assert operacion.estado == EstadoSombra.CERRADA.value
        assert operacion.motivo_cierre == MotivoCierreSombra.TARGET.value
        assert operacion.precio_cierre == pytest.approx(124.0)
        assert operacion.pnl_bruto == pytest.approx((124.0 - 100.6) * 100)
        assert operacion.velas_sostenida == 2

    def test_una_operacion_que_toca_el_stop_se_cierra_con_perdida(self) -> None:
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (102.0, 102.5, 100.0, 101.0),
                (100.0, 100.5, 91.0, 92.5),  # toca el stop de 92
            ]
        )
        operacion = senal()
        avanzar(operacion, marco, MAXIMO_VELAS)

        assert operacion.motivo_cierre == MotivoCierreSombra.STOP.value
        assert operacion.precio_cierre == pytest.approx(92.0)
        assert operacion.pnl_bruto < 0

    def test_una_operacion_sin_resolver_se_queda_abierta(self) -> None:
        """Contarla como cero sesgaría el total hacia la nada."""
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (102.0, 102.5, 100.0, 101.0),
                (101.0, 102.0, 100.0, 101.5),  # ni stop ni target
            ]
        )
        operacion = senal()
        avanzar(operacion, marco, MAXIMO_VELAS)

        assert operacion.estado == EstadoSombra.ABIERTA.value
        assert operacion.pnl_bruto is None
        assert operacion.precio_llenado == pytest.approx(100.6)

    def test_avanzar_dos_veces_continua_donde_quedo(self) -> None:
        """El libro corre a diario: tiene que retomar el estado guardado."""
        operacion = senal()

        parciales = velas([(100.0, 101.0, 99.0, 100.5), (102.0, 102.5, 100.0, 101.0)])
        avanzar(operacion, parciales, MAXIMO_VELAS)
        assert operacion.estado == EstadoSombra.ABIERTA.value

        completas = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (102.0, 102.5, 100.0, 101.0),
                (101.0, 125.0, 100.5, 124.5),
            ]
        )
        assert avanzar(operacion, completas, MAXIMO_VELAS)
        assert operacion.estado == EstadoSombra.CERRADA.value

    def test_una_operacion_cerrada_ya_no_se_toca(self) -> None:
        operacion = senal(
            estado=EstadoSombra.CERRADA.value,
            fecha_llenado="2026-10-02",
            precio_llenado=100.6,
            fecha_cierre="2026-10-05",
            precio_cierre=124.0,
            motivo_cierre=MotivoCierreSombra.TARGET.value,
        )
        marco = velas([(100.0, 101.0, 90.0, 95.0)] * 5)

        assert not avanzar(operacion, marco, MAXIMO_VELAS)
        assert operacion.precio_cierre == pytest.approx(124.0)


class TestLaVelaDeHoyEstaIncompleta:
    """``reqHistoricalData`` devuelve la vela del día en curso sin terminar.

    El veredicto de llenado es PERMANENTE, así que decidirlo sobre un minuto de
    sesión marcaría ``no_llenada`` operaciones que llenarían tres horas después.
    Con tres señales vivas el 02/10/2026, esto habría corrompido las tres.
    """

    def test_el_llenado_no_se_decide_sobre_la_vela_de_hoy(self) -> None:
        """La sesión de hoy abrió alta pero aún podría bajar al límite."""
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),  # día de la señal (01/10)
                (105.0, 105.5, 104.0, 105.0),  # HOY, recién abierta y alta
            ]
        )
        hoy = str(marco["date"].iloc[-1].date())
        operacion = senal()

        cambio = avanzar(operacion, marco, MAXIMO_VELAS, fecha_mercado_actual=hoy)

        assert not cambio
        assert operacion.estado == EstadoSombra.PENDIENTE.value, (
            "Se declaró no_llenada sobre una vela incompleta. El veredicto es "
            "permanente y la sesión todavía podía bajar al límite."
        )

    def test_con_la_sesion_cerrada_si_se_decide(self) -> None:
        """La misma vela, un día después: ya es historia y se puede juzgar."""
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (105.0, 105.5, 104.0, 105.0),  # cerró sin bajar al límite
                (104.0, 106.0, 103.0, 105.0),  # HOY
            ]
        )
        hoy = str(marco["date"].iloc[-1].date())
        operacion = senal()

        assert avanzar(operacion, marco, MAXIMO_VELAS, fecha_mercado_actual=hoy)
        assert operacion.estado == EstadoSombra.NO_LLENADA.value

    def test_el_stop_si_se_resuelve_con_la_vela_de_hoy(self) -> None:
        """Asimetría deliberada: un nivel tocado ya está tocado.

        Uno que todavía no se toca lo recoge la pasada siguiente. Lo que no se
        puede deshacer es declarar que una orden no llenó.
        """
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (102.0, 102.5, 100.0, 101.0),  # llena en el límite
                (100.0, 100.5, 91.0, 92.5),  # HOY: ya tocó el stop de 92
            ]
        )
        hoy = str(marco["date"].iloc[-1].date())
        operacion = senal()

        avanzar(operacion, marco, MAXIMO_VELAS, fecha_mercado_actual=hoy)

        assert operacion.motivo_cierre == MotivoCierreSombra.STOP.value

    def test_sin_fecha_de_hoy_se_comporta_como_antes(self) -> None:
        """La firma sigue siendo compatible: el guardia es opcional."""
        marco = velas(
            [(100.0, 101.0, 99.0, 100.5), (105.0, 105.5, 104.0, 105.0)]
        )
        operacion = senal()

        assert avanzar(operacion, marco, MAXIMO_VELAS)
        assert operacion.estado == EstadoSombra.NO_LLENADA.value


class TestLasMismasReglasQueElEstudio:
    """Si estas reglas se separan, los números dejan de ser comparables."""

    def test_un_hueco_bajo_el_stop_ejecuta_en_la_apertura(self) -> None:
        """Asumir el nivel exacto subestimaría las pérdidas que más duelen.

        Un stop de IB se convierte en orden a mercado al tocarse; no garantiza
        precio. La peor operación del estudio perdió $94.312 con un presupuesto
        de riesgo de $20.000 justamente por esto.
        """
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (102.0, 102.5, 100.0, 101.0),
                (85.0, 86.0, 84.0, 85.5),  # abre MUY por debajo del stop de 92
            ]
        )
        operacion = senal()
        avanzar(operacion, marco, MAXIMO_VELAS)

        assert operacion.precio_cierre == pytest.approx(85.0)
        assert operacion.precio_cierre < operacion.stop

    def test_un_hueco_sobre_el_target_ejecuta_mejor(self) -> None:
        """Simetría obligatoria: cobrar los huecos malos y regalar los buenos
        sería un sesgo, no prudencia."""
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (102.0, 102.5, 100.0, 101.0),
                (130.0, 132.0, 129.0, 131.0),  # abre sobre el target de 124
            ]
        )
        operacion = senal()
        avanzar(operacion, marco, MAXIMO_VELAS)

        assert operacion.precio_cierre == pytest.approx(130.0)

    def test_una_vela_que_toca_los_dos_niveles_se_resuelve_como_stop(self) -> None:
        """Sin datos intradía no se sabe el orden, y suponer el target inflaría
        justo las velas más volátiles."""
        marco = velas(
            [
                (100.0, 101.0, 99.0, 100.5),
                (102.0, 102.5, 100.0, 101.0),
                (105.0, 130.0, 90.0, 120.0),  # toca stop 92 Y target 124
            ]
        )
        operacion = senal()
        avanzar(operacion, marco, MAXIMO_VELAS)

        assert operacion.motivo_cierre == MotivoCierreSombra.STOP.value

    def test_agotado_el_plazo_se_cierra_al_cierre_de_la_ultima_vela(self) -> None:
        marco = velas(
            [(100.0, 101.0, 99.0, 100.5), (102.0, 102.5, 100.0, 101.0)]
            + [(101.0, 102.0, 100.0, 101.5)] * 10
        )
        operacion = senal()
        avanzar(operacion, marco, maximo_velas=5)

        assert operacion.motivo_cierre == MotivoCierreSombra.PLAZO.value


class TestResumen:
    """Las cifras agregadas, y las que se niegan a inventarse."""

    def test_cuenta_cada_estado(self) -> None:
        operaciones = [
            senal(simbolo="A"),
            senal(simbolo="B", estado=EstadoSombra.ABIERTA.value, precio_llenado=100.6),
            senal(simbolo="C", estado=EstadoSombra.NO_LLENADA.value),
            senal(
                simbolo="D",
                estado=EstadoSombra.CERRADA.value,
                precio_llenado=100.6,
                precio_cierre=124.0,
                motivo_cierre=MotivoCierreSombra.TARGET.value,
            ),
            senal(
                simbolo="E",
                estado=EstadoSombra.CERRADA.value,
                precio_llenado=100.6,
                precio_cierre=92.0,
                motivo_cierre=MotivoCierreSombra.STOP.value,
            ),
        ]
        resumen = resumir(operaciones)

        assert resumen.total == 5
        assert (resumen.pendientes, resumen.abiertas, resumen.no_llenadas) == (1, 1, 1)
        assert resumen.cerradas == 2
        assert (resumen.por_target, resumen.por_stop) == (1, 1)
        assert resumen.pnl_bruto == pytest.approx((124.0 - 100.6) * 100 + (92.0 - 100.6) * 100)

    def test_sin_senales_decididas_no_hay_tasa_de_llenado(self) -> None:
        """Dividir entre cero inventaría una cifra."""
        assert resumir([senal()]).tasa_de_llenado is None

    def test_el_plazo_no_cuenta_como_acierto_ni_como_fallo(self) -> None:
        """Puede cerrar con ganancia o con pérdida; meterlo en cualquiera de los
        dos cubos distorsionaría la tasa."""
        operaciones = [
            senal(
                estado=EstadoSombra.CERRADA.value,
                precio_llenado=100.6,
                precio_cierre=110.0,
                motivo_cierre=MotivoCierreSombra.PLAZO.value,
            ),
            senal(
                estado=EstadoSombra.CERRADA.value,
                precio_llenado=100.6,
                precio_cierre=124.0,
                motivo_cierre=MotivoCierreSombra.TARGET.value,
            ),
        ]
        resumen = resumir(operaciones)

        assert resumen.por_plazo == 1
        assert resumen.tasa_de_acierto == pytest.approx(1.0)

    def test_la_tasa_de_llenado_refleja_las_que_no_llenaron(self) -> None:
        operaciones = [
            senal(estado=EstadoSombra.ABIERTA.value, precio_llenado=100.6),
            senal(estado=EstadoSombra.NO_LLENADA.value),
            senal(estado=EstadoSombra.NO_LLENADA.value),
            senal(),  # pendiente: no cuenta en el denominador
        ]
        assert resumir(operaciones).tasa_de_llenado == pytest.approx(1 / 3)


class TestSerializacion:
    """El libro vive en disco y tiene que sobrevivir a un reinicio."""

    def test_ida_y_vuelta_conserva_el_estado(self) -> None:
        original = senal(
            estado=EstadoSombra.CERRADA.value,
            fecha_llenado="2026-10-02",
            precio_llenado=100.6,
            fecha_cierre="2026-10-09",
            precio_cierre=124.0,
            motivo_cierre=MotivoCierreSombra.TARGET.value,
            velas_sostenida=5,
        )

        recuperada = OperacionSombra.desde_detalle(original.como_detalle())

        assert recuperada == original

    def test_el_detalle_incluye_el_pnl_sin_romper_la_vuelta(self) -> None:
        """`pnl_bruto` es derivado, no un campo: no debe reventar al releerlo."""
        detalle = senal(
            estado=EstadoSombra.CERRADA.value,
            precio_llenado=100.6,
            precio_cierre=124.0,
            motivo_cierre=MotivoCierreSombra.TARGET.value,
        ).como_detalle()

        assert detalle["pnl_bruto"] == pytest.approx(2340.0)
        assert OperacionSombra.desde_detalle(detalle).pnl_bruto == pytest.approx(2340.0)
