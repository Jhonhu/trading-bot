"""Protección contra la regla PDT (Pattern Day Trader), con doble capa.

Qué es la regla PDT
-------------------
La FINRA clasifica como *Pattern Day Trader* a quien ejecuta 4 o más day
trades en una ventana rodante de 5 días hábiles, en una cuenta de margen con
menos de $25,000 USD. Caer en esa clasificación con la cuenta por debajo del
umbral congela la capacidad de operar durante 90 días o hasta reponer capital.

Un *day trade* es abrir y cerrar la misma posición el **mismo día de mercado**.

Por qué importa en un bot de swing trading
------------------------------------------
En operación normal este bot mantiene posiciones varios días, así que nunca
debería acercarse al límite. Pero hay un caso realista: se entra por la mañana
y el stop-loss se ejecuta esa misma tarde. Eso es un day trade completo, y el
bot no lo decidió — lo decidió el mercado.

Por eso el checker existe: no para el uso normal, sino para el caso en que una
racha de stops del mismo día acumule day trades sin que nadie lo esté contando.

Doble capa
----------
* **Capa 1 (interna):** contador propio calculado sobre el ``trade_journal``.
  No depende de que IB reporte nada.
* **Capa 2 (IB):** el campo ``DayTradesRemaining`` que reporta la propia cuenta.

Si **cualquiera** de las dos capas dice que no se puede, no se puede. Nunca se
usa una para "corregir" a la otra hacia arriba.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, Optional

from src.broker.ib_integration import ResumenCuenta
from src.compliance.trade_journal import TradeJournal
from src.logger_config import get_logger
from src.timeutils import dias_habiles_hacia_atras

logger = get_logger(__name__)


@dataclass
class ResultadoPDT:
    """Veredicto del checker de PDT.

    Attributes:
        permitido: ``True`` si se puede abrir una posición nueva.
        motivo: Explicación legible del veredicto.
        day_trades_internos: Day trades contados por el bot en la ventana.
        day_trades_restantes_ib: Valor reportado por IB (``-1`` = sin límite).
        aplica_regla: ``False`` si la cuenta supera el umbral de $25,000 y la
            regla no la afecta.
        patrimonio_liquido: Patrimonio usado para decidir si aplica la regla.
        capa_que_bloqueo: ``"interna"``, ``"ib"`` o ``""`` si no hubo bloqueo.
    """

    permitido: bool
    motivo: str
    day_trades_internos: int = 0
    day_trades_restantes_ib: int = -1
    aplica_regla: bool = True
    patrimonio_liquido: float = 0.0
    capa_que_bloqueo: str = ""

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el resultado para el journal o Telegram.

        Returns:
            Diccionario con los campos del veredicto.
        """
        return {
            "permitido": self.permitido,
            "motivo": self.motivo,
            "day_trades_internos": self.day_trades_internos,
            "day_trades_restantes_ib": self.day_trades_restantes_ib,
            "aplica_regla": self.aplica_regla,
            "capa_que_bloqueo": self.capa_que_bloqueo,
        }


