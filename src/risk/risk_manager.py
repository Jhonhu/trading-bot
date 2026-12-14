"""Gestión de riesgo: tamaño de posición, límites de pérdida y freno de gasto.

Este módulo responde a tres preguntas, en este orden:

1. **¿Se puede operar en absoluto?** Si se tocó el límite de pérdida diaria,
   mensual o de drawdown, la respuesta es no — y además se activa el **mismo
   estado ``pausado_manual`` que el comando /pausar**, nunca una máquina de
   estados paralela. Esa unificación es un requisito duro: garantiza que el
   comportamiento resultante (cancelar órdenes working, bloquear ``/execute``,
   mantener el monitoreo de posiciones abiertas) sea idéntico venga de donde
   venga la pausa.

2. **¿Se puede operar ESTE símbolo?** Si ya hay una posición abierta, no. Apilar
   una segunda entrada rompería el límite de ``risk_per_trade`` en silencio:
   dos entradas del 2% sobre NVDA no son dos trades independientes, son un
   solo trade del 4% con el mismo factor de riesgo detrás.

3. **¿De qué tamaño?** A partir de la distancia al stop-loss y del 2% de
   patrimonio que se está dispuesto a perder.

Además administra el **freno de gasto de Claude API**, con degradación
progresiva en vez de un simple aviso: al 95% se fuerza Haiku, al 100% se corta
toda llamada. El bot sigue protegiendo posiciones con stop-loss y profit target
mecánicos, que nunca han dependido de Claude.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.broker.ib_integration import ResumenCuenta
from src.compliance.trade_journal import TipoEvento, TradeJournal
from src.logger_config import get_logger
from src.timeutils import a_iso_utc, ahora_utc, desde_iso_utc

logger = get_logger(__name__)

# Origen de una llamada a Claude, para el sub-contador de consultas manuales.
# Es una constante y no un literal suelto porque el valor viaja entre
# `ClaudeAnalyzer` y `RiskManager`: un typo en cualquiera de los dos lados
# dejaría el sub-presupuesto sin acumular nada y el tope no frenaría nunca.
ORIGEN_TRADING = "trading"
ORIGEN_CONSULTA_MANUAL = "consulta_manual"

# Tolerancia relativa al comparar distancias y ratios contra sus límites.
#
# MEDIDO el 30/09/2026, y el motivo es aritmético, no una concesión de riesgo.
# Cuando unos niveles se construyen para caer EXACTAMENTE en el borde de la
# banda, el validador los reconstruye por otro camino —`(precio - stop) /
# precio`— y en coma flotante binaria eso no devuelve el mismo número:
#
#     (p * 0.015) / p  ->  0.014999999999999966   <  0.015   -> rechazado
#     (d * 4.0) / d    ->  3.999999999999988      <  4.0     -> rechazado
#
# Sobre 200.000 precios, el 49,5% fallaba el suelo del stop y el 37,5% el ratio.
# En producción eso hizo que el panorama rechazara sus PROPIOS niveles de forma
# intermitente, y el mensaje resultante era absurdo: "La relación es 4.00, por
# debajo del mínimo exigido (4.00)".
#
# 1e-9 relativo sobre un stop del 1,5% en una acción de $200 son tres
# milmillonésimas de dólar. No afloja ningún límite en términos económicos; lo
# que hace es dejar de rechazar valores que YA cumplen el límite.
TOLERANCIA_RELATIVA_NIVELES = 1e-9


def por_debajo_del_minimo(valor: float, minimo: float) -> bool:
    """``True`` si ``valor`` incumple ``minimo`` de verdad, no por redondeo.

    Args:
        valor: Valor medido.
        minimo: Límite inferior exigido.

    Returns:
        ``True`` si está por debajo del mínimo más allá de la tolerancia.
    """
    return valor < minimo * (1.0 - TOLERANCIA_RELATIVA_NIVELES)


def por_encima_del_maximo(valor: float, maximo: float) -> bool:
    """``True`` si ``valor`` incumple ``maximo`` de verdad, no por redondeo.

    Args:
        valor: Valor medido.
        maximo: Límite superior admisible.

    Returns:
        ``True`` si está por encima del máximo más allá de la tolerancia.
    """
    return valor > maximo * (1.0 + TOLERANCIA_RELATIVA_NIVELES)


class ModoGastoIA(str, Enum):
    """Estado del presupuesto mensual de Claude API.

    * ``NORMAL``: se puede usar Opus y Haiku con normalidad.
    * ``ALERTA``: se avisó al usuario, pero no cambia el comportamiento.
    * ``DEGRADADO``: solo Haiku. Nunca se escala a Opus, aunque el filtro local
      detecte ambigüedad.
    * ``CORTADO``: ninguna llamada a Claude. El bot sigue operando con
      stop-loss y profit target mecánicos.
    """

    NORMAL = "normal"
    ALERTA = "alerta"
    DEGRADADO = "degradado"
    CORTADO = "cortado"


class MotivoBloqueoRiesgo(str, Enum):
    """Por qué el gestor de riesgo bloqueó una operación."""

    NINGUNO = "ninguno"
    PERDIDA_DIARIA = "perdida_diaria"
    PERDIDA_MENSUAL = "perdida_mensual"
    DRAWDOWN = "drawdown"
    POSICION_YA_ABIERTA = "posicion_ya_abierta"
    SIN_DATOS_CUENTA = "sin_datos_cuenta"
    SIN_DATOS_POSICIONES = "sin_datos_posiciones"
    TAMANO_INVALIDO = "tamano_invalido"
    NIVELES_INVALIDOS = "niveles_invalidos"
    CAPITAL_INSUFICIENTE = "capital_insuficiente"
    TOPE_POSICIONES_SIMULTANEAS = "tope_posiciones_simultaneas"


@dataclass
class ResultadoRiesgo:
    """Veredicto del gestor de riesgo para una entrada propuesta.

    Attributes:
        permitido: ``True`` si la entrada puede proceder.
        motivo: Explicación legible.
        motivo_codigo: Código de máquina del bloqueo.
        cantidad: Acciones a comprar. Cero si no se permite.
        riesgo_por_accion: Distancia en dólares entre entrada y stop.
        riesgo_total_usd: Pérdida esperada si se ejecuta el stop.
        riesgo_pct_patrimonio: Ese riesgo como fracción del patrimonio.
        capital_comprometido: Dinero que se invierte en la posición.
        relacion_riesgo_beneficio: (target − entrada) / (entrada − stop).
        advertencias: Señales que no bloquean pero conviene mencionar.
    """

    permitido: bool
    motivo: str
    motivo_codigo: str = MotivoBloqueoRiesgo.NINGUNO.value
    cantidad: int = 0
    riesgo_por_accion: float = 0.0
    riesgo_total_usd: float = 0.0
    riesgo_pct_patrimonio: float = 0.0
    capital_comprometido: float = 0.0
    relacion_riesgo_beneficio: float = 0.0
    advertencias: List[str] = field(default_factory=list)

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el resultado para el journal o Telegram.

        Returns:
            Diccionario con los campos del veredicto.
        """
        return {
            "permitido": self.permitido,
            "motivo": self.motivo,
            "motivo_codigo": self.motivo_codigo,
            "cantidad": self.cantidad,
            "riesgo_total_usd": round(self.riesgo_total_usd, 2),
            "riesgo_pct_patrimonio": round(self.riesgo_pct_patrimonio, 4),
            "capital_comprometido": round(self.capital_comprometido, 2),
            "relacion_riesgo_beneficio": round(self.relacion_riesgo_beneficio, 2),
            "advertencias": self.advertencias,
        }


