# -*- coding: utf-8 -*-
"""Pruebas de la ventana por fecha del reporte del libro sombra.

La ventana nació el 12/10/2026, cuando los dos libros sombra resultaron NO ser
comparables entre sí: el antiapilamiento mira las vivas del propio libro, así que
el libro de la variante, recién nacido, registró XOM, MSFT y DIS —símbolos que la
base ya sostenía desde el 02/10 y por eso saltó—. Un filtro solo puede quitar
señales, nunca añadirlas, así que ver a la variante con MÁS operaciones que la
base era la pista de que se estaban enfrentando dos poblaciones distintas.

Lo que se prueba aquí es el borde, porque es donde un error no se vería: un ``>``
en vez de un ``>=`` correría la ventana un día y descartaría justo la cohorte que
se quiere medir, sin que ninguna cifra pareciera rara.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Dict, List

import pytest

RUTA_SCRIPT = (
    Path(__file__).resolve().parent.parent / "scripts" / "reportar_libro_sombra.py"
)


def _cargar_modulo() -> Any:
    """Importa el script por ruta.

    ``scripts/`` no es un paquete y no está en ``sys.path``, así que la única
    forma de probar su contenido es cargarlo por ruta. Vale la pena: esta función
    decide qué operaciones cuentan.

    Returns:
        El módulo del script, ya ejecutado.
    """
    especificacion = importlib.util.spec_from_file_location(
        "reportar_libro_sombra", RUTA_SCRIPT
    )
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)
    return modulo


@pytest.fixture(scope="module")
def reporte() -> Any:
    """El módulo del script.

    Returns:
        El módulo cargado una sola vez para todas las pruebas.
    """
    return _cargar_modulo()


def _operacion(simbolo: str, fecha: Any) -> Dict[str, Any]:
    """Construye una operación cruda mínima.

    Args:
        simbolo: Símbolo.
        fecha: Fecha de señal, o ``None`` para omitir la clave.

    Returns:
        El diccionario tal como lo guarda el libro.
    """
    operacion: Dict[str, Any] = {"simbolo": simbolo, "estado": "pendiente_llenado"}
    if fecha is not None:
        operacion["fecha_senal"] = fecha
    return operacion


class TestLaVentanaPorFechaDeSenal:
    """``desde_fecha`` acota los libros a una misma cohorte."""

    def test_sin_fecha_no_filtra_nada(self, reporte: Any) -> None:
        """Sin ventana el reporte sigue viendo todo el archivo."""
        operaciones = [_operacion("AMD", "2026-10-02"), _operacion("KO", "2026-10-09")]

        assert len(reporte.desde_fecha(operaciones, None)) == 2

    def test_el_borde_es_inclusivo(self, reporte: Any) -> None:
        """EL BORDE. La operación nacida EN la fecha de inicio entra.

        Es la cohorte que se quiere medir: la variante nació el 09/10 y sus
        primeras cuatro señales son de ese mismo día. Un ``>`` las tiraría todas
        y el reporte saldría vacío sin que nada avisara.
        """
        operaciones = [
            _operacion("XOM", "2026-10-08"),
            _operacion("KO", "2026-10-09"),
            _operacion("UNH", "2026-10-12"),
        ]

        acotadas = reporte.desde_fecha(operaciones, "2026-10-09")

        assert [o["simbolo"] for o in acotadas] == ["KO", "UNH"]

    def test_el_dia_anterior_queda_fuera(self, reporte: Any) -> None:
        """La víspera no entra, aunque sea por un día."""
        operaciones = [_operacion("DIS", "2026-10-08")]

        assert reporte.desde_fecha(operaciones, "2026-10-09") == []

    def test_una_operacion_sin_fecha_queda_fuera(self, reporte: Any) -> None:
        """Lo que no se puede situar en el tiempo no entra en una ventana.

        Un registro sin ``fecha_senal`` está malformado. Colarlo dentro mezclaría
        algo de fecha desconocida con la cohorte, que es justo lo que la ventana
        existe para evitar.
        """
        operaciones = [_operacion("???", None), _operacion("KO", "2026-10-09")]

        acotadas = reporte.desde_fecha(operaciones, "2026-10-09")

        assert [o["simbolo"] for o in acotadas] == ["KO"]
        # Sin ventana sí se ve, porque entonces no hay nada que respetar.
        assert len(reporte.desde_fecha(operaciones, None)) == 2

    def test_no_muta_la_lista_recibida(self, reporte: Any) -> None:
        """El reporte no puede alterar lo que le dieron a leer."""
        operaciones: List[Dict[str, Any]] = [_operacion("KO", "2026-10-09")]

        reporte.desde_fecha(operaciones, "2026-10-09")
        reporte.desde_fecha(operaciones, None)

        assert len(operaciones) == 1

    def test_la_ventana_vuelve_comparables_los_dos_libros(self, reporte: Any) -> None:
        """EL CASO REAL del 12/10/2026, con las fechas que lo provocaron.

        La base llevaba ocho señales desde el 02/10; la variante nació el 09/10.
        Crudas, la variante registró TRES símbolos que la base saltó por tenerlos
        vivos. Acotadas al 09/10, las dos cohortes son del mismo día y el conteo
        vuelve a significar algo: un filtro solo puede quitar.
        """
        base = [
            _operacion("AMD", "2026-10-02"),
            _operacion("XOM", "2026-10-02"),
            _operacion("MSFT", "2026-10-07"),
            _operacion("DIS", "2026-10-08"),
            _operacion("KO", "2026-10-09"),
        ]
        variante = [
            _operacion("XOM", "2026-10-09"),
            _operacion("DIS", "2026-10-09"),
            _operacion("MSFT", "2026-10-09"),
            _operacion("KO", "2026-10-09"),
        ]

        # Crudas, la variante parece registrar MÁS que la base. Imposible.
        assert len(variante) < len(base)
        assert len([o for o in variante if o["fecha_senal"] == "2026-10-09"]) > len(
            [o for o in base if o["fecha_senal"] == "2026-10-09"]
        )

        base_acotada = reporte.desde_fecha(base, "2026-10-09")
        variante_acotada = reporte.desde_fecha(variante, "2026-10-09")

        # Acotadas, las dos cohortes son del 09/10 en adelante y ya se pueden
        # enfrentar. Que la variante tenga más SIGUE siendo el arranque en frío:
        # la ventana lo deja a la vista en vez de esconderlo en el total.
        assert all(o["fecha_senal"] >= "2026-10-09" for o in base_acotada)
        assert all(o["fecha_senal"] >= "2026-10-09" for o in variante_acotada)


class TestElRepartoDeLlenados:
    """Cada cuanto el llenado cae EN el limite, que es el peor caso.

    `resolver_llenado` devuelve el precio limite exacto SOLO cuando la sesion
    abrio por encima y bajo a tocarlo. Si abre por debajo, llena en la apertura,
    que es mejor. Asi que *llenado = limite* es el peor llenado posible, y
    contarlo mide la FRECUENCIA con la que el techo de riesgo hace falta.

    Medido el 15/10/2026: 3 de 5. La documentacion tenia la MAGNITUD del recorte
    (7% a 40% segun el stop) pero no su frecuencia, y sin frecuencia no se sabe
    si el defecto viejo mordia a veces o casi siempre.
    """

    @staticmethod
    def _llenada(limite: float, llenado: float) -> Dict[str, Any]:
        """Una operación llenada, con los dos precios que deciden.

        Lleva `stop` y `cantidad` porque `reportar()` los usa para el riesgo
        asumido: la primera versión de este ayudante solo traía los dos precios
        y la prueba de punta a punta caía con `KeyError: 'stop'`.
        """
        return {
            "simbolo": "NVDA",
            "fecha_senal": "2026-10-13",
            "estado": "abierta",
            "precio_limite": limite,
            "precio_llenado": llenado,
            "stop": llenado * 0.96,
            "cantidad": 100,
        }

    def test_llenar_en_el_limite_cuenta_como_el_peor_caso(self, reporte: Any) -> None:
        """EL CASO QUE IMPORTA. Igual al limite es el peor llenado posible."""
        reparto = reporte.reparto_de_llenados(
            [self._llenada(174.6416, 174.6416)]
        )

        assert reparto["en_el_limite"] == 1
        assert reparto["mejor_que_el_limite"] == 0

    def test_llenar_por_debajo_cuenta_aparte(self, reporte: Any) -> None:
        """LA DISCRIMINACIÓN. Un llenado mejor no es el peor caso.

        Sin esta mitad, una función que contara todo como "en el límite" pasaría
        la prueba de arriba y la cifra diría que el peor caso ocurre siempre.
        """
        reparto = reporte.reparto_de_llenados(
            [self._llenada(110.3984, 108.49)]
        )

        assert reparto["mejor_que_el_limite"] == 1
        assert reparto["en_el_limite"] == 0

    def test_las_no_llenadas_y_pendientes_no_cuentan(self, reporte: Any) -> None:
        """Sin `precio_llenado` no hay nada que clasificar.

        Contarlas inflaría el denominador y bajaría la frecuencia del peor caso
        — justo la cifra que se quiere leer.
        """
        sin_llenar = {
            "simbolo": "KO",
            "estado": "no_llenada",
            "precio_limite": 88.689,
            "precio_llenado": None,
        }
        pendiente = {
            "simbolo": "UNH",
            "estado": "pendiente_llenado",
            "precio_limite": 383.0949,
        }

        reparto = reporte.reparto_de_llenados([sin_llenar, pendiente])

        assert reparto == {
            "en_el_limite": 0,
            "mejor_que_el_limite": 0,
            "imposibles": 0,
        }

    def test_llenar_por_encima_del_limite_se_delata(self, reporte: Any) -> None:
        """EL CASO IMPOSIBLE, contado aparte en vez de ignorado.

        Una límite de compra se ejecuta a su precio o mejor, así que un llenado
        por encima significa registro corrupto o que `resolver_llenado` cambió.
        Meterlo en `mejor_que_el_limite` lo escondería; meterlo en
        `en_el_limite` subestimaría el peor caso. Va a su propio contador.
        """
        reparto = reporte.reparto_de_llenados(
            [self._llenada(100.0, 101.0)]
        )

        assert reparto["imposibles"] == 1
        assert reparto["en_el_limite"] == 0
        assert reparto["mejor_que_el_limite"] == 0

    def test_la_tolerancia_no_absorbe_una_diferencia_real(self, reporte: Any) -> None:
        """La tolerancia es cien veces más estrecha que la precisión guardada.

        Los precios se guardan a 4 decimales. Una diferencia en el cuarto
        decimal es REAL y tiene que contar como "mejor que el límite"; solo el
        ruido de coma flotante por debajo de eso se absorbe.
        """
        assert reporte.TOLERANCIA_LLENADO < 1e-4

        # Diferencia en el cuarto decimal: real, cuenta como mejor.
        reparto = reporte.reparto_de_llenados([self._llenada(100.0001, 100.0)])
        assert reparto["mejor_que_el_limite"] == 1

        # Ruido por debajo de la precision guardada: se absorbe.
        reparto = reporte.reparto_de_llenados([self._llenada(100.0, 100.0 - 1e-9)])
        assert reparto["en_el_limite"] == 1

    def test_el_reporte_imprime_el_reparto(self, reporte: Any, capsys: Any) -> None:
        """ATADURA. Una cifra calculada que nadie imprime no sirve de nada.

        Es el defecto que ya tuvo `soportabilidad.py` al revés —imprimía cinco
        columnas y juzgaba cuatro—; aquí sería calcular y no mostrar.
        """
        reporte.reportar(
            [
                self._llenada(174.6416, 174.6416),
                self._llenada(110.3984, 108.49),
            ],
            tope=None,
        )
        salida = capsys.readouterr().out

        assert "en el límite exacto: 1" in salida
        assert "mejor que el límite: 1" in salida


class TestNacerFueraDeLaBandaDelStop:
    """El defecto del 20/10/2026: un hueco a la baja deja el stop a ruido.

    El validador comprueba la banda 1,5%-8% contra la REFERENCIA y aprueba. Si
    el llenado llega muy por debajo del limite -hueco a la baja en la apertura-
    la distancia real del precio PAGADO al stop cae fuera de esa banda, porque el
    stop no se mueve.

    Contraintuitivo: un llenado mas bajo parece mejor precio, pero el stop esta
    ABAJO, asi que llenar mas abajo ACERCA al stop.
    """

    @staticmethod
    def _operacion(llenado: float, stop: float, limite: float) -> Dict[str, Any]:
        """Una operación llenada, con los tres precios que deciden."""
        return {
            "simbolo": "NVDA",
            "fecha_senal": "2026-10-14",
            "estado": "cerrada",
            "precio_limite": limite,
            "precio_llenado": llenado,
            "stop": stop,
            "cantidad": 389,
            "motivo_cierre": "stop",
        }

    def test_el_caso_real_se_detecta(self, reporte: Any) -> None:
        """EL CASO QUE LO DESTAPÓ, con sus números exactos.

        NVDA 14/10/2026: llenó a 215,30 con el stop en 214,8462 — margen 0,21%,
        siete veces bajo el suelo del 1,5%. Cerró por stop en una sesión.
        """
        fuera = reporte.nacidas_fuera_de_banda(
            [self._operacion(215.30, 214.8462, 227.3862)]
        )

        assert len(fuera) == 1
        assert fuera[0]["margen"] == pytest.approx(0.0021, abs=1e-4)
        assert fuera[0]["vs_limite"] == pytest.approx(-0.0532, abs=1e-4)

    def test_un_margen_en_banda_no_se_delata(self, reporte: Any) -> None:
        """LA DISCRIMINACIÓN. Lo normal no puede disparar el aviso.

        DIS 13/10 llenó 1,73% bajo su límite y quedó con 2,67% de margen —
        dentro de banda. Si esto saltara, el aviso gritaría en el caso corriente
        y nadie volvería a leerlo.
        """
        assert reporte.nacidas_fuera_de_banda(
            [self._operacion(108.49, 105.5955, 110.3984)]
        ) == []

    def test_el_techo_NO_se_comprueba_y_es_deliberado(self, reporte: Any) -> None:
        """EL FALSO POSITIVO QUE SE EVITA.

        Un llenado EN el límite con el stop en su distancia máxima da
        `(0,006 + 0,08) / 1,006 = 8,55%`, por encima del techo del 8% y
        **perfectamente legítimo**: es el margen del límite sumándose a la
        distancia del stop. Comprobar el techo convertiría el peor llenado
        normal —que ocurre en la mitad de los casos— en una alarma.
        """
        # Referencia 100, limite 100,6, stop al 8% de la referencia = 92.
        margen_amplio = self._operacion(100.6, 92.0, 100.6)

        assert reporte.nacidas_fuera_de_banda([margen_amplio]) == []

    def test_las_no_llenadas_no_se_evaluan(self, reporte: Any) -> None:
        """Sin precio pagado no hay margen que comprobar."""
        sin_llenar = {
            "simbolo": "KO",
            "estado": "no_llenada",
            "precio_limite": 88.689,
            "precio_llenado": None,
            "stop": 85.592,
        }

        assert reporte.nacidas_fuera_de_banda([sin_llenar]) == []

    def test_el_reporte_lo_imprime(self, reporte: Any, capsys: Any) -> None:
        """ATADURA. Una cifra que el cálculo tiene y el reporte no muestra.

        Es el defecto recurrente del proyecto: el dato existía —se podía deducir
        del JSON a mano— y el reporte no lo decía, así que el defecto vivió
        dieciocho días sin que nadie lo viera.
        """
        reporte.reportar(
            [self._operacion(215.30, 214.8462, 227.3862)], tope=None
        )
        salida = capsys.readouterr().out

        assert "FUERA DE LA BANDA DEL STOP" in salida
        assert "NVDA 2026-10-14" in salida
        assert "0.21%" in salida


def test_el_suelo_del_stop_sale_del_yaml_que_gobierna() -> None:
    """LA ATADURA de la constante copiada.

    `SUELO_DISTANCIA_STOP` va copiado en el script y no leído del YAML a
    propósito: el reporte no importa `yaml` ni `pandas`, y por eso corre con
    `python3` a secas en el droplet. Leerlo obligaría al intérprete del venv y
    rompería el comando que se usa a diario.

    La copia es segura **porque esta prueba existe**. Sin ella sería otra copia
    de lo que gobierna, que es el defecto recurrente del proyecto.
    """
    import yaml

    ruta = Path(__file__).resolve().parent.parent / "config" / "risk_config.yaml"
    riesgo = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    esperado = float(riesgo["stop_and_target"]["min_stop_distance_pct"])

    assert _cargar_modulo().SUELO_DISTANCIA_STOP == esperado


def test_el_acierto_de_referencia_sale_del_yaml_que_gobierna() -> None:
    """La misma atadura para la referencia impresa del acierto (M-67).

    Decía "el walk-forward con R:B 4.0 midió 24,6%" desde antes del 13/10: una
    cifra de un simulador que ya no existe, escrita a mano en el mensaje.
    """
    import yaml

    ruta = Path(__file__).resolve().parent.parent / "config" / "risk_config.yaml"
    riesgo = yaml.safe_load(ruta.read_text(encoding="utf-8"))

    assert _cargar_modulo().ACIERTO_DE_REFERENCIA == float(
        riesgo["dolor_esperado"]["win_rate_esperado"]
    )


class TestElFlagSinFueraDeBanda:
    """Dos lecturas del registro crudo, como el tope y la ventana.

    La ambiguedad es real y el proyecto ya la resolvio una vez, en el docstring
    del propio script: *"Sin tope se mide la ventaja de la regla; con tope, lo
    que el bot habria hecho. Del registro crudo se derivan las dos lecturas; del
    filtrado, ninguna."* Excluir una entrada fuera de banda mide la estrategia
    sin un defecto; incluirla mide lo que el bot hizo. Las dos son legitimas, asi
    que la eleccion es del lector y no del script.
    """

    @staticmethod
    def _fuera(pnl: float = -176.53) -> Dict[str, Any]:
        """La operación de NVDA del 14/10: margen 0,21%, cerrada por stop."""
        return {
            "simbolo": "NVDA",
            "fecha_senal": "2026-10-14",
            "estado": "cerrada",
            "precio_limite": 227.3862,
            "precio_llenado": 215.30,
            "stop": 214.8462,
            "cantidad": 389,
            "motivo_cierre": "stop",
            "pnl_bruto": pnl,
            "velas_sostenida": 1,
        }

    @staticmethod
    def _en_banda(pnl: float = 500.0) -> Dict[str, Any]:
        """Una operación normal, con margen del 4,96%."""
        return {
            "simbolo": "MSFT",
            "fecha_senal": "2026-10-09",
            "estado": "cerrada",
            "precio_limite": 537.2342,
            "precio_llenado": 537.2342,
            "stop": 510.6026,
            "cantidad": 208,
            "motivo_cierre": "target",
            "pnl_bruto": pnl,
            "velas_sostenida": 20,
        }

    def test_sin_el_flag_la_fuera_de_banda_cuenta(
        self, reporte: Any, capsys: Any
    ) -> None:
        """Por omisión no se excluye nada: el registro crudo manda."""
        reporte.reportar([self._fuera(), self._en_banda()], tope=None)
        salida = capsys.readouterr().out

        assert "Operaciones registradas: 2" in salida
        assert "FUERA DE LA BANDA DEL STOP" in salida

    def test_con_el_flag_no_cuenta_en_las_estadisticas(
        self, reporte: Any, capsys: Any
    ) -> None:
        """LA PROPIEDAD. Excluida de las cifras, no del archivo."""
        reporte.reportar(
            [self._fuera(), self._en_banda()], tope=None, sin_fuera_de_banda=True
        )
        salida = capsys.readouterr().out

        assert "Operaciones registradas: 1" in salida
        # Y la tasa de acierto pasa de 50% a 100%: la que contaminaba se fue.
        assert "Tasa de acierto: 100.0%" in salida

    def test_el_filtro_SE_ANUNCIA(self, reporte: Any, capsys: Any) -> None:
        """EL REQUISITO QUE NO ES COSMÉTICO.

        Un filtro que no dice cuántas quitó esconde lo que excluye, y entonces
        la cifra limpia es indistinguible de no haber tenido el defecto nunca.
        Es el mismo criterio que `VENTANA:` cuando se usa `--desde`.
        """
        reporte.reportar(
            [self._fuera(), self._en_banda()], tope=None, sin_fuera_de_banda=True
        )
        salida = capsys.readouterr().out

        assert "SIN LAS QUE NACIERON FUERA DE BANDA: 1" in salida

    def test_el_aviso_no_se_repite_cuando_ya_se_excluyo(
        self, reporte: Any, capsys: Any
    ) -> None:
        """Con el flag puesto, el aviso de contaminación sobra.

        Advertir de que algo contamina la muestra DESPUÉS de haberlo sacado de
        la muestra es ruido que enseña a ignorar los avisos.
        """
        reporte.reportar(
            [self._fuera(), self._en_banda()], tope=None, sin_fuera_de_banda=True
        )
        salida = capsys.readouterr().out

        assert "contamina la tasa de acierto" not in salida

    def test_el_predicado_no_depende_de_claves(self, reporte: Any) -> None:
        """Por qué hay un predicado y no un filtro por `(simbolo, fecha)`.

        Ese par es *casi* único por el antiapilamiento, y "casi" no basta cuando
        el filtro decide qué entra en una medición. Dos operaciones idénticas en
        símbolo y fecha se distinguen igual: una fuera de banda, otra dentro.
        """
        fuera = self._fuera()
        dentro = dict(self._fuera())
        dentro["precio_llenado"] = 227.3862  # mismo simbolo y fecha, en banda

        assert reporte.esta_fuera_de_banda(fuera) is True
        assert reporte.esta_fuera_de_banda(dentro) is False
