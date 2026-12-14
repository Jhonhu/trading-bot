"""Protecciones psicológicas del trading.

Este módulo no analiza el mercado: analiza el **comportamiento del sistema y
del usuario**. Existe porque las estadísticas de swing trading no fallan por
malos indicadores, fallan por sobretrading, por *revenge trading* tras una
pérdida, y por perseguir movimientos que ya ocurrieron (FOMO).

Un bot con aprobación manual es especialmente vulnerable a esto: el usuario
recibe una recomendación en Telegram justo cuando emocionalmente está peor
preparado para juzgarla (acaba de perder dinero, o acaba de ganar y se siente
invencible). Los bloqueos de aquí son, en la práctica, protecciones contra el
propio usuario en sus peores momentos — y por eso son automáticos y no
negociables desde Telegram.

Todos los bloqueos son **temporales**: nunca detienen el sistema para siempre,
solo imponen una pausa hasta que el sesgo emocional se disipe.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from src.compliance.trade_journal import TradeJournal
from src.logger_config import get_logger
from src.timeutils import ahora_utc, formatear_duracion

logger = get_logger(__name__)


@dataclass
class ResultadoPsicologia:
    """Veredicto del checker psicológico.

    Attributes:
        permitido: ``True`` si no hay ningún bloqueo activo.
        motivo: Explicación legible del veredicto.
        bloqueos_activos: Lista de los bloqueos que se dispararon.
        advertencias: Señales que no bloquean pero conviene mencionar.
        trades_hoy: Entradas ejecutadas en el día de mercado actual.
        trades_semana: Entradas ejecutadas en la semana de mercado actual.
        perdidas_consecutivas: Racha de cierres en pérdida.
    """

    permitido: bool
    motivo: str
    bloqueos_activos: List[str] = field(default_factory=list)
    advertencias: List[str] = field(default_factory=list)
    trades_hoy: int = 0
    trades_semana: int = 0
    perdidas_consecutivas: int = 0

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el resultado para el journal o Telegram.

        Returns:
            Diccionario con los campos del veredicto.
        """
        return {
            "permitido": self.permitido,
            "motivo": self.motivo,
            "bloqueos_activos": self.bloqueos_activos,
            "advertencias": self.advertencias,
            "trades_hoy": self.trades_hoy,
            "trades_semana": self.trades_semana,
            "perdidas_consecutivas": self.perdidas_consecutivas,
        }