@dataclass
class EstadoLimites:
    """Situación actual respecto a los tres límites de pérdida.

    Attributes:
        patrimonio_liquido: Patrimonio actual.
        pico_historico: Máximo histórico del patrimonio, para el drawdown.
        pnl_dia: P&L realizado del día de mercado actual.
        pnl_mes: P&L realizado del mes en curso.
        drawdown_actual: Caída desde el pico, como fracción.
        limite_diario_tocado: ``True`` si se superó ``max_daily_loss``.
        limite_mensual_tocado: ``True`` si se superó ``max_monthly_loss``.
        drawdown_tocado: ``True`` si se superó ``max_drawdown``.
    """

    patrimonio_liquido: float
    pico_historico: float
    pnl_dia: float
    pnl_mes: float
    drawdown_actual: float
    limite_diario_tocado: bool
    limite_mensual_tocado: bool
    drawdown_tocado: bool

    @property
    def algun_limite_tocado(self) -> bool:
        """``True`` si cualquiera de los tres límites se alcanzó."""
        return self.limite_diario_tocado or self.limite_mensual_tocado or self.drawdown_tocado


@dataclass
class EstadoGastoIA:
    """Situación del presupuesto mensual de Claude API.

    Attributes:
        mes: Mes de facturación en formato ``YYYY-MM``.
        gastado_usd: Gasto acumulado estimado.
        limite_usd: Presupuesto mensual configurado.
        porcentaje: Porcentaje consumido.
        modo: Estado resultante (:class:`ModoGastoIA`).
        llamadas: Número de llamadas hechas este mes.
    """

    mes: str
    gastado_usd: float
    limite_usd: float
    porcentaje: float
    modo: str
    llamadas: int = 0


