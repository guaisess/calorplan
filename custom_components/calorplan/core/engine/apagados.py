# Versión: 2026.12.8
"""Apagados que no vienen del fin de un tramo: límite manual, deshabilitar y apagados debidos."""
from __future__ import annotations

import logging

from .. import settings as ajustes
from ..models import Actuator, Room
from .records import Record

_LOGGER = logging.getLogger(__name__)


class ApagadosMixin:
    """Parte del ejecutor que apaga fuera del horario normal (la usa `Runner`)."""

    # --- Límite de lo encendido a mano -----------------------------------------------------
    def cambio_estado(self, room_id: str) -> None:
        """El dispositivo de una habitación cambió de estado: actualiza el vigilante manual y los fallos."""
        sala = self.plan.room(room_id)
        if sala is not None:
            encendido = self.ordenes.ya_encendido(sala.actuator)
            self.manual.cambio_estado(room_id, encendido, self._clock.now())
            if encendido:
                self._anotar_en_marcha(room_id)

    def adoptar_encendidos(self) -> None:
        """Tras arrancar: lo que esté encendido sin ser obra de un tramo en curso empieza a contar."""
        ahora = self._clock.now()
        for sala in self.plan.rooms:
            if not self.ordenes.ya_encendido(sala.actuator) or self.manual.limite(sala.id) is not None:
                continue
            propio = any(self._manejados.get(self._clave(sala.id, t.id), {}).get("outcome") == ajustes.RESULTADO_ENCENDIDO
                         for t in self.planner.active_slots(sala, ahora))
            if not propio:
                self.manual.adoptar(sala.id, ahora)

    async def vigilar_manual(self, room_id: str | None = None) -> list[Record]:
        """Apaga lo encendido a mano que ha superado su límite (con comprobación y aviso)."""
        ahora = self._clock.now()
        registros: list[Record] = []
        for room_id in ([room_id] if room_id else self.manual.vencidos(ahora)):
            sala = self.plan.room(room_id)
            if sala is None or not sala.enabled or not self.ordenes.ya_encendido(sala.actuator):
                self.manual.olvidar(room_id)  # ya está apagada, o deshabilitada (control manual)
                continue
            if any(t.enabled for t in self.planner.active_slots(sala, ahora)):
                self.manual.olvidar(room_id)  # dentro de un tramo activo el límite manual no aplica
                continue
            if self.plan.config.shadow_mode:
                continue  # en sombra no se actúa (se reintenta al salir de él)
            minutos = self.manual.minutos_encendida(room_id, ahora)
            verificado, _ = await self.ordenes.apagar_verificado(sala.actuator)
            limite = sala.manual_max_minutes
            if verificado:
                self.manual.olvidar(room_id)
                self.encendidas.saldar(room_id)
                registros.append(await self._registrar_manual(
                    sala, ajustes.ACCION_APAGAR, ajustes.COD_OK,
                    ajustes.MOTIVO_MANUAL_APAGADO.format(minutos=minutos, limite=limite),
                    ajustes.MENSAJE_MANUAL_APAGADO.format(room=sala.name, minutos=minutos, limite=limite)))
            elif self.manual.aplazar(room_id, self._clock.now()):  # los reintentos no repiten el aviso
                registros.append(await self._registrar_manual(
                    sala, ajustes.ACCION_ERROR, ajustes.COD_APAGADO_NO_VERIFICADO,
                    ajustes.MOTIVO_MANUAL_ERROR.format(limite=limite),
                    ajustes.MENSAJE_MANUAL_ERROR.format(
                        room=sala.name, limite=limite, reintento=ajustes.MANUAL_REINTENTO_MINUTOS), error=True))
        return registros

    async def _registrar_manual(self, sala: Room, accion: str, codigo: str, motivo: str,
                                mensaje: str, error: bool = False) -> Record:
        """Anota y avisa el apagado por encendido manual (no pertenece a ningún tramo)."""
        return await self._registrar_suelto(
            sala, ajustes.TRAMO_MANUAL_ID, ajustes.TRAMO_MANUAL_NOMBRE, ajustes.EVENTO_MANUAL, accion,
            ajustes.COD_MANUAL_APAGADO if not error else codigo, motivo, mensaje, error)

    async def _registrar_suelto(self, sala: Room, tramo_id: str, tramo_nombre: str, tipo: str, accion: str,
                                codigo: str, motivo: str, mensaje: str, error: bool) -> Record:
        """Anota y avisa un apagado que no viene de un evento del plan."""
        registro = Record(
            when=self._clock.now(), room_id=sala.id, room_name=sala.name,
            slot_id=tramo_id, slot_name=tramo_nombre, kind=tipo, action=accion, code=codigo,
            reason=motivo, setpoint=None, outdoor=None, indoor=None, simulated=False)
        datos = registro.to_dict()
        self._events.record(datos)
        self._events.fire(ajustes.EVENTO_ACCION, datos)
        await self._notifier.notificar_manual(sala, mensaje, error)
        return registro

    async def apagar_por_deshabilitar(self, room_id: str) -> bool:
        """Al deshabilitar una habitación: apaga el dispositivo si está encendido y lo deja en manual.

        No avisa ni anota nada. En modo sombra no actúa. Devuelve True si se envió el apagado.
        """
        sala = self.plan.room(room_id)
        if sala is None or sala.enabled:
            return False
        self.manual.olvidar(room_id)  # en control manual no hay límite
        for clave in [c for c in (self._pendientes | self._sin_datos | self._con_error.keys()) if c[0] == room_id]:
            self._quitar_pendiente(clave)  # ya no se reevalúa nada de esta habitación
        if self.plan.config.shadow_mode or not self.ordenes.ya_encendido(sala.actuator):
            return False
        verificado, error = await self.ordenes.apagar_verificado(sala.actuator)
        if verificado:
            self.encendidas.saldar(room_id)
            _LOGGER.info(ajustes.LOG_DESHABILITAR_APAGADO, room_id)
        else:
            _LOGGER.warning(ajustes.LOG_DESHABILITAR_FALLO, room_id, error)
        return True

    # --- Apagados debidos --------------------------------------------------------------------
    def apagados_debidos(self) -> list[str]:
        """Habitaciones que Calorplan encendió y todavía no constan apagadas."""
        return self.encendidas.salas()

    def _lo_apagara_un_fin(self, sala: Room) -> bool:
        """¿Hay un tramo en curso cuyo fin apagará lo que Calorplan encendió? (uno deshabilitado ajeno, no)"""
        deuda = self.encendidas.deuda(sala.id) or {}
        return sala.enabled and any(t.enabled or t.id == deuda.get("slot_id")
                                    for t in self.planner.active_slots(sala, self._clock.now()))

    async def recuperar_apagado(self, room_id: str) -> Record | None:
        """Apaga lo encendido cuyo fin ya no va a llegar (caída, recarga, cambio de plan o apagado fallido).

        None si no hay nada que hacer (sin deuda, en sombra, con un tramo en curso o ya apagado) o si
        vuelve a fallar un apagado del que ya se avisó.
        """
        deuda = self.encendidas.deuda(room_id)
        if deuda is None or self.plan.config.shadow_mode:
            return None
        act = Actuator.from_dict(deuda["actuator"])
        sala = self.plan.room(room_id)
        if sala is not None and sala.actuator.entity_id == act.entity_id and self._lo_apagara_un_fin(sala):
            return None
        repetido = self.encendidas.fallida(room_id)  # el primer fallo ya avisó
        if repetido and not self._state.is_available(act.entity_id):
            return None  # sigue sin conexión: se intentará cuando vuelva
        # shortcut: si un apagado falló y luego se apagó y encendió a mano entre dos repasos, se apagará
        # una vez más; para evitarlo habría que escuchar los cambios de estado de todos los dispositivos.
        if self._state.is_available(act.entity_id) and not self._state.is_state(act.entity_id, act.estado_encendido):
            self.encendidas.saldar(room_id)
            return None
        verificado, error = await self.ordenes.apagar_verificado(act)
        sala = sala or Room(id=room_id, name=deuda["name"], actuator=act)  # habitación ya borrada
        if verificado:
            self.encendidas.saldar(room_id)
            await self.ordenes.bloqueo(act, act.child_lock_on_end)
            accion, codigo = ajustes.ACCION_APAGAR, ajustes.COD_OK
            motivo, mensaje = ajustes.MOTIVO_RECUPERADO, ajustes.MENSAJE_RECUPERADO
        else:
            self.encendidas.marcar_fallo(room_id)
            if repetido:
                return None  # se volverá a intentar en el siguiente repaso, sin repetir el aviso
            accion, codigo = ajustes.ACCION_ERROR, ajustes.COD_APAGADO_NO_VERIFICADO
            motivo, mensaje = ajustes.MOTIVO_RECUPERADO_ERROR, ajustes.MENSAJE_RECUPERADO_ERROR
            if error:
                motivo = f"{motivo} ({error})"
        return await self._registrar_suelto(
            sala, deuda["slot_id"], deuda["slot_name"], ajustes.EVENTO_FIN, accion, codigo,
            motivo, mensaje.format(room=sala.name), error=not verificado)
