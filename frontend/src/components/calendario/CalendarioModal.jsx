import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  getCalendarioConfig,
  updateCalendarioConfig,
  getCalendarioEventos,
  crearCalendarioEvento,
  actualizarCalendarioEvento,
  borrarCalendarioEvento,
} from "../../api/api";

const MESES = [
  "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
  "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
];
const DIAS_SEMANA = ["L", "M", "X", "J", "V", "S", "D"];

// Etiquetas legibles de cada rol para la configuración de permisos.
const ROLE_LABELS = {
  admin: "Administrador",
  manager: "Responsable",
  tecnico: "Técnico",
  gestor_vivero: "Gestor del vivero",
  empresa_externa: "Empresa externa",
  proveedor: "Proveedor",
  observador: "Observador",
};

const toISO = (d) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

const hoyISO = () => toISO(new Date());

// Construye la rejilla del mes (semanas de lunes a domingo).
function buildMatriz(anyo, mes) {
  const primero = new Date(anyo, mes, 1);
  // getDay: 0=domingo..6=sábado → convertir a 0=lunes..6=domingo
  const offset = (primero.getDay() + 6) % 7;
  const inicio = new Date(anyo, mes, 1 - offset);
  const semanas = [];
  let cursor = new Date(inicio);
  for (let s = 0; s < 6; s++) {
    const semana = [];
    for (let d = 0; d < 7; d++) {
      semana.push(new Date(cursor));
      cursor.setDate(cursor.getDate() + 1);
    }
    semanas.push(semana);
  }
  return semanas;
}

const EMPTY_FORM = { titulo: "", descripcion: "", hora_inicio: "", hora_fin: "" };

