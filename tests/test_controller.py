# Versión: 2026.12.8
"""Controlador con un Home Assistant simulado: arranque, cambios de plan e inicios que caducan."""
from __future__ import annotations

import asyncio
import copy
import importlib
import json
import sys
import types
from datetime import datetime, timezone

import pytest

import calorplan_core
import calorplan_core.engine.editor
import calorplan_core.engine.history
import calorplan_core.engine.overview
from calorplan_core import settings as aj
from calorplan_core.engine import Notifier, PlannedEvent, Runner
from calorplan_core.models import Plan
from conftest import RAIZ
from fakes import FakeActuator, FakeClock, FakeEvents, FakeNotify, FakeState, ZONA, instante

CLIMA = "climate.calefaccion_dormitorio"  # tramo «madrugada»: 06:00-07:00


class _Modulo(types.ModuleType):
    """Sustituto de un módulo de Home Assistant: cualquier nombre existe y no hace nada."""

    def __getattr__(self, nombre):
        if nombre.startswith("__"):
            raise AttributeError(nombre)
        if nombre[0].isupper():
            return type(nombre, (), {"__init__": lambda s, *a, **k: None})
        return lambda *a, **k: (lambda: None)


def _callback(funcion):
    """Como el de Home Assistant: marca la función para que se ejecute en el hilo principal."""
    funcion._hass_callback = True
    return funcion


@pytest.fixture
def clase_controlador(monkeypatch):
    for nombre in ("", ".core", ".helpers", ".helpers.dispatcher", ".helpers.event", ".helpers.start",
                   ".helpers.storage", ".util", ".util.dt", ".config_entries"):
        monkeypatch.setitem(sys.modules, "homeassistant" + nombre, _Modulo("homeassistant" + nombre))
    sys.modules["homeassistant.core"].callback = _callback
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
    def __init__(self):
        self.guardados = []

    async def async_load(self):
        return None

    async def async_save(self, datos):
        await asyncio.sleep(0)  # cede el control, como el almacén real
        self.guardados.append(datos)

    def guardar_diferido(self, obtener):
        self.guardados.append(json.loads(json.dumps(obtener())))


def _plan(cambio=None):
    datos = json.loads((RAIZ / "examples" / "config_ejemplo.json").read_text(encoding="utf-8"))
    datos["global"].update(shadow_mode=False, startup_delay_seconds=0)
    if cambio:
        cambio(datos)
    return Plan.from_dict(copy.deepcopy(datos))


def _montar(clase, hora, clima="off"):
    c = clase(_Hass())
    c.store, c.history_store, c.runtime_store = _Almacen(), _Almacen(), _Almacen()
    c.clock = FakeClock(instante("2026-11-02", hora))
    c.plan = _plan()
    estado = FakeState({CLIMA: clima, "switch.calefaccion_despacho_enchufe": "off",
                        "sensor.temperatura_exterior": "5", **{s: "5" for s in c.plan.config.outdoor_sensors},
                        **{s: "15" for r in c.plan.rooms for s in r.sensors}})
    actuador = FakeActuator(estado)
    c.notifier = Notifier(c.plan, FakeNotify(), c.clock)
    c.runner = Runner(c.plan, estado, actuador, c.notifier, c.clock, FakeEvents())
    c.runner.encendidas.al_cambiar = c._guardar_runtime
    c._programar = c._programar_reevaluacion = c._programar_manual = lambda: None
    return c, estado, actuador


def _inicio():
    return PlannedEvent(instante("2026-11-02", "06:00"), aj.EVENTO_INICIO, "dormitorio", "madrugada")


def _fin():
    return PlannedEvent(instante("2026-11-02", "07:00"), aj.EVENTO_FIN, "dormitorio", "madrugada")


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


