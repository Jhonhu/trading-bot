#!/usr/bin/env python3
"""Comprueba que el bot puede resolver el indice del regimen por su propio camino.

## Por que existe

La variante del libro sombra pide SPY con ``permitir_no_declarado=True``, y ese
camino arma el contrato con los valores estandar: SMART / USD / **NASDAQ**. SPY
es un ETF cuya bolsa primaria es **ARCA**.

Puede que SMART lo resuelva igual. Puede que no. Y si no lo resuelve, la
variante registraria "regimen desconocido" en cada pasada, para siempre, sin que
nada parezca roto: no hay excepcion, no hay alerta, solo un contador subiendo.
Un fallo silencioso que deja la medicion vacia es peor que uno ruidoso.

``descargar_indice.py`` demuestra que SPY se baja declarando ARCA a mano, pero
NO demuestra que el camino del bot lo consiga. Esto prueba exactamente ese
camino, el mismo que correra en produccion.

Uso:
    python scripts/verificar_indice.py
    python scripts/verificar_indice.py --simbolo QQQ
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

# El script se invoca desde `scripts/`, asi que la raiz del proyecto no esta en
# sys.path y el import de `src` falla con ModuleNotFoundError.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.analysis.regimen import (  # noqa: E402
    regimen_de_la_ultima_sesion_cerrada,
    sesiones_cerradas,
)
from src.config import load_config  # noqa: E402
from src.timeutils import ahora_mercado  # noqa: E402
from src.broker.ib_integration import IBIntegration  # noqa: E402

# Distinto del bot (1) y de los descargadores (80, 81): dos clientes con el
# mismo id se expulsan entre si.
CLIENT_ID_DIAGNOSTICO = 82


def main(argv: Sequence[str]) -> int:
    """Punto de entrada.

    Args:
        argv: Argumentos de linea de comandos.

    Returns:
        0 si el indice se resuelve y da regimen, 1 si no.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simbolo", default=None, help="Indice a probar.")
    parser.add_argument("--duracion", default=None, help="Ventana a pedir.")
    parser.add_argument(
        "--client-id",
        type=int,
        default=CLIENT_ID_DIAGNOSTICO,
        help=(
            "clientId de IB. NO uses el del bot (config.yaml, client_id): dos "
            "clientes con el mismo id se expulsan, y este script tumbaria la "
            "conexion de trading-bot.service mientras corre."
        ),
    )
    args = parser.parse_args(list(argv))

    config = load_config()

    # Se sobrescribe ANTES de construir IBIntegration. El bot corre con
    # client_id 1; conectarse con ese id lo expulsaria de IBGateway, y este
    # script es un diagnostico, no una interrupcion del servicio.
    propio = int(config.interactive_brokers.get("client_id", 1))
    if args.client_id == propio:
        print(
            f"ERROR: --client-id {args.client_id} es el del bot. Dos clientes "
            "con el mismo id se expulsan y tumbarias la conexion de trading."
        )
        return 1
    config.interactive_brokers["client_id"] = args.client_id
    ajustes = config.risk.get("libro_sombra_variante", {}) or {}
    base = config.risk.get("libro_sombra", {}) or {}

    simbolo = args.simbolo or str(ajustes.get("indice", "SPY"))
    duracion = args.duracion or str(base.get("history_duration", "2 Y"))
    ventana = int(ajustes.get("regimen_ventana_sesiones", 50))

    print()
    print("=" * 72)
    print("  VERIFICACION DEL INDICE DEL REGIMEN")
    print("=" * 72)
    print(f"  simbolo: {simbolo} | ventana: {duracion} | media: {ventana} sesiones")
    print(f"  camino: el mismo del bot, con permitir_no_declarado=True")
    print(f"  clientId: {args.client_id} (el bot usa {propio}, no se toca)")
    print()

    ib = IBIntegration(config)
    try:
        validacion = ib.conectar(es_reconexion=False)
    except Exception as error:
        print(f"ERROR: no se pudo conectar a IBGateway: {error}")
        return 1
    if not validacion.coincide:
        print(f"ERROR: cuenta inesperada. {validacion.mensaje}")
        ib.desconectar()
        return 1

    try:
        marco = ib.obtener_historico(
            simbolo, duracion, "1 day", permitir_no_declarado=True
        )
    except Exception as error:
        print(f"FALLO al pedir el historico: {type(error).__name__}: {error}")
        print()
        print("  La variante registraria 'regimen desconocido' en cada pasada.")
        print("  Hay que declarar la bolsa primaria del indice antes de confiar")
        print("  en ella.")
        return 1
    finally:
        try:
            ib.desconectar()
        except Exception:
            pass

    if marco is None or marco.empty:
        print("SIN DATOS: el contrato se resolvio pero no devolvio velas.")
        return 1

    # La fecha de mercado es la que usa produccion para descartar la vela de HOY.
    # Sin ella este diagnostico evaluaria con la vela a medio formar y diria un
    # veredicto que la variante NO va a usar.
    hoy_mercado = str(ahora_mercado(config.market_timezone).date())
    cerradas = sesiones_cerradas(marco, hoy_mercado)
    regimen = regimen_de_la_ultima_sesion_cerrada(marco, ventana, hoy_mercado)
    con_vela_de_hoy = regimen_de_la_ultima_sesion_cerrada(marco, ventana)

    todas = sesiones_cerradas(marco, None)
    print(f"  OK: {len(marco)} velas, de {todas[0]} a {todas[-1]}")
    print(f"  fecha de mercado en curso: {hoy_mercado}")
    print(f"  ultima sesion CERRADA: {cerradas[-1] if cerradas else 'ninguna'}")
    print(f"  sesiones cerradas disponibles: {len(cerradas)} (hacen falta {ventana})")
    print()
    if regimen is None:
        print("  REGIMEN: desconocido. Hay velas pero no alcanzan para la media.")
        print(f"  Subir `history_duration` por encima de {duracion}.")
        return 1

    def etiqueta(valor):
        if valor is None:
            return "desconocido"
        return "ALCISTA (permite entrar)" if valor else "BAJISTA (bloquea)"

    print(f"  REGIMEN que usara la variante: {etiqueta(regimen)}")
    if con_vela_de_hoy != regimen:
        print(f"  (con la vela de HOY a medio formar daria: "
              f"{etiqueta(con_vela_de_hoy)} — por eso no se usa)")
    print()
    print("  El camino del bot resuelve el indice. La variante puede medir.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
