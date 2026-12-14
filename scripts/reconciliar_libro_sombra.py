#!/usr/bin/env python
"""Reconcilia el libro sombra y su variante contra las velas CERRADAS.

Lee un ``state/`` COPIADO —el de un respaldo de ``respaldar_estado.ps1``, nunca
el del droplet en vivo—: los dos libros y la caché de velas del bot.

Parte A: la RESOLUCIÓN de cada operación registrada (llenado, salida), con las
velas cerradas del marco de la caché que llegue más lejos.

Parte B (desde el 27/10/2026): las SEÑALES del método de vela cerrada contra el
gemelo del estudio —vela, referencia, límite, confluencia, niveles— y las
señales que el gemelo tiene y el libro no. El gemelo necesita la historia
completa: une los CSV del estudio (``datos-estudio-local``) con las velas de la
caché. Para la variante, el gemelo añade el régimen del índice y el
enfriamiento tras stop (desde el 27/10/2026).

Sale con código 1 si hay alguna diferencia SIN EXPLICAR, en cualquiera de las
dos partes. La última línea es siempre ``SIN EXPLICAR: N`` con el total: es lo
que lee ``respaldar_estado.ps1`` para saber que la reconciliación terminó.

Uso:
    python scripts/reconciliar_libro_sombra.py <copia-de-state> [<dir-velas-estudio>]
"""

from __future__ import annotations

import json
import logging
import pickle
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pandas as pd
import yaml

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from src.backtest.reconciliacion_libro import (  # noqa: E402
    SIN_EXPLICAR,
    reconciliar,
    ultima_sesion_cerrada,
    velas_cerradas,
)
from src.backtest.reconciliacion_senales import (  # noqa: E402
    DESDE_UTC,
    ResultadoSenales,
    fecha_de_mercado,
    reconciliar_senales,
    unir_velas,
)

VELAS_ESTUDIO = RAIZ.parent.parent / "datos-estudio-local" / "datos-estudio"


def configuracion() -> Tuple[int, float]:
    """Plazo del libro y margen del límite, de los YAML que gobiernan."""
    riesgo = yaml.safe_load((RAIZ / "config" / "risk_config.yaml").read_text(encoding="utf-8"))
    principal = yaml.safe_load((RAIZ / "config.yaml").read_text(encoding="utf-8"))
    return (
        int(riesgo["libro_sombra"]["max_holding_sessions"]),
        float(principal["interactive_brokers"]["entry_limit_slippage_delayed_pct"]),
    )


def marcos_de_la_cache(directorio: Path) -> Dict[str, List[Tuple[str, str, pd.DataFrame, str]]]:
    """Por símbolo, cada marco diario de la caché: ``(duración, guardado, velas, primer día abierto)``."""
    marcos: Dict[str, List[Tuple[str, str, pd.DataFrame, str]]] = {}
    for meta_path in directorio.glob("*.json"):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        partes = str(meta.get("clave", "")).split(":")
        if len(partes) != 4 or partes[3] != "1 day":
            continue
        datos = meta_path.with_suffix(".pkl")
        if not datos.exists():
            continue
        with datos.open("rb") as archivo:
            marco = pickle.load(archivo)
        guardado = str(meta["guardado_utc"])
        marcos.setdefault(partes[1], []).append(
            (partes[2], guardado, marco, ultima_sesion_cerrada(guardado))
        )
    return marcos


def velas_de_la_cache(directorio: Path) -> Tuple[Dict[str, pd.DataFrame], Dict[str, str]]:
    """Por símbolo, el marco diario que llega más lejos y su primer día abierto (parte A)."""
    velas: Dict[str, pd.DataFrame] = {}
    abiertos: Dict[str, str] = {}
    for simbolo, marcos in marcos_de_la_cache(directorio).items():
        _, _, marco, abierto = max(marcos, key=lambda m: m[3])
        velas[simbolo], abiertos[simbolo] = marco, abierto
    return velas, abiertos


def velas_para_el_gemelo(
    marcos: Dict[str, List[Tuple[str, str, pd.DataFrame, str]]], dir_estudio: Path
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, str], Dict[str, str], List[str]]:
    """Historia completa por símbolo: CSV del estudio + marcos cerrados de la caché.

    Returns:
        ``(velas unidas, inicio del marco de 6 M del respaldo, fecha de mercado
        de su guardado, avisos)``. El marco de 6 M es el que pide la señal del
        libro, así que su guardado prueba que el bot corrió ese día.
    """
    unidas: Dict[str, pd.DataFrame] = {}
    inicios: Dict[str, str] = {}
    evaluadas: Dict[str, str] = {}
    avisos: List[str] = []
    for simbolo, lista in sorted(marcos.items()):
        fuentes: List[pd.DataFrame] = []
        csv = dir_estudio / f"{simbolo}.csv"
        if csv.exists():
            fuentes.append(pd.read_csv(csv))
        else:
            avisos.append(f"{simbolo}: sin CSV del estudio; la historia completa es solo la de la caché")
        for duracion, guardado, marco, abierto in sorted(lista, key=lambda m: m[1]):
            cerradas = velas_cerradas(marco, abierto)
            fuentes.append(cerradas)
            if duracion == "6 M" and not cerradas.empty:
                inicios[simbolo] = str(pd.Timestamp(cerradas["date"].iloc[0]).date())
                evaluadas[simbolo] = fecha_de_mercado(guardado)
        unidas[simbolo], suyos = unir_velas(fuentes)
        avisos += [f"{simbolo}: {aviso}" for aviso in suyos]
    return unidas, inicios, evaluadas, avisos


