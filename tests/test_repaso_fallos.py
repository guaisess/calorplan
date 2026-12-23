# Versión: 2026.12.8
"""Repaso periódico: los apagados y encendidos que fallan se reintentan sin repetir avisos."""
from __future__ import annotations

import asyncio
import json

from calorplan_core import settings as aj
from calorplan_core.engine import PlannedEvent
from calorplan_core.models import Slot
from fakes import instante
from test_apagado_perdido import encendido, recuperar, reiniciar
from test_arranque import CLIMA, evento, montar


def terminar(e):
    e.reloj.fijar(instante("2026-11-02", "07:00"))
    return evento(e, "end", hora="07:00")


# --- Apagados -----------------------------------------------------------------------------------
def test_sin_conexion_al_acabar_se_apaga_al_volver():
    e = encendido()
    e.estado.estados[CLIMA] = "unavailable"
    assert terminar(e).action == aj.ACCION_ERROR
    avisos, ahora = len(e.envio.enviados), e.reloj.now()
    assert recuperar(e) == [] and e.reloj.now() == ahora  # sigue sin conexión: ni espera ni avisa
    e.estado.estados[CLIMA] = "heat"
    assert [r.action for r in recuperar(e)] == [aj.ACCION_APAGAR]
    assert e.estado.estados[CLIMA] == "off" and e.runner.apagados_debidos() == []
    assert len(e.envio.enviados) == avisos + 1  # solo el del apagado conseguido


def test_si_no_obedece_se_reintenta_sin_repetir_el_aviso():
    e = encendido()
    e.act.ignorar_apagado = True
    terminar(e)
    avisos, ordenes = len(e.envio.enviados), len(e.act.llamadas)
    assert recuperar(e) == []
    assert len(e.act.llamadas) > ordenes and len(e.envio.enviados) == avisos
    despues = reiniciar(e, hora="08:00")  # el fallo ya avisado se recuerda tras reiniciar
    despues.act.ignorar_apagado = True
    assert recuperar(despues) == [] and despues.envio.enviados == []


def test_lo_encendido_a_mano_dentro_del_tramo_tambien_se_reintenta():
    e = montar(estados={CLIMA: "heat"})
    e.act.ignorar_apagado = True
    assert terminar(e).action == aj.ACCION_ERROR
    assert e.runner.apagados_debidos() == ["dormitorio"]


def test_un_tramo_deshabilitado_ajeno_no_retrasa_el_apagado():
    for habilitado, estado in ((True, "heat"), (False, "off")):
        e = encendido()
        e.act.ignorar_apagado = True
        terminar(e)
        e.act.ignorar_apagado = False
        e.reloj.fijar(instante("2026-11-02", "08:10"))
        sala = e.plan.room("dormitorio")
        sala.slots = [sala.slots[0], Slot.from_dict({"id": "b", "start": "08:00", "end": "12:00",
                                                     "enabled": habilitado})]
        recuperar(e)
        assert e.estado.estados[CLIMA] == estado


def test_cada_cambio_de_la_deuda_se_guarda():
    e = montar(hora="06:00")
    guardados = []
    e.runner.encendidas.al_cambiar = lambda: guardados.append(list(e.runner.estado_arranque()[aj.CLAVE_ENCENDIDAS]))
    evento(e)
    e.estado.estados[CLIMA] = "off"  # lo apagan a mano antes del fin: no hay registro, pero sí guardado
    assert terminar(e) is None
    assert guardados == [["dormitorio"], []]


# --- Encendidos ---------------------------------------------------------------------------------
def fallido():
    e = montar(hora="06:00")
    e.act.ignorar_modo = True
    assert evento(e).action == aj.ACCION_ERROR
    return e


def reintentar(e):
    return asyncio.run(e.runner.reevaluate("dormitorio", solo_con_error=True))


def test_un_encendido_fallido_se_reintenta():
    e = fallido()
    avisos = len(e.envio.enviados)
    reintentar(e)
    assert len(e.envio.enviados) == avisos  # el fallo no se repite
    e.act.ignorar_modo = False
    assert [r.action for r in reintentar(e)] == [aj.ACCION_ENCENDER]
    assert e.estado.estados[CLIMA] == "heat"


def test_un_encendido_fallido_sobrevive_a_un_reinicio():
    despues = montar(hora="06:20")
    despues.runner.cargar_estado(json.loads(json.dumps(fallido().runner.estado_arranque())))
    assert despues.runner.salas_pendientes(solo_con_error=True) == {"dormitorio"}
    assert [r.action for r in reintentar(despues)] == [aj.ACCION_ENCENDER]


def test_un_encendido_fallido_no_insiste_sin_conexion_ni_tras_el_tramo():
    e = fallido()
    ordenes = len(e.act.llamadas)
    e.estado.estados[CLIMA] = "unavailable"
    assert reintentar(e) == [] and len(e.act.llamadas) == ordenes
    e.estado.estados[CLIMA] = "off"
    e.reloj.fijar(instante("2026-11-02", "07:01"))
    assert reintentar(e) == [] and e.runner.salas_pendientes(solo_con_error=True) == set()


