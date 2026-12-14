"""Tests de las rachas perdedoras y de su atribución a una crisis.

Estas pruebas existen por un defecto concreto: ``walkforward_regimen.py``
atribuía a febrero de 2018 una racha que solo rozaba la ventana, y daba 63
donde la medición de referencia era 45. No había ninguna prueba que pudiera
detectarlo porque la lógica vivía en un script.

El caso que lo delató está abajo con su nombre:
``test_una_racha_que_solo_roza_la_ventana_no_es_de_esa_crisis``.
"""

from __future__ import annotations

from typing import List

from src.backtest.rachas import (
    longitudes,
    racha_que_empieza_en,
    rachas_con_fechas,
)
from src.backtest.replay import MotivoSalida, Operacion


def _operacion(fecha_salida: str, pnl: float) -> Operacion:
    """Construye una operación cerrada con el resultado y la fecha que importan.

    Args:
        fecha_salida: Fecha en que se materializó el resultado.
        pnl: Resultado. Positivo es ganadora.

    Returns:
        La operación.
    """
    return Operacion(
        simbolo="TEST",
        fecha_entrada="2018-01-01",
        precio_entrada=100.0,
        stop=98.0,
        target=108.0,
        fecha_salida=fecha_salida,
        precio_salida=99.0,
        motivo_salida=MotivoSalida.STOP,
        acciones=10,
        confluencia=3,
        comisiones=1.0,
        pnl=pnl,
    )


def _secuencia(especificacion: str, desde_anio: int = 2018) -> List[Operacion]:
    """Construye una cartera a partir de una cadena de G y P.

    Args:
        especificacion: ``"PPGP"`` son perdedora, perdedora, ganadora, perdedora.
        desde_anio: Año de la primera operación. Cada una cae un mes después.

    Returns:
        Las operaciones en orden cronológico de salida.
    """
    operaciones: List[Operacion] = []
    for posicion, letra in enumerate(especificacion):
        anio = desde_anio + posicion // 12
        mes = posicion % 12 + 1
        operaciones.append(
            _operacion(f"{anio}-{mes:02d}-15", -100.0 if letra == "P" else 100.0)
        )
    return operaciones


class TestRachasConFechas:
    """El troceado de la secuencia en rachas."""

    def test_una_ganadora_corta_la_racha(self) -> None:
        """Es la definición: una racha termina cuando algo gana."""
        rachas = rachas_con_fechas(_secuencia("PPGPPP"))

        assert [longitud for longitud, _, _, _ in rachas] == [2, 3]

    def test_las_fechas_son_del_primer_y_ultimo_perdedor(self) -> None:
        """La ganadora que la cortó no pertenece a la racha."""
        rachas = rachas_con_fechas(_secuencia("GPPG"))

        longitud, inicio, fin, _ = rachas[0]
        assert longitud == 2
        assert inicio == "2018-02-15"
        assert fin == "2018-03-15"

    def test_una_racha_abierta_al_final_se_cuenta(self) -> None:
        """Descartarla haría desaparecer la racha en curso, que es la que duele."""
        rachas = rachas_con_fechas(_secuencia("GPPP"))

        assert [longitud for longitud, _, _, _ in rachas] == [3]

    def test_acumula_la_perdida_de_la_racha(self) -> None:
        """La longitud sin los dólares no dice si fue soportable."""
        rachas = rachas_con_fechas(_secuencia("PPP"))

        assert rachas[0][3] == -300.0

    def test_sin_operaciones_no_hay_rachas(self) -> None:
        """Devolver una racha de cero haría pasar "no operé" por "perdí"."""
        assert rachas_con_fechas([]) == []

    def test_una_operacion_con_pnl_cero_cuenta_como_perdedora(self) -> None:
        """Es la definición de ``Operacion.ganadora``: exige pnl positivo.

        Importa porque una operación que sale plana consume riesgo y no corta la
        racha; tratarla como ganadora partiría rachas que nadie vivió partidas.
        """
        rachas = rachas_con_fechas([_operacion("2018-01-15", 0.0)])

        assert [longitud for longitud, _, _, _ in rachas] == [1]


class TestLongitudes:
    """El atajo para percentiles."""

    def test_devuelve_solo_las_longitudes_en_orden(self) -> None:
        """Los percentiles del sobre de dolor se calculan sobre esto."""
        assert longitudes(_secuencia("PGPPGPPP")) == [1, 2, 3]


