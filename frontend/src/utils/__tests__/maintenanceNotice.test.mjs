// Tests de la lógica de frecuencia del aviso de mantenimiento.
// Se ejecutan con el runner integrado de Node:  node --test
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  shouldShowNotice,
  markAcknowledged,
  STORAGE_KEY,
} from "../maintenanceNotice.js";

function fakeStore(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    get: (k) => (map.has(k) ? map.get(k) : null),
    set: (k, v) => map.set(k, v),
    _map: map,
  };
}

const DAY1 = new Date("2026-12-14T09:00:00").getTime();
const DAY2 = new Date("2026-12-15T09:00:00").getTime();

test("EVERY_LOGIN: se muestra una vez por sesión", () => {
  const store = fakeStore();
  assert.equal(shouldShowNotice("EVERY_LOGIN", store, DAY1), true);
  markAcknowledged("EVERY_LOGIN", store, DAY1);
  assert.equal(shouldShowNotice("EVERY_LOGIN", store, DAY1), false);
  // Incluso otro día: mientras no se limpie la sesión, no reaparece.
  assert.equal(shouldShowNotice("EVERY_LOGIN", store, DAY2), false);
});

test("ONCE_PER_DAY: una vez al día, reaparece al día siguiente", () => {
  const store = fakeStore();
  assert.equal(shouldShowNotice("ONCE_PER_DAY", store, DAY1), true);
  markAcknowledged("ONCE_PER_DAY", store, DAY1);
  assert.equal(shouldShowNotice("ONCE_PER_DAY", store, DAY1), false); // mismo día
  assert.equal(shouldShowNotice("ONCE_PER_DAY", store, DAY2), true);  // día siguiente
});

test("EVERY_ENTRY: siempre se muestra y no persiste nada", () => {
  const store = fakeStore();
  assert.equal(shouldShowNotice("EVERY_ENTRY", store, DAY1), true);
  markAcknowledged("EVERY_ENTRY", store, DAY1);
  assert.equal(store._map.has(STORAGE_KEY), false);
  assert.equal(shouldShowNotice("EVERY_ENTRY", store, DAY1), true);
});

test("Por defecto (frecuencia desconocida) se comporta como EVERY_LOGIN", () => {
  const store = fakeStore();
  assert.equal(shouldShowNotice(undefined, store, DAY1), true);
  markAcknowledged(undefined, store, DAY1);
  assert.equal(shouldShowNotice(undefined, store, DAY1), false);
});
