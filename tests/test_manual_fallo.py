# Versión: 2026.12.4
"""Límite manual cuando el apagado falla: un solo aviso y reintentos espaciados."""
from __future__ import annotations

import asyncio
from datetime import timedelta

from calorplan_core import settings as aj
from test_manual import con_limite
from test_runner import CLIMA, montar
from fakes import instante


def vencido():
    """Encendido a mano a las 07:30, vencido a las 10:31, con un dispositivo que no obedece."""
    e = montar(datos=con_limite(180), hora="07:30", estados={CLIMA: "heat"})
    e.runner.cambio_estado("dormitorio")
    e.actuador.ignorar_apagado = True
    e.reloj.fijar(instante("2026-11-02", "10:31"))
    return e


def vigilar(e):
    return asyncio.run(e.runner.vigilar_manual())


def test_el_fallo_avisa_una_vez_y_aplaza_el_reintento():
    e = vencido()
    assert [r.action for r in vigilar(e)] == [aj.ACCION_ERROR]
    espera = e.runner.manual.proximo_limite() - e.reloj.now()
    assert timedelta(0) < espera <= timedelta(minutes=aj.MANUAL_REINTENTO_MINUTOS)
    ordenes = len(e.actuador.llamadas)
    assert vigilar(e) == [] and len(e.actuador.llamadas) == ordenes  # antes de tiempo no hace nada
    e.reloj.fijar(e.runner.manual.proximo_limite())
    assert vigilar(e) == [] and len(e.actuador.llamadas) > ordenes  # reintenta sin repetir el aviso
    assert len(e.envio.enviados) == 1


def test_si_el_reintento_funciona_avisa_del_apagado():
    e = vencido()
    vigilar(e)
    e.actuador.ignorar_apagado = False
    e.reloj.fijar(e.runner.manual.proximo_limite())
    assert [r.action for r in vigilar(e)] == [aj.ACCION_APAGAR]
    assert e.estado.estados[CLIMA] == "off" and e.runner.manual.proximo_limite() is None


def test_apagarlo_a_mano_olvida_el_fallo():
    e = vencido()
    vigilar(e)
    for estado in ("off", "heat"):
        e.estado.estados[CLIMA] = estado
        e.runner.cambio_estado("dormitorio")
    assert e.runner.manual.limite("dormitorio") == e.reloj.now() + timedelta(minutes=180)