export default function CalendarioModal({ open, onClose }) {
  const [cfg, setCfg] = useState(null);
  const [cargandoCfg, setCargandoCfg] = useState(true);
  const [eventos, setEventos] = useState([]);
  const [error, setError] = useState("");
  const [guardando, setGuardando] = useState(false);

  const [ref, setRef] = useState(() => {
    const n = new Date();
    return { anyo: n.getFullYear(), mes: n.getMonth() };
  });
  const [diaSel, setDiaSel] = useState(null); // ISO del día seleccionado
  const [form, setForm] = useState(EMPTY_FORM);
  const [editandoId, setEditandoId] = useState(null);

  const [verPermisos, setVerPermisos] = useState(false);
  const [permVer, setPermVer] = useState([]);
  const [permEditar, setPermEditar] = useState([]);
  const [guardandoPerm, setGuardandoPerm] = useState(false);

  const puedeEditar = !!cfg?.puede_editar;
  const esAdmin = !!cfg?.es_admin;

  // Carga de configuración al abrir.
  useEffect(() => {
    if (!open) return;
    let vivo = true;
    setCargandoCfg(true);
    setError("");
    getCalendarioConfig()
      .then((c) => {
        if (!vivo) return;
        setCfg(c);
        setPermVer(c?.roles_ver || []);
        setPermEditar(c?.roles_editar || []);
      })
      .catch((e) => {
        if (!vivo) return;
        setError(e?.response?.data?.detail || "No se pudo cargar el calendario.");
      })
      .finally(() => vivo && setCargandoCfg(false));
    return () => {
      vivo = false;
    };
  }, [open]);

  // Carga de eventos del mes visible.
  const cargarEventos = useCallback(() => {
    if (!open || !cfg?.puede_ver) return;
    const desde = toISO(new Date(ref.anyo, ref.mes, 1));
    const hasta = toISO(new Date(ref.anyo, ref.mes + 1, 0));
    getCalendarioEventos(desde, hasta)
      .then((rows) => setEventos(Array.isArray(rows) ? rows : []))
      .catch((e) => setError(e?.response?.data?.detail || "No se pudieron cargar las entradas."));
  }, [open, cfg, ref]);

  useEffect(() => {
    cargarEventos();
  }, [cargarEventos]);

  // Al cerrar, resetea el estado volátil.
  useEffect(() => {
    if (open) return;
    setDiaSel(null);
    setForm(EMPTY_FORM);
    setEditandoId(null);
    setVerPermisos(false);
    setError("");
  }, [open]);

  const eventosPorDia = useMemo(() => {
    const map = new Map();
    for (const ev of eventos) {
      if (!map.has(ev.fecha)) map.set(ev.fecha, []);
      map.get(ev.fecha).push(ev);
    }
    return map;
  }, [eventos]);

  const eventosDelDia = diaSel ? eventosPorDia.get(diaSel) || [] : [];

  const matriz = useMemo(() => buildMatriz(ref.anyo, ref.mes), [ref]);

  if (!open) return null;

  const cambiarMes = (delta) => {
    setRef((r) => {
      const d = new Date(r.anyo, r.mes + delta, 1);
      return { anyo: d.getFullYear(), mes: d.getMonth() };
    });
    setDiaSel(null);
    setEditandoId(null);
    setForm(EMPTY_FORM);
  };

  const seleccionarDia = (iso) => {
    setDiaSel(iso);
    setEditandoId(null);
    setForm(EMPTY_FORM);
  };

  const empezarEdicion = (ev) => {
    setEditandoId(ev.id);
    setForm({
      titulo: ev.titulo || "",
      descripcion: ev.descripcion || "",
      hora_inicio: ev.hora_inicio || "",
      hora_fin: ev.hora_fin || "",
    });
  };

  const guardarEntrada = async () => {
    if (!diaSel) return;
    if (!form.titulo.trim()) {
      setError("El título es obligatorio.");
      return;
    }
    setGuardando(true);
    setError("");
    const payload = {
      titulo: form.titulo.trim(),
      descripcion: form.descripcion.trim() || null,
      fecha: diaSel,
      hora_inicio: form.hora_inicio || null,
      hora_fin: form.hora_fin || null,
    };
    try {
      if (editandoId) {
        await actualizarCalendarioEvento(editandoId, payload);
      } else {
        await crearCalendarioEvento(payload);
      }
      setForm(EMPTY_FORM);
      setEditandoId(null);
      cargarEventos();
    } catch (e) {
      setError(e?.response?.data?.detail || "No se pudo guardar la entrada.");
    } finally {
      setGuardando(false);
    }
  };

  const eliminarEntrada = async (ev) => {
    if (!window.confirm(`¿Eliminar la entrada "${ev.titulo}"?`)) return;
    setError("");
    try {
      await borrarCalendarioEvento(ev.id);
      if (editandoId === ev.id) {
        setEditandoId(null);
        setForm(EMPTY_FORM);
      }
      cargarEventos();
    } catch (e) {
      setError(e?.response?.data?.detail || "No se pudo eliminar la entrada.");
    }
  };

  const togglePerm = (lista, setLista, rol) => {
    setLista((prev) => (prev.includes(rol) ? prev.filter((r) => r !== rol) : [...prev, rol]));
  };

  const guardarPermisos = async () => {
    setGuardandoPerm(true);
    setError("");
    try {
      const res = await updateCalendarioConfig({ roles_ver: permVer, roles_editar: permEditar });
      setCfg((c) => ({ ...c, roles_ver: res.roles_ver, roles_editar: res.roles_editar }));
      setPermVer(res.roles_ver || []);
      setPermEditar(res.roles_editar || []);
      setVerPermisos(false);
    } catch (e) {
      setError(e?.response?.data?.detail || "No se pudieron guardar los permisos.");
    } finally {
      setGuardandoPerm(false);
    }
  };

  const rolesDisponibles = cfg?.roles_disponibles || Object.keys(ROLE_LABELS);
  const fechaLabel = (iso) => {
    if (!iso) return "";
    const [y, m, d] = iso.split("-").map(Number);
    return `${d} de ${MESES[m - 1]} de ${y}`;
  };

  return (
    <div onClick={onClose} style={backdrop}>
      <div onClick={(e) => e.stopPropagation()} style={panel}>
        {/* Cabecera */}
        <div style={header}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span style={{ fontSize: 22 }}>📅</span>
            <div style={{ fontSize: 19, fontWeight: 900, color: "#0f172a" }}>Calendario</div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {esAdmin && (
              <button onClick={() => setVerPermisos((v) => !v)} style={ghostBtn} title="Permisos del calendario">
                ⚙ Permisos
              </button>
            )}
            <button onClick={onClose} style={closeBtn} title="Cerrar">✕</button>
          </div>
        </div>

        {error && <div style={errorBox}>⚠ {error}</div>}

        {cargandoCfg ? (
          <div style={{ padding: 40, textAlign: "center", color: "#64748b", fontWeight: 800 }}>Cargando…</div>
        ) : !cfg?.puede_ver ? (
          <div style={{ padding: 40, textAlign: "center", color: "#64748b", fontWeight: 800 }}>
            No tienes permiso para ver el calendario.
          </div>
        ) : verPermisos && esAdmin ? (
          <PermisosPanel
            roles={rolesDisponibles}
            permVer={permVer}
            permEditar={permEditar}
            onToggleVer={(r) => togglePerm(permVer, setPermVer, r)}
            onToggleEditar={(r) => togglePerm(permEditar, setPermEditar, r)}
            onGuardar={guardarPermisos}
            onCancelar={() => setVerPermisos(false)}
            guardando={guardandoPerm}
          />
        ) : (
          <div style={cuerpo}>
            {/* Calendario */}
            <div style={{ flex: "1 1 360px", minWidth: 300 }}>
              <div style={navMes}>
                <button onClick={() => cambiarMes(-1)} style={navBtn} title="Mes anterior">‹</button>
                <div style={{ fontWeight: 900, fontSize: 16, color: "#0f172a" }}>
                  {MESES[ref.mes]} {ref.anyo}
                </div>
                <button onClick={() => cambiarMes(1)} style={navBtn} title="Mes siguiente">›</button>
              </div>

              <div style={grid7}>
                {DIAS_SEMANA.map((d) => (
                  <div key={d} style={cabeceraDia}>{d}</div>
                ))}
                {matriz.flat().map((fecha) => {
                  const iso = toISO(fecha);
                  const esOtroMes = fecha.getMonth() !== ref.mes;
                  const esHoy = iso === hoyISO();
                  const sel = iso === diaSel;
                  const nEv = (eventosPorDia.get(iso) || []).length;
                  return (
                    <button
                      key={iso}
                      onClick={() => seleccionarDia(iso)}
                      style={celdaDia(esOtroMes, esHoy, sel)}
                    >
                      <span>{fecha.getDate()}</span>
                      {nEv > 0 && <span style={puntoEventos}>{nEv}</span>}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Panel del día */}
            <div style={panelDia}>
              {!diaSel ? (
                <div style={{ color: "#64748b", fontWeight: 800, padding: "20px 4px" }}>
                  Selecciona un día del calendario para ver o añadir entradas.
                </div>
              ) : (
                <>
                  <div style={{ fontWeight: 900, color: "#0f172a", fontSize: 15, marginBottom: 10 }}>
                    {fechaLabel(diaSel)}
                  </div>

                  {/* Lista de entradas del día */}
                  {eventosDelDia.length === 0 ? (
                    <div style={{ color: "#94a3b8", fontWeight: 700, fontSize: 13, marginBottom: 12 }}>
                      No hay entradas este día.
                    </div>
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8, marginBottom: 14 }}>
                      {eventosDelDia.map((ev) => (
                        <div key={ev.id} style={tarjetaEvento}>
                          <div style={{ flex: 1, minWidth: 0 }}>
                            <div style={{ fontWeight: 900, color: "#0f172a" }}>{ev.titulo}</div>
                            {(ev.hora_inicio || ev.hora_fin) && (
                              <div style={{ fontSize: 12, fontWeight: 800, color: "#0f766e" }}>
                                🕒 {ev.hora_inicio || "—"}{ev.hora_fin ? ` – ${ev.hora_fin}` : ""}
                              </div>
                            )}
                            {ev.descripcion && (
                              <div style={{ fontSize: 12.5, color: "#475569", marginTop: 2, whiteSpace: "pre-wrap" }}>
                                {ev.descripcion}
                              </div>
                            )}
                            {ev.created_by && (
                              <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 2 }}>— {ev.created_by}</div>
                            )}
                          </div>
                          {puedeEditar && (
                            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                              <button onClick={() => empezarEdicion(ev)} style={miniBtn} title="Editar">✎</button>
                              <button onClick={() => eliminarEntrada(ev)} style={miniBtnDanger} title="Eliminar">🗑</button>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                  {/* Formulario de nueva/edición de entrada */}
                  {puedeEditar ? (
                    <div style={formBox}>
                      <div style={{ fontWeight: 900, color: "#0f172a", marginBottom: 8, fontSize: 13 }}>
                        {editandoId ? "Editar entrada" : "Nueva entrada"}
                      </div>
                      <input
                        value={form.titulo}
                        onChange={(e) => setForm((f) => ({ ...f, titulo: e.target.value }))}
                        placeholder="Título"
                        style={input}
                      />
                      <textarea
                        value={form.descripcion}
                        onChange={(e) => setForm((f) => ({ ...f, descripcion: e.target.value }))}
                        placeholder="Descripción (opcional)"
                        rows={3}
                        style={{ ...input, resize: "vertical" }}
                      />
                      <div style={{ display: "flex", gap: 10 }}>
                        <div style={{ flex: 1 }}>
                          <div style={labelMini}>Hora inicio</div>
                          <input
                            type="time"
                            value={form.hora_inicio}
                            onChange={(e) => setForm((f) => ({ ...f, hora_inicio: e.target.value }))}
                            style={input}
                          />
                        </div>
                        <div style={{ flex: 1 }}>
                          <div style={labelMini}>Fin (estimada)</div>
                          <input
                            type="time"
                            value={form.hora_fin}
                            onChange={(e) => setForm((f) => ({ ...f, hora_fin: e.target.value }))}
                            style={input}
                          />
                        </div>
                      </div>
                      <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
                        <button onClick={guardarEntrada} disabled={guardando} style={primaryBtn}>
                          {guardando ? "Guardando…" : editandoId ? "Guardar cambios" : "Añadir entrada"}
                        </button>
                        {editandoId && (
                          <button onClick={() => { setEditandoId(null); setForm(EMPTY_FORM); }} style={ghostBtn}>
                            Cancelar
                          </button>
                        )}
                      </div>
                    </div>
                  ) : (
                    <div style={{ color: "#94a3b8", fontWeight: 700, fontSize: 12.5 }}>
                      Solo lectura: no tienes permiso para añadir entradas.
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function PermisosPanel({ roles, permVer, permEditar, onToggleVer, onToggleEditar, onGuardar, onCancelar, guardando }) {
  return (
    <div style={{ padding: 20 }}>
      <div style={{ fontWeight: 900, color: "#0f172a", fontSize: 15, marginBottom: 6 }}>
        Permisos del calendario
      </div>
      <div style={{ fontSize: 12.5, color: "#64748b", marginBottom: 16 }}>
        Define qué roles pueden <strong>ver</strong> y cuáles pueden <strong>editar</strong> el calendario.
        El administrador siempre puede ver y editar.
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 90px 90px", gap: 8, alignItems: "center" }}>
        <div />
        <div style={{ textAlign: "center", fontWeight: 900, fontSize: 12, color: "#0f766e" }}>Ver</div>
        <div style={{ textAlign: "center", fontWeight: 900, fontSize: 12, color: "#b45309" }}>Editar</div>
        {roles.map((rol) => {
          const esAdmin = rol === "admin";
          return (
            <React.Fragment key={rol}>
              <div style={{ fontWeight: 800, color: "#0f172a", fontSize: 13 }}>
                {ROLE_LABELS[rol] || rol}
              </div>
              <div style={{ textAlign: "center" }}>
                <input
                  type="checkbox"
                  checked={esAdmin || permVer.includes(rol)}
                  disabled={esAdmin}
                  onChange={() => onToggleVer(rol)}
                  style={{ width: 18, height: 18 }}
                />
              </div>
              <div style={{ textAlign: "center" }}>
                <input
                  type="checkbox"
                  checked={esAdmin || permEditar.includes(rol)}
                  disabled={esAdmin}
                  onChange={() => onToggleEditar(rol)}
                  style={{ width: 18, height: 18 }}
                />
              </div>
            </React.Fragment>
          );
        })}
      </div>
      <div style={{ display: "flex", gap: 8, marginTop: 20, justifyContent: "flex-end" }}>
        <button onClick={onCancelar} style={ghostBtn}>Cancelar</button>
        <button onClick={onGuardar} disabled={guardando} style={primaryBtn}>
          {guardando ? "Guardando…" : "Guardar permisos"}
        </button>
      </div>
    </div>
  );
}

// ---------------- estilos ----------------
const backdrop = {
  position: "fixed", inset: 0, background: "rgba(15,23,42,0.55)",
  display: "flex", alignItems: "flex-start", justifyContent: "center",
  padding: "5vh 16px", zIndex: 1100, overflowY: "auto",
};
const panel = {
  width: "min(900px, 100%)", maxHeight: "90vh", background: "#fff",
  borderRadius: 18, boxShadow: "0 24px 60px rgba(2,6,23,0.35)",
  display: "flex", flexDirection: "column", overflow: "hidden",
};
const header = {
  display: "flex", alignItems: "center", justifyContent: "space-between",
  padding: "16px 20px", borderBottom: "1px solid rgba(15,23,42,0.10)",
};
const cuerpo = { display: "flex", flexWrap: "wrap", gap: 20, padding: 20, overflowY: "auto" };
const navMes = { display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 12 };
const navBtn = {
  width: 36, height: 36, borderRadius: 10, border: "1px solid rgba(15,23,42,0.15)",
  background: "#fff", color: "#0f172a", fontWeight: 900, fontSize: 20, cursor: "pointer",
};
const grid7 = { display: "grid", gridTemplateColumns: "repeat(7, 1fr)", gap: 6 };
const cabeceraDia = { textAlign: "center", fontWeight: 900, fontSize: 11, color: "#64748b", padding: "4px 0" };
const celdaDia = (otroMes, hoy, sel) => ({
  position: "relative", aspectRatio: "1 / 1", minHeight: 40,
  borderRadius: 10,
  border: sel ? "2px solid #0f766e" : hoy ? "1px solid #0f766e" : "1px solid rgba(15,23,42,0.10)",
  background: sel ? "rgba(15,118,110,0.12)" : otroMes ? "rgba(148,163,184,0.08)" : "#fff",
  color: otroMes ? "#cbd5e1" : "#0f172a",
  fontWeight: 800, fontSize: 13, cursor: "pointer",
  display: "flex", alignItems: "center", justifyContent: "center",
});
const puntoEventos = {
  position: "absolute", top: 3, right: 3, minWidth: 16, height: 16, padding: "0 4px",
  borderRadius: 8, background: "#0f766e", color: "#fff", fontSize: 10, fontWeight: 900,
  display: "flex", alignItems: "center", justifyContent: "center",
};
const panelDia = { flex: "1 1 320px", minWidth: 280, borderLeft: "1px solid rgba(15,23,42,0.08)", paddingLeft: 20 };
const tarjetaEvento = {
  display: "flex", gap: 8, padding: "10px 12px", borderRadius: 12,
  background: "rgba(15,118,110,0.06)", border: "1px solid rgba(15,118,110,0.18)",
};
const formBox = { background: "rgba(148,163,184,0.08)", borderRadius: 14, padding: 14, border: "1px solid rgba(15,23,42,0.08)" };
const input = {
  width: "100%", padding: "9px 11px", borderRadius: 10, border: "1px solid rgba(15,23,42,0.15)",
  outline: "none", fontWeight: 700, color: "#0f172a", background: "#fff", boxSizing: "border-box",
  fontSize: 13, marginBottom: 8, fontFamily: "inherit",
};
const labelMini = { fontSize: 11, fontWeight: 800, color: "#64748b", marginBottom: 4 };
const primaryBtn = {
  padding: "9px 16px", borderRadius: 10, border: "none",
  background: "linear-gradient(135deg, #0f5132 0%, #166534 100%)", color: "#fff",
  fontWeight: 900, fontSize: 13, cursor: "pointer",
};
const ghostBtn = {
  padding: "9px 14px", borderRadius: 10, border: "1px solid rgba(15,23,42,0.15)",
  background: "#fff", color: "#334155", fontWeight: 800, fontSize: 13, cursor: "pointer",
};
const closeBtn = {
  width: 36, height: 36, borderRadius: 10, border: "none", background: "transparent",
  color: "#64748b", fontWeight: 900, fontSize: 18, cursor: "pointer",
};
const miniBtn = {
  width: 30, height: 28, borderRadius: 8, border: "1px solid rgba(15,23,42,0.15)",
  background: "#fff", cursor: "pointer", fontSize: 13,
};
const miniBtnDanger = {
  width: 30, height: 28, borderRadius: 8, border: "1px solid rgba(220,38,38,0.35)",
  background: "rgba(220,38,38,0.08)", cursor: "pointer", fontSize: 13,
};
const errorBox = {
  margin: "12px 20px 0", padding: "10px 14px", borderRadius: 10,
  background: "rgba(220,38,38,0.08)", border: "1px solid rgba(220,38,38,0.25)",
  color: "#991b1b", fontWeight: 800, fontSize: 13,
};
