import React, { useEffect, useRef, useState } from "react";
import { getMaintenanceConfig, updateMaintenanceConfig } from "../../api/api";
import { wrapSelection, BOLD_MARK, UNDERLINE_MARK } from "../../utils/richText";
import { diasHasta } from "../../utils/maintenanceNotice";
import MaintenanceNoticeModal from "./MaintenanceNoticeModal";

// Sección "Mantenimiento" del panel de administración: configura el aviso de
// expiración del contrato sin tocar código ni redesplegar. Solo admin (la
// página que la monta ya es admin; el backend lo exige de nuevo).

const MODO_LABELS = {
  DISABLED: "Desactivado (nadie lo ve)",
  ADMIN_ONLY: "Solo administradores",
  ALL_USERS: "Todos los usuarios",
};
const FREC_LABELS = {
  EVERY_LOGIN: "Una vez por inicio de sesión",
  ONCE_PER_DAY: "Una vez al día",
  EVERY_ENTRY: "Cada vez que entran en la app",
};
const ALIGN_LABELS = {
  left: "Izquierda",
  center: "Centrado",
  right: "Derecha",
  justify: "Justificado (completo)",
};
const MESES = [
  "enero", "febrero", "marzo", "abril", "mayo", "junio",
  "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
];
function fechaES(iso) {
  if (!iso) return "";
  const [y, m, d] = String(iso).split("-").map(Number);
  if (!y || !m || !d) return "";
  return `${d} de ${MESES[m - 1]} de ${y}`;
}

const EMPTY = {
  visibility_mode: "ADMIN_ONLY",
  titulo: "",
  mensaje: "",
  fecha_limite: "",
  footer: "",
  frecuencia: "EVERY_LOGIN",
  align: "left",
};

