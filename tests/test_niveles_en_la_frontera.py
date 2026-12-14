"""Pruebas del validador de niveles en el BORDE de la banda.

Defecto encontrado en producción el 30/09/2026. El panorama recortaba el stop
para que cayera exactamente en el suelo del 1,5% y el validador lo rechazaba:
reconstruye la distancia como ``(precio - stop) / precio``, y en coma flotante
binaria ese camino no devuelve el mismo número que ``precio * 0.015``.

    (p * 0.015) / p  ->  0.014999999999999966   <  0.015   -> rechazado
    (d * 4.0) / d    ->  3.999999999999988      <  4.0     -> rechazado

Sobre 200.000 precios fallaba el 49,5% del suelo del stop y el 37,5% del ratio.
Una moneda al aire por símbolo y por tick, que es lo que hizo que el panorama se
enviara en 10 de 13 pasadas el 29/09.

No era solo del panorama. El prompt pide a Claude un ratio mínimo de 4.0, así
que Claude apunta a 4.0 exacto; redondeado a centavos, el ratio reconstruido
puede caer bajo el umbral y la recomendación se rechazaba con un mensaje
absurdo: "La relación es 4.00, por debajo del mínimo exigido (4.00)".

La prueba central es ``test_ningun_nivel_generado_se_rechaza_a_si_mismo``: barre
precios reales por generador y validador y exige CERO rechazos. Es la única que
habría cazado esto antes de producción.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.analysis.panorama import calcular_niveles_mecanicos
from src.risk.risk_manager import (
    MotivoBloqueoRiesgo,
    por_debajo_del_minimo,
    por_encima_del_maximo,
)


class TestLasComparacionesToleranDelRedondeo:
    """La aritmética pura, con los números exactos que fallaban."""

    def test_el_suelo_no_rechaza_un_valor_que_lo_cumple(self) -> None:
        """0.014999999999999966 ES el 1,5% a cualquier precisión que importe."""
        assert not por_debajo_del_minimo(0.014999999999999966, 0.015)

    def test_el_ratio_no_rechaza_un_cuatro_exacto(self) -> None:
        assert not por_debajo_del_minimo(3.999999999999988, 4.0)

    def test_un_incumplimiento_real_sigue_rechazandose(self) -> None:
        """La tolerancia es de redondeo, no una rebaja del límite.

        Un stop al 1,4% con mínimo del 1,5% se ejecuta por ruido de mercado, y
        tiene que seguir bloqueado.
        """
        assert por_debajo_del_minimo(0.014, 0.015)
        assert por_debajo_del_minimo(3.9, 4.0)

    def test_el_techo_tolera_el_redondeo_y_no_mas(self) -> None:
        assert not por_encima_del_maximo(0.08000000000000002, 0.08)
        assert por_encima_del_maximo(0.081, 0.08)

    def test_la_tolerancia_es_economicamente_despreciable(self) -> None:
        """Un stop un 0,01% por debajo del mínimo NO pasa.

        Fija el orden de magnitud: si alguien subiera la tolerancia a algo que
        sí afloja el límite, esta prueba se pone roja.
        """
        assert por_debajo_del_minimo(0.015 * (1 - 0.0001), 0.015)


class TestElGeneradorYElValidadorSeEntienden:
    """La prueba que habría cazado el defecto antes de producción."""

    @pytest.fixture
    def limites(self, config: Any) -> dict:
        """Los límites vigentes de la configuración de riesgo."""
        return config.risk["stop_and_target"]

    def test_ningun_nivel_generado_se_rechaza_a_si_mismo(
        self, risk_manager: Any, limites: dict
    ) -> None:
        """Barre precios y ATR reales: cero rechazos por niveles inválidos.

        Los niveles mecánicos se construyen PARA pasar este validador. Que uno
        de cada dos no pasara es la definición de un sistema que se contradice.
        """
        minimo = float(limites["min_stop_distance_pct"])
        maximo = float(limites["max_stop_distance_pct"])
        ratio = float(limites["min_risk_reward_ratio"])
        multiplo = float(limites["atr_stop_multiple"])

        rechazos = []
        for paso in range(2_000):
            precio = 7.13 + paso * 0.37
            for atr in (0.0005, 0.01, precio * 0.02, precio * 0.5):
                stop, target = calcular_niveles_mecanicos(
                    precio, atr, multiplo, minimo, maximo, ratio
                )
                veredicto = risk_manager.validar_niveles(
                    precio_entrada=precio, stop_loss=stop, profit_target=target
                )
                if veredicto.motivo_codigo == MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value:
                    rechazos.append((precio, atr, stop, target, veredicto.motivo))

        assert not rechazos, (
            f"{len(rechazos)} de los niveles generados fueron rechazados por el propio "
            f"validador. Primero: {rechazos[0]}"
        )

    def test_el_ratio_reconstruido_sigue_siendo_el_configurado(
        self, risk_manager: Any, limites: dict
    ) -> None:
        """Pasar la validación no basta: el ratio tiene que ser el que rige."""
        esperado = float(limites["min_risk_reward_ratio"])

        for paso in range(500):
            precio = 11.9 + paso * 1.7
            stop, target = calcular_niveles_mecanicos(
                precio,
                precio * 0.01,
                float(limites["atr_stop_multiple"]),
                float(limites["min_stop_distance_pct"]),
                float(limites["max_stop_distance_pct"]),
                esperado,
            )
            veredicto = risk_manager.validar_niveles(
                precio_entrada=precio, stop_loss=stop, profit_target=target
            )
            assert veredicto.permitido, veredicto.motivo
            assert veredicto.relacion_riesgo_beneficio == pytest.approx(esperado, rel=1e-6)


class TestElCaminoRealTambienEstabaAfectado:
    """El defecto no era exclusivo del panorama."""

    def test_un_ratio_de_exactamente_cuatro_se_acepta(self, risk_manager: Any) -> None:
        """El prompt pide ratio >= 4.0, así que Claude apunta a 4.0 exacto.

        Con niveles redondeados a centavos, el ratio reconstruido cae a
        3.9999999... y la recomendación se rechazaba con un mensaje que nadie
        leería como un fallo: "es 4.00, por debajo del mínimo exigido (4.00)".
        """
        # 120.00 de entrada, stop a 115.00 (4,17%), target a 140.00: ratio 4.0.
        veredicto = risk_manager.validar_niveles(
            precio_entrada=120.0, stop_loss=115.0, profit_target=140.0
        )

        assert veredicto.permitido, veredicto.motivo
        assert veredicto.relacion_riesgo_beneficio == pytest.approx(4.0)

    def test_un_ratio_por_debajo_de_cuatro_sigue_rechazado(
        self, risk_manager: Any
    ) -> None:
        """La puerta sigue cerrada para lo que de verdad no cumple."""
        veredicto = risk_manager.validar_niveles(
            precio_entrada=120.0, stop_loss=115.0, profit_target=135.0
        )

        assert not veredicto.permitido
        assert veredicto.motivo_codigo == MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value
