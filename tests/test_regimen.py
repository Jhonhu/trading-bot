"""Tests del filtro de régimen de mercado y de su enganche en el simulador.

El filtro contesta una sola pregunta: ¿permite el mercado abrir hoy? Y existe
porque el 100% de las rachas catastróficas medidas son caídas amplias: la racha
máxima por símbolo es 15 y la de cartera 64, y esa diferencia es correlación.

Las series de estos tests son sintéticas y deterministas: cada media móvil
esperada se puede calcular a mano, que es lo que hace que un fallo señale al
código y no a los datos.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd
import pytest

from src.analysis.regimen import (
    cobertura_suficiente,
    fechas_de_barras,
    fechas_permitidas,
    regimen_por_fecha,
    resumir_regimen,
)
from src.backtest.replay import ParametrosReplay, repetir_senales


def _indice(cierres: List[float], desde: str = "2026-01-05") -> pd.DataFrame:
    """Construye velas de índice con los cierres dados y fechas hábiles.

    Args:
        cierres: Precio de cierre de cada sesión, en orden.
        desde: Primera fecha hábil.

    Returns:
        Marco con ``date`` y ``close``.
    """
    fechas = pd.bdate_range(desde, periods=len(cierres))
    return pd.DataFrame(
        {
            "date": [fecha.strftime("%Y-%m-%d") for fecha in fechas],
            "close": cierres,
        }
    )


def _barras(filas: List[Dict[str, Any]]) -> pd.DataFrame:
    """Construye un marco de velas a partir de filas explícitas."""
    for fila in filas:
        fila.setdefault("volume", 1_000_000.0)
    return pd.DataFrame(filas)


def _serie_plana(velas: int, precio: float = 100.0) -> pd.DataFrame:
    """Serie plana con fechas hábiles consecutivas, como en los tests de replay."""
    fechas = pd.bdate_range("2026-01-05", periods=velas)
    return _barras(
        [
            {
                "date": fecha.strftime("%Y-%m-%d"),
                "open": precio,
                "high": precio + 0.5,
                "low": precio - 0.5,
                "close": precio,
            }
            for fecha in fechas
        ]
    )


class AnalizadorFalso:
    """Analizador que devuelve una confluencia predefinida por índice de vela."""

    def __init__(self, por_indice: Dict[int, int]) -> None:
        """Inicializa el doble.

        Args:
            por_indice: Mapa ``{índice de la última vela: indicadores alcistas}``.
        """
        self.por_indice = por_indice

    def indicadores_alcistas(self, marco: pd.DataFrame) -> Optional[int]:
        """Devuelve la confluencia configurada para la última vela del marco."""
        return self.por_indice.get(len(marco) - 1)


# ===========================================================================
# La señal de régimen
# ===========================================================================
class TestRegimenPorFecha:
    """El cierre contra su media móvil, sin anticipo y sin inventar fechas."""

    def test_por_encima_de_la_media_es_alcista(self) -> None:
        """Serie creciente: la media va por detrás, así que el cierre la supera."""
        indice = _indice([10.0, 11.0, 12.0, 13.0, 14.0])

        regimen = regimen_por_fecha(indice, ventana=3)

        # Vela 2: cierre 12, media (10+11+12)/3 = 11 -> alcista.
        assert regimen[indice["date"].iloc[2]] is True
        assert regimen[indice["date"].iloc[4]] is True

    def test_por_debajo_de_la_media_no_es_alcista(self) -> None:
        """Serie decreciente: la media queda por encima del cierre."""
        indice = _indice([14.0, 13.0, 12.0, 11.0, 10.0])

        regimen = regimen_por_fecha(indice, ventana=3)

        assert regimen[indice["date"].iloc[2]] is False
        assert regimen[indice["date"].iloc[4]] is False

    def test_el_empate_no_cuenta_como_alcista(self) -> None:
        """Serie plana: cierre == media. La comparación es estricta a propósito.

        Un mercado exactamente en su media no es un mercado al alza, y la regla
        elegida fue "por encima". Aceptar el empate la convertiría en otra.
        """
        indice = _indice([100.0] * 6)

        regimen = regimen_por_fecha(indice, ventana=3)

        assert all(valor is False for valor in regimen.values())

    def test_las_sesiones_sin_media_no_aparecen(self) -> None:
        """Las primeras ``ventana - 1`` no tienen media: ausentes, no ``False``.

        Devolverlas como ``False`` las haría indistinguibles de un régimen
        bajista de verdad, y el tramo de calentamiento parecería filtrado.
        """
        indice = _indice([10.0, 11.0, 12.0, 13.0, 14.0])

        regimen = regimen_por_fecha(indice, ventana=3)

        assert len(regimen) == 3
        assert indice["date"].iloc[0] not in regimen
        assert indice["date"].iloc[1] not in regimen

    def test_la_media_usa_la_vela_del_dia_y_no_la_siguiente(self) -> None:
        """La media incluye el cierre del propio día: es lo que se sabe al cierre.

        Si usara la vela siguiente, el filtro miraría al futuro y el estudio
        mediría una regla que no se puede operar.
        """
        # Media de 2. En la vela 1: (10+20)/2 = 15, cierre 20 -> alcista.
        # Si la media tomara la vela siguiente seria (20+5)/2 = 12,5, tambien
        # alcista; por eso la vela 2 es la que distingue: cierre 5 contra
        # (20+5)/2 = 12,5 -> bajista, y con desplazamiento saldria otra cosa.
        indice = _indice([10.0, 20.0, 5.0])

        regimen = regimen_por_fecha(indice, ventana=2)

        assert regimen[indice["date"].iloc[1]] is True
        assert regimen[indice["date"].iloc[2]] is False

    def test_una_ventana_no_positiva_es_un_error(self) -> None:
        """Una media de cero sesiones no significa nada; callar lo ocultaría."""
        with pytest.raises(ValueError, match="positiva"):
            regimen_por_fecha(_indice([1.0, 2.0]), ventana=0)

    def test_falta_de_columna_es_un_error(self) -> None:
        """Sin ``close`` no hay régimen que calcular."""
        with pytest.raises(ValueError, match="close"):
            regimen_por_fecha(pd.DataFrame({"date": ["2026-01-05"]}), ventana=1)


class TestFechasPermitidas:
    """El conjunto que se le pasa al simulador."""

    def test_solo_contiene_las_alcistas(self) -> None:
        """Lo bajista y el calentamiento quedan los dos fuera, por vías distintas."""
        indice = _indice([10.0, 11.0, 12.0, 9.0])

        permitidas = fechas_permitidas(indice, ventana=3)

        assert permitidas == frozenset({indice["date"].iloc[2]})

    def test_es_inmutable(self) -> None:
        """Se le pasa a muchos símbolos: que nadie pueda modificarla de rebote."""
        permitidas = fechas_permitidas(_indice([10.0, 11.0, 12.0]), ventana=2)

        assert isinstance(permitidas, frozenset)


class TestCoberturaSuficiente:
    """La comprobación que distingue "filtrado" de "sin datos"."""

    def test_con_historico_de_sobra_pasa(self) -> None:
        """Hay más sesiones de índice que la ventana antes de la primera entrada."""
        indice = _indice([100.0] * 10, desde="2026-01-05")
        primera = indice["date"].iloc[-1]

        assert cobertura_suficiente(indice, ventana=5, primera_fecha_evaluada=primera)

    def test_sin_calentamiento_falla(self) -> None:
        """Es el caso que haría parecer que el filtro funciona cuando no actuó.

        Sin media no hay fechas permitidas, el tramo sale con cero operaciones,
        y ese cero es indistinguible de un filtro que cortó bien. Solo esta
        comprobación los separa.
        """
        indice = _indice([100.0] * 10, desde="2026-01-05")
        primera = indice["date"].iloc[2]

        assert not cobertura_suficiente(
            indice, ventana=200, primera_fecha_evaluada=primera
        )

    def test_el_limite_exacto_pasa(self) -> None:
        """Con exactamente ``ventana`` sesiones ya hay media definida."""
        indice = _indice([100.0] * 10)
        primera = indice["date"].iloc[4]  # la quinta sesion

        assert cobertura_suficiente(indice, ventana=5, primera_fecha_evaluada=primera)
        assert not cobertura_suficiente(
            indice, ventana=6, primera_fecha_evaluada=primera
        )


class TestResumenDeRegimen:
    """Cuánto bloquea el filtro, para juzgarlo antes de confiar en él."""

    def test_cuenta_alcistas_y_fraccion(self) -> None:
        """Un filtro que bloquea casi nada no pudo cambiar nada."""
        indice = _indice([10.0, 11.0, 12.0, 9.0])

        resumen = resumir_regimen(indice, ventana=3)

        assert resumen["sesiones_con_media"] == 2
        assert resumen["sesiones_alcistas"] == 1
        assert resumen["fraccion_alcista"] == pytest.approx(0.5)

    def test_sin_sesiones_con_media_no_inventa_una_fraccion(self) -> None:
        """Devolver 0,0 haría pasar "no se sabe" por "nunca alcista"."""
        resumen = resumir_regimen(_indice([10.0, 11.0]), ventana=5)

        assert resumen["sesiones_con_media"] == 0
        assert resumen["fraccion_alcista"] is None


class TestFechasDeBarras:
    """El formato del empalme entre calendarios."""

    def test_normaliza_a_iso(self) -> None:
        """SPY y cada símbolo se cruzan por fecha, así que el formato es el empalme."""
        marco = pd.DataFrame({"date": [pd.Timestamp("2026-03-09 00:00:00")]})

        assert fechas_de_barras(marco) == ["2026-03-09"]


# ===========================================================================
# El enganche en el simulador
# ===========================================================================
class TestEngancheEnReplay:
    """``fechas_permitidas`` como portón de apertura dentro de ``repetir_senales``."""

    def _params(self, **extra: Any) -> ParametrosReplay:
        """Parámetros que abren una operación con la serie de estos tests."""
        base: Dict[str, Any] = {
            "confluencia_minima": 3,
            "maximo_velas_en_posicion": 5,
            "periodo_atr": 3,
        }
        base.update(extra)
        return ParametrosReplay(**base)

    def test_sin_filtro_el_comportamiento_no_cambia(self) -> None:
        """``None`` permite todo: es lo que reproduce los estudios ya publicados.

        Si este test fallara, el filtro habría cambiado retroactivamente las
        cifras de referencia y ninguna comparación con ellas valdría.
        """
        barras = _serie_plana(12)
        barras.loc[6, "open"] = 110.0
        barras.loc[6, "high"] = 130.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=self._params(),
        )

        assert len(resultado.operaciones) == 1
        assert resultado.senales_omitidas_por_regimen == 0

    def test_un_conjunto_vacio_bloquea_todas_las_entradas(self) -> None:
        """Régimen bajista continuo: ninguna apertura, y queda contado."""
        barras = _serie_plana(12)
        barras.loc[6, "open"] = 110.0
        barras.loc[6, "high"] = 130.0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=self._params(fechas_permitidas=frozenset()),
        )

        assert resultado.operaciones == []
        assert resultado.senales_omitidas_por_regimen == 1

    def test_el_porton_mira_la_fecha_de_senal_no_la_de_entrada(self) -> None:
        """Permitir solo el día de ENTRADA no debe abrir nada.

        La señal nace en la vela 5 y la entrada ocurre en la 6. El bot decide con
        lo que sabe al cierre de la 5, así que el régimen de la 5 es el que
        gobierna. Si el portón usara la fecha de entrada, el filtro dispondría de
        un día de información que el bot no tiene y el estudio mediría una regla
        inoperable.
        """
        barras = _serie_plana(12)
        barras.loc[6, "open"] = 110.0
        barras.loc[6, "high"] = 130.0
        fecha_senal = barras["date"].iloc[5]
        fecha_entrada = barras["date"].iloc[6]

        solo_entrada = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=self._params(fechas_permitidas=frozenset({fecha_entrada})),
        )
        solo_senal = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=self._params(fechas_permitidas=frozenset({fecha_senal})),
        )

        assert solo_entrada.operaciones == []
        assert solo_entrada.senales_omitidas_por_regimen == 1
        assert len(solo_senal.operaciones) == 1
        assert solo_senal.senales_omitidas_por_regimen == 0

    def test_el_regimen_no_cierra_una_posicion_ya_abierta(self) -> None:
        """El filtro decide ENTRADAS. Una posición abierta sigue su stop y target.

        Cerrar al cambiar el régimen sería otra estrategia, con su propio coste
        de salida, y no es lo que se está validando.
        """
        barras = _serie_plana(12)
        barras.loc[6, "open"] = 110.0
        barras.loc[6, "high"] = 130.0
        fecha_senal = barras["date"].iloc[5]

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({5: 4}),
            params=self._params(fechas_permitidas=frozenset({fecha_senal})),
        )

        assert len(resultado.operaciones) == 1
        # La salida cae en una fecha que el regimen NO permite, y ocurre igual.
        assert resultado.operaciones[0].fecha_salida != fecha_senal

    def test_la_cadencia_se_cuenta_antes_que_el_regimen(self) -> None:
        """``senales_omitidas_por_regimen`` son entradas que el bot habría visto.

        Si el régimen se evaluara antes, su contador mezclaría señales que la
        cadencia ya descartaba y dejaría de medir lo que el filtro impide.
        """
        barras = _serie_plana(10)
        # La vela 5 de un bdate_range que arranca el lunes 05/01/2026 es lunes.
        indice_lunes = 5
        assert pd.Timestamp(barras["date"].iloc[indice_lunes]).weekday() == 0

        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=AnalizadorFalso({2: 4}),  # miercoles 07/01
            params=self._params(
                dias_de_evaluacion=frozenset({0}),
                fechas_permitidas=frozenset(),
            ),
        )

        assert resultado.senales_omitidas_por_cadencia == 1
        assert resultado.senales_omitidas_por_regimen == 0


# ===========================================================================
# El régimen en vivo: solo sesiones cerradas
# ===========================================================================
class TestRegimenEnVivo:
    """La forma decidida el 07/10/2026 para el libro sombra en producción."""

    def test_descarta_la_vela_de_hoy_a_medio_formar(self) -> None:
        """EL CASO QUE DECIDE LA FORMA.

        Mientras el mercado esta abierto, IB devuelve tambien la vela de hoy
        incompleta. Si entrara en la cuenta, el regimen podria voltearse entre
        pasadas del mismo dia: una senal de las 10:00 veria un regimen y otra
        de las 14:00 veria otro, y volver a correrlo daria algo distinto.
        """
        # Tres cierres al alza y un cuarto que se desploma: si la vela de hoy
        # contara, la media de 2 la incluiria y el veredicto cambiaria.
        indice = _indice([10.0, 20.0, 30.0, 1.0])
        hoy = indice["date"].iloc[3]

        from src.analysis.regimen import regimen_de_la_ultima_sesion_cerrada

        con_hoy = regimen_de_la_ultima_sesion_cerrada(indice, ventana=2)
        sin_hoy = regimen_de_la_ultima_sesion_cerrada(
            indice, ventana=2, fecha_mercado_actual=hoy
        )

        assert con_hoy is False
        assert sin_hoy is True

    def test_sin_datos_suficientes_devuelve_none_y_no_false(self) -> None:
        """``None`` es "no se sabe", y no autoriza a registrar nada.

        Devolver ``False`` haria pasar la ignorancia por un mercado bajista, y
        la variante dejaria de nacer senales creyendo que el filtro actuo.
        """
        from src.analysis.regimen import regimen_de_la_ultima_sesion_cerrada

        assert regimen_de_la_ultima_sesion_cerrada(_indice([1.0, 2.0]), 50) is None

    def test_sin_fecha_actual_usa_todas_las_velas(self) -> None:
        """Los estudios corren sobre histórico ya cerrado y no pasan fecha."""
        from src.analysis.regimen import regimen_de_la_ultima_sesion_cerrada

        indice = _indice([10.0, 11.0, 12.0])

        assert regimen_de_la_ultima_sesion_cerrada(indice, ventana=2) is True


class TestSesionesTranscurridas:
    """El enfriamiento se cuenta en sesiones, no en días de calendario."""

    def test_cuenta_sesiones_y_no_dias_naturales(self) -> None:
        """Dieciseis dias naturales son unas once sesiones: no es lo mismo.

        El calendario sale del propio indice, que ya se descarga para el
        regimen, asi que no hace falta una fuente de dias habiles aparte.
        """
        from src.analysis.regimen import sesiones_transcurridas

        # Diez sesiones habiles desde el lunes 05/01/2026 son 14 dias naturales.
        indice = _indice([100.0] * 10, desde="2026-01-05")
        primera = indice["date"].iloc[0]
        ultima = indice["date"].iloc[-1]

        naturales = (pd.Timestamp(ultima) - pd.Timestamp(primera)).days

        assert sesiones_transcurridas(indice, primera) == 9
        assert naturales == 11

    def test_no_cuenta_la_fecha_de_referencia(self) -> None:
        """El día del stop no es una sesión de enfriamiento: es el día del stop."""
        from src.analysis.regimen import sesiones_transcurridas

        indice = _indice([100.0] * 5)

        assert sesiones_transcurridas(indice, indice["date"].iloc[-1]) == 0

    def test_descarta_la_sesion_en_curso(self) -> None:
        """Hoy todavía no es una sesión cerrada, así que no cuenta."""
        from src.analysis.regimen import sesiones_transcurridas

        indice = _indice([100.0] * 5)
        primera, hoy = indice["date"].iloc[0], indice["date"].iloc[-1]

        assert sesiones_transcurridas(indice, primera) == 4
        assert sesiones_transcurridas(indice, primera, fecha_mercado_actual=hoy) == 3
