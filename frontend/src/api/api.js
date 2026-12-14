import axios from "axios";

const API_BASE_URL = import.meta.env.VITE_API_URL;
const TOKEN_KEY = "token";

const api = axios.create({
  baseURL: API_BASE_URL,
});

// ---------------- TOKEN ----------------

export const getStoredToken = () => localStorage.getItem(TOKEN_KEY);

export const setStoredToken = (token) => {
  if (token) localStorage.setItem(TOKEN_KEY, token);
};

export const clearStoredToken = () => {
  localStorage.removeItem(TOKEN_KEY);
};

// ---------------- INTERCEPTOR ----------------

api.interceptors.request.use((config) => {
  const token = getStoredToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

// Si el backend responde 401 (token caducado/ inválido) en cualquier llamada
// con sesión activa, limpiamos la sesión y mandamos al login con un aviso, en
// vez de fallar silenciosamente en segundo plano.
api.interceptors.response.use(
  (response) => {
    // Tras cualquier acción que MODIFIQUE datos (POST/PUT/PATCH/DELETE) avisamos
    // a la app para que refresque los badges del menú sin cambiar de pantalla.
    try {
      const method = String(response?.config?.method || "get").toLowerCase();
      if (method !== "get" && typeof window !== "undefined") {
        window.dispatchEvent(new Event("vivero:data-changed"));
      }
    } catch { /* noop */ }
    return response;
  },
  (error) => {
    const status = error?.response?.status;
    const url = String(error?.config?.url || "");
    const esLogin = url.includes("/auth/login");
    if (status === 401 && !esLogin && getStoredToken()) {
      clearStoredToken();
      try { localStorage.removeItem("user"); } catch { /* noop */ }
      try { sessionStorage.setItem("session_expired", "1"); } catch { /* noop */ }
      if (!window.location.pathname.toLowerCase().includes("/login")) {
        window.location.assign("/login");
      }
    }
    return Promise.reject(error);
  }
);

// ---------------- AUTH ----------------

export const login = async (payloadOrUsername, maybePassword) => {
  const payload =
    typeof payloadOrUsername === "string"
      ? {
          username: payloadOrUsername,
          password: maybePassword || "",
        }
      : {
          username: payloadOrUsername?.username || "",
          password: payloadOrUsername?.password || "",
        };

  const { data } = await api.post("/auth/login", payload, {
    headers: { "Content-Type": "application/json" },
  });

  if (data?.access_token) {
    setStoredToken(data.access_token);
  }

  return data;
};

export const authLogin = login;

export const getMe = async () => {
  const { data } = await api.get("/auth/me");
  return data;
};

// Agregados para los gadgets del panel de control (productos más demandados,
// destinos más frecuentes y tiempo medio de aprobación).
export const getDashboardEstadisticas = async () => {
  const { data } = await api.get("/dashboard/estadisticas");
  return data;
};

// ---------------- PRODUCTOS ----------------

export const getProductos = async () => {
  const { data } = await api.get("/productos");
  return data;
};

export const updateProductoInterno = async (productoId, esInterno) => {
  const { data } = await api.patch(`/productos/${productoId}/es-interno`, {
    es_interno: !!esInterno,
  });
  return data;
};

export const createProducto = async (payload) => {
  const { data } = await api.post("/productos", payload);
  return data;
};

export const updateProducto = async (productoId, payload) => {
  const { data } = await api.put(`/productos/${productoId}`, payload);
  return data;
};

export const deleteProducto = async (productoId, { force = false } = {}) => {
  const { data } = await api.delete(`/productos/${productoId}${force ? "?force=true" : ""}`);
  return data;
};

export const importarProductos = async (file) => {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/productos/import", form);
  return data;
};

// ---------------- MOVIMIENTOS ----------------

// Ficha de producto: distribución por zona/tamaño + movimientos del producto.
export const getFichaProducto = async (productoId) => {
  const { data } = await api.get(`/productos/${productoId}/ficha`);
  return data;
};

// ---------------- PEDIDOS CON FICHA / TRATAMIENTO ----------------

// opts: { items:[{producto_id, tamano?, cantidad, matriculas?, ...destino}],
//         nota, tratamiento_interno, distrito_destino, barrio_destino, direccion_destino }
// fichas: [File, ...] una por cada línea FITOSANITARIA, en el mismo orden.
export const crearPedidoConFichas = async (opts, fichas = []) => {
  const form = new FormData();
  form.append("payload", JSON.stringify(opts));
  fichas.forEach((f) => form.append("fichas", f));
  const { data } = await api.post("/pedidos/con-fichas", form);
  return data;
};

// Aplica un tratamiento interno (pedido destinado al vivero): descuenta stock.
export const aplicarPedido = async (id) => {
  const { data } = await api.post(`/pedidos/${id}/aplicar`);
  return data;
};

// Abre la ficha de tratamiento adjunta a una línea de pedido en pestaña nueva.
export const verFichaPedido = async (itemId) => {
  const resp = await api.get(`/pedidos/items/${itemId}/ficha`, { responseType: "blob" });
  const type = resp.data?.type || "application/octet-stream";
  const url = window.URL.createObjectURL(new Blob([resp.data], { type }));
  window.open(url, "_blank");
  setTimeout(() => window.URL.revokeObjectURL(url), 60000);
};

export const getMovimientos = async () => {
  const { data } = await api.get("/movimientos");
  return data;
};

export const createMovimiento = async (payload) => {
  // Las entradas al vivero con tamaño semillero llevan una ficha de propagación
  // adjunta en `__ficha` (File). En ese caso va por el endpoint multipart.
  const ficha = payload?.__ficha || null;
  const { __ficha, ...rest } = payload || {};
  const normalizedPayload = {
    ...rest,
    // 🔥 CLAVE PARA UUID (no rompe nada existente)
    uuid_lote: rest?.uuid_lote || null,
  };

  if (ficha) {
    const form = new FormData();
    form.append("payload", JSON.stringify(normalizedPayload));
    form.append("ficha", ficha);
    const { data } = await api.post("/movimientos/con-ficha", form);
    return data;
  }

  const { data } = await api.post("/movimientos", normalizedPayload);
  return data;
};

// Adjunta (solo admin) la ficha de propagación a una entrada al vivero con
// tamaño semillero YA registrada.
export const adjuntarFichaPropagacion = async (movId, file) => {
  const form = new FormData();
  form.append("ficha", file);
  const { data } = await api.post(`/movimientos/${movId}/ficha-propagacion`, form);
  return data;
};

// Abre la ficha de propagación adjunta a un movimiento en una pestaña nueva.
export const verFichaMovimiento = async (movId) => {
  const resp = await api.get(`/movimientos/${movId}/ficha`, { responseType: "blob" });
  const type = resp.data?.type || "application/octet-stream";
  const url = window.URL.createObjectURL(new Blob([resp.data], { type }));
  window.open(url, "_blank");
  setTimeout(() => window.URL.revokeObjectURL(url), 60000);
};

// Devolución de material de un pedido ya servido (la empresa externa reintegra
// lo que le sobró). payload = { lineas: [{ pedido_item_id, cantidad,
// zona_destino, fecha_disponibilidad? }], nota? }.
export const devolverPedido = async (pedidoId, payload) => {
  const { data } = await api.post(`/pedidos/${pedidoId}/devoluciones`, payload);
  return data;
};

// Flujo del proveedor (reposición): marcar "leído" al abrir el detalle, y
// "aceptar" con fecha estimada de entrega (obligatoria, formato YYYY-MM-DD).
export const marcarPedidoLeido = async (pedidoId) => {
  const { data } = await api.post(`/pedidos/${pedidoId}/leido`, {});
  return data;
};

export const aceptarPedido = async (pedidoId, fechaEstimadaEntrega, comentario) => {
  const { data } = await api.post(`/pedidos/${pedidoId}/aceptar`, {
    fecha_estimada_entrega: fechaEstimadaEntrega,
    comentario: comentario || null,
  });
  return data;
};

// ---------------- ZONAS ----------------

export const getZonaItems = async (zonaId) => {
  const { data } = await api.get(`/zonas/${encodeURIComponent(zonaId)}/items`);
  return data;
};

// Marca/desmarca como internos TODOS los productos con stock en la zona (admin).
export const marcarZonaInterna = async (zonaId, interno) => {
  const { data } = await api.post(
    `/zonas/${encodeURIComponent(zonaId)}/marcar-interna`,
    { interno: !!interno }
  );
  return data;
};

// ---------------- PEDIDOS ----------------

export const getPedidos = async () => {
  const { data } = await api.get("/pedidos");
  return data;
};

export const createPedido = async (payload) => {
  const { data } = await api.post("/pedidos", payload);
  return data;
};

export const createPedidoReposicion = async ({ producto_id, tamano, cantidad, nota }) => {
  const { data } = await api.post("/pedidos", {
    tipo: "reposicion",
    items: [{ producto_id, tamano, cantidad }],
    nota: nota || null,
  });
  return data;
};

export const updatePedido = async (id, payload) => {
  const { data } = await api.put(`/pedidos/${id}`, payload);
  return data;
};

export const cancelarPedido = async (id) => {
  const { data } = await api.post(`/pedidos/${id}/cancelar`);
  return data;
};

// Elimina por completo un pedido y sus dependencias. Solo administrador.
export const eliminarPedido = async (id) => {
  const { data } = await api.delete(`/pedidos/${id}`);
  return data;
};

export const aprobarPedido = async (id, payload = {}) => {
  const { data } = await api.post(`/pedidos/${id}/aprobar`, payload);
  return data;
};

export const denegarPedido = async (id, payload = {}) => {
  const { data } = await api.post(`/pedidos/${id}/denegar`, payload);
  return data;
};

// Reabrir (solo admin) un pedido denegado/cancelado/caducado → vuelve a RESERVA.
export const reabrirPedido = async (id) => {
  const { data } = await api.post(`/pedidos/${id}/reabrir`);
  return data;
};

export const revertirServidoPedido = async (id) => {
  const { data } = await api.post(`/pedidos/${id}/revertir-servido`);
  return data;
};

// Atomic per-item decision: payload = { approved_item_ids, denied_item_ids,
// motivo_denegacion? }.  The union of both id lists must cover ALL items
// currently in RESERVA — the backend rejects partial decisions.
export const decidirPedido = async (id, payload) => {
  const { data } = await api.post(`/pedidos/${id}/decidir`, payload);
  return data;
};

// ---------------- MODIFICACIONES DE PEDIDO ----------------

// Solicita una modificación de un pedido aprobado. payload = { nota?, cambios: [
//   { tipo: "add"|"update"|"remove", pedido_item_id?, producto_id, tamano, cantidad_propuesta } ] }
export const solicitarModificacionPedido = async (pedidoId, payload) => {
  const { data } = await api.post(`/pedidos/${pedidoId}/modificaciones`, payload);
  return data;
};

// Decide una modificación (por cambio). payload = { approved_item_ids, denied_item_ids }.
export const decidirModificacionPedido = async (modId, payload) => {
  const { data } = await api.post(`/pedidos/modificaciones/${modId}/decidir`, payload);
  return data;
};

// Cancela una modificación pendiente (la retira quien la pidió o un responsable).
export const cancelarModificacionPedido = async (modId) => {
  const { data } = await api.post(`/pedidos/modificaciones/${modId}/cancelar`);
  return data;
};

// Descarga el PDF imprimible del pedido (solo disponible si está APROBADO
// o SERVIDO). Disparamos la descarga creando un blob y un enlace temporal.
export const descargarPedidoPdf = async (id) => {
  const resp = await api.get(`/pedidos/${id}/pdf`, { responseType: "blob" });
  const url = window.URL.createObjectURL(new Blob([resp.data], { type: "application/pdf" }));
  const link = document.createElement("a");
  link.href = url;
  link.setAttribute("download", `pedido_${id}.pdf`);
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.URL.revokeObjectURL(url);
};

// ---------------- LOTES / TRAZABILIDAD ----------------

export const getLote = async (uuid) => {
  const { data } = await api.get(`/lotes/${uuid}`);
  return data;
};

export const getTrazabilidadReporte = async (uuid) => {
  const { data } = await api.get(
    `/reportes/trazabilidad/${encodeURIComponent(uuid)}`
  );
  return data;
};

export const getDistribucionReporte = async (producto, productoId = null) => {
  // Si tenemos el id del producto seleccionado lo mandamos (búsqueda exacta);
  // si no, se manda el texto como respaldo.
  const params = productoId != null ? { producto_id: productoId } : { producto };
  const { data } = await api.get("/reportes/distribucion", { params });
  return data;
};

export const getStockBajoReporte = async (margenPct = 20) => {
  const { data } = await api.get("/reportes/stock-bajo", {
    params: { margen_pct: margenPct },
  });
  return data;
};

export const getMovimientosExternosReporte = async (params = {}) => {
  const { data } = await api.get("/reportes/movimientos-externos", {
    params,
  });
  return data;
};

// =========================
// COPIA DE SEGURIDAD (SOLO ADMIN)
// =========================

// Descarga toda la BD como fichero JSON. Si el navegador soporta la File
// System Access API, muestra un diálogo "Guardar como" para elegir carpeta y
// nombre; si no, cae a la descarga clásica. Devuelve el nombre guardado, o null
// si el usuario cancela el diálogo.
export const descargarBackup = async () => {
  const pad = (n) => String(n).padStart(2, "0");
  const d = new Date();
  const sugerido = `viverapp_backup_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.json`;

  // 1) Pedimos el destino ANTES de descargar (para conservar el gesto del clic).
  let handle = null;
  if (typeof window !== "undefined" && window.showSaveFilePicker) {
    try {
      handle = await window.showSaveFilePicker({
        suggestedName: sugerido,
        types: [{ description: "Copia de seguridad ViverApp", accept: { "application/json": [".json"] } }],
      });
    } catch (err) {
      if (err && err.name === "AbortError") return null; // usuario canceló
      handle = null; // otro error → descarga clásica
    }
  }

  // 2) Descargamos los datos.
  const res = await api.get("/admin/backup", { responseType: "blob" });
  const blob = res.data;

  // 3a) Guardar en la ubicación elegida.
  if (handle) {
    const writable = await handle.createWritable();
    await writable.write(blob);
    await writable.close();
    return handle.name || sugerido;
  }

  // 3b) Fallback: descarga clásica (carpeta por defecto del navegador).
  const cd = res.headers?.["content-disposition"] || "";
  const m = /filename="?([^"]+)"?/.exec(cd);
  const filename = m ? m[1] : sugerido;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
  return filename;
};

