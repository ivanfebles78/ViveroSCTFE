import React, { useCallback, useEffect, useMemo, useState } from "react";
import calendarioIcono from "../assets/calendario-icono.webp";
import {
  getCalendarioConfig,
  updateCalendarioConfig,
  getCalendarioEventos,
  crearCalendarioEvento,
  actualizarCalendarioEvento,
  borrarCalendarioEvento,
} from "../api/api";

const MESES = [
  "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
  "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
];
const DIAS_SEMANA = ["L", "M", "X", "J", "V", "S", "D"];

// Franjas horarias en tramos de cuarto de hora dentro del horario laboral:
// de 07:00 a 19:00 (7 de la mañana a 7 de la tarde), ambas incluidas.
const HORA_MIN = 7;
const HORA_MAX = 19;
const HORAS_SLOTS = (() => {
  const out = [];
  for (let h = HORA_MIN; h <= HORA_MAX; h++) {
    for (const m of [0, 15, 30, 45]) {
      if (h === HORA_MAX && m > 0) break; // la última franja es 19:00
      out.push(`${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`);
    }
  }
  return out;
})();

const ROLE_LABELS = {
  admin: "Administrador",
  manager: "Responsable",
  tecnico: "Técnico",
  gestor_vivero: "Gestor del vivero",
  empresa_externa: "Empresa externa",
  ute_manager: "UTE Manager",
  proveedor: "Proveedor",
  observador: "Observador",
};

const toISO = (d) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const hoyISO = () => toISO(new Date());

// Fin de semana a partir de un ISO "YYYY-MM-DD" (sin desfases de zona horaria).
function esFinDeSemana(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  const dow = new Date(y, m - 1, d).getDay(); // 0=domingo, 6=sábado
  return dow === 0 || dow === 6;
}