@dataclass
class EstadoConsultasManuales:
    """Situación del sub-presupuesto de consultas manuales por Telegram.

    Existe separado del presupuesto global por una razón concreta: el contador
    de gasto es uno y su estado **degrada el camino de trading**. Al 95% el bot
    deja de usar Opus y al 100% deja de llamar, así que unas cuantas preguntas
    curiosas podrían hacer que el ciclo del lunes decidiera con Haiku sin que
    apareciera ningún error en el log.

    Attributes:
        mes: Mes de facturación en formato ``YYYY-MM``.
        dia: Día local de mercado en formato ``YYYY-MM-DD``.
        gastado_usd: Gasto acumulado del mes en consultas manuales.
        limite_usd: Sub-presupuesto mensual configurado.
        consultas_mes: Consultas hechas este mes.
        consultas_hoy: Consultas hechas hoy.
        limite_diario: Tope de consultas por día.
        segundos_desde_ultima: Cuánto pasó desde la última. ``None`` si no hay.
        enfriamiento_segundos: Espera mínima configurada entre consultas.
    """

    mes: str
    dia: str
    gastado_usd: float
    limite_usd: float
    consultas_mes: int = 0
    consultas_hoy: int = 0
    limite_diario: int = 10
    segundos_desde_ultima: Optional[float] = None
    enfriamiento_segundos: float = 60.0

    @property
    def restante_usd(self) -> float:
        """Cuánto queda del sub-presupuesto, nunca negativo."""
        return max(0.0, self.limite_usd - self.gastado_usd)

    @property
    def porcentaje(self) -> float:
        """Porcentaje consumido del sub-presupuesto."""
        return (self.gastado_usd / self.limite_usd * 100) if self.limite_usd > 0 else 0.0

    @property
    def consultas_restantes_hoy(self) -> int:
        """Cuántas consultas quedan hoy, nunca negativo."""
        return max(0, self.limite_diario - self.consultas_hoy)

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa el estado para la bitácora y para Telegram.

        Returns:
            Diccionario con las cifras redondeadas.
        """
        return {
            "mes": self.mes,
            "dia": self.dia,
            "gastado_usd": round(self.gastado_usd, 4),
            "limite_usd": self.limite_usd,
            "restante_usd": round(self.restante_usd, 4),
            "porcentaje": round(self.porcentaje, 1),
            "consultas_mes": self.consultas_mes,
            "consultas_hoy": self.consultas_hoy,
            "limite_diario": self.limite_diario,
            "consultas_restantes_hoy": self.consultas_restantes_hoy,
        }


class RiskManager:
    """Gestor central de riesgo.

    Attributes:
        config_riesgo: Contenido completo de config/risk_config.yaml.
        config_ia: Sección ``claude_api`` de config.yaml.
        journal: Bitácora de operaciones.
        ruta_gasto: Archivo donde se acumula el gasto de Claude API.
    """

    def __init__(
        self,
        config_riesgo: Dict[str, Any],
        config_ia: Dict[str, Any],
        journal: TradeJournal,
        ruta_gasto: Path,
        config_broker: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Inicializa el gestor de riesgo.

        Args:
            config_riesgo: Contenido de config/risk_config.yaml.
            config_ia: Sección ``claude_api`` de config.yaml.
            journal: Bitácora de operaciones.
            ruta_gasto: Ruta al archivo de acumulado de gasto de IA.
            config_broker: Sección ``interactive_brokers`` de config.yaml, de
                donde sale el margen del límite de entrada. Es opcional y su
                ausencia NO desactiva la protección: sin ella se usa el margen
                amplio por omisión, así que olvidarse de cablearla deja el
                sistema más conservador, nunca más expuesto.
        """
        self.config_riesgo = config_riesgo
        self.config_ia = config_ia
        self.journal = journal
        # Vacio por omision, y la lectura del margen cae al valor AMPLIO:
        # olvidarse de cablear esto deja el sistema mas conservador.
        self._config_broker: Dict[str, Any] = config_broker or {}
        self.ruta_gasto = ruta_gasto
        self.ruta_gasto.parent.mkdir(parents=True, exist_ok=True)

        # Callback que activa "pausado_manual". Lo inyecta TradeController con
        # EXACTAMENTE la misma función que usa el comando /pausar de Telegram.
        # Ese es el mecanismo de unificación: risk_manager no sabe cómo pausar,
        # solo sabe pedirlo.
        self._activar_pausa_manual: Optional[Callable[[str, Dict[str, Any]], None]] = None

    def registrar_activador_de_pausa(
        self, callback: Callable[[str, Dict[str, Any]], None]
    ) -> None:
        """Inyecta la función que activa ``pausado_manual``.

        Args:
            callback: Recibe ``(motivo, detalle)``. Debe ser la MISMA función
                que ejecuta el comando ``/pausar``, no una variante. Si fueran
                dos implementaciones distintas, tocar un límite de riesgo
                produciría un comportamiento sutilmente diferente al del kill
                switch manual, que es justo lo que se quiere evitar.
        """
        self._activar_pausa_manual = callback

    # ------------------------------------------------------- límites pérdida
    @property
    def limites(self) -> Dict[str, Any]:
        """Sección ``limits`` de risk_config.yaml."""
        return self.config_riesgo["limits"]

    def _leer_pico_historico(self, patrimonio_actual: float) -> float:
        """Lee (y actualiza) el pico histórico del patrimonio.

        El drawdown se mide desde el máximo alcanzado, no desde el capital
        inicial: eso es lo que refleja cuánto se ha devuelto de lo ganado.

        Args:
            patrimonio_actual: Patrimonio líquido de ahora.

        Returns:
            El pico histórico, ya actualizado si el patrimonio actual lo supera.
        """
        datos = self._leer_archivo_gasto()
        pico = float(datos.get("pico_patrimonio", 0.0))

        if patrimonio_actual > pico:
            pico = patrimonio_actual
            datos["pico_patrimonio"] = pico
            self._escribir_archivo_gasto(datos)

        return pico

    def pico_patrimonio(self) -> float:
        """Devuelve el pico histórico de patrimonio registrado.

        Returns:
            El máximo alcanzado, o ``0.0`` si todavía no se ha registrado
            ninguno. Se usa en el reporte semanal para calcular el drawdown sin
            tener que tocar el archivo de estado directamente.
        """
        return float(self._leer_archivo_gasto().get("pico_patrimonio", 0.0))

    def evaluar_limites(
        self,
        resumen_cuenta: ResumenCuenta,
        fecha_mercado: date,
    ) -> EstadoLimites:
        """Calcula la situación actual respecto a los tres límites de pérdida.

        Args:
            resumen_cuenta: Cifras de la cuenta.
            fecha_mercado: Día de mercado actual.

        Returns:
            El estado de los límites, sin efectos secundarios.
        """
        patrimonio = resumen_cuenta.patrimonio_liquido
        pico = self._leer_pico_historico(patrimonio)

        pnl_dia = self.journal.pnl_realizado_dia(fecha_mercado)
        pnl_mes = self.journal.pnl_realizado_mes(fecha_mercado.year, fecha_mercado.month)

        # El P&L no realizado cuenta para la pérdida del día: una posición que
        # va perdiendo un 4% es capital realmente en riesgo ahora mismo, no
        # una pérdida hipotética.
        pnl_dia_total = pnl_dia + resumen_cuenta.pnl_no_realizado

        drawdown = (pico - patrimonio) / pico if pico > 0 else 0.0

        # Sin valor por omisión: `config.py` no arranca sin ellos (M-69).
        max_dia = float(self.limites["max_daily_loss"])
        max_mes = float(self.limites["max_monthly_loss"])
        max_dd = float(self.limites["max_drawdown"])

        return EstadoLimites(
            patrimonio_liquido=patrimonio,
            pico_historico=pico,
            pnl_dia=pnl_dia_total,
            pnl_mes=pnl_mes,
            drawdown_actual=drawdown,
            limite_diario_tocado=(pnl_dia_total < 0 and abs(pnl_dia_total) / patrimonio >= max_dia),
            limite_mensual_tocado=(pnl_mes < 0 and abs(pnl_mes) / patrimonio >= max_mes),
            drawdown_tocado=(drawdown >= max_dd),
        )

    def aplicar_limites(
        self,
        resumen_cuenta: ResumenCuenta,
        fecha_mercado: date,
    ) -> EstadoLimites:
        """Evalúa los límites y, si alguno se tocó, activa ``pausado_manual``.

        Este es el punto de unificación: no se implementa aquí ninguna pausa
        propia, se invoca el mismo callback que usa ``/pausar``.

        Args:
            resumen_cuenta: Cifras de la cuenta.
            fecha_mercado: Día de mercado actual.

        Returns:
            El estado de los límites evaluado.
        """
        estado = self.evaluar_limites(resumen_cuenta, fecha_mercado)

        if not estado.algun_limite_tocado:
            return estado

        if not self.limites.get("risk_limit_breach_uses_pausado_manual", True):
            # Nunca debería pasar: config.py rechaza esta combinación al
            # arrancar. Se deja el aviso por si alguien edita el YAML en
            # caliente y reinicia sin revisar.
            logger.error(
                "Se tocó un límite de riesgo pero risk_limit_breach_uses_pausado_manual "
                "está en false. No se activará la pausa. Esto es una configuración insegura."
            )
            return estado

        cual, valor, limite = self._limite_tocado(estado)
        motivo = (
            f"Límite de riesgo alcanzado: {cual}. Valor actual: {valor:.2%}, "
            f"límite configurado: {limite:.2%}. Se activó el mismo mecanismo que el "
            f"comando /pausar: no se considerarán entradas nuevas, se cancelan las "
            f"órdenes de entrada en curso y /execute queda bloqueado. El monitoreo y la "
            f"protección de las posiciones ya abiertas siguen funcionando con normalidad. "
            f"Usa /reanudar cuando decidas volver a operar."
        )

        detalle = {
            "limite": cual,
            "valor_actual": round(valor, 4),
            "limite_configurado": round(limite, 4),
            "patrimonio_liquido": round(estado.patrimonio_liquido, 2),
            "pico_historico": round(estado.pico_historico, 2),
            "pnl_dia": round(estado.pnl_dia, 2),
            "pnl_mes": round(estado.pnl_mes, 2),
        }

        logger.critical(motivo)
        self.journal.registrar(
            TipoEvento.BLOQUEO_RIESGO,
            detalle=detalle,
        )

        if self._activar_pausa_manual is not None:
            self._activar_pausa_manual(motivo, detalle)
        else:  # pragma: no cover - error de cableado, no de lógica
            logger.error(
                "Se tocó un límite de riesgo pero no hay activador de pausa registrado. "
                "TradeController debe llamar a registrar_activador_de_pausa() al arrancar."
            )

        return estado

    def _limite_tocado(self, estado: EstadoLimites) -> tuple[str, float, float]:
        """Identifica cuál de los tres límites se tocó, por prioridad.

        El orden de prioridad es drawdown → mensual → diario: si varios se
        tocaron a la vez, se informa el más grave, que es el que describe mejor
        la situación de la cuenta.

        Los umbrales se leen de risk_config.yaml, nunca se escriben a mano
        aquí: un valor duplicado se desincronizaría en cuanto el usuario
        ajustara el archivo, y el mensaje de la alerta mostraría un límite que
        no es el que realmente se aplicó.

        Args:
            estado: Estado de límites ya evaluado.

        Returns:
            Tupla ``(nombre_legible, valor_actual, limite_configurado)``.
        """
        if estado.drawdown_tocado:
            return (
                "drawdown máximo",
                estado.drawdown_actual,
                float(self.limites["max_drawdown"]),
            )
        if estado.limite_mensual_tocado:
            return (
                "pérdida mensual máxima",
                abs(estado.pnl_mes) / estado.patrimonio_liquido,
                float(self.limites["max_monthly_loss"]),
            )
        return (
            "pérdida diaria máxima",
            abs(estado.pnl_dia) / estado.patrimonio_liquido,
            float(self.limites["max_daily_loss"]),
        )

    # ------------------------------------------------- apilamiento posiciones
    def hay_posicion_abierta(
        self,
        simbolo: str,
        posiciones_ib: Dict[str, Any],
        posiciones_manuales: Dict[str, Any],
    ) -> bool:
        """Indica si ya existe una posición abierta en un símbolo.

        Contempla las dos fuentes posibles:

        * las posiciones que reporta IB (NVDA),
        * las posiciones registradas a mano por Telegram (TTWO en el broker secundario, que el
          bot no puede ver por API).

        Args:
            simbolo: Ticker.
            posiciones_ib: Posiciones consultadas a IB.
            posiciones_manuales: Posiciones registradas manualmente.

        Returns:
            ``True`` si hay exposición abierta en ese símbolo.
        """
        if simbolo in posiciones_ib:
            return True
        return simbolo in posiciones_manuales

    def verificar_posiciones_simultaneas(
        self,
        posiciones_ib: Dict[str, Any],
        posiciones_manuales: Dict[str, Any],
    ) -> ResultadoRiesgo:
        """Rechaza una entrada nueva si ya hay demasiadas posiciones abiertas.

        Los frenos de pérdida agregada (diaria, mensual, drawdown) existen, pero
        todos actúan DESPUÉS de la pérdida. Esta puerta actúa antes de tomar la
        exposición, que es el único momento en que se puede evitar.

        Con dos símbolos el tope era casi irrelevante: el bot no tenía con qué
        llenarse. Medido sobre 24 símbolos y 10 años con la configuración actual
        (confluencia 3/5, R:B 4.0), el sistema habría tenido 19 o más posiciones
        abiertas el 53% de los días y las 24 a la vez el 3% — hasta el 48% del
        patrimonio en riesgo simultáneo. El ratio 4.0 alarga el sostenimiento
        (mediana 23 días, p90 122), así que la cartera vive llena.

        Las posiciones manuales cuentan: TTWO en el broker secundario consume riesgo real aunque
        el bot no la ejecute. Un símbolo presente en las dos fuentes cuenta una
        sola vez, porque es una sola posición.

        Args:
            posiciones_ib: Posiciones consultadas a IB.
            posiciones_manuales: Posiciones registradas manualmente.

        Returns:
            Resultado con ``permitido`` y el motivo del bloqueo si aplica.
        """
        # Sin valor por omisión: decía 2 con el YAML en 8 (M-69).
        tope = int(self.config_riesgo["capital"]["max_concurrent_positions"])
        abiertas = set(posiciones_ib) | set(posiciones_manuales)

        if len(abiertas) < tope:
            return ResultadoRiesgo(permitido=True, motivo="")

        return ResultadoRiesgo(
            permitido=False,
            motivo=(
                f"Ya hay {len(abiertas)} posición(es) abierta(s) y el tope de posiciones "
                f"simultáneas es {tope} ({', '.join(sorted(abiertas))}). Cada posición "
                f"arriesga {self.risk_per_trade:.1%} del patrimonio, así que el tope es lo "
                f"que acota el riesgo agregado ANTES de tomarlo. Para abrir otra entrada, "
                f"cierra una posición o sube el tope de forma consciente."
            ),
            motivo_codigo=MotivoBloqueoRiesgo.TOPE_POSICIONES_SIMULTANEAS.value,
        )

    def verificar_apilamiento(
        self,
        simbolo: str,
        posiciones_ib: Dict[str, Any],
        posiciones_manuales: Dict[str, Any],
    ) -> ResultadoRiesgo:
        """Rechaza una entrada nueva si ya hay posición abierta en el símbolo.

        Args:
            simbolo: Ticker.
            posiciones_ib: Posiciones consultadas a IB.
            posiciones_manuales: Posiciones registradas manualmente.

        Returns:
            Un :class:`ResultadoRiesgo` permitido si no hay apilamiento, o
            bloqueado si lo hay.
        """
        if not self.config_riesgo.get("stacking", {}).get("prevent_position_stacking", True):
            # config.py rechaza esta combinación al arrancar; el aviso es por si
            # alguien edita el YAML y reinicia sin revisar.
            logger.error("prevent_position_stacking está desactivado. Configuración insegura.")
            return ResultadoRiesgo(permitido=True, motivo="Prevención de apilamiento desactivada")

        if self.hay_posicion_abierta(simbolo, posiciones_ib, posiciones_manuales):
            fuente = "IB" if simbolo in posiciones_ib else "registro manual"
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"Ya existe una posición abierta en {simbolo} (según {fuente}). No se "
                    f"generará una entrada nueva: apilar una segunda entrada duplicaría la "
                    f"exposición sobre el mismo factor de riesgo y rompería el límite de "
                    f"{self.risk_per_trade:.1%} por operación, que está calculado para una "
                    f"entrada aislada. En su lugar recibirás un informe de ESTADO ACTUAL de "
                    f"la posición."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.POSICION_YA_ABIERTA.value,
            )

        return ResultadoRiesgo(
            permitido=True,
            motivo=f"No hay posición abierta en {simbolo}; se puede evaluar una entrada nueva.",
        )

    # ---------------------------------------------------- tamaño de posición
    @property
    def risk_per_trade(self) -> float:
        """Fracción del patrimonio que se arriesga por operación.

        Sin valor por omisión: `config.py` no arranca si falta (M-66). Antes caía
        a 0.02, cuatro veces lo validado.
        """
        return float(self.config_riesgo["capital"]["risk_per_trade"])

    def validar_niveles_para_proteger(
        self,
        precio_entrada: float,
        stop_loss: Optional[float],
        profit_target: Optional[float],
    ) -> ResultadoRiesgo:
        """Valida unos niveles para PROTEGER una posición que ya está abierta.

        Es una pregunta distinta de la que contesta ``validar_niveles``. Esa
        decide si vale la pena ABRIR, y por eso exige un ratio riesgo/beneficio
        mínimo y una banda de distancia del stop: son criterios de calidad de
        entrada. Aquí la exposición ya está tomada y la única alternativa a unos
        niveles poco atractivos es **ninguna protección**, que es estrictamente
        peor.

        Por eso se comprueba solo lo que impediría que el bracket funcionara:
        que los dos niveles existan y que estén del lado correcto del precio de
        entrada. Un stop por encima de la entrada se ejecutaría al instante —el
        mecanismo del incidente del 11/09/2026— y un target por debajo, igual.

        Lo que deliberadamente NO se comprueba: el ratio riesgo/beneficio ni la
        banda del stop. Negarse a proteger una posición abierta porque su
        relación de recompensa no es atractiva deja capital desnudo por un
        criterio que ya no aplica. El caso que lo destapó: al subir
        ``min_risk_reward_ratio`` a 4.0, una posición llenada a 120.36 en vez de
        los 120.00 de referencia quedó con un ratio real de 3.72 sobre sus
        propios niveles guardados, y la tarea periódica se negaba a recolocarle
        el bracket.

        Esto NO sustituye a la comprobación de frescura de
        ``_restaurar_proteccion``, que mira si el mercado de AHORA ya rebasó el
        stop guardado. Son capas distintas: esta valida la forma de los niveles,
        aquella su vigencia contra el precio actual.

        Args:
            precio_entrada: Precio de entrada real de la posición abierta.
            stop_loss: Nivel de stop guardado.
            profit_target: Nivel de target guardado.

        Returns:
            Resultado con ``permitido`` y la relación riesgo/beneficio, que se
            informa aunque no se exija.
        """
        if precio_entrada <= 0:
            return ResultadoRiesgo(
                permitido=False,
                motivo="El precio de entrada debe ser mayor que cero.",
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        if stop_loss is None or profit_target is None:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    "Faltan stop-loss y/o profit target. Sin ambos niveles no se puede "
                    "construir una orden bracket."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        if stop_loss >= precio_entrada:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"El stop guardado (${stop_loss:.2f}) no está por debajo del precio de "
                    f"entrada (${precio_entrada:.2f}): se ejecutaría de inmediato."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        if profit_target <= precio_entrada:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"El target guardado (${profit_target:.2f}) no está por encima del precio "
                    f"de entrada (${precio_entrada:.2f}): se ejecutaría de inmediato."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        riesgo = precio_entrada - stop_loss
        return ResultadoRiesgo(
            permitido=True,
            motivo="",
            relacion_riesgo_beneficio=(profit_target - precio_entrada) / riesgo,
        )

    def validar_niveles(
        self,
        precio_entrada: float,
        stop_loss: Optional[float],
        profit_target: Optional[float],
    ) -> ResultadoRiesgo:
        """Valida los niveles de stop y target propuestos por el análisis.

        Los niveles los propone Claude, pero el bot los valida contra límites
        duros antes de aceptarlos. Si alguno no cumple, la recomendación se
        rechaza **completa**: nunca se "corrige" en silencio, porque un stop
        ajustado por el bot ya no correspondería al análisis que lo justificaba.

        Args:
            precio_entrada: Precio de referencia de la entrada.
            stop_loss: Nivel de stop propuesto.
            profit_target: Nivel de target propuesto.

        Returns:
            Resultado con ``permitido`` y la relación riesgo/beneficio
            calculada.
        """
        config_niveles = self.config_riesgo["stop_and_target"]

        if precio_entrada <= 0:
            return ResultadoRiesgo(
                permitido=False,
                motivo="El precio de entrada debe ser mayor que cero.",
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        if stop_loss is None or profit_target is None:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    "El análisis no propuso stop-loss y/o profit target. Sin ambos niveles "
                    "no se puede construir una orden bracket, y sin bracket no hay "
                    "protección automática. La recomendación se descarta."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        if stop_loss >= precio_entrada:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"El stop-loss propuesto (${stop_loss:.2f}) no está por debajo del precio "
                    f"de entrada (${precio_entrada:.2f}). Para una posición larga eso no tiene "
                    f"sentido: se ejecutaría de inmediato."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        if profit_target <= precio_entrada:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"El profit target propuesto (${profit_target:.2f}) no está por encima del "
                    f"precio de entrada (${precio_entrada:.2f})."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        distancia_stop = (precio_entrada - stop_loss) / precio_entrada
        distancia_target = (profit_target - precio_entrada) / precio_entrada

        # Sin valor por omisión: el código decía R:B 1.5 y target 30% con el
        # YAML en 4.0 y 35% (M-69). `config.py` no arranca sin ellos.
        minimo = float(config_niveles["min_stop_distance_pct"])
        maximo = float(config_niveles["max_stop_distance_pct"])
        rr_minimo = float(config_niveles["min_risk_reward_ratio"])
        target_maximo = float(config_niveles["max_target_distance_pct"])

        if por_debajo_del_minimo(distancia_stop, minimo):
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"El stop está demasiado cerca ({distancia_stop:.2%}, mínimo {minimo:.2%}). "
                    f"Un stop tan pegado se ejecuta por el ruido normal del mercado, no por "
                    f"un cambio real de tendencia."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        if por_encima_del_maximo(distancia_stop, maximo):
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"El stop está demasiado lejos ({distancia_stop:.2%}, máximo {maximo:.2%}). "
                    f"Aceptarlo obligaría a un tamaño de posición tan pequeño que el trade "
                    f"deja de tener sentido, o a asumir un riesgo por acción excesivo."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        if por_encima_del_maximo(distancia_target, target_maximo):
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"El profit target implica una subida de {distancia_target:.2%}, por encima "
                    f"del máximo admisible ({target_maximo:.2%}). Un objetivo así casi siempre "
                    f"significa que el análisis está extrapolando de más."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
            )

        relacion = distancia_target / distancia_stop
        if por_debajo_del_minimo(relacion, rr_minimo):
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"La relación riesgo/beneficio es {relacion:.2f}, por debajo del mínimo "
                    f"exigido ({rr_minimo:.2f}). Se arriesga demasiado para lo que se espera "
                    f"ganar."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.NIVELES_INVALIDOS.value,
                relacion_riesgo_beneficio=relacion,
            )

        return ResultadoRiesgo(
            permitido=True,
            motivo=(
                f"Niveles válidos: stop a {distancia_stop:.2%}, target a "
                f"{distancia_target:.2%}, R:R {relacion:.2f}."
            ),
            relacion_riesgo_beneficio=relacion,
        )

    def margen_entrada(self) -> float:
        """Margen del límite de entrada que se asume al dimensionar.

        Devuelve siempre el margen **amplio**, el del dato diferido, y no es
        pereza: el tamaño se calcula ANTES de colocar la orden, y el ejecutor
        elige entre el estrecho (0,3%) y el amplio (0,6%) según si el precio de
        referencia venía en vivo —algo que aquí todavía no se sabe—. Suponer el
        estrecho dejaría el riesgo por encima del presupuesto exactamente en el
        caso del dato diferido, que es el que vive esta cuenta.

        El ejecutor hace la misma elección conservadora cuando no puede
        comprobar la calidad del dato, y por la misma razón: un ``None`` ahí
        significa que no se pudo comprobar, no que sea bueno.

        Returns:
            El margen en tanto por uno. Sin configuración de broker devuelve
            0.006, que es el valor amplio por omisión.
        """
        return float(
            self._config_broker.get("entry_limit_slippage_delayed_pct", 0.006)
        )

    def calcular_tamano_posicion(
        self,
        simbolo: str,
        precio_entrada: float,
        stop_loss: Optional[float],
        profit_target: Optional[float],
        resumen_cuenta: Optional[ResumenCuenta],
        posiciones_ib: Optional[Dict[str, Any]],
        posiciones_manuales: Dict[str, Any],
        factor_correlacion: float = 1.0,
    ) -> ResultadoRiesgo:
        """Calcula cuántas acciones comprar respetando todos los límites.

        El orden de las comprobaciones importa: primero se descartan los casos
        en que no se debe operar en absoluto, y solo al final se calcula un
        número. Así nunca se produce un tamaño "por si acaso" que alguien
        pudiera usar más adelante sin revisar el veredicto.

        Args:
            simbolo: Ticker.
            precio_entrada: Precio de referencia.
            stop_loss: Nivel de stop propuesto.
            profit_target: Nivel de target propuesto.
            resumen_cuenta: Cifras de la cuenta.
            posiciones_ib: Posiciones abiertas según IB.
            posiciones_manuales: Posiciones registradas manualmente.
            factor_correlacion: Multiplicador de reducción por correlación con
                otra posición abierta (1.0 = sin reducción).

        Returns:
            El veredicto, con la cantidad de acciones si se permite.
        """
        if resumen_cuenta is None:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    "No se pudo consultar el patrimonio de la cuenta en IB. El tamaño de "
                    "posición se calcula como porcentaje del patrimonio, así que sin ese "
                    "dato no se puede dimensionar nada."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.SIN_DATOS_CUENTA.value,
            )

        # LA GUARDA. `None` significa que no se pudo preguntar a IB, y las dos
        # comprobaciones que siguen fallan PERMISIVAS con un diccionario vacío:
        # el apilamiento no vería la posición que ya existe y el tope contaría
        # cero plazas ocupadas. Un `risk_per_trade` respetado al dólar no sirve
        # de nada si el sistema abre la novena posición creyendo que es la
        # primera.
        if posiciones_ib is None:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    "No se pudieron consultar las posiciones abiertas en IB. Sin ese dato "
                    "no se puede verificar el apilamiento ni el tope de posiciones "
                    "simultáneas, y las dos comprobaciones fallarían permitiendo."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.SIN_DATOS_POSICIONES.value,
            )

        apilamiento = self.verificar_apilamiento(simbolo, posiciones_ib, posiciones_manuales)
        if not apilamiento.permitido:
            return apilamiento

        # Va después del apilamiento a propósito: si ya hay posición en ESTE
        # símbolo, el motivo útil es ese y no el tope agregado.
        simultaneas = self.verificar_posiciones_simultaneas(posiciones_ib, posiciones_manuales)
        if not simultaneas.permitido:
            return simultaneas

        niveles = self.validar_niveles(precio_entrada, stop_loss, profit_target)
        if not niveles.permitido:
            return niveles

        # A partir de aquí stop_loss y profit_target están validados y no son None.
        assert stop_loss is not None and profit_target is not None

        patrimonio = resumen_cuenta.patrimonio_liquido

        # SE DIMENSIONA CON EL PEOR LLENADO POSIBLE, no con el precio de
        # referencia. La entrada es una orden limite colocada por ENCIMA de la
        # referencia, y el stop se fija al nacer la recomendacion: si se
        # dimensionara desde la referencia, la perdida ocurriria con una
        # distancia mayor que la que calculo el tamano.
        #
        # Medido el 09/10/2026 con la primera operacion cerrada del libro
        # sombra: CAT, referencia 839,91, stop 794,71 (distancia 45,20), llenado
        # a 843,17. Presupuestado 107 x 45,20 = 4.836 dolares; perdido 107 x
        # 48,46 = 5.185. El exceso es exactamente deslizamiento / distancia, o
        # sea 3,26 / 45,20 = 7,2%.
        #
        # El peor caso es mucho peor: con el margen amplio (0,6%) y el stop en
        # su distancia minima (1,5%), el exceso llega al 40% y un risk_per_trade
        # del 0,5% se convierte en 0,7% sin que nada lo avise.
        #
        # Asi el presupuesto es un TECHO: si el limite llena mejor que su
        # precio, el riesgo queda por debajo, nunca por encima.
        entrada_peor_caso = precio_entrada * (1.0 + self.margen_entrada())
        riesgo_por_accion = entrada_peor_caso - stop_loss
        riesgo_total_permitido = patrimonio * self.risk_per_trade * factor_correlacion

        cantidad = math.floor(riesgo_total_permitido / riesgo_por_accion)

        # Sin valor por omisión: la exposición decía 25% con el YAML en 50% (M-69).
        config_capital = self.config_riesgo["capital"]
        minimo_acciones = int(config_capital["min_shares_per_order"])
        max_exposicion = float(config_capital["max_position_size_pct_of_equity"])

        advertencias: List[str] = []

        # Techo de exposición: un stop muy cercano inflaría el tamaño hasta
        # comprometer una parte desproporcionada del capital en un solo símbolo.
        cantidad_maxima_por_exposicion = math.floor(patrimonio * max_exposicion / precio_entrada)
        if cantidad > cantidad_maxima_por_exposicion:
            advertencias.append(
                f"El tamaño calculado por riesgo ({cantidad} acciones) superaba el techo de "
                f"exposición del {max_exposicion:.0%} del patrimonio. Se recortó a "
                f"{cantidad_maxima_por_exposicion} acciones."
            )
            cantidad = cantidad_maxima_por_exposicion

        if factor_correlacion < 1.0:
            advertencias.append(
                f"Tamaño reducido al {factor_correlacion:.0%} por correlación alta con otra "
                f"posición abierta: tener ambas no diversifica, duplica la misma apuesta."
            )

        if cantidad < minimo_acciones:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"El tamaño calculado es de {cantidad} acciones, por debajo del mínimo de "
                    f"{minimo_acciones}. Con un patrimonio de ${patrimonio:,.2f}, un riesgo del "
                    f"{self.risk_per_trade:.1%} y un stop a ${riesgo_por_accion:.2f} por acción, "
                    f"no alcanza para una posición viable."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.TAMANO_INVALIDO.value,
                riesgo_por_accion=riesgo_por_accion,
            )

        capital_comprometido = cantidad * precio_entrada
        if capital_comprometido > resumen_cuenta.poder_compra > 0:
            return ResultadoRiesgo(
                permitido=False,
                motivo=(
                    f"La posición requiere ${capital_comprometido:,.2f} pero el poder de compra "
                    f"disponible es ${resumen_cuenta.poder_compra:,.2f}."
                ),
                motivo_codigo=MotivoBloqueoRiesgo.CAPITAL_INSUFICIENTE.value,
                cantidad=0,
            )

        riesgo_total = cantidad * riesgo_por_accion

        return ResultadoRiesgo(
            permitido=True,
            motivo=(
                f"{cantidad} acciones de {simbolo} a ${precio_entrada:.2f}. Si se ejecuta el "
                f"stop en ${stop_loss:.2f}, la pérdida sería ${riesgo_total:,.2f} "
                f"({riesgo_total / patrimonio:.2%} del patrimonio)."
            ),
            cantidad=cantidad,
            riesgo_por_accion=riesgo_por_accion,
            riesgo_total_usd=riesgo_total,
            riesgo_pct_patrimonio=riesgo_total / patrimonio,
            capital_comprometido=capital_comprometido,
            relacion_riesgo_beneficio=niveles.relacion_riesgo_beneficio,
            advertencias=advertencias,
        )

    def recalcular_para_fill_parcial(
        self,
        cantidad_ejecutada: int,
        precio_ejecucion: float,
        stop_loss: float,
        profit_target: float,
    ) -> ResultadoRiesgo:
        """Recalcula las cifras de riesgo sobre la cantidad realmente ejecutada.

        Cuando una orden se llena parcialmente (8 de 10 acciones), TODOS los
        cálculos posteriores deben usar la cantidad real, no la solicitada:
        el stop, el target, el P&L y los reportes.

        Args:
            cantidad_ejecutada: Acciones realmente compradas.
            precio_ejecucion: Precio promedio de ejecución.
            stop_loss: Nivel de stop ya validado.
            profit_target: Nivel de target ya validado.

        Returns:
            Resultado con las cifras recalculadas sobre la cantidad real.
        """
        riesgo_por_accion = precio_ejecucion - stop_loss
        riesgo_total = cantidad_ejecutada * riesgo_por_accion
        relacion = (
            (profit_target - precio_ejecucion) / riesgo_por_accion if riesgo_por_accion > 0 else 0.0
        )

        return ResultadoRiesgo(
            permitido=True,
            motivo=(
                f"Cifras recalculadas sobre la cantidad realmente ejecutada "
                f"({cantidad_ejecutada} acciones a ${precio_ejecucion:.2f})."
            ),
            cantidad=cantidad_ejecutada,
            riesgo_por_accion=riesgo_por_accion,
            riesgo_total_usd=riesgo_total,
            capital_comprometido=cantidad_ejecutada * precio_ejecucion,
            relacion_riesgo_beneficio=relacion,
        )

    # -------------------------------------------------- freno de gasto de IA
    def _leer_archivo_gasto(self) -> Dict[str, Any]:
        """Lee el archivo acumulador de gasto de Claude API.

        Returns:
            Diccionario con el acumulado. Estructura vacía si no existe o está
            corrupto.
        """
        if not self.ruta_gasto.exists():
            return {"mes": "", "gastado_usd": 0.0, "llamadas": 0, "pico_patrimonio": 0.0}
        try:
            return json.loads(self.ruta_gasto.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as error:
            logger.error("No se pudo leer el acumulado de gasto de IA: %s", error)
            return {"mes": "", "gastado_usd": 0.0, "llamadas": 0, "pico_patrimonio": 0.0}

    def _escribir_archivo_gasto(self, datos: Dict[str, Any]) -> None:
        """Escribe el acumulado de gasto de forma atómica.

        Args:
            datos: Diccionario a persistir.
        """
        descriptor, temporal = tempfile.mkstemp(
            dir=str(self.ruta_gasto.parent), prefix=".gasto_", suffix=".tmp"
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
                json.dump(datos, archivo, indent=2, ensure_ascii=False)
            os.replace(temporal, self.ruta_gasto)
        except OSError as error:
            logger.error("No se pudo escribir el acumulado de gasto de IA: %s", error)
            try:
                os.unlink(temporal)
            except OSError:
                pass

    def estimar_costo_llamada(
        self,
        modelo: str,
        tokens_entrada: int,
        tokens_salida: int,
        tokens_cache_escritura: int = 0,
        tokens_cache_lectura: int = 0,
    ) -> float:
        """Estima en dólares el costo de una llamada a Claude.

        Args:
            modelo: ``"opus"`` o ``"haiku"``.
            tokens_entrada: Tokens de entrada no cacheados.
            tokens_salida: Tokens generados.
            tokens_cache_escritura: Tokens escritos al caché de prompt.
            tokens_cache_lectura: Tokens leídos del caché de prompt.

        Returns:
            Costo estimado en dólares.
        """
        tarifas = self.config_ia.get("pricing_usd_per_million_tokens", {}).get(modelo, {})
        if not tarifas:
            logger.warning("No hay tarifas configuradas para el modelo '%s'.", modelo)
            return 0.0

        por_millon = 1_000_000
        return (
            tokens_entrada * float(tarifas.get("input", 0)) / por_millon
            + tokens_salida * float(tarifas.get("output", 0)) / por_millon
            + tokens_cache_escritura * float(tarifas.get("cache_write", 0)) / por_millon
            + tokens_cache_lectura * float(tarifas.get("cache_read", 0)) / por_millon
        )

    def registrar_gasto_ia(
        self,
        costo_usd: float,
        momento: Optional[datetime] = None,
        origen: str = "trading",
    ) -> EstadoGastoIA:
        """Acumula el costo de una llamada y devuelve el estado del presupuesto.

        Una consulta manual (``origen="consulta_manual"``) se acumula en **los
        dos** contadores: el global, porque el dinero es real y Anthropic lo
        cobra igual, y el suyo propio, que es el que la corta antes de que las
        entradas se queden sin cupo. Contarla solo en el suyo dejaría el gasto
        global subestimado y el freno del 95% se dispararía tarde.

        Args:
            costo_usd: Costo estimado de la llamada.
            momento: Instante de la llamada. Por defecto, ahora.
            origen: ``"trading"`` o ``"consulta_manual"``.

        Returns:
            El estado del presupuesto GLOBAL tras acumular el gasto.
        """
        instante = momento or ahora_utc()
        mes_actual = instante.strftime("%Y-%m")
        dia_actual = instante.strftime("%Y-%m-%d")
        datos = self._leer_archivo_gasto()

        # Reinicio automático al cambiar de mes de facturación.
        if datos.get("mes") != mes_actual:
            logger.info(
                "Nuevo mes de facturación (%s). Gasto de Claude API reiniciado a cero.",
                mes_actual,
            )
            datos["mes"] = mes_actual
            datos["gastado_usd"] = 0.0
            datos["llamadas"] = 0
            # El sub-contador se reinicia con el mismo mes de facturación: su
            # tope es mensual, así que arrastrarlo desagregaría los dos límites.
            datos["consultas_manuales"] = {}

        datos["gastado_usd"] = float(datos.get("gastado_usd", 0.0)) + costo_usd
        datos["llamadas"] = int(datos.get("llamadas", 0)) + 1
        datos["actualizado_utc"] = a_iso_utc(instante)

        if origen == ORIGEN_CONSULTA_MANUAL:
            sub = datos.get("consultas_manuales")
            if not isinstance(sub, dict):
                sub = {}

            # El contador diario se reinicia al cambiar el día; el mensual no.
            if sub.get("dia") != dia_actual:
                sub["dia"] = dia_actual
                sub["consultas_hoy"] = 0

            sub["gastado_usd"] = float(sub.get("gastado_usd", 0.0)) + costo_usd
            sub["consultas_mes"] = int(sub.get("consultas_mes", 0)) + 1
            sub["consultas_hoy"] = int(sub.get("consultas_hoy", 0)) + 1
            sub["ultima_utc"] = a_iso_utc(instante)
            datos["consultas_manuales"] = sub

        self._escribir_archivo_gasto(datos)

        return self.estado_gasto_ia(momento=instante)

    # ------------------------------------------------- consultas manuales
    def estado_consultas_manuales(
        self, momento: Optional[datetime] = None
    ) -> EstadoConsultasManuales:
        """Devuelve la situación del sub-presupuesto de consultas manuales.

        Args:
            momento: Instante de referencia. Por defecto, ahora.

        Returns:
            El estado del sub-presupuesto.
        """
        instante = momento or ahora_utc()
        mes_actual = instante.strftime("%Y-%m")
        dia_actual = instante.strftime("%Y-%m-%d")
        datos = self._leer_archivo_gasto()
        ajustes = self._ajustes_consultas

        sub = datos.get("consultas_manuales")
        if not isinstance(sub, dict):
            sub = {}

        # Un sub-contador de otro mes de facturación se lee como cero, igual que
        # el global: el archivo se reinicia en la primera escritura del mes
        # nuevo, y hasta entonces no debe verse gasto que ya no cuenta.
        del_mes = datos.get("mes") == mes_actual
        gastado = float(sub.get("gastado_usd", 0.0)) if del_mes else 0.0
        consultas_mes = int(sub.get("consultas_mes", 0)) if del_mes else 0
        consultas_hoy = (
            int(sub.get("consultas_hoy", 0)) if del_mes and sub.get("dia") == dia_actual else 0
        )

        ultima = desde_iso_utc(sub.get("ultima_utc"))
        segundos = (instante - ultima).total_seconds() if ultima is not None else None

        return EstadoConsultasManuales(
            mes=mes_actual,
            dia=dia_actual,
            gastado_usd=gastado,
            limite_usd=float(ajustes.get("max_monthly_spend_usd", 3.0)),
            consultas_mes=consultas_mes,
            consultas_hoy=consultas_hoy,
            limite_diario=int(ajustes.get("max_queries_per_day", 10)),
            segundos_desde_ultima=segundos,
            enfriamiento_segundos=float(ajustes.get("cooldown_seconds", 60)),
        )

    def puede_consultar_manualmente(
        self, momento: Optional[datetime] = None
    ) -> tuple[bool, str, EstadoConsultasManuales]:
        """Decide si se admite una consulta manual ahora.

        El orden de las comprobaciones importa. El corte GLOBAL va primero:
        cuando el presupuesto del mes está agotado no se llama a Claude para
        nada, y decirle al usuario que le quedan 7 consultas de su cupo sería
        una promesa que la siguiente puerta rompe.

        El modo ``DEGRADADO`` **no** bloquea, y es deliberado: degradado
        significa "solo Haiku", y estas consultas usan Haiku siempre.

        Args:
            momento: Instante de referencia. Por defecto, ahora.

        Returns:
            Tupla ``(permitido, motivo, estado)``. ``motivo`` está vacío si se
            permite.
        """
        instante = momento or ahora_utc()
        estado = self.estado_consultas_manuales(momento=instante)
        ajustes = self._ajustes_consultas

        if not bool(ajustes.get("enabled", True)):
            return False, "Las consultas manuales están desactivadas en la configuración.", estado

        global_ = self.estado_gasto_ia(momento=instante)
        if global_.modo == ModoGastoIA.CORTADO.value:
            return (
                False,
                (
                    f"El presupuesto mensual de Claude está agotado "
                    f"(${global_.gastado_usd:.2f} de ${global_.limite_usd:.2f}). No se hace "
                    f"ninguna llamada, ni de trading ni de consulta, hasta el próximo ciclo "
                    f"de facturación."
                ),
                estado,
            )

        if estado.restante_usd <= 0:
            return (
                False,
                (
                    f"Se agotó el cupo de consultas de este mes: ${estado.gastado_usd:.2f} de "
                    f"${estado.limite_usd:.2f} en {estado.consultas_mes} consulta(s). El tope "
                    f"existe para que las preguntas nunca se coman el presupuesto que "
                    f"necesitan los ciclos de entrada. Se reinicia el día 1."
                ),
                estado,
            )

        if estado.consultas_restantes_hoy <= 0:
            return (
                False,
                (
                    f"Llegaste al tope de {estado.limite_diario} consultas de hoy. "
                    f"Se reinicia mañana."
                ),
                estado,
            )

        if (
            estado.segundos_desde_ultima is not None
            and estado.segundos_desde_ultima < estado.enfriamiento_segundos
        ):
            faltan = estado.enfriamiento_segundos - estado.segundos_desde_ultima
            return (
                False,
                f"Espera {faltan:.0f} segundo(s) entre consultas.",
                estado,
            )

        return True, "", estado

    @property
    def _ajustes_consultas(self) -> Dict[str, Any]:
        """Bloque ``manual_queries`` de la configuración de Claude."""
        ajustes = self.config_ia.get("manual_queries", {})
        return ajustes if isinstance(ajustes, dict) else {}

    def estado_gasto_ia(self, momento: Optional[datetime] = None) -> EstadoGastoIA:
        """Devuelve el estado actual del presupuesto de Claude API.

        Args:
            momento: Instante de referencia. Por defecto, ahora.

        Returns:
            El estado del presupuesto, con el modo de degradación resultante.
        """
        instante = momento or ahora_utc()
        mes_actual = instante.strftime("%Y-%m")
        datos = self._leer_archivo_gasto()

        gastado = float(datos.get("gastado_usd", 0.0)) if datos.get("mes") == mes_actual else 0.0
        llamadas = int(datos.get("llamadas", 0)) if datos.get("mes") == mes_actual else 0
        limite = float(self.config_ia.get("max_monthly_spend_usd", 15))
        porcentaje = (gastado / limite * 100) if limite > 0 else 0.0

        if porcentaje >= float(self.config_ia.get("hard_stop_at_percent", 100)):
            modo = ModoGastoIA.CORTADO
        elif porcentaje >= float(self.config_ia.get("degraded_mode_at_percent", 95)):
            modo = ModoGastoIA.DEGRADADO
        elif porcentaje >= float(self.config_ia.get("alert_at_percent", 80)):
            modo = ModoGastoIA.ALERTA
        else:
            modo = ModoGastoIA.NORMAL

        return EstadoGastoIA(
            mes=mes_actual,
            gastado_usd=gastado,
            limite_usd=limite,
            porcentaje=porcentaje,
            modo=modo.value,
            llamadas=llamadas,
        )

    def modelo_permitido(self, modelo_deseado: str) -> tuple[bool, str, str]:
        """Decide qué modelo se puede usar según el presupuesto restante.

        Args:
            modelo_deseado: ``"opus"`` o ``"haiku"``.

        Returns:
            Tupla ``(permitido, modelo_a_usar, explicacion)``. Si ``permitido``
            es ``False``, no se debe llamar a Claude en absoluto.
        """
        estado = self.estado_gasto_ia()

        if estado.modo == ModoGastoIA.CORTADO.value:
            return (
                False,
                "",
                (
                    f"Presupuesto de Claude API agotado (${estado.gastado_usd:.2f} de "
                    f"${estado.limite_usd:.2f}, {estado.porcentaje:.0f}%). No se harán más "
                    f"llamadas hasta el próximo ciclo de facturación. El bot sigue operando: "
                    f"el stop-loss y el profit target son órdenes mecánicas en IB y nunca han "
                    f"dependido de Claude."
                ),
            )

        if estado.modo == ModoGastoIA.DEGRADADO.value and modelo_deseado == "opus":
            return (
                True,
                "haiku",
                (
                    f"Modo degradado activo ({estado.porcentaje:.0f}% del presupuesto). Se usará "
                    f"Haiku en lugar de Opus, sin escalar aunque el filtro local detecte "
                    f"ambigüedad."
                ),
            )

        return True, modelo_deseado, ""
