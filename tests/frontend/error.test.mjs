// Versión: 2026.12.5
// El panel debe salir de la pantalla de error cuando la carga vuelve a funcionar, en cualquier vista.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

let Panel;
globalThis.HTMLElement = class {};
globalThis.customElements = { define: (_, clase) => { Panel = clase; } };
await import("../../custom_components/calorplan/frontend/calorplan-panel.js");

const datos = JSON.parse(readFileSync(new URL("./overview.fixture.json", import.meta.url), "utf-8"));

test("tras un corte se repinta en todas las vistas; sin error solo en Resumen", async () => {
  for (const vista of ["resumen", "casa", "tramos", "pausas"]) {
    let pintados = 0;
    let falla = true;
    const panel = {
      _hass: {}, _vista: vista, _dia: 0, _error: null,
      _ws: async () => { if (falla) throw new Error("corte"); return datos; },
      _pintar: () => { pintados += 1; },
    };
    const cargar = () => Panel.prototype._cargar.call(panel);
    await cargar();
    falla = false;
    await cargar();
    assert.equal(pintados, 2, `${vista}: fallo y recuperación`);
    await cargar();
    assert.equal(pintados, vista === "resumen" ? 3 : 2, `${vista}: refresco normal`);
  }
});
