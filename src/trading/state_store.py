"""Estado persistente de trading (``state/trading_state.json``).

Este archivo es **exclusivo de trading-bot.service**. health-check.service
nunca lo escribe: ese servicio solo toca ``state/connection_status.json``.
Mantenerlos separados evita condiciones de carrera entre dos procesos
independientes escribiendo el mismo archivo.

Contiene tres cosas que deben sobrevivir a un reinicio del servicio:

1. **El estado de pausa**, distinguiendo explícitamente entre
   ``pausado_manual`` y ``pausado_por_discrepancia_cuenta``. No es un booleano
   genérico: los dos estados tienen comportamientos distintos y confundirlos
   tendría consecuencias reales (ver :class:`EstadoPausa`).
2. **Las recomendaciones pendientes** de aprobación por Telegram, con su
   timestamp de expiración.
3. **Las posiciones registradas a mano** (TTWO en el broker secundario), que el bot no puede
   ver por API pero sí debe tener en cuenta para prevenir apilamiento.

Nota de arquitectura: este archivo no aparecía en la estructura original.
Se extrajo porque cuatro módulos (``trade_controller``, ``position_manager``,
``risk_manager`` y ``telegram``) necesitan leer y escribir el mismo estado, y
tenerlo dentro de cualquiera de ellos creaba importaciones circulares.
Ver docs/ARCHITECTURE.md.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger_config import get_logger
from src.timeutils import a_iso_utc, ahora_utc, desde_iso_utc

logger = get_logger(__name__)


class EstadoPausa(str, Enum):
    """Estados de pausa del bot.

    Son tres valores distintos y NO intercambiables:

    * ``ACTIVO``: operación normal.
    * ``PAUSADO_MANUAL``: activado por ``/pausar`` **o** automáticamente por
      ``risk_manager`` al tocar un límite de riesgo. Se detienen las entradas
      nuevas, pero el monitoreo de posiciones ya abiertas SIGUE activo: la
      conexión a IB es la cuenta correcta, solo se decidió no abrir nada más.
    * ``PAUSADO_POR_DISCREPANCIA_CUENTA``: IBGateway está conectado a una
      cuenta que no es la esperada. Aquí se suspende **toda** consulta de
      posiciones, no solo las entradas, porque los datos que devolvería IB
      serían de la cuenta equivocada. El capital sigue protegido: las órdenes
      GTC con vínculo OCA ya colocadas viven del lado de IB y no dependen de
      que el bot las vigile.
    """

    ACTIVO = "activo"
    PAUSADO_MANUAL = "pausado_manual"
    PAUSADO_POR_DISCREPANCIA_CUENTA = "pausado_por_discrepancia_cuenta"


class OrigenPausa(str, Enum):
    """Quién o qué disparó la pausa.

    Importa para el mensaje que se le manda al usuario, pero NO cambia el
    comportamiento: ``USUARIO`` y ``LIMITE_RIESGO`` producen exactamente el
    mismo estado ``PAUSADO_MANUAL``, con el mismo comportamiento. Esa
    unificación es un requisito explícito del sistema.
    """

    NINGUNO = "ninguno"
    USUARIO = "usuario"
    LIMITE_RIESGO = "limite_riesgo"
    VALIDACION_CUENTA = "validacion_cuenta"


class TipoRecomendacion(str, Enum):
    """Naturaleza de una recomendación enviada por Telegram.

    * ``NUEVA_ENTRADA``: es la única que ``/execute`` puede ejecutar.
    * ``ESTADO_ACTUAL``: informe sobre una posición ya abierta (P&L no
      realizado, distancia a stop y target, si mantenerla sigue teniendo
      sentido). ``/execute`` la rechaza siempre: aceptarla sería apilar
      exposición sobre una posición existente.
    """

    NUEVA_ENTRADA = "nueva_entrada"
    ESTADO_ACTUAL = "estado_actual"


class AccionRecomendada(str, Enum):
    """Acción concreta que sugiere el análisis."""

    COMPRAR = "COMPRAR"
    MANTENER = "MANTENER"
    ESPERAR = "ESPERAR"
    CERRAR = "CERRAR"


@dataclass
class Recomendacion:
    """Una recomendación generada por un ciclo de análisis.

    Attributes:
        id: Identificador único, usado en logs y en el journal.
        simbolo: Ticker al que aplica.
        tipo: ``nueva_entrada`` o ``estado_actual``.
        accion: Acción sugerida.
        cantidad: Número de acciones calculado por el risk manager. Cero en
            recomendaciones de tipo ``estado_actual``.
        precio_referencia: Precio con el que se hicieron los cálculos.
        stop_loss: Nivel de stop propuesto y ya validado.
        profit_target: Nivel de target propuesto y ya validado.
        confianza: Confianza del análisis, de 0 a 1.
        razonamiento: Explicación breve, en español, para el usuario.
        ciclo: Qué ciclo la generó (``viernes_preanalisis``,
            ``lunes_premarket``, ``reanalisis``).
        generada_utc: Instante de generación, ISO-8601 UTC.
        valida_hasta_utc: Instante de expiración, ISO-8601 UTC.
        ejecutable: ``True`` solo si el símbolo puede operarse vía IB y el
            tipo es ``nueva_entrada``.
        indicadores_a_favor: Cuántos indicadores apoyaron la señal.
        metadatos: Información libre adicional (noticias, correlación...).
        expiracion_registrada: ``True`` cuando su caducidad ya quedó escrita en
            la bitácora. Existe para que el barrido, que corre cada minuto, no
            registre el mismo hecho una y otra vez.
    """

    id: str
    simbolo: str
    tipo: str
    accion: str
    cantidad: int
    precio_referencia: float
    stop_loss: Optional[float]
    profit_target: Optional[float]
    confianza: float
    razonamiento: str
    ciclo: str
    generada_utc: str
    valida_hasta_utc: str
    ejecutable: bool = False
    indicadores_a_favor: int = 0
    metadatos: Dict[str, Any] = field(default_factory=dict)
    expiracion_registrada: bool = False

    def esta_expirada(self, momento: Optional[datetime] = None) -> bool:
        """Indica si la recomendación ya pasó su ventana de validez.

        Args:
            momento: Instante contra el que comparar. Por defecto, ahora.

        Returns:
            ``True`` si ya expiró.
        """
        ahora = momento or ahora_utc()
        limite = desde_iso_utc(self.valida_hasta_utc)
        if limite is None:  # pragma: no cover - defensivo
            return True
        return ahora >= limite

    @property
    def horas_de_validez(self) -> Optional[float]:
        """Cuántas horas vivió esta recomendación, según sus propios timestamps.

        Se deriva del registro en vez de leerse de la configuración porque la
        vigencia es POR CICLO: una del lunes vive 4 horas y una del viernes 2.
        Leer el valor general para explicar por qué caducó una del lunes daría un
        dato falso justo en el mensaje que tiene que explicarlo.

        Returns:
            Las horas, o ``None`` si algún timestamp no se puede interpretar.
        """
        generada = desde_iso_utc(self.generada_utc)
        limite = desde_iso_utc(self.valida_hasta_utc)
        if generada is None or limite is None:  # pragma: no cover - defensivo
            return None
        return (limite - generada).total_seconds() / 3600

    def minutos_restantes(self, momento: Optional[datetime] = None) -> int:
        """Minutos que le quedan de vigencia.

        Args:
            momento: Instante contra el que comparar. Por defecto, ahora.

        Returns:
            Minutos restantes, o 0 si ya expiró.
        """
        ahora = momento or ahora_utc()
        limite = desde_iso_utc(self.valida_hasta_utc)
        if limite is None:  # pragma: no cover - defensivo
            return 0
        restante = (limite - ahora).total_seconds() / 60
        return max(0, int(restante))

    @classmethod
    def crear(
        cls,
        simbolo: str,
        tipo: TipoRecomendacion,
        accion: AccionRecomendada,
        cantidad: int,
        precio_referencia: float,
        stop_loss: Optional[float],
        profit_target: Optional[float],
        confianza: float,
        razonamiento: str,
        ciclo: str,
        horas_validez: float,
        ejecutable: bool = False,
        indicadores_a_favor: int = 0,
        metadatos: Optional[Dict[str, Any]] = None,
    ) -> "Recomendacion":
        """Construye una recomendación con sus timestamps ya calculados.

        Args:
            simbolo: Ticker.
            tipo: Tipo de recomendación.
            accion: Acción sugerida.
            cantidad: Acciones calculadas.
            precio_referencia: Precio usado en los cálculos.
            stop_loss: Nivel de stop validado.
            profit_target: Nivel de target validado.
            confianza: Confianza de 0 a 1.
            razonamiento: Texto para el usuario.
            ciclo: Ciclo que la generó.
            horas_validez: Cuántas horas dura vigente.
            ejecutable: Si ``/execute`` puede actuar sobre ella.
            indicadores_a_favor: Confluencia técnica alcanzada.
            metadatos: Información adicional.

        Returns:
            La recomendación lista para persistir.
        """
        generada = ahora_utc()
        return cls(
            id=f"{simbolo}-{generada.strftime('%Y%m%d%H%M%S')}",
            simbolo=simbolo,
            tipo=tipo.value,
            accion=accion.value,
            cantidad=cantidad,
            precio_referencia=precio_referencia,
            stop_loss=stop_loss,
            profit_target=profit_target,
            confianza=confianza,
            razonamiento=razonamiento,
            ciclo=ciclo,
            generada_utc=a_iso_utc(generada),
            valida_hasta_utc=a_iso_utc(generada + timedelta(hours=horas_validez)),
            ejecutable=ejecutable,
            indicadores_a_favor=indicadores_a_favor,
            metadatos=metadatos or {},
        )


@dataclass
class PosicionManual:
    """Posición abierta fuera de IB, registrada por el usuario vía Telegram.

    TTWO se opera a mano en el broker secundario, así que el bot no puede verla con
    ``ib.positions()``. El usuario la registra con ``/ttwo_abierta`` y la
    cierra con ``/ttwo_cerrada``. Ese registro alimenta la prevención de
    apilamiento igual que una posición real de IB.

    Attributes:
        simbolo: Ticker.
        cantidad: Acciones en poder del usuario.
        precio_entrada: Precio promedio de entrada declarado.
        abierta_utc: Cuándo se registró la apertura.
        nota: Comentario libre del usuario.
    """

    simbolo: str
    cantidad: int
    precio_entrada: float
    abierta_utc: str
    nota: str = ""


@dataclass
class EstadoDePausa:
    """Snapshot del estado de pausa del bot.

    Attributes:
        estado: Uno de los valores de :class:`EstadoPausa`.
        origen: Quién lo disparó.
        motivo: Texto legible para el usuario.
        desde_utc: Cuándo entró en este estado.
        ultima_alerta_utc: Última vez que se repitió la alerta crítica.
        detalle: Datos extra (por ejemplo, cuenta esperada vs. cuenta real).
    """

    estado: str = EstadoPausa.ACTIVO.value
    origen: str = OrigenPausa.NINGUNO.value
    motivo: str = ""
    desde_utc: Optional[str] = None
    ultima_alerta_utc: Optional[str] = None
    detalle: Dict[str, Any] = field(default_factory=dict)

    @property
    def esta_pausado(self) -> bool:
        """``True`` si el bot está en cualquier tipo de pausa."""
        return self.estado != EstadoPausa.ACTIVO.value

    @property
    def bloquea_consultas_de_posiciones(self) -> bool:
        """``True`` solo en ``pausado_por_discrepancia_cuenta``.

        Esta es la diferencia operativa clave entre los dos tipos de pausa.
        En ``pausado_manual`` el monitoreo de posiciones sigue funcionando con
        normalidad; en discrepancia de cuenta, cualquier consulta devolvería
        datos de la cuenta equivocada y por eso se suspende por completo.
        """
        return self.estado == EstadoPausa.PAUSADO_POR_DISCREPANCIA_CUENTA.value

    @property
    def bloquea_nuevas_entradas(self) -> bool:
        """``True`` en cualquier estado de pausa."""
        return self.esta_pausado


class TradingStateStore:
    """Lectura y escritura atómica de ``state/trading_state.json``.

    La escritura usa el patrón *write-to-temp + rename*: se escribe a un
    archivo temporal en el mismo directorio y luego se hace ``os.replace``,
    que es atómico en el sistema de archivos. Así, si el proceso muere a la
    mitad, el archivo de estado nunca queda truncado ni corrupto — algo que
    importa porque de él depende saber si el bot estaba pausado.

    Attributes:
        ruta: Ruta absoluta al archivo de estado.
    """

    def __init__(self, ruta: Path) -> None:
        """Inicializa el almacén de estado.

        Args:
            ruta: Ruta absoluta a ``trading_state.json``.
        """
        self.ruta = ruta
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self._candado = threading.RLock()

    # ------------------------------------------------------------------ base
    def _leer_bruto(self) -> Dict[str, Any]:
        """Lee el JSON completo del disco.

        Returns:
            Diccionario con el estado. Si el archivo no existe o está
            corrupto, devuelve una estructura vacía por defecto y lo registra
            en el log (nunca lanza: un estado ilegible no debe impedir que el
            bot arranque y proteja posiciones).
        """
        if not self.ruta.exists():
            return self._estructura_vacia()

        try:
            contenido = json.loads(self.ruta.read_text(encoding="utf-8"))
            if not isinstance(contenido, dict):
                raise ValueError("El estado no es un objeto JSON")
            return {**self._estructura_vacia(), **contenido}
        except (json.JSONDecodeError, OSError, ValueError) as error:
            logger.error(
                "No se pudo leer %s (%s). Se usará un estado vacío. "
                "Revisa el archivo: si el bot estaba pausado, la pausa se perdió.",
                self.ruta,
                error,
            )
            return self._estructura_vacia()

    @staticmethod
    def _estructura_vacia() -> Dict[str, Any]:
        """Estructura por defecto del archivo de estado.

        Returns:
            Diccionario con todas las claves esperadas y valores neutros.
        """
        return {
            "version": 1,
            "pausa": asdict(EstadoDePausa()),
            "recomendaciones_pendientes": {},
            "posiciones_manuales": {},
            # Foto del ciclo anterior, para detectar cierres hechos por IB.
            "posiciones_ib_vistas": {},
            # Niveles de stop/target de cada posición abierta.
            "niveles_proteccion": {},
            "reanalisis_ultimo_utc": {},
            "alertas_repetidas": {},
            # Última foto mecánica enviada por Telegram: su huella y la zona de
            # cada símbolo. Sin esto, tras un reinicio el bot volvería a mandar
            # el mismo panorama y perdería la histéresis de los tramos.
            "panorama_enviado": {},
            # Símbolos que solo se miran, fuera del universo (M-72).
            "lista_seguimiento": {},
            "actualizado_utc": None,
        }

    def _escribir_bruto(self, datos: Dict[str, Any]) -> None:
        """Escribe el estado completo de forma atómica.

        Args:
            datos: Diccionario a persistir.
        """
        datos["actualizado_utc"] = a_iso_utc(ahora_utc())
        descriptor, ruta_temporal = tempfile.mkstemp(
            dir=str(self.ruta.parent), prefix=".trading_state_", suffix=".tmp"
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
                json.dump(datos, archivo, indent=2, ensure_ascii=False)
                archivo.flush()
                os.fsync(archivo.fileno())
            os.replace(ruta_temporal, self.ruta)
        except OSError as error:
            logger.error("Fallo al escribir el estado en %s: %s", self.ruta, error)
            try:
                os.unlink(ruta_temporal)
            except OSError:
                pass
            raise

    # ----------------------------------------------------------------- pausa
    def obtener_pausa(self) -> EstadoDePausa:
        """Devuelve el estado de pausa actual.

        Returns:
            Snapshot del estado de pausa.
        """
        with self._candado:
            datos = self._leer_bruto()
        return EstadoDePausa(**datos.get("pausa", {}))

    def establecer_pausa(
        self,
        estado: EstadoPausa,
        origen: OrigenPausa,
        motivo: str,
        detalle: Optional[Dict[str, Any]] = None,
    ) -> EstadoDePausa:
        """Cambia el estado de pausa y lo persiste.

        Args:
            estado: Nuevo estado.
            origen: Quién lo disparó.
            motivo: Texto legible que se le muestra al usuario.
            detalle: Datos extra (cuenta esperada vs. real, límite tocado...).

        Returns:
            El nuevo estado de pausa persistido.
        """
        nuevo = EstadoDePausa(
            estado=estado.value,
            origen=origen.value,
            motivo=motivo,
            desde_utc=a_iso_utc(ahora_utc()) if estado != EstadoPausa.ACTIVO else None,
            ultima_alerta_utc=None,
            detalle=detalle or {},
        )
        with self._candado:
            datos = self._leer_bruto()
            datos["pausa"] = asdict(nuevo)
            self._escribir_bruto(datos)

        logger.warning(
            "Estado de pausa cambiado a '%s' (origen: %s). Motivo: %s",
            estado.value,
            origen.value,
            motivo,
        )
        return nuevo

    def reanudar(self) -> EstadoDePausa:
        """Vuelve al estado ``activo``, sea cual sea el motivo de la pausa.

        Returns:
            El estado activo recién persistido.
        """
        return self.establecer_pausa(
            EstadoPausa.ACTIVO,
            OrigenPausa.NINGUNO,
            motivo="Operación reanudada por el usuario",
        )

    def marcar_alerta_repetida(self, momento: Optional[datetime] = None) -> None:
        """Registra que se acaba de reenviar la alerta crítica de la pausa.

        Args:
            momento: Instante de la alerta. Por defecto, ahora.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos["pausa"]["ultima_alerta_utc"] = a_iso_utc(momento or ahora_utc())
            self._escribir_bruto(datos)

    # ------------------------------------------------------- recomendaciones
    def guardar_recomendacion(self, recomendacion: Recomendacion) -> None:
        """Guarda (o reemplaza) la recomendación pendiente de un símbolo.

        Solo puede haber UNA recomendación pendiente por símbolo. Una nueva
        siempre reemplaza a la anterior: si el ciclo del lunes genera una
        recomendación de NVDA, la del viernes deja de existir (y en la
        práctica ya estaba expirada de todos modos).

        Args:
            recomendacion: Recomendación a persistir.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos["recomendaciones_pendientes"][recomendacion.simbolo] = asdict(recomendacion)
            self._escribir_bruto(datos)
        logger.info(
            "Recomendación guardada: %s tipo=%s accion=%s cantidad=%s valida_hasta=%s",
            recomendacion.simbolo,
            recomendacion.tipo,
            recomendacion.accion,
            recomendacion.cantidad,
            recomendacion.valida_hasta_utc,
        )

    def obtener_recomendacion(self, simbolo: str) -> Optional[Recomendacion]:
        """Devuelve la recomendación pendiente de un símbolo, si existe.

        Args:
            simbolo: Ticker.

        Returns:
            La recomendación, o ``None`` si no hay ninguna pendiente.
        """
        with self._candado:
            datos = self._leer_bruto()
        cruda = datos.get("recomendaciones_pendientes", {}).get(simbolo)
        if not cruda:
            return None
        try:
            return Recomendacion(**cruda)
        except TypeError as error:
            logger.error(
                "Recomendación de %s con formato inesperado (%s). Se descarta por seguridad.",
                simbolo,
                error,
            )
            return None

    def marcar_expiracion_registrada(self, simbolo: str) -> None:
        """Marca que la caducidad de una recomendación ya quedó en la bitácora.

        El barrido de recomendaciones expiradas corre cada minuto. Sin esta
        marca escribiría el mismo evento en cada pasada e inflaría el contador
        de "expiradas sin respuesta" del reporte de cumplimiento con cientos de
        copias de un único hecho.

        Args:
            simbolo: Ticker.
        """
        with self._candado:
            datos = self._leer_bruto()
            cruda = datos.get("recomendaciones_pendientes", {}).get(simbolo)
            if cruda is None:
                return
            cruda["expiracion_registrada"] = True
            self._escribir_bruto(datos)

    def eliminar_recomendacion(self, simbolo: str) -> None:
        """Borra la recomendación pendiente de un símbolo.

        Args:
            simbolo: Ticker.
        """
        with self._candado:
            datos = self._leer_bruto()
            if datos.get("recomendaciones_pendientes", {}).pop(simbolo, None) is not None:
                self._escribir_bruto(datos)
                logger.info("Recomendación pendiente de %s eliminada", simbolo)

    def recomendaciones_pendientes(self) -> Dict[str, Recomendacion]:
        """Devuelve todas las recomendaciones pendientes.

        Returns:
            Diccionario ``{simbolo: Recomendacion}``.
        """
        with self._candado:
            datos = self._leer_bruto()
        resultado: Dict[str, Recomendacion] = {}
        for simbolo, cruda in datos.get("recomendaciones_pendientes", {}).items():
            try:
                resultado[simbolo] = Recomendacion(**cruda)
            except TypeError:
                logger.error("Se ignora recomendación malformada de %s", simbolo)
        return resultado

    # --------------------------------------------------- posiciones manuales
    def registrar_posicion_manual(self, posicion: PosicionManual) -> None:
        """Registra una posición abierta fuera de IB (por ejemplo, TTWO en el broker secundario).

        Args:
            posicion: Datos de la posición declarada por el usuario.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos["posiciones_manuales"][posicion.simbolo] = asdict(posicion)
            self._escribir_bruto(datos)
        logger.info(
            "Posición manual registrada: %s %s acciones @ %.2f",
            posicion.simbolo,
            posicion.cantidad,
            posicion.precio_entrada,
        )

    def cerrar_posicion_manual(self, simbolo: str) -> Optional[PosicionManual]:
        """Elimina el registro de una posición manual.

        Args:
            simbolo: Ticker.

        Returns:
            La posición que se cerró, o ``None`` si no había ninguna.
        """
        with self._candado:
            datos = self._leer_bruto()
            cruda = datos.get("posiciones_manuales", {}).pop(simbolo, None)
            if cruda is None:
                return None
            self._escribir_bruto(datos)
        logger.info("Posición manual de %s cerrada", simbolo)
        return PosicionManual(**cruda)

    def obtener_posicion_manual(self, simbolo: str) -> Optional[PosicionManual]:
        """Devuelve la posición manual registrada para un símbolo.

        Args:
            simbolo: Ticker.

        Returns:
            La posición, o ``None`` si no hay ninguna registrada.
        """
        with self._candado:
            datos = self._leer_bruto()
        cruda = datos.get("posiciones_manuales", {}).get(simbolo)
        return PosicionManual(**cruda) if cruda else None

    def todas_las_posiciones_manuales(self) -> Dict[str, PosicionManual]:
        """Devuelve TODAS las posiciones manuales declaradas.

        Sin filtrar por los símbolos habilitados, y esa es la razón de existir
        del método. ``PositionManager`` las leía iterando
        ``simbolos_habilitados()``, así que una posición declarada en un símbolo
        deshabilitado se volvía **invisible**.

        Eso rompía el propósito del comando que las declara: existe justo para
        contarle al bot un riesgo que no puede ver. Si el símbolo sale del
        universo, el riesgo no desaparece — las acciones siguen en la otra
        cuenta. Con la posición invisible, el tope de posiciones simultáneas
        dejaría de contarla y el bot podría abrir ocho creyendo que son ocho
        cuando son nueve.

        Que el bot opere o no ese símbolo es irrelevante para si el riesgo
        existe.

        Returns:
            Diccionario ``{simbolo: PosicionManual}`` con todas las declaradas.
        """
        with self._candado:
            datos = self._leer_bruto()

        resultado: Dict[str, PosicionManual] = {}
        for simbolo, cruda in (datos.get("posiciones_manuales") or {}).items():
            try:
                resultado[simbolo] = PosicionManual(**cruda)
            except (TypeError, ValueError) as error:
                # Una fila ilegible se descarta sola; perder todas las
                # declaraciones de riesgo por una mala sería peor.
                logger.error(
                    "Posición manual ilegible para %s, se descarta: %s", simbolo, error
                )
        return resultado

    # ------------------------------------------------ niveles de protección
    def leer_niveles(self, simbolo: str) -> Optional[Dict[str, float]]:
        """Devuelve los niveles de protección guardados de un símbolo.

        Vivían solo en memoria hasta el 21/08/2026, y ese día se perdieron de
        dos formas distintas el mismo día: un reinicio del servicio y un falso
        cierre que llamó a ``olvidar_niveles``. Sin ellos el bot no puede
        reconstruir la protección de una posición viva si esta desapareciera de
        IB.

        Args:
            simbolo: Ticker.

        Returns:
            Diccionario con ``stop_loss`` y ``profit_target``, o ``None`` si no
            hay nada guardado.
        """
        with self._candado:
            datos = self._leer_bruto()
        crudo = datos.get("niveles_proteccion", {}).get(simbolo)
        if not isinstance(crudo, dict):
            return None
        try:
            return {
                "stop_loss": float(crudo["stop_loss"]),
                "profit_target": float(crudo["profit_target"]),
            }
        except (KeyError, TypeError, ValueError):
            return None

    def guardar_niveles(self, simbolo: str, stop_loss: float, profit_target: float) -> None:
        """Persiste los niveles de protección de un símbolo.

        Args:
            simbolo: Ticker.
            stop_loss: Nivel de stop.
            profit_target: Nivel de target.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos.setdefault("niveles_proteccion", {})[simbolo] = {
                "stop_loss": float(stop_loss),
                "profit_target": float(profit_target),
                "actualizado_utc": a_iso_utc(ahora_utc()),
            }
            self._escribir_bruto(datos)

    def olvidar_niveles(self, simbolo: str) -> None:
        """Descarta los niveles de un símbolo cuya posición ya no existe.

        Args:
            simbolo: Ticker.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos.setdefault("niveles_proteccion", {}).pop(simbolo, None)
            self._escribir_bruto(datos)

    # ------------------------------------------ foto de posiciones para reconciliar
    def leer_posiciones_vistas(self) -> Dict[str, Dict[str, Any]]:
        """Devuelve la última foto conocida de las posiciones de IB.

        Se persiste, en lugar de guardarse en memoria, porque el caso que más
        importa es justo el que la memoria no cubre: que el bot se reinicie con
        una posición abierta y esta se cierre antes del siguiente arranque. Sin
        la foto en disco, ese cierre sería invisible para siempre.

        Returns:
            Diccionario ``{simbolo: {cantidad, precio_entrada, fecha_apertura}}``.
        """
        with self._candado:
            datos = self._leer_bruto()
        crudo = datos.get("posiciones_ib_vistas", {})
        return crudo if isinstance(crudo, dict) else {}

    def guardar_posiciones_vistas(self, posiciones: Dict[str, Dict[str, Any]]) -> None:
        """Reemplaza la foto de posiciones de IB.

        Args:
            posiciones: Diccionario ``{simbolo: {cantidad, precio_entrada,
                fecha_apertura}}``.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos["posiciones_ib_vistas"] = dict(posiciones)
            self._escribir_bruto(datos)

    # -------------------------------------------------- throttle /reanalizar
    def puede_reanalizar(self, simbolo: str, minutos_throttle: int) -> tuple[bool, int]:
        """Comprueba si se puede volver a analizar un símbolo.

        Args:
            simbolo: Ticker.
            minutos_throttle: Minutos mínimos entre reanálisis del mismo símbolo.

        Returns:
            Tupla ``(permitido, minutos_faltantes)``. Si ``permitido`` es
            ``True``, ``minutos_faltantes`` es 0.
        """
        with self._candado:
            datos = self._leer_bruto()
        ultimo = desde_iso_utc(datos.get("reanalisis_ultimo_utc", {}).get(simbolo))
        if ultimo is None:
            return True, 0

        transcurrido = (ahora_utc() - ultimo).total_seconds() / 60
        if transcurrido >= minutos_throttle:
            return True, 0
        return False, max(1, int(minutos_throttle - transcurrido))

    def registrar_reanalisis(self, simbolo: str) -> None:
        """Anota que se acaba de reanalizar un símbolo, para el throttle.

        Args:
            simbolo: Ticker.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos.setdefault("reanalisis_ultimo_utc", {})[simbolo] = a_iso_utc(ahora_utc())
            self._escribir_bruto(datos)

    # ------------------------------------------------------ alertas repetidas
    def obtener_alerta_repetida(self, clave: str) -> Optional[datetime]:
        """Devuelve cuándo se envió por última vez una alerta repetida.

        Args:
            clave: Identificador de la alerta (por ejemplo
                ``"proteccion_fallida:NVDA"``).

        Returns:
            Instante en UTC, o ``None`` si nunca se ha enviado.
        """
        with self._candado:
            datos = self._leer_bruto()
        return desde_iso_utc(datos.get("alertas_repetidas", {}).get(clave))

    def registrar_alerta_repetida(self, clave: str) -> None:
        """Marca una alerta repetida como recién enviada.

        Args:
            clave: Identificador de la alerta.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos.setdefault("alertas_repetidas", {})[clave] = a_iso_utc(ahora_utc())
            self._escribir_bruto(datos)

    def limpiar_alerta_repetida(self, clave: str) -> None:
        """Elimina el registro de una alerta repetida ya resuelta.

        Args:
            clave: Identificador de la alerta.
        """
        with self._candado:
            datos = self._leer_bruto()
            if datos.get("alertas_repetidas", {}).pop(clave, None) is not None:
                self._escribir_bruto(datos)

    # -------------------------------------------------------------- panorama
    def obtener_panorama_enviado(self) -> Dict[str, Any]:
        """Devuelve la huella y las zonas del último panorama que se envió.

        Returns:
            Diccionario con ``huella`` (str), ``zonas`` (símbolo → nombre de
            zona) y ``enviado_utc``. Viene vacío la primera vez, y eso hace que
            el primer panorama del día siempre se mande: no hay nada con lo que
            comparar, así que callarse sería suponer que nada cambió.
        """
        with self._candado:
            datos = self._leer_bruto()
        guardado = datos.get("panorama_enviado", {})
        return guardado if isinstance(guardado, dict) else {}

    def guardar_panorama_enviado(
        self,
        huella: str,
        zonas: Dict[str, str],
        claves: Optional[Dict[str, str]] = None,
    ) -> None:
        """Registra el panorama que se acaba de enviar.

        Se guarda DESPUÉS de mandar el mensaje, nunca antes. Si se guardara
        primero y el envío fallara, el bot creería haber avisado de un cambio
        que el usuario nunca vio, y no volvería a intentarlo hasta el cambio
        siguiente.

        Args:
            huella: Huella del panorama enviado.
            zonas: Zona de cada símbolo, para aplicar histéresis la vez próxima.
            claves: Clave legible de cada símbolo. Guardarlas es lo que permite
                decir en el log **qué** cambió, y no solo que la huella no
                coincide: un hash no se puede diferenciar.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos["panorama_enviado"] = {
                "huella": huella,
                "zonas": dict(zonas),
                "claves": dict(claves or {}),
                "enviado_utc": a_iso_utc(ahora_utc()),
            }
            self._escribir_bruto(datos)

    # ------------------------------------------------------ lista de seguimiento
    # Símbolos FUERA del universo que el usuario solo quiere mirar (M-72). Se
    # guardan aquí, y no en la configuración, para que nada que construya el
    # universo (``simbolos_declarados``, ``simbolos_habilitados``) pueda verlos:
    # el libro sombra y la pregunta de marzo de 2027 dependen de esa población.
    def leer_lista_seguimiento(self) -> Dict[str, Dict[str, Any]]:
        """Devuelve los símbolos seguidos con su referencia y umbrales.

        Returns:
            Diccionario ``{SIMBOLO: datos}``; vacío si no se sigue ninguno.
        """
        with self._candado:
            datos = self._leer_bruto()
        lista = datos.get("lista_seguimiento", {})
        return dict(lista) if isinstance(lista, dict) else {}

    def guardar_simbolo_seguido(self, simbolo: str, datos_simbolo: Dict[str, Any]) -> None:
        """Agrega o reemplaza un símbolo de la lista de seguimiento.

        Args:
            simbolo: Ticker en mayúsculas.
            datos_simbolo: Referencia, moneda, umbrales y zona de alerta.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos.setdefault("lista_seguimiento", {})[simbolo] = dict(datos_simbolo)
            self._escribir_bruto(datos)

    def quitar_simbolo_seguido(self, simbolo: str) -> bool:
        """Quita un símbolo de la lista de seguimiento.

        Args:
            simbolo: Ticker en mayúsculas.

        Returns:
            ``True`` si estaba en la lista.
        """
        with self._candado:
            datos = self._leer_bruto()
            if datos.get("lista_seguimiento", {}).pop(simbolo, None) is None:
                return False
            self._escribir_bruto(datos)
            return True

    def guardar_zona_alerta(self, simbolo: str, zona: Optional[str]) -> None:
        """Registra en qué lado de los umbrales quedó un símbolo seguido.

        Se persiste para que un reinicio no repita una alerta ya enviada: la
        alerta es "una sola vez por cruce".

        Args:
            simbolo: Ticker en mayúsculas.
            zona: ``"bajo"``, ``"dentro"`` o ``"sobre"``.
        """
        with self._candado:
            datos = self._leer_bruto()
            entrada = datos.get("lista_seguimiento", {}).get(simbolo)
            if entrada is None:
                return
            entrada["zona_alerta"] = zona
            self._escribir_bruto(datos)

    def actualizar_seguido(self, simbolo: str, campos: Dict[str, Any]) -> None:
        """Actualiza campos de un símbolo seguido (avisos dados, contadores, rangos).

        Si el símbolo ya no está en la lista (``/dejar`` entre medias), no hace
        nada: no lo resucita.

        Args:
            simbolo: Ticker en mayúsculas.
            campos: Campos a sobrescribir.
        """
        with self._candado:
            datos = self._leer_bruto()
            entrada = datos.get("lista_seguimiento", {}).get(simbolo)
            if entrada is None:
                return
            entrada.update(campos)
            self._escribir_bruto(datos)

    # ------------------------------------------------------- cripto seguida
    # BTC y ETH del usuario en el exchange de cripto (13/12/2026). Aparte de la lista de
    # acciones y, como ella, fuera de todo lo que construye el universo.
    def leer_cripto_seguida(self) -> Dict[str, Dict[str, Any]]:
        """Devuelve las cripto seguidas con su costo y avisos.

        Returns:
            Diccionario ``{SIMBOLO: datos}``; vacío si no hay.
        """
        with self._candado:
            datos = self._leer_bruto()
        lista = datos.get("cripto_seguida", {})
        return dict(lista) if isinstance(lista, dict) else {}

    def guardar_cripto(self, simbolo: str, datos_cripto: Dict[str, Any]) -> None:
        """Agrega o reemplaza una cripto seguida.

        Args:
            simbolo: ``BTC``, ``ETH``...
            datos_cripto: Costo, cantidad, avisos y zona.
        """
        with self._candado:
            datos = self._leer_bruto()
            datos.setdefault("cripto_seguida", {})[simbolo] = dict(datos_cripto)
            self._escribir_bruto(datos)

    def quitar_cripto(self, simbolo: str) -> bool:
        """Quita una cripto seguida.

        Args:
            simbolo: ``BTC``, ``ETH``...

        Returns:
            ``True`` si estaba.
        """
        with self._candado:
            datos = self._leer_bruto()
            if datos.get("cripto_seguida", {}).pop(simbolo, None) is None:
                return False
            self._escribir_bruto(datos)
            return True

    def guardar_zona_cripto(self, simbolo: str, zona: Optional[str]) -> None:
        """Registra el lado de los avisos en que quedó una cripto (una alerta por cruce).

        Args:
            simbolo: ``BTC``, ``ETH``...
            zona: ``"bajo"``, ``"dentro"`` o ``"sobre"``.
        """
        with self._candado:
            datos = self._leer_bruto()
            entrada = datos.get("cripto_seguida", {}).get(simbolo)
            if entrada is None:
                return
            entrada["zona_alerta"] = zona
            self._escribir_bruto(datos)

    # ----------------------------------------------------------------- extra
    def snapshot(self) -> Dict[str, Any]:
        """Devuelve una copia completa del estado, para diagnóstico.

        Returns:
            Diccionario con todo el contenido del archivo de estado.
        """
        with self._candado:
            return self._leer_bruto()
