# Versión: 2026.12.5
"""Controlador: une el motor puro con Home Assistant (temporizador y estado)."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (async_track_point_in_time, async_track_state_change_event,
                                        async_track_time_change, async_track_time_interval)
from homeassistant.helpers.start import async_at_started

from ..core import settings as ajustes
from ..core.engine import Notifier, PlannedEvent, Runner
from ..core.engine.editor import PlanEditor
from ..core.engine.history import History
from ..core.engine.overview import OverviewBuilder
from ..core.models import Plan, Slot
from .adapters import HAActuator, HAClock, HAEvents, HANotify, HAState
from .store import HistoryStore, PlanStore, RuntimeStore

_LOGGER = logging.getLogger(__name__)


class Controller:
    """Programa un único temporizador al próximo evento y ejecuta el motor."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.store = PlanStore(hass)
        self.history_store = HistoryStore(hass)
        self.runtime_store = RuntimeStore(hass)
        self._listo = asyncio.Event()  # se activa al terminar la secuencia de arranque
        self.history = History()
        self.clock = HAClock()
        self.plan = Plan()
        self.runner: Runner | None = None
        self.notifier: Notifier | None = None
        # Última decisión por habitación (para los sensores)
        self.ultimos: dict[str, dict[str, Any]] = {}
        self._cancelar_temporizador: Callable[[], None] | None = None
        self._cancelar_arranque: Callable[[], None] | None = None
        self._cancelar_medianoche: Callable[[], None] | None = None
        self._cancelar_reevaluacion: Callable[[], None] | None = None
        self._cancelar_manual: Callable[[], None] | None = None  # temporizador del límite manual
        self._cancelar_escucha: Callable[[], None] | None = None  # cambios de estado de los dispositivos
        self._ultimo_instante: datetime = self.clock.now()
        self._tareas: set[asyncio.Task] = set()
        self._cerrojos: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    # --- Ciclo de vida -----------------------------------------------------------
    async def async_start(self) -> None:
        """Carga el plan, crea el motor y programa el primer evento."""
        self.plan = await self.store.async_load()
        self.history = History(await self.history_store.async_load())
        self.notifier = Notifier(self.plan, HANotify(self.hass), self.clock)
        self.runner = Runner(self.plan, HAState(self.hass), HAActuator(self.hass),
                             self.notifier, self.clock, HAEvents(self.hass, self._registrar))
        # Estado de lo ya gestionado antes de un reinicio (None = primer arranque con esta función)
        guardado = await self.runtime_store.async_load()
        self.runner.cargar_estado(guardado)
        if guardado is None:
            self._guardar_runtime()
        self._ultimo_instante = self.clock.now()
        self._programar_reevaluacion()
        self._cancelar_arranque = async_at_started(self.hass, self._al_arrancar)
        self._cancelar_medianoche = async_track_time_change(
            self.hass, self._medianoche, hour=0, minute=0, second=10)
        self._programar()

    def async_stop(self) -> None:
        """Cancela el temporizador y las tareas en curso."""
        if self._cancelar_temporizador:
            self._cancelar_temporizador()
            self._cancelar_temporizador = None
        if self._cancelar_arranque:
            self._cancelar_arranque()
            self._cancelar_arranque = None
        if self._cancelar_medianoche:
            self._cancelar_medianoche()
            self._cancelar_medianoche = None
        if self._cancelar_reevaluacion:
            self._cancelar_reevaluacion()
            self._cancelar_reevaluacion = None
        for cancelar in (self._cancelar_manual, self._cancelar_escucha):
            if cancelar:
                cancelar()
        self._cancelar_manual = self._cancelar_escucha = None
        for tarea in list(self._tareas):
            tarea.cancel()
        self._tareas.clear()

    async def _al_arrancar(self, _hass: HomeAssistant) -> None:
        """Cuando Home Assistant ha arrancado, lanza la secuencia de arranque en segundo plano."""
        tarea = self.hass.async_create_background_task(self._arranque(), name=f"{ajustes.DOMAIN}_arranque")
        self._tareas.add(tarea)
        tarea.add_done_callback(self._tareas.discard)

    async def _arranque(self) -> None:
        """Espera a que las entidades se estabilicen y aplica solo lo que se perdió durante la caída."""
        assert self.runner is not None
        try:
            await asyncio.sleep(self.plan.config.startup_delay_seconds)
            self._recuperar_apagados()  # fines perdidos durante la caída o la recarga
            await self.runner.catch_up()
            await self._reintentar_sin_datos()
            self.runner.adoptar_encendidos()  # lo encendido sin origen conocido empieza a contar
            self._guardar_runtime()
            self._programar_manual()
        except Exception:  # noqa: BLE001 - el arranque nunca debe dejar el motor bloqueado
            _LOGGER.exception("Error en la secuencia de arranque")
        finally:
            self._listo.set()
            self._avisar()

    def _recuperar_apagados(self) -> None:
        """Lanza en segundo plano el repaso de cada habitación con un apagado debido."""
        assert self.runner is not None
        for room_id in self.runner.apagados_debidos():
            tarea = self.hass.async_create_background_task(
                self._recuperar_apagado(room_id), name=f"{ajustes.DOMAIN}_recuperar_{room_id}")
            self._tareas.add(tarea)
            tarea.add_done_callback(self._tareas.discard)

    async def _recuperar_apagado(self, room_id: str) -> None:
        """Apaga, si procede, una habitación cuyo fin se perdió (con su cerrojo)."""
        assert self.runner is not None
        async with self._cerrojos[room_id]:
            try:
                await self.runner.recuperar_apagado(room_id)
            except Exception:  # noqa: BLE001 - un fallo no debe parar el resto
                _LOGGER.exception("Error al recuperar el apagado de %s", room_id)
        self._guardar_runtime()
        self._avisar()

    async def _reintentar_sin_datos(self) -> None:
        """Reintenta cada minuto los tramos omitidos por falta de datos, durante unos minutos."""
        assert self.runner is not None
        limite = self.clock.now() + timedelta(seconds=ajustes.ARRANQUE_REINTENTO_MAX_SEGUNDOS)
        while self.runner.salas_pendientes(solo_sin_datos=True) and self.clock.now() < limite:
            await asyncio.sleep(ajustes.ARRANQUE_REINTENTO_SEGUNDOS)
            for sala_id in sorted(self.runner.salas_pendientes(solo_sin_datos=True)):
                async with self._cerrojos[sala_id]:
                    await self.runner.reevaluate(sala_id, solo_sin_datos=True)

    async def _esperar_estabilizacion(self) -> None:
        """Los inicios que caen justo tras arrancar esperan a que acabe la secuencia de arranque."""
        margen = (self.plan.config.startup_delay_seconds + ajustes.ARRANQUE_REINTENTO_MAX_SEGUNDOS + 60)
        try:
            await asyncio.wait_for(self._listo.wait(), timeout=margen)
        except asyncio.TimeoutError:
            _LOGGER.warning("La secuencia de arranque tardó demasiado; se continúa")

    # --- Planificación -----------------------------------------------------------
    def _programar(self) -> None:
        """Programa el temporizador al siguiente evento del plan."""
        if self._cancelar_temporizador:
            self._cancelar_temporizador()
            self._cancelar_temporizador = None
        assert self.runner is not None
        siguiente = self.runner.planner.next_event(self.clock.now())
        if siguiente is not None:
            self._cancelar_temporizador = async_track_point_in_time(
                self.hass, self._disparar, siguiente.when)
        self._escuchar_actuadores()
        self._programar_manual()

    # --- Límite de lo encendido a mano ----------------------------------------------------
    def _escuchar_actuadores(self) -> None:
        """Escucha los cambios de estado de los dispositivos de habitaciones con límite manual."""
        if self._cancelar_escucha:
            self._cancelar_escucha()
            self._cancelar_escucha = None
        salas = {s.actuator.entity_id: s.id for s in self.plan.rooms if s.manual_max_minutes is not None}
        if salas:
            self._cancelar_escucha = async_track_state_change_event(
                self.hass, list(salas), lambda evento: self._estado_cambiado(salas, evento))

    @callback
    def _estado_cambiado(self, salas: dict[str, str], evento: Any) -> None:
        """Un dispositivo vigilado cambió de estado."""
        if self.runner is None:
            return
        room_id = salas.get(evento.data.get("entity_id"))
        if room_id:
            self.runner.cambio_estado(room_id)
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

    async def _disparar(self, _ahora: datetime) -> None:
        """Se ejecuta al llegar el instante programado."""
        assert self.runner is not None
        ahora = self.clock.now()
        # Los eventos demasiado antiguos (p. ej. tras suspender el equipo) se descartan
        desde = max(self._ultimo_instante,
                    ahora - timedelta(seconds=ajustes.TOLERANCIA_RETRASO_SEGUNDOS))
        self._ultimo_instante = ahora
        eventos = self.runner.planner.events_between(desde, ahora)
        self._programar()
        por_sala: dict[str, list[PlannedEvent]] = defaultdict(list)
        for evento in eventos:
            por_sala[evento.room_id].append(evento)
        for sala_id, lista in por_sala.items():
            tarea = self.hass.async_create_background_task(
                self._ejecutar_sala(sala_id, lista, programado=True), name=f"{ajustes.DOMAIN}_{sala_id}")
            self._tareas.add(tarea)
            tarea.add_done_callback(self._tareas.discard)
        self._avisar()

    async def _ejecutar_sala(self, sala_id: str, eventos: list[PlannedEvent],
                             forzar: bool = False, programado: bool = False) -> None:
        """Ejecuta en orden los eventos de una habitación (con cerrojo por habitación).

        `programado`: vienen del temporizador, así que un inicio cuyo tramo ya terminó se descarta.
        """
        assert self.runner is not None
        if not forzar and any(e.kind == ajustes.EVENTO_INICIO for e in eventos):
            await self._esperar_estabilizacion()
        async with self._cerrojos[sala_id]:
            for evento in eventos:
                if (not forzar and evento.kind == ajustes.EVENTO_INICIO
                        and self.runner.ya_gestionado(evento.room_id, evento.slot_id, evento.when)):
                    continue  # p. ej. ya lo aplicó la secuencia de arranque
                if programado and evento.kind == ajustes.EVENTO_INICIO and not self.runner.inicio_vigente(evento):
                    _LOGGER.info(ajustes.LOG_INICIO_CADUCADO, evento.room_id, evento.slot_id)
                    continue  # terminó mientras se esperaba: su fin ya pasó y nadie lo apagaría
                try:
                    await self.runner.handle(evento, forzar=forzar)
                except Exception:  # noqa: BLE001 - un fallo no debe parar el resto
                    _LOGGER.exception("Error al procesar el evento %s", evento)
        self._avisar()

    # --- Registro y señales -------------------------------------------------------
    def _registrar(self, datos: dict[str, Any]) -> None:
        """Guarda la última decisión de la habitación y avisa a las entidades."""
        self.ultimos[datos["room_id"]] = datos
        self._guardar_runtime()
        self._avisar()

    def _guardar_runtime(self) -> None:
        """Guarda (con retraso) lo ya gestionado, para respetarlo tras un reinicio."""
        if self.runner is not None:
            self.runtime_store.guardar_diferido(self.runner.estado_arranque)

    def _avisar(self) -> None:
        """Pide a las entidades que se actualicen."""
        async_dispatcher_send(self.hass, ajustes.SENAL_ACTUALIZACION)

    # --- Consultas para las entidades ------------------------------------------------
    def proximo(self, room_id: str) -> PlannedEvent | None:
        """Próximo evento (inicio/fin/reintento) de la habitación."""
        assert self.runner is not None
        return self.runner.planner.next_event(self.clock.now(), room_id)

    def tramo_activo(self, room_id: str) -> Slot | None:
        """Tramo habilitado activo ahora en una habitación habilitada."""
        sala = self.plan.room(room_id)
        if sala is None or not sala.enabled or self.runner is None:
            return None
        for tramo in self.runner.planner.active_slots(sala, self.clock.now()):
            if tramo.enabled:
                return tramo
        return None

    def card_summary(self) -> dict[str, Any]:
        """Resumen reducido para la tarjeta Lovelace."""
        return OverviewBuilder(self.plan, HAState(self.hass)).build_card(self.clock.now(), self.ultimos)

    def overview(self) -> dict[str, Any]:
        """Resumen de solo lectura para el panel (línea de tiempo, estado, simulación)."""
        return OverviewBuilder(self.plan, HAState(self.hass)).build(self.clock.now(), self.ultimos)

    # --- Operaciones ----------------------------------------------------------------
    async def async_set_room_enabled(self, room_id: str, habilitada: bool) -> None:
        """Habilita o deshabilita una habitación y lo guarda."""
        sala = self.plan.room(room_id)
        if sala is not None:
            estaba_habilitada = sala.enabled
            sala.enabled = habilitada
            await self.store.async_save(self.plan)
            self._avisar()
            if estaba_habilitada != habilitada and self.runner is not None:
                # Deshabilitar: se apaga lo encendido y pasa a manual. Habilitar: procesa el tramo en curso
                trabajo = (self._procesar_habilitada if habilitada else self._apagar_deshabilitada)(room_id)
                tarea = self.hass.async_create_background_task(
                    trabajo, name=f"{ajustes.DOMAIN}_habilitar_{room_id}")
                self._tareas.add(tarea)
                tarea.add_done_callback(self._tareas.discard)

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
        self._avisar()

    async def _apagar_deshabilitada(self, room_id: str) -> None:
        """Apaga el dispositivo de una habitación recién deshabilitada (con el cerrojo de la habitación)."""
        assert self.runner is not None
        async with self._cerrojos[room_id]:
            try:
                await self.runner.apagar_por_deshabilitar(room_id)
            except Exception:  # noqa: BLE001 - un fallo no debe romper el servicio
                _LOGGER.exception("Error al apagar %s tras deshabilitarla", room_id)
        self._avisar()

    async def async_set_away(self, ausente: bool) -> None:
        """Activa o desactiva el modo ausencia global y lo guarda."""
        self.plan.config.away_mode = ausente
        await self.store.async_save(self.plan)
        self._avisar()

    async def async_replace_plan(self, plan: Plan, motivo: str | None = None) -> None:
        """Sustituye el plan completo, lo guarda y reprograma.

        Si se indica `motivo`, antes se guarda una copia del plan actual en el historial.
        """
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
        nuevo, id_ = PlanEditor.guardar_tramo(self.plan, room_id, tramo, slot_id)
        await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_GUARDAR.format(
            habitacion=room_id, tramo=id_))
        return id_

    async def async_borrar_tramo(self, room_id: str, slot_id: str) -> None:
        """Elimina un tramo. Lanza ConfigError si no existe."""
        nuevo = PlanEditor.borrar_tramo(self.plan, room_id, slot_id)
        await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_BORRAR.format(
            habitacion=room_id, tramo=slot_id))

    # --- Habitaciones -------------------------------------------------------------------
    def validar_habitacion(self, datos: dict[str, Any], room_id: str | None) -> dict[str, Any]:
        """Valida una habitación sin guardarla."""
        return PlanEditor.validar_habitacion(self.plan, datos, room_id)

    async def async_guardar_habitacion(self, datos: dict[str, Any], room_id: str | None = None) -> str:
        """Crea o modifica una habitación (copia previa en el historial). Lanza ConfigError."""
        nuevo, id_ = PlanEditor.guardar_habitacion(self.plan, datos, room_id)
        await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_HAB_GUARDAR.format(habitacion=id_))
        return id_

    async def async_borrar_habitacion(self, room_id: str) -> None:
        """Elimina una habitación y sus tramos. Lanza ConfigError si no existe."""
        nuevo = PlanEditor.borrar_habitacion(self.plan, room_id)
        await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_HAB_BORRAR.format(habitacion=room_id))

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
        nuevo = PlanEditor.guardar_global(self.plan, datos)
        await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_GLOBAL)

    # --- Pausas -----------------------------------------------------------------------------
    def validar_pausa(self, pausa: dict[str, Any], pause_id: str | None, room_id: str | None) -> dict[str, Any]:
        """Valida una pausa sin guardarla."""
        return PlanEditor.validar_pausa(self.plan, pausa, pause_id, room_id)

    async def async_guardar_pausa(self, pausa: dict[str, Any], pause_id: str | None = None,
                                  room_id: str | None = None) -> str:
        """Crea o modifica una pausa (copia previa en el historial). Lanza ConfigError."""
        nuevo, id_ = PlanEditor.guardar_pausa(self.plan, pausa, pause_id, room_id)
        ambito = room_id or ajustes.PAUSA_AMBITO_CASA
        await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_PAUSA_GUARDAR.format(ambito=ambito, pausa=id_))
        return id_

    async def async_borrar_pausa(self, pause_id: str, room_id: str | None = None) -> None:
        """Elimina una pausa. Lanza ConfigError si no existe."""
        nuevo = PlanEditor.borrar_pausa(self.plan, pause_id, room_id)
        ambito = room_id or ajustes.PAUSA_AMBITO_CASA
        await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_PAUSA_BORRAR.format(ambito=ambito, pausa=pause_id))

    async def async_fijar_pausa(self, room_id: str | None, motivo: str, desde: str,
                                hasta: str | None, habilitada: bool = True) -> tuple[str, str]:
        """Crea o actualiza la pausa con ese motivo (idempotente). Devuelve (id, resultado)."""
        nuevo, id_, resultado = PlanEditor.fijar_pausa(self.plan, room_id, motivo, desde, hasta, habilitada)
        if resultado != ajustes.PAUSA_SIN_CAMBIOS:
            ambito = room_id or ajustes.PAUSA_AMBITO_CASA
            await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_PAUSA_GUARDAR.format(ambito=ambito, pausa=id_))
        return id_, resultado

    async def async_quitar_pausas(self, room_id: str | None, pause_id: str | None = None,
                                  motivo: str | None = None) -> int:
        """Quita pausas por id o por motivo. Devuelve cuántas se quitaron (puede ser 0)."""
        nuevo, quitadas = PlanEditor.quitar_pausas(self.plan, room_id, pause_id, motivo)
        if quitadas:
            ambito = room_id or ajustes.PAUSA_AMBITO_CASA
            await self.async_replace_plan(nuevo, ajustes.MOTIVO_HIST_PAUSA_BORRAR.format(
                ambito=ambito, pausa=pause_id or motivo))
        return quitadas

    def en_pausa(self, room_id: str) -> tuple[Any, bool] | None:
        """Pausa vigente que afecta a la habitación: (pausa, es_global) o None."""
        sala = self.plan.room(room_id)
        if sala is None or self.runner is None:
            return None
        return self.runner.pausa_vigente(sala)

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

    def _medianoche(self, _ahora: datetime) -> None:
        """Las pausas cambian por fecha: se refrescan las entidades a medianoche."""
        self._avisar()

    def historial(self) -> list[dict[str, Any]]:
        """Versiones guardadas del plan (de la más reciente a la más antigua)."""
        return self.history.listar()

    async def async_restaurar(self, indice: int) -> None:
        """Restaura una versión; conserva el modo ausencia y las habitaciones habilitadas actuales."""
        plan = self.history.obtener(indice)
        plan.config.away_mode = self.plan.config.away_mode
        for sala in plan.rooms:
            actual = self.plan.room(sala.id)
            if actual is not None:
                sala.enabled = actual.enabled
        await self.async_replace_plan(plan, ajustes.MOTIVO_HIST_RESTAURAR)

    async def async_run_slot(self, room_id: str, slot_id: str, forzar: bool) -> None:
        """Ejecuta ahora el inicio de un tramo."""
        evento = PlannedEvent(self.clock.now(), ajustes.EVENTO_INICIO, room_id, slot_id)
        await self._ejecutar_sala(room_id, [evento], forzar=forzar)

    async def async_test_notification(self, canal_id: str) -> bool:
        """Envía un aviso de prueba a un canal."""
        assert self.notifier is not None
        return await self.notifier.probar(canal_id)
