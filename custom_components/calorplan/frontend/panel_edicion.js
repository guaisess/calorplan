// Versión: 2026.12.6
// Edición del panel de Calorplan: ajustes globales, habitaciones, tramos, pausas e historial.

import { clonar, habitacionVacia } from "./casa.js?v=2026.12.6";
import { CONFIG, TEXTOS } from "./config.js?v=2026.12.6";
import { esc } from "./logic.js?v=2026.12.6";
import { pausaVacia } from "./pausas.js?v=2026.12.6";
import { CASA } from "./textos_casa.js?v=2026.12.6";
import { PAUSAS } from "./textos_pausas.js?v=2026.12.6";
import { duplicarTramo, tramoVacio } from "./tramos.js?v=2026.12.6";

/** Añade a la clase base del panel las operaciones que modifican el plan. */
export const ConEdicion = (Base) => class extends Base {
  // --- Ajustes globales ------------------------------------------------------------------------------------
  _quitarCanal(i) {
    this._sincronizarGlobal();
    const g = this._global.draft;
    const [quitado] = g.channels.splice(i, 1);
    g.default_notify.channels = g.default_notify.channels.filter((c) => c !== quitado.id);
    this._pintar();
    this._programar(() => this._validarGlobal());
  }

  async _probarCanal(canal) {
    const zona = this._raiz.querySelector("#resultado-prueba");
    try {
      await this._hass.callService("calorplan", "test_notification", { channel: canal });
      zona.innerHTML = `<span class="ok">${esc(CASA.global.probado)}: ${esc(canal)}</span>`;
    } catch (err) {
      zona.innerHTML = `<span class="error">${esc(CASA.global.errorProbar)}: ${esc(err?.message ?? err)}</span>`;
    }
  }

  async _guardarGlobal() {
    this._sincronizarGlobal();
    const g = this._global;
    if (g.original.shadow_mode && !g.draft.shadow_mode && !confirm(CASA.global.confirmarSombra)) return;
    try {
      const r = await this._ws({ type: CONFIG.comandoGuardarGlobal, global: g.draft });
      g.original = r.global;
      g.draft = clonar(r.global);
      this._datos = r.overview;
      g.validacion = { ok: true, warnings: [] };
      this._pintar();
      this._raiz.querySelector("#validacion-global").insertAdjacentHTML("beforeend", `<div class="ok">${CASA.guardado}</div>`);
    } catch (err) {
      g.validacion = { ok: false, error: `${CASA.errorGuardar}: ${err?.message ?? err}` };
      this._pintarValidacion(g.validacion, "guardar-global", "validacion-global");
    }
  }

  // --- Habitaciones ----------------------------------------------------------------------------------------
  async _abrirHabitacion(roomId) {
    const sala = roomId ? this._datos.rooms.find((r) => r.id === roomId) : null;
    this._modal = {
      tipo: "habitacion", roomId, base: sala ? clonar(sala.config) : null,
      draft: sala ? clonar(sala.config) : habitacionVacia(), validacion: null,
    };
    this._pintarModal();
    await this._validarHabitacion();
  }

  async _guardarHabitacion() {
    this._sincronizarHabitacion();
    const m = this._modal;
    try {
      const r = await this._ws({ type: CONFIG.comandoGuardarHabitacion, room: m.draft, room_id: m.roomId });
      this._datos = r.overview;
      this._modal = null;
      this._pintar();
    } catch (err) {
      m.validacion = { ok: false, error: `${CASA.errorGuardar}: ${err?.message ?? err}` };
      this._pintarValidacion(m.validacion, "guardar-habitacion", "validacion-habitacion");
    }
  }

  async _alternarGrupo(grupo, habilitado) {
    try {
      await this._hass.callService("calorplan", "set_group_enabled", { group: grupo, enabled: habilitado });
      await this._cargar();
    } catch (err) {
      alert(`${CASA.habitaciones.errorGrupo}: ${err?.message ?? err}`);
    }
  }

  async _borrarHabitacion(roomId) {
    const sala = this._datos.rooms.find((r) => r.id === roomId);
    const texto = CASA.habitaciones.confirmarBorrar.replace("{habitacion}", sala.name).replace("{tramos}", sala.slots.length);
    if (!confirm(texto)) return;
    const r = await this._ws({ type: CONFIG.comandoBorrarHabitacion, room_id: roomId });
    this._datos = r.overview;
    this._pintar();
  }

  // --- Tramos ---------------------------------------------------------------------------------------------
  _tramo(roomId, slotId) {
    const sala = this._datos.rooms.find((r) => r.id === roomId);
    return { sala, slot: slotId ? sala.slots.find((t) => t.id === slotId) : null };
  }

  async _abrirTramo(roomId, slotId, modo) {
    const { sala, slot } = this._tramo(roomId, slotId);
    let draft = tramoVacio(sala);
    let idEditado = null;
    if (slot && modo === "duplicar") {
      draft = duplicarTramo(slot.config);
    } else if (slot) {
      draft = clonar(slot.config);
      idEditado = slot.id;
    }
    delete draft.id; // el identificador lo gestiona el servidor
    this._modal = { tipo: "tramo", roomId, slotId: idEditado, draft, validacion: null };
    this._pintarModal();
    await this._validarTramo();
  }

  async _guardarTramo() {
    this._sincronizarTramo();
    const m = this._modal;
    try {
      const r = await this._ws({ type: CONFIG.comandoGuardar, room_id: m.roomId, slot: m.draft, slot_id: m.slotId });
      this._datos = r.overview;
      this._modal = null;
      this._pintar();
    } catch (err) {
      m.validacion = { ok: false, error: `${CASA.errorGuardar}: ${err?.message ?? err}`, conflicts: [] };
      this._pintarValidacionTramo();
    }
  }

  async _alternarTramo(roomId, slotId) {
    const { slot } = this._tramo(roomId, slotId);
    const config = clonar(slot.config);
    config.enabled = !config.enabled;
    delete config.id;
    const r = await this._ws({ type: CONFIG.comandoGuardar, room_id: roomId, slot: config, slot_id: slotId });
    this._datos = r.overview;
    this._pintar();
  }

  async _borrarTramo(roomId, slotId) {
    const { sala, slot } = this._tramo(roomId, slotId);
    const texto = TEXTOS.editor.confirmarBorrar.replace("{tramo}", slot.name).replace("{habitacion}", sala.name);
    if (!confirm(texto)) return;
    const r = await this._ws({ type: CONFIG.comandoBorrar, room_id: roomId, slot_id: slotId });
    this._datos = r.overview;
    this._pintar();
  }

  // --- Pausas ---------------------------------------------------------------------------------------------
  _listaPausas(roomId) {
    return roomId ? this._datos.rooms.find((r) => r.id === roomId).pauses : this._datos.global_pauses;
  }

  async _abrirPausa(roomId, pauseId) {
    const existente = pauseId ? this._listaPausas(roomId).find((p) => p.id === pauseId) : null;
    const draft = existente
      ? { reason: existente.reason, from: existente.from, until: existente.until, enabled: existente.enabled }
      : pausaVacia(this._datos.today);
    this._modal = { tipo: "pausa", roomId: roomId || null, pauseId: pauseId || null, draft, validacion: null };
    this._pintarModal();
    await this._validarPausa();
  }

  async _guardarPausa() {
    this._sincronizarPausa();
    const m = this._modal;
    try {
      const r = await this._ws({ type: CONFIG.comandoGuardarPausa, pause: m.draft, pause_id: m.pauseId, room_id: m.roomId });
      this._datos = r.overview;
      this._modal = null;
      this._pintar();
    } catch (err) {
      m.validacion = { ok: false, error: `${CASA.errorGuardar}: ${err?.message ?? err}` };
      this._pintarValidacion(m.validacion, "guardar-pausa", "validacion-pausa");
    }
  }

  async _alternarPausa(roomId, pauseId) {
    const p = this._listaPausas(roomId).find((x) => x.id === pauseId);
    const pause = { reason: p.reason, from: p.from, until: p.until, enabled: !p.enabled };
    const r = await this._ws({ type: CONFIG.comandoGuardarPausa, pause, pause_id: pauseId, room_id: roomId || null });
    this._datos = r.overview;
    this._pintar();
  }

  async _borrarPausa(roomId, pauseId) {
    const p = this._listaPausas(roomId).find((x) => x.id === pauseId);
    const ambito = roomId ? this._datos.rooms.find((r) => r.id === roomId).name : PAUSAS.editor.ambitoCasa;
    const texto = PAUSAS.editor.confirmarBorrar.replace("{pausa}", p.reason || PAUSAS.sinMotivo).replace("{ambito}", ambito);
    if (!confirm(texto)) return;
    const r = await this._ws({ type: CONFIG.comandoBorrarPausa, pause_id: pauseId, room_id: roomId || null });
    this._datos = r.overview;
    this._pintar();
  }

  // --- Historial ----------------------------------------------------------------------------------------------
  async _abrirHistorial() {
    const lista = await this._ws({ type: CONFIG.comandoHistorial });
    this._modal = { tipo: "historial", lista };
    this._pintarModal();
  }

  async _restaurar(indice) {
    if (!confirm(TEXTOS.hist.confirmar)) return;
    const r = await this._ws({ type: CONFIG.comandoRestaurar, index: indice });
    this._datos = r.overview;
    this._modal = null;
    await this._cargarGlobal();
  }
};