// Restaura la BD desde un fichero de copia de seguridad.
export const restaurarBackup = async (file) => {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/admin/restore", form);
  return data;
};

// =========================
// ZONAS (MAPA VIVERO)
// =========================

export const getPrestamosActivos = async () => {
  const { data } = await api.get("/prestamos-activos");
  return data;
};

// =========================
// CONFIGURACIÓN DE ZONAS DEL MAPA
// =========================

export const getZonasConfig = async () => {
  const { data } = await api.get("/zonas-config");
  return data;
};

export const updateZonasConfig = async (zonas) => {
  const { data } = await api.put("/zonas-config", zonas);
  return data;
};

// ---------------- CALENDARIO ----------------

export const getCalendarioConfig = async () => {
  const { data } = await api.get("/calendario/config");
  return data;
};

export const updateCalendarioConfig = async (payload) => {
  const { data } = await api.put("/calendario/config", payload);
  return data;
};

export const getCalendarioEventos = async (desde, hasta) => {
  const params = {};
  if (desde) params.desde = desde;
  if (hasta) params.hasta = hasta;
  const { data } = await api.get("/calendario/eventos", { params });
  return data;
};

export const crearCalendarioEvento = async (payload) => {
  const { data } = await api.post("/calendario/eventos", payload);
  return data;
};

