import React, { useEffect, useRef, useCallback } from "react";
import { tokenizeRich } from "../../utils/richText";
import { aplicarTokenDias } from "../../utils/maintenanceNotice";

// Convierte el mensaje (texto plano con marcadores **/__) en nodos de React.
// Como son elementos de React, el texto siempre va escapado: no hay XSS.
function renderMensaje(mensaje) {
  return tokenizeRich(mensaje).map((seg, i) => {
    let node = seg.text;
    if (seg.underline) node = <u key={`u${i}`}>{node}</u>;
    if (seg.bold) node = <strong key={`b${i}`}>{node}</strong>;
    return <React.Fragment key={i}>{node}</React.Fragment>;
  });
}

// Modal accesible (WCAG 2.2 AA) del aviso de mantenimiento/contrato.
// - role="dialog" + aria-modal, etiquetado por título y descrito por el mensaje.
// - Gestión de foco: enfoca el botón al abrir, atrapa el Tab dentro del modal y
//   devuelve el foco al elemento previo al cerrar. Esc = confirmar.
// - Icono de advertencia ámbar, fecha límite resaltada, responsive, botón y pie.
//
// Props:
//   titulo, mensaje, fechaLimiteTexto, footer: contenido a mostrar.
//   onAcknowledge(): se llama al confirmar (botón, Esc o backdrop).
//   preview (bool): muestra una etiqueta "Vista previa" (panel de admin).
const ALIGNS = ["left", "center", "right", "justify"];

export default function MaintenanceNoticeModal({
  titulo,
  mensaje,
  fechaLimiteTexto,
  footer,
  align = "left",
  dias = null,
  onAcknowledge,
  preview = false,
}) {
  const textAlign = ALIGNS.includes(align) ? align : "left";
  const mensajeEstilo = { ...mensajeStyle, textAlign };
  const tituloFinal = aplicarTokenDias(titulo, dias);
  const mensajeFinal = aplicarTokenDias(mensaje, dias);
  const dialogRef = useRef(null);
  const btnRef = useRef(null);
  const prevFocusRef = useRef(null);

  const close = useCallback(() => {
    if (typeof onAcknowledge === "function") onAcknowledge();
  }, [onAcknowledge]);

  useEffect(() => {
    prevFocusRef.current = document.activeElement;
    // Enfoca el botón principal al abrir.
    const t = setTimeout(() => {
      if (btnRef.current) btnRef.current.focus();
    }, 0);

    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        close();
        return;
      }
      if (e.key === "Tab") {
        // Atrapa el foco dentro del modal.
        const root = dialogRef.current;
        if (!root) return;
        const focusables = root.querySelectorAll(
          'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
        );
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    document.addEventListener("keydown", onKeyDown);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    return () => {
      clearTimeout(t);
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = prevOverflow;
      // Devuelve el foco al elemento previo.
      if (prevFocusRef.current && typeof prevFocusRef.current.focus === "function") {
        prevFocusRef.current.focus();
      }
    };
  }, [close]);

  return (
    <div
      style={backdrop}
      onClick={close}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="mn-titulo"
        aria-describedby="mn-mensaje"
        onClick={(e) => e.stopPropagation()}
        style={panel}
      >
        {preview && (
          <div style={previewTag}>Vista previa</div>
        )}

        {/* Icono de advertencia ámbar */}
        <div style={iconWrap} aria-hidden="true">
          <svg width="30" height="30" viewBox="0 0 24 24" fill="none">
            <path
              d="M12 3.2 1.8 20.4a1.2 1.2 0 0 0 1.04 1.8h18.32a1.2 1.2 0 0 0 1.04-1.8L12 3.2z"
              fill="#f59e0b"
            />
            <path d="M12 9.2v5" stroke="#78350f" strokeWidth="1.9" strokeLinecap="round" />
            <circle cx="12" cy="17.6" r="1.25" fill="#78350f" />
          </svg>
        </div>

        <h2 id="mn-titulo" style={tituloStyle}>{tituloFinal}</h2>

        <div id="mn-mensaje" style={mensajeEstilo}>{renderMensaje(mensajeFinal)}</div>

        {fechaLimiteTexto ? (
          <div style={deadlineBox} role="note">
            <span style={deadlineLabel}>Fecha límite de renovación:</span>{" "}
            <span style={deadlineValue}>{fechaLimiteTexto}</span>
          </div>
        ) : null}

        <button ref={btnRef} type="button" onClick={close} style={primaryBtn}>
          Entendido, continuar a la aplicación
        </button>

        {footer ? <div style={footerStyle}>{footer}</div> : null}
      </div>
    </div>
  );
}

// ---------------- estilos ----------------
const backdrop = {
  position: "fixed", inset: 0, background: "rgba(15,23,42,0.60)",
  display: "flex", alignItems: "center", justifyContent: "center",
  padding: "5vh 16px", zIndex: 2000, overflowY: "auto",
};
const panel = {
  width: "min(560px, 100%)", background: "#ffffff", borderRadius: 18,
  boxShadow: "0 24px 60px rgba(2,6,23,0.35)", border: "1px solid rgba(15,23,42,0.08)",
  padding: "28px 26px 22px", textAlign: "center", position: "relative",
  maxHeight: "90vh", overflowY: "auto",
};
const previewTag = {
  position: "absolute", top: 12, left: 12, fontSize: 11, fontWeight: 900,
  color: "#3730a3", background: "rgba(99,102,241,0.14)",
  border: "1px solid rgba(99,102,241,0.30)", borderRadius: 999, padding: "3px 10px",
};
const iconWrap = {
  width: 60, height: 60, borderRadius: "50%", margin: "4px auto 14px",
  background: "rgba(245,158,11,0.14)", border: "1px solid rgba(245,158,11,0.35)",
  display: "flex", alignItems: "center", justifyContent: "center",
};
const tituloStyle = {
  margin: "0 0 12px", fontSize: 21, fontWeight: 900, color: "#0f172a", lineHeight: 1.25,
};
const mensajeStyle = {
  fontSize: 14.5, lineHeight: 1.65, color: "#334155", fontWeight: 500,
  whiteSpace: "pre-line", marginBottom: 16, textAlign: "left",
};
const deadlineBox = {
  background: "rgba(245,158,11,0.12)", border: "1px solid rgba(245,158,11,0.40)",
  borderRadius: 12, padding: "12px 14px", marginBottom: 20,
};
const deadlineLabel = { fontSize: 13.5, fontWeight: 800, color: "#92400e" };
const deadlineValue = { fontSize: 16, fontWeight: 900, color: "#78350f" };
const primaryBtn = {
  width: "100%", padding: "13px 18px", borderRadius: 12, border: "none",
  background: "linear-gradient(135deg, #0f5132 0%, #166534 100%)", color: "#fff",
  fontWeight: 900, fontSize: 15, cursor: "pointer",
};
const footerStyle = {
  marginTop: 16, fontSize: 12, fontWeight: 700, color: "#94a3b8",
  borderTop: "1px solid rgba(15,23,42,0.08)", paddingTop: 12,
};