export default function MaintenanceNoticeAdmin({ onMessage }) {
  const [form, setForm] = useState(EMPTY);
  const taRef = useRef(null);
  const [cargando, setCargando] = useState(true);
  const [guardando, setGuardando] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(false);

  useEffect(() => {
    let vivo = true;
    getMaintenanceConfig()
      .then((c) => {
        if (!vivo) return;
        setForm({
          visibility_mode: c.visibility_mode || "ADMIN_ONLY",
          titulo: c.titulo || "",
          mensaje: c.mensaje || "",
          fecha_limite: c.fecha_limite || "",
          footer: c.footer || "",
          frecuencia: c.frecuencia || "EVERY_LOGIN",
          align: c.align || "left",
        });
      })
      .catch((e) => vivo && setError(e?.response?.data?.detail || "No se pudo cargar la configuración."))
      .finally(() => vivo && setCargando(false));
    return () => { vivo = false; };
  }, []);

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));

  // Envuelve el texto seleccionado del mensaje con un marcador (**/__).
  const aplicarMarca = (mark) => {
    const ta = taRef.current;
    const start = ta ? ta.selectionStart : (form.mensaje || "").length;
    const end = ta ? ta.selectionEnd : (form.mensaje || "").length;
    const res = wrapSelection(form.mensaje || "", start, end, mark);
    set("mensaje", res.text);
    // Restaura el foco y la selección sobre el texto envuelto.
    setTimeout(() => {
      if (ta) {
        ta.focus();
        ta.setSelectionRange(res.selStart, res.selEnd);
      }
    }, 0);
  };

  // Inserta el token {dias} en la posición del cursor.
  const insertarDias = () => {
    const ta = taRef.current;
    const txt = form.mensaje || "";
    const start = ta ? ta.selectionStart : txt.length;
    const end = ta ? ta.selectionEnd : txt.length;
    const token = "{dias}";
    const nuevo = txt.slice(0, start) + token + txt.slice(end);
    set("mensaje", nuevo);
    setTimeout(() => {
      if (ta) {
        ta.focus();
        const pos = start + token.length;
        ta.setSelectionRange(pos, pos);
      }
    }, 0);
  };

  const guardar = async () => {
    setError("");
    if (!form.titulo.trim()) { setError("El título es obligatorio."); return; }
    if (!form.mensaje.trim()) { setError("El mensaje es obligatorio."); return; }
    setGuardando(true);
    try {
      const res = await updateMaintenanceConfig({
        visibility_mode: form.visibility_mode,
        titulo: form.titulo,
        mensaje: form.mensaje,
        footer: form.footer,
        frecuencia: form.frecuencia,
        align: form.align,
        fecha_limite: form.fecha_limite || null,
      });
      // El backend saneó/normalizó: reflejamos el resultado.
      setForm((f) => ({
        ...f,
        visibility_mode: res.visibility_mode,
        titulo: res.titulo,
        mensaje: res.mensaje,
        footer: res.footer,
        frecuencia: res.frecuencia,
        align: res.align || "left",
        fecha_limite: res.fecha_limite || "",
      }));
      if (onMessage) onMessage("Aviso de mantenimiento guardado.");
    } catch (e) {
      setError(e?.response?.data?.detail || "No se pudo guardar la configuración.");
    } finally {
      setGuardando(false);
    }
  };

  return (
    <div style={card}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 16, flexWrap: "wrap" }}>
        <div>
          <div style={{ fontWeight: 900, color: "#0f172a", fontSize: 16 }}>🛠️ Mantenimiento</div>
          <div style={{ color: "#64748b", fontWeight: 600, fontSize: 13, marginTop: 2 }}>
            Aviso de expiración del contrato de soporte. Los cambios se aplican sin redesplegar.
          </div>
        </div>
        <button type="button" onClick={() => setPreview(true)} style={btnSecondary} disabled={cargando}>
          👁 Previsualizar aviso
        </button>
      </div>

      {error && <div style={errorBox}>⚠ {error}</div>}

      {cargando ? (
        <div style={{ color: "#64748b", fontWeight: 700, marginTop: 14 }}>Cargando…</div>
      ) : (
        <div style={{ marginTop: 14, display: "grid", gap: 14 }}>
          <div style={grid2}>
            <Campo label="Modo de visibilidad">
              <select value={form.visibility_mode} onChange={(e) => set("visibility_mode", e.target.value)} style={input}>
                {Object.keys(MODO_LABELS).map((k) => <option key={k} value={k}>{MODO_LABELS[k]}</option>)}
              </select>
            </Campo>
            <Campo label="Frecuencia de aparición">
              <select value={form.frecuencia} onChange={(e) => set("frecuencia", e.target.value)} style={input}>
                {Object.keys(FREC_LABELS).map((k) => <option key={k} value={k}>{FREC_LABELS[k]}</option>)}
              </select>
            </Campo>
          </div>

          <Campo label="Título del aviso">
            <input value={form.titulo} onChange={(e) => set("titulo", e.target.value)} style={input} maxLength={200} />
            <div style={{ fontSize: 11.5, color: "#94a3b8", fontWeight: 700, marginTop: 4 }}>
              Puedes usar {"{dias}"} también aquí (se sustituye por los días restantes).
            </div>
          </Campo>

          <Campo label="Mensaje">
            <div style={{ display: "flex", gap: 8, marginBottom: 6, flexWrap: "wrap", alignItems: "center" }}>
              <button type="button" onClick={() => aplicarMarca(BOLD_MARK)} style={toolBtn} title="Negrita en el texto seleccionado">
                <span style={{ fontWeight: 900 }}>N</span> Negrita
              </button>
              <button type="button" onClick={() => aplicarMarca(UNDERLINE_MARK)} style={toolBtn} title="Subrayado en el texto seleccionado">
                <span style={{ textDecoration: "underline", fontWeight: 800 }}>S</span> Subrayado
              </button>
              <button type="button" onClick={insertarDias} style={toolBtn} title="Inserta el contador de días que faltan hasta la fecha límite">
                🗓 Días restantes
              </button>
              <span style={{ fontSize: 11.5, color: "#94a3b8", fontWeight: 700 }}>
                {"**negrita**"} · {"__subrayado__"} · {"{dias}"} = días que faltan
              </span>
            </div>
            <textarea
              ref={taRef}
              value={form.mensaje}
              onChange={(e) => set("mensaje", e.target.value)}
              rows={5}
              style={{ ...input, resize: "vertical", textAlign: form.align, fontFamily: "ui-monospace, Menlo, Consolas, monospace", fontSize: 13 }}
              maxLength={4000}
            />
          </Campo>

          <Campo label="Alineación del texto del mensaje">
            <select value={form.align} onChange={(e) => set("align", e.target.value)} style={{ ...input, maxWidth: 320 }}>
              {Object.keys(ALIGN_LABELS).map((k) => <option key={k} value={k}>{ALIGN_LABELS[k]}</option>)}
            </select>
          </Campo>

          <div style={grid2}>
            <Campo label="Fecha límite de renovación">
              <input type="date" value={form.fecha_limite || ""} onChange={(e) => set("fecha_limite", e.target.value)} style={input} />
            </Campo>
            <Campo label="Texto del pie">
              <input value={form.footer} onChange={(e) => set("footer", e.target.value)} style={input} maxLength={300} />
            </Campo>
          </div>

          <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", flexWrap: "wrap" }}>
            <button type="button" onClick={() => setPreview(true)} style={btnSecondary}>Previsualizar</button>
            <button type="button" onClick={guardar} disabled={guardando} style={{ ...btnPrimary, opacity: guardando ? 0.6 : 1 }}>
              {guardando ? "Guardando…" : "Guardar cambios"}
            </button>
          </div>
        </div>
      )}

      {preview && (
        <MaintenanceNoticeModal
          preview
          titulo={form.titulo || "Aviso importante de servicio"}
          mensaje={form.mensaje}
          fechaLimiteTexto={fechaES(form.fecha_limite)}
          footer={form.footer}
          align={form.align}
          dias={diasHasta(form.fecha_limite)}
          onAcknowledge={() => setPreview(false)}
        />
      )}
    </div>
  );
}

