# Versión: 2026.12.6
"""Almacén persistente del plan (`.storage/calorplan`)."""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from ..core import settings as ajustes
from ..core.models import Plan, sanear_plantillas

_LOGGER = logging.getLogger(__name__)


class PlanStore:
    """Carga y guarda el plan usando el `Store` de Home Assistant."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, ajustes.SCHEMA_VERSION, ajustes.STORAGE_KEY)

    async def async_load(self) -> Plan:
        """Lee el plan guardado; vacío solo si nunca se guardó. Un plan ilegible lanza `ConfigError`."""
        # Sin capturar el error: la integración no arranca y el fichero guardado queda intacto
        datos, quitadas = sanear_plantillas(await self._store.async_load())
        for motivo in quitadas:  # una plantilla antigua no puede dejar la casa sin programación
            _LOGGER.warning(ajustes.LOG_PLANTILLA_DESCARTADA, motivo)
        return Plan.from_dict(datos)

    async def async_hay_datos(self) -> bool:
        """¿Hay ya un plan guardado (aunque esté vacío)?"""
        return await self._store.async_load() is not None

    async def async_save(self, plan: Plan) -> None:
        """Guarda el plan completo."""
        await self._store.async_save(plan.to_dict())


class HistoryStore:
    """Persistencia del historial de versiones del plan."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, ajustes.SCHEMA_VERSION, ajustes.HISTORIAL_STORAGE_KEY)

    async def async_load(self) -> list[dict]:
        """Lee las versiones guardadas (lista vacía si no hay)."""
        datos = await self._store.async_load()
        return list((datos or {}).get("entries", []))

    async def async_save(self, entradas: list[dict]) -> None:
        """Guarda las versiones."""
        await self._store.async_save({"entries": entradas})


class RuntimeStore:
    """Persistencia del estado de ejecución: qué inicios de tramo ya se gestionaron."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, ajustes.SCHEMA_VERSION, ajustes.RUNTIME_STORAGE_KEY)

    async def async_load(self) -> dict | None:
        """Estado guardado, o None si es el primer arranque."""
        datos = await self._store.async_load()
        return None if datos is None else dict(datos.get("handled", {}))

    def guardar_diferido(self, datos_func) -> None:
        """Guarda con un pequeño retraso (agrupa varias anotaciones seguidas)."""
        self._store.async_delay_save(lambda: {"handled": datos_func()}, ajustes.RUNTIME_GUARDADO_SEGUNDOS)