# --- Cambios simultáneos del plan ----------------------------------------------------------------
def test_los_cambios_simultaneos_del_plan_no_se_pisan(clase_controlador):
    async def caso():
        c, _, _ = _montar(clase_controlador, "12:00")
        await asyncio.gather(
            c.async_fijar_pausa("dormitorio", "Vacaciones", "2026-11-02", None),
            c.async_fijar_pausa("toallero", "Vacaciones", "2026-11-02", None),
            c.async_set_away(True),
            c.async_set_room_enabled("despacho", False))
        assert [len(c.plan.room(r).pauses) for r in ("dormitorio", "toallero")] == [1, 1]
        assert c.plan.config.away_mode is True and c.plan.room("despacho").enabled is False
        await asyncio.gather(*list(c._tareas))

    asyncio.run(caso())


# --- Hilos: lo que llama Home Assistant y no es una corrutina debe llevar @callback ------------------
def test_todo_lo_que_llama_home_assistant_corre_en_el_hilo_principal(clase_controlador, monkeypatch):
    async def caso():
        c, _, _ = _montar(clase_controlador, "06:00")
        for nombre in ("_programar", "_programar_reevaluacion", "_programar_manual"):
            delattr(c, nombre)  # los de verdad
        c.plan.config.reevaluate_minutes = 15
        c.plan.room("dormitorio").manual_max_minutes = 30
        acciones = {}

        def rastreador(posicion):
            def registrar(*args, **_):
                acciones[args[posicion].__name__] = args[posicion]
                return lambda: None
            return registrar

        for modulo in ("calorplan.ha.controller", "calorplan.ha.vigilancia"):
            for nombre, posicion in (("async_track_point_in_time", 1), ("async_track_time_change", 1),
                                     ("async_track_time_interval", 1), ("async_track_state_change_event", 2),
                                     ("async_at_started", 1)):
                if hasattr(sys.modules[modulo], nombre):
                    monkeypatch.setattr(sys.modules[modulo], nombre, rastreador(posicion), raising=False)
        plan = c.plan
        c.store.async_load = lambda: asyncio.sleep(0, plan)
        c.history_store.async_load = lambda: asyncio.sleep(0, [])
        await c.async_start()
        c.runner.manual.adoptar("dormitorio", c.clock.now())
        c._programar_manual()
        assert {"_medianoche", "_estado_cambiado", "_repasar_fallos", "_disparar", "_disparar_manual",
                "_reevaluar", "_al_arrancar"} <= acciones.keys()
        for nombre, accion in acciones.items():
            assert asyncio.iscoroutinefunction(accion) or getattr(accion, "_hass_callback", False), nombre
        c.async_stop()

    asyncio.run(caso())


# --- Estado guardado ------------------------------------------------------------------------------
@pytest.mark.parametrize("via", ["fin_ya_apagado", "deshabilitar"])
def test_un_apagado_saldado_queda_guardado(clase_controlador, via):
    async def caso():
        c, estado, _ = _montar(clase_controlador, "06:05")
        c._listo.set()
        await c._ejecutar_sala("dormitorio", [_inicio()], programado=True)
        assert "dormitorio" in c.runtime_store.guardados[0][aj.CLAVE_ENCENDIDAS]  # antes de la orden
        if via == "deshabilitar":
            await c.async_set_room_enabled("dormitorio", False)
            await asyncio.gather(*list(c._tareas))
        else:
            estado.estados[CLIMA] = "off"
            await c._ejecutar_sala("dormitorio", [_fin()], programado=True)
        assert c.runtime_store.guardados[-1][aj.CLAVE_ENCENDIDAS] == {}

    asyncio.run(caso())


# --- Arranque y repaso ------------------------------------------------------------------------------
def test_el_fin_espera_al_arranque_de_su_habitacion(clase_controlador):
    async def caso():
        c, estado, actuador = _montar(clase_controlador, "06:58")
        c.plan.config.catch_up = aj.CATCH_UP_EVALUAR
        actuador.ignorar_modo = True
        reanudar = asyncio.Event()

        async def dormir(segundos):  # el encendido se queda a medias hasta que llega el fin
            await reanudar.wait()

        c.clock.sleep = dormir
        arranque = asyncio.ensure_future(c._aplicar_inicio_perdido("dormitorio"))
        await asyncio.sleep(0.01)
        c.clock.fijar(instante("2026-11-02", "07:00"))
        fin = asyncio.ensure_future(c._ejecutar_sala("dormitorio", [_fin()], programado=True))
        await asyncio.sleep(0.01)
        actuador.ignorar_modo = False
        reanudar.set()
        await asyncio.gather(arranque, fin)
        assert estado.estados[CLIMA] == "off"

    asyncio.run(caso())


