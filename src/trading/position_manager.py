"""Gestión y monitoreo de posiciones abiertas.

Responsabilidades:

* consultar las posiciones reales (IB) y las registradas a mano (TTWO en el broker secundario),
* calcular P&L no realizado y distancia a stop-loss y profit target,
* detectar posiciones **sin protección activa** y pedir que se reconstruya,
* respetar el estado ``pausado_por_discrepancia_cuenta``.

Sobre la discrepancia de cuenta
-------------------------------
Es la regla más importante de este módulo. Hay dos tipos de pausa y NO se
comportan igual:

* En ``pausado_manual`` (ya sea por ``/pausar`` o por un límite de riesgo) el
  monitoreo de posiciones **sigue funcionando**: la conexión a IB es la cuenta
  correcta, solo se decidió no abrir nada nuevo.
* En ``pausado_por_discrepancia_cuenta`` se suspende **toda** consulta de
  posiciones. IBGateway está conectado a una cuenta distinta a la esperada, así
  que ``ib.positions()`` devolvería datos de la cuenta equivocada. Actuar sobre
  esos datos sería peor que no tener datos.

El capital no queda desprotegido en ese estado: las órdenes GTC vinculadas por
OCA ya colocadas viven del lado del servidor de IB y siguen activas sin que el
bot tenga que vigilarlas. El riesgo de una discrepancia es de **integridad de
datos**, no de exposición financiera.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Any, Dict, List, Optional

from src.broker.ib_integration import IBIntegration, PosicionIB
from src.logger_config import get_logger
from src.timeutils import a_iso_utc
from src.trading.state_store import PosicionManual, TradingStateStore

logger = get_logger(__name__)


class TransicionHalt(str, Enum):
    """Cambio de estado de negociación de un instrumento entre dos muestreos.

    Sirve para notificar **solo en los cambios**, no en cada ciclo. Un halt
    prolongado (una suspensión de la SEC dura 10 días hábiles) generaría un
    aviso idéntico una y otra vez sin esta distinción.
    """

    SIN_CAMBIO = "sin_cambio"
    ENTRO_EN_HALT = "entro_en_halt"
    SIGUE_HALTED = "sigue_halted"
    SALIO_DE_HALT = "salio_de_halt"


@dataclass
class EstadoPosicion:
    """Fotografía completa de una posición abierta.

    Attributes:
        simbolo: Ticker.
        cantidad: Acciones en cartera.
        precio_entrada: Precio promedio de entrada.
        precio_actual: Último precio conocido.
        pnl_no_realizado: Ganancia o pérdida abierta, en dólares.
        pnl_no_realizado_pct: La misma cifra como porcentaje de la inversión.
        stop_loss: Nivel de stop activo, si se conoce.
        profit_target: Nivel de target activo, si se conoce.
        distancia_a_stop_pct: Cuánto falta para tocar el stop, en porcentaje.
        distancia_a_target_pct: Cuánto falta para tocar el target.
        tiene_proteccion_activa: ``True`` si hay stop y target vivos en IB.
        proteccion_desconocida: ``True`` si NO se pudieron consultar las órdenes
            de IB. Entonces ``tiene_proteccion_activa`` es ``False`` porque no se
            confirmó, **no porque falte**: una posición en este estado no se
            trata como desprotegida ni se le reconstruye el bracket.
        oca_group: Grupo OCA que comparten las protecciones.
        origen: ``"ib"`` o ``"manual"``.
        halted: ``True`` si IB reporta el instrumento detenido AHORA.
        halt_detectado_utc: Cuándo detectó el bot el halt por primera vez.
        cantidad_protegida_stop: Acciones que cubre el stop-loss vivo en IB.
        cantidad_protegida_target: Acciones que cubre el profit target vivo.
        advertencias: Señales que conviene mostrar al usuario.
    """

    simbolo: str
    cantidad: int
    precio_entrada: float
    precio_actual: float = 0.0
    pnl_no_realizado: float = 0.0
    pnl_no_realizado_pct: float = 0.0
    stop_loss: Optional[float] = None
    profit_target: Optional[float] = None
    distancia_a_stop_pct: Optional[float] = None
    distancia_a_target_pct: Optional[float] = None
    tiene_proteccion_activa: bool = False
    proteccion_desconocida: bool = False
    oca_group: str = ""
    origen: str = "ib"
    halted: bool = False
    halt_detectado_utc: Optional[str] = None
    cantidad_protegida_stop: int = 0
    cantidad_protegida_target: int = 0
    advertencias: List[str] = field(default_factory=list)

    @property
    def proteccion_sobredimensionada(self) -> bool:
        """``True`` si alguna orden de protección cubre MÁS acciones de las que hay.

        Es el caso peligroso del descuadre. Si el stop está dimensionado para
        2.242 acciones y solo tienes 50, al dispararse IB vendería 2.242: las 50
        que existen más 2.192 que no, abriendo una **posición corta no
        intencional** sin ningún límite de pérdida.

        Ocurre cuando un fill parcial deja vivas las órdenes hijas originales —
        por ejemplo si la cancelación de esas hijas falla, que es una petición
        asíncrona cuyo fallo solo se registra en el log.
        """
        if self.origen != "ib" or self.cantidad <= 0:
            return False
        cubierta = max(self.cantidad_protegida_stop, self.cantidad_protegida_target)
        return cubierta > abs(self.cantidad)

    @property
    def proteccion_insuficiente(self) -> bool:
        """``True`` si la protección cubre MENOS acciones de las que hay.

        Menos grave que el sobredimensionamiento —no abre posiciones cortas—
        pero deja una parte de la posición sin red de seguridad.
        """
        if self.origen != "ib" or self.cantidad <= 0:
            return False
        if not (self.cantidad_protegida_stop and self.cantidad_protegida_target):
            return False
        cubierta = min(self.cantidad_protegida_stop, self.cantidad_protegida_target)
        return cubierta < abs(self.cantidad)

    @property
    def proteccion_descuadrada(self) -> bool:
        """``True`` si la cantidad protegida no coincide con la posición real."""
        return self.proteccion_sobredimensionada or self.proteccion_insuficiente

    @property
    def precio_obsoleto(self) -> bool:
        """``True`` si ``precio_actual`` NO refleja el mercado de ahora.

        Durante un halt, IB sigue devolviendo el **último precio negociado antes
        de la suspensión**. Es un número real, pero de otro momento — y sin esta
        marca se presentaría como si fuera actual.

        Consecuencia práctica: todo P&L calculado sobre él es igualmente
        obsoleto. Mostrarlo sin advertirlo dejaría al usuario leyendo
        "NVDA −2%, todo normal" mientras el instrumento está suspendido por una
        investigación.
        """
        return self.halted

    def como_detalle(self) -> Dict[str, Any]:
        """Serializa la posición para el journal, Telegram o Claude.

        Returns:
            Diccionario con los campos numéricos ya redondeados. Incluye las
            marcas de obsolescencia para que Claude tampoco razone sobre un
            precio congelado creyéndolo actual.
        """
        return {
            "simbolo": self.simbolo,
            "cantidad": self.cantidad,
            "precio_entrada": round(self.precio_entrada, 2),
            "precio_actual": round(self.precio_actual, 2),
            "precio_obsoleto": self.precio_obsoleto,
            "instrumento_halted": self.halted,
            "halt_detectado_utc": self.halt_detectado_utc,
            "pnl_no_realizado": round(self.pnl_no_realizado, 2),
            "pnl_no_realizado_pct": round(self.pnl_no_realizado_pct, 2),
            "stop_loss": round(self.stop_loss, 2) if self.stop_loss else None,
            "profit_target": round(self.profit_target, 2) if self.profit_target else None,
            "distancia_a_stop_pct": (
                round(self.distancia_a_stop_pct, 2) if self.distancia_a_stop_pct else None
            ),
            "distancia_a_target_pct": (
                round(self.distancia_a_target_pct, 2) if self.distancia_a_target_pct else None
            ),
            "tiene_proteccion_activa": self.tiene_proteccion_activa,
            "origen": self.origen,
        }


class PositionManager:
    """Consulta y monitorea las posiciones abiertas.

    Attributes:
        ib: Cliente de Interactive Brokers.
        estado: Almacén de estado de trading (pausa y posiciones manuales).
        config: Configuración global.
    """

    def __init__(
        self,
        ib: IBIntegration,
        estado: TradingStateStore,
        config: Any,
    ) -> None:
        """Inicializa el gestor de posiciones.

        Args:
            ib: Cliente de Interactive Brokers.
            estado: Almacén de estado de trading.
            config: Configuración global.
        """
        self.ib = ib
        self.estado = estado
        self.config = config

        # Niveles de protección conocidos por símbolo. Se rellena al ejecutar
        # una entrada y sirve para detectar posiciones que perdieron su bracket.

    # ------------------------------------------------------------- permisos
    def consultas_permitidas(self) -> tuple[bool, str]:
        """Indica si se puede consultar posiciones en este momento.

        Returns:
            Tupla ``(permitido, motivo)``. En
            ``pausado_por_discrepancia_cuenta`` devuelve ``False``.
        """
        pausa = self.estado.obtener_pausa()
        if pausa.bloquea_consultas_de_posiciones:
            return False, (
                "El bot está en estado 'pausado_por_discrepancia_cuenta'. IBGateway está "
                "conectado a una cuenta distinta a la esperada, así que cualquier consulta de "
                "posiciones devolvería datos de la cuenta equivocada y se suspende por "
                "completo. Las órdenes de protección GTC con vínculo OCA ya colocadas siguen "
                "activas del lado de IB: el capital no está desprotegido. Corrige la cuenta "
                "conectada y usa /reanudar."
            )
        return True, ""

    # ------------------------------------------------------------ consultas
    def obtener_posiciones_ib(self) -> Optional[Dict[str, PosicionIB]]:
        """Consulta las posiciones que reporta IB.

        Con una discrepancia de cuenta activa devuelve ``None``, no ``{}``: ahí
        las posiciones que se verían podrían ser de otra cuenta, así que el
        estado honesto es "no lo sé", no "no hay ninguna". Era el segundo camino
        ambiguo de esta función y se cerró el 13/10/2026 junto con el de la capa
        de transporte.

        Returns:
            Diccionario ``{simbolo: PosicionIB}``, o ``None`` si no se pudo
            preguntar —consultas suspendidas, sin sesión, o IB sin contestar—.
        """
        permitido, motivo = self.consultas_permitidas()
        if not permitido:
            logger.warning("Consulta de posiciones bloqueada: %s", motivo)
            return None
        return self.ib.obtener_posiciones()

    def obtener_posiciones_manuales(self) -> Dict[str, PosicionManual]:
        """Devuelve las posiciones registradas a mano por el usuario.

        Estas NO se ven afectadas por la discrepancia de cuenta: viven en el
        archivo de estado del bot, no en IB, así que siguen siendo fiables.

        Se leen TODAS las declaradas, sin filtrar por símbolos habilitados.
        Hasta el 05/10/2026 esto iteraba ``simbolos_habilitados()``, así que al
        reducir el universo de 16 a 8 símbolos la posición de TTWO en el broker secundario se
        habría vuelto invisible — y el comando que la declara existe justo para
        contarle al bot un riesgo que no puede ver. El tope de posiciones
        simultáneas habría dejado de contarla, y el bot podría abrir ocho
        creyendo que son ocho cuando son nueve.

        Returns:
            Diccionario ``{simbolo: PosicionManual}``.
        """
        return self.estado.todas_las_posiciones_manuales()

    def hay_posicion_abierta(self, simbolo: str) -> bool:
        """Indica si existe posición abierta en un símbolo, de cualquier origen.

        Args:
            simbolo: Ticker.

        **Si no se pudo preguntar a IB devuelve ``True``**, no ``False``. Sus
        tres llamadores usan la respuesta para decidir si nace una entrada
        nueva, así que "no lo sé" tiene que empujar hacia "ya hay algo ahí": un
        ``False`` por ignorancia abriría una segunda posición en un símbolo que
        quizá ya la tiene. La dirección se verificó en los tres sitios
        (``strategy.py`` 411 y 514, ``trade_controller.py`` 541) antes de
        elegirla.

        Esto NO es la guarda que de verdad protege el apilamiento —esa vive en
        ``RiskManager.calcular_tamano_posicion``, que rechaza unas posiciones
        desconocidas antes de dimensionar nada—. Aquí solo se evita generar una
        recomendación que luego se bloquearía.

        Returns:
            ``True`` si hay exposición abierta según IB o según el registro
            manual, y también si no se pudo consultar a IB.
        """
        posiciones = self.obtener_posiciones_ib()
        if posiciones is None:
            logger.warning(
                "No se pudo saber si %s tiene posición en IB. Se asume que SÍ "
                "para no abrir una segunda.",
                simbolo,
            )
            return True
        if simbolo in posiciones:
            return True
        return self.estado.obtener_posicion_manual(simbolo) is not None

    # ------------------------------------------------------------ monitoreo
    def registrar_niveles(self, simbolo: str, stop_loss: float, profit_target: float) -> None:
        """Guarda en memoria los niveles de protección de una posición.

        Args:
            simbolo: Ticker.
            stop_loss: Nivel de stop colocado.
            profit_target: Nivel de target colocado.
        """
        self.estado.guardar_niveles(simbolo, stop_loss, profit_target)

    # ------------------------------------------------------ estado de halt
    @staticmethod
    def _clave_halt(simbolo: str) -> str:
        """Clave con la que se persiste el estado de halt de un símbolo.

        Args:
            simbolo: Ticker.

        Returns:
            Clave para el almacén de alertas repetidas.
        """
        return f"halt:{simbolo}"

    def momento_deteccion_halt(self, simbolo: str) -> Optional[str]:
        """Cuándo se detectó por primera vez el halt vigente de un símbolo.

        Es una lectura pura: no altera el estado.

        Args:
            simbolo: Ticker.

        Returns:
            Instante ISO-8601 UTC, o ``None`` si el símbolo no está marcado como
            halted en el estado persistido.
        """
        momento = self.estado.obtener_alerta_repetida(self._clave_halt(simbolo))
        return a_iso_utc(momento) if momento else None

    def procesar_transicion_halt(self, simbolo: str, esta_halted: bool) -> TransicionHalt:
        """Registra el estado de halt y devuelve si hubo transición.

        Es lo que permite **notificar solo en los cambios de estado** en vez de
        en cada ciclo. Se apoya en el almacén de alertas repetidas que ya existía
        para las alertas críticas: la presencia de la clave significa "este
        símbolo estaba halted la última vez que miramos", y su valor es el
        instante de la primera detección.

        A diferencia de :meth:`momento_deteccion_halt`, este método **sí muta**
        el estado persistido, así que se llama de forma explícita desde los
        flujos que notifican — nunca como efecto secundario de una lectura.

        Args:
            simbolo: Ticker.
            esta_halted: Estado observado ahora mismo.

        Returns:
            La transición detectada.
        """
        clave = self._clave_halt(simbolo)
        estaba_halted = self.estado.obtener_alerta_repetida(clave) is not None

        if esta_halted and not estaba_halted:
            self.estado.registrar_alerta_repetida(clave)
            logger.warning("%s ENTRÓ en halt.", simbolo)
            return TransicionHalt.ENTRO_EN_HALT

        if esta_halted and estaba_halted:
            return TransicionHalt.SIGUE_HALTED

        if not esta_halted and estaba_halted:
            self.estado.limpiar_alerta_repetida(clave)
            logger.info("%s SALIÓ del halt: vuelve a negociarse.", simbolo)
            return TransicionHalt.SALIO_DE_HALT

        return TransicionHalt.SIN_CAMBIO

    def niveles_conocidos(self, simbolo: str) -> Optional[Dict[str, float]]:
        """Devuelve los niveles de protección guardados de un símbolo.

        Args:
            simbolo: Ticker.

        Returns:
            Diccionario con ``stop_loss`` y ``profit_target``, o ``None`` si no
            se conocen. Desde que se persisten, un reinicio del servicio ya
            no los pierde.
        """
        return self.estado.leer_niveles(simbolo)

    def olvidar_niveles(self, simbolo: str) -> None:
        """Elimina los niveles guardados de un símbolo ya cerrado.

        Args:
            simbolo: Ticker.
        """
        self.estado.olvidar_niveles(simbolo)

    def recuperar_niveles_desde_ib(self, simbolo: str) -> Optional[Dict[str, float]]:
        """Deduce los niveles leyendo las órdenes de protección vivas en IB.

        Autorreparación. Si hay una posición abierta pero el bot no recuerda
        sus niveles, la información sigue estando en IB: el precio de disparo
        del stop y el límite del target **son** los niveles. Recuperarlos de
        ahí es más fiable que pedírselos a una persona.

        Cubre los dos modos en que se perdieron el 21/08/2026: un reinicio del
        servicio (cuando aún vivían en memoria) y un falso cierre que llamó a
        ``olvidar_niveles`` sobre una posición viva.

        Args:
            simbolo: Ticker.

        Returns:
            Los niveles recuperados y ya persistidos, o ``None`` si en IB no
            hay ambas patas. Con una sola pata no se inventa la otra: eso es
            justo el caso de protección incompleta que hay que denunciar, no
            rellenar.
        """
        stop: Optional[float] = None
        target: Optional[float] = None

        # Sin respuesta de IB no hay niveles que recuperar: el mismo resultado
        # que "no se encontraron", y quien llama ya lo trata como tal.
        for trade in self.ib.obtener_ordenes_abiertas() or []:
            if trade.contract.symbol != simbolo:
                continue
            orden = trade.order
            if str(getattr(orden, "action", "")).upper() != "SELL":
                continue

            tipo = str(getattr(orden, "orderType", "")).upper()
            if tipo in ("STP", "STP LMT"):
                precio = float(getattr(orden, "auxPrice", 0) or 0)
                if precio > 0:
                    stop = precio
            elif tipo == "LMT":
                precio = float(getattr(orden, "lmtPrice", 0) or 0)
                if precio > 0:
                    target = precio

        if stop is None or target is None:
            return None

        self.estado.guardar_niveles(simbolo, stop, target)
        logger.info(
            "Niveles de %s recuperados de las órdenes vivas en IB: stop %.2f, target %.2f.",
            simbolo,
            stop,
            target,
        )
        return {"stop_loss": stop, "profit_target": target}

    def _ordenes_de_proteccion_activas(self, simbolo: str) -> Dict[str, Any]:
        """Busca en IB las órdenes de venta vivas de un símbolo.

        Devuelve también las **cantidades**, no solo si existen. Saber que hay un
        stop-loss no basta: un stop dimensionado para más acciones de las que
        tienes intentaría vender lo que no existe, abriendo una posición corta no
        intencional — el mismo daño que causa un stop huérfano sin vínculo OCA,
        por otra vía.

        Args:
            simbolo: Ticker.

        Returns:
            Diccionario con ``tiene_stop``, ``tiene_target``, ``oca_group``,
            ``cantidad_stop`` y ``cantidad_target``.
        """
        tiene_stop = False
        tiene_target = False
        oca_group = ""
        cantidad_stop = 0
        cantidad_target = 0

        ordenes = self.ib.obtener_ordenes_abiertas()
        if ordenes is None:
            # NO SE SABE, que es distinto de "no hay". Tratarlo como "no hay"
            # declaraba la posición desprotegida y disparaba la reconstrucción
            # del bracket: ver `IBIntegration.obtener_ordenes_abiertas`.
            return {
                "tiene_stop": False,
                "tiene_target": False,
                "oca_group": "",
                "cantidad_stop": 0,
                "cantidad_target": 0,
                "desconocida": True,
            }

        for trade in ordenes:
            if trade.contract.symbol != simbolo:
                continue
            orden = trade.order
            if str(orden.action).upper() != "SELL":
                continue

            cantidad = int(getattr(orden, "totalQuantity", 0) or 0)
            tipo = str(getattr(orden, "orderType", "")).upper()
            if tipo in ("STP", "STP LMT"):
                tiene_stop = True
                cantidad_stop += cantidad
            elif tipo in ("LMT",):
                tiene_target = True
                cantidad_target += cantidad
            oca_group = str(getattr(orden, "ocaGroup", "") or oca_group)

        return {
            "tiene_stop": tiene_stop,
            "tiene_target": tiene_target,
            "oca_group": oca_group,
            "cantidad_stop": cantidad_stop,
            "cantidad_target": cantidad_target,
            "desconocida": False,
        }

    def evaluar_posicion(
        self,
        simbolo: str,
        precio_actual: Optional[float] = None,
    ) -> Optional[EstadoPosicion]:
        """Construye la fotografía completa de una posición abierta.

        Args:
            simbolo: Ticker.
            precio_actual: Precio a usar. Si es ``None``, se consulta a IB.

        Returns:
            El estado de la posición, o ``None`` si no hay posición abierta o
            las consultas están suspendidas.
        """
        permitido, motivo = self.consultas_permitidas()
        if not permitido:
            logger.warning("evaluar_posicion(%s) bloqueado: %s", simbolo, motivo)
            return None

        posiciones_ib = self.ib.obtener_posiciones()
        if posiciones_ib is None:
            # Mismo contrato que arriba: sin datos no se evalúa. Responder con
            # el registro manual a secas afirmaría "no hay nada en IB", que es
            # justo la afirmación que falta poder hacer.
            logger.warning(
                "evaluar_posicion(%s) sin datos: IB no devolvió posiciones.", simbolo
            )
            return None

        posicion_manual = self.estado.obtener_posicion_manual(simbolo)

        if simbolo in posiciones_ib:
            posicion = posiciones_ib[simbolo]
            cantidad = posicion.cantidad
            precio_entrada = posicion.precio_promedio
            origen = "ib"
        elif posicion_manual is not None:
            cantidad = posicion_manual.cantidad
            precio_entrada = posicion_manual.precio_entrada
            origen = "manual"
        else:
            return None

        # Se usa consultar_mercado en vez de obtener_precio_actual porque trae
        # además el estado de halt, y es la MISMA petición a IB: muestrear el
        # halt aquí no cuesta una llamada extra.
        if precio_actual is None:
            estado_mercado = self.ib.consultar_mercado(simbolo)
            precio_actual = estado_mercado.precio or 0.0
            halted = estado_mercado.esta_halted
        else:
            # El llamador ya traía el precio; no se vuelve a consultar IB.
            halted = False

        estado = EstadoPosicion(
            simbolo=simbolo,
            cantidad=cantidad,
            precio_entrada=precio_entrada,
            precio_actual=precio_actual,
            origen=origen,
            halted=halted,
            halt_detectado_utc=self.momento_deteccion_halt(simbolo) if halted else None,
        )

        if precio_actual > 0 and precio_entrada > 0:
            estado.pnl_no_realizado = (precio_actual - precio_entrada) * cantidad
            estado.pnl_no_realizado_pct = (precio_actual - precio_entrada) / precio_entrada * 100

        if estado.halted:
            estado.advertencias.append(
                f"{simbolo} está HALTED: el precio mostrado es el último negociado antes de "
                f"la suspensión, no el de ahora. El P&L calculado sobre él tampoco es actual."
            )
            estado.advertencias.append(
                "Tus órdenes de protección GTC siguen colocadas en IB, pero NO pueden "
                "ejecutarse mientras el instrumento esté detenido: no hay mercado donde "
                "hacerlo. A la reapertura el precio puede saltar por encima del stop."
            )

        niveles = self.estado.leer_niveles(simbolo) or {}
        estado.stop_loss = niveles.get("stop_loss")
        estado.profit_target = niveles.get("profit_target")

        if estado.stop_loss and precio_actual > 0:
            estado.distancia_a_stop_pct = (precio_actual - estado.stop_loss) / precio_actual * 100
        if estado.profit_target and precio_actual > 0:
            estado.distancia_a_target_pct = (
                (estado.profit_target - precio_actual) / precio_actual * 100
            )

        # La protección solo se comprueba para posiciones que viven en IB.
        # Una posición manual de TTWO en el broker secundario no tiene órdenes en IB por diseño.
        if origen == "ib":
            proteccion = self._ordenes_de_proteccion_activas(simbolo)
            estado.proteccion_desconocida = bool(proteccion.get("desconocida"))
            estado.tiene_proteccion_activa = (
                proteccion["tiene_stop"] and proteccion["tiene_target"]
            )
            estado.oca_group = proteccion["oca_group"]
            estado.cantidad_protegida_stop = proteccion["cantidad_stop"]
            estado.cantidad_protegida_target = proteccion["cantidad_target"]

            if estado.proteccion_desconocida:
                estado.advertencias.append(
                    f"No se pudieron consultar las órdenes de {simbolo} en IB. Su "
                    f"protección no está CONFIRMADA, que no es lo mismo que ausente: "
                    f"las órdenes GTC siguen en IB aunque el bot no pueda verlas ahora."
                )
            elif not estado.tiene_proteccion_activa:
                estado.advertencias.append(
                    f"{simbolo} tiene {cantidad} acciones abiertas pero NO se detectaron "
                    f"ambas órdenes de protección activas en IB (stop: "
                    f"{'sí' if proteccion['tiene_stop'] else 'NO'}, target: "
                    f"{'sí' if proteccion['tiene_target'] else 'NO'})."
                )
            elif estado.proteccion_sobredimensionada:
                estado.advertencias.append(
                    f"🚨 {simbolo}: la protección cubre MÁS acciones de las que tienes "
                    f"(stop {estado.cantidad_protegida_stop}, target "
                    f"{estado.cantidad_protegida_target}, posición real {cantidad}). Si se "
                    f"dispara, IB intentaría vender acciones que no existen y abriría una "
                    f"posición CORTA no intencional."
                )
            elif estado.proteccion_insuficiente:
                estado.advertencias.append(
                    f"⚠️ {simbolo}: la protección solo cubre "
                    f"{min(estado.cantidad_protegida_stop, estado.cantidad_protegida_target)} "
                    f"de {cantidad} acciones. El resto está sin red de seguridad."
                )
        else:
            estado.tiene_proteccion_activa = False
            estado.advertencias.append(
                f"{simbolo} es una posición registrada manualmente (broker secundario). El bot no puede "
                f"verificar ni gestionar su protección: eso lo administras tú en tu broker."
            )

        # Avisos de proximidad, útiles para el informe de estado actual.
        umbrales = self.config.symbol_config(simbolo).get("filtro_local", {})
        umbral_stop = float(umbrales.get("distancia_a_stop_pct_alerta", 2.0))
        umbral_target = float(umbrales.get("distancia_a_target_pct_alerta", 2.0))

        if estado.distancia_a_stop_pct is not None and estado.distancia_a_stop_pct <= umbral_stop:
            estado.advertencias.append(
                f"El precio está a {estado.distancia_a_stop_pct:.1f}% del stop-loss."
            )
        if (
            estado.distancia_a_target_pct is not None
            and estado.distancia_a_target_pct <= umbral_target
        ):
            estado.advertencias.append(
                f"El precio está a {estado.distancia_a_target_pct:.1f}% del profit target."
            )

        return estado

    def evaluar_todas(self) -> Dict[str, EstadoPosicion]:
        """Evalúa todas las posiciones abiertas de los símbolos habilitados.

        Returns:
            Diccionario ``{simbolo: EstadoPosicion}``. Vacío si las consultas
            están suspendidas por discrepancia de cuenta.
        """
        permitido, motivo = self.consultas_permitidas()
        if not permitido:
            logger.info("Monitoreo de posiciones suspendido: %s", motivo)
            return {}

        # La UNIÓN de los símbolos habilitados y los que tienen posición de
        # verdad. Hasta el 05/10/2026 solo iteraba los habilitados, así que
        # deshabilitar un símbolo con posición abierta la dejaba sin monitoreo:
        # sin P&L, sin detección de halt y sin reconstrucción de bracket
        # perdido. El bracket GTC en IB sobrevive —para eso es GTC— pero el bot
        # dejaba de verla.
        #
        # Una posición que EXISTE hay que vigilarla, esté o no su símbolo en el
        # universo de trading. Son dos preguntas distintas: si el bot puede
        # ABRIR ahí, y si tiene algo abierto ahí.
        simbolos = list(self.config.simbolos_habilitados())
        # Sin respuesta de IB se monitorea el universo habilitado más lo
        # declarado a mano. Es una lista MENOR que la real si había una posición
        # fuera del universo, y queda registrada: mejor una lista corta que
        # reventar el monitoreo entero.
        posiciones_ib = self.obtener_posiciones_ib()
        if posiciones_ib is None:
            logger.warning(
                "Lista de monitoreo sin datos de IB: se usa el universo "
                "habilitado y las posiciones manuales."
            )
            posiciones_ib = {}
        for extra in set(posiciones_ib) | set(
            self.obtener_posiciones_manuales()
        ):
            if extra not in simbolos:
                logger.info(
                    "%s tiene posición abierta y no está en el universo habilitado; "
                    "se monitorea igual.",
                    extra,
                )
                simbolos.append(extra)

        resultado: Dict[str, EstadoPosicion] = {}
        for simbolo in simbolos:
            estado = self.evaluar_posicion(simbolo)
            if estado is not None:
                resultado[simbolo] = estado
        return resultado

    def posiciones_sin_proteccion(self) -> List[EstadoPosicion]:
        """Devuelve las posiciones de IB que perdieron su bracket.

        Returns:
            Lista de posiciones abiertas en IB sin ambas órdenes de protección
            activas. Vacía si las consultas están suspendidas.
        """
        # Una posición con la protección DESCONOCIDA no entra: reconstruirle el
        # bracket con las órdenes sin consultar puede poner un segundo juego
        # encima del que sigue vivo en IB. Ver `obtener_ordenes_abiertas`.
        return [
            estado
            for estado in self.evaluar_todas().values()
            if estado.origen == "ib"
            and not estado.tiene_proteccion_activa
            and not estado.proteccion_desconocida
        ]

    def posiciones_con_proteccion_descuadrada(self) -> List[EstadoPosicion]:
        """Devuelve las posiciones cuya protección no cuadra con su tamaño.

        Es una lista **separada** de :meth:`posiciones_sin_proteccion` a
        propósito. Aquella alimenta la reconstrucción automática del bracket;
        esta NO debe hacerlo.

        El motivo: aquí las órdenes de protección **existen**, solo que con la
        cantidad equivocada. Colocar un bracket nuevo encima dejaría dos juegos
        de órdenes vivas sobre la misma posición y empeoraría el problema. Y
        cancelar las existentes automáticamente significaría dejar la posición
        desnuda durante la operación, por decisión del bot, en un estado que ya
        indica que algo salió mal.

        Se prefiere avisar y que decida una persona.

        Returns:
            Lista de posiciones con protección descuadrada.
        """
        return [
            estado
            for estado in self.evaluar_todas().values()
            if estado.origen == "ib"
            and estado.tiene_proteccion_activa
            and estado.proteccion_descuadrada
        ]

    # ---------------------------------------------------------- fills parciales
    def ajustar_por_fill_parcial(
        self,
        simbolo: str,
        cantidad_solicitada: int,
        cantidad_ejecutada: int,
        precio_promedio: float,
    ) -> Dict[str, Any]:
        """Registra un fill parcial y devuelve los datos ya corregidos.

        La regla es sencilla y absoluta: a partir de aquí, **todos** los
        cálculos usan la cantidad realmente ejecutada. Seguir usando la
        cantidad solicitada haría que el stop protegiera acciones que no
        existen y que el P&L reportado fuera falso.

        Args:
            simbolo: Ticker.
            cantidad_solicitada: Acciones pedidas originalmente.
            cantidad_ejecutada: Acciones realmente compradas.
            precio_promedio: Precio promedio de ejecución.

        Returns:
            Diccionario con la discrepancia descrita y la cantidad efectiva.
        """
        faltante = cantidad_solicitada - cantidad_ejecutada
        logger.warning(
            "Fill parcial en %s: %s/%s acciones a $%.2f. Faltaron %s.",
            simbolo,
            cantidad_ejecutada,
            cantidad_solicitada,
            precio_promedio,
            faltante,
        )
        return {
            "simbolo": simbolo,
            "cantidad_solicitada": cantidad_solicitada,
            "cantidad_ejecutada": cantidad_ejecutada,
            "cantidad_faltante": faltante,
            "precio_promedio": precio_promedio,
            "mensaje": (
                f"Orden parcialmente llenada: {cantidad_ejecutada}/{cantidad_solicitada} "
                f"acciones {simbolo} a ${precio_promedio:.2f}."
            ),
        }

    # ---------------------------------------------------------------- utilidad
    def fecha_mercado_actual(self) -> date:
        """Devuelve la fecha de mercado de hoy.

        Returns:
            Fecha en zona de mercado (New York).
        """
        return self.ib.ahora().astimezone(self.config.market_timezone).date()
