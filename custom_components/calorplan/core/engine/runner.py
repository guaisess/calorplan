# Versión: 2026.12.8
"""Ejecutor: aplica los eventos planificados sobre los actuadores."""
from __future__ import annotations

import logging

from .. import settings as ajustes
from ..models import Pause, Plan, Room, Slot, pausa_activa
from .apagados import ApagadosMixin
from .encendidas import Encendidas
from .evaluator import Evaluator
from .gestion import GestionMixin
from .manual import ManualGuard
from .notifier import Notifier
from .ordenes import Ordenes
from .planner import Planner
from .ports import ActuatorPort, ClockPort, EventPort, StatePort
from .records import Decision, PlannedEvent, Record

_LOGGER = logging.getLogger(__name__)


class Runner(ApagadosMixin, GestionMixin):
    """Ejecuta inicios, fines y reintentos con verificación y avisos."""

    def __init__(self, plan: Plan, state: StatePort, actuator: ActuatorPort,
                 notifier: Notifier, clock: ClockPort, events: EventPort) -> None:
        self._state = state
        self.ordenes = Ordenes(state, actuator, clock)
        self._notifier = notifier
        self._clock = clock
        self._events = events
        self._evaluator = Evaluator(state)
        self.manual = ManualGuard(plan)  # límite de lo encendido a mano
        self.encendidas = Encendidas()  # apagados que Calorplan debe
        self._iniciar_gestion()
        self.plan = plan
        self.planner = Planner(plan)
        self.set_plan(plan)

    def set_plan(self, plan: Plan) -> None:
        """Sustituye el plan (tras importar o recargar la configuración)."""
        self.plan = plan
        self.planner = Planner(plan)
        self.manual.plan = plan
        self._notifier.plan = plan

    # --- Entrada ---------------------------------------------------------------
    def inicio_vigente(self, evento: PlannedEvent) -> bool:
        """¿Sigue en curso la ocurrencia que abrió este inicio programado?"""
        sala = self.plan.room(evento.room_id)
        tramo = sala.slot(evento.slot_id) if sala else None
        return tramo is not None and self.planner.inicio_ocurrencia(tramo, self._clock.now()) == evento.when

    async def handle(self, evento: PlannedEvent, forzar: bool = False) -> Record | None:
        """Procesa un evento planificado. `forzar` ignora condiciones y ausencia."""
        sala = self.plan.room(evento.room_id)
        tramo = sala.slot(evento.slot_id) if sala else None
        if sala is None or tramo is None:
            _LOGGER.warning(ajustes.MOTIVO_TRAMO_INEXISTENTE)
            return None
        if evento.kind == ajustes.EVENTO_INICIO:
            return await self._inicio(sala, tramo, forzar)
        if not sala.enabled:
            return None  # habitación deshabilitada = control manual: Calorplan no apaga nada
        return await self._fin(sala, tramo, evento.kind)

    async def procesar_al_habilitar(self, room_id: str) -> list[Record]:
        """Al habilitar una habitación: si está dentro de un tramo, procesa su inicio como si acabara de empezar.

        Aplica las condiciones normales (sin forzar). Si el dispositivo ya está encendido (p. ej. a mano)
        no se interviene; si las condiciones no se cumplen, queda pendiente de reevaluación.
        """
        sala = self.plan.room(room_id)
        if sala is None or not sala.enabled:
            return []
        registros: list[Record] = []
        for tramo in self.planner.active_slots(sala, self._clock.now()):
            if not tramo.enabled:
                continue
            if self.ordenes.ya_encendido(sala.actuator):
                break  # ya está calentando: no se manda nada más
            registros.append(await self._inicio(sala, tramo, False))
        return registros

    async def catch_up(self, room_id: str | None = None) -> list[Record]:
        """Al arrancar dentro de un tramo, aplica el inicio si `catch_up` lo pide (todas o una habitación)."""
        if self.plan.config.catch_up != ajustes.CATCH_UP_EVALUAR:
            return []
        ahora = self._clock.now()
        registros = []
        for sala in self.plan.rooms:
            if room_id is not None and sala.id != room_id:
                continue
            for tramo in self.planner.active_slots(sala, ahora):
                inicio = self.planner.inicio_ocurrencia(tramo, ahora)
                if inicio is not None and self.ya_gestionado(sala.id, tramo.id, inicio):
                    continue  # ya se gestionó antes del reinicio: se respeta el estado del dispositivo
                # Conservador: con datos ausentes (típico tras arrancar) no se enciende
                registro = await self._inicio(sala, tramo, False, conservador=True)
                if registro is not None:
                    registros.append(registro)
        return registros

    # --- Pausas ----------------------------------------------------------------------------
    def pausa_vigente(self, sala: Room) -> tuple[Pause, bool] | None:
        """Pausa vigente hoy: (pausa, es_global). La de la habitación tiene prioridad."""
        hoy = self._clock.now().date()
        propia = pausa_activa(sala.pauses, hoy)
        if propia is not None:
            return propia, False
        global_ = pausa_activa(self.plan.config.pauses, hoy)
        return (global_, True) if global_ is not None else None

    @staticmethod
    def _motivo_pausa(pausa: Pause, es_global: bool) -> str:
        """Texto del motivo de omisión por pausa."""
        return ajustes.MOTIVO_PAUSA.format(
            motivo=pausa.reason or ajustes.MOTIVO_PAUSA_SIN_NOMBRE,
            ambito=ajustes.PAUSA_AMBITO_CASA if es_global else "habitación",
            desde=pausa.start.strftime(ajustes.FORMATO_FECHA),
            hasta=pausa.end.strftime(ajustes.FORMATO_FECHA) if pausa.end else ajustes.PAUSA_SIN_FIN)

    # --- Reevaluación durante el tramo ------------------------------------------------------

    async def reevaluate(self, room_id: str | None = None, solo_sin_datos: bool = False,
                         solo_con_error: bool = False) -> list[Record]:
        """Reevalúa los tramos activos cuyo inicio se omitió por condiciones.

        Enciende si ahora se cumplen. No hace nada si el dispositivo ya está encendido (a mano),
        y las omisiones repetidas no se registran ni avisan: solo el encendido.
        """
        ahora = self._clock.now()
        registros: list[Record] = []
        politica = ajustes.POLITICA_NO_ENCENDER if solo_sin_datos else None
        for clave in sorted(self._origen(solo_sin_datos, solo_con_error)):
            if room_id is not None and clave[0] != room_id:
                continue
            sala = self.plan.room(clave[0])
            tramo = sala.slot(clave[1]) if sala else None
            if sala is None or tramo is None or tramo.id not in {
                    t.id for t in self.planner.active_slots(sala, ahora)}:
                self._quitar_pendiente(clave)  # el tramo ya terminó o no existe
                continue
            if (not sala.enabled or not tramo.enabled or self.plan.config.away_mode
                    or self.pausa_vigente(sala) is not None):
                continue  # sigue pendiente: se reanudará cuando se levante el bloqueo
            if clave in self._con_error:
                if self._agotado(clave) or not self._state.is_available(sala.actuator.entity_id):
                    continue  # ya se intentó bastante, o sigue sin conexión: se intentará cuando vuelva
                if self._apagado_a_mano(sala, tramo):
                    self._quitar_pendiente(clave)
                    continue
            if self.ordenes.ya_encendido(sala.actuator) and clave not in self._con_error:
                self._quitar_pendiente(clave)  # alguien lo encendió: no se interviene
                continue
            if not self._evaluator.evaluate(sala, tramo, self.plan.config, politica).start:
                continue
            registros.append(await self._inicio(sala, tramo, False, reevaluacion=True,
                                                conservador=solo_sin_datos))
        return registros

    # --- Inicio ------------------------------------------------------------------
    async def _inicio(self, sala: Room, tramo: Slot, forzar: bool, reevaluacion: bool = False,
                      conservador: bool = False) -> Record:
        """Inicio de tramo: comprueba, evalúa y enciende."""
        tipo = ajustes.EVENTO_INICIO
        if not forzar:
            if not sala.enabled:
                return await self._emitir(sala, tramo, tipo, ajustes.ACCION_OMITIR,
                                          ajustes.COD_HABITACION_DESHABILITADA,
                                          ajustes.MOTIVO_HABITACION_DESHABILITADA)
            if not tramo.enabled:
                return await self._emitir(sala, tramo, tipo, ajustes.ACCION_OMITIR,
                                          ajustes.COD_TRAMO_DESHABILITADO,
                                          ajustes.MOTIVO_TRAMO_DESHABILITADO)
            if self.plan.config.away_mode:
                return await self._emitir(sala, tramo, tipo, ajustes.ACCION_OMITIR,
                                          ajustes.COD_AUSENCIA, ajustes.MOTIVO_AUSENCIA)
            pausa = self.pausa_vigente(sala)
            if pausa is not None:
                return await self._emitir(sala, tramo, tipo, ajustes.ACCION_OMITIR,
                                          ajustes.COD_PAUSA, self._motivo_pausa(*pausa))

        politica = ajustes.POLITICA_NO_ENCENDER if conservador else None
        decision = self._evaluator.evaluate(sala, tramo, self.plan.config, politica)
        if forzar and not decision.start:
            decision = Decision(True, ajustes.COD_FORZADO, ajustes.MOTIVO_FORZADO,
                                decision.outdoor, decision.indoor)

        if not decision.start:
            if decision.code in ajustes.CODIGOS_REEVALUABLES:
                self._pendientes.add((sala.id, tramo.id))  # se reevaluará mientras dure el tramo
                if decision.code in ajustes.CODIGOS_SIN_DATOS:
                    self._sin_datos.add((sala.id, tramo.id))
                else:
                    self._sin_datos.discard((sala.id, tramo.id))
            # Tras un reinicio, la falta de datos es normal: se omite sin dar el error
            accion = (ajustes.ACCION_ERROR
                      if decision.code in ajustes.CODIGOS_FALLO and not conservador
                      else ajustes.ACCION_OMITIR)
            return await self._emitir(sala, tramo, tipo, accion, decision.code,
                                      decision.reason, decision)

        if not self.plan.config.shadow_mode:
            # Fuera de su horario, o con la habitación deshabilitada, ningún fin lo apagará: es un encendido manual
            con_fin = sala.enabled and self.planner.inicio_ocurrencia(tramo, self._clock.now()) is not None
            if con_fin:
                self.manual.marcar_propio(sala.id, self._clock.now())  # no es un encendido manual
                self.encendidas.anotar(sala, tramo)  # antes de la orden: puede quedar a medias
            try:
                await self.ordenes.encender(sala.actuator, tramo)
                if con_fin:
                    self.manual.marcar_propio(sala.id, self._clock.now())
                else:
                    if not self._lo_apagara_un_fin(sala):
                        self.encendidas.saldar(sala.id)  # un apagado que quedara pendiente ya no procede
                    self.manual.adoptar(sala.id, self._clock.now())
            except Exception as err:  # noqa: BLE001 - cualquier fallo del actuador
                _LOGGER.exception("Error al encender %s", sala.id)
                clave = (sala.id, tramo.id)
                repetido = reevaluacion and clave in self._con_error  # el 1.er error ya avisó
                self._pendientes.add(clave)  # se reintentará en la siguiente reevaluación
                self._con_error[clave] = self._con_error.get(clave, 0) + 1 if reevaluacion else 1
                return await self._emitir(
                    sala, tramo, tipo, ajustes.ACCION_ERROR, ajustes.COD_NO_DISPONIBLE,
                    ajustes.MOTIVO_ACTUADOR_ERROR.format(error=err), decision, avisar=not repetido)
        self._quitar_pendiente((sala.id, tramo.id))
        motivo = ajustes.MOTIVO_REEVALUACION if reevaluacion else decision.reason
        return await self._emitir(sala, tramo, tipo, ajustes.ACCION_ENCENDER, decision.code,
                                  motivo, decision)

    # --- Fin y reintento ---------------------------------------------------------
    async def _fin(self, sala: Room, tramo: Slot, tipo: str) -> Record | None:
        """Fin o reintento: apaga con verificación. None si no hay nada que hacer."""
        if tipo == ajustes.EVENTO_FIN:
            self._quitar_pendiente((sala.id, tramo.id))  # el tramo terminó: deja de reevaluarse
        if not tramo.enabled and (self.encendidas.deuda(sala.id) or {}).get("slot_id") != tramo.id:
            return None  # deshabilitado y no encendió nada: no se toca lo que haya
        act = sala.actuator
        ahora = self._clock.now()
        if tipo == ajustes.EVENTO_REINTENTO:
            otros = [t for t in self.planner.active_slots(sala, ahora) if t.id != tramo.id]
            if otros:
                return None  # otro tramo está activo: no se apaga
        solo_si_encendido = act.off_only_if_heating or tipo == ajustes.EVENTO_REINTENTO
        estado = self._state.get_state(act.entity_id)
        if (solo_si_encendido and estado is not None
                and estado not in ajustes.ESTADOS_NO_DISPONIBLE
                and estado != act.estado_encendido):
            self.encendidas.saldar(sala.id)
            return None  # ya está apagado: ni acción ni aviso

        if self.plan.config.shadow_mode:
            return await self._emitir(sala, tramo, tipo, ajustes.ACCION_APAGAR,
                                      ajustes.COD_OK, ajustes.MOTIVO_OK)

        verificado, error = await self.ordenes.apagar_verificado(act)
        if not verificado:
            motivo = ajustes.MOTIVO_APAGADO_NO_VERIFICADO.format(intentos=act.verify_attempts)
            if error:
                motivo = f"{motivo} ({error})"
            if self.encendidas.deuda(sala.id) is None:
                self.encendidas.anotar(sala, tramo)  # p. ej. encendida a mano dentro del tramo
            self.encendidas.marcar_fallo(sala.id)  # se reintentará en cada repaso
            return await self._emitir(sala, tramo, tipo, ajustes.ACCION_ERROR,
                                      ajustes.COD_APAGADO_NO_VERIFICADO, motivo)
        self.encendidas.saldar(sala.id)
        await self.ordenes.bloqueo(act, act.child_lock_on_end)
        return await self._emitir(sala, tramo, tipo, ajustes.ACCION_APAGAR,
                                  ajustes.COD_OK, ajustes.MOTIVO_OK)

    # --- Utilidades ---------------------------------------------------------------
    async def _emitir(self, sala: Room, tramo: Slot, tipo: str, accion: str, codigo: str,
                      motivo: str, decision: Decision | None = None, avisar: bool = True) -> Record:
        """Crea el registro, dispara el evento y avisa (salvo en modo sombra)."""
        if tipo == ajustes.EVENTO_INICIO:
            self._registrar_manejo(sala, tramo, accion, codigo)
        sombra = self.plan.config.shadow_mode
        if sombra:
            motivo = ajustes.MOTIVO_SIMULACION.format(accion=accion, motivo=motivo)
            codigo = ajustes.COD_SIMULACION
        registro = Record(
            when=self._clock.now(), room_id=sala.id, room_name=sala.name,
            slot_id=tramo.id, slot_name=tramo.name, kind=tipo, action=accion,
            code=codigo, reason=motivo, setpoint=tramo.setpoint,
            power=self.ordenes.potencia(sala.actuator, tramo),
            outdoor=decision.outdoor if decision else None,
            indoor=decision.indoor if decision else None, simulated=sombra)
        datos = registro.to_dict()
        self._events.record(datos)
        self._events.fire(ajustes.EVENTO_ACCION, datos)
        if not sombra and avisar:
            await self._notifier.notificar(sala, tramo, registro)
        return registro
