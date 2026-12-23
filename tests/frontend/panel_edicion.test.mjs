// Versión: 2026.12.6
// El panel se carga entero y sus operaciones de edición llegan al servidor.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const registrados = {};
globalThis.HTMLElement = class {
  attachShadow() {
    const nodo = () => ({ innerHTML: "", disabled: false });
    return { innerHTML: "", addEventListener() {}, getElementById: nodo, querySelector: () => null };
  }
};
globalThis.customElements = { define: (nombre, clase) => { registrados[nombre] = clase; } };
globalThis.confirm = () => true;
await import("../../custom_components/calorplan/frontend/calorplan-panel.js");

const resumen = JSON.parse(readFileSync(new URL("./overview.fixture.json", import.meta.url), "utf-8"));

function montar() {
  const panel = new registrados["calorplan-panel"]();
  const enviados = [];
  panel._datos = resumen;
  panel._ws = async (m) => {
    enviados.push(m.type);
    if (m.type === "calorplan/history") return [];
    if (m.type === "calorplan/get_global") return { global: { channels: [], outdoor_sensors: [], default_notify: { mode: "none", channels: [] }, templates: {} }, template_defaults: {}, template_variables: [] };
    return { ok: true, warnings: [], overview: resumen, conflicts: [] };
  };
  return { panel, enviados };
}

test("historial, restaurar, tramos, pausas y habitaciones usan su comando", async () => {
  const { panel, enviados } = montar();
  const sala = resumen.rooms[0];
  await panel._accion("historial", {});
  await panel._accion("restaurar", { i: "0" });
  await panel._accion("borrar-tramo", { room: sala.id, slot: sala.slots[0].id });
  await panel._accion("nuevo-tramo", { room: sala.id });
  await panel._accion("nueva-pausa", {});
  await panel._accion("nueva-habitacion", {});
  await panel._accion("borrar-habitacion", { room: sala.id });
  for (const tipo of ["history", "restore", "get_global", "delete_slot", "validate_slot", "validate_pause", "validate_room", "delete_room"]) {
    assert.ok(enviados.includes(`calorplan/${tipo}`), tipo);
  }
});
