from sqlalchemy import Column, Integer, String, Date, DateTime, Boolean, ForeignKey, Text, Numeric, LargeBinary
from sqlalchemy.orm import relationship
from datetime import datetime
from db import Base


# =========================
# USUARIOS
# =========================
class Usuario(Base):
    __tablename__ = "usuarios"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    email = Column(String(255), unique=True, index=True, nullable=True)
    password_hash = Column(String(255), nullable=False)

    status = Column(String(20), nullable=False, default="activo")
    rol = Column(String(20), nullable=False, default="manager")

    failed_login_attempts = Column(Integer, default=0)
    locked_until = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# =========================
# PRODUCTOS
# =========================
class Producto(Base):
    __tablename__ = "productos"

    id = Column(Integer, primary_key=True, index=True)
    nombre_natural = Column(String(255), nullable=True)
    nombre_cientifico = Column(String(255), nullable=False)

    categoria = Column(String(100), nullable=False)
    subcategoria = Column(String(100), nullable=False)

    stock_minimo = Column(Integer, default=0)
    es_interno = Column(Boolean, nullable=False, default=False)
    # Precio unitario en euros (coste de referencia del producto). Opcional.
    precio = Column(Numeric(10, 2), nullable=True)
    # Etiqueta para el pack de complementos de árbol (UTE). Identifica QUÉ
    # producto del catálogo es cada complemento, sin depender de su nombre.
    # Valores: tutores | travesanos | clavos | cinta | hebillas (o NULL).
    complemento_arbol = Column(String(30), nullable=True)


class CaducidadConfig(Base):
    __tablename__ = "caducidad_reglas"

    id = Column(Integer, primary_key=True, index=True)
    categoria = Column(String(100), nullable=False, index=True)
    # subcategoria y tamano pueden ser NULL = comodín (aplica a cualquiera)
    subcategoria = Column(String(100), nullable=True, index=True)
    tamano = Column(String(20), nullable=True, index=True)
    dias_caducidad = Column(Integer, nullable=True)
    activo = Column(Boolean, nullable=False, default=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


# =========================
# LOTES (UUID DE ENTRADA)
# =========================
class Lote(Base):
    __tablename__ = "lotes"

    id = Column(Integer, primary_key=True, index=True)
    uuid_lote = Column(String(50), unique=True, index=True, nullable=False)

    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)

    tamano_inicial = Column(String(20), nullable=True)
    cantidad_inicial = Column(Numeric(12, 3), nullable=False)

    origen_tipo = Column(String(30), nullable=True)
    origen_referencia = Column(String(255), nullable=True)

    zona_inicial = Column(String(20), nullable=True)

    fecha_entrada = Column(DateTime, default=datetime.utcnow)
    created_by = Column(String(50), nullable=True)

    producto = relationship("Producto")


# =========================
# INVENTARIO POR LOTE / ZONA / TAMAÑO
# =========================
class InventarioLote(Base):
    __tablename__ = "inventario_lote"

    id = Column(Integer, primary_key=True, index=True)

    uuid_lote = Column(String(50), index=True, nullable=False)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)

    zona = Column(String(20), nullable=True)
    tamano = Column(String(20), nullable=True)

    cantidad_disponible = Column(Numeric(12, 3), nullable=False)
    fecha_disponibilidad = Column(Date, nullable=True)

    producto = relationship("Producto")