class PDTChecker:
    """Verifica que abrir una posición no viole la regla PDT.

    Attributes:
        journal: Bitácora de operaciones (fuente de la capa 1).
        config_pdt: Sección ``pdt`` de risk_config.yaml.
    """

    def __init__(self, journal: TradeJournal, config_pdt: Dict[str, Any]) -> None:
        """Inicializa el checker.

        Args:
            journal: Bitácora de operaciones.
            config_pdt: Sección ``pdt`` de config/risk_config.yaml.
        """
        self.journal = journal
        self.config_pdt = config_pdt

    @property
    def umbral_patrimonio(self) -> float:
        """Patrimonio a partir del cual la regla PDT deja de aplicar."""
        return float(self.config_pdt.get("equity_threshold_usd", 25000))

    @property
    def bloquear_en(self) -> int:
        """Número de day trades en la ventana que dispara el bloqueo.

        Es 2 por defecto, no 3: se bloquea con un margen de seguridad, sin
        esperar a rozar el límite regulatorio real.
        """
        return int(self.config_pdt.get("block_at_day_trades", 2))

    @property
    def dias_ventana(self) -> int:
        """Tamaño de la ventana rodante, en días hábiles."""
        return int(self.config_pdt.get("rolling_window_business_days", 5))

    def contar_day_trades_internos(self, fecha_referencia: date) -> int:
        """Cuenta los day trades del bot en la ventana rodante (capa 1).

        Args:
            fecha_referencia: Día de mercado actual.

        Returns:
            Número de day trades registrados en la ventana.
        """
        ventana = dias_habiles_hacia_atras(fecha_referencia, self.dias_ventana)
        return self.journal.day_trades_en_fechas(ventana)

    def verificar(
        self,
        fecha_mercado: date,
        resumen_cuenta: Optional[ResumenCuenta],
    ) -> ResultadoPDT:
        """Decide si se puede abrir una posición nueva sin riesgo de PDT.

        Args:
            fecha_mercado: Día de mercado actual.
            resumen_cuenta: Cifras de la cuenta. Si es ``None`` (no se pudo
                consultar IB), se bloquea por precaución: sin saber el
                patrimonio no se puede saber si la regla aplica.

        Returns:
            El veredicto del checker.
        """
        if resumen_cuenta is None:
            return ResultadoPDT(
                permitido=False,
                motivo=(
                    "No se pudo consultar el estado de la cuenta en IB. Sin conocer el "
                    "patrimonio líquido no se puede determinar si la regla PDT aplica, "
                    "así que se bloquea por precaución."
                ),
                capa_que_bloqueo="interna",
            )

        internos = self.contar_day_trades_internos(fecha_mercado)
        restantes_ib = resumen_cuenta.day_trades_restantes
        patrimonio = resumen_cuenta.patrimonio_liquido

        # --- ¿Aplica siquiera la regla? -------------------------------------
        if patrimonio >= self.umbral_patrimonio:
            return ResultadoPDT(
                permitido=True,
                motivo=(
                    f"La regla PDT no aplica: el patrimonio líquido "
                    f"(${patrimonio:,.2f}) supera el umbral de "
                    f"${self.umbral_patrimonio:,.2f}."
                ),
                day_trades_internos=internos,
                day_trades_restantes_ib=restantes_ib,
                aplica_regla=False,
                patrimonio_liquido=patrimonio,
            )

        # --- Capa 1: contador interno ---------------------------------------
        if self.config_pdt.get("use_internal_counter", True) and internos >= self.bloquear_en:
            return ResultadoPDT(
                permitido=False,
                motivo=(
                    f"Bloqueo PDT (capa interna): el bot registra {internos} day trade(s) en "
                    f"los últimos {self.dias_ventana} días hábiles, y el umbral de seguridad "
                    f"es {self.bloquear_en}. Con un patrimonio de ${patrimonio:,.2f} (por "
                    f"debajo de ${self.umbral_patrimonio:,.2f}), un day trade más podría "
                    f"acercarte a la clasificación de Pattern Day Trader."
                ),
                day_trades_internos=internos,
                day_trades_restantes_ib=restantes_ib,
                patrimonio_liquido=patrimonio,
                capa_que_bloqueo="interna",
            )

        # --- Capa 2: valor reportado por IB ---------------------------------
        # restantes_ib == -1 significa "sin límite" (cuenta sobre el umbral) y
        # no se interpreta como bloqueo.
        if (
            self.config_pdt.get("use_ib_reported_counter", True)
            and restantes_ib >= 0
            and restantes_ib <= 1
        ):
            return ResultadoPDT(
                permitido=False,
                motivo=(
                    f"Bloqueo PDT (capa IB): Interactive Brokers reporta "
                    f"DayTradesRemaining={restantes_ib}. Se bloquea al quedar 1 o menos "
                    f"para conservar margen ante un stop-loss que se ejecute el mismo día "
                    f"de la entrada."
                ),
                day_trades_internos=internos,
                day_trades_restantes_ib=restantes_ib,
                patrimonio_liquido=patrimonio,
                capa_que_bloqueo="ib",
            )

        return ResultadoPDT(
            permitido=True,
            motivo=(
                f"PDT OK: {internos} day trade(s) internos en la ventana de "
                f"{self.dias_ventana} días hábiles; IB reporta {restantes_ib} restantes."
            ),
            day_trades_internos=internos,
            day_trades_restantes_ib=restantes_ib,
            patrimonio_liquido=patrimonio,
        )

    def cerrar_seria_day_trade(self, fecha_apertura: date, fecha_actual: date) -> bool:
        """Indica si cerrar hoy una posición contaría como day trade.

        Se usa al registrar un cierre, para marcar correctamente el evento en
        la bitácora y alimentar la capa 1.

        Args:
            fecha_apertura: Día de mercado en que se abrió la posición.
            fecha_actual: Día de mercado del cierre.

        Returns:
            ``True`` si apertura y cierre caen el mismo día de mercado.
        """
        return fecha_apertura == fecha_actual