export const actualizarCalendarioEvento = async (id, payload) => {
  const { data } = await api.put(`/calendario/eventos/${id}`, payload);
  return data;
};

export const borrarCalendarioEvento = async (id) => {
  const { data } = await api.delete(`/calendario/eventos/${id}`);
  return data;
};

// ---------------- AVISO DE MANTENIMIENTO ----------------

export const getMaintenanceNotice = async () => {
  const { data } = await api.get("/maintenance-notice");
  return data;
};

export const getMaintenanceConfig = async () => {
  const { data } = await api.get("/maintenance-notice/config");
  return data;
};

export const updateMaintenanceConfig = async (payload) => {
  const { data } = await api.put("/maintenance-notice/config", payload);
  return data;
};

// =========================
// ADMIN USERS
// =========================

export const adminListUsers = async () => {
  const { data } = await api.get("/admin/users");
  return data;
};

export const adminCreateUser = async (payload) => {
  const { data } = await api.post("/admin/users", payload);
  return data;
};

export const adminUpdateUser = async (userId, payload) => {
  const { data } = await api.patch(`/admin/users/${userId}`, payload);
  return data;
};

export const adminDeleteUser = async (userId) => {
  const { data } = await api.delete(`/admin/users/${userId}`);
  return data;
};

export const adminResendInvitation = async (userId) => {
  const { data } = await api.post(`/admin/users/${userId}/resend-invitation`);
  return data;
};