function Campo({ label, children }) {
  return (
    <label style={{ display: "block" }}>
      <div style={{ fontSize: 12.5, fontWeight: 800, color: "#475569", marginBottom: 5 }}>{label}</div>
      {children}
    </label>
  );
}

const card = {
  marginTop: 18, padding: "16px 18px", borderRadius: 14,
  border: "1px solid rgba(15,23,42,0.10)", background: "#f8fafc",
};
const grid2 = { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 14 };
const input = {
  width: "100%", padding: "9px 11px", borderRadius: 10, border: "1px solid #d6d3d1",
  outline: "none", fontWeight: 700, color: "#0f172a", background: "#fff",
  boxSizing: "border-box", fontSize: 13.5, fontFamily: "inherit",
};
const btnPrimary = {
  padding: "10px 16px", background: "#0f5132", color: "#fff", border: 0,
  borderRadius: 10, fontWeight: 800, cursor: "pointer",
};
const btnSecondary = {
  padding: "10px 16px", background: "#fff", color: "#44403c",
  border: "1px solid #d6d3d1", borderRadius: 10, fontWeight: 700, cursor: "pointer",
};
const toolBtn = {
  display: "inline-flex", alignItems: "center", gap: 6, padding: "6px 12px",
  borderRadius: 8, border: "1px solid #d6d3d1", background: "#fff",
  color: "#0f172a", fontWeight: 700, fontSize: 12.5, cursor: "pointer",
};
const errorBox = {
  marginTop: 12, padding: "10px 14px", borderRadius: 10,
  background: "#fee2e2", border: "1px solid #dc2626", color: "#991b1b",
  fontWeight: 800, fontSize: 13,
};