class PsychologyChecker:
    """Aplica límites de frecuencia y bloqueos emocionales.

    Attributes:
        journal: Bitácora de operaciones.
        config_psico: Sección ``psychology`` de risk_config.yaml.
        zona_mercado: Zona horaria de mercado.
    """

    def __init__(
        self,
        journal: TradeJournal,
        config_psico: Dict[str, Any],
        zona_mercado: ZoneInfo,
    ) -> None:
        """Inicializa el checker.

        Args:
            journal: Bitácora de operaciones.
            config_psico: Sección ``psychology`` de risk_config.yaml.
            zona_mercado: Zona horaria de mercado.
        """
        self.journal = journal
        self.config_psico = config_psico
        self.zona_mercado = zona_mercado

    # ------------------------------------------------------------ auxiliares
    def _inicio_semana_mercado(self, fecha: date) -> date:
        """Devuelve el lunes de la semana de mercado de una fecha.

        Args:
            fecha: Fecha de mercado.

        Returns:
            El lunes correspondiente.
        """
        return fecha - timedelta(days=fecha.weekday())

    # -------------------------------------------------------------- chequeos
    def verificar(
        self,
        simbolo: str,
        fecha_mercado: date,
        precio_actual: Optional[float] = None,
        cierre_previo: Optional[float] = None,
        volumen_actual: Optional[float] = None,
        volumen_promedio: Optional[float] = None,
        momento: Optional[datetime] = None,
    ) -> ResultadoPsicologia:
        """Evalúa todos los bloqueos psicológicos antes de una entrada nueva.

        Args:
            simbolo: Ticker que se pretende operar.
            fecha_mercado: Día de mercado actual.
            precio_actual: Precio actual, para detectar FOMO.
            cierre_previo: Cierre del día anterior, para detectar FOMO.
            volumen_actual: Volumen del día, para detectar spike.
            volumen_promedio: Volumen promedio, para comparar.
            momento: Instante actual. Por defecto, ahora.

        Returns:
            El veredicto con todos los bloqueos y advertencias detectados.
        """
        instante = momento or ahora_utc()
        bloqueos: List[str] = []
        advertencias: List[str] = []

        trades_hoy = self.journal.trades_en_dia(fecha_mercado)
        inicio_semana = self._inicio_semana_mercado(fecha_mercado)
        trades_semana = self.journal.trades_en_rango(inicio_semana, fecha_mercado)
        racha_perdidas = self.journal.perdidas_consecutivas()

        # --- Límite diario de operaciones -----------------------------------
        max_dia = int(self.config_psico.get("max_trades_per_day", 2))
        if trades_hoy >= max_dia:
            bloqueos.append(
                f"Límite diario alcanzado: ya se ejecutaron {trades_hoy} entrada(s) hoy "
                f"(máximo {max_dia}). Más operaciones en un mismo día dejan de ser swing "
                f"trading y se convierten en sobretrading."
            )

        # --- Límite semanal de operaciones ----------------------------------
        max_semana = int(self.config_psico.get("max_trades_per_week", 5))
        if trades_semana >= max_semana:
            bloqueos.append(
                f"Límite semanal alcanzado: {trades_semana} entrada(s) esta semana "
                f"(máximo {max_semana})."
            )

        # --- Bloqueo tras pérdida (revenge trading) -------------------------
        ultimo_cierre = self.journal.ultimo_cierre()
        momento_ultimo = self.journal.momento_ultimo_cierre()

        if ultimo_cierre is not None and momento_ultimo is not None:
            transcurrido = instante - momento_ultimo

            if ultimo_cierre.pnl_realizado < 0:
                espera = timedelta(minutes=int(self.config_psico.get("block_minutes_after_loss", 120)))
                if transcurrido < espera:
                    restante = espera - transcurrido
                    bloqueos.append(
                        f"Bloqueo por pérdida reciente: la última operación cerró en pérdida "
                        f"(${ultimo_cierre.pnl_realizado:,.2f}) hace "
                        f"{formatear_duracion(transcurrido)}. Faltan "
                        f"{formatear_duracion(restante)} de enfriamiento. Esta pausa existe "
                        f"para evitar el 'revenge trading': entrar de inmediato buscando "
                        f"recuperar, que estadísticamente empeora el resultado."
                    )
            elif ultimo_cierre.pnl_realizado > 0:
                espera = timedelta(minutes=int(self.config_psico.get("block_minutes_after_win", 60)))
                if transcurrido < espera:
                    restante = espera - transcurrido
                    bloqueos.append(
                        f"Bloqueo por ganancia reciente: la última operación cerró en ganancia "
                        f"(${ultimo_cierre.pnl_realizado:,.2f}) hace "
                        f"{formatear_duracion(transcurrido)}. Faltan "
                        f"{formatear_duracion(restante)}. Esta pausa contrarresta el exceso de "
                        f"confianza inmediato tras un acierto."
                    )

        # --- FOMO: el precio ya se movió mucho ------------------------------
        umbral_fomo = float(self.config_psico.get("fomo_price_surge_pct", 5.0))
        if precio_actual and cierre_previo and cierre_previo > 0:
            variacion = (precio_actual - cierre_previo) / cierre_previo * 100
            if variacion >= umbral_fomo:
                bloqueos.append(
                    f"Bloqueo por FOMO: {simbolo} ya subió {variacion:.1f}% respecto al cierre "
                    f"previo (umbral: {umbral_fomo:.1f}%). Entrar aquí es perseguir un "
                    f"movimiento que ya ocurrió, con el stop-loss necesariamente más lejos y "
                    f"por lo tanto peor relación riesgo/beneficio."
                )
            elif variacion <= -umbral_fomo:
                advertencias.append(
                    f"{simbolo} cayó {abs(variacion):.1f}% respecto al cierre previo. No es un "
                    f"bloqueo, pero verifica que no haya una noticia negativa detrás antes de "
                    f"aprobar."
                )

        # --- Spike de volumen -----------------------------------------------
        multiplicador = float(self.config_psico.get("fomo_volume_spike_multiplier", 3.0))
        if volumen_actual and volumen_promedio and volumen_promedio > 0:
            ratio = volumen_actual / volumen_promedio
            if ratio >= multiplicador:
                advertencias.append(
                    f"Volumen {ratio:.1f}x por encima del promedio en {simbolo}. Suele indicar "
                    f"una noticia o un evento; revisa el contexto antes de aprobar."
                )

        # --- Racha de pérdidas ------------------------------------------------
        umbral_racha = int(self.config_psico.get("consecutive_losses_alert", 3))
        if racha_perdidas >= umbral_racha:
            advertencias.append(
                f"Racha de {racha_perdidas} pérdidas consecutivas. No bloquea la operación, "
                f"pero vale la pena revisar si las condiciones de mercado cambiaron respecto "
                f"a lo que asume la estrategia."
            )

        permitido = not bloqueos
        if permitido:
            motivo = (
                f"Sin bloqueos psicológicos. Trades hoy: {trades_hoy}/{max_dia}, "
                f"esta semana: {trades_semana}/{max_semana}."
            )
        else:
            motivo = " | ".join(bloqueos)
            logger.warning("Psicología bloqueó la entrada de %s: %s", simbolo, motivo)

        return ResultadoPsicologia(
            permitido=permitido,
            motivo=motivo,
            bloqueos_activos=bloqueos,
            advertencias=advertencias,
            trades_hoy=trades_hoy,
            trades_semana=trades_semana,
            perdidas_consecutivas=racha_perdidas,
        )