# =========================
# PEDIDOS
# =========================
class Pedido(Base):
    __tablename__ = "pedidos"

    id = Column(Integer, primary_key=True, index=True)
    estado = Column(String(30), nullable=False, default="RESERVA", index=True)
    tipo = Column(String(20), nullable=False, default="salida", index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    created_by = Column(String(150), nullable=True)
    solicitante_username = Column(String(150), nullable=True)
    nota = Column(Text, nullable=True)

    distrito_destino = Column(String(150), nullable=True)
    barrio_destino = Column(String(150), nullable=True)
    direccion_destino = Column(String(255), nullable=True)

    aprobado_por = Column(String(150), nullable=True)
    aprobado_at = Column(DateTime, nullable=True)

    denegado_por = Column(String(150), nullable=True)
    denegado_at = Column(DateTime, nullable=True)
    motivo_denegacion = Column(Text, nullable=True)

    served_at = Column(DateTime, nullable=True)
    served_by = Column(String(150), nullable=True)

    # Caducidad del propio pedido (p.ej. empresa_externa: 15 días)
    fecha_caducidad = Column(Date, nullable=True)
    # Tratamiento interno del vivero: el pedido incluye fitosanitarios y su
    # destino es el propio Vivero (sin dirección externa). El gestor lo "aplica"
    # (consume el stock) en vez de "servirlo" a un destino externo.
    tratamiento_interno = Column(Boolean, nullable=False, default=False, server_default="false")
    # "Bloqueo de materiales" (solo manager/admin): reserva con caducidad de 1 año
    # en vez de 15 días (material para una obra futura). Informativo/visual; la
    # reserva real la da fecha_caducidad.
    bloqueado = Column(Boolean, nullable=False, default=False, server_default="false")

    # --- Flujo del proveedor (solo pedidos de reposición) ---
    # "Leído": el proveedor abre el detalle del pedido aprobado.
    leido_at = Column(DateTime, nullable=True)
    leido_por = Column(String(150), nullable=True)
    # "Aceptado": el proveedor acepta y fija una fecha estimada de entrega
    # (obligatoria). "Retrasado" es derivado: aceptado + estimada vencida y aún
    # sin servir. No se guardan como estado; se calculan en _estado_efectivo_pedido.
    aceptado_at = Column(DateTime, nullable=True)
    aceptado_por = Column(String(150), nullable=True)
    fecha_estimada_entrega = Column(Date, nullable=True)
    # Comentario opcional que el proveedor añade al aceptar el pedido.
    comentario_proveedor = Column(Text, nullable=True)

    items = relationship(
        "PedidoItem",
        back_populates="pedido",
        cascade="all, delete-orphan",
    )

    movimientos = relationship(
        "Movimiento",
        back_populates="pedido",
    )

    modificaciones = relationship(
        "PedidoModificacion",
        back_populates="pedido",
        cascade="all, delete-orphan",
    )


class PedidoItem(Base):
    __tablename__ = "pedido_items"

    id = Column(Integer, primary_key=True, index=True)
    pedido_id = Column(Integer, ForeignKey("pedidos.id", ondelete="CASCADE"), nullable=False, index=True)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False, index=True)
    tamano = Column(String(30), nullable=True)
    cantidad = Column(Numeric(12, 3), nullable=False)
    cantidad_servida = Column(Numeric(12, 3), nullable=False, default=0)
    # Unidades ya devueltas de esta línea (material que salió con el pedido y la
    # empresa externa reintegra). El tope de una devolución es
    # cantidad_servida - cantidad_devuelta (nunca se puede devolver más de lo
    # que salió). No cambia el estado del pedido (sigue SERVIDO).
    cantidad_devuelta = Column(Numeric(12, 3), nullable=False, default=0, server_default="0")
    # IDs/matrículas por unidad para árboles/palmeras (JSON: lista de strings).
    # Opcional; lo rellena la empresa externa (UTE) al crear el pedido para que
    # el personal del ayuntamiento sepa dónde va plantada cada unidad.
    matriculas = Column(Text, nullable=True)

    # Destino por línea (para pedidos con varios destinos: la empresa externa
    # puede repartir el material entre distintas direcciones). Si es NULL, se
    # usa el destino a nivel de pedido (pedidos internos de un solo destino).
    distrito_destino = Column(String(150), nullable=True)
    barrio_destino = Column(String(150), nullable=True)
    direccion_destino = Column(String(255), nullable=True)

    # Per-item approval state (RESERVA | APROBADO | DENEGADO).  The pedido's
    # aggregate `estado` is derived from these — see `recompute_pedido_estado`
    # in main.py.
    estado_item = Column(
        String(20),
        nullable=False,
        default="RESERVA",
        server_default="RESERVA",
        index=True,
    )

    # Ficha de tratamiento adjunta (obligatoria a nivel de app solo en líneas de
    # productos fitosanitarios). Se guarda en la propia BD como bytes.
    ficha_nombre = Column(String(255), nullable=True)
    ficha_tipo = Column(String(150), nullable=True)
    ficha_datos = Column(LargeBinary, nullable=True)

    pedido = relationship("Pedido", back_populates="items")
    producto = relationship("Producto")

    movimientos = relationship(
        "Movimiento",
        back_populates="pedido_item",
    )


