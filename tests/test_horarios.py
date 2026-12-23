# Versión: 2026.12.6
"""Los horarios de ejemplo y (si existe) la configuración real local generan el día esperado."""
from __future__ import annotations

import json

import pytest

from calorplan_core.engine import Planner
from fakes import RAIZ, cargar_plan, instante

EJEMPLO = RAIZ / "examples" / "config_ejemplo.json"
LOCAL = RAIZ / "local" / "config_real.json"
ESPERADO = RAIZ / "local" / "horario_esperado.json"


def horario(plan, dia):
    """(habitación, tramo, inicio, fin) de todos los tramos de un día."""
    planner = Planner(plan)
    eventos = planner.events_between(instante(dia, "00:00"), instante(dia, "23:59"))
    res = {}
    for e in eventos:
        if e.kind in ("start", "end"):
            res.setdefault((e.room_id, e.slot_id), {})[e.kind] = e.when.strftime("%H:%M")
    return {k: (v["start"], v["end"]) for k, v in res.items()}


def test_horario_de_ejemplo_lunes_y_domingo():
    plan = cargar_plan(EJEMPLO)
    lunes = horario(plan, "2026-11-02")
    assert lunes[("dormitorio", "madrugada")] == ("06:00", "07:00")
    assert ("despacho", "fin_semana") not in lunes  # solo sábado y domingo
    assert lunes[("toallero", "manana")] == ("05:50", "07:35")
    assert ("despacho", "fin_semana") in horario(plan, "2026-11-08")


@pytest.mark.skipif(not (LOCAL.exists() and ESPERADO.exists()), reason="No hay configuración real en local/")
def test_configuracion_real_local():
    """Valida la configuración real con los horarios esperados de `local/` (nada de ello se publica)."""
    plan = cargar_plan(LOCAL)
    esperado = json.loads(ESPERADO.read_text(encoding="utf-8"))
    for tipo in ("climate", "switch"):
        assert len([r for r in plan.rooms if r.actuator.type == tipo]) == esperado[tipo]
    for dia, tramos in esperado["dias"].items():
        real = horario(plan, dia)
        for clave, horas in tramos.items():  # None = ese día no hay; true = lo hay, a cualquier hora
            visto = real.get(tuple(clave.split("/")))
            assert visto is None if horas is None else visto if horas is True else visto == tuple(horas), (dia, clave)