# --- Ejecución manual fuera de horario -------------------------------------------------------------
def test_ejecutar_fuera_de_horario_cuenta_para_el_limite_manual():
    e = montar(hora="22:00")  # sin ningún tramo en curso ni en la media hora siguiente
    e.plan.room("dormitorio").manual_max_minutes = 30
    asyncio.run(e.runner.handle(PlannedEvent(e.reloj.now(), "start", "dormitorio", "madrugada"), forzar=True))
    e.runner.cambio_estado("dormitorio")
    assert e.estado.estados[CLIMA] == "heat"
    e.reloj.fijar(e.runner.manual.proximo_limite())
    asyncio.run(e.runner.vigilar_manual())
    assert e.estado.estados[CLIMA] == "off"


# --- Hallazgos de la revisión de 2026.12.6 -----------------------------------------------------------
def test_un_fallo_de_otro_dia_no_se_reintenta_tras_reiniciar():
    guardado = json.loads(json.dumps(fallido().runner.estado_arranque()))
    hoy = montar(dia="2026-11-03", hora="06:30", catch_up="none")
    hoy.runner.cargar_estado(guardado)
    assert hoy.runner.salas_pendientes() == set()
    assert reintentar(hoy) == [] and hoy.estado.estados[CLIMA] == "off"


def test_un_encendido_que_siempre_falla_se_reintenta_tres_veces():
    e = fallido()
    for _ in range(aj.REINTENTOS_ENCENDIDO_MAX):
        antes = len(e.act.llamadas)
        reintentar(e)
        assert len(e.act.llamadas) > antes
    antes = len(e.act.llamadas)
    assert reintentar(e) == [] and asyncio.run(e.runner.reevaluate()) == []
    assert len(e.act.llamadas) == antes and e.runner.salas_pendientes(solo_con_error=True) == set()
    e.reloj.fijar(instante("2026-11-03", "06:00"))  # al día siguiente vuelve a empezar la cuenta
    evento(e, dia="2026-11-03")
    assert e.runner.salas_pendientes(solo_con_error=True) == {"dormitorio"}


def test_sin_conexion_no_gasta_reintentos():
    e = fallido()
    e.estado.estados[CLIMA] = "unavailable"
    for _ in range(aj.REINTENTOS_ENCENDIDO_MAX + 2):
        assert asyncio.run(e.runner.reevaluate()) == []
    e.estado.estados[CLIMA], e.act.ignorar_modo = "off", False
    assert [r.action for r in reintentar(e)] == [aj.ACCION_ENCENDER]


def test_si_lo_apagas_tras_un_encendido_a_medias_no_se_vuelve_a_encender():
    e = montar(hora="06:00")
    e.act.fallos_temp = 100  # se pone en marcha, pero nunca acepta la temperatura
    assert evento(e).action == aj.ACCION_ERROR and e.estado.estados[CLIMA] == "heat"
    e.estado.estados[CLIMA] = "off"
    despues = montar(hora="06:20")  # también si se reinicia justo después
    despues.runner.cargar_estado(json.loads(json.dumps(e.runner.estado_arranque())))
    for caso in (e, despues):
        assert reintentar(caso) == [] and caso.estado.estados[CLIMA] == "off"
        assert caso.runner.salas_pendientes() == set()


def test_forzar_en_una_habitacion_deshabilitada_queda_en_manual():
    for con_deuda in (False, True):  # también si quedaba un apagado sin confirmar
        e = montar(hora="06:10")
        sala = e.plan.room("dormitorio")
        if con_deuda:
            e.runner.encendidas.anotar(sala, sala.slots[0])
        sala.enabled = False
        asyncio.run(e.runner.handle(PlannedEvent(e.reloj.now(), "start", "dormitorio", "madrugada"), forzar=True))
        assert recuperar(e) == [] and e.estado.estados[CLIMA] == "heat"


# --- Hallazgos de la revisión de 2026.12.7 -----------------------------------------------------------
def test_forzar_otro_tramo_no_olvida_el_apagado_del_que_esta_en_curso():
    e = encendido()  # «madrugada», de 06:00 a 07:00
    e.reloj.fijar(instante("2026-11-02", "06:30"))
    asyncio.run(e.runner.handle(PlannedEvent(e.reloj.now(), "start", "dormitorio", "tarde"), forzar=True))
    assert e.runner.apagados_debidos() == ["dormitorio"]
    despues = reiniciar(e, hora="07:10")  # caído cuando debía apagarse
    recuperar(despues)
    assert despues.estado.estados[CLIMA] == "off"


def test_forzar_fuera_de_horario_descarta_un_apagado_pendiente():
    e = encendido()
    e.act.ignorar_apagado = True
    terminar(e)
    e.act.ignorar_apagado = False
    e.reloj.fijar(instante("2026-11-02", "08:00"))
    asyncio.run(e.runner.handle(PlannedEvent(e.reloj.now(), "start", "dormitorio", "tarde"), forzar=True))
    assert recuperar(e) == [] and e.estado.estados[CLIMA] == "heat"


def test_si_la_orden_llega_tarde_y_lo_apagas_no_se_vuelve_a_encender():
    e = fallido()
    e.act.ignorar_modo = False
    for estado in ("heat", "off"):  # la nube lo enciende tarde y alguien lo apaga
        e.estado.estados[CLIMA] = estado
        e.runner.cambio_estado("dormitorio")
    assert reintentar(e) == [] and e.estado.estados[CLIMA] == "off"
