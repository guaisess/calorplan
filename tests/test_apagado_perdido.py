# Versión: 2026.12.2
"""Apagados debidos: lo que encendió Calorplan no se queda encendido si se pierde su fin."""
from __future__ import annotations

import asyncio
import json

import pytest

from calorplan_core import settings as aj
from calorplan_core.models import Plan
from test_arranque import CLIMA, catch_up, evento, montar


def encendido():
    """Habitación encendida por Calorplan dentro del tramo 06:00-07:00."""
    e = montar()
    catch_up(e)
    assert e.estado.estados[CLIMA] == "heat"
    return e


def reiniciar(antes, hora="07:30", estado_clima="heat"):
    """Motor nuevo con el estado guardado por el anterior (reinicio o recarga)."""
    despues = montar(hora=hora, estados={CLIMA: estado_clima})
    despues.runner.cargar_estado(json.loads(json.dumps(antes.runner.estado_arranque())))
    return despues


def recuperar(e):
    """Lo que hace el controlador: repasa cada habitación con un apagado debido."""
    return [r for sala in e.runner.apagados_debidos() if (r := asyncio.run(e.runner.recuperar_apagado(sala)))]


def cambiar_plan(e, cambio):
    datos = e.plan.to_dict()
    cambio(datos)
    e.runner.set_plan(Plan.from_dict(datos))


def test_fin_perdido_durante_una_caida_se_apaga_al_arrancar():
    e = reiniciar(encendido())
    assert [(r.action, r.code) for r in recuperar(e)] == [(aj.ACCION_APAGAR, aj.COD_OK)]
    assert e.estado.estados[CLIMA] == "off"
    assert e.runner.apagados_debidos() == []


def test_dentro_del_tramo_no_se_apaga():
    e = reiniciar(encendido(), hora="06:45")
    assert recuperar(e) == [] and e.estado.estados[CLIMA] == "heat"
    assert e.runner.apagados_debidos() == ["dormitorio"]  # se sigue debiendo el apagado


def test_el_fin_normal_salda_el_apagado():
    e = encendido()
    e.reloj.fijar(e.reloj.now().replace(hour=7, minute=0))
    evento(e, tipo="end", hora="07:00")
    assert e.runner.apagados_debidos() == []


def test_apagado_no_confirmado_se_sigue_debiendo():
    e = reiniciar(encendido())
    e.act.ignorar_apagado = True
    assert [r.action for r in recuperar(e)] == [aj.ACCION_ERROR]
    assert e.runner.apagados_debidos() == ["dormitorio"]


def test_dispositivo_no_disponible_se_sigue_debiendo():
    e = reiniciar(encendido(), estado_clima="unavailable")
    assert [r.action for r in recuperar(e)] == [aj.ACCION_ERROR]
    assert e.runner.apagados_debidos() == ["dormitorio"]


def test_si_ya_esta_apagado_se_olvida_sin_ordenes():
    e = reiniciar(encendido(), estado_clima="off")
    assert recuperar(e) == [] and e.act.llamadas == [] and e.runner.apagados_debidos() == []


def test_en_modo_sombra_no_actua():
    e = reiniciar(encendido())
    e.plan.config.shadow_mode = True
    assert recuperar(e) == [] and e.estado.estados[CLIMA] == "heat"


@pytest.mark.parametrize("cambio", [
    lambda d: d["rooms"][0].update(slots=[]),                  # tramo borrado
    lambda d: d["rooms"][0]["slots"][0].update(end="06:15"),   # tramo acortado
    lambda d: d["rooms"].pop(0),                               # habitación borrada
    lambda d: d["rooms"][0].update(enabled=False),             # deshabilitada al editarla
], ids=["tramo_borrado", "tramo_acortado", "habitacion_borrada", "habitacion_deshabilitada"])
def test_cambiar_el_plan_con_un_tramo_en_curso_apaga(cambio):
    e = encendido()
    cambiar_plan(e, cambio)
    assert [r.action for r in recuperar(e)] == [aj.ACCION_APAGAR]
    assert e.estado.estados[CLIMA] == "off"


def test_habitacion_borrada_se_apaga_aunque_haya_recarga():
    antes = encendido()
    cambiar_plan(antes, lambda d: d["rooms"].pop(0))
    despues = montar(hora="06:35", estados={CLIMA: "heat"})
    cambiar_plan(despues, lambda d: d["rooms"].pop(0))
    despues.runner.cargar_estado(antes.runner.estado_arranque())
    recuperar(despues)
    assert despues.estado.estados[CLIMA] == "off"


def test_estado_de_la_version_anterior_protege_el_tramo_en_curso():
    guardado = encendido().runner.estado_arranque()
    del guardado[aj.CLAVE_ENCENDIDAS]  # fichero escrito por 2026.12.1
    en_tramo = montar(hora="06:45", estados={CLIMA: "heat"})
    en_tramo.runner.cargar_estado(guardado)
    assert en_tramo.runner.apagados_debidos() == ["dormitorio"]