def test_un_fin_no_espera_a_que_acabe_el_arranque(clase_controlador):
    async def caso():
        c, estado, _ = _montar(clase_controlador, "07:00", "heat")
        tarea = asyncio.ensure_future(c._ejecutar_sala("dormitorio", [_fin(), _inicio()], programado=True))
        await asyncio.sleep(0.01)
        assert estado.estados[CLIMA] == "off" and not tarea.done()  # el inicio sí espera
        c._listo.set()
        await tarea

    asyncio.run(caso())


def test_el_repaso_apaga_lo_debido_y_respeta_las_habitaciones_ocupadas(clase_controlador):
    async def caso():
        c, estado, _ = _montar(clase_controlador, "07:30", "heat")
        sala = c.plan.room("dormitorio")
        c.runner.encendidas.anotar(sala, sala.slot("madrugada"))
        c._repasar_fallos(None)
        assert not c._tareas  # durante el arranque no actúa
        c._listo.set()
        async with c._cerrojos["dormitorio"]:
            c._repasar_fallos(None)
            assert not c._tareas  # ocupada: ya se está actuando sobre ella
        c._repasar_fallos(None)
        await asyncio.gather(*list(c._tareas))
        assert estado.estados[CLIMA] == "off" and c.runner.apagados_debidos() == []

    asyncio.run(caso())


@pytest.mark.parametrize("hora_utc", [(0, 50), (1, 2)], ids=["antes_del_salto", "justo_tras_el_salto"])
def test_disparar_no_pierde_eventos_en_el_cambio_de_marzo(clase_controlador, hora_utc):
    async def caso():
        ahora = datetime(2027, 3, 28, *hora_utc, 0, 5000, tzinfo=timezone.utc).astimezone(ZONA)
        fin = ahora.strftime("%H:%M")
        c, estado, _ = _montar(clase_controlador, "12:00", "heat")
        c._listo.set()
        c.runner.set_plan(_plan(lambda d: d["rooms"][0].update(
            slots=[{"id": "madrugada", "start": "23:00", "end": fin}])))
        c.clock.fijar(ahora)
        c._ultimo_instante = datetime(2027, 3, 27, 22, tzinfo=timezone.utc).astimezone(ZONA)
        await c._disparar(None)
        await asyncio.gather(*list(c._tareas))
        assert estado.estados[CLIMA] == "off"

    asyncio.run(caso())


def test_el_repaso_no_escribe_en_disco_si_nada_cambia(clase_controlador):
    async def caso():
        c, _, _ = _montar(clase_controlador, "06:30", "heat")  # tramo en curso: aún no hay que apagar
        sala = c.plan.room("dormitorio")
        c.runner.encendidas.anotar(sala, sala.slot("madrugada"))
        c._listo.set()
        antes = len(c.runtime_store.guardados)
        c._repasar_fallos(None)
        await asyncio.gather(*list(c._tareas))
        assert len(c.runtime_store.guardados) == antes

    asyncio.run(caso())


def test_un_cambio_de_estado_solo_se_guarda_si_importa(clase_controlador):
    async def caso():
        c, estado, actuador = _montar(clase_controlador, "06:00")
        c._listo.set()
        actuador.ignorar_modo = True
        await c._ejecutar_sala("dormitorio", [_inicio()], programado=True)  # falla
        evento = types.SimpleNamespace(data={"entity_id": CLIMA})
        antes = len(c.runtime_store.guardados)
        c._estado_cambiado(evento)  # p. ej. cambia la temperatura actual
        assert len(c.runtime_store.guardados) == antes
        estado.estados[CLIMA] = "heat"  # sin límite manual también se escucha
        c._estado_cambiado(evento)
        assert c.runtime_store.guardados[-1]["dormitorio/madrugada"]["outcome"] == aj.RESULTADO_ERROR_EN_MARCHA
        assert len(c.runtime_store.guardados) == antes + 1

    asyncio.run(caso())
