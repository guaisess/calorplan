# Versión: 2026.12.7
"""Cambios de hora: ningún inicio ni fin se pierde la noche de marzo ni la de octubre."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

from calorplan_core import settings as aj
from calorplan_core.engine.manual import ManualGuard
from calorplan_core.engine.planner import Planner
from calorplan_core.models import Plan
from fakes import ZONA, instante
from test_arranque import DATOS

MARZO, OCTUBRE = "2027-03-28", "2027-10-31"  # noches con cambio de hora en Europa


def planificador(*tramos):
    datos = copy.deepcopy(DATOS)
    base = datos["rooms"][0]
    datos["rooms"] = []
    for i, (inicio, fin) in enumerate(tramos):
        sala = copy.deepcopy(base)
        sala.update(id=f"sala{i}", slots=[{"id": "t", "start": inicio, "end": fin, "retry_off_minutes": 0}])
        datos["rooms"].append(sala)
    return Planner(Plan.from_dict(datos))


def noche(plan, dia):
    """Eventos del plan tal y como los dispara el controlador: (tipo, sala, hora local)."""
    ahora = instante(dia, "00:00") - timedelta(hours=2)
    limite = instante(dia, "12:00")
    vistos = []
    while (siguiente := plan.next_event(ahora)) and siguiente.when < limite:
        disparo = siguiente.when.astimezone(timezone.utc) + timedelta(milliseconds=5)
        despues = disparo.astimezone(ZONA)
        eventos = plan.events_between(ahora, despues)
        assert eventos, f"disparo sin eventos a las {despues}"
        for e in eventos:
            retraso = disparo - e.when.astimezone(timezone.utc)
            assert retraso.total_seconds() < aj.TOLERANCIA_RETRASO_SEGUNDOS
            vistos.append((e.kind, e.room_id, e.when.strftime("%H:%M")))
        ahora = despues
    return vistos


@pytest.mark.parametrize("tramo, esperado", [
    (("23:00", "02:30"), [("start", "23:00"), ("end", "03:30")]),  # el fin no existe: se adelanta
    (("02:15", "06:00"), [("start", "03:15"), ("end", "06:00")]),  # el inicio no existe
    (("23:00", "06:00"), [("start", "23:00"), ("end", "06:00")]),
    (("02:15", "03:10"), []),  # esa noche no dura nada: ni enciende ni apaga
])
def test_marzo_no_pierde_eventos(tramo, esperado):
    assert [(k, h) for k, _, h in noche(planificador(tramo), MARZO)] == esperado


def test_marzo_ordena_por_instante_real():
    vistos = noche(planificador(("23:00", "03:10"), ("02:15", "06:00")), MARZO)
    assert vistos == [("start", "sala0", "23:00"), ("end", "sala0", "03:10"),
                      ("start", "sala1", "03:15"), ("end", "sala1", "06:00")]


@pytest.mark.parametrize("tramo", [("23:00", "02:30"), ("02:15", "02:45"), ("01:00", "05:00"), ("02:30", "03:30")])
def test_octubre_un_solo_inicio_y_un_solo_fin(tramo):
    assert [(k, h) for k, _, h in noche(planificador(tramo), OCTUBRE)] == [("start", tramo[0]), ("end", tramo[1])]


def test_la_duracion_es_tiempo_real():
    datos = copy.deepcopy(DATOS)
    datos["rooms"] = datos["rooms"][:1]
    datos["rooms"][0]["slots"] = [{"id": "t", "start": "01:30", "duration_minutes": 90}]
    plan = Planner(Plan.from_dict(datos))
    for dia, fin in ((MARZO, "04:00"), (OCTUBRE, "02:00")):
        inicio, final = [e.when for e in plan.events_between(instante(dia, "00:00"), instante(dia, "12:00"))
                         if e.kind != aj.EVENTO_REINTENTO]
        assert final.astimezone(timezone.utc) - inicio.astimezone(timezone.utc) == timedelta(minutes=90)
        assert final.strftime("%H:%M") == fin


def test_tramo_activo_en_la_hora_repetida():
    plan = planificador(("01:00", "02:30"))
    sala = plan.plan.rooms[0]
    primera = datetime(2027, 10, 31, 0, 15, tzinfo=timezone.utc).astimezone(ZONA)  # 02:15 de verano
    segunda = datetime(2027, 10, 31, 1, 15, tzinfo=timezone.utc).astimezone(ZONA)  # 02:15 de invierno
    assert plan.active_slots(sala, primera) and not plan.active_slots(sala, segunda)


@pytest.mark.parametrize("dia", [MARZO, OCTUBRE])
def test_el_limite_manual_cuenta_tiempo_real(dia):
    datos = copy.deepcopy(DATOS)
    datos["rooms"][0]["manual_max_minutes"] = 90
    guardia, sala = ManualGuard(Plan.from_dict(datos)), datos["rooms"][0]["id"]
    inicio = instante(dia, "01:30")
    guardia.adoptar(sala, inicio)
    limite = guardia.limite(sala)
    assert limite.astimezone(timezone.utc) - inicio.astimezone(timezone.utc) == timedelta(minutes=90)
    assert guardia.minutos_encendida(sala, limite) == 90
