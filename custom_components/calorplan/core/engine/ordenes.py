# Versión: 2026.12.6
"""Órdenes a los dispositivos: encender, apagar y bloquear comprobando siempre el resultado."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from .. import settings as ajustes
from ..models import Actuator, Slot
from .ports import ActuatorPort, ClockPort, StatePort

_LOGGER = logging.getLogger(__name__)


class Ordenes:
    """Envía órdenes a los actuadores sin repetir las ya aplicadas y con reintentos (sin estado propio)."""

    def __init__(self, state: StatePort, actuator: ActuatorPort, clock: ClockPort) -> None:
        self._state = state
        self._actuator = actuator
        self._clock = clock

    def ya_encendido(self, act: Actuator) -> bool:
        """Indica si el dispositivo ya está calentando (p. ej. encendido a mano)."""
        return self._state.get_state(act.entity_id) == act.estado_encendido

    # --- Encendido ------------------------------------------------------------------
    async def _asegurar(self, paso: str, aplicado: Callable[[], bool | None],
                        enviar: Callable[[], Awaitable[None]],
                        tolerado: Callable[[bool], bool] | None = None) -> None:
        """Deja aplicado un paso (modo, temperatura, encendido...) sin enviar órdenes innecesarias.

        Cada orden hace pitar al termostato, así que antes de enviar —y antes de cada reintento—
        se comprueba el estado: si ya está aplicado no se manda nada. Tras enviar se comprueba al
        momento y, si no consta, se espera y se vuelve a comprobar antes de reenviar (a veces el
        servicio devuelve un error pero la orden sí se aplica). `aplicado()` devuelve None si no
        se puede verificar: entonces se envía una sola vez.

        `tolerado(exigir_cambio)` acepta, solo después de enviar, un valor parecido al pedido (el
        dispositivo redondea). Con `exigir_cambio` debe además haber cambiado respecto al anterior.
        """
        ultimo_error: Exception | None = None
        for _ in range(ajustes.ORDEN_REINTENTOS):
            if aplicado() is True:
                return
            try:
                await enviar()
            except Exception as err:  # noqa: BLE001 - se comprueba el estado antes de reintentar
                _LOGGER.warning("Orden «%s» con error: %s", paso, err)
                ultimo_error, fallo = err, True
            else:
                fallo = False
                if aplicado() is not False or (tolerado is not None and tolerado(True)):
                    return  # aplicado, o no verificable: se da por buena
            await self._clock.sleep(ajustes.ORDEN_ESPERA_SEGUNDOS)
            if aplicado() is True or (tolerado is not None and tolerado(fallo)):
                return
        motivo = ajustes.MOTIVO_ORDEN_NO_CONFIRMADA.format(paso=paso, intentos=ajustes.ORDEN_REINTENTOS)
        raise RuntimeError(f"{motivo} ({ultimo_error})" if ultimo_error else motivo)

    def _objetivo(self, entity_id: str) -> float | None:
        """Temperatura objetivo que informa el termostato, o None si no se puede leer."""
        try:
            return float(self._state.get_attribute(entity_id, ajustes.ATRIBUTO_TEMPERATURA))
        except (TypeError, ValueError):
            return None

    async def _fijar_objetivo(self, entity_id: str, valor: float) -> None:
        """Deja la temperatura objetivo pedida; el redondeo solo se admite después de enviarla."""
        previo = self._objetivo(entity_id)

        def aplicado() -> bool | None:
            actual = self._objetivo(entity_id)
            return None if actual is None else abs(actual - valor) <= ajustes.TOLERANCIA_OBJETIVO_EXACTA

        def tolerado(exigir_cambio: bool) -> bool:
            actual = self._objetivo(entity_id)
            return (actual is not None and abs(actual - valor) <= ajustes.TOLERANCIA_OBJETIVO
                    and not (exigir_cambio and actual == previo))

        await self._asegurar(f"temperatura objetivo {valor}", aplicado,
                             lambda: self._actuator.climate_set_temperature(entity_id, valor), tolerado)

    async def encender(self, act: Actuator, tramo: Slot) -> None:
        """Enciende el actuador (modo y temperatura por separado, comprobando) y aplica el bloqueo."""
        entidad = act.entity_id
        if act.type == ajustes.TIPO_CLIMATE:
            await self._asegurar(
                f"modo {act.hvac_mode_on}", lambda: self._state.is_state(entidad, act.hvac_mode_on),
                lambda: self._actuator.climate_set_mode(entidad, act.hvac_mode_on))
            if tramo.setpoint is not None:
                await self._fijar_objetivo(entidad, tramo.setpoint)
            await self.bloqueo(act, act.child_lock_on_start)
        elif act.type == ajustes.TIPO_FAN:
            potencia = self.potencia(act, tramo)
            await self._asegurar(
                f"encendido al {potencia} %",
                lambda: self._fan_aplicado(act, potencia),
                lambda: self._actuator.fan_turn_on(entidad, potencia))
        else:
            await self._asegurar(
                "encendido", lambda: self._state.is_state(entidad, act.estado_encendido),
                lambda: self._actuator.switch_set(entidad, True))

    @staticmethod
    def potencia(act: Actuator, tramo: Slot) -> int | None:
        """Potencia (%) del tramo para un fan; None si el actuador no tiene potencia."""
        if act.type != ajustes.TIPO_FAN:
            return None
        # Un encendido al 0 % apagaría algunos dispositivos: se usa la potencia mínima
        return ajustes.POTENCIA_DEFECTO if tramo.power is None else max(tramo.power, ajustes.POTENCIA_MIN_ENCENDIDO)

    def _fan_aplicado(self, act: Actuator, potencia: int) -> bool | None:
        """¿El fan está encendido a la potencia deseada? None si no se puede saber.

        Los fans con pocos niveles (p. ej. 33/66/100 %) redondean, de ahí la tolerancia. Si el
        dispositivo no informa de su porcentaje solo se comprueba que esté encendido.
        """
        if not self._state.is_state(act.entity_id, act.estado_encendido):
            return False
        actual = self._state.get_attribute(act.entity_id, ajustes.ATRIBUTO_PORCENTAJE)
        try:
            return abs(float(actual) - potencia) <= ajustes.TOLERANCIA_POTENCIA
        except (TypeError, ValueError):
            return True  # sin porcentaje legible: basta con que esté encendido

    # --- Apagado --------------------------------------------------------------------
    async def apagar_verificado(self, act: Actuator) -> tuple[bool, str | None]:
        """Apaga y comprueba el estado, con reintentos. Devuelve (ok, último error)."""
        ultimo_error: str | None = None
        for intento in range(act.verify_attempts):
            if not await self._esperar_disponible(act.entity_id):
                continue
            # Los reintentos (y el caso normal) comprueban antes: si ya consta apagado no se manda otra
            # orden (cada una hace pitar). «Apagar igualmente» envía siempre la primera.
            if ((intento > 0 or act.off_only_if_heating)
                    and self._state.is_state(act.entity_id, act.estado_apagado)):
                return True, None
            try:
                if act.type == ajustes.TIPO_CLIMATE:
                    await self._actuator.climate_off(act.entity_id)
                elif act.type == ajustes.TIPO_FAN:
                    await self._actuator.fan_turn_off(act.entity_id)
                else:
                    await self._actuator.switch_set(act.entity_id, False)
            except Exception as err:  # noqa: BLE001 - cuenta como intento fallido
                _LOGGER.exception("Error al apagar %s", act.entity_id)
                ultimo_error = str(err)
                continue
            await self._clock.sleep(ajustes.VERIFICAR_ESPERA_SEGUNDOS)
            if self._state.is_state(act.entity_id, act.estado_apagado):
                return True, None
        return False, ultimo_error

    async def _esperar_disponible(self, entity_id: str) -> bool:
        """Espera (hasta el tiempo máximo) a que la entidad esté disponible."""
        esperado = 0
        while not self._state.is_available(entity_id):
            if esperado >= ajustes.DISPONIBILIDAD_TIMEOUT_SEGUNDOS:
                return False
            await self._clock.sleep(ajustes.DISPONIBILIDAD_SONDEO_SEGUNDOS)
            esperado += ajustes.DISPONIBILIDAD_SONDEO_SEGUNDOS
        return True

    # --- Bloqueo infantil -------------------------------------------------------------
    async def bloqueo(self, act: Actuator, accion: str) -> None:
        """Aplica el bloqueo infantil (solo si hace falta); un fallo se registra pero no es crítico."""
        if not act.tiene_bloqueo or accion == ajustes.BLOQUEO_NADA:
            return
        bloquear = accion == ajustes.BLOQUEO_BLOQUEAR
        deseado = ajustes.ESTADO_SWITCH_ENCENDIDO if bloquear else ajustes.ESTADO_SWITCH_APAGADO
        try:
            await self._asegurar(
                "bloqueo infantil", lambda: self._state.is_state(act.child_lock_switch, deseado),
                lambda: self._actuator.switch_set(act.child_lock_switch, bloquear))
        except Exception:  # noqa: BLE001 - el bloqueo no debe romper el encendido
            _LOGGER.exception("No se pudo aplicar el bloqueo infantil de %s", act.entity_id)
