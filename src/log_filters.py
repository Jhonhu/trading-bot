"""Filtros de logging para las líneas que escribe ``ib_insync`` por su cuenta.

Por qué existe este módulo
--------------------------
El bot clasifica bien los mensajes de IB que recibe por ``errorEvent``: los
códigos de conectividad salen como WARNING o INFO, no como ERROR. Pero
``ib_insync`` **también escribe por su cuenta**, con sus propios loggers
(``ib_insync.wrapper``, ``ib_insync.client``, ``ib_insync.ib``), y esas líneas
no pasan por nuestra clasificación.

Dos problemas medidos, ambos en producción:

**1. Ruido en el canal de ERROR.** Un fin de semana normal deja 15 líneas de
ERROR que no son errores:

    13 × Error 1100 ... Connectivity between IBKR and TWS has been lost
     2 × Error 1102 ... has been RESTORED - data maintained

El 1102 es el caso más absurdo: significa "conectividad **restaurada**" y se
registra como error.

**2. El número de cuenta sin enmascarar.** El bot enmascara la cuenta en todos
sus mensajes (``DU*******``), pero ``ib_insync`` la escribe entera:

    ERROR ib_insync.ib | account updates for DU… request timed out

La especificación del proyecto pide explícitamente no exponer credenciales ni
números de cuenta completos en los logs. Este filtro cierra ese hueco sin
tocar la librería.

Dónde se instalan
-----------------
En los **handlers**, no en los loggers. Un filtro puesto en el logger
``ib_insync`` no vería los registros de ``ib_insync.wrapper``: al propagar,
Python solo vuelve a aplicar los filtros de los *handlers*, no los de los
loggers antecesores.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, Optional

# Códigos que ``ib_insync`` registra como error sin serlo. El nivel es el mismo
# que les asigna el bot en `NIVEL_POR_CODIGO_DE_CONECTIVIDAD`, para que la
# misma incidencia no aparezca con dos severidades distintas según quién la
# escriba.
NIVEL_POR_CODIGO: Dict[int, int] = {
    1100: logging.WARNING,  # conectividad IBKR<->IBGateway perdida
    1101: logging.WARNING,  # restaurada, suscripciones de datos perdidas
    1102: logging.INFO,     # restaurada, suscripciones intactas
    2103: logging.WARNING,  # granja de datos de mercado caída
    2105: logging.WARNING,  # granja de datos históricos caída
    2110: logging.WARNING,  # conexión IBGateway<->servidor rota
    2157: logging.WARNING,  # granja de datos de seguridad caída
    10167: logging.DEBUG,   # sirviendo dato diferido: confirmación, no fallo
}

_PATRON_CODIGO = re.compile(r"\bError\s+(\d{3,5})\b")

# Cuentas de IB: prefijo de tipo (`U` live, `DU`/`DF` paper) seguido del
# identificador. Ese identificador NO es solo dígitos — la cuenta real de este
# proyecto es `DU` + `R268781` —, así que se admite una letra intercalada.
#
# El mínimo de 5 dígitos es lo que evita los falsos positivos obvios:
# "USD 1234" y "orderId U12" no son cuentas y no deben tocarse.
_PATRON_CUENTA = re.compile(r"\b(D[UF]|U)([A-Z]?\d{5,9})\b")


def enmascarar_cuentas(texto: str) -> str:
    """Sustituye los números de cuenta de IB por su forma enmascarada.

    Args:
        texto: Texto que puede contener números de cuenta.

    Returns:
        El mismo texto con las cuentas como ``DU***567``.
    """
    return _PATRON_CUENTA.sub(lambda m: f"{m.group(1)}***{m.group(2)[-3:]}", texto)


class FiltroDeIbInsync(logging.Filter):
    """Reclasifica y enmascara las líneas que escribe ``ib_insync``.

    Attributes:
        nivel_minimo: Si se indica, el filtro descarta los registros que tras
            la reclasificación queden por debajo. Hace falta en el handler de
            ``errores.log``: su comprobación de nivel ocurre **antes** que los
            filtros, así que sin esto un 1102 degradado a INFO se escribiría
            igualmente en el archivo de errores.
    """

    def __init__(self, nivel_minimo: Optional[int] = None) -> None:
        """Construye el filtro.

        Args:
            nivel_minimo: Nivel por debajo del cual descartar el registro.
        """
        super().__init__()
        self.nivel_minimo = nivel_minimo

    def filter(self, record: logging.LogRecord) -> bool:
        """Ajusta el registro y decide si se emite.

        Args:
            record: Registro a punto de escribirse.

        Returns:
            ``True`` si debe emitirse.
        """
        mensaje = record.getMessage()

        # El enmascarado se aplica a TODOS los registros, no solo a los de
        # ib_insync: una cuenta completa no debe escaparse por ninguna vía.
        enmascarado = enmascarar_cuentas(mensaje)
        if enmascarado != mensaje:
            record.msg = enmascarado
            record.args = ()
            mensaje = enmascarado

        if record.name.startswith("ib_insync"):
            self._reclasificar(record, mensaje)

        if self.nivel_minimo is not None and record.levelno < self.nivel_minimo:
            return False
        return True

    @staticmethod
    def _reclasificar(record: logging.LogRecord, mensaje: str) -> None:
        """Baja el nivel de un registro si su código no es un error real.

        Args:
            record: Registro a ajustar, se modifica en el sitio.
            mensaje: Texto ya formateado del registro.
        """
        encontrado = _PATRON_CODIGO.search(mensaje)
        if encontrado is None:
            return

        nivel = NIVEL_POR_CODIGO.get(int(encontrado.group(1)))
        if nivel is None or nivel >= record.levelno:
            return

        record.levelno = nivel
        record.levelname = logging.getLevelName(nivel)
