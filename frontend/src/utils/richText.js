// Formato en línea seguro para el mensaje del aviso: el texto se guarda como
// texto plano con marcadores ligeros y se convierte en segmentos. El render
// usa elementos de React (nunca HTML), por lo que no hay riesgo de XSS.
//
//   **texto**  -> negrita
//   __texto__  -> subrayado
//   se pueden combinar (p. ej. **__texto__**)
//
// `tokenizeRich` es puro (no usa React) para poder testearlo. Devuelve una
// lista de segmentos { text, bold, underline }.

export const BOLD_MARK = "**";
export const UNDERLINE_MARK = "__";

export function tokenizeRich(text) {
  const str = String(text ?? "");
  const segs = [];
  let buf = "";
  let bold = false;
  let underline = false;

  const flush = () => {
    if (buf) {
      segs.push({ text: buf, bold, underline });
      buf = "";
    }
  };

  for (let i = 0; i < str.length; i++) {
    const two = str.slice(i, i + 2);
    if (two === BOLD_MARK) {
      flush();
      bold = !bold;
      i++; // salta el segundo carácter del marcador
      continue;
    }
    if (two === UNDERLINE_MARK) {
      flush();
      underline = !underline;
      i++;
      continue;
    }
    buf += str[i];
  }
  flush();
  return segs;
}

// Envuelve el rango [start, end) de `text` con el marcador dado (para la barra
// de formato del panel de administración). Devuelve { text, selStart, selEnd }
// con la nueva posición de selección.
export function wrapSelection(text, start, end, mark) {
  const s = Math.max(0, Math.min(start, text.length));
  const e = Math.max(s, Math.min(end, text.length));
  const before = text.slice(0, s);
  const sel = text.slice(s, e) || "texto";
  const after = text.slice(e);
  const nuevo = `${before}${mark}${sel}${mark}${after}`;
  return {
    text: nuevo,
    selStart: s + mark.length,
    selEnd: s + mark.length + sel.length,
  };
}
