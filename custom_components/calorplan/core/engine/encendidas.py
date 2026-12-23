# Versión: 2026.12.6
"""Apagados debidos: lo que Calorplan encendió y todavía no consta apagado."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..models import Room, Slot


class Encendidas:
    """Anota cada encendido de un tramo hasta que se confirma su apagado (puro, sin Home Assistant).

    Se guarda el actuador completo: así se puede apagar aunque se borre el tramo o la habitación.
    """

    def __init__(self) -> None:
        self._deudas: dict[str, dict[str, Any]] = {}
        self.al_cambiar: Callable[[], None] = lambda: None  # quien persiste el estado se engancha aquí

    def anotar(self, sala: Room, tramo: Slot) -> None:
        """Calorplan va a encender una habitación: queda debiendo su apagado."""
        self._deudas[sala.id] = {"name": sala.name, "slot_id": tramo.id, "slot_name": tramo.name,
                                 "actuator": sala.actuator.to_dict()}
        self.al_cambiar()

    def saldar(self, room_id: str) -> None:
        """El apagado consta hecho (o ya no hace falta)."""
        if self._deudas.pop(room_id, None) is not None:
            self.al_cambiar()

    def marcar_fallo(self, room_id: str) -> None:
        """El apagado se intentó y no se confirmó: se seguirá intentando sin repetir el aviso."""
        if room_id in self._deudas and not self.fallida(room_id):
            self._deudas[room_id]["failed"] = True
            self.al_cambiar()

    def fallida(self, room_id: str) -> bool:
        """¿Ya se avisó de que el apagado de esta habitación falló?"""
        return bool(self._deudas.get(room_id, {}).get("failed"))

    def deuda(self, room_id: str) -> dict[str, Any] | None:
        """Datos del apagado debido de una habitación, o None."""
        return self._deudas.get(room_id)

    def salas(self) -> list[str]:
        """Habitaciones con un apagado debido."""
        return sorted(self._deudas)

    # --- Persistencia ---------------------------------------------------------------
    def estado(self) -> dict[str, dict[str, Any]]:
        """Copia serializable."""
        return {r: dict(d) for r, d in self._deudas.items()}

    def cargar(self, datos: dict | None) -> None:
        """Restaura lo guardado (ignora lo incompleto)."""
        claves = {"name", "slot_id", "slot_name", "actuator"}
        self._deudas = {str(r): dict(d) for r, d in (datos or {}).items()
                        if isinstance(d, dict) and claves <= d.keys()}
