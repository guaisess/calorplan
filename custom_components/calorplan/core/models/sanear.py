# Versión: 2026.12.4
"""Limpieza de un plan ya guardado que una versión anterior aceptó y hoy no es válido."""
from __future__ import annotations

import copy
from typing import Any

from .errors import ConfigError
from .notify import validar_plantillas


def sanear_plantillas(datos: Any) -> tuple[Any, list[str]]:
    """Devuelve una copia sin las plantillas inválidas y el motivo de cada descarte.

    Solo toca plantillas: cualquier otro error lo sigue detectando `Plan.from_dict`.
    """
    if not isinstance(datos, dict) or not isinstance(datos.get("global"), dict):
        return datos, []
    limpio = copy.deepcopy(datos)
    general = limpio["global"]
    canales = general.get("channels")
    quitadas: list[str] = []
    for dueño in [general, *(canales if isinstance(canales, list) else [])]:
        plantillas = dueño.get("templates") if isinstance(dueño, dict) else None
        if not isinstance(plantillas, dict):
            continue
        for accion, texto in list(plantillas.items()):
            try:
                validar_plantillas({accion: str(texto)}, str(dueño.get("id", "global")))
            except ConfigError as err:
                del plantillas[accion]  # se usará la plantilla por defecto
                quitadas.append(str(err))
    return limpio, quitadas
