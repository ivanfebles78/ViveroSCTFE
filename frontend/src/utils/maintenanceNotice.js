// Lógica de frecuencia del aviso de mantenimiento (pura y testable).
//
// Decide si el aviso debe mostrarse "ahora" según la frecuencia configurada y
// lo que ya se ha confirmado (acknowledged), guardado en un almacén key-value:
//   - EVERY_LOGIN  → una vez por sesión de login (sessionStorage).
//   - ONCE_PER_DAY → una vez al día (localStorage, con la fecha de hoy).
//   - EVERY_ENTRY  → en cada entrada a la app (no se persiste; siempre se muestra).
//
// Las funciones reciben un objeto `store` { get, set } para poder testearlas sin
// navegador. En la app se usan los wrappers de abajo con session/localStorage.

export const STORAGE_KEY = "vivero_maintenance_notice_ack_v1";

function toISODate(now) {
  const d = now instanceof Date ? now : new Date(now || Date.now());
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

// ¿Debe mostrarse el aviso ahora?
// store: { get(key) -> string|null }  (session o local según la frecuencia)
export function shouldShowNotice(frecuencia, store, now = Date.now()) {
  const f = String(frecuencia || "EVERY_LOGIN").toUpperCase();
  if (f === "EVERY_ENTRY") return true; // nunca se recuerda: siempre se muestra
  const saved = store && typeof store.get === "function" ? store.get(STORAGE_KEY) : null;
  if (f === "ONCE_PER_DAY") {
    return saved !== toISODate(now); // mostrar si no se confirmó hoy
  }
  // EVERY_LOGIN (y por defecto): mostrar si no hay confirmación en esta sesión
  return !saved;
}

// Registra la confirmación ("Entendido") para que no se repita según la frecuencia.
// store: { set(key, value) }
export function markAcknowledged(frecuencia, store, now = Date.now()) {
  const f = String(frecuencia || "EVERY_LOGIN").toUpperCase();
  if (f === "EVERY_ENTRY") return; // no se persiste
  if (!store || typeof store.set !== "function") return;
  if (f === "ONCE_PER_DAY") {
    store.set(STORAGE_KEY, toISODate(now));
  } else {
    store.set(STORAGE_KEY, "1");
  }
}

// El almacén correcto según la frecuencia: ONCE_PER_DAY persiste entre sesiones
// (localStorage); EVERY_LOGIN solo dentro de la sesión (sessionStorage).
export function storeForFrequency(frecuencia) {
  const f = String(frecuencia || "EVERY_LOGIN").toUpperCase();
  const backing = f === "ONCE_PER_DAY" ? safeLocal() : safeSession();
  return {
    get: (k) => {
      try { return backing ? backing.getItem(k) : null; } catch { return null; }
    },
    set: (k, v) => {
      try { if (backing) backing.setItem(k, v); } catch { /* noop */ }
    },
  };
}

// Días (de calendario) que faltan desde hoy hasta `fechaIso` (AAAA-MM-DD).
// Devuelve null si no hay fecha. Nunca negativo (0 si la fecha ya pasó).
export function diasHasta(fechaIso, now = Date.now()) {
  if (!fechaIso) return null;
  const [y, m, d] = String(fechaIso).split("-").map(Number);
  if (!y || !m || !d) return null;
  const limite = new Date(y, m - 1, d);
  limite.setHours(0, 0, 0, 0);
  const hoy = new Date(now);
  hoy.setHours(0, 0, 0, 0);
  const diff = Math.ceil((limite.getTime() - hoy.getTime()) / 86400000);
  return diff > 0 ? diff : 0;
}

// Sustituye el token {dias} del mensaje por los días restantes.
export function aplicarTokenDias(mensaje, dias) {
  const valor = dias == null ? "?" : String(dias);
  return String(mensaje ?? "").split("{dias}").join(valor);
}

function safeLocal() {
  try { return window.localStorage; } catch { return null; }
}
function safeSession() {
  try { return window.sessionStorage; } catch { return null; }
}