class TestAtribucionACrisis:
    """Qué racha pertenece a qué crisis. Aquí estaba el defecto."""

    def test_toma_la_que_empieza_dentro_de_la_ventana(self) -> None:
        """El criterio es la fecha de inicio."""
        rachas = rachas_con_fechas(_secuencia("PPGPPPPG"))

        # La primera racha empieza en 2018-01-15, la segunda en 2018-04-15.
        longitud, _ = racha_que_empieza_en(rachas, "2018-04-01", "2018-07-31")
        assert longitud == 4

    def test_una_racha_que_solo_roza_la_ventana_no_es_de_esa_crisis(self) -> None:
        """EL DEFECTO. Con solape, esta racha larga se atribuia a feb-2018.

        La racha empieza en enero de 2017 y termina en junio de 2018: toca la
        ventana de febrero de 2018 pero no es de esa crisis, porque ya venia
        cayendo un año antes. Atribuirsela inflo la columna de 45 a 63 y la
        tabla no mostro nada raro.
        """
        larga = _secuencia("P" * 18, desde_anio=2017)  # 2017-01 .. 2018-06
        rachas = rachas_con_fechas(larga)

        longitud, _ = racha_que_empieza_en(rachas, "2018-01-01", "2018-04-30")

        assert longitud == 0, "una racha que empezo en 2017 no es de feb-2018"

    def test_una_racha_que_cruza_el_ano_si_cuenta_si_empezo_dentro(self) -> None:
        """Contencion completa habria descartado justo el caso que importa.

        La racha de 2022 duro 169 dias y cruzo el año. Exigir que cayera entera
        dentro de la ventana la dejaria fuera.
        """
        larga = _secuencia("GP" + "P" * 11, desde_anio=2022)
        rachas = rachas_con_fechas(larga)

        longitud, _ = racha_que_empieza_en(rachas, "2022-01-01", "2022-12-31")

        assert longitud == 12

    def test_sin_rachas_en_la_ventana_devuelve_cero(self) -> None:
        """Cero significa "ninguna empezo aqui", no "no hubo perdidas"."""
        rachas = rachas_con_fechas(_secuencia("PPG"))

        assert racha_que_empieza_en(rachas, "2020-01-01", "2020-12-31") == (0, 0.0)

    def test_devuelve_la_mas_larga_cuando_varias_empiezan_dentro(self) -> None:
        """La barra de aceptacion se mide contra la peor, no contra la primera."""
        rachas = rachas_con_fechas(_secuencia("PGPPGPPPG"))

        longitud, pnl = racha_que_empieza_en(rachas, "2018-01-01", "2018-12-31")

        assert longitud == 3
        assert pnl == -300.0

    def test_los_limites_de_la_ventana_son_inclusivos(self) -> None:
        """Una crisis que empieza el primer dia de la ventana es de la ventana."""
        rachas = rachas_con_fechas(_secuencia("PP"))

        assert racha_que_empieza_en(rachas, "2018-01-15", "2018-01-15")[0] == 2
        assert racha_que_empieza_en(rachas, "2018-01-16", "2018-12-31")[0] == 0

    def test_un_dia_antes_de_la_ventana_queda_fuera(self) -> None:
        """POR QUE LAS VENTANAS DE CRISIS LLEVAN MARGEN.

        El criterio es "empieza dentro", asi que un solo dia de calendario
        decide. Medido el 07/10/2026: con la ventana del COVID empezando el
        2020-02-01, varias configuraciones informaban rachas de 3 a 5
        operaciones cuando la suya de verdad era de 28 a 30 -arrancaba el
        2020-01-31, un dia antes-. Casi se cito un "el COVID baja de 39 a 3"
        que era falso.

        El remedio no es cambiar el criterio, que ya se eligio por buenas
        razones, sino dar margen al borde de entrada de cada ventana.
        """
        larga = _secuencia("P" * 10, desde_anio=2020)  # arranca 2020-01-15
        rachas = rachas_con_fechas(larga)

        justo_fuera = racha_que_empieza_en(rachas, "2020-01-16", "2020-06-30")
        con_margen = racha_que_empieza_en(rachas, "2020-01-01", "2020-06-30")

        assert justo_fuera[0] == 0, "un dia de margen cambia el numero informado"
        assert con_margen[0] == 10
