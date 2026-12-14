# -*- coding: utf-8 -*-
"""Ningun script puede compartir clientId con otro, ni con el bot.

IBGateway identifica cada cliente de API por su `clientId`, y **dos clientes con
el mismo id se desalojan**: el segundo en conectar echa al primero. Si eso le
pasa al bot durante una sesion, pierde la conexion y con ella un ciclo de
entrada.

Hasta el 14/10/2026 esto se cuidaba con comentarios. No funciono:

* `descargar_indice.py` y `medir_deriva_15min.py` **compartian el 81**.
* Tres scripts decian "distinto del 1 del bot y del 77 del script de OCA" cuando
  ya habia siete ids repartidos.

Un comentario no puede verificar nada. Esta prueba si, y falla ruidosamente al
anadir un script con un id ya tomado — que es el momento en que hay que saberlo,
no cuando el bot se cae.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict

RAIZ = Path(__file__).resolve().parent.parent
DIR_SCRIPTS = RAIZ / "scripts"

# El id del bot, que no vive en `scripts/` sino en la configuracion. Reservado:
# ningun script puede tomarlo.
ID_DEL_BOT = 1

# Cualquier constante que EMPIECE por CLIENT_ID, no solo `CLIENT_ID` exacto.
# La primera version pedia `^CLIENT_ID\s*=` y se perdia
# `CLIENT_ID_DIAGNOSTICO = 82` de `verificar_indice.py`: el inventario salia
# con siete scripts cuando habia ocho, y un octavo id podia colisionar sin que
# la prueba lo viera. Una verificacion con un hueco es peor que ninguna, porque
# da por cubierto lo que no mira.
PATRON = re.compile(r"^(CLIENT_ID\w*)\s*=\s*(\d+)", re.MULTILINE)


def _ids_declarados() -> Dict[str, int]:
    """Recorre ``scripts/`` y devuelve cada clientId declarado.

    Returns:
        Mapa ``{"script.py:CONSTANTE": clientId}``. La clave lleva la constante
        porque un script puede declarar más de uno, y entonces hay que saber
        cuál colisiona. Los scripts sin ninguna no aparecen: no se conectan.
    """
    encontrados: Dict[str, int] = {}
    for ruta in sorted(DIR_SCRIPTS.glob("*.py")):
        texto = ruta.read_text(encoding="utf-8")
        for constante, valor in PATRON.findall(texto):
            encontrados[f"{ruta.name}:{constante}"] = int(valor)
    return encontrados


def test_hay_scripts_que_declaran_client_id() -> None:
    """La prueba no vale si el patrón dejó de encontrar nada.

    Sin esto, renombrar la constante a `CLIENTE_ID` dejaría todas las
    comprobaciones de abajo pasando sobre un diccionario vacío — verdes y sin
    verificar nada.
    """
    ids = _ids_declarados()

    assert len(ids) >= 7, (
        f"solo se encontraron {len(ids)}: ¿cambió el nombre de la constante? "
        f"Medido el 14/10/2026: **7** declaraciones. La primera versión de esta "
        f"línea decía 8, puesto por expectativa y no por conteo, y falló al "
        f"correrla — que es exactamente para lo que sirve correrla."
    )


def test_ningun_script_usa_el_id_del_bot() -> None:
    """EL CASO QUE CUESTA DINERO.

    Un script con el id del bot lo desaloja de IBGateway. Si pasa durante una
    sesión, el bot pierde la conexión y puede costarle un ciclo de entrada —
    lunes 08:20 o viernes 15:00 NY.
    """
    culpables = {
        nombre: valor
        for nombre, valor in _ids_declarados().items()
        if valor == ID_DEL_BOT
    }

    assert not culpables, f"usan el clientId del bot ({ID_DEL_BOT}): {culpables}"


def test_ningun_par_de_scripts_comparte_id() -> None:
    """LA COLISIÓN QUE YA EXISTÍA.

    `descargar_indice.py` y `medir_deriva_15min.py` compartían el 81 hasta el
    14/10/2026. No tumbaba al bot —ninguno de los dos usa su id— pero los dos se
    desalojaban entre sí, y el síntoma sería una descarga a medias sin error
    claro.
    """
    ids = _ids_declarados()
    por_id: Dict[int, list] = {}
    for nombre, valor in ids.items():
        por_id.setdefault(valor, []).append(nombre)

    repetidos = {valor: nombres for valor, nombres in por_id.items() if len(nombres) > 1}

    assert not repetidos, f"clientIds compartidos: {repetidos}"


def test_el_inventario_queda_a_la_vista() -> None:
    """Imprime el reparto, para que `-s` lo muestre sin abrir ocho archivos.

    No afirma nada sobre los valores a propósito: fijar la lista exacta haría
    que añadir un script honesto rompiera la prueba, y entonces se actualizaría
    sin pensar. Lo que se fija es la **propiedad** —únicos, y ninguno el del
    bot—, no el censo.
    """
    ids = _ids_declarados()

    print()
    print(f"  {ID_DEL_BOT:>3}  el bot (desde la configuración)")
    for nombre, valor in sorted(ids.items(), key=lambda par: par[1]):
        print(f"  {valor:>3}  {nombre}")

    assert len(set(ids.values())) == len(ids)
