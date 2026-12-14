"""Pruebas del límite de tiempo en las peticiones a IB.

Origen en producción
--------------------
El 21/08/2026 el bucle principal se quedó bloqueado **11 horas** con una
posición abierta de 2284 acciones de NVDA. El proceso seguía vivo y
``systemctl status`` decía ``active (running)``.

La pista definitiva quedó en los identificadores de petición del log: saltaron
de **1360 a 1362**. El 1361 se consumió en una petición que nunca obtuvo
respuesta — y como los métodos síncronos de ``ib_insync`` corren el bucle de
eventos hasta que el futuro se resuelve, sin timeout, el hilo principal se
quedó esperando indefinidamente.

Las dos únicas llamadas del bot que esperan respuesta de IB son
``qualifyContracts`` y ``reqHistoricalData``. El resto (``positions``,
``accountValues``, ``openTrades``, ``managedAccounts``) leen de la caché del
wrapper y no pueden bloquear.
"""

from __future__ import annotations

import asyncio
from typing import Any, List

import pytest


class IBQueNuncaResponde:
    """Doble cuya variante asíncrona no se resuelve jamás.

    Reproduce el fallo real: la petición sale, IB no contesta, y el futuro se
    queda pendiente para siempre.
    """

    def __init__(self) -> None:
        self.llamadas_async = 0
        self.llamadas_sync = 0

    async def qualifyContractsAsync(self, *contratos: Any) -> List[Any]:
        """Nunca termina.

        Args:
            *contratos: Ignorados.

        Returns:
            Nunca retorna.
        """
        self.llamadas_async += 1
        await asyncio.Event().wait()
        return []

    def qualifyContracts(self, *contratos: Any) -> List[Any]:
        """Camino síncrono, para detectar si se usa por error.

        Args:
            *contratos: Ignorados.

        Returns:
            Lista vacía.
        """
        self.llamadas_sync += 1
        return []


class IBQueRespondeRapido:
    """Doble que sí resuelve, para comprobar el camino feliz."""

    def __init__(self, resultado: Any) -> None:
        self.resultado = resultado
        self.llamadas_async = 0
        self.llamadas_sync = 0

    async def qualifyContractsAsync(self, *contratos: Any) -> Any:
        """Devuelve el resultado configurado.

        Args:
            *contratos: Ignorados.

        Returns:
            El resultado configurado.
        """
        self.llamadas_async += 1
        return self.resultado

    def qualifyContracts(self, *contratos: Any) -> Any:
        """No debería usarse cuando existe la variante asíncrona.

        Args:
            *contratos: Ignorados.

        Returns:
            El resultado configurado.
        """
        self.llamadas_sync += 1
        return self.resultado


class TestLimiteDeTiempo:
    """El bucle principal no puede quedarse esperando para siempre."""

    def test_una_peticion_sin_respuesta_lanza_TimeoutError(self, ib: Any) -> None:
        ib.ib = IBQueNuncaResponde()

        with pytest.raises(TimeoutError) as excinfo:
            ib._con_limite_de_tiempo(
                "qualifyContracts", 0.05, "calificar el contrato de NVDA", object()
            )

        assert "no respondió" in str(excinfo.value)
        assert "NVDA" in str(excinfo.value)

    def test_el_camino_feliz_devuelve_el_resultado(self, ib: Any) -> None:
        doble = IBQueRespondeRapido(["contrato"])
        ib.ib = doble

        resultado = ib._con_limite_de_tiempo(
            "qualifyContracts", 5.0, "calificar el contrato de NVDA", object()
        )

        assert resultado == ["contrato"]
        assert doble.llamadas_async == 1
        assert doble.llamadas_sync == 0, "con variante asíncrona no se usa la síncrona"

    def test_sin_variante_asincrona_se_usa_la_sincrona(self, ib: Any, ib_falso: Any) -> None:
        """Los dobles de prueba no implementan la API asíncrona completa.

        Caer al método síncrono es deliberado: obligar a cada doble a
        replicarla sería peor que no acotar el tiempo en las pruebas.
        """
        assert not hasattr(ib_falso, "qualifyContractsAsync")

        resultado = ib._con_limite_de_tiempo(
            "qualifyContracts", 5.0, "calificar el contrato de NVDA", object()
        )

        assert resultado is not None


