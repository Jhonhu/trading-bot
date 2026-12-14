"""Tests del ciclo de vida de una recomendación que caduca.

Cuatro defectos motivan este módulo, todos encontrados auditando el flujo de
aprobación contra el journal de producción del 26/09/2026:

* ``/reanalizar`` guardaba la recomendación sin registrar su generación, así que
  el reporte de cumplimiento no veía nacer ninguna recomendación pedida a mano.
* ``recomendaciones_expiradas`` sólo contaba los intentos TARDÍOS de aprobación
  (puerta 4 de ``ejecutar_recomendacion``), es decir los casos en los que el
  usuario SÍ respondió. Una recomendación que caducaba en silencio no se
  contaba en ninguna parte, aunque el campo se publica como "expiradas sin
  respuesta".
* La tasa de aprobación comparaba aprobaciones contra TODAS las recomendaciones
  generadas, incluidas las informativas (``ejecutable=False``), que no hay
  forma de aprobar.
* La recuperación de un fill parcial al activar ``/pausar`` usaba los niveles de
  una recomendación pendiente SIN comprobar su vigencia. Una recomendación
  rancia lleva un stop calculado para otro mercado: colocarlo puede ejecutarse
  al instante, que es el mecanismo exacto que cerró la posición del 11/09/2026.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

from src.compliance.trade_journal import TipoEvento
from src.timeutils import a_iso_utc, ahora_utc
from src.trading.state_store import AccionRecomendada, Recomendacion, TipoRecomendacion


def _recomendacion(
    simbolo: str = "NVDA",
    *,
    generada_hace_horas: float = 0.0,
    validez_horas: float = 2.0,
    ejecutable: bool = True,
) -> Recomendacion:
    """Construye una recomendación con la antigüedad que pida el test.

    Args:
        simbolo: Ticker.
        generada_hace_horas: Cuánto hace que se generó.
        validez_horas: Ventana de vigencia desde la generación.
        ejecutable: Si ``/execute`` podría actuar sobre ella.

    Returns:
        La recomendación con sus timestamps reescritos.
    """
    generada = ahora_utc() - timedelta(hours=generada_hace_horas)
    base = Recomendacion.crear(
        simbolo=simbolo,
        tipo=TipoRecomendacion.NUEVA_ENTRADA,
        accion=AccionRecomendada.COMPRAR,
        cantidad=10,
        precio_referencia=120.0,
        stop_loss=114.0,
        profit_target=132.0,
        confianza=0.8,
        razonamiento="Confluencia de 4 indicadores alcistas.",
        ciclo="viernes_preanalisis",
        horas_validez=validez_horas,
        ejecutable=ejecutable,
    )
    return replace(
        base,
        generada_utc=a_iso_utc(generada),
        valida_hasta_utc=a_iso_utc(generada + timedelta(hours=validez_horas)),
    )


# ===========================================================================
# F1: la generación por /reanalizar tiene que quedar registrada
# ===========================================================================
class TestRegistroDeGeneracionEnReanalisis:
    """Una recomendación nacida de ``/reanalizar`` cuenta como generada."""

    def test_reanalizar_registra_la_generacion_en_la_bitacora(
        self, controller: Any, estrategia_stub: Any, journal: Any
    ) -> None:
        """Sin este registro el reporte de cumplimiento no ve nacer nada.

        El ciclo programado sí registraba la generación; ``/reanalizar`` no. El
        journal de producción mostraba 7 aprobadas y 7 generadas que no se
        correspondían entre sí: las aprobadas venían de reanálisis invisibles.
        """
        from src.trading.strategy import Ciclo, ResultadoEstrategia

        estrategia_stub.resultado = ResultadoEstrategia(
            simbolo="NVDA", recomendacion=_recomendacion(), genero_recomendacion=True
        )

        permitido, _, _ = controller.reanalizar("NVDA")

        assert permitido
        eventos = journal.eventos(tipos=[TipoEvento.RECOMENDACION_GENERADA])
        assert len(eventos) == 1
        assert eventos[0].detalle["ciclo"] == Ciclo.REANALISIS
        assert eventos[0].detalle["ejecutable"] is True

    def test_un_reanalisis_sin_recomendacion_no_registra_nada(
        self, controller: Any, estrategia_stub: Any, journal: Any
    ) -> None:
        """Un ESPERAR no genera recomendación, así que no hay nada que contar."""
        from src.trading.strategy import ResultadoEstrategia

        estrategia_stub.resultado = ResultadoEstrategia(simbolo="NVDA")

        controller.reanalizar("NVDA")

        assert journal.eventos(tipos=[TipoEvento.RECOMENDACION_GENERADA]) == []


# ===========================================================================
# F2: la caducidad silenciosa tiene que dejar rastro
# ===========================================================================
class TestBarridoDeRecomendacionesExpiradas:
    """El barrido convierte "caducó y nadie respondió" en un hecho registrado."""

    def test_registra_una_recomendacion_que_caduco_sin_respuesta(
        self, controller: Any, estado: Any, journal: Any
    ) -> None:
        """Es el hecho que el reporte publica y que antes nunca se escribía."""
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=3))

        controller.barrer_recomendaciones_expiradas()

        eventos = journal.eventos(tipos=[TipoEvento.RECOMENDACION_EXPIRADA])
        assert len(eventos) == 1
        assert eventos[0].detalle["sin_respuesta"] is True
        assert eventos[0].simbolo == "NVDA"

    def test_no_registra_dos_veces_la_misma_expiracion(
        self, controller: Any, estado: Any, journal: Any
    ) -> None:
        """El barrido corre cada minuto: sin marca, inflaría el contador."""
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=3))

        controller.barrer_recomendaciones_expiradas()
        controller.barrer_recomendaciones_expiradas()
        controller.barrer_recomendaciones_expiradas()

        assert len(journal.eventos(tipos=[TipoEvento.RECOMENDACION_EXPIRADA])) == 1

    def test_no_toca_una_recomendacion_vigente(
        self, controller: Any, estado: Any, journal: Any
    ) -> None:
        """Mientras está viva no hay nada que registrar ni que borrar."""
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=0.5))

        controller.barrer_recomendaciones_expiradas()

        assert journal.eventos(tipos=[TipoEvento.RECOMENDACION_EXPIRADA]) == []
        assert estado.obtener_recomendacion("NVDA") is not None

    def test_conserva_la_recomendacion_recien_expirada(
        self, controller: Any, estado: Any
    ) -> None:
        """``/execute`` explica por qué caducó, y para eso necesita el registro.

        El mensaje de la puerta 4 compara el precio de referencia con el actual.
        Purgar al instante lo degradaría a "no hay ninguna recomendación
        pendiente", que no dice nada útil.
        """
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=3))

        controller.barrer_recomendaciones_expiradas()

        assert estado.obtener_recomendacion("NVDA") is not None

    def test_purga_la_recomendacion_tras_el_periodo_de_retencion(
        self, controller: Any, estado: Any
    ) -> None:
        """Pasado el periodo, el registro es basura y ruido en ``/estado``.

        En producción una recomendación de TTWO del 17/08 seguía apareciendo
        como ⌛ EXPIRADA el 26/09, con un precio de referencia 40 días viejo.
        """
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=72))

        controller.barrer_recomendaciones_expiradas()

        assert estado.obtener_recomendacion("NVDA") is None

    def test_la_purga_no_duplica_el_registro_de_la_expiracion(
        self, controller: Any, estado: Any, journal: Any
    ) -> None:
        """Una recomendación que nace vieja se registra una vez, no dos."""
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=72))

        controller.barrer_recomendaciones_expiradas()

        assert len(journal.eventos(tipos=[TipoEvento.RECOMENDACION_EXPIRADA])) == 1

    def test_un_intento_tardio_no_se_cuenta_como_sin_respuesta(
        self, controller: Any, estado: Any, journal: Any
    ) -> None:
        """Rechazar un ``/execute`` tardío no es lo mismo que no responder.

        Si ambos hechos escribieran ``sin_respuesta: True``, el reporte volvería
        a mezclar "no me contestaste" con "me contestaste tarde".
        """
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=3))

        resultado = controller.ejecutar_recomendacion("NVDA")

        assert not resultado.aceptada
        assert resultado.motivo_rechazo == "expirada"
        eventos = journal.eventos(tipos=[TipoEvento.RECOMENDACION_EXPIRADA])
        assert len(eventos) == 1
        assert eventos[0].detalle["sin_respuesta"] is False

    def test_el_barrido_no_reescribe_una_expiracion_ya_rechazada(
        self, controller: Any, estado: Any, journal: Any
    ) -> None:
        """El intento tardío ya dejó el hecho escrito; el barrido no lo repite."""
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=3))
        controller.ejecutar_recomendacion("NVDA")

        controller.barrer_recomendaciones_expiradas()

        eventos = journal.eventos(tipos=[TipoEvento.RECOMENDACION_EXPIRADA])
        assert len(eventos) == 1
        assert eventos[0].detalle["sin_respuesta"] is False

    def test_la_tarea_periodica_barre_las_recomendaciones_expiradas(
        self, controller: Any, estado: Any, journal: Any
    ) -> None:
        """Sin engancharlo al bucle, el barrido nunca corre en producción."""
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=3))

        controller.tarea_periodica()

        assert len(journal.eventos(tipos=[TipoEvento.RECOMENDACION_EXPIRADA])) == 1


# ===========================================================================
# F3: el reporte tiene que separar poblaciones
# ===========================================================================
class TestContadoresDelReporteDeCumplimiento:
    """Lo generado informativo no se compara con lo aprobado."""

    def test_cuenta_aparte_las_recomendaciones_ejecutables(
        self, config: Any, journal: Any
    ) -> None:
        """4 de las 7 generadas en producción eran MANTENER/CERRAR informativas.

        Compararlas con las aprobaciones producía una tasa del 100 % sin base.
        """
        from src.compliance.compliance_reporter import ComplianceReporter

        for ejecutable in (True, False, False):
            journal.registrar(
                TipoEvento.RECOMENDACION_GENERADA,
                simbolo="NVDA",
                detalle={"ejecutable": ejecutable},
            )

        hoy = ahora_utc().astimezone(config.market_timezone).date()
        reporte = ComplianceReporter(config, journal).auditar("prueba", hoy, hoy)

        assert reporte.recomendaciones_generadas == 3
        assert reporte.recomendaciones_ejecutables_generadas == 1

    def test_separa_las_expiradas_sin_respuesta_de_los_intentos_tardios(
        self, config: Any, journal: Any
    ) -> None:
        """Son dos hechos distintos y el reporte los publica por separado."""
        from src.compliance.compliance_reporter import ComplianceReporter

        journal.registrar(
            TipoEvento.RECOMENDACION_EXPIRADA, simbolo="NVDA", detalle={"sin_respuesta": True}
        )
        journal.registrar(
            TipoEvento.RECOMENDACION_EXPIRADA, simbolo="TTWO", detalle={"sin_respuesta": False}
        )

        hoy = ahora_utc().astimezone(config.market_timezone).date()
        reporte = ComplianceReporter(config, journal).auditar("prueba", hoy, hoy)

        assert reporte.recomendaciones_expiradas == 1
        assert reporte.intentos_tardios == 1

    def test_la_tasa_de_aprobacion_no_cuenta_los_intentos_tardios(
        self, config: Any, journal: Any
    ) -> None:
        """Un intento tardío ya está representado por su aprobación o rechazo."""
        from src.compliance.compliance_reporter import ComplianceReporter

        journal.registrar(TipoEvento.RECOMENDACION_APROBADA, simbolo="NVDA")
        journal.registrar(
            TipoEvento.RECOMENDACION_EXPIRADA, simbolo="TTWO", detalle={"sin_respuesta": False}
        )

        hoy = ahora_utc().astimezone(config.market_timezone).date()
        reporte = ComplianceReporter(config, journal).auditar("prueba", hoy, hoy)

        assert reporte.tasa_aprobacion == 100.0

    def test_el_mensaje_publica_las_dos_cifras(self, config: Any, journal: Any) -> None:
        """Quien lee el reporte tiene que poder distinguirlas sin el código."""
        from src.compliance.compliance_reporter import ComplianceReporter

        journal.registrar(
            TipoEvento.RECOMENDACION_GENERADA, simbolo="NVDA", detalle={"ejecutable": False}
        )
        journal.registrar(
            TipoEvento.RECOMENDACION_EXPIRADA, simbolo="NVDA", detalle={"sin_respuesta": True}
        )

        hoy = ahora_utc().astimezone(config.market_timezone).date()
        mensaje = ComplianceReporter(config, journal).auditar("prueba", hoy, hoy).como_mensaje()

        assert "Ejecutables" in mensaje
        assert "Expiradas sin respuesta: 1" in mensaje


# ===========================================================================
# F4: unos niveles caducados no protegen nada
# ===========================================================================
class TestNivelesExpiradosEnFillParcial:
    """Un stop calculado para otro mercado es peor que no tener stop."""

    def test_no_usa_los_niveles_de_una_recomendacion_expirada(
        self, controller: Any, estado: Any, ib_falso: Any, alertas: list
    ) -> None:
        """Colocar un stop rancio puede ejecutarse al instante.

        Es el mecanismo del incidente del 11/09/2026: un stop por encima del
        mercado se llenó solo y cerró la posición. Aquí el bot debe negarse y
        pedir intervención manual en lugar de colocar niveles de otra época.
        """
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=5, precio=121.0)
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=72))

        resultado = controller.activar_pausa_manual("prueba de niveles rancios")

        assert resultado.fills_parciales_protegidos == []
        assert any("no se encontraron los niveles" in mensaje for mensaje, _ in alertas)

    def test_sigue_usando_los_niveles_de_una_recomendacion_vigente(
        self, controller: Any, estado: Any, ib_falso: Any
    ) -> None:
        """La protección del fill parcial es el motivo de que exista el camino.

        Sin esta prueba, "comprobar la vigencia" podría degenerar en no volver a
        proteger ningún fill parcial nunca.
        """
        ib_falso.agregar_orden_working("NVDA", 10, ejecutadas=5, precio=121.0)
        estado.guardar_recomendacion(_recomendacion(generada_hace_horas=0.5))

        resultado = controller.activar_pausa_manual("prueba de niveles vigentes")

        assert resultado.fills_parciales_protegidos == ["NVDA"]

    def test_una_expiracion_informativa_no_entra_en_el_flujo_de_aprobacion(
        self, config: Any, journal: Any
    ) -> None:
        """Un MANTENER que caduca no es una señal que se dejó pasar.

        Las recomendaciones de tipo ``estado_actual`` no se pueden aprobar, así
        que contarlas como "expiradas sin respuesta" castiga la tasa por avisos
        que nunca admitieron respuesta. Es el mismo defecto que el de comparar
        aprobaciones contra todas las generadas, entrando por el emisor nuevo:
        al 27/09/2026 el estado tenía dos recomendaciones rancias y las dos eran
        informativas.
        """
        from src.compliance.compliance_reporter import ComplianceReporter

        journal.registrar(
            TipoEvento.RECOMENDACION_EXPIRADA,
            simbolo="NVDA",
            detalle={"sin_respuesta": True, "ejecutable": False},
        )
        journal.registrar(
            TipoEvento.RECOMENDACION_EXPIRADA,
            simbolo="TTWO",
            detalle={"sin_respuesta": True, "ejecutable": True},
        )

        hoy = ahora_utc().astimezone(config.market_timezone).date()
        reporte = ComplianceReporter(config, journal).auditar("prueba", hoy, hoy)

        assert reporte.recomendaciones_expiradas == 1
        assert reporte.expiraciones_informativas == 1


class TestElMensajeDeCaducidadDiceLaVerdad:
    """El rechazo por caducidad debe citar la vigencia REAL de esa recomendación.

    La vigencia pasó a ser por ciclo el 28/09/2026: el ciclo del lunes vive 4
    horas y el resto 2. El mensaje leía el valor general de la configuración, así
    que a una recomendación del lunes le habría dicho "la validez es de 2 horas"
    cuando tuvo 4 — un dato falso justo en el mensaje que explica por qué se
    rechazó su orden.
    """

    def test_cita_las_horas_de_la_propia_recomendacion(
        self, controller: Any, estado: Any
    ) -> None:
        """Cuatro horas de vigencia, cuatro horas en el mensaje."""
        estado.guardar_recomendacion(
            _recomendacion(generada_hace_horas=6, validez_horas=4)
        )

        resultado = controller.ejecutar_recomendacion("NVDA")

        assert resultado.motivo_rechazo == "expirada"
        assert "4" in resultado.mensaje
        assert "de 2 horas" not in resultado.mensaje, (
            "Cita el valor general de la configuración en vez de la vigencia real"
        )