# =========================
# MODIFICACIONES DE PEDIDO
# =========================
# Una solicitud de modificación de un pedido ya aprobado que el técnico (o
# gestor/admin) eleva al responsable. Mientras haya una PENDIENTE, el pedido
# queda "congelado" (no servible) hasta que se decide. Cada cambio se aprueba o
# deniega por separado (aprobación total o parcial).
class PedidoModificacion(Base):
    __tablename__ = "pedido_modificaciones"

    id = Column(Integer, primary_key=True, index=True)
    pedido_id = Column(Integer, ForeignKey("pedidos.id", ondelete="CASCADE"), nullable=False, index=True)
    estado = Column(String(20), nullable=False, default="PENDIENTE", index=True)  # PENDIENTE | RESUELTA | CANCELADA
    nota = Column(Text, nullable=True)
    created_by = Column(String(150), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    resolved_by = Column(String(150), nullable=True)
    resolved_at = Column(DateTime, nullable=True)

    pedido = relationship("Pedido", back_populates="modificaciones")
    items = relationship(
        "PedidoModificacionItem",
        back_populates="modificacion",
        cascade="all, delete-orphan",
    )


class PedidoModificacionItem(Base):
    __tablename__ = "pedido_modificacion_items"

    id = Column(Integer, primary_key=True, index=True)
    modificacion_id = Column(Integer, ForeignKey("pedido_modificaciones.id", ondelete="CASCADE"), nullable=False, index=True)
    # tipo de cambio: 'add' (producto nuevo), 'update' (cambia cantidad),
    # 'remove' (quitar la línea).
    tipo = Column(String(10), nullable=False)
    # Línea del pedido afectada (update/remove). NULL para 'add'.
    pedido_item_id = Column(Integer, ForeignKey("pedido_items.id", ondelete="SET NULL"), nullable=True)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)
    tamano = Column(String(30), nullable=True)
    cantidad_actual = Column(Numeric(12, 3), nullable=False, default=0)     # cantidad antes del cambio
    cantidad_propuesta = Column(Numeric(12, 3), nullable=False, default=0)  # cantidad deseada (0 = quitar)
    estado = Column(String(20), nullable=False, default="RESERVA")         # RESERVA | APROBADO | DENEGADO

    modificacion = relationship("PedidoModificacion", back_populates="items")
    producto = relationship("Producto")


