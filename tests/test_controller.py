# Versión: 2026.12.5
"""Controlador con un Home Assistant simulado: arranque, cambios de plan e inicios que caducan."""
from __future__ import annotations

import asyncio
import copy
import importlib
import json
import sys
import types

import pytest

import calorplan_core
import calorplan_core.engine.editor
import calorplan_core.engine.history
import calorplan_core.engine.overview
from calorplan_core import settings as aj
from calorplan_core.engine import Notifier, PlannedEvent, Runner
from calorplan_core.models import Plan
from conftest import RAIZ
from fakes import FakeActuator, FakeClock, FakeEvents, FakeNotify, FakeState, instante

CLIMA = "climate.calefaccion_dormitorio"  # tramo «madrugada»: 06:00-07:00


class _Modulo(types.ModuleType):
    """Sustituto de un módulo de Home Assistant: cualquier nombre existe y no hace nada."""

    def __getattr__(self, nombre):
        if nombre.startswith("__"):
            raise AttributeError(nombre)
        if nombre[0].isupper():
            return type(nombre, (), {"__init__": lambda s, *a, **k: None})
        return lambda *a, **k: (lambda: None)


@pytest.fixture
def clase_controlador(monkeypatch):
    for nombre in ("", ".core", ".helpers", ".helpers.dispatcher", ".helpers.event", ".helpers.start",
                   ".helpers.storage", ".util", ".util.dt", ".config_entries"):
        monkeypatch.setitem(sys.modules, "homeassistant" + nombre, _Modulo("homeassistant" + nombre))
    sys.modules["homeassistant.core"].callback = lambda f: f
    sys.modules["homeassistant.util"].dt = sys.modules["homeassistant.util.dt"]
    paquete = types.ModuleType("calorplan")
    paquete.__path__ = [str(RAIZ / "custom_components" / "calorplan")]
    monkeypatch.setitem(sys.modules, "calorplan", paquete)
    for nombre, modulo in list(sys.modules.items()):  # un solo núcleo: el que ya usan los tests
        if nombre.split(".")[0] == "calorplan_core":
            monkeypatch.setitem(sys.modules, nombre.replace("calorplan_core", "calorplan.core", 1), modulo)
    antes = set(sys.modules)
    yield importlib.import_module("calorplan.ha.controller").Controller
    for nombre in set(sys.modules) - antes:
        del sys.modules[nombre]


class _Hass:
    def async_create_background_task(self, corutina, name):
        return asyncio.ensure_future(corutina)


class _Almacen:
    async def async_save(self, datos):
        pass

    def guardar_diferido(self, obtener):
        pass


def _plan(cambio=None):
    datos = json.loads((RAIZ / "examples" / "config_ejemplo.json").read_text(encoding="utf-8"))
    datos["global"].update(shadow_mode=False, startup_delay_seconds=0)
    if cambio:
        cambio(datos)
    return Plan.from_dict(copy.deepcopy(datos))


def _montar(clase, hora, clima="off"):
    c = clase(_Hass())
    c.store = c.history_store = c.runtime_store = _Almacen()
    c.clock = FakeClock(instante("2026-11-02", hora))
    c.plan = _plan()
    estado = FakeState({CLIMA: clima, "switch.calefaccion_despacho_enchufe": "off",
                        "sensor.temperatura_exterior": "5", **{s: "5" for s in c.plan.config.outdoor_sensors},
                        **{s: "15" for r in c.plan.rooms for s in r.sensors}})
    actuador = FakeActuator(estado)
    c.notifier = Notifier(c.plan, FakeNotify(), c.clock)
    c.runner = Runner(c.plan, estado, actuador, c.notifier, c.clock, FakeEvents())
    c._programar = c._programar_reevaluacion = c._programar_manual = lambda: None
    return c, estado, actuador


def _inicio():
    return PlannedEvent(instante("2026-11-02", "06:00"), aj.EVENTO_INICIO, "dormitorio", "madrugada")


@pytest.mark.parametrize("hora, esperado", [("06:05", "heat"), ("07:05", "off")],
                         ids=["en_el_tramo", "tramo_ya_terminado"])
def test_un_inicio_programado_solo_se_aplica_si_el_tramo_sigue_en_curso(clase_controlador, hora, esperado):
    async def caso():
        c, estado, _ = _montar(clase_controlador, hora)
        c._listo.set()
        await c._ejecutar_sala("dormitorio", [_inicio()], programado=True)
        assert estado.estados[CLIMA] == esperado

    asyncio.run(caso())


def test_ejecutar_un_tramo_a_mano_sigue_valiendo_fuera_de_su_horario(clase_controlador):
    async def caso():
        c, estado, _ = _montar(clase_controlador, "09:00")
        c._listo.set()
        await c.async_run_slot("dormitorio", "madrugada", False)
        assert estado.estados[CLIMA] == "heat"

    asyncio.run(caso())


@pytest.mark.parametrize("via", ["arranque", "cambio_de_plan"])
def test_el_controlador_recupera_los_apagados_debidos(clase_controlador, via):
    async def caso():
        c, estado, _ = _montar(clase_controlador, "06:30" if via == "cambio_de_plan" else "07:30", "heat")
        sala = c.plan.room("dormitorio")
        c.runner.encendidas.anotar(sala, sala.slot("madrugada"))
        if via == "arranque":
            await c._arranque()
        else:
            await c.async_replace_plan(_plan(lambda d: d["rooms"][0].update(slots=[])))
        await asyncio.gather(*list(c._tareas))
        assert estado.estados[CLIMA] == "off" and c.runner.apagados_debidos() == []

    asyncio.run(caso())