class TestCrearContratoAcotado:
    """La llamada concreta que bloqueó el bucle 11 horas."""

    def test_un_contrato_que_no_responde_no_cuelga(self, ib: Any) -> None:
        ib.ib = IBQueNuncaResponde()
        ib.config.interactive_brokers["request_timeout_seconds"] = 0.05

        # `crear_contrato` traduce cualquier fallo a ValueError, que es lo que
        # sus llamadores ya saben manejar.
        with pytest.raises(ValueError) as excinfo:
            ib.crear_contrato("NVDA")

        assert "No se pudo calificar" in str(excinfo.value)

    def test_consultar_mercado_degrada_en_vez_de_colgarse(self, ib: Any) -> None:
        """El caso real: la tarea de seguridad consulta mercado cada minuto."""
        ib.ib = IBQueNuncaResponde()
        ib.config.interactive_brokers["request_timeout_seconds"] = 0.05

        estado = ib.consultar_mercado("NVDA", timeout_segundos=0.01)

        assert estado.precio is None
        assert estado.error, "el fallo tiene que quedar explicado en el estado"


class TestHistoricoAcotado:
    """El histórico tiene su propio límite, más generoso."""

    def test_usa_un_timeout_distinto_al_de_una_peticion_normal(self, ib: Any) -> None:
        """IB limita el ritmo de las peticiones de histórico: 6 meses de velas
        puede tardar mucho más que una petición normal sin que nada vaya mal."""
        ib.config.interactive_brokers["request_timeout_seconds"] = 30
        ib.config.interactive_brokers["historical_data_timeout_seconds"] = 60

        assert ib._timeout_historico > ib._timeout_peticion

    def test_un_historico_que_no_responde_devuelve_None(self, ib: Any) -> None:
        """La variante SÍNCRONA existe y devolvería datos.

        Está puesta a propósito: si alguien quita el envoltorio de timeout, la
        llamada síncrona respondería y el test se pondría rojo. Sin ella, el
        doble fallaría por no tener el método y la prueba pasaría por la razón
        equivocada.
        """

        class IBHistoricoColgado(IBQueNuncaResponde):
            def __init__(self) -> None:
                super().__init__()
                self.historico_sync = 0

            async def reqHistoricalDataAsync(self, *args: Any, **kwargs: Any) -> Any:
                """Nunca termina.

                Args:
                    *args: Ignorados.
                    **kwargs: Ignorados.

                Returns:
                    Nunca retorna.
                """
                await asyncio.Event().wait()

            def reqHistoricalData(self, *args: Any, **kwargs: Any) -> List[Any]:
                """Camino síncrono: responde de inmediato.

                Args:
                    *args: Ignorados.
                    **kwargs: Ignorados.

                Returns:
                    Una vela simulada.
                """
                self.historico_sync += 1
                return [object()]

            async def qualifyContractsAsync(self, *contratos: Any) -> List[Any]:
                """Califica sin problema, para llegar al histórico.

                Args:
                    *contratos: Contratos a calificar.

                Returns:
                    Los contratos tal cual.
                """
                return list(contratos)

            def qualifyContracts(self, *contratos: Any) -> List[Any]:
                """También por el camino síncrono.

                Sin esto, al quitar el envoltorio la calificación fallaría
                ANTES de llegar al histórico y la prueba pasaría sin haber
                ejercitado nada.

                Args:
                    *contratos: Contratos a calificar.

                Returns:
                    Los contratos tal cual.
                """
                return list(contratos)

            def isConnected(self) -> bool:
                """La conexión está viva; lo que falla es la respuesta.

                Returns:
                    Siempre ``True``.
                """
                return True

        doble = IBHistoricoColgado()
        ib.ib = doble
        ib.config.interactive_brokers["historical_data_timeout_seconds"] = 0.05

        assert ib.obtener_historico("NVDA") is None
        assert doble.historico_sync == 0, (
            "debe usarse la variante asíncrona acotada, no la síncrona sin límite"
        )


class TestLlamadasQueNoBloquean:
    """No todo hay que envolver: envolver de más también es un riesgo."""

    @pytest.mark.parametrize(
        "metodo",
        ["positions", "accountValues", "openTrades", "managedAccounts"],
    )
    def test_los_accesores_de_cache_siguen_siendo_directos(
        self, ib: Any, metodo: str
    ) -> None:
        """Estos leen la caché del wrapper de ib_insync y no esperan a IB.

        Acotarlos no aportaría nada y añadiría una vuelta por el bucle de
        eventos en el camino más caliente del bot.
        """
        import inspect

        fuente = inspect.getsource(type(ib))
        assert f'_con_limite_de_tiempo(\n            "{metodo}"' not in fuente
        assert f'_con_limite_de_tiempo("{metodo}"' not in fuente
