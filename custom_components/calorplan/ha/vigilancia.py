# Versión: 2026.12.8
"""Vigilancia periódica: encendidos a mano, reevaluación, repaso de fallos y cambio de día."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.event import (async_track_point_in_time, async_track_state_change_event,
                                        async_track_time_interval)

from ..core import settings as ajustes

_LOGGER = logging.getLogger(__name__)


class VigilanciaMixin:
    """Parte del controlador que reacciona a temporizadores y cambios de estado (la usa `Controller`).

    Lo que Home Assistant llama y no es una corrutina lleva `@callback`: sin él se ejecutaría en otro
    hilo, donde no se pueden programar temporizadores ni avisar a las entidades.
    """

    # --- Límite de lo encendido a mano ----------------------------------------------------
    def _escuchar_actuadores(self) -> None:
        """Escucha los cambios de estado de los dispositivos de todas las habitaciones."""
        if self._cancelar_escucha:
            self._cancelar_escucha()
            self._cancelar_escucha = None
        dispositivos = {s.actuator.entity_id for s in self.plan.rooms}
        if dispositivos:
            self._cancelar_escucha = async_track_state_change_event(
                self.hass, list(dispositivos), self._estado_cambiado)

    @callback
    def _estado_cambiado(self, evento: Any) -> None:
        """Un dispositivo cambió de estado o de atributos (esto último es frecuente: solo se guarda si importa)."""
        if self.runner is None:
            return
        antes = self.runner.estado_arranque()
        for sala in self.plan.rooms:
            if sala.actuator.entity_id == evento.data.get("entity_id"):
                self.runner.cambio_estado(sala.id)
        if self.runner.estado_arranque() != antes:
            self._guardar_runtime()
            self._programar_manual()

    def _programar_manual(self) -> None:
        """Programa el temporizador al límite manual más cercano."""
        if self._cancelar_manual:
            self._cancelar_manual()
            self._cancelar_manual = None
        if self.runner is None:
            return
        limite = self.runner.manual.proximo_limite()
        if limite is not None:
            minimo = self.clock.now() + timedelta(seconds=ajustes.MANUAL_REPROGRAMAR_SEGUNDOS)
            self._cancelar_manual = async_track_point_in_time(
                self.hass, self._disparar_manual, limite if limite > self.clock.now() else minimo)

    async def _disparar_manual(self, _ahora: datetime) -> None:
        """Llegó un límite manual: apaga lo vencido, habitación a habitación."""
        assert self.runner is not None
        for room_id in self.runner.manual.vencidos(self.clock.now()):
            async with self._cerrojos[room_id]:
                try:
                    await self.runner.vigilar_manual(room_id)
                except Exception:  # noqa: BLE001 - un fallo no debe parar el resto
                    _LOGGER.exception("Error al apagar %s por encendido manual", room_id)
        self._guardar_runtime()
        self._programar_manual()
        self._avisar()

    # --- Repaso de lo que falló ------------------------------------------------------------
    @callback
    def _repasar_fallos(self, _ahora: datetime) -> None:
        """Reintenta los apagados debidos y los encendidos fallidos de las habitaciones que no estén ocupadas."""
        if self.runner is None or not self._listo.is_set():
            return  # la secuencia de arranque ya hace su propio repaso
        salas = set(self.runner.apagados_debidos()) | self.runner.salas_pendientes(solo_con_error=True)
        for room_id in sorted(salas):
            if not self._cerrojos[room_id].locked():
                self._lanzar(self._repasar_sala(room_id), f"repasar_{room_id}")

    async def _repasar_sala(self, room_id: str) -> None:
        """Repasa una habitación: primero el apagado debido y luego el encendido fallido."""
        await self._recuperar_apagado(room_id)
        assert self.runner is not None
        async with self._cerrojos[room_id]:
            try:
                await self.runner.reevaluate(room_id, solo_con_error=True)
            except Exception:  # noqa: BLE001 - un fallo no debe parar el resto
                _LOGGER.exception("Error al reintentar el encendido de %s", room_id)

    # --- Reevaluación y cambio de día --------------------------------------------------------
    def _programar_reevaluacion(self) -> None:
        """(Re)programa la reevaluación periódica de tramos omitidos por condiciones."""
        if self._cancelar_reevaluacion:
            self._cancelar_reevaluacion()
            self._cancelar_reevaluacion = None
        minutos = self.plan.config.reevaluate_minutes
        if minutos > 0:
            self._cancelar_reevaluacion = async_track_time_interval(
                self.hass, self._reevaluar, timedelta(minutes=minutos))

    async def _reevaluar(self, _ahora: datetime) -> None:
        """Reevalúa, habitación a habitación, los tramos omitidos por condiciones."""
        assert self.runner is not None
        for sala_id in sorted(self.runner.salas_pendientes()):
            async with self._cerrojos[sala_id]:
                try:
                    await self.runner.reevaluate(sala_id)
                except Exception:  # noqa: BLE001 - un fallo no debe parar el resto
                    _LOGGER.exception("Error al reevaluar %s", sala_id)
        self._avisar()

    @callback
    def _medianoche(self, _ahora: datetime) -> None:
        """Las pausas cambian por fecha: se refrescan las entidades a medianoche."""
        self._avisar()
