# Versión: 2026.12.6
"""Operaciones que cambian el plan: de una en una, con copia en el historial y guardado en disco."""
from __future__ import annotations

import logging
from typing import Any

from ..core import settings as ajustes
from ..core.engine.editor import PlanEditor
from ..core.models import Plan

_LOGGER = logging.getLogger(__name__)


class EdicionMixin:
    """Parte del controlador que modifica el plan (la usa `Controller`).

    Toda operación lee, calcula y guarda con `_cerrojo_plan` tomado: si dos coinciden, la segunda
    parte del resultado de la primera en vez de pisarlo.
    """

    # --- Operaciones ----------------------------------------------------------------
    async def async_set_room_enabled(self, room_id: str, habilitada: bool) -> None:
        """Habilita o deshabilita una habitación y lo guarda."""
        async with self._cerrojo_plan:
            sala = self.plan.room(room_id)
            if sala is None:
                return
            estaba_habilitada = sala.enabled
            sala.enabled = habilitada
            await self.store.async_save(self.plan)
        self._avisar()
        if estaba_habilitada != habilitada and self.runner is not None:
            # Deshabilitar: se apaga lo encendido y pasa a manual. Habilitar: procesa el tramo en curso
            trabajo = (self._procesar_habilitada if habilitada else self._apagar_deshabilitada)(room_id)
            self._lanzar(trabajo, f"habilitar_{room_id}")

    def habitaciones_del_grupo(self, grupo: str) -> list[str]:
        """Ids de las habitaciones (dispositivos) que pertenecen a un grupo."""
        return [r.id for r in self.plan.rooms if r.group == grupo]

    async def async_set_group_enabled(self, grupo: str, habilitado: bool) -> int:
        """Habilita o deshabilita todos los dispositivos de un grupo. Devuelve cuántos cambiaron."""
        cambiados = 0
        for room_id in self.habitaciones_del_grupo(grupo):
            sala = self.plan.room(room_id)
            if sala is not None and sala.enabled != habilitado:
                await self.async_set_room_enabled(room_id, habilitado)
                cambiados += 1
        return cambiados

    async def _procesar_habilitada(self, room_id: str) -> None:
        """Procesa el tramo en curso de una habitación recién habilitada (con su cerrojo)."""
        assert self.runner is not None
        async with self._cerrojos[room_id]:
            try:
                await self.runner.procesar_al_habilitar(room_id)
                self.runner.adoptar_encendidos()  # encendida a mano mientras estaba deshabilitada
                self._programar_manual()
            except Exception:  # noqa: BLE001 - un fallo no debe romper el servicio
                _LOGGER.exception("Error al procesar %s tras habilitarla", room_id)
        self._guardar_runtime()
        self._avisar()

    async def _apagar_deshabilitada(self, room_id: str) -> None:
        """Apaga el dispositivo de una habitación recién deshabilitada (con el cerrojo de la habitación)."""
        assert self.runner is not None
        async with self._cerrojos[room_id]:
            try:
                await self.runner.apagar_por_deshabilitar(room_id)
            except Exception:  # noqa: BLE001 - un fallo no debe romper el servicio
                _LOGGER.exception("Error al apagar %s tras deshabilitarla", room_id)
        self._guardar_runtime()
        self._avisar()

    async def async_set_away(self, ausente: bool) -> None:
        """Activa o desactiva el modo ausencia global y lo guarda."""
        async with self._cerrojo_plan:
            self.plan.config.away_mode = ausente
            await self.store.async_save(self.plan)
        self._avisar()

    async def async_replace_plan(self, plan: Plan, motivo: str | None = None) -> None:
        """Sustituye el plan completo, lo guarda y reprograma.

        Si se indica `motivo`, antes se guarda una copia del plan actual en el historial.
        """
        async with self._cerrojo_plan:
            await self._aplicar_plan(plan, motivo)

    async def _aplicar_plan(self, plan: Plan, motivo: str | None) -> None:
        """Aplica un plan ya calculado (con `_cerrojo_plan` tomado)."""
        assert self.runner is not None
        if motivo and self.plan.rooms:
            self.history.registrar(self.plan, motivo, self.clock.now())
            await self.history_store.async_save(self.history.to_list())
        self.plan = plan
        self.runner.set_plan(plan)
        await self.store.async_save(plan)
        self._recuperar_apagados()  # tramos borrados, acortados o deshabilitados mientras calentaban
        self._ultimo_instante = self.clock.now()
        self.runner.adoptar_encendidos()  # p. ej. se acaba de configurar un límite con el dispositivo ya encendido
        self._programar()
        self._programar_reevaluacion()
        self._avisar()

    # --- Edición de tramos (la validación completa la hace PlanEditor) -----------------
    def validar_tramo(self, room_id: str, tramo: dict[str, Any], slot_id: str | None) -> dict[str, Any]:
        """Valida un tramo sin guardarlo (vista previa del editor)."""
        return PlanEditor.validar(self.plan, room_id, tramo, slot_id)

    async def async_guardar_tramo(self, room_id: str, tramo: dict[str, Any],
                                  slot_id: str | None = None) -> str:
        """Crea o modifica un tramo. Lanza ConfigError si no es válido."""
        async with self._cerrojo_plan:
            nuevo, id_ = PlanEditor.guardar_tramo(self.plan, room_id, tramo, slot_id)
            await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_GUARDAR.format(
                habitacion=room_id, tramo=id_))
            return id_

    async def async_borrar_tramo(self, room_id: str, slot_id: str) -> None:
        """Elimina un tramo. Lanza ConfigError si no existe."""
        async with self._cerrojo_plan:
            nuevo = PlanEditor.borrar_tramo(self.plan, room_id, slot_id)
            await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_BORRAR.format(
                habitacion=room_id, tramo=slot_id))

    # --- Habitaciones -------------------------------------------------------------------
    def validar_habitacion(self, datos: dict[str, Any], room_id: str | None) -> dict[str, Any]:
        """Valida una habitación sin guardarla."""
        return PlanEditor.validar_habitacion(self.plan, datos, room_id)

    async def async_guardar_habitacion(self, datos: dict[str, Any], room_id: str | None = None) -> str:
        """Crea o modifica una habitación (copia previa en el historial). Lanza ConfigError."""
        async with self._cerrojo_plan:
            nuevo, id_ = PlanEditor.guardar_habitacion(self.plan, datos, room_id)
            await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_HAB_GUARDAR.format(habitacion=id_))
            return id_

    async def async_borrar_habitacion(self, room_id: str) -> None:
        """Elimina una habitación y sus tramos. Lanza ConfigError si no existe."""
        async with self._cerrojo_plan:
            nuevo = PlanEditor.borrar_habitacion(self.plan, room_id)
            await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_HAB_BORRAR.format(habitacion=room_id))

    def firma_habitaciones(self) -> list[tuple[str, str, str | None]]:
        """(id, nombre, grupo) de cada habitación: si cambia, hay que recrear las entidades."""
        return [(r.id, r.name, r.group) for r in self.plan.rooms]

    # --- Ajustes globales («Casa») --------------------------------------------------------
    def global_config(self) -> dict[str, Any]:
        """Ajustes globales completos (incluye los servicios de aviso: solo para administradores)."""
        return self.plan.config.to_dict()

    def validar_global(self, datos: dict[str, Any]) -> dict[str, Any]:
        """Valida los ajustes globales sin guardarlos."""
        return PlanEditor.validar_global(self.plan, datos)

    async def async_guardar_global(self, datos: dict[str, Any]) -> None:
        """Guarda los ajustes globales (copia previa en el historial). Lanza ConfigError."""
        async with self._cerrojo_plan:
            nuevo = PlanEditor.guardar_global(self.plan, datos)
            await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_GLOBAL)

    # --- Pausas -----------------------------------------------------------------------------
    def validar_pausa(self, pausa: dict[str, Any], pause_id: str | None, room_id: str | None) -> dict[str, Any]:
        """Valida una pausa sin guardarla."""
        return PlanEditor.validar_pausa(self.plan, pausa, pause_id, room_id)

    async def async_guardar_pausa(self, pausa: dict[str, Any], pause_id: str | None = None,
                                  room_id: str | None = None) -> str:
        """Crea o modifica una pausa (copia previa en el historial). Lanza ConfigError."""
        async with self._cerrojo_plan:
            nuevo, id_ = PlanEditor.guardar_pausa(self.plan, pausa, pause_id, room_id)
            ambito = room_id or ajustes.PAUSA_AMBITO_CASA
            await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_PAUSA_GUARDAR.format(ambito=ambito, pausa=id_))
            return id_

    async def async_borrar_pausa(self, pause_id: str, room_id: str | None = None) -> None:
        """Elimina una pausa. Lanza ConfigError si no existe."""
        async with self._cerrojo_plan:
            nuevo = PlanEditor.borrar_pausa(self.plan, pause_id, room_id)
            ambito = room_id or ajustes.PAUSA_AMBITO_CASA
            await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_PAUSA_BORRAR.format(ambito=ambito, pausa=pause_id))

    async def async_fijar_pausa(self, room_id: str | None, motivo: str, desde: str,
                                hasta: str | None, habilitada: bool = True) -> tuple[str, str]:
        """Crea o actualiza la pausa con ese motivo (idempotente). Devuelve (id, resultado)."""
        async with self._cerrojo_plan:
            nuevo, id_, resultado = PlanEditor.fijar_pausa(self.plan, room_id, motivo, desde, hasta, habilitada)
            if resultado != ajustes.PAUSA_SIN_CAMBIOS:
                ambito = room_id or ajustes.PAUSA_AMBITO_CASA
                await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_PAUSA_GUARDAR.format(ambito=ambito, pausa=id_))
            return id_, resultado

    async def async_quitar_pausas(self, room_id: str | None, pause_id: str | None = None,
                                  motivo: str | None = None) -> int:
        """Quita pausas por id o por motivo. Devuelve cuántas se quitaron (puede ser 0)."""
        async with self._cerrojo_plan:
            nuevo, quitadas = PlanEditor.quitar_pausas(self.plan, room_id, pause_id, motivo)
            if quitadas:
                ambito = room_id or ajustes.PAUSA_AMBITO_CASA
                await self._aplicar_plan(nuevo, ajustes.MOTIVO_HIST_PAUSA_BORRAR.format(
                    ambito=ambito, pausa=pause_id or motivo))
            return quitadas

    # --- Historial de versiones -------------------------------------------------------------
    def historial(self) -> list[dict[str, Any]]:
        """Versiones guardadas del plan (de la más reciente a la más antigua)."""
        return self.history.listar()

    async def async_restaurar(self, indice: int) -> None:
        """Restaura una versión; conserva el modo ausencia y las habitaciones habilitadas actuales."""
        async with self._cerrojo_plan:
            plan = self.history.obtener(indice)
            plan.config.away_mode = self.plan.config.away_mode
            for sala in plan.rooms:
                actual = self.plan.room(sala.id)
                if actual is not None:
                    sala.enabled = actual.enabled
            await self._aplicar_plan(plan, ajustes.MOTIVO_HIST_RESTAURAR)
