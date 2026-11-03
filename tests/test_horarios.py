# Versión: 2026.11.2
"""Los horarios de ejemplo y (si existe) la configuración real local generan el día esperado."""
from __future__ import annotations

from calorplan_core.engine import Planner
from fakes import RAIZ, cargar_plan, instante

EJEMPLO = RAIZ / "examples" / "config_ejemplo.json"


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
