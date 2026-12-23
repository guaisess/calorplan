# Versión: 2026.12.8
"""Memoria de los inicios de tramo: qué se gestionó, qué queda pendiente y qué se guarda en disco."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .. import settings as ajustes
from ..models import Room, Slot


class GestionMixin:
    """Parte del ejecutor que recuerda lo gestionado y sobrevive a un reinicio (la usa `Runner`)."""

    def _iniciar_gestion(self) -> None:
        """Crea la memoria vacía."""
        # Tramos activos cuyo inicio se omitió por condiciones: (id de habitación, id de tramo)
        self._pendientes: set[tuple[str, str]] = set()
        # De ellos, los omitidos por falta de datos de sensores (se reintentan tras un arranque)
        self._sin_datos: set[tuple[str, str]] = set()
        # De ellos, los que fallaron al accionar el dispositivo, con el n.º de fallos (avisan solo la 1.ª vez)
        self._con_error: dict[tuple[str, str], int] = {}
        # Último inicio gestionado de cada tramo («habitación/tramo» → inicio y resultado)
        self._manejados: dict[str, dict[str, str]] = {}

    # --- Estado que sobrevive a un reinicio ----------------------------------------------------
    @staticmethod
    def _clave(sala_id: str, tramo_id: str) -> str:
        """Clave de un tramo en el estado guardado."""
        return f"{sala_id}/{tramo_id}"

    def _quitar_pendiente(self, clave: tuple[str, str]) -> None:
        """Deja de reevaluar un tramo."""
        self._pendientes.discard(clave)
        self._sin_datos.discard(clave)
        self._con_error.pop(clave, None)

    def _agotado(self, clave: tuple[str, str]) -> bool:
        """¿Falló ya el encendido en todos sus reintentos? No se insiste más en ese tramo."""
        return self._con_error.get(clave, 0) > ajustes.REINTENTOS_ENCENDIDO_MAX

    def _anotar_en_marcha(self, room_id: str) -> None:
        """La orden de un encendido fallido llegó tarde: el dispositivo se puso en marcha."""
        for sala_id, tramo_id in self._con_error:
            if sala_id == room_id and (previo := self._manejados.get(self._clave(sala_id, tramo_id))):
                previo["outcome"] = ajustes.RESULTADO_ERROR_EN_MARCHA

    def _apagado_a_mano(self, sala: Room, tramo: Slot) -> bool:
        """¿El encendido falló con el dispositivo ya en marcha y ahora está apagado? Lo apagó alguien."""
        previo = self._manejados.get(self._clave(sala.id, tramo.id), {})
        return (previo.get("outcome") == ajustes.RESULTADO_ERROR_EN_MARCHA
                and not self.ordenes.ya_encendido(sala.actuator))

    def ya_gestionado(self, room_id: str, slot_id: str, inicio: datetime) -> bool:
        """Indica si el inicio de ese tramo (esa ocurrencia) ya se gestionó, p. ej. antes de un reinicio."""
        previo = self._manejados.get(self._clave(room_id, slot_id))
        return previo is not None and datetime.fromisoformat(previo["start"]) >= inicio

    def _registrar_manejo(self, sala: Room, tramo: Slot, accion: str, codigo: str) -> None:
        """Anota el resultado del inicio de la ocurrencia en curso (se guarda para sobrevivir a un reinicio)."""
        inicio = self.planner.inicio_ocurrencia(tramo, self._clock.now())
        if inicio is None:
            return  # p. ej. ejecución manual fuera del horario
        if accion == ajustes.ACCION_ENCENDER:
            resultado = ajustes.RESULTADO_ENCENDIDO
        elif codigo in ajustes.CODIGOS_SIN_DATOS:
            resultado = ajustes.RESULTADO_PENDIENTE_DATOS
        elif codigo in ajustes.CODIGOS_REEVALUABLES:
            resultado = ajustes.RESULTADO_PENDIENTE
        elif accion == ajustes.ACCION_ERROR:
            resultado = (ajustes.RESULTADO_ERROR_EN_MARCHA if self.ordenes.ya_encendido(sala.actuator)
                         else ajustes.RESULTADO_ERROR)
        else:
            resultado = ajustes.RESULTADO_OMITIDO
        self._manejados[self._clave(sala.id, tramo.id)] = {"start": inicio.isoformat(), "outcome": resultado}

    def estado_arranque(self) -> dict[str, dict[str, str]]:
        """Copia del estado que debe persistirse."""
        datos: dict[str, Any] = {k: dict(v) for k, v in self._manejados.items()}
        datos[ajustes.CLAVE_MANUAL] = self.manual.estado()
        datos[ajustes.CLAVE_ENCENDIDAS] = self.encendidas.estado()
        return datos

    def cargar_estado(self, datos: dict[str, Any] | None) -> None:
        """Restaura lo gestionado antes de un reinicio.

        Con `datos=None` (primer arranque con esta función) se considera gestionado todo lo que
        está activo ahora, para no tocar ningún dispositivo.
        """
        ahora = self._clock.now()
        self.manual.cargar((datos or {}).get(ajustes.CLAVE_MANUAL))
        self.encendidas.cargar((datos or {}).get(ajustes.CLAVE_ENCENDIDAS))
        if datos is None:
            self._manejados = {}
            for sala in self.plan.rooms:
                for tramo in self.planner.active_slots(sala, ahora):
                    inicio = self.planner.inicio_ocurrencia(tramo, ahora)
                    self._manejados[self._clave(sala.id, tramo.id)] = {
                        "start": inicio.isoformat(), "outcome": ajustes.RESULTADO_OMITIDO}
            return
        self._manejados = {k: dict(v) for k, v in datos.items()
                           if isinstance(v, dict) and "start" in v and "outcome" in v}
        if ajustes.CLAVE_ENCENDIDAS not in datos and not self.plan.config.shadow_mode:
            self._deducir_encendidas(ahora)  # estado escrito por una versión anterior
        for clave, valor in self._manejados.items():
            sala_id, _, tramo_id = clave.partition("/")
            sala = self.plan.room(sala_id)
            tramo = sala.slot(tramo_id) if sala else None
            inicio = self.planner.inicio_ocurrencia(tramo, ahora) if tramo else None
            if inicio is None or not self.ya_gestionado(sala_id, tramo_id, inicio):
                continue  # es de otro día o ya terminó: si procede, lo decide `catch_up`
            if valor["outcome"] in (ajustes.RESULTADO_PENDIENTE, ajustes.RESULTADO_PENDIENTE_DATOS):
                self._pendientes.add((sala_id, tramo_id))
                if valor["outcome"] == ajustes.RESULTADO_PENDIENTE_DATOS:
                    self._sin_datos.add((sala_id, tramo_id))
            elif valor["outcome"] in (ajustes.RESULTADO_ERROR, ajustes.RESULTADO_ERROR_EN_MARCHA):
                self._pendientes.add((sala_id, tramo_id))
                self._con_error[(sala_id, tramo_id)] = 1

    def _deducir_encendidas(self, ahora: datetime) -> None:
        """Anota como debidos los tramos en curso que constan encendidos."""
        for sala in self.plan.rooms:
            for tramo in self.planner.active_slots(sala, ahora):
                previo = self._manejados.get(self._clave(sala.id, tramo.id), {})
                if previo.get("outcome") == ajustes.RESULTADO_ENCENDIDO:
                    self.encendidas.anotar(sala, tramo)

    # --- Consulta de pendientes -----------------------------------------------------------
    def _origen(self, solo_sin_datos: bool, solo_con_error: bool) -> set[tuple[str, str]]:
        """Tramos pendientes: todos, los que esperan datos o los que fallaron al accionar el dispositivo."""
        if solo_sin_datos:
            return self._sin_datos
        if solo_con_error:
            return {c for c in self._con_error if not self._agotado(c)}
        return self._pendientes

    def salas_pendientes(self, solo_sin_datos: bool = False, solo_con_error: bool = False) -> set[str]:
        """Habitaciones con algún tramo cuyo inicio se omitió por condiciones, falta de datos o un fallo."""
        return {sala_id for sala_id, _ in self._origen(solo_sin_datos, solo_con_error)}