# =========================
# MOVIMIENTOS
# =========================
class Movimiento(Base):
    __tablename__ = "movimientos"

    id = Column(Integer, primary_key=True, index=True)

    pedido_id = Column(Integer, ForeignKey("pedidos.id"), nullable=True)
    pedido_item_id = Column(Integer, ForeignKey("pedido_items.id"), nullable=True)

    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)

    tipo_movimiento = Column(String(20), nullable=False)

    # UUID o lista de UUIDs asociados al movimiento.
    # Si el movimiento sólo afecta a un lote, habrá un único UUID.
    # Si afecta a varios lotes, se almacenan separados por coma.
    uuid_lote = Column(String(255), nullable=True, index=True)

    origen_tipo = Column(String(30), nullable=False)
    destino_tipo = Column(String(30), nullable=False)

    zona_origen = Column(String(20), nullable=True)
    zona_destino = Column(String(20), nullable=True)

    tamano_origen = Column(String(20), nullable=True)
    tamano_destino = Column(String(20), nullable=True)

    cantidad = Column(Numeric(12, 3), nullable=False)

    distrito_destino = Column(String(100), nullable=True)
    barrio_destino = Column(String(100), nullable=True)
    direccion_destino = Column(String(255), nullable=True)
    cp_destino = Column(String(20), nullable=True)

    observaciones = Column(Text, nullable=True)
    es_prestamo = Column(Boolean, default=False, nullable=False)
    es_devolucion = Column(Boolean, default=False, nullable=False)
    # True cuando esta ENTRADA es la devolución de material de un pedido ya
    # servido (la empresa externa reintegra lo que le sobró). Se distingue así
    # de la devolución de préstamo (que usa prestamo_referencia_id) y del
    # servicio de un pedido de reposición (entrada normal, este flag en False).
    es_devolucion_pedido = Column(Boolean, default=False, nullable=False, server_default="false")
    prestamo_referencia_id = Column(Integer, ForeignKey("movimientos.id"), nullable=True)
    devuelto = Column(Boolean, default=False, nullable=False)
    fecha_devolucion = Column(DateTime, nullable=True)

    fecha_movimiento = Column(DateTime, default=datetime.utcnow)
    fecha_caducidad = Column(Date, nullable=True)
    dias_caducidad_aplicados = Column(Integer, nullable=True)
    fecha_disponibilidad = Column(Date, nullable=True)
    created_by = Column(String(50), nullable=True)

    # Ficha de propagación (obligatoria en entradas al vivero con tamaño
    # semillero). Se guarda el fichero en la propia fila, igual que la ficha de
    # tratamiento fitosanitario en PedidoItem.
    ficha_nombre = Column(String(255), nullable=True)
    ficha_tipo = Column(String(150), nullable=True)
    ficha_datos = Column(LargeBinary, nullable=True)

    producto = relationship("Producto")
    detalles = relationship("MovimientoLoteDetalle", back_populates="movimiento")

    pedido = relationship("Pedido", back_populates="movimientos")
    pedido_item = relationship("PedidoItem", back_populates="movimientos")


# =========================
# CONFIGURACIÓN DE ZONAS DEL MAPA
# =========================
class ZonaPolygon(Base):
    __tablename__ = "zona_polygons"

    # id lógico que usa el frontend (ej: "zona-3a"). Se usa como PK.
    id = Column(String(40), primary_key=True, index=True)
    api_id = Column(String(20), nullable=False)
    nombre = Column(String(100), nullable=False)
    color = Column(String(20), nullable=False, default="#cccccc")
    puntos = Column(Text, nullable=False)

    # Orden de aparición en el listado (admite reordenación futura).
    sort_order = Column(Integer, nullable=False, default=0)

    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    updated_by = Column(String(50), nullable=True)


# =========================
# TOKENS DE CUENTA (activación, reset password, unlock)
# =========================
class AccountToken(Base):
    __tablename__ = "account_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False, index=True)

    # SHA-256 del token entregado al usuario. Nunca guardamos el token en claro.
    token_hash = Column(String(128), unique=True, nullable=False, index=True)

    # "activate" | "reset" | "unlock"
    purpose = Column(String(20), nullable=False, index=True)

    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    created_by = Column(String(50), nullable=True)

    user = relationship("Usuario")


# =========================
# DETALLE MOVIMIENTO-LOTE
# =========================
class MovimientoLoteDetalle(Base):
    __tablename__ = "movimiento_lote_detalle"

    id = Column(Integer, primary_key=True, index=True)

    movimiento_id = Column(Integer, ForeignKey("movimientos.id", ondelete="CASCADE"), nullable=False)
    uuid_lote = Column(String(50), index=True, nullable=False)
    producto_id = Column(Integer, ForeignKey("productos.id"), nullable=False)

    zona_origen = Column(String(20), nullable=True)
    zona_destino = Column(String(20), nullable=True)

    tamano_origen = Column(String(20), nullable=True)
    tamano_destino = Column(String(20), nullable=True)

    cantidad = Column(Numeric(12, 3), nullable=False)

    movimiento = relationship("Movimiento", back_populates="detalles")
    producto = relationship("Producto")

