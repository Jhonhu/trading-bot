# -*- coding: utf-8 -*-
"""Pruebas de que `parametros_de_produccion` declara TODO lo que dice declarar.

Su docstring prometia desde el 13/10/2026 que "cada valor se declara
explicitamente, tambien los que coinciden con el defecto", con la razon escrita
al lado: confiar en el defecto fue el error que hizo falsa la primera version
del sobre de dolor.

**La promesa era falsa en dos campos de dieciseis**, visto el 21/10/2026 al
contarlos a mano:

* ``deslizamiento_salida_pct`` se quedaba en ``None``, que `replay.py` resuelve
  usando el deslizamiento de ENTRADA. O sea que el estudio cobraba la deriva del
  dato diferido (0,6%) tambien en las salidas por stop y por plazo, un factor 6
  sobre el 0,1% que el reporte del libro sombra usa — y contra un argumento que
  el propio proyecto ya tenia escrito en `tests/test_backtest_replay.py`.
* ``dias_de_evaluacion`` se quedaba en ``None``, que su propia documentacion
  llama *"el escenario contrafactual"*.

**Y esto es el defecto recurrente del proyecto en su forma mas pura:** una
promesa en prosa, dentro del modulo que existe precisamente para que no haya
copias divergentes de lo que gobierna, sin nada que la verificara. Por eso la
prueba central de este archivo no comprueba los dos campos que fallaron: recorre
la dataclass y exige que esten TODOS. Fijar solo los dos arreglados dejaria el
mismo hueco abierto para el campo diecisiete.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
from pathlib import Path
from typing import Any, Set

import pandas as pd

from src.backtest.estudio import DESLIZAMIENTO_SALIDA, parametros_de_produccion
from src.backtest.replay import MotivoSalida, ParametrosReplay, repetir_senales
from src.backtest.walkforward import VentanaAnalizador

RUTA_ESTUDIO = (
    Path(__file__).resolve().parent.parent / "src" / "backtest" / "estudio.py"
)
RUTA_REPORTE = (
    Path(__file__).resolve().parent.parent / "scripts" / "reportar_libro_sombra.py"
)


def _campos_declarados() -> Set[str]:
    """Los campos que ``parametros_de_produccion`` pasa por nombre.

    Se lee del arbol sintactico y no de la instancia devuelta, y la diferencia
    es justo lo que hace util la prueba: un campo omitido que coincide con su
    defecto es **indistinguible** de uno declarado si solo se mira el objeto
    construido. Era el caso de ``dias_de_evaluacion``, cuyo defecto es ``None``
    y cuyo valor correcto tambien es ``None``, por razones distintas. Mirar el
    objeto nunca habria visto el hueco.

    Returns:
        Nombres de los argumentos por palabra clave del ``ParametrosReplay``
        que la funcion construye.
    """
    arbol = ast.parse(RUTA_ESTUDIO.read_text(encoding="utf-8"))

    for nodo in ast.walk(arbol):
        if (
            isinstance(nodo, ast.FunctionDef)
            and nodo.name == "parametros_de_produccion"
        ):
            for interno in ast.walk(nodo):
                if (
                    isinstance(interno, ast.Call)
                    and isinstance(interno.func, ast.Name)
                    and interno.func.id == "ParametrosReplay"
                ):
                    return {
                        palabra.arg
                        for palabra in interno.keywords
                        if palabra.arg is not None
                    }

    raise AssertionError(
        "no se encontro la llamada a ParametrosReplay en parametros_de_produccion"
    )


def _cargar_reporte() -> Any:
    """Importa ``scripts/reportar_libro_sombra.py`` por ruta.

    ``scripts/`` no es un paquete y no esta en ``sys.path``.

    Returns:
        El modulo del reporte.
    """
    especificacion = importlib.util.spec_from_file_location(
        "reportar_libro_sombra", RUTA_REPORTE
    )
    assert especificacion is not None and especificacion.loader is not None
    modulo = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)
    return modulo


def test_produccion_declara_todos_los_campos() -> None:
    """LA PRUEBA CENTRAL: ata el docstring a la dataclass, campo por campo.

    Lo que rompe si falla: alguien anade un campo a ``ParametrosReplay`` y el
    estudio empieza a heredar su defecto en silencio, mientras el docstring de
    ``parametros_de_produccion`` sigue afirmando que declara todo. Es
    exactamente lo que paso con ``deslizamiento_salida_pct`` y
    ``dias_de_evaluacion``, y lo que ya habia pasado antes con
    ``riesgo_por_operacion`` heredando el 0,02 anterior al 27/09/2026 e
    inflando los dolares cuatro veces.

    **Why se exige incluso lo que coincide con el defecto:** un defecto es una
    decision de otro modulo. Cuando `ParametrosReplay` cambie el suyo, el
    estudio cambiaria de estrategia sin que nadie lo pidiera y sin que ninguna
    cifra dejara de salir.
    """
    de_la_clase = {campo.name for campo in dataclasses.fields(ParametrosReplay)}
    declarados = _campos_declarados()

    faltan = de_la_clase - declarados
    assert not faltan, (
        "parametros_de_produccion no declara %s: heredan el defecto de "
        "ParametrosReplay mientras su docstring promete lo contrario"
        % sorted(faltan)
    )

    sobran = declarados - de_la_clase
    assert not sobran, "declara campos que ya no existen: %s" % sorted(sobran)


def test_el_deslizamiento_de_salida_coincide_con_el_reporte() -> None:
    """LA ATADURA de la copia. Son dos numeros que deben ser el mismo.

    El reporte del libro sombra aplica costes al leer y el estudio los aplica al
    simular. Si divergen, las dos cifras dejan de ser comparables — y
    compararlas es justo para lo que existe el libro sombra: ver si lo que el
    estudio predijo se parece a lo que la regla hace en vivo.

    Esta copiado y no importado porque el reporte corre con ``python3`` a secas
    en el droplet, sin ``yaml`` ni ``pandas``. Es el mismo compromiso que
    ``SUELO_DISTANCIA_STOP``, con una diferencia que conviene no perder de
    vista: aquel suelo **esta medido** y vive en el YAML; este 0,001 es un
    SUPUESTO sin medicion detras.
    """
    reporte = _cargar_reporte()
    assert DESLIZAMIENTO_SALIDA == reporte.DESLIZAMIENTO_STOP_PCT


def test_el_deslizamiento_de_salida_no_es_el_de_entrada() -> None:
    """La discriminacion, no el valor. Es lo que estaba roto.

    Una prueba de solo ``DESLIZAMIENTO_SALIDA == 0.001`` seguiria verde si
    alguien volviera a dejar el campo sin poner, porque la constante existiria
    igual sin que nadie la pasara. Lo que hay que fijar es que los parametros
    de produccion **distingan** las dos puntas: el 0,6% es deriva del dato
    diferido y encarece donde se coloca el limite de ENTRADA; el stop es una
    orden GTC que ya vive en IB y su deslizamiento es de hueco y liquidez.
    """
    params = parametros_de_produccion(deslizamiento=0.006)

    assert params.deslizamiento_salida_pct == DESLIZAMIENTO_SALIDA
    assert params.deslizamiento_salida_pct != params.deslizamiento_pct


def _barras_de_una_semana(filas: int = 80) -> pd.DataFrame:
    """Velas diarias de dias habiles, planas y con una caida al final.

    La caida garantiza que la operacion salga por STOP, que es la salida a la
    que se le cobra el deslizamiento.

    Args:
        filas: Velas del tramo plano de calentamiento.

    Returns:
        Marco con ``date``, ``open``, ``high``, ``low`` y ``close``.
    """
    base = [100.0] * filas + [101.0, 102.0, 103.0, 60.0, 60.0]
    fechas = pd.date_range("2020-01-01", periods=len(base), freq="B")
    return pd.DataFrame(
        {
            "date": [f.strftime("%Y-%m-%d") for f in fechas],
            "open": base,
            "high": [p * 1.01 for p in base],
            "low": [p * 0.99 for p in base],
            "close": base,
        }
    )


def test_el_deslizamiento_de_salida_se_cobra_en_el_stop() -> None:
    """Que la constante LLEGUE al precio de salida, no solo al objeto.

    La cadena tiene tres eslabones —la constante, el campo y el calculo de
    `resolver_salida`— y los dos primeros se pueden comprobar sin que el
    tercero funcione. Esta prueba mide el precio de salida resultante.
    """
    barras = _barras_de_una_semana()
    confluencias = {i: 5 for i in range(len(barras))}

    cobrado: list = []
    for salida in (DESLIZAMIENTO_SALIDA, 0.05):
        params = dataclasses.replace(
            parametros_de_produccion(deslizamiento=0.006),
            deslizamiento_salida_pct=salida,
        )
        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )
        por_stop = [
            operacion
            for operacion in resultado.operaciones
            if operacion.motivo_salida is MotivoSalida.STOP
        ]
        assert por_stop, "la prueba no vale sin una salida por stop"
        cobrado.append(por_stop[0].precio_salida)

    assert cobrado[0] > cobrado[1], (
        "un deslizamiento de salida mayor debe dar un precio de salida PEOR; "
        "si son iguales, el campo no llega al calculo"
    )


class TestLaCadenciaNoSePuedeExpresar:
    """``dias_de_evaluacion=None`` es una brecha declarada, no un olvido.

    Produccion tiene DOS ciclos de entrada (`src/main.py`): pre-analisis el
    viernes a las 15:00 con ``dias_semana=[4]`` y pre-market el lunes a las
    08:20 con ``dias_semana=[0]``. La tentacion evidente es poner
    ``frozenset({0, 4})`` y es **falsa por dos lados**, porque el porton filtra
    el dia de la vela de SENAL y `repetir_senales` entra siempre en la vela
    SIGUIENTE.
    """

    def test_una_senal_del_viernes_entra_el_lunes(self) -> None:
        """EL MECANISMO que hace falso el ``{0, 4}``, medido y no supuesto.

        Si esto falla porque `repetir_senales` empezo a entrar en la misma vela
        de la senal, entonces el argumento del comentario de
        ``dias_de_evaluacion`` caduca y hay que reescribirlo: con entrada en la
        misma vela, el dia de la senal SI seria el dia del ciclo.

        El corolario es el que importa: una senal de viernes modela el ciclo del
        LUNES —que referencia el cierre del viernes y entra el lunes—, asi que
        un ``frozenset({0, 4})`` anadiria entradas de MARTES, que no
        corresponden a ningun ciclo de produccion.
        """
        barras = _barras_de_una_semana()
        confluencias = {i: 5 for i in range(len(barras))}

        params = dataclasses.replace(
            parametros_de_produccion(deslizamiento=0.006),
            dias_de_evaluacion=frozenset({4}),
        )
        resultado = repetir_senales(
            simbolo="TEST",
            barras=barras,
            analizador=VentanaAnalizador(confluencias, desplazamiento=0),
            params=params,
            desde_indice=60,
        )

        assert resultado.operaciones, "la prueba no vale sin operaciones"
        for operacion in resultado.operaciones:
            dia = pd.Timestamp(operacion.fecha_entrada).weekday()
            assert dia == 0, (
                "una senal de VIERNES debe entrar en LUNES; entro en weekday "
                "%d, asi que el porton ya no desplaza y el comentario de "
                "dias_de_evaluacion hay que reescribirlo" % dia
            )

    def test_produccion_deja_la_cadencia_abierta(self) -> None:
        """Fija el valor Y su razon, para que nadie lo "arregle" a ``{0, 4}``.

        ``None`` evalua los cinco dias habiles y trata cada uno como un ciclo de
        lunes: ~2,5 veces la cadencia real. Es una brecha de fidelidad conocida
        y NO se arregla con este parametro, porque el ciclo del viernes entra el
        MISMO viernes —el YAML lo dice al medir su vigencia: "ref = precio de
        las 15:00, cierre a las 16:00"— y con entrada en la vela siguiente no
        hay dia de la semana que lo exprese.

        La alternativa fiel-pero-parcial es ``frozenset({4})``, que modela 1 de
        los 2 ciclos. Las dos opciones cambian las cifras publicadas y ninguna
        es correcta: la eleccion es del usuario.
        """
        assert parametros_de_produccion().dias_de_evaluacion is None
        assert "dias_de_evaluacion" in _campos_declarados(), (
            "debe pasarse EXPLICITO aunque valga None: omitirlo es como vivio "
            "mintiendo hasta el 21/10/2026, y el valor correcto coincide con el "
            "defecto por razones distintas"
        )


class TestLaCadenciaRealEsUnaOpcionQueSeAnuncia:
    """``--cadencia-real`` sigue el molde de ``--solo-produccion``.

    El proyecto ya resolvió este dilema exacto con el universo 24-contra-8:
    medir sobre más datos o sobre lo que el bot toca. La resolución fue un flag
    opcional que **no es el defecto** y que se anuncia al usarse, con la razón
    escrita: las cifras publicadas se midieron de la otra forma, y filtrar por
    omisión haría que una tabla nueva pareciera comparable con una vieja.
    """

    def test_la_cadencia_real_es_solo_el_viernes(self) -> None:
        """Fija el valor Y descarta el ``{0, 4}`` que parece correcto.

        Lo que rompe si falla: alguien "arregla" la constante a ``{0, 4}``
        razonando desde los días de los ciclos de producción, y el estudio
        empieza a contar entradas de MARTES que no corresponden a ningún ciclo.
        El mecanismo lo fija
        :meth:`TestLaCadenciaNoSePuedeExpresar.test_una_senal_del_viernes_entra_el_lunes`.
        """
        from src.backtest.estudio import CADENCIA_REAL

        assert CADENCIA_REAL == frozenset({4}), (
            "una señal de viernes entra el lunes y modela el ciclo pre-market; "
            "una de lunes entraría el martes, que no es ningún ciclo"
        )
        assert 0 not in CADENCIA_REAL

    def test_la_cadencia_real_NO_es_el_defecto(self) -> None:
        """LA DISCRIMINACIÓN que hace honesta la comparación.

        Si la cadencia fiel pasara a ser el defecto, cualquier tabla nueva
        parecería comparable con las publicadas —que evaluaron los cinco días—
        sin serlo. Es la misma razón por la que ``--solo-produccion`` tampoco lo
        es.
        """
        from src.backtest.estudio import CADENCIA_REAL

        assert parametros_de_produccion().dias_de_evaluacion is None
        assert (
            parametros_de_produccion(dias_de_evaluacion=CADENCIA_REAL)
            .dias_de_evaluacion
            == CADENCIA_REAL
        )

    def test_los_tres_constructores_del_estudio_la_propagan(self) -> None:
        """Que el flag LLEGUE a cada camino, no solo a uno.

        ``walkforward_multi`` construye parámetros por tres vías —la rejilla que
        barre, la fila de producción y la fija— y una sola que no propagara la
        cadencia mediría otra cosa en silencio dentro de la misma tabla. Es el
        defecto que ya tuvo este script cuando ``rejilla`` y ``_fijo`` heredaban
        riesgo 0,02 y un tope de 60 velas.
        """
        import importlib.util

        from src.backtest.estudio import CADENCIA_REAL

        ruta = Path(__file__).resolve().parent.parent / "scripts" / "walkforward_multi.py"
        especificacion = importlib.util.spec_from_file_location("wfm", ruta)
        assert especificacion is not None and especificacion.loader is not None
        wfm = importlib.util.module_from_spec(especificacion)
        especificacion.loader.exec_module(wfm)

        construidos = [
            wfm.produccion(0.006, CADENCIA_REAL),
            wfm.rejilla(0.006, CADENCIA_REAL)[0],
            wfm._fijo(3, 4.0, 0.006, CADENCIA_REAL),
        ]
        for params in construidos:
            assert params.dias_de_evaluacion == CADENCIA_REAL

        # Y sin el flag, los tres evalúan los cinco días.
        for params in (
            wfm.produccion(0.006),
            wfm.rejilla(0.006)[0],
            wfm._fijo(3, 4.0, 0.006),
        ):
            assert params.dias_de_evaluacion is None

    def test_main_ENTREGA_la_cadencia_a_cada_constructor(self) -> None:
        """EL HUECO QUE TUVO LA PRIMERA VERSIÓN DE ESTE ARCHIVO (21/10/2026).

        ``test_los_tres_constructores_del_estudio_la_propagan`` llama a las tres
        funciones **directamente** con el argumento, así que prueba que PUEDEN
        propagarlo. No prueba que ``main`` lo ENTREGUE — y no lo entregaba. El
        flag se parseaba, el aviso se imprimía, y las cuatro llamadas pasaban
        solo el deslizamiento.

        El daño no fue dejar de filtrar: fue que **el aviso salió igual**. Una
        corrida sin filtrar quedó etiquetada *"señales solo en [4]"* y dio
        +1.969.816, idéntico a la corrida anterior. Leída sin comparar, esa
        tabla dice "la cadencia real no cambia nada" — falso, con los números
        correctos delante.

        Los cinco mutantes de entonces murieron todos, y ninguno vio esto:
        atacaban las funciones, nunca las llamadas. **Una verificación con un
        hueco es peor que ninguna, porque da por cubierto lo que no mira.**
        """
        ruta = Path(__file__).resolve().parent.parent / "scripts" / "walkforward_multi.py"
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))

        constructores = {"rejilla", "produccion", "_fijo"}
        principal = next(
            nodo
            for nodo in ast.walk(arbol)
            if isinstance(nodo, ast.FunctionDef) and nodo.name == "main"
        )

        llamadas = [
            nodo
            for nodo in ast.walk(principal)
            if isinstance(nodo, ast.Call)
            and isinstance(nodo.func, ast.Name)
            and nodo.func.id in constructores
        ]
        assert llamadas, "no se encontró ninguna llamada a los constructores en main"

        for llamada in llamadas:
            nombres = {
                argumento.id
                for argumento in llamada.args
                if isinstance(argumento, ast.Name)
            } | {
                palabra.value.id
                for palabra in llamada.keywords
                if isinstance(palabra.value, ast.Name)
            }
            assert "cadencia" in nombres, (
                "main llama a %s() en la línea %d sin pasarle la cadencia: el "
                "flag se anunciaría sin filtrar nada"
                % (llamada.func.id, llamada.lineno)
            )

    def test_el_aviso_de_cadencia_SE_DERIVA_de_los_parametros(self) -> None:
        """La etiqueta se DERIVA, no se escribe. Es la capa que evita que mienta.

        El defecto del 21/10/2026 tuvo dos mitades: las llamadas no propagaban
        la cadencia **y** el aviso salía del flag, así que se anunció un filtro
        que no filtraba. La prueba de las llamadas cubre la primera mitad; esta
        cubre la segunda.

        Si el aviso vuelve a leerse del flag, basta con que una sola llamada
        futura deje de propagar para que la etiqueta vuelva a mentir. Leyéndolo
        de unos parámetros ya construidos, el aviso **desaparece** en vez de
        mentir — que es el modo de fallo correcto.

        Es la misma resolución que ``etiqueta_de``, cuya versión a mano decía
        "producción 3/5 R:B 1.5" cuando el ratio llevaba semanas en 4,0.
        """
        ruta = Path(__file__).resolve().parent.parent / "scripts" / "walkforward_multi.py"
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))

        asignaciones = [
            nodo
            for nodo in ast.walk(arbol)
            if isinstance(nodo, ast.Assign)
            and any(
                isinstance(destino, ast.Name) and destino.id == "cadencia_efectiva"
                for destino in nodo.targets
            )
        ]
        assert len(asignaciones) == 1, (
            "se esperaba una sola asignación de cadencia_efectiva, hay %d"
            % len(asignaciones)
        )

        valor = asignaciones[0].value
        assert not isinstance(valor, ast.Name), (
            "cadencia_efectiva sale de un nombre suelto (%s): el aviso volvería "
            "a anunciar el flag en vez de lo que de verdad se usa"
            % getattr(valor, "id", "?")
        )
        assert isinstance(valor, ast.Attribute) and isinstance(valor.value, ast.Call), (
            "cadencia_efectiva debe leerse de unos ParametrosReplay construidos, "
            "para que el aviso desaparezca si alguna llamada deja de propagar"
        )
