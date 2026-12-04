# Versión: 2026.12.4
"""Plantillas de aviso: lo que se acepta al guardar tiene que poder enviarse."""
from __future__ import annotations

import copy

import pytest

from calorplan_core import settings as aj
from calorplan_core.models import ConfigError, Plan, sanear_plantillas
from test_runner import DATOS

ROTAS = ["{indoor:.1f}", "{setpoint:d}", "{indoor.real}", "{indoor[0]}", "{room!x}", "{indoor:{room}}"]


def con_plantillas(texto):
    datos = copy.deepcopy(DATOS)
    datos["global"]["templates"] = {aj.ACCION_ENCENDER: texto, aj.ACCION_APAGAR: "{room}"}
    datos["global"]["channels"][0]["templates"] = {aj.ACCION_ERROR: texto}
    return datos


@pytest.mark.parametrize("texto", ROTAS)
def test_una_plantilla_que_fallaria_al_enviar_se_rechaza(texto):
    with pytest.raises(ConfigError):
        Plan.from_dict(con_plantillas(texto))


@pytest.mark.parametrize("texto", ["{room:>10}", "{indoor!s} {{literal}}"])
def test_los_formatos_de_texto_siguen_valiendo(texto):
    Plan.from_dict(con_plantillas(texto))


@pytest.mark.parametrize("texto", ROTAS)
def test_un_plan_ya_guardado_se_carga_sin_la_plantilla_rota(texto):
    datos = con_plantillas(texto)
    limpio, quitadas = sanear_plantillas(datos)
    plan = Plan.from_dict(limpio)
    assert len(quitadas) == 2 and plan.config.templates == {aj.ACCION_APAGAR: "{room}"}
    assert datos == con_plantillas(texto)  # no modifica lo recibido


def test_sanear_no_oculta_otros_errores():
    for datos in (None, {}, {"global": {"channels": 5}, "rooms": []}):
        assert sanear_plantillas(datos) == (datos, [])