# =========================
# CONEXIONES DE USUARIO
# Registro de cada login a la aplicación, para el informe de conexiones
# (solo visible por el administrador). Guarda quién, cuándo entró, su última
# actividad (heartbeat) y cuándo se desconectó.
# =========================
class ConexionUsuario(Base):
    __tablename__ = "conexiones_usuario"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(150), nullable=False, index=True)
    rol = Column(String(50), nullable=True)
    login_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    # Última señal de actividad del cliente (heartbeat). Si deja de llegar,
    # usamos este valor como hora aproximada de desconexión.
    last_seen_at = Column(DateTime, nullable=True)
    # Desconexión explícita (botón "Salir").
    logout_at = Column(DateTime, nullable=True)


# =========================
# CALENDARIO
# Agenda compartida de la aplicación. El admin define qué roles pueden VER y
# qué roles pueden EDITAR el calendario (listas de roles separadas por comas).
# =========================
class CalendarioConfig(Base):
    __tablename__ = "calendario_config"

    id = Column(Integer, primary_key=True, index=True)
    # Roles permitidos, como CSV (p. ej. "admin,manager,tecnico"). El admin
    # siempre puede ver y editar, esté o no en la lista.
    roles_ver = Column(Text, nullable=False, default="")
    roles_editar = Column(Text, nullable=False, default="")
    # Fechas festivas (CSV de ISO "YYYY-MM-DD") en las que no se pueden fijar
    # entradas. Los fines de semana se bloquean siempre, aparte de esta lista.
    festivos = Column(Text, nullable=False, default="")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String(150), nullable=True)


class EventoCalendario(Base):
    __tablename__ = "calendario_eventos"

    id = Column(Integer, primary_key=True, index=True)
    titulo = Column(String(200), nullable=False)
    descripcion = Column(Text, nullable=True)
    fecha = Column(Date, nullable=False, index=True)
    # Horas como texto "HH:MM" (la de fin es estimada). Opcionales.
    hora_inicio = Column(String(5), nullable=True)
    hora_fin = Column(String(5), nullable=True)

    created_by = Column(String(150), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# =========================
# AVISO DE MANTENIMIENTO / CONTRATO
# Feature flag persistido en BD para el aviso de expiración del contrato de
# mantenimiento. Configurable por el administrador sin redeploy.
# =========================
class MaintenanceNoticeConfig(Base):
    __tablename__ = "maintenance_notice_config"

    id = Column(Integer, primary_key=True, index=True)
    # DISABLED | ADMIN_ONLY | ALL_USERS
    visibility_mode = Column(String(20), nullable=False, default="ADMIN_ONLY")
    titulo = Column(String(200), nullable=False, default="")
    mensaje = Column(Text, nullable=False, default="")
    fecha_limite = Column(Date, nullable=True)
    footer = Column(String(300), nullable=False, default="")
    # EVERY_LOGIN | ONCE_PER_DAY | EVERY_ENTRY
    frecuencia = Column(String(20), nullable=False, default="EVERY_LOGIN")
    # Alineación del texto del mensaje: left | center | right | justify
    align = Column(String(10), nullable=False, default="left")
    # Estilo del texto del mensaje (se aplica a todo el mensaje).
    bold = Column(Boolean, nullable=False, default=False)
    underline = Column(Boolean, nullable=False, default=False)

    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String(150), nullable=True)


class MaintenanceNoticeAudit(Base):
    __tablename__ = "maintenance_notice_audit"

    id = Column(Integer, primary_key=True, index=True)
    admin_id = Column(Integer, nullable=True)
    admin_username = Column(String(150), nullable=True)
    # Configuración anterior y nueva como JSON (texto), para la auditoría.
    config_anterior = Column(Text, nullable=True)
    config_nueva = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
