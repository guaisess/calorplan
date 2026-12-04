# Versión: 2026.12.5
"""El fin de un tramo deshabilitado solo apaga lo que ese mismo tramo encendió."""
from __future__ import annotations

import asyncio

from calorplan_core import settings as aj
from fakes import instante
from test_runner import CLIMA, ev, montar


def terminar(e, tipo="end"):
    e.reloj.fijar(instante("2026-11-02", "07:00"))
    return asyncio.run(e.runner.handle(ev(tipo)))


def test_no_apaga_lo_encendido_a_mano():
    for tipo in ("end", "retry_off"):
        e = montar(hora="06:30", estados={CLIMA: "heat"})
        e.plan.room("dormitorio").slot("madrugada").enabled = False
        assert terminar(e, aj.EVENTO_FIN if tipo == "end" else aj.EVENTO_REINTENTO) is None
        assert e.estado.estados[CLIMA] == "heat" and e.actuador.llamadas == []


def test_deshabilitado_a_mitad_apaga_lo_que_encendio():
    e = montar(hora="06:00")
    asyncio.run(e.runner.handle(ev("start")))
    e.plan.room("dormitorio").slot("madrugada").enabled = False
    assert terminar(e).action == aj.ACCION_APAGAR and e.estado.estados[CLIMA] == "off"