def imprimir_parte_b(nombre: str, r: ResultadoSenales) -> None:
    revisadas = sum(len(v) for v in r.velas_revisadas.values())
    print(f"\n{nombre} (parte B, señales desde {DESDE_UTC}): {r.comparadas} señales comparadas, "
          f"{revisadas} símbolo-vela revisados por señales perdidas, {len(r.diferencias)} diferencias")
    if r.sin_velas:
        print(f"  SIN VELAS (no se pudieron revisar): {r.sin_velas}")
    for d in r.diferencias:
        print(f"  {d.simbolo:5s} {d.fecha_senal}  {d.campo:17s} libro={d.libro!s:24s} "
              f"gemelo={d.gemelo!s:28s} -> {d.causa}")
        if d.detalle:
            print(f"        {d.detalle}")
    print(f"  Sin explicar en la parte B: {r.sin_explicar}")


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    estado = Path(argv[1])
    dir_estudio = Path(argv[2]) if len(argv) > 2 else VELAS_ESTUDIO
    maximo, margen = configuracion()
    velas, abiertos = velas_de_la_cache(estado / "cache")

    libros: Dict[str, List[Dict[str, Any]]] = {}
    sin_explicar = 0
    for nombre, archivo in (("LIBRO BASE", "libro_sombra.json"),
                            ("VARIANTE", "libro_sombra_variante.json")):
        ruta = estado / archivo
        if not ruta.exists():
            print(f"\n{nombre}: no existe {archivo}")
            continue
        operaciones: List[Dict[str, Any]] = json.loads(ruta.read_text(encoding="utf-8"))["operaciones"]
        libros[nombre] = operaciones
        r = reconciliar(operaciones, velas, abiertos, maximo, margen)
        print(f"\n{nombre} (parte A): {r['revisadas']} operaciones reconciliadas, "
              f"{len(r['diferencias'])} diferencias")
        if r["sin_velas"]:
            print(f"  SIN VELAS en la caché (no se pudieron revisar): {r['sin_velas']}")
        for d in r["diferencias"]:
            print(f"  {d.simbolo:5s} {d.fecha_senal}  {d.campo:15s} libro={d.libro!s:12s} "
                  f"cerradas={d.cerradas!s:12s} -> {d.causa}")
            sin_explicar += d.causa == SIN_EXPLICAR

    print(f"\nPrimer día NO cerrado por símbolo (velas usadas: anteriores): "
          f"{sorted(set(abiertos.values()))}")

    # --- Parte B --------------------------------------------------------------
    from src.analysis.regimen import regimen_por_fecha
    from src.analysis.technical import TechnicalAnalyzer
    from src.config import load_config
    from scripts.medir_potencia_libro_sombra import parametros_gemelo, simbolos_declarados

    logging.getLogger("src.analysis.technical").setLevel(logging.CRITICAL)
    config = load_config()
    riesgo = yaml.safe_load((RAIZ / "config" / "risk_config.yaml").read_text(encoding="utf-8"))
    unidas, inicios, evaluadas, avisos = velas_para_el_gemelo(
        marcos_de_la_cache(estado / "cache"), dir_estudio
    )
    for aviso in avisos:
        print(f"  AVISO de datos: {aviso}")
    comunes = dict(
        velas=unidas,
        analizador_para=lambda simbolo: TechnicalAnalyzer(config.symbol_config(simbolo)),
        limites=riesgo["stop_and_target"],
        params_gemelo=parametros_gemelo(),
        margen_entrada=margen,
        inicio_aproximado=inicios,
        evaluadas_hasta=evaluadas,
    )
    if "LIBRO BASE" in libros:
        base = reconciliar_senales(libros["LIBRO BASE"], vigilados=simbolos_declarados(), **comunes)
        imprimir_parte_b("LIBRO BASE", base)
        sin_explicar += base.sin_explicar
    if "VARIANTE" in libros:
        # El gemelo de la variante: el del base más el régimen del índice (cierre
        # contra su media, en la vela de señal) y el enfriamiento tras stop, con
        # los mismos valores que lee producción.
        ajustes = riesgo.get("libro_sombra_variante", {}) or {}
        indice = str(ajustes.get("indice", "SPY"))
        if indice in unidas and not unidas[indice].empty:
            regimen = regimen_por_fecha(unidas[indice], int(ajustes.get("regimen_ventana_sesiones", 50)))
            variante = reconciliar_senales(
                libros["VARIANTE"], vigilados=simbolos_declarados(), regimen=regimen,
                enfriamiento=int(ajustes.get("enfriamiento_sesiones", 16)), **comunes,
            )
            imprimir_parte_b("VARIANTE", variante)
        else:
            variante = reconciliar_senales(libros["VARIANTE"], vigilados=None, **comunes)
            imprimir_parte_b("VARIANTE", variante)
            print(f"  AVISO: sin velas de {indice} en la caché; la variante no se revisa "
                  "por señales perdidas")
        sin_explicar += variante.sin_explicar

    print(f"SIN EXPLICAR: {sin_explicar}")
    return 1 if sin_explicar else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