function buildMatriz(anyo, mes) {
  const primero = new Date(anyo, mes, 1);
  const offset = (primero.getDay() + 6) % 7; // 0=lunes
  const inicio = new Date(anyo, mes, 1 - offset);
  const semanas = [];
  const cursor = new Date(inicio);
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

export default function Calendario() {
  const [cfg, setCfg] = useState(null);
  const [cargandoCfg, setCargandoCfg] = useState(true);
  const [eventos, setEventos] = useState([]);
  const [error, setError] = useState("");
  const [guardando, setGuardando] = useState(false);

  const [ref, setRef] = useState(() => {
    const n = new Date();
    return { anyo: n.getFullYear(), mes: n.getMonth() };
  });
  const [diaSel, setDiaSel] = useState(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [editandoId, setEditandoId] = useState(null);

  const [verPermisos, setVerPermisos] = useState(false);
  const [permVer, setPermVer] = useState([]);
  const [permEditar, setPermEditar] = useState([]);
  const [festivos, setFestivos] = useState([]);
  const [nuevoFestivo, setNuevoFestivo] = useState("");
  const [guardandoPerm, setGuardandoPerm] = useState(false);

  const puedeEditar = !!cfg?.puede_editar;
  const esAdmin = !!cfg?.es_admin;
  const festivosSet = useMemo(() => new Set(cfg?.festivos || []), [cfg]);

  const esNoLaborable = useCallback(
    (iso) => !!iso && (esFinDeSemana(iso) || festivosSet.has(iso)),
    [festivosSet]
  );

  useEffect(() => {
    let vivo = true;
    setCargandoCfg(true);
    setError("");
    getCalendarioConfig()
      .then((c) => {
        if (!vivo) return;
        setCfg(c);
        setPermVer(c?.roles_ver || []);
        setPermEditar(c?.roles_editar || []);
        setFestivos(c?.festivos || []);
      })
      .catch((e) => {
        if (!vivo) return;
        setError(e?.response?.data?.detail || "No se pudo cargar el calendario.");
      })
      .finally(() => vivo && setCargandoCfg(false));
    return () => {
      vivo = false;
    };
  }, []);

  const cargarEventos = useCallback(() => {
    if (!cfg?.puede_ver) return;
    const desde = toISO(new Date(ref.anyo, ref.mes, 1));
    const hasta = toISO(new Date(ref.anyo, ref.mes + 1, 0));
    getCalendarioEventos(desde, hasta)
      .then((rows) => setEventos(Array.isArray(rows) ? rows : []))
      .catch((e) => setError(e?.response?.data?.detail || "No se pudieron cargar las entradas."));
  }, [cfg, ref]);

  useEffect(() => {
    cargarEventos();
  }, [cargarEventos]);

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
  const diaSelNoLaborable = diaSel ? esNoLaborable(diaSel) : false;

  const cambiarMes = (delta) => {
    setRef((r) => {
      const d = new Date(r.anyo, r.mes + delta, 1);
      return { anyo: d.getFullYear(), mes: d.getMonth() };
    });
    setDiaSel(null);
    setEditandoId(null);
    setForm(EMPTY_FORM);
  };

  const irHoy = () => {
    const n = new Date();
    setRef({ anyo: n.getFullYear(), mes: n.getMonth() });
    setDiaSel(hoyISO());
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
    if (diaSelNoLaborable) {
      setError("No se pueden fijar entradas en días no laborables (fines de semana o festivos).");
      return;
    }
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
      if (editandoId) await actualizarCalendarioEvento(editandoId, payload);
      else await crearCalendarioEvento(payload);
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

  const togglePerm = (setLista, rol) =>
    setLista((prev) => (prev.includes(rol) ? prev.filter((r) => r !== rol) : [...prev, rol]));

  const addFestivo = () => {
    const f = (nuevoFestivo || "").trim();
    if (!f) return;
    setFestivos((prev) => (prev.includes(f) ? prev : [...prev, f].sort()));
    setNuevoFestivo("");
  };
  const removeFestivo = (f) => setFestivos((prev) => prev.filter((x) => x !== f));

  const guardarPermisos = async () => {
    setGuardandoPerm(true);
    setError("");
    try {
      const res = await updateCalendarioConfig({
        roles_ver: permVer,
        roles_editar: permEditar,
        festivos,
      });
      setCfg((c) => ({ ...c, roles_ver: res.roles_ver, roles_editar: res.roles_editar, festivos: res.festivos }));
      setPermVer(res.roles_ver || []);
      setPermEditar(res.roles_editar || []);
      setFestivos(res.festivos || []);
      setVerPermisos(false);
    } catch (e) {
      setError(e?.response?.data?.detail || "No se pudieron guardar los cambios.");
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
  const fmtFestivo = (iso) => {
    const [y, m, d] = iso.split("-").map(Number);
    return `${String(d).padStart(2, "0")}/${String(m).padStart(2, "0")}/${y}`;
  };

  return (
    <div style={{ maxWidth: 1200, margin: "0 auto", padding: "8px 4px 40px" }}>
      <div style={cabecera}>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <img
            src={calendarioIcono}
            alt="Calendario"
            width={48}
            height={48}
            style={{ width: 48, height: 48, borderRadius: 12, flexShrink: 0, display: "block" }}
          />
          <div>
            <div style={{ fontSize: 26, fontWeight: 900, color: "#0f172a" }}>Calendario</div>
            <div style={{ fontSize: 13.5, fontWeight: 600, color: "#64748b" }}>
              Agenda compartida del vivero. Selecciona un día para ver o añadir entradas.
            </div>
          </div>
        </div>
        {esAdmin && (
          <button onClick={() => setVerPermisos((v) => !v)} style={ghostBtn}>
            ⚙ Permisos y festivos
          </button>
        )}
      </div>

      {error && <div style={errorBox}>⚠ {error}</div>}

      {cargandoCfg ? (
        <div style={{ ...tarjeta, padding: 40, textAlign: "center", color: "#64748b", fontWeight: 800 }}>Cargando…</div>
      ) : !cfg?.puede_ver ? (
        <div style={{ ...tarjeta, padding: 40, textAlign: "center", color: "#64748b", fontWeight: 800 }}>
          No tienes permiso para ver el calendario.
        </div>
      ) : verPermisos && esAdmin ? (
        <div style={tarjeta}>
          <PermisosPanel
            roles={rolesDisponibles}
            permVer={permVer}
            permEditar={permEditar}
            onToggleVer={(r) => togglePerm(setPermVer, r)}
            onToggleEditar={(r) => togglePerm(setPermEditar, r)}
            festivos={festivos}
            nuevoFestivo={nuevoFestivo}
            setNuevoFestivo={setNuevoFestivo}
            onAddFestivo={addFestivo}
            onRemoveFestivo={removeFestivo}
            fmtFestivo={fmtFestivo}
            onGuardar={guardarPermisos}
            onCancelar={() => setVerPermisos(false)}
            guardando={guardandoPerm}
          />
        </div>
      ) : (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 20, alignItems: "flex-start" }}>
          {/* Calendario */}
          <div style={{ ...tarjeta, flex: "2 1 520px", minWidth: 320 }}>
            <div style={navMes}>
              <div style={{ display: "flex", gap: 8 }}>
                <button onClick={() => cambiarMes(-1)} style={navBtn} title="Mes anterior" aria-label="Mes anterior">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden><path d="M15 6l-6 6 6 6" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg>
                </button>
                <button onClick={() => cambiarMes(1)} style={navBtn} title="Mes siguiente" aria-label="Mes siguiente">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden><path d="M9 6l6 6-6 6" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg>
                </button>
                <button onClick={irHoy} style={ghostBtn}>Hoy</button>
              </div>
              <div style={{ fontWeight: 900, fontSize: 18, color: "#0f172a" }}>
                {MESES[ref.mes]} {ref.anyo}
              </div>
              <div style={{ width: 120 }} />
            </div>

            <div style={grid7}>
              {DIAS_SEMANA.map((d, i) => (
                <div key={d} style={{ ...cabeceraDia, color: i >= 5 ? "#b45309" : "#64748b" }}>{d}</div>
              ))}
              {matriz.flat().map((fecha) => {
                const iso = toISO(fecha);
                const otroMes = fecha.getMonth() !== ref.mes;
                const hoy = iso === hoyISO();
                const sel = iso === diaSel;
                const noLab = esNoLaborable(iso);
                const nEv = (eventosPorDia.get(iso) || []).length;
                return (
                  <button key={iso} onClick={() => seleccionarDia(iso)} style={celdaDia(otroMes, hoy, sel, noLab)}>
                    <span>{fecha.getDate()}</span>
                    {noLab && !otroMes && <span style={marcaNoLab} title="Día no laborable">—</span>}
                    {nEv > 0 && <span style={puntoEventos}>{nEv}</span>}
                  </button>
                );
              })}
            </div>

            <div style={{ display: "flex", gap: 16, marginTop: 14, flexWrap: "wrap", fontSize: 12, fontWeight: 700, color: "#64748b" }}>
              <span><span style={{ ...leyenda, background: "#0f766e" }} /> Con entradas</span>
              <span><span style={{ ...leyenda, background: "rgba(180,83,9,0.18)", border: "1px solid rgba(180,83,9,0.4)" }} /> No laborable (fin de semana / festivo)</span>
              <span><span style={{ ...leyenda, border: "1px solid #0f766e", background: "#fff" }} /> Hoy</span>
            </div>
          </div>

          {/* Panel del día */}
          <div style={{ ...tarjeta, flex: "1 1 320px", minWidth: 300 }}>
            {!diaSel ? (
              <div style={{ color: "#64748b", fontWeight: 800, padding: "10px 2px" }}>
                Selecciona un día del calendario.
              </div>
            ) : (
              <>
                <div style={{ fontWeight: 900, color: "#0f172a", fontSize: 16, marginBottom: 2 }}>
                  {fechaLabel(diaSel)}
                </div>
                {diaSelNoLaborable && (
                  <div style={{ fontSize: 12.5, fontWeight: 800, color: "#b45309", marginBottom: 10 }}>
                    Día no laborable
                  </div>
                )}

                {eventosDelDia.length === 0 ? (
                  <div style={{ color: "#94a3b8", fontWeight: 700, fontSize: 13, margin: "10px 0 14px" }}>
                    No hay entradas este día.
                  </div>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 8, margin: "10px 0 14px" }}>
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
                        {esAdmin && (
                          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                            <button onClick={() => empezarEdicion(ev)} style={miniBtn} title="Editar (solo administrador)" aria-label="Editar entrada">
                              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
                                <path d="M4 20h4L18.5 9.5a2 2 0 0 0 0-2.8l-1.2-1.2a2 2 0 0 0-2.8 0L4 16v4z" stroke="#0f766e" strokeWidth="1.8" strokeLinejoin="round" />
                                <path d="M13.5 6.5l4 4" stroke="#0f766e" strokeWidth="1.8" strokeLinecap="round" />
                              </svg>
                            </button>
                            <button onClick={() => eliminarEntrada(ev)} style={miniBtnDanger} title="Eliminar (solo administrador)" aria-label="Eliminar entrada">
                              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
                                <path d="M4 7h16" stroke="#dc2626" strokeWidth="1.8" strokeLinecap="round" />
                                <path d="M9 7V5.5a1.5 1.5 0 0 1 1.5-1.5h3A1.5 1.5 0 0 1 15 5.5V7" stroke="#dc2626" strokeWidth="1.8" strokeLinecap="round" />
                                <path d="M6 7l1 12.5A1.5 1.5 0 0 0 8.5 21h7a1.5 1.5 0 0 0 1.5-1.5L18 7" stroke="#dc2626" strokeWidth="1.8" strokeLinejoin="round" />
                                <path d="M10 11v6M14 11v6" stroke="#dc2626" strokeWidth="1.8" strokeLinecap="round" />
                              </svg>
                            </button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {puedeEditar ? (
                  diaSelNoLaborable ? (
                    <div style={{ color: "#b45309", fontWeight: 700, fontSize: 12.5, background: "rgba(180,83,9,0.08)", border: "1px solid rgba(180,83,9,0.25)", borderRadius: 10, padding: "10px 12px" }}>
                      No se pueden añadir entradas en días no laborables (fines de semana o festivos).
                    </div>
                  ) : (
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
                          <select value={form.hora_inicio} onChange={(e) => setForm((f) => ({ ...f, hora_inicio: e.target.value }))} style={input}>
                            <option value="">—</option>
                            {HORAS_SLOTS.map((h) => <option key={h} value={h}>{h}</option>)}
                          </select>
                        </div>
                        <div style={{ flex: 1 }}>
                          <div style={labelMini}>Fin (estimada)</div>
                          <select value={form.hora_fin} onChange={(e) => setForm((f) => ({ ...f, hora_fin: e.target.value }))} style={input}>
                            <option value="">—</option>
                            {HORAS_SLOTS.map((h) => <option key={h} value={h}>{h}</option>)}
                          </select>
                        </div>
                      </div>
                      <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
                        <button onClick={guardarEntrada} disabled={guardando} style={primaryBtn}>
                          {guardando ? "Guardando…" : editandoId ? "Guardar cambios" : "Añadir entrada"}
                        </button>
                        {editandoId && (
                          <button onClick={() => { setEditandoId(null); setForm(EMPTY_FORM); }} style={ghostBtn}>Cancelar</button>
                        )}
                      </div>
                    </div>
                  )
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
  );
}

function PermisosPanel({
  roles, permVer, permEditar, onToggleVer, onToggleEditar,
  festivos, nuevoFestivo, setNuevoFestivo, onAddFestivo, onRemoveFestivo, fmtFestivo,
  onGuardar, onCancelar, guardando,
}) {
  const [anioSel, setAnioSel] = useState(() => new Date().getFullYear());
  const festivosDelAnio = festivos
    .filter((f) => f.startsWith(`${anioSel}-`))
    .sort();
  const handleAddFestivo = () => {
    const y = Number((nuevoFestivo || "").slice(0, 4));
    onAddFestivo();
    if (y) setAnioSel(y);
  };
  return (
    <div>
      <div style={{ fontWeight: 900, color: "#0f172a", fontSize: 16, marginBottom: 6 }}>Permisos y festivos</div>
      <div style={{ fontSize: 12.5, color: "#64748b", marginBottom: 16 }}>
        Define qué roles pueden <strong>ver</strong> y <strong>editar</strong> el calendario (el administrador siempre puede),
        y los <strong>festivos</strong> en los que no se podrán fijar entradas. Los fines de semana se bloquean siempre.
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", gap: 30 }}>
        {/* Roles */}
        <div style={{ flex: "1 1 320px", minWidth: 280 }}>
          <div style={{ fontWeight: 900, color: "#0f172a", marginBottom: 8 }}>Roles</div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 70px 70px", gap: 8, alignItems: "center" }}>
            <div />
            <div style={{ textAlign: "center", fontWeight: 900, fontSize: 12, color: "#0f766e" }}>Ver</div>
            <div style={{ textAlign: "center", fontWeight: 900, fontSize: 12, color: "#b45309" }}>Editar</div>
            {roles.map((rol) => {
              const esAdmin = rol === "admin";
              return (
                <React.Fragment key={rol}>
                  <div style={{ fontWeight: 800, color: "#0f172a", fontSize: 13 }}>{ROLE_LABELS[rol] || rol}</div>
                  <div style={{ textAlign: "center" }}>
                    <input type="checkbox" checked={esAdmin || permVer.includes(rol)} disabled={esAdmin} onChange={() => onToggleVer(rol)} style={{ width: 18, height: 18 }} />
                  </div>
                  <div style={{ textAlign: "center" }}>
                    <input type="checkbox" checked={esAdmin || permEditar.includes(rol)} disabled={esAdmin} onChange={() => onToggleEditar(rol)} style={{ width: 18, height: 18 }} />
                  </div>
                </React.Fragment>
              );
            })}
          </div>
        </div>

        {/* Festivos */}
        <div style={{ flex: "1 1 280px", minWidth: 260 }}>
          <div style={{ fontWeight: 900, color: "#0f172a", marginBottom: 8 }}>Festivos</div>
          <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
            <input type="date" value={nuevoFestivo} onChange={(e) => setNuevoFestivo(e.target.value)} style={{ ...input, marginBottom: 0 }} />
            <button onClick={handleAddFestivo} style={primaryBtn}>Añadir</button>
          </div>

          {/* Navegador por año */}
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, marginBottom: 10 }}>
            <button type="button" onClick={() => setAnioSel((y) => y - 1)} style={navBtnSm} title="Año anterior" aria-label="Año anterior">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden><path d="M15 6l-6 6 6 6" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg>
            </button>
            <div style={{ fontWeight: 900, color: "#0f172a", fontSize: 15 }}>
              {anioSel} <span style={{ fontWeight: 700, color: "#64748b", fontSize: 12.5 }}>({festivosDelAnio.length})</span>
            </div>
            <button type="button" onClick={() => setAnioSel((y) => y + 1)} style={navBtnSm} title="Año siguiente" aria-label="Año siguiente">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden><path d="M9 6l6 6-6 6" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg>
            </button>
          </div>

          {festivosDelAnio.length === 0 ? (
            <div style={{ color: "#94a3b8", fontWeight: 700, fontSize: 13 }}>Sin festivos en {anioSel}.</div>
          ) : (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
              {festivosDelAnio.map((f) => (
                <span key={f} style={chipFestivo}>
                  {fmtFestivo(f)}
                  <button onClick={() => onRemoveFestivo(f)} style={chipX} title="Quitar">✕</button>
                </span>
              ))}
            </div>
          )}
        </div>
      </div>

      <div style={{ display: "flex", gap: 8, marginTop: 24, justifyContent: "flex-end" }}>
        <button onClick={onCancelar} style={ghostBtn}>Cancelar</button>
        <button onClick={onGuardar} disabled={guardando} style={primaryBtn}>
          {guardando ? "Guardando…" : "Guardar cambios"}
        </button>
      </div>
    </div>
  );
}

// ---------------- estilos ----------------
const tarjeta = {
  background: "#fff", borderRadius: 18, border: "1px solid rgba(15,23,42,0.08)",
  boxShadow: "0 10px 30px rgba(2,6,23,0.05)", padding: 20,
};
const cabecera = {
  display: "flex", alignItems: "center", justifyContent: "space-between",
  gap: 12, flexWrap: "wrap", marginBottom: 18,
};
const navMes = { display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 14, gap: 12 };
const navBtn = {
  width: 38, height: 38, borderRadius: 10, border: "1px solid rgba(15,23,42,0.15)",
  background: "#fff", color: "#0f766e", cursor: "pointer", padding: 0,
  display: "inline-flex", alignItems: "center", justifyContent: "center",
};
const grid7 = { display: "grid", gridTemplateColumns: "repeat(7, 1fr)", gap: 6 };
const cabeceraDia = { textAlign: "center", fontWeight: 900, fontSize: 12, padding: "4px 0" };
const celdaDia = (otroMes, hoy, sel, noLab) => ({
  position: "relative", minHeight: 58, borderRadius: 10,
  border: sel ? "2px solid #0f766e" : hoy ? "1px solid #0f766e" : "1px solid rgba(15,23,42,0.10)",
  background: sel
    ? "rgba(15,118,110,0.12)"
    : noLab && !otroMes
    ? "rgba(180,83,9,0.07)"
    : otroMes
    ? "rgba(148,163,184,0.08)"
    : "#fff",
  color: otroMes ? "#cbd5e1" : noLab ? "#b45309" : "#0f172a",
  fontWeight: 800, fontSize: 14, cursor: "pointer",
  display: "flex", alignItems: "flex-start", justifyContent: "flex-start",
  padding: "6px 8px",
});
const marcaNoLab = {
  position: "absolute", bottom: 4, left: 8, fontSize: 11, fontWeight: 900, color: "#b45309", opacity: 0.6,
};
const puntoEventos = {
  position: "absolute", top: 4, right: 4, minWidth: 18, height: 18, padding: "0 4px",
  borderRadius: 9, background: "#0f766e", color: "#fff", fontSize: 10.5, fontWeight: 900,
  display: "flex", alignItems: "center", justifyContent: "center",
};
const leyenda = { display: "inline-block", width: 14, height: 14, borderRadius: 4, marginRight: 5, verticalAlign: "-2px" };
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
  fontWeight: 900, fontSize: 13, cursor: "pointer", whiteSpace: "nowrap",
};
const ghostBtn = {
  padding: "9px 14px", borderRadius: 10, border: "1px solid rgba(15,23,42,0.15)",
  background: "#fff", color: "#334155", fontWeight: 800, fontSize: 13, cursor: "pointer",
};
const miniBtn = { width: 30, height: 28, borderRadius: 8, border: "1px solid rgba(15,118,110,0.30)", background: "rgba(15,118,110,0.06)", cursor: "pointer", display: "inline-flex", alignItems: "center", justifyContent: "center", padding: 0 };
const miniBtnDanger = { width: 30, height: 28, borderRadius: 8, border: "1px solid rgba(220,38,38,0.30)", background: "rgba(220,38,38,0.06)", cursor: "pointer", display: "inline-flex", alignItems: "center", justifyContent: "center", padding: 0 };
const navBtnSm = {
  width: 32, height: 32, borderRadius: 8, border: "1px solid rgba(15,23,42,0.15)",
  background: "#fff", color: "#0f766e", cursor: "pointer", padding: 0,
  display: "inline-flex", alignItems: "center", justifyContent: "center",
};
const chipFestivo = {
  display: "inline-flex", alignItems: "center", gap: 6, padding: "6px 10px", borderRadius: 999,
  background: "rgba(180,83,9,0.10)", border: "1px solid rgba(180,83,9,0.30)", color: "#92400e",
  fontWeight: 800, fontSize: 12.5,
};
const chipX = { border: "none", background: "transparent", color: "#92400e", fontWeight: 900, cursor: "pointer", fontSize: 13, lineHeight: 1 };
const errorBox = {
  marginBottom: 16, padding: "10px 14px", borderRadius: 10,
  background: "rgba(220,38,38,0.08)", border: "1px solid rgba(220,38,38,0.25)",
  color: "#991b1b", fontWeight: 800, fontSize: 13,
};
