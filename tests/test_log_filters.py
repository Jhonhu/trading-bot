"""Pruebas del filtro sobre las líneas que escribe ``ib_insync``.

Origen en producción
--------------------
El bot clasifica bien los códigos de IB que recibe por ``errorEvent``, pero
``ib_insync`` escribe además por su cuenta y esas líneas no pasaban por ninguna
clasificación. Un fin de semana normal (22–23/08/2026) dejó 15 líneas de ERROR
que no eran errores, incluidas dos de ``Error 1102``, que significa
"conectividad **restaurada**".

Y un problema de seguridad: la especificación del proyecto prohíbe exponer
números de cuenta completos en los logs. El bot los enmascara en sus mensajes,
pero ``ib_insync`` escribía la cuenta entera:

    ERROR ib_insync.ib | account updates for DU… request timed out
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from src.log_filters import FiltroDeIbInsync, enmascarar_cuentas


def _registro(nombre: str, nivel: int, mensaje: str) -> logging.LogRecord:
    """Construye un registro de log como el que emitiría esa librería.

    Args:
        nombre: Nombre del logger.
        nivel: Nivel con el que se emitió.
        mensaje: Texto del mensaje.

    Returns:
        El registro listo para pasar por el filtro.
    """
    return logging.LogRecord(nombre, nivel, __file__, 1, mensaje, (), None)


class TestReclasificacion:
    """Un aviso de conectividad no es un error."""

    @pytest.mark.parametrize(
        ("mensaje", "nivel_esperado"),
        [
            ("Error 1100, reqId -1: Connectivity between IBKR and TWS has been lost.",
             logging.WARNING),
            ("Error 1102, reqId -1: Connectivity ... has been restored - data maintained.",
             logging.INFO),
            ("Error 2103, reqId -1: Market data farm connection is broken:usfarm",
             logging.WARNING),
            ("Error 10167, reqId 5: Requested market data is not subscribed. Displaying delayed",
             logging.DEBUG),
        ],
    )
    def test_los_codigos_de_conectividad_bajan_de_nivel(
        self, mensaje: str, nivel_esperado: int
    ) -> None:
        registro = _registro("ib_insync.wrapper", logging.ERROR, mensaje)

        FiltroDeIbInsync().filter(registro)

        assert registro.levelno == nivel_esperado
        assert registro.levelname == logging.getLevelName(nivel_esperado)

    def test_un_error_de_verdad_no_se_toca(self) -> None:
        """El 103 paralizó el bot dos semanas. No puede degradarse jamás."""
        registro = _registro(
            "ib_insync.wrapper", logging.ERROR, "Error 103, reqId 66: Duplicate order id"
        )

        FiltroDeIbInsync().filter(registro)

        assert registro.levelno == logging.ERROR

    def test_no_se_sube_el_nivel_de_nada(self) -> None:
        """El filtro solo degrada: subir el nivel sería inventarse gravedad."""
        registro = _registro("ib_insync.wrapper", logging.DEBUG, "Error 1100, reqId -1: lost")

        FiltroDeIbInsync().filter(registro)

        assert registro.levelno == logging.DEBUG

    def test_los_registros_del_bot_no_se_reclasifican(self) -> None:
        """El bot ya clasifica los suyos; tocarlos dos veces sería frágil."""
        registro = _registro(
            "src.broker.ib_integration", logging.ERROR, "IB error 1100 (reqId=-1): lost"
        )

        FiltroDeIbInsync().filter(registro)

        assert registro.levelno == logging.ERROR


class TestEnmascaradoDeCuentas:
    """La especificación prohíbe exponer el número de cuenta completo."""

    @pytest.mark.parametrize(
        ("entrada", "esperado"),
        [
            ("account updates for DUR246813 request timed out",
             "account updates for DU***813 request timed out"),
            ("cuenta U1234567 conectada", "cuenta U***567 conectada"),
            ("paper DF9876543 lista", "paper DF***543 lista"),
        ],
    )
    def test_se_enmascaran(self, entrada: str, esperado: str) -> None:
        assert enmascarar_cuentas(entrada) == esperado

    def test_se_aplica_a_cualquier_logger_no_solo_a_ib_insync(self) -> None:
        """Una cuenta completa no debe escaparse por ninguna vía."""
        registro = _registro("cualquier.modulo", logging.INFO, "cuenta DUR246813 activa")

        FiltroDeIbInsync().filter(registro)

        assert "DUR246813" not in registro.getMessage()
        assert "DU***813" in registro.getMessage()

    def test_no_toca_texto_que_solo_se_le_parece(self) -> None:
        """Falsos positivos: no todo lo que empieza por U y lleva dígitos es
        una cuenta."""
        assert enmascarar_cuentas("USD 1234") == "USD 1234"
        assert enmascarar_cuentas("orderId U12") == "orderId U12"

    def test_un_mensaje_sin_cuentas_queda_intacto(self) -> None:
        registro = _registro("src.main", logging.INFO, "Bot arrancado sin novedad")

        FiltroDeIbInsync().filter(registro)

        assert registro.getMessage() == "Bot arrancado sin novedad"


class TestArchivoDeErrores:
    """`errores.log` tiene que quedar limpio de verdad."""

    def test_un_1102_degradado_no_llega_al_archivo_de_errores(self) -> None:
        """La comprobación de nivel del handler ocurre ANTES que sus filtros:
        sin `nivel_minimo`, un 1102 degradado a INFO se escribiría igual."""
        registro = _registro(
            "ib_insync.wrapper", logging.ERROR, "Error 1102, reqId -1: restored"
        )

        emitir = FiltroDeIbInsync(nivel_minimo=logging.ERROR).filter(registro)

        assert emitir is False

    def test_un_error_real_si_llega(self) -> None:
        registro = _registro(
            "ib_insync.wrapper", logging.ERROR, "Error 103, reqId 66: Duplicate order id"
        )

        assert FiltroDeIbInsync(nivel_minimo=logging.ERROR).filter(registro) is True

    def test_sin_nivel_minimo_siempre_se_emite(self) -> None:
        """Los handlers de consola y del log principal sí deben mostrarlo,
        solo que con el nivel corregido."""
        registro = _registro(
            "ib_insync.wrapper", logging.ERROR, "Error 1102, reqId -1: restored"
        )

        assert FiltroDeIbInsync().filter(registro) is True
        assert registro.levelno == logging.INFO


class TestCableadoEnLogging:
    """No basta con que el filtro exista: hay que instalarlo."""

    def test_los_handlers_llevan_el_filtro(self, tmp_path: Any) -> None:
        import src.logger_config as modulo

        modulo._configurado = False
        try:
            modulo.setup_logging(directorio_logs=tmp_path, nivel="INFO")
            raiz = logging.getLogger()

            con_filtro = [
                h
                for h in raiz.handlers
                if any(isinstance(f, FiltroDeIbInsync) for f in h.filters)
            ]
            assert len(con_filtro) == len(raiz.handlers) >= 3
        finally:
            for handler in list(logging.getLogger().handlers):
                logging.getLogger().removeHandler(handler)
            modulo._configurado = False
