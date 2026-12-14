"""Carga y validación de la configuración del bot.

Este módulo es el ÚNICO punto del sistema que lee ``.env`` y los archivos
YAML. Cualquier otro módulo obtiene su configuración a través de
:func:`get_config`, nunca leyendo archivos por su cuenta.

Reglas de diseño que se aplican aquí:

1. **Ningún secreto vive en YAML versionado.** Los YAML usan marcadores
   ``${VARIABLE}`` que se resuelven contra las variables de entorno.
2. **Fallar temprano y ruidosamente.** Si falta una variable obligatoria o un
   valor es incoherente, el bot se rehúsa a arrancar. Un bot de trading mal
   configurado es peor que un bot apagado.
3. **Dos zonas horarias separadas.** ``market_timezone`` decide *cuándo* se
   opera; ``user_timezone`` solo decide *cómo se muestran* las horas.

Ejemplo:
    >>> from src.config import get_config
    >>> config = get_config()
    >>> config.interactive_brokers["port"]
    4001
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from dotenv import load_dotenv

# Raíz del proyecto: dos niveles arriba de este archivo (src/config.py).
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent

# Patrón de sustitución: ${VAR} o ${VAR:-valor_por_defecto}
_PATRON_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")

# Modos de trading aceptados.
MODOS_TRADING_VALIDOS = ("paper", "live")

# Claves de `dolor_esperado`, todas obligatorias (M-67). Las numéricas son las
# cifras del sobre; la población es de dónde salen, y el mensaje la cita: escrita
# a mano en el código, siguió diciendo "1.342 operaciones con la entrada
# regalada" después de re-medir.
CLAVES_DOLOR_NUMERICAS = (
    "win_rate_esperado", "racha_perdedora_p50", "racha_perdedora_p95",
    "racha_perdedora_maxima", "sequia_maxima_dias", "minimo_operaciones_para_comparar",
    "operaciones_de_referencia",
)
CLAVES_DOLOR_ESPERADO = CLAVES_DOLOR_NUMERICAS + ("poblacion_de_referencia",)

# Los límites que gobiernan el riesgo, todos obligatorios (M-66, M-69). El
# código los lee sin valor por omisión: esta tabla y el YAML son la única
# fuente, y `test_el_codigo_no_tiene_su_propia_copia_de_ningun_limite` lo fija.
FRACCION = "una fracción entre 0 y 1"
ENTERO = "un entero positivo"
POSITIVO = "un número positivo"
CLAVES_DE_RIESGO = (
    ("capital", "risk_per_trade", FRACCION),
    ("capital", "max_position_size_pct_of_equity", FRACCION),
    ("capital", "max_concurrent_positions", ENTERO),
    ("capital", "min_shares_per_order", ENTERO),
    ("limits", "max_daily_loss", FRACCION),
    ("limits", "max_monthly_loss", FRACCION),
    ("limits", "max_drawdown", FRACCION),
    ("stop_and_target", "min_stop_distance_pct", FRACCION),
    ("stop_and_target", "max_stop_distance_pct", FRACCION),
    ("stop_and_target", "max_target_distance_pct", FRACCION),
    ("stop_and_target", "min_risk_reward_ratio", POSITIVO),
    ("stop_and_target", "atr_stop_multiple", POSITIVO),
    ("stop_and_target", "atr_period", ENTERO),
)


def _valor_de_riesgo_valido(valor: Any, tipo: str) -> bool:
    """Comprueba un límite de riesgo contra su tipo.

    ``bool`` se rechaza aparte porque en Python es un ``int``: ``True`` pasaría
    por "1 acción mínima" sin que nadie lo hubiera escrito así.

    Args:
        valor: Lo leído del YAML, o ``None`` si falta.
        tipo: :data:`FRACCION`, :data:`ENTERO` o :data:`POSITIVO`.

    Returns:
        ``True`` si el valor es de ese tipo y está en su rango.
    """
    if isinstance(valor, bool):
        return False
    if tipo == ENTERO:
        return isinstance(valor, int) and valor >= 1
    if not isinstance(valor, (int, float)):
        return False
    if tipo == FRACCION:
        return 0 < valor <= 1
    return valor > 0


class ConfigError(Exception):
    """Error de configuración que impide arrancar el bot de forma segura."""


def _sustituir_variables(valor: Any, faltantes: list[str]) -> Any:
    """Reemplaza recursivamente los marcadores ``${VAR}`` por variables de entorno.

    Args:
        valor: Nodo del árbol YAML (dict, list, str o escalar).
        faltantes: Lista acumuladora donde se anotan las variables obligatorias
            que no existen en el entorno.

    Returns:
        El mismo nodo con los marcadores resueltos.
    """
    if isinstance(valor, dict):
        return {clave: _sustituir_variables(sub, faltantes) for clave, sub in valor.items()}

    if isinstance(valor, list):
        return [_sustituir_variables(sub, faltantes) for sub in valor]

    if not isinstance(valor, str):
        return valor

    def _reemplazo(match: re.Match[str]) -> str:
        nombre_variable = match.group(1)
        valor_por_defecto = match.group(2)
        del_entorno = os.environ.get(nombre_variable)

        if del_entorno is not None:
            return del_entorno
        if valor_por_defecto is not None:
            return valor_por_defecto

        faltantes.append(nombre_variable)
        return ""

    resuelto = _PATRON_VARIABLE.sub(_reemplazo, valor)

    # Conversión oportunista de tipos: los YAML con ${VAR} siempre entregan
    # texto, pero cosas como el chat_id o el puerto se usan como número.
    return _convertir_tipo_si_aplica(resuelto)


def _convertir_tipo_si_aplica(texto: str) -> Any:
    """Convierte texto a bool/int/float cuando el valor lo representa claramente.

    Args:
        texto: Cadena ya resuelta desde el entorno.

    Returns:
        El valor convertido, o la misma cadena si no aplica ninguna conversión.
    """
    minuscula = texto.strip().lower()
    if minuscula in ("true", "false"):
        return minuscula == "true"
    try:
        if re.fullmatch(r"-?\d+", texto.strip()):
            return int(texto.strip())
        if re.fullmatch(r"-?\d+\.\d+", texto.strip()):
            return float(texto.strip())
    except ValueError:  # pragma: no cover - defensivo, re ya garantizó el formato
        pass
    return texto


def _cargar_yaml(ruta: Path, resolver_variables: bool = True) -> Dict[str, Any]:
    """Lee un archivo YAML y resuelve sus variables de entorno.

    Args:
        ruta: Ruta absoluta al archivo YAML.
        resolver_variables: Si es ``True``, aplica sustitución de ``${VAR}``.

    Returns:
        Diccionario con el contenido del YAML.

    Raises:
        ConfigError: Si el archivo no existe, no es YAML válido, o faltan
            variables de entorno obligatorias.
    """
    if not ruta.exists():
        raise ConfigError(f"No se encontró el archivo de configuración: {ruta}")

    try:
        contenido = yaml.safe_load(ruta.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        raise ConfigError(f"YAML inválido en {ruta}: {error}") from error

    if not resolver_variables:
        return contenido

    faltantes: list[str] = []
    resuelto = _sustituir_variables(contenido, faltantes)

    if faltantes:
        unicas = sorted(set(faltantes))
        raise ConfigError(
            f"Faltan variables de entorno obligatorias para {ruta.name}: "
            f"{', '.join(unicas)}. Revisa tu archivo .env (usa .env.example como plantilla)."
        )

    return resuelto


def _validar_zona_horaria(nombre: str, etiqueta: str) -> ZoneInfo:
    """Valida que una zona horaria exista en la base de datos IANA.

    Args:
        nombre: Identificador IANA, por ejemplo ``"America/New_York"``.
        etiqueta: Nombre legible del campo, para el mensaje de error.

    Returns:
        Objeto ``ZoneInfo`` listo para usar.

    Raises:
        ConfigError: Si la zona horaria no existe.
    """
    try:
        return ZoneInfo(nombre)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ConfigError(
            f"La zona horaria configurada en {etiqueta} no es válida: '{nombre}'. "
            f"Debe ser un identificador IANA (ej. 'America/New_York'). "
            f"Si el sistema no tiene la base de datos de zonas, instala el paquete 'tzdata'."
        ) from error


@dataclass(frozen=True)
class Config:
    """Configuración completa e inmutable del bot.

    Se construye una sola vez al arrancar. Es ``frozen`` a propósito: ningún
    módulo debe poder mutar la configuración en caliente, porque eso haría
    imposible razonar sobre qué límites de riesgo estaban activos cuando se
    tomó una decisión.

    Attributes:
        general: Sección ``general`` de config.yaml.
        interactive_brokers: Sección de conexión y órdenes de IB.
        claude_api: Modelos, presupuesto y manejo de fallos de Claude.
        cost_optimization: Estrategia de ahorro de llamadas a IA.
        news_source: Configuración de Finnhub.
        scheduling: Horarios de los ciclos, en zona horaria de mercado.
        health_check: Parámetros del servicio de salud de conexión.
        performance_reporting: Parámetros del reporte semanal.
        telegram: Token, chat autorizado y política de alertas.
        state_files: Rutas relativas de los archivos de estado.
        risk: Contenido completo de config/risk_config.yaml.
        symbols_detail: Contenido completo de config/symbols_config.yaml.
        project_root: Raíz absoluta del proyecto en disco.
    """

    general: Dict[str, Any]
    interactive_brokers: Dict[str, Any]
    claude_api: Dict[str, Any]
    cost_optimization: Dict[str, Any]
    news_source: Dict[str, Any]
    scheduling: Dict[str, Any]
    health_check: Dict[str, Any]
    performance_reporting: Dict[str, Any]
    telegram: Dict[str, Any]
    state_files: Dict[str, Any]
    risk: Dict[str, Any]
    symbols_detail: Dict[str, Any]
    project_root: Path = field(default=PROJECT_ROOT)

    # ---------------------------------------------------------------- zonas
    @property
    def market_timezone(self) -> ZoneInfo:
        """Zona horaria de MERCADO. Toda decisión de scheduling se calcula aquí."""
        return _validar_zona_horaria(self.general["market_timezone"], "general.market_timezone")

    @property
    def user_timezone(self) -> ZoneInfo:
        """Zona horaria del USUARIO. Solo para presentar horas, nunca para decidir."""
        return _validar_zona_horaria(self.general["user_timezone"], "general.user_timezone")

    # ---------------------------------------------------------------- cuenta
    @property
    def trading_mode(self) -> str:
        """Modo activo: ``"paper"`` o ``"live"``."""
        return str(self.interactive_brokers["trading_mode"]).strip().lower()

    @property
    def is_live(self) -> bool:
        """``True`` si el bot está configurado para operar con dinero real."""
        return self.trading_mode == "live"

    @property
    def expected_account_number(self) -> str:
        """Número de cuenta que DEBE estar conectado según ``trading_mode``.

        Returns:
            El ``account_number`` esperado. Puede ser cadena vacía si la cuenta
            live todavía no se ha configurado.
        """
        seccion = self.interactive_brokers["live" if self.is_live else "paper"]
        return str(seccion.get("account_number") or "").strip()

    @property
    def docker_container_name(self) -> str:
        """Nombre del container de IBGateway. Declaración única en config.yaml."""
        return str(self.general["docker_container_name"])

    # ----------------------------------------------------------------- rutas
    def state_path(self, clave: str) -> Path:
        """Devuelve la ruta absoluta de un archivo de estado.

        Args:
            clave: Nombre de la entrada en ``state_files`` (por ejemplo
                ``"trading_state"``).

        Returns:
            Ruta absoluta, con el directorio padre ya creado.

        Raises:
            ConfigError: Si la clave no existe en ``state_files``.
        """
        if clave not in self.state_files:
            raise ConfigError(f"No existe la entrada '{clave}' en state_files de config.yaml")
        ruta = self.project_root / str(self.state_files[clave])
        ruta.parent.mkdir(parents=True, exist_ok=True)
        return ruta

    @property
    def log_directory(self) -> Path:
        """Directorio de logs, creado si hace falta."""
        ruta = self.project_root / str(self.general.get("log_directory", "logs"))
        ruta.mkdir(parents=True, exist_ok=True)
        return ruta

    # --------------------------------------------------------------- símbolos
    def symbol_config(self, simbolo: str) -> Dict[str, Any]:
        """Devuelve la configuración detallada de un símbolo.

        Args:
            simbolo: Ticker, por ejemplo ``"NVDA"``.

        Returns:
            Diccionario con la configuración del símbolo.

        Raises:
            ConfigError: Si el símbolo no está declarado.
        """
        detalle = self.symbols_detail.get("symbols", {})
        if simbolo not in detalle:
            raise ConfigError(f"El símbolo '{simbolo}' no está declarado en symbols_config.yaml")
        return detalle[simbolo]

    def execution_mode(self, simbolo: str) -> str:
        """Modo de ejecución declarado para un símbolo.

        Args:
            simbolo: Ticker.

        Returns:
            ``"requires_manual_approval_then_automatic_via_ib"`` o
            ``"manual_suggestion_only"``.
        """
        return str(self.symbol_config(simbolo)["execution_mode"])

    def puede_ejecutar_via_ib(self, simbolo: str) -> bool:
        """Indica si el bot tiene permitido enviar órdenes de este símbolo a IB.

        Args:
            simbolo: Ticker.

        Returns:
            ``True`` solo para símbolos en modo aprobación-luego-automático.
            Para ``manual_suggestion_only`` siempre ``False``: el bot jamás
            debe tocar el mercado por ese símbolo.
        """
        return self.execution_mode(simbolo) == "requires_manual_approval_then_automatic_via_ib"

    def horas_validez_recomendacion(self, ciclo: str) -> float:
        """Cuántas horas vive una recomendación nacida de este ciclo.

        La vigencia es por ciclo porque los ciclos no se parecen en nada:

        * **Lunes 08:20 NY.** Son las 06:20 en la zona del usuario, así que con 2 horas la
          ventana entera cae de madrugada. Medido sobre 16 símbolos y 2 años de
          velas horarias, alargarla a 4 horas cuesta 1,1 puntos porcentuales de
          no-llenado (36,4% a 37,5%): el hueco de apertura ya cae dentro de las
          dos primeras horas y después solo se añade deriva intradía.
        * **Viernes 15:00 NY.** El mercado cierra a las 16:00, así que una
          ventana más larga no compra tiempo de aprobación y sí empeora el
          no-llenado de 6,8% a 26,1%, porque la orden acabaría ejecutándose
          contra la apertura del lunes.

        Un ciclo sin valor propio hereda el general en vez de fallar: añadir un
        ciclo nuevo no debe romper el arranque.

        Args:
            ciclo: Nombre del ciclo (:class:`Ciclo`).

        Returns:
            Horas de vigencia.
        """
        recomendaciones = self.risk.get("recommendations", {})
        general = float(recomendaciones.get("recommendation_validity_hours", 2))
        por_ciclo = recomendaciones.get("recommendation_validity_hours_por_ciclo", {}) or {}
        return float(por_ciclo.get(ciclo, general))

    def simbolos_habilitados(self) -> list[str]:
        """Tickers que el bot puede OPERAR, en orden de declaración."""
        detalle = self.symbols_detail.get("symbols", {})
        return [nombre for nombre, cfg in detalle.items() if cfg.get("enabled", False)]

    def simbolos_declarados(self) -> list[str]:
        """Tickers declarados, habilitados o no, en orden de declaración.

        El panorama los vigila TODOS desde el 20/10/2026, mientras el ciclo de
        entrada sigue recorriendo solo :meth:`simbolos_habilitados`.

        **Why:** el libro sombra registra desde `panorama.filas` y su ritmo lo
        limita el número de símbolos vigilados —una operación viva por símbolo—.
        Con 8 son 1,7 cierres por semana y sus 30 operaciones llegan en febrero
        de 2027; con los 16 declarados son 3,5 y llegan en diciembre. El
        panorama es mecánico y gratis, así que la aceleración no cuesta ninguna
        llamada a Claude.

        **Lo que NO hace:** habilitar nada. Operar 16 revertiría la decisión
        medida del 05/10/2026 —con 16 símbolos y tope de 8, el tope rechazaba el
        60% de las señales por orden de llegada, y aparecen pares por encima del
        umbral de correlación de 0,70—. Vigilar y operar son dos cosas distintas
        y desde hoy son dos listas distintas.
        """
        return list(self.symbols_detail.get("symbols", {}).keys())


def _validar_coherencia(config: Config) -> None:
    """Valida reglas que cruzan varias secciones de la configuración.

    Estas comprobaciones existen porque un error aquí no produce un crash
    evidente: produce un bot que opera con parámetros equivocados sobre dinero
    real. Es preferible no arrancar.

    Args:
        config: Configuración ya construida.

    Raises:
        ConfigError: Si alguna regla de coherencia no se cumple.
    """
    problemas: list[str] = []

    # --- Modo de trading ---
    if config.trading_mode not in MODOS_TRADING_VALIDOS:
        problemas.append(
            f"TRADING_MODE='{config.trading_mode}' no es válido. "
            f"Debe ser uno de: {', '.join(MODOS_TRADING_VALIDOS)}"
        )

    # --- Cuenta esperada presente ---
    if config.trading_mode in MODOS_TRADING_VALIDOS and not config.expected_account_number:
        variable = "IB_LIVE_ACCOUNT" if config.is_live else "IB_PAPER_ACCOUNT"
        problemas.append(
            f"TRADING_MODE='{config.trading_mode}' pero {variable} está vacía en .env. "
            f"Sin número de cuenta esperado no se puede validar contra IBGateway, "
            f"y esa validación es la que impide operar por accidente en la cuenta equivocada."
        )

    # --- Zonas horarias ---
    _validar_zona_horaria(config.general.get("market_timezone", ""), "general.market_timezone")
    _validar_zona_horaria(config.general.get("user_timezone", ""), "general.user_timezone")

    # --- Puerto de IB ---
    puerto = config.interactive_brokers.get("port")
    if puerto != 4001:
        problemas.append(
            f"El puerto de IB es {puerto}, pero la infraestructura desplegada usa 4001 "
            f"(IBGateway en Docker). El puerto 7497 corresponde a TWS de escritorio."
        )

    # --- TIF diferenciado (el punto de mayor riesgo real de capital) ---
    tif_entrada = str(config.interactive_brokers.get("order_time_in_force_entry", "")).upper()
    tif_salida = str(config.interactive_brokers.get("order_time_in_force_exit", "")).upper()

    if tif_entrada != "DAY":
        problemas.append(
            f"order_time_in_force_entry debe ser 'DAY' (es '{tif_entrada}'). "
            f"La orden de entrada no debe sobrevivir al cierre del día."
        )
    if tif_salida != "GTC":
        problemas.append(
            f"order_time_in_force_exit DEBE ser 'GTC' (es '{tif_salida}'). "
            f"Si las órdenes de protección expiraran al cierre, una posición de swing "
            f"quedaría sin stop-loss durante la noche, expuesta a un gap-down."
        )

    # --- Vínculo OCA obligatorio ---
    if not config.interactive_brokers.get("use_oca_bracket_orders", False):
        problemas.append(
            "use_oca_bracket_orders está en false. Es un requisito NO NEGOCIABLE: "
            "sin vínculo OCA, cuando el profit target se ejecuta, el stop-loss queda "
            "huérfano y puede abrir una posición CORTA no intencional."
        )

    # --- Límites de riesgo: sin valores por omisión ---
    # Hasta el 27/10/2026 `risk_manager` caía a 0.02 si faltaba risk_per_trade:
    # cuatro veces lo validado (M-66). El 28/10, lo mismo para el resto: el
    # código tenía su copia de cada límite y cuatro no coincidían con este YAML
    # (M-69). Lo desconocido falla hacia lo validado, y para un límite de riesgo
    # lo único seguro es no arrancar.
    for seccion, clave, tipo in CLAVES_DE_RIESGO:
        valor = (config.risk.get(seccion, {}) or {}).get(clave)
        if not _valor_de_riesgo_valido(valor, tipo):
            problemas.append(
                f"risk_config.yaml: {seccion}.{clave} falta o no es {tipo} ({valor!r}). "
                "No tiene valor por omisión a propósito."
            )

    # --- Sobre de dolor: sin valores por omisión ---
    # `sobre_de_dolor` caía a las cifras del 03/10 si faltaba una clave, y esas
    # medían un simulador anterior al 13/10 (M-67).
    dolor = config.risk.get("dolor_esperado", {}) or {}
    for clave in CLAVES_DOLOR_NUMERICAS:
        valor = dolor.get(clave)
        if isinstance(valor, bool) or not isinstance(valor, (int, float)) or valor <= 0:
            problemas.append(
                f"risk_config.yaml: dolor_esperado.{clave} falta o no es un número "
                f"positivo ({valor!r}). Se mide con scripts/medir_dolor_esperado.py."
            )
    poblacion = dolor.get("poblacion_de_referencia")
    if not isinstance(poblacion, str) or not poblacion.strip():
        problemas.append(
            "risk_config.yaml: dolor_esperado.poblacion_de_referencia falta o está "
            f"vacía ({poblacion!r}). La imprime scripts/medir_dolor_esperado.py."
        )

    # --- Prevención de apilamiento ---
    if not config.risk.get("stacking", {}).get("prevent_position_stacking", False):
        problemas.append(
            "risk_config.yaml: stacking.prevent_position_stacking está en false. "
            "Apilar entradas rompe silenciosamente el límite de risk_per_trade."
        )

    # --- Unificación del mecanismo de pausa ---
    if not config.risk.get("limits", {}).get("risk_limit_breach_uses_pausado_manual", False):
        problemas.append(
            "risk_config.yaml: limits.risk_limit_breach_uses_pausado_manual está en false. "
            "Debe ser true para que tocar un límite de riesgo active el MISMO estado que "
            "/pausar, en vez de una máquina de estados paralela."
        )

    # --- Umbrales de gasto de Claude coherentes ---
    api = config.claude_api
    alerta = api.get("alert_at_percent", 0)
    degradado = api.get("degraded_mode_at_percent", 0)
    corte = api.get("hard_stop_at_percent", 0)
    if not (0 < alerta <= degradado <= corte):
        problemas.append(
            f"Los umbrales de gasto de Claude deben cumplir "
            f"0 < alert({alerta}) <= degraded({degradado}) <= hard_stop({corte})."
        )

    # --- Modos de ejecución declarados ---
    validos = set(config.symbols_detail.get("execution_modes_validos", []))
    for simbolo, detalle in config.symbols_detail.get("symbols", {}).items():
        modo = detalle.get("execution_mode")
        if modo not in validos:
            problemas.append(
                f"El símbolo {simbolo} declara execution_mode='{modo}', que no está en la "
                f"lista de modos válidos. Un typo aquí podría convertir 'solo sugerir' en "
                f"'ejecutar de verdad'."
            )

    # --- Coherencia de stop/target ---
    # Solo con las claves ya válidas: si falta una, la tabla de arriba lo dijo.
    # Que `atr_stop_multiple` sea positivo lo exige la tabla: con cero, el stop
    # mecánico caería siempre en el suelo de la banda y el panorama enseñaría
    # una operación distinta de la que midió la validación.
    st = config.risk.get("stop_and_target", {}) or {}
    if all(_valor_de_riesgo_valido(st.get(clave), tipo)
           for seccion, clave, tipo in CLAVES_DE_RIESGO if seccion == "stop_and_target"):
        if st["min_stop_distance_pct"] >= st["max_stop_distance_pct"]:
            problemas.append(
                "risk_config.yaml: min_stop_distance_pct debe ser menor que "
                "max_stop_distance_pct."
            )
        if st["min_risk_reward_ratio"] < 1.0:
            problemas.append(
                "risk_config.yaml: min_risk_reward_ratio menor que 1.0 significa arriesgar "
                "más de lo que se espera ganar. No tiene sentido estadístico."
            )
        if st["atr_period"] < 2:
            problemas.append(
                "risk_config.yaml: atr_period debe ser al menos 2. La validación "
                "walk-forward usó 14; cambiarlo invalida la evidencia citada en "
                "min_risk_reward_ratio."
            )

    # --- Coherencia del panorama mecánico ---
    pan = config.risk.get("panorama", {})
    margen = float(pan.get("zone_margin", 0.15))
    histeresis = float(pan.get("zone_hysteresis", 0.03))
    if not 0 < margen < 0.5:
        problemas.append(
            f"risk_config.yaml: panorama.zone_margin ({margen}) debe estar entre 0 y 0.5. "
            f"En 0.5 o más, los tramos 'junto al stop' y 'junto al target' se solaparían."
        )
    if not 0 <= histeresis < margen:
        problemas.append(
            f"risk_config.yaml: panorama.zone_hysteresis ({histeresis}) debe ser menor que "
            f"zone_margin ({margen}). Una histéresis mayor que el propio tramo haría que un "
            f"símbolo no pudiera salir nunca de la zona en la que entró."
        )

    if problemas:
        detalle = "\n  - ".join(problemas)
        raise ConfigError(
            "La configuración tiene problemas que impiden arrancar de forma segura:\n"
            f"  - {detalle}"
        )


_config_cacheada: Optional[Config] = None


def load_config(
    ruta_proyecto: Optional[Path] = None,
    forzar_recarga: bool = False,
) -> Config:
    """Carga ``.env`` y los tres archivos YAML, validando todo.

    Args:
        ruta_proyecto: Raíz del proyecto. Solo se pasa distinto en tests.
        forzar_recarga: Si es ``True``, ignora la configuración cacheada.

    Returns:
        Configuración validada y lista para usar.

    Raises:
        ConfigError: Si falta algún archivo, alguna variable obligatoria, o
            alguna regla de coherencia falla.
    """
    global _config_cacheada

    if _config_cacheada is not None and not forzar_recarga and ruta_proyecto is None:
        return _config_cacheada

    raiz = (ruta_proyecto or PROJECT_ROOT).resolve()

    # override=False: si la variable ya existe en el entorno del proceso
    # (por ejemplo, inyectada por systemd), esa gana sobre el archivo.
    load_dotenv(raiz / ".env", override=False)

    principal = _cargar_yaml(raiz / "config.yaml")
    riesgo = _cargar_yaml(raiz / "config" / "risk_config.yaml", resolver_variables=False)
    simbolos = _cargar_yaml(raiz / "config" / "symbols_config.yaml", resolver_variables=False)

    faltantes_seccion = [
        seccion
        for seccion in (
            "general",
            "interactive_brokers",
            "claude_api",
            "cost_optimization",
            "news_source",
            "scheduling",
            "health_check",
            "performance_reporting",
            "telegram",
            "state_files",
        )
        if seccion not in principal
    ]
    if faltantes_seccion:
        raise ConfigError(
            f"Faltan secciones en config.yaml: {', '.join(faltantes_seccion)}"
        )

    config = Config(
        general=principal["general"],
        interactive_brokers=principal["interactive_brokers"],
        claude_api=principal["claude_api"],
        cost_optimization=principal["cost_optimization"],
        news_source=principal["news_source"],
        scheduling=principal["scheduling"],
        health_check=principal["health_check"],
        performance_reporting=principal["performance_reporting"],
        telegram=principal["telegram"],
        state_files=principal["state_files"],
        risk=riesgo,
        symbols_detail=simbolos,
        project_root=raiz,
    )

    _validar_coherencia(config)

    if ruta_proyecto is None:
        _config_cacheada = config

    return config


def get_config() -> Config:
    """Devuelve la configuración cargada, cargándola la primera vez.

    Returns:
        Instancia única de :class:`Config`.
    """
    return load_config()


def reset_config_cache() -> None:
    """Limpia la configuración cacheada. Uso exclusivo de los tests."""
    global _config_cacheada
    _config_cacheada = None