export const adminResetPassword = async (userId) => {
  const { data } = await api.post(`/admin/users/${userId}/reset-password`);
  return data;
};

export const adminUnlockUser = async (userId) => {
  const { data } = await api.post(`/admin/users/${userId}/unlock`);
  return data;
};

// Desbloqueo directo (sin correo): reactiva la cuenta con su contraseña actual.
export const adminMarkUserActive = async (userId) => {
  const { data } = await api.post(`/admin/users/${userId}/mark-active`);
  return data;
};

// ---------------- CONEXIONES ----------------

// Señal de "sigo conectado". Silenciosa (no rompe la UI si falla).
export const authHeartbeat = async () => {
  try {
    await api.post("/auth/heartbeat");
  } catch { /* noop */ }
};

// Desconexión explícita (botón Salir). Silenciosa.
export const authLogout = async () => {
  try {
    await api.post("/auth/logout");
  } catch { /* noop */ }
};

// Informe de conexiones (solo admin).
export const adminConexiones = async ({ limit = 100, offset = 0 } = {}) => {
  const { data } = await api.get(`/admin/conexiones?limit=${limit}&offset=${offset}`);
  return data;
};

// Diagnóstico de correo (solo admin).
export const adminEmailConfig = async () => {
  const { data } = await api.get("/admin/email-config");
  return data;
};

export const adminEmailTest = async (to) => {
  const { data } = await api.post(`/admin/email-test?to=${encodeURIComponent(to)}`);
  return data;
};

// =========================
// ACCOUNT TOKENS (public, no auth)
// =========================

export const requestPasswordReset = async (email) => {
  const { data } = await api.post("/auth/forgot-password", {
    email,
  });
  return data;
};

export const validateAccountToken = async (token) => {
  const { data } = await api.get(`/auth/token/${encodeURIComponent(token)}`);
  return data;
};

export const consumeAccountToken = async (token, newPassword) => {
  const { data } = await api.post(
    `/auth/token/${encodeURIComponent(token)}/consume`,
    { new_password: newPassword }
  );
  return data;
};

export default api;

