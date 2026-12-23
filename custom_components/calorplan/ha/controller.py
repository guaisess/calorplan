# Versión: 2026.12.6
"""Controlador: une el motor puro con Home Assistant (temporizador y estado)."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (async_track_point_in_time, async_track_time_change,
                                        async_track_time_interval)
from homeassistant.helpers.start import async_at_started

from ..core import settings as ajustes
from ..core.engine import Notifier, PlannedEvent, Runner
from ..core.engine.history import History
from ..core.engine.overview import OverviewBuilder
from ..core.models import Plan, Slot
from .adapters import HAActuator, HAClock, HAEvents, HANotify, HAState
from .edicion import EdicionMixin
from .store import HistoryStore, PlanStore, RuntimeStore
from .vigilancia import VigilanciaMixin

_LOGGER = logging.getLogger(__name__)


class Controller(EdicionMixin, VigilanciaMixin):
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
        self._cancelar_repaso: Callable[[], None] | None = None  # reintento periódico de lo que falló
        self._vigiladas: dict[str, str] = {}  # dispositivos con límite manual: entidad → habitación
        self._ultimo_instante: datetime = self.clock.now()
        self._tareas: set[asyncio.Task] = set()
        self._cerrojos: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._cerrojo_plan = asyncio.Lock()  # los cambios del plan van de uno en uno

    # --- Ciclo de vida -----------------------------------------------------------
    async def async_start(self) -> None:
        """Carga el plan, crea el motor y programa el primer evento."""
        self.plan = await self.store.async_load()
        self.history = History(await self.history_store.async_load())
        self.notifier = Notifier(self.plan, HANotify(self.hass), self.clock)
        self.runner = Runner(self.plan, HAState(self.hass), HAActuator(self.hass),
                             self.notifier, self.clock, HAEvents(self.hass, self._registrar))
        self.runner.encendidas.al_cambiar = self._guardar_runtime  # un apagado debido nunca queda sin guardar
        # Estado de lo ya gestionado antes de un reinicio (None = primer arranque con esta función)
        guardado = await self.runtime_store.async_load()
        self.runner.cargar_estado(guardado)
        if guardado is None:
            self._guardar_runtime()
        self._ultimo_instante = self.clock.now()
        self._programar_reevaluacion()
        self._cancelar_arranque = async_at_started(self.hass, self._al_arrancar)
        self._cancelar_medianoche = async_track_time_change(
            self.hass, self._medianoche, **ajustes.REFRESCO_DIARIO)
        self._cancelar_repaso = async_track_time_interval(
            self.hass, self._repasar_fallos, timedelta(minutes=ajustes.REPASO_MINUTOS))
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
        for cancelar in (self._cancelar_manual, self._cancelar_escucha, self._cancelar_repaso):
            if cancelar:
                cancelar()
        self._cancelar_manual = self._cancelar_escucha = self._cancelar_repaso = None
        for tarea in list(self._tareas):
            tarea.cancel()
        self._tareas.clear()

    async def _al_arrancar(self, _hass: HomeAssistant) -> None:
        """Cuando Home Assistant ha arrancado, lanza la secuencia de arranque en segundo plano."""
        self._lanzar(self._arranque(), "arranque")

    def _lanzar(self, corrutina: Coroutine[Any, Any, None], nombre: str) -> None:
        """Ejecuta una corrutina en segundo plano; se cancela al detener el controlador."""
        tarea = self.hass.async_create_background_task(corrutina, name=f"{ajustes.DOMAIN}_{nombre}")
        self._tareas.add(tarea)
        tarea.add_done_callback(self._tareas.discard)

    async def _arranque(self) -> None:
        """Espera a que las entidades se estabilicen y aplica solo lo que se perdió durante la caída."""
        assert self.runner is not None
        try:
            await asyncio.sleep(self.plan.config.startup_delay_seconds)
            self._recuperar_apagados()  # fines perdidos durante la caída o la recarga
            for room_id in [r.id for r in self.plan.rooms]:
                await self._aplicar_inicio_perdido(room_id)
            await self._reintentar_sin_datos()
            self.runner.adoptar_encendidos()  # lo encendido sin origen conocido empieza a contar
            self._guardar_runtime()
            self._programar_manual()
        except Exception:  # noqa: BLE001 - el arranque nunca debe dejar el motor bloqueado
            _LOGGER.exception("Error en la secuencia de arranque")
        finally:
            self._listo.set()
            self._avisar()

    async def _aplicar_inicio_perdido(self, room_id: str) -> None:
        """Aplica el tramo en curso de una habitación (con su cerrojo: su fin puede llegar mientras tanto)."""
        assert self.runner is not None
        async with self._cerrojos[room_id]:
            try:
                await self.runner.catch_up(room_id)
            except Exception:  # noqa: BLE001 - un fallo no debe parar el resto
                _LOGGER.exception("Error al aplicar el tramo en curso de %s", room_id)

    def _recuperar_apagados(self) -> None:
        """Lanza en segundo plano el repaso de cada habitación con un apagado debido."""
        assert self.runner is not None
        for room_id in self.runner.apagados_debidos():
            self._lanzar(self._recuperar_apagado(room_id), f"recuperar_{room_id}")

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
        margen = (self.plan.config.startup_delay_seconds + ajustes.ARRANQUE_REINTENTO_MAX_SEGUNDOS
                  + ajustes.ARRANQUE_MARGEN_SEGUNDOS)
        try:
            await asyncio.wait_for(self._listo.wait(), timeout=margen)
        except asyncio.TimeoutError:
            _LOGGER.warning(ajustes.LOG_ARRANQUE_LENTO)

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

    async def _disparar(self, _ahora: datetime) -> None:
        """Se ejecuta al llegar el instante programado."""
        assert self.runner is not None
        ahora = self.clock.now()
        # Los eventos demasiado antiguos (p. ej. tras suspender el equipo) se descartan; un fin descartado
        # lo recupera el repaso periódico. En UTC: restar en hora local falla en los cambios de hora
        desde = max(self._ultimo_instante.astimezone(timezone.utc),
                    ahora.astimezone(timezone.utc) - timedelta(seconds=ajustes.TOLERANCIA_RETRASO_SEGUNDOS),
                    ).astimezone(ahora.tzinfo)
        self._ultimo_instante = ahora
        eventos = self.runner.planner.events_between(desde, ahora)
        self._programar()
        por_sala: dict[str, list[PlannedEvent]] = defaultdict(list)
        for evento in eventos:
            por_sala[evento.room_id].append(evento)
        for sala_id, lista in por_sala.items():
            self._lanzar(self._ejecutar_sala(sala_id, lista, programado=True), sala_id)
        self._avisar()

    async def _ejecutar_sala(self, sala_id: str, eventos: list[PlannedEvent],
                             forzar: bool = False, programado: bool = False) -> None:
        """Ejecuta en orden los eventos de una habitación (con cerrojo por habitación).

        `programado`: vienen del temporizador, así que un inicio cuyo tramo ya terminó se descarta.
        """
        assert self.runner is not None
        if (not forzar and not self._listo.is_set()
                and (inicios := [e for e in eventos if e.kind == ajustes.EVENTO_INICIO])):
            if len(inicios) < len(eventos):  # los apagados no esperan al arranque
                await self._ejecutar_sala(
                    sala_id, [e for e in eventos if e not in inicios], programado=programado)
            eventos = inicios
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

    def en_pausa(self, room_id: str) -> tuple[Any, bool] | None:
        """Pausa vigente que afecta a la habitación: (pausa, es_global) o None."""
        sala = self.plan.room(room_id)
        if sala is None or self.runner is None:
            return None
        return self.runner.pausa_vigente(sala)

    async def async_run_slot(self, room_id: str, slot_id: str, forzar: bool) -> None:
        """Ejecuta ahora el inicio de un tramo."""
        evento = PlannedEvent(self.clock.now(), ajustes.EVENTO_INICIO, room_id, slot_id)
        await self._ejecutar_sala(room_id, [evento], forzar=forzar)
        self._guardar_runtime()
        self._programar_manual()  # fuera de su horario cuenta como un encendido manual

    async def async_test_notification(self, canal_id: str) -> bool:
        """Envía un aviso de prueba a un canal."""
        assert self.notifier is not None
        return await self.notifier.probar(canal_id)
