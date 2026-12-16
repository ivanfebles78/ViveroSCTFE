from datetime import date, datetime, timedelta
from typing import Optional, List
import unicodedata
import uuid
import json
import re
from decimal import Decimal

from fastapi import FastAPI, Depends, HTTPException, status, Header, UploadFile, File, Form, Request
import io
import logging
import traceback
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from pdf_pedido import generar_pdf_pedido
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, selectinload
from passlib.context import CryptContext
from jose import jwt, JWTError
from sqlalchemy import func, or_, and_, text, inspect as sa_inspect
from db import SessionLocal

from db import engine
from models import (
    Usuario,
    Producto,
    Movimiento,
    Lote,
    InventarioLote,
    MovimientoLoteDetalle,
    Pedido,
    PedidoItem,
    PedidoModificacion,
    PedidoModificacionItem,
    CaducidadConfig,
    AccountToken,
    ZonaPolygon,
    ConexionUsuario,
    CalendarioConfig,
    EventoCalendario,
    MaintenanceNoticeConfig,
    MaintenanceNoticeAudit,
    Base,
)
import maintenance_notice as mnotice
from schemas import PedidoActionRequest, PedidoDecidirRequest, PedidoOut

import account_tokens
import email_service




# =============================
# APP
# =============================
app = FastAPI()
Base.metadata.create_all(bind=engine)


def _ensure_schema() -> None:
    """Migraciones ligeras e idempotentes para columnas nuevas que create_all()
    no añade a tablas ya existentes (PostgreSQL soporta ADD COLUMN IF NOT
    EXISTS). Seguro de ejecutar en cada arranque."""
    ddl = [
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS distrito_destino VARCHAR(150)",
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS barrio_destino VARCHAR(150)",
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS direccion_destino VARCHAR(255)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS precio NUMERIC(10,2)",
        # Devolución de material de un pedido servido (empresa externa reintegra).
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS cantidad_devuelta NUMERIC(12,3) NOT NULL DEFAULT 0",
        "ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS es_devolucion_pedido BOOLEAN NOT NULL DEFAULT FALSE",
        # Flujo del proveedor en pedidos de reposición (leído / aceptado / fecha estimada).
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS leido_at TIMESTAMP",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS leido_por VARCHAR(150)",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS aceptado_at TIMESTAMP",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS aceptado_por VARCHAR(150)",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS fecha_estimada_entrega DATE",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS comentario_proveedor TEXT",
        # IDs/matrículas por unidad (árboles/palmeras) en las líneas de pedido.
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS matriculas TEXT",
        # Etiqueta de complemento de árbol (pack UTE) por producto.
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS complemento_arbol VARCHAR(30)",
        # Bloqueo de materiales (manager/admin): caducidad de 1 año.
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS bloqueado BOOLEAN NOT NULL DEFAULT FALSE",
        # Tratamiento interno del vivero (pedido con fitosanitario destinado al
        # propio vivero) + ficha de tratamiento adjunta por línea de pedido.
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS tratamiento_interno BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS ficha_nombre VARCHAR(255)",
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS ficha_tipo VARCHAR(150)",
        "ALTER TABLE pedido_items ADD COLUMN IF NOT EXISTS ficha_datos BYTEA",
        # Ficha de propagación en entradas al vivero con tamaño semillero.
        "ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS ficha_nombre VARCHAR(255)",
        "ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS ficha_tipo VARCHAR(150)",
        "ALTER TABLE movimientos ADD COLUMN IF NOT EXISTS ficha_datos BYTEA",
        # Lista de festivos del calendario (la tabla puede existir ya sin esta columna).
        "ALTER TABLE calendario_config ADD COLUMN IF NOT EXISTS festivos TEXT NOT NULL DEFAULT ''",
        # Alineación del texto del aviso de mantenimiento (tabla ya desplegada sin la columna).
        "ALTER TABLE maintenance_notice_config ADD COLUMN IF NOT EXISTS align VARCHAR(10) NOT NULL DEFAULT 'left'",
        "ALTER TABLE maintenance_notice_config ADD COLUMN IF NOT EXISTS bold BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE maintenance_notice_config ADD COLUMN IF NOT EXISTS underline BOOLEAN NOT NULL DEFAULT FALSE",
    ]
    # IMPORTANTE: cada sentencia en SU PROPIA transacción. Si todas comparten
    # una, un fallo en PostgreSQL aborta la transacción entera y NINGUNA columna
    # se añade (incluida matriculas), lo que luego rompe los INSERT del ORM.
    for stmt in ddl:
        try:
            with engine.begin() as conn:
                conn.execute(text(stmt))
        except Exception as exc:  # pragma: no cover - no debe tumbar el arranque
            print(f"[schema] aviso al asegurar columna ({stmt!r}): {exc}")


_ensure_schema()

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
    ],
    allow_origin_regex=r"https://.*\.railway\.app",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

logger = logging.getLogger("viverapp")
logging.basicConfig(level=logging.INFO)


# Cuando un endpoint crashea con una excepción no controlada, FastAPI
# devuelve un 500 cuyo cuerpo no pasa por el CORSMiddleware → el navegador
# muestra un "CORS error" engañoso (net::ERR_FAILED). Este handler atrapa
# cualquier excepción, registra el traceback completo en los logs de
# Railway y devuelve un JSON con detalle útil que sí lleva los headers
# CORS, así el frontend puede mostrar el mensaje real al usuario.
def _cors_headers_for(request: Request) -> dict:
    """Devuelve las cabeceras CORS para una respuesta de error.

    El handler de excepciones corre FUERA del CORSMiddleware (en Starlette el
    ServerErrorMiddleware es el más externo), así que sus respuestas NO llevan
    los headers CORS automáticos → el navegador las muestra como "CORS error"
    en vez del 500 real. Las añadimos a mano reflejando el Origin si es válido.
    """
    origin = request.headers.get("origin")
    if not origin:
        return {}
    permitido = origin == "http://localhost:5173" or bool(
        re.match(r"^https://.*\.railway\.app$", origin)
    )
    if not permitido:
        return {}
    return {
        "Access-Control-Allow-Origin": origin,
        "Vary": "Origin",
    }


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.error(
        "[unhandled] %s %s\n%s",
        request.method,
        request.url.path,
        traceback.format_exc(),
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": f"Error interno: {type(exc).__name__}: {str(exc)[:300]}",
        },
        headers=_cors_headers_for(request),
    )

# =============================
# CONFIG AUTH
# =============================
SECRET_KEY = "dev-secret-key-vivero"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 12

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


# =============================
# DB
# =============================
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# =============================
# SCHEMAS AUTH
# =============================
class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


# =============================
# SCHEMAS PEDIDOS
# =============================
class PedidoItemCreate(BaseModel):
    producto_id: int
    tamano: str
    cantidad: float
    # Destino de esta línea (pedidos con varios destinos). Si es None se usa el
    # destino a nivel de pedido.
    distrito_destino: Optional[str] = None
    barrio_destino: Optional[str] = None
    direccion_destino: Optional[str] = None
    # IDs/matrículas por unidad (solo árboles/palmeras en pedidos de la UTE).
    # Lista opcional; una entrada por unidad, se permiten huecos vacíos.
    matriculas: Optional[List[str]] = None


class PedidoCreate(BaseModel):
    items: list[PedidoItemCreate]
    nota: Optional[str] = None
    distrito_destino: Optional[str] = None
    barrio_destino: Optional[str] = None
    direccion_destino: Optional[str] = None
    tipo: Optional[str] = "salida"
    # "Bloquear materiales" (solo manager/admin): caducidad de 1 año en vez de 15
    # días. Si lo envía otro rol, se ignora.
    bloquear_materiales: Optional[bool] = False


# =============================
# SCHEMAS MOVIMIENTOS
# =============================
class MovimientoCreate(BaseModel):
    pedido_id: Optional[int] = None
    pedido_item_id: Optional[int] = None
    uuid_lote: Optional[str] = None

    producto_id: int
    cantidad: float
    origen_tipo: str
    destino_tipo: str

    zona_origen: Optional[str] = None
    zona_destino: Optional[str] = None

    tamano_origen: Optional[str] = None
    tamano_destino: Optional[str] = None

    distrito_destino: Optional[str] = None
    barrio_destino: Optional[str] = None
    direccion_destino: Optional[str] = None
    cp_destino: Optional[str] = None

    nota: Optional[str] = None

    # 🔥 NUEVO
    observaciones: Optional[str] = None
    es_prestamo: bool = False
    es_devolucion: bool = False
    prestamo_referencia_id: Optional[int] = None
    fecha_disponibilidad: Optional[date] = None
    # Fecha/hora del movimiento. Si no se envía, se usa el momento actual.
    # Permite registrar a posteriori un movimiento que ocurrió en otra fecha.
    fecha_movimiento: Optional[datetime] = None


# ── Devolución de material de un pedido ya servido ──
# La empresa externa se llevó material como parte de un pedido y devuelve lo
# que le sobró. Se registra como una ENTRADA asociada al pedido y a la línea,
# reingresando el stock al MISMO lote del que salió (trazabilidad por UUID).
class DevolucionLineaCreate(BaseModel):
    pedido_item_id: int
    cantidad: float = Field(gt=0)
    zona_destino: str = Field(min_length=1)      # zona del vivero a la que reingresa
    fecha_disponibilidad: Optional[date] = None  # opcional; por defecto disponible ya

class DevolucionPedidoCreate(BaseModel):
    lineas: List[DevolucionLineaCreate] = Field(min_length=1)
    nota: Optional[str] = None

class MovimientoOut(BaseModel):
    id: int
    pedido_id: Optional[int] = None
    pedido_item_id: Optional[int] = None
    uuid_lote: Optional[str] = None
    producto_id: int
    cantidad: float
    tipo_movimiento: str
    origen_tipo: str
    destino_tipo: str
    zona_origen: Optional[str] = None
    zona_destino: Optional[str] = None
    tamano_origen: Optional[str] = None
    tamano_destino: Optional[str] = None
    distrito_destino: Optional[str] = None
    barrio_destino: Optional[str] = None
    direccion_destino: Optional[str] = None
    cp_destino: Optional[str] = None
    created_by: Optional[str] = None
    fecha_movimiento: datetime
    fecha_caducidad: Optional[date] = None
    dias_caducidad_aplicados: Optional[int] = None
    fecha_disponibilidad: Optional[date] = None

    class Config:
        from_attributes = True


# =============================
# HELPERS AUTH
# =============================
def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        if not password_hash or not str(password_hash).strip():
            return False
        return pwd_context.verify(plain_password, password_hash)
    except Exception:
        return False


MAX_FAILED_LOGIN_ATTEMPTS = 3


@app.post("/auth/login", response_model=LoginResponse)
def auth_login(payload: LoginRequest, db: Session = Depends(get_db)):
    # El username es case-insensitive (medina, Medina y MEDINA son el mismo).
    # La contraseña SIGUE siendo case-sensitive — esa es la parte segura.
    username_lookup = (payload.username or "").strip().lower()
    user = (
        db.query(Usuario)
        .filter(func.lower(Usuario.username) == username_lookup)
        .first()
    )

    if not user:
        # Mensaje genérico para no filtrar si el usuario existe o no.
        raise HTTPException(status_code=401, detail="Credenciales inválidas")

    status_norm = (user.status or "").strip().lower()

    if status_norm == "bloqueado":
        raise HTTPException(
            status_code=403,
            detail="Cuenta bloqueada por intentos fallidos. Contacta con un administrador.",
        )

    if status_norm == "pendiente":
        raise HTTPException(
            status_code=403,
            detail="Cuenta pendiente de activación. Revisa tu email.",
        )

    if status_norm and status_norm != "activo":
        raise HTTPException(status_code=403, detail="Usuario inactivo")

    password_hash = getattr(user, "password_hash", None)

    if not verify_password(payload.password, password_hash):
        # Incrementar contador de fallos y bloquear si llegamos al límite.
        current_failures = (user.failed_login_attempts or 0) + 1
        user.failed_login_attempts = current_failures
        if current_failures >= MAX_FAILED_LOGIN_ATTEMPTS:
            user.status = "bloqueado"
        db.add(user)
        db.commit()

        if current_failures >= MAX_FAILED_LOGIN_ATTEMPTS:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Cuenta bloqueada por superar el número máximo de intentos. "
                    "Contacta con un administrador."
                ),
            )
        raise HTTPException(status_code=401, detail="Credenciales inválidas")

    # Login correcto: reseteamos el contador de fallos.
    if user.failed_login_attempts:
        user.failed_login_attempts = 0
        db.add(user)
        db.commit()

    # Registro de conexión (informe de conexiones del admin). El id de la
    # conexión viaja en el token (sid) para poder cerrarla al salir / por
    # inactividad.
    ahora = datetime.utcnow()
    conexion = ConexionUsuario(
        username=user.username, rol=user.rol, login_at=ahora, last_seen_at=ahora
    )
    db.add(conexion)
    db.commit()
    db.refresh(conexion)

    access_token = create_access_token({"sub": user.username, "sid": conexion.id})

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "rol": user.rol,
            "status": user.status,
        },
    }


def get_current_user(
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="No autenticado")

    token = authorization.split(" ", 1)[1].strip()

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username = payload.get("sub")
        if not username:
            raise HTTPException(status_code=401, detail="Token inválido")
    except JWTError:
        raise HTTPException(status_code=401, detail="Token inválido")

    user = db.query(Usuario).filter(Usuario.username == username).first()
    if not user:
        raise HTTPException(status_code=401, detail="Usuario no encontrado")

    return user


_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def require_roles(roles: list[str]):
    allowed = {r.lower() for r in roles}

    def _dep(request: Request, current_user: Usuario = Depends(get_current_user)):
        rol = (current_user.rol or "").strip().lower()
        # Rol "observador": acceso de SOLO LECTURA a todo el sistema. Puede
        # entrar a cualquier endpoint de lectura (GET) aunque no esté en su
        # lista, pero NUNCA a operaciones de escritura (POST/PUT/PATCH/DELETE).
        if rol == "observador":
            if request.method in _SAFE_METHODS:
                return current_user
            raise HTTPException(status_code=403, detail="El rol observador es de solo lectura: no puede realizar cambios.")
        if rol not in allowed:
            raise HTTPException(status_code=403, detail="Sin permisos")
        return current_user

    return _dep


# =============================
# CONEXIONES (login/heartbeat/logout + informe admin)
# =============================
def _sid_from_authorization(authorization: Optional[str]) -> Optional[int]:
    """Extrae el id de conexión (sid) del token Bearer, de forma tolerante."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        sid = payload.get("sid")
        return int(sid) if sid is not None else None
    except (JWTError, ValueError, TypeError):
        return None


@app.post("/auth/heartbeat")
def auth_heartbeat(
    authorization: Optional[str] = Header(default=None),
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Señal periódica de que el usuario sigue conectado. Actualiza last_seen_at
    de su conexión; si deja de llegar, se considera desconectado."""
    sid = _sid_from_authorization(authorization)
    if sid is not None:
        c = (
            db.query(ConexionUsuario)
            .filter(ConexionUsuario.id == sid, ConexionUsuario.logout_at.is_(None))
            .first()
        )
        if c is not None:
            c.last_seen_at = datetime.utcnow()
            db.commit()
    return {"ok": True}


@app.post("/auth/logout")
def auth_logout(
    authorization: Optional[str] = Header(default=None),
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Desconexión explícita (botón Salir): marca logout_at en la conexión."""
    sid = _sid_from_authorization(authorization)
    if sid is not None:
        ahora = datetime.utcnow()
        c = (
            db.query(ConexionUsuario)
            .filter(
                ConexionUsuario.id == sid,
                ConexionUsuario.username == current_user.username,
                ConexionUsuario.logout_at.is_(None),
            )
            .first()
        )
        if c is not None:
            c.logout_at = ahora
            c.last_seen_at = ahora
            db.commit()
    return {"ok": True}


# Minutos sin heartbeat tras los que una conexión sin logout se da por cerrada.
_CONEXION_INACTIVIDAD_MIN = 3


@app.get("/admin/conexiones")
def admin_conexiones(
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Informe de conexiones (SOLO admin): cada login con su hora de entrada y
    de desconexión (explícita o estimada por inactividad)."""
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))

    q = db.query(ConexionUsuario).order_by(ConexionUsuario.login_at.desc())
    total = q.count()
    rows = q.offset(offset).limit(limit).all()

    ahora = datetime.utcnow()
    umbral = timedelta(minutes=_CONEXION_INACTIVIDAD_MIN)
    items = []
    for c in rows:
        logout_at = getattr(c, "logout_at", None)
        last_seen = getattr(c, "last_seen_at", None)
        login_at = getattr(c, "login_at", None)
        if logout_at is not None:
            estado = "cerrada"
            desconexion = logout_at
        elif last_seen is not None and (ahora - last_seen) > umbral:
            estado = "inactiva"
            desconexion = last_seen
        else:
            estado = "activa"
            desconexion = None
        duracion = (
            int((desconexion - login_at).total_seconds())
            if (login_at is not None and desconexion is not None)
            else None
        )
        items.append({
            "id": c.id,
            "username": c.username,
            "rol": c.rol,
            "login_at": login_at,
            "logout_at": logout_at,
            "last_seen_at": last_seen,
            "estado": estado,            # activa | inactiva | cerrada
            "desconexion": desconexion,  # exacta (logout) o estimada (last_seen)
            "duracion_segundos": duracion,
        })

    return {"total": total, "limit": limit, "offset": offset, "items": items}


# =============================
# HELPERS
# =============================
def _norm_str(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def _norm_tam(value: Optional[str]) -> str:
    """Normaliza el tamaño/formato para comparar (sin mayúsculas/espacios).
    'M30' histórico se trata como 'M35'."""
    raw = (value or "").strip().lower()
    if raw == "m30":
        return "m35"
    return raw


def _es_semillero(value: Optional[str]) -> bool:
    """True si el tamaño/formato es 'semillero' (normalizado)."""
    return _norm_tam(value) == "semillero"


def _norm_txt(value: Optional[str]) -> str:
    """Minúsculas y sin acentos, para comparar categorías/subcategorías."""
    s = unicodedata.normalize("NFD", str(value or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.strip().lower()


def _tamano_disponible_planta(categoria, subcategoria, tamano) -> bool:
    """Reglas de disponibilidad por tamaño de maceta para PLANTAS:
      - Semillero: nunca cuenta (aún no disponible).
      - Arbusto: solo M20 o M35.
      - Palmera: M20 o M35.
      - Árbol: solo M35.
      - Resto de plantas: M12, M20 o M35 (nunca semillero).
    No aplica a productos que no sean plantas (devuelve True)."""
    if _norm_txt(categoria) not in ("planta", "plantas"):
        return True
    t = _norm_tam(tamano)  # minúsculas, m30→m35
    if t in ("", "semillero"):
        return False
    sub = _norm_txt(subcategoria)
    if sub == "arbusto":
        return t in ("m20", "m35")
    if sub == "palmera":
        return t in ("m20", "m35")
    if sub == "arbol":
        return t == "m35"
    return t in ("m12", "m20", "m35")

def safeArray(x):
    return x if isinstance(x, list) else []
    
    
def _unique_preserve_order(values: list[str]) -> list[str]:
    seen = set()
    out = []
    for value in values:
        v = (value or "").strip()
        if not v or v in seen:
            continue
        seen.add(v)
        out.append(v)
    return out


def _join_uuid_lotes(values: list[str]) -> Optional[str]:
    uuids = _unique_preserve_order(values)
    return ",".join(uuids) if uuids else None


def _tipo_movimiento(origen_tipo: str, destino_tipo: str) -> str:
    origen = _norm_str(origen_tipo)
    destino = _norm_str(destino_tipo)

    if origen != "vivero" and destino == "vivero":
        return "entrada"
    if origen == "vivero" and destino == "vivero":
        return "traslado_interno"
    if origen == "vivero" and destino != "vivero":
        return "salida"
    return "movimiento"


def _tamano_aplicable_para_caducidad(payload: MovimientoCreate) -> Optional[str]:
    destino = _norm_str(payload.destino_tipo)
    if destino == "vivero":
        return (payload.tamano_destino or "").strip() or None
    return None


def _buscar_regla_caducidad(
    db: Session,
    categoria: Optional[str],
    subcategoria: Optional[str],
    tamano: Optional[str],
) -> Optional[CaducidadConfig]:
    categoria = (categoria or "").strip()
    subcategoria = (subcategoria or "").strip()
    tamano = (tamano or "").strip()

    if not categoria:
        return None

    base = db.query(CaducidadConfig).filter(CaducidadConfig.activo == True).filter(
        func.lower(CaducidadConfig.categoria) == categoria.lower()
    )

    # 1. Exact match (categoria + subcategoria + tamano) — si están todos
    if subcategoria and tamano:
        regla = (
            base
            .filter(func.lower(CaducidadConfig.subcategoria) == subcategoria.lower())
            .filter(func.lower(CaducidadConfig.tamano) == tamano.lower())
            .first()
        )
        if regla:
            return regla

    # 2. categoria + tamano, subcategoria = NULL (comodín)
    if tamano:
        regla = (
            base
            .filter(CaducidadConfig.subcategoria.is_(None))
            .filter(func.lower(CaducidadConfig.tamano) == tamano.lower())
            .first()
        )
        if regla:
            return regla

    # 3. categoria + subcategoria, tamano = NULL
    if subcategoria:
        regla = (
            base
            .filter(func.lower(CaducidadConfig.subcategoria) == subcategoria.lower())
            .filter(CaducidadConfig.tamano.is_(None))
            .first()
        )
        if regla:
            return regla

    # 4. Solo categoria (subcategoria y tamano = NULL)
    regla = (
        base
        .filter(CaducidadConfig.subcategoria.is_(None))
        .filter(CaducidadConfig.tamano.is_(None))
        .first()
    )
    return regla


def _calcular_fecha_caducidad(
    db: Session,
    producto: Producto,
    tamano: Optional[str],
    fecha_base: datetime,
) -> tuple[Optional[date], Optional[int]]:
    regla = _buscar_regla_caducidad(
        db=db,
        categoria=getattr(producto, "categoria", None),
        subcategoria=getattr(producto, "subcategoria", None),
        tamano=tamano,
    )

    if not regla or regla.dias_caducidad is None:
        return None, None

    dias = int(regla.dias_caducidad)
    fecha = (fecha_base.date() + timedelta(days=dias))
    return fecha, dias


def _get_fecha_caducidad_actual_lote(
    db: Session,
    uuid_lote: str,
    producto_id: int,
    zona: Optional[str],
    tamano: Optional[str],
) -> Optional[date]:
    if not uuid_lote:
        return None

    row = (
        db.query(Movimiento)
        .join(MovimientoLoteDetalle, MovimientoLoteDetalle.movimiento_id == Movimiento.id)
        .filter(MovimientoLoteDetalle.uuid_lote == uuid_lote)
        .filter(MovimientoLoteDetalle.producto_id == producto_id)
        .filter(MovimientoLoteDetalle.zona_destino == zona)
        .filter(MovimientoLoteDetalle.tamano_destino == tamano)
        .filter(Movimiento.fecha_caducidad.isnot(None))
        .order_by(Movimiento.fecha_movimiento.desc(), Movimiento.id.desc())
        .first()
    )

    return getattr(row, "fecha_caducidad", None) if row else None


def _disponible_filter():
    hoy = datetime.utcnow().date()
    return or_(
        InventarioLote.fecha_disponibilidad.is_(None),
        InventarioLote.fecha_disponibilidad <= hoy,
    )


def _stock_total_producto(db: Session, producto_id: int) -> int:
    rows = (
        db.query(InventarioLote)
        .filter(InventarioLote.producto_id == producto_id)
        .filter(_disponible_filter())
        .all()
    )
    return sum(float(r.cantidad_disponible or 0) for r in rows)


def _stock_en_zona_tamano(
    db: Session,
    producto_id: int,
    zona: Optional[str],
    tamano: Optional[str],
    include_no_disponibles: bool = False,
) -> int:
    # Comparamos zona y tamaño NORMALIZADOS en Python (no con `==` exacto en
    # SQL): la grafía guardada puede variar ("11" vs "zona-11", "M20" vs "m20"),
    # y un `==` exacto devolvía 0 aunque hubiera stock.
    q = db.query(InventarioLote).filter(InventarioLote.producto_id == producto_id)
    if not include_no_disponibles:
        q = q.filter(_disponible_filter())
    rows = q.all()
    zn = _normalize_zona_id(zona or "")
    tn = _norm_tam(tamano or "")
    total = 0.0
    for r in rows:
        if _normalize_zona_id(getattr(r, "zona", None) or "") != zn:
            continue
        if _norm_tam(getattr(r, "tamano", None) or "") != tn:
            continue
        total += float(r.cantidad_disponible or 0)
    return total


def _stock_por_tamano_producto(db: Session, producto_id: int) -> dict:
    rows = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.producto_id == producto_id,
            InventarioLote.cantidad_disponible > 0,
        )
        .filter(_disponible_filter())
        .all()
    )

    out = {}
    for r in rows:
        tam = (r.tamano or "").strip()
        if not tam:
            continue
        out[tam] = out.get(tam, 0) + float(r.cantidad_disponible or 0)

    return out


def _stock_total_producto_tamano(db: Session, producto_id: int, tamano: str) -> int:
    rows = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.producto_id == producto_id,
            InventarioLote.tamano == tamano,
            InventarioLote.cantidad_disponible > 0,
        )
        .filter(_disponible_filter())
        .all()
    )
    return sum(float(r.cantidad_disponible or 0) for r in rows)


def _transicionar_pedidos_caducados(db: Session) -> int:
    """
    Marca como CADUCADO todos los pedidos cuya fecha_caducidad ya pasó
    y que todavía estén vivos (RESERVA / APROBADO_PARCIAL / APROBADO).
    Devuelve el número afectado.
    """
    hoy = datetime.utcnow().date()
    q = (
        db.query(Pedido)
        .filter(Pedido.fecha_caducidad.isnot(None))
        .filter(Pedido.fecha_caducidad < hoy)
        .filter(func.upper(Pedido.estado).in_(["RESERVA", "APROBADO_PARCIAL", "APROBADO"]))
    )
    vencidos = q.all()
    for p in vencidos:
        p.estado = "CADUCADO"
    if vencidos:
        db.commit()
    return len(vencidos)


def _asegurar_no_caducado(pedido: Pedido, db: Session) -> None:
    """Si el pedido ha pasado su fecha_caducidad y sigue vivo, lo cierra como CADUCADO y lanza 400."""
    if pedido is None or pedido.fecha_caducidad is None:
        return
    hoy = datetime.utcnow().date()
    estado_norm = (pedido.estado or "").upper()
    if pedido.fecha_caducidad < hoy and estado_norm in ("RESERVA", "APROBADO_PARCIAL", "APROBADO"):
        pedido.estado = "CADUCADO"
        db.commit()
        raise HTTPException(
            status_code=400,
            detail="El pedido ha caducado. Ya no se puede modificar ni aprobar.",
        )


def _item_estado(item: PedidoItem) -> str:
    """Per-item state, normalised to upper-case.  Defaults to RESERVA when
    the column is absent (e.g. brand new code reading legacy data before
    the migration runs)."""
    raw = getattr(item, "estado_item", None) or "RESERVA"
    return str(raw).strip().upper() or "RESERVA"


def _pedido_totalmente_servido(pedido: Pedido) -> bool:
    """True si TODAS las líneas servibles (no denegadas) del pedido están
    servidas por completo y al menos una se ha servido. Las líneas RESERVA
    (pendientes de decidir) tienen cantidad_servida 0, así que impiden el True
    hasta que se decidan. Es el mismo criterio que usa crear_movimiento."""
    servibles = [it for it in (pedido.items or []) if _item_estado(it) != "DENEGADO"]
    if not servibles:
        return False
    algo_servido = any(float(getattr(it, "cantidad_servida", 0) or 0) > 0 for it in servibles)
    todas = all(
        float(getattr(it, "cantidad_servida", 0) or 0) >= float(getattr(it, "cantidad", 0) or 0)
        for it in servibles
    )
    return algo_servido and todas


def _transicionar_pedidos_servidos(db: Session) -> int:
    """Marca como SERVIDO los pedidos APROBADO/APROBADO_PARCIAL cuyas líneas
    aprobadas ya están todas servidas. Repara pedidos que quedaron 'colgados'
    en APROBADO_PARCIAL (p.ej. servidos antes de existir esta transición) y que
    de otro modo no mostrarían líneas pendientes pero tampoco estado SERVIDO."""
    candidatos = (
        db.query(Pedido)
        .options(selectinload(Pedido.items))
        .filter(func.upper(Pedido.estado).in_(["APROBADO", "APROBADO_PARCIAL"]))
        .all()
    )
    afectados = 0
    for p in candidatos:
        if _pedido_totalmente_servido(p):
            p.estado = "SERVIDO"
            if hasattr(p, "served_at") and not getattr(p, "served_at", None):
                p.served_at = datetime.utcnow()
            afectados += 1
    if afectados:
        db.commit()
    return afectados


# =============================
# RESERVA DE STOCK (derivada)
# =============================
# El stock "reservado" se calcula a partir de los pedidos de SALIDA vivos, sin
# columnas nuevas: cada línea no denegada y aún no servida del todo mantiene
# reservada su cantidad pendiente. Así el ciclo es automático:
#   - crear pedido      → línea RESERVA      → reservado
#   - denegar línea     → estado DENEGADO    → liberado
#   - aprobar           → estado APROBADO    → sigue reservado
#   - servir (recoger)  → cantidad_servida ↑ → reservado ↓ (y el stock real baja
#                          con el movimiento, así "disponible" queda consistente)
#   - caducar pedido    → estado CADUCADO    → liberado
# disponible = stock_real − reservado.
def _reservas_por_producto_tamano(db: Session, exclude_pedido_id: Optional[int] = None) -> dict:
    """Devuelve {(producto_id, tamaño_normalizado): cantidad_reservada}."""
    hoy = datetime.utcnow().date()
    pedidos = (
        db.query(Pedido)
        .filter(func.lower(Pedido.tipo) == "salida")
        .filter(func.upper(Pedido.estado).in_(["RESERVA", "APROBADO", "APROBADO_PARCIAL"]))
        .filter(or_(Pedido.fecha_caducidad.is_(None), Pedido.fecha_caducidad >= hoy))
        .all()
    )
    out: dict = {}
    for p in pedidos:
        if exclude_pedido_id is not None and int(getattr(p, "id", 0) or 0) == int(exclude_pedido_id):
            continue
        for it in (getattr(p, "items", None) or []):
            if _item_estado(it) == "DENEGADO":
                continue
            pend = float(getattr(it, "cantidad", 0) or 0) - float(getattr(it, "cantidad_servida", 0) or 0)
            if pend <= 0:
                continue
            key = (int(getattr(it, "producto_id", 0) or 0), _norm_tam(getattr(it, "tamano", None)))
            out[key] = out.get(key, 0.0) + pend
    return out


def _reservado_producto_tamano(db: Session, producto_id: int, tamano: str, exclude_pedido_id: Optional[int] = None) -> float:
    m = _reservas_por_producto_tamano(db, exclude_pedido_id=exclude_pedido_id)
    return m.get((int(producto_id), _norm_tam(tamano)), 0.0)


def recompute_pedido_estado(pedido: Pedido) -> str:
    """
    Derive the pedido's aggregate state from its items' `estado_item` values.

    The caller still owns terminal states (SERVIDO / CANCELADO / CADUCADO) —
    we only recompute within the RESERVA / APROBADO_PARCIAL / APROBADO /
    DENEGADO continuum:

      • Any item RESERVA  AND no item APROBADO   → pedido = RESERVA
        (nothing serviceable yet — keep in approvals queue, hide from proveedor)
      • Any item RESERVA  AND ≥1 item APROBADO   → pedido = APROBADO_PARCIAL
        (proveedor can start serving the approved ones; manager still needs
        to decide the rest)
      • No item RESERVA  AND ≥1 item APROBADO    → pedido = APROBADO
      • All items DENEGADO                       → pedido = DENEGADO
      • No items                                 → leave estado unchanged.

    The function mutates `pedido.estado` in place and returns the new value.
    The caller is responsible for `db.commit()`.
    """
    terminal = {"SERVIDO", "CANCELADO", "CADUCADO"}
    current = (pedido.estado or "").upper()
    if current in terminal:
        return current

    items = getattr(pedido, "items", None) or []
    if not items:
        return current

    has_reserva  = any(_item_estado(it) == "RESERVA"  for it in items)
    has_approved = any(_item_estado(it) == "APROBADO" for it in items)
    has_denegado = any(_item_estado(it) == "DENEGADO" for it in items)

    # APROBADO_PARCIAL means: at least one APROBADO line co-exists with at
    # least one non-APROBADO line (RESERVA or DENEGADO).  Two flavours:
    #   - APROBADO + RESERVA  → legacy partial (pre-atomic-decision flow)
    #   - APROBADO + DENEGADO → new partial (manager rejected some lines)
    if has_approved and (has_reserva or has_denegado):
        new_state = "APROBADO_PARCIAL"
    elif has_approved:
        new_state = "APROBADO"
    elif has_reserva:
        new_state = "RESERVA"
    else:
        new_state = "DENEGADO"

    pedido.estado = new_state
    return new_state


# Convenience: states where the pedido is still partly or fully serviceable
# by a proveedor / external company.  APROBADO_PARCIAL is intentionally
# included so the partial-approval workflow actually delivers value: the
# proveedor sees the pedido as soon as ANY of its items has been approved.
SERVICEABLE_STATES = ("APROBADO", "APROBADO_PARCIAL", "SERVIDO")


def _estado_efectivo_pedido(pedido) -> str:
    """Estado 'mostrable' del pedido, con la capa del proveedor superpuesta.

    NO cambia el estado almacenado (que sigue derivándose por líneas). Solo se
    calcula para la UI/PDF. Estados posibles añadidos:
      - SOLICITADO  (RESERVA renombrado de cara al usuario)
      - LEIDO       (reposición: el proveedor abrió el detalle)
      - ACEPTADO    (reposición: el proveedor aceptó con fecha estimada)
      - RETRASADO   (reposición: aceptado + fecha estimada vencida y sin servir)
    El resto (APROBADO, APROBADO_PARCIAL, SERVIDO, CANCELADO, DENEGADO, CADUCADO)
    se muestran tal cual.
    """
    base = (getattr(pedido, "estado", "") or "").upper()
    if base in ("SERVIDO", "CANCELADO", "CADUCADO", "DENEGADO"):
        return base
    tipo = (getattr(pedido, "tipo", "salida") or "salida").strip().lower()
    if tipo != "reposicion":
        return "SOLICITADO" if base == "RESERVA" else base
    # Reposición: capa del proveedor sobre APROBADO / APROBADO_PARCIAL / RESERVA
    if getattr(pedido, "aceptado_at", None) is not None:
        fest = getattr(pedido, "fecha_estimada_entrega", None)
        if fest is not None and fest < datetime.utcnow().date():
            return "RETRASADO"
        return "ACEPTADO"
    if getattr(pedido, "leido_at", None) is not None:
        return "LEIDO"
    if base == "RESERVA":
        return "SOLICITADO"
    return base

# States where the manager can still take aprobar/denegar actions on items
# (there are still RESERVA items to decide).
DECIDABLE_STATES   = ("RESERVA", "APROBADO_PARCIAL")


# ───────────────────────────────────────────────────────────────────────────
# Email notification helpers
# ───────────────────────────────────────────────────────────────────────────
def _emails_by_role(db: Session, *roles: str) -> list[str]:
    """Return all distinct, non-empty emails for users with one of the given roles."""
    if not roles:
        return []
    rows = (
        db.query(Usuario.email)
        .filter(func.lower(Usuario.rol).in_([r.lower() for r in roles]))
        .filter(Usuario.email.isnot(None))
        .all()
    )
    seen, out = set(), []
    for (e,) in rows:
        e = (e or "").strip()
        if not e:
            continue
        k = e.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
    return out


def _email_of_user(db: Session, username: str) -> Optional[str]:
    if not username:
        return None
    u = db.query(Usuario).filter(Usuario.username == username).first()
    return (u.email or "").strip() if u and u.email else None


def _safe_notify(label: str, fn, **kwargs) -> None:
    """Run an email-send function in a guarded try/except.  Email failures
    must NEVER break the underlying pedido transaction — they're a
    secondary effect."""
    try:
        fn(**kwargs)
    except Exception as exc:  # noqa: BLE001
        # Log to stdout so Railway captures it.  We deliberately swallow.
        print(f"[email] WARN {label} failed: {exc}", flush=True)


def _pdf_silencioso(pedido, viewer_role: Optional[str] = None) -> Optional[bytes]:
    """Generate the PDF for the given pedido, returning None on any error
    so a broken PDF doesn't take down the rest of the notification."""
    try:
        return generar_pdf_pedido(pedido, viewer_role=viewer_role)
    except Exception as exc:  # noqa: BLE001
        print(f"[email] WARN PDF generation failed for pedido {getattr(pedido, 'id', '?')}: {exc}", flush=True)
        return None


def _users_without_email(db: Session, *roles: str) -> list[str]:
    """Return usernames of users that have one of the given roles but no
    email registered.  Used to surface 'X usuarios no recibirán aviso'
    warnings in the API response."""
    if not roles:
        return []
    rows = (
        db.query(Usuario.username)
        .filter(func.lower(Usuario.rol).in_([r.lower() for r in roles]))
        .filter((Usuario.email.is_(None)) | (func.length(func.trim(Usuario.email)) == 0))
        .all()
    )
    return [u for (u,) in rows if u]


def _notificar_pedido_creado(db: Session, pedido: Pedido) -> list[str]:
    """Pedido recién creado → email a managers con PDF adjunto.
    Devuelve una lista de avisos (recipients sin email)."""
    warnings: list[str] = []
    managers = _emails_by_role(db, "manager")
    missing = _users_without_email(db, "manager")
    if missing:
        warnings.append(
            f"{len(missing)} manager(s) sin email registrado no recibirán el aviso: "
            + ", ".join(missing)
        )
    if not managers:
        # Diferencia entre 'no hay managers' y 'los hay pero sin email'.
        any_manager = (
            db.query(Usuario)
            .filter(func.lower(Usuario.rol) == "manager")
            .first()
        )
        if not any_manager:
            warnings.append("No hay ningún usuario con rol manager — nadie recibirá el aviso del pedido nuevo.")
        # Si hay managers pero todos sin email, el warning ya está cubierto arriba.
        return warnings

    pdf = _pdf_silencioso(pedido)
    _safe_notify(
        "pedido_creado_a_manager",
        email_service.send_pedido_creado_a_manager,
        recipients=managers,
        pedido=pedido,
        pdf_bytes=pdf,
    )
    return warnings


def _notificar_pedido_decidido(db: Session, pedido: Pedido) -> list[str]:
    """Pedido decidido (aprobar/denegar/decidir) → notificar a:
       - solicitante (con PDF general)
       - técnicos del vivero (FYI, con PDF general)
       - proveedor (solo reposición y solo si hay items aprobados — PDF
         filtrado a sus líneas).
    Devuelve una lista de avisos para recipients sin email registrado.
    """
    # Notificaciones de decisión de pedido DESACTIVADAS a petición del cliente:
    # al aprobar/denegar un pedido no se envía ningún correo (ni al solicitante,
    # ni a técnicos, ni al proveedor). El resto de correos (usuarios, reset,
    # desbloqueo, prueba) siguen activos.
    return []

    warnings: list[str] = []
    estado = (getattr(pedido, "estado", "") or "").upper()
    tipo = (getattr(pedido, "tipo", "") or "salida").strip().lower()

    pdf_general = _pdf_silencioso(pedido)

    # --- Solicitante -----------------------------------------------------
    solicitante_username = (getattr(pedido, "solicitante_username", "") or "").strip()
    solicitante_email = _email_of_user(db, solicitante_username) if solicitante_username else None
    if solicitante_username and not solicitante_email:
        warnings.append(
            f"El solicitante '{solicitante_username}' no tiene email registrado — "
            "no se le pudo notificar la decisión."
        )
    if solicitante_email:
        _safe_notify(
            "pedido_decidido_a_solicitante",
            email_service.send_pedido_decidido_a_solicitante,
            recipients=[solicitante_email],
            pedido=pedido,
            pdf_bytes=pdf_general,
        )

    # --- Técnicos del vivero --------------------------------------------
    tecnicos = _emails_by_role(db, "tecnico", "gestor_vivero")
    tecnicos_sin_email = _users_without_email(db, "tecnico", "gestor_vivero")
    if tecnicos_sin_email:
        warnings.append(
            f"{len(tecnicos_sin_email)} técnico(s) sin email registrado no recibirán el FYI: "
            + ", ".join(tecnicos_sin_email)
        )
    # Evita mandarse a sí mismo si el solicitante también es técnico.
    if solicitante_email:
        tecnicos = [e for e in tecnicos if e.lower() != solicitante_email.lower()]
    if tecnicos:
        _safe_notify(
            "pedido_decidido_a_tecnico",
            email_service.send_pedido_decidido_a_tecnico,
            recipients=tecnicos,
            pedido=pedido,
            pdf_bytes=pdf_general,
        )

    # --- Proveedor (solo reposición con items aprobados) ----------------
    if tipo == "reposicion" and (estado in SERVICEABLE_STATES) and _has_any_approved_item(pedido):
        proveedores = _emails_by_role(db, "proveedor")
        proveedores_sin_email = _users_without_email(db, "proveedor")
        if proveedores_sin_email:
            warnings.append(
                f"{len(proveedores_sin_email)} proveedor(es) sin email registrado no recibirán el pedido: "
                + ", ".join(proveedores_sin_email)
            )
        if not proveedores:
            any_prov = (
                db.query(Usuario)
                .filter(func.lower(Usuario.rol) == "proveedor")
                .first()
            )
            if not any_prov:
                warnings.append("No hay ningún proveedor configurado — no se ha podido enviar el pedido a ninguno.")
        if proveedores:
            pdf_proveedor = _pdf_silencioso(pedido, viewer_role="proveedor")
            _safe_notify(
                "pedido_reposicion_decidido_a_proveedor",
                email_service.send_pedido_reposicion_decidido_a_proveedor,
                recipients=proveedores,
                pedido=pedido,
                pdf_bytes=pdf_proveedor,
            )

    return warnings


def _has_any_approved_item(pedido: Pedido) -> bool:
    """True if at least one item is APROBADO (or already SERVIDO).
    Used to decide whether the PDF endpoint is available even while the
    pedido itself is still in RESERVA due to other pending items."""
    items = getattr(pedido, "items", None) or []
    if not items:
        return False
    for it in items:
        st = _item_estado(it)
        if st in ("APROBADO", "SERVIDO"):
            return True
        # Legacy data with no estado_item but cantidad_servida > 0 counts as served.
        try:
            if float(getattr(it, "cantidad_servida", 0) or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _modificacion_pendiente(pedido: Pedido):
    """Devuelve la modificación en estado PENDIENTE del pedido (o None).
    Mientras exista, el pedido está "congelado" y no se puede servir."""
    for m in (getattr(pedido, "modificaciones", None) or []):
        if str(getattr(m, "estado", "") or "").upper() == "PENDIENTE":
            return m
    return None


def _serialize_modificacion(mod) -> Optional[dict]:
    if mod is None:
        return None
    return {
        "id": getattr(mod, "id", None),
        "estado": getattr(mod, "estado", None),
        "nota": getattr(mod, "nota", None),
        "created_by": getattr(mod, "created_by", None),
        "created_at": getattr(mod, "created_at", None),
        "resolved_by": getattr(mod, "resolved_by", None),
        "resolved_at": getattr(mod, "resolved_at", None),
        "cambios": [
            {
                "id": getattr(ci, "id", None),
                "tipo": getattr(ci, "tipo", None),
                "pedido_item_id": getattr(ci, "pedido_item_id", None),
                "producto_id": getattr(ci, "producto_id", None),
                "tamano": getattr(ci, "tamano", None),
                "cantidad_actual": float(getattr(ci, "cantidad_actual", 0) or 0),
                "cantidad_propuesta": float(getattr(ci, "cantidad_propuesta", 0) or 0),
                "estado": getattr(ci, "estado", "RESERVA"),
                "producto_nombre_cientifico": getattr(getattr(ci, "producto", None), "nombre_cientifico", None),
                "producto_nombre_natural": getattr(getattr(ci, "producto", None), "nombre_natural", None),
            }
            for ci in (getattr(mod, "items", None) or [])
        ],
    }


def _parse_matriculas(raw) -> list:
    """Devuelve la lista de IDs/matrículas almacenada como JSON en el item.

    Tolera valores None, texto no-JSON o tipos inesperados: siempre devuelve
    una lista de strings (vacía si no hay nada).
    """
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(x) if x is not None else "" for x in data]


def _normalize_matriculas(raw) -> Optional[str]:
    """Normaliza la lista de matrículas recibida del frontend para guardarla.

    Recorta espacios de cada entrada conservando su posición (la unidad #1,
    #2, …). Si no queda ninguna entrada con contenido, devuelve None para no
    guardar JSON vacío.
    """
    if not raw:
        return None
    limpio = [str(x).strip() if x is not None else "" for x in raw]
    if not any(limpio):
        return None
    return json.dumps(limpio, ensure_ascii=False)


def _pedido_to_dict(
    pedido: Pedido,
    viewer_role: Optional[str] = None,
    warnings: Optional[list] = None,
) -> dict:
    """
    Serialise a Pedido to the JSON shape the frontend expects.

    `viewer_role` lets the serializer hide line items that the caller has
    no business seeing.  In particular:

      - proveedor → only APROBADO / SERVIDO lines are returned.  Denied
        or still-pending lines never reach a supplier's UI/PDF.  The
        pedido's overall `estado` is left untouched so the UI can still
        show "APROBADO PARCIAL" — the proveedor learns that the manager
        rejected some lines they're not seeing.

    For every other role the full items list is returned as before.

    `warnings` — optional list of non-fatal advisories (e.g. "manager X
    has no email registered, no aviso").  Included in the response so
    the frontend can surface them as a soft toast.
    """
    items = getattr(pedido, "items", []) or []
    role = (viewer_role or "").strip().lower()
    if role == "proveedor":
        items = [it for it in items if _item_estado(it) in ("APROBADO", "SERVIDO")]
    # La empresa externa / UTE (y el proveedor) no deben ver el motivo de
    # denegación; solo los roles internos. Lo ocultamos en la serialización,
    # lo que afecta tanto a la interfaz como al PDF generado.
    ocultar_motivo = role in ("empresa_externa", "ute_manager", "proveedor")

    return {
        "id": getattr(pedido, "id", None),
        "estado": getattr(pedido, "estado", None),
        "tipo": getattr(pedido, "tipo", "salida") or "salida",
        "fecha_caducidad": getattr(pedido, "fecha_caducidad", None),
        "bloqueado": bool(getattr(pedido, "bloqueado", False)),
        "tratamiento_interno": bool(getattr(pedido, "tratamiento_interno", False)),
        "solicitante_username": getattr(pedido, "solicitante_username", None),
        "nota": getattr(pedido, "nota", None),
        "distrito_destino": getattr(pedido, "distrito_destino", None),
        "barrio_destino": getattr(pedido, "barrio_destino", None),
        "direccion_destino": getattr(pedido, "direccion_destino", None),
        "created_at": getattr(pedido, "created_at", None),
        "aprobado_por": getattr(pedido, "aprobado_por", None),
        "aprobado_at": getattr(pedido, "aprobado_at", None),
        "denegado_por": getattr(pedido, "denegado_por", None),
        "denegado_at": getattr(pedido, "denegado_at", None),
        "motivo_denegacion": None if ocultar_motivo else getattr(pedido, "motivo_denegacion", None),
        "served_at": getattr(pedido, "served_at", None),
        "served_by": getattr(pedido, "served_by", None),
        # Estado 'mostrable' con la capa del proveedor (Solicitado/Leído/Aceptado/
        # Retrasado…). El 'estado' de arriba sigue siendo el interno derivado.
        "estado_efectivo": _estado_efectivo_pedido(pedido),
        "leido_at": getattr(pedido, "leido_at", None),
        "leido_por": getattr(pedido, "leido_por", None),
        "aceptado_at": getattr(pedido, "aceptado_at", None),
        "aceptado_por": getattr(pedido, "aceptado_por", None),
        "fecha_estimada_entrega": getattr(pedido, "fecha_estimada_entrega", None),
        "comentario_proveedor": getattr(pedido, "comentario_proveedor", None),
        # Modificación pendiente (si la hay): congela el pedido hasta decidirse.
        "modificacion_pendiente": _serialize_modificacion(_modificacion_pendiente(pedido)),
        "items": [
            {
                "id": getattr(item, "id", None),
                "producto_id": getattr(item, "producto_id", None),
                "tamano": getattr(item, "tamano", None),
                "cantidad": getattr(item, "cantidad", 0),
                "cantidad_servida": getattr(item, "cantidad_servida", 0),
                "cantidad_devuelta": getattr(item, "cantidad_devuelta", 0),
                # Unidades que aún se pueden devolver de esta línea (lo servido
                # menos lo ya devuelto). El frontend lo usa como tope del input.
                "devolvible": max(
                    float(getattr(item, "cantidad_servida", 0) or 0)
                    - float(getattr(item, "cantidad_devuelta", 0) or 0),
                    0,
                ),
                "estado_item": _item_estado(item),
                # Destino de la línea. Si la línea no lo tiene (pedidos antiguos
                # o de un solo destino), cae al destino del pedido.
                "distrito_destino": getattr(item, "distrito_destino", None) or getattr(pedido, "distrito_destino", None),
                "barrio_destino": getattr(item, "barrio_destino", None) or getattr(pedido, "barrio_destino", None),
                "direccion_destino": getattr(item, "direccion_destino", None) or getattr(pedido, "direccion_destino", None),
                # IDs/matrículas por unidad (árboles/palmeras de la UTE). Lista
                # de strings (una por unidad); huecos vacíos = sin ID asignado.
                "matriculas": _parse_matriculas(getattr(item, "matriculas", None)),
                "servicio_completo": int(getattr(item, "cantidad_servida", 0) or 0)
                >= int(getattr(item, "cantidad", 0) or 0),
                "producto_nombre_cientifico": getattr(getattr(item, "producto", None), "nombre_cientifico", None),
                "producto_nombre_natural": getattr(getattr(item, "producto", None), "nombre_natural", None),
                "producto_nombre": (
                    getattr(getattr(item, "producto", None), "nombre_cientifico", None)
                    or getattr(getattr(item, "producto", None), "nombre_natural", None)
                ),
                "producto_categoria": getattr(getattr(item, "producto", None), "categoria", None),
                "producto_subcategoria": getattr(getattr(item, "producto", None), "subcategoria", None),
                # Ficha de tratamiento adjunta a esta línea (fitosanitarios).
                "tiene_ficha": bool(getattr(item, "ficha_datos", None)),
                "movimientos_servicio": [
                    {
                        "movimiento_id": getattr(mov, "id", None),
                        "fecha_movimiento": getattr(mov, "fecha_movimiento", None),
                        "fecha_caducidad": getattr(mov, "fecha_caducidad", None),
                        "cantidad": getattr(mov, "cantidad", 0),
                        "tipo_movimiento": getattr(mov, "tipo_movimiento", None),
                        "es_devolucion_pedido": bool(getattr(mov, "es_devolucion_pedido", False)),
                        "origen_tipo": getattr(mov, "origen_tipo", None),
                        "destino_tipo": getattr(mov, "destino_tipo", None),
                        "zona_origen": getattr(mov, "zona_origen", None),
                        "tamano_origen": getattr(mov, "tamano_origen", None),
                        "zona_destino": getattr(mov, "zona_destino", None),
                        "tamano_destino": getattr(mov, "tamano_destino", None),
                        "distrito_destino": getattr(mov, "distrito_destino", None),
                        "barrio_destino": getattr(mov, "barrio_destino", None),
                        "direccion_destino": getattr(mov, "direccion_destino", None),
                        "uuid_lote": getattr(mov, "uuid_lote", None),
                        "created_by": getattr(mov, "created_by", None),
                    }
                    for mov in sorted(
                        safeArray(getattr(item, "movimientos", [])),
                        key=lambda x: getattr(x, "fecha_movimiento", datetime.min),
                        reverse=True,
                    )
                ],
            }
            for item in items
        ],
        # Non-fatal advisories collected during the current request.
        # Frontend reads this and surfaces a soft toast.  Defaults to None
        # so listing endpoints (where we don't track warnings) stay clean.
        "email_warnings": list(warnings) if warnings else None,
    }



# =============================
# HEALTH
# =============================
@app.get("/")
def root():
    return {"status": "ok"}


@app.get("/ping")
def ping():
    return {"message": "pong"}


# =============================
# AUTH
# =============================


@app.get("/auth/me")
def auth_me(current_user: Usuario = Depends(get_current_user)):
    return {
        "id": current_user.id,
        "username": current_user.username,
        "email": current_user.email,
        "rol": current_user.rol,
        "status": current_user.status,
    }


# =============================
# PRODUCTOS
# =============================
@app.get("/productos")
def get_productos(
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    """
    Listado de productos con stock agregado y lotes vivos.

    OPTIMIZADO (sin N+1):
      - 1 query para productos.
      - 1 query para TODOS los inventarios de esos productos.
      - 1 query con window function para TODAS las caducidades.
    Total: 3 queries independientemente del número de productos.
    """
    rol_user = (user.rol or "").strip().lower()
    today = datetime.utcnow().date()
    warning_limit = today + timedelta(days=7)

    # ---------- 1. Productos ----------
    productos_q = db.query(Producto)
    if rol_user in ("empresa_externa", "ute_manager"):
        productos_q = productos_q.filter(
            or_(Producto.es_interno.is_(None), Producto.es_interno == False)
        )
    productos = productos_q.order_by(Producto.nombre_cientifico.asc()).all()

    if not productos:
        return []

    product_ids = [p.id for p in productos]

    # Reservas vigentes (stock comprometido por pedidos de salida vivos).
    reservas_map = _reservas_por_producto_tamano(db)

    # ---------- 2. Todos los inventarios en una sola query ----------
    inventarios_all = (
        db.query(InventarioLote)
        .filter(InventarioLote.producto_id.in_(product_ids))
        .all()
    )

    inv_by_product: dict[int, list[InventarioLote]] = {}
    for inv in inventarios_all:
        inv_by_product.setdefault(inv.producto_id, []).append(inv)

    # ---------- 3. Caducidad de cada (uuid_lote, producto, zona, tamano) en una sola query ----------
    # Usamos ROW_NUMBER() para quedarnos con el movimiento más reciente por combinación.
    from sqlalchemy import desc as _desc

    rn = (
        func.row_number()
        .over(
            partition_by=(
                MovimientoLoteDetalle.uuid_lote,
                MovimientoLoteDetalle.producto_id,
                MovimientoLoteDetalle.zona_destino,
                MovimientoLoteDetalle.tamano_destino,
            ),
            order_by=(_desc(Movimiento.fecha_movimiento), _desc(Movimiento.id)),
        )
        .label("rn")
    )

    sub = (
        db.query(
            MovimientoLoteDetalle.uuid_lote.label("uuid_lote"),
            MovimientoLoteDetalle.producto_id.label("producto_id"),
            MovimientoLoteDetalle.zona_destino.label("zona"),
            MovimientoLoteDetalle.tamano_destino.label("tamano"),
            Movimiento.fecha_caducidad.label("fecha_caducidad"),
            rn,
        )
        .join(Movimiento, Movimiento.id == MovimientoLoteDetalle.movimiento_id)
        .filter(Movimiento.fecha_caducidad.isnot(None))
        .filter(MovimientoLoteDetalle.producto_id.in_(product_ids))
        .subquery()
    )

    caducidad_rows = db.query(sub).filter(sub.c.rn == 1).all()

    cad_map: dict[tuple, date] = {
        (r.uuid_lote, r.producto_id, r.zona, r.tamano): r.fecha_caducidad
        for r in caducidad_rows
    }

    # ---------- 4. Construcción de la respuesta (todo en memoria, sin más DB) ----------
    out = []

    for p in productos:
        invs = inv_by_product.get(p.id, [])

        # Stock total: TODO el stock vivo del producto (sin filtrar por
        # fecha_disponibilidad). Si una entrada M35 marcó una fecha futura,
        # el stock se sigue contando aquí porque conceptualmente "está en el
        # vivero". La distinción de "disponible para servir AHORA" se aplica
        # en validaciones específicas de movimientos / pedidos, no en el
        # listado general.
        stock_total = 0
        stock_by_size: dict[str, int] = {}
        # Stock que AÚN NO está disponible por tener fecha de disponibilidad
        # futura (entradas M35 en maduración). Se cuenta como stock del vivero
        # (stock_by_size) pero NO como disponible para pedir/reservar.
        no_disp_by_size: dict[str, float] = {}
        for inv in invs:
            cantidad = float(inv.cantidad_disponible or 0)
            if cantidad <= 0:
                continue
            stock_total += cantidad
            tam = (inv.tamano or "").strip()
            if tam:
                stock_by_size[tam] = stock_by_size.get(tam, 0) + cantidad
                fdisp = getattr(inv, "fecha_disponibilidad", None)
                if fdisp is not None and fdisp > today:
                    no_disp_by_size[tam] = no_disp_by_size.get(tam, 0.0) + cantidad

        # Lotes vivos para mostrar caducidades: cantidad > 0 (sin filtrar por disponibilidad)
        lotes = []
        alertas_caducidad = []
        for inv in invs:
            cantidad = float(inv.cantidad_disponible or 0)
            if cantidad <= 0:
                continue
            fecha_cad = cad_map.get((inv.uuid_lote, p.id, inv.zona, inv.tamano))
            if not fecha_cad:
                continue

            if fecha_cad < today:
                estado = "caducado"
            elif fecha_cad <= warning_limit:
                estado = "proximo_a_caducar"
            else:
                estado = "vigente"

            lote_info = {
                "uuid_lote": inv.uuid_lote,
                "zona": inv.zona,
                "tamano": inv.tamano,
                "cantidad_disponible": cantidad,
                "fecha_caducidad": fecha_cad.isoformat(),
                "fecha_disponibilidad": inv.fecha_disponibilidad.isoformat() if inv.fecha_disponibilidad else None,
                "estado": estado,
            }

            lotes.append(lote_info)
            if fecha_cad <= warning_limit:
                alertas_caducidad.append(lote_info)

        # Disponible por tamaño = stock real − reservado − stock con fecha de
        # disponibilidad futura. Además se excluyen los tamaños que por reglas de
        # la planta NO cuentan como disponibles (semillero siempre; arbustos <M20;
        # árboles/palmeras <M35). Esos tamaños no se pueden pedir ni servir.
        reservado_total = 0.0
        no_disponible_total = 0.0
        disponible_by_size: dict[str, float] = {}
        for tam, qty in stock_by_size.items():
            if not _tamano_disponible_planta(p.categoria, p.subcategoria, tam):
                continue
            res = float(reservas_map.get((p.id, _norm_tam(tam)), 0.0))
            futuro = float(no_disp_by_size.get(tam, 0.0))
            reservado_total += min(res, qty)
            no_disponible_total += futuro
            disponible_by_size[tam] = max(qty - res - futuro, 0)
        disponible_total = sum(disponible_by_size.values())

        item = {
            "id": p.id,
            "nombre_cientifico": p.nombre_cientifico,
            "nombre_natural": p.nombre_natural,
            "nombre": p.nombre_natural or p.nombre_cientifico,
            "categoria": p.categoria,
            "subcategoria": p.subcategoria,
            "stock": stock_total,
            "stock_by_size": stock_by_size,
            "reservado": reservado_total,
            "no_disponible": no_disponible_total,
            "no_disponible_by_size": no_disp_by_size,
            "disponible": disponible_total,
            "disponible_by_size": disponible_by_size,
            "alertas_caducidad": alertas_caducidad,
            "lotes": lotes,
            # La UTE necesita esta etiqueta para localizar los complementos de árbol.
            "complemento_arbol": getattr(p, "complemento_arbol", None),
        }

        if rol_user not in ("empresa_externa", "ute_manager"):
            item["stock_minimo"] = p.stock_minimo
            item["es_interno"] = bool(getattr(p, "es_interno", False))
            _precio = getattr(p, "precio", None)
            item["precio"] = float(_precio) if _precio is not None else None

        out.append(item)

    return out


# =============================
# PRODUCTOS - ES_INTERNO
# =============================
class ProductoInternoUpdate(BaseModel):
    es_interno: bool


@app.patch("/productos/{producto_id}/es-interno")
def actualizar_producto_interno(
    producto_id: int,
    payload: ProductoInternoUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager"])),
):
    producto = db.query(Producto).filter(Producto.id == producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    producto.es_interno = bool(payload.es_interno)
    db.commit()
    db.refresh(producto)

    return {
        "id": producto.id,
        "nombre_cientifico": producto.nombre_cientifico,
        "es_interno": bool(producto.es_interno),
    }


# =============================
# PRODUCTOS - CRUD
# =============================
# Slugs válidos para la etiqueta de complemento de árbol.
_COMPLEMENTO_ARBOL_SLUGS = {"tutores", "travesanos", "clavos", "cinta", "hebillas"}


def _norm_complemento_arbol(v: Optional[str]) -> Optional[str]:
    """Normaliza/valida el slug de complemento. "" o None → None."""
    if v is None:
        return None
    s = str(v).strip().lower()
    if s == "":
        return None
    if s not in _COMPLEMENTO_ARBOL_SLUGS:
        raise HTTPException(status_code=400, detail=f"Complemento de árbol inválido: {v}")
    return s


class ProductoCreate(BaseModel):
    nombre_cientifico: str
    nombre_natural: Optional[str] = None
    categoria: str
    subcategoria: str
    stock_minimo: int = 0
    es_interno: bool = False
    precio: Optional[float] = None
    complemento_arbol: Optional[str] = None


class ProductoUpdate(BaseModel):
    nombre_cientifico: Optional[str] = None
    nombre_natural: Optional[str] = None
    categoria: Optional[str] = None
    subcategoria: Optional[str] = None
    stock_minimo: Optional[int] = None
    es_interno: Optional[bool] = None
    precio: Optional[float] = None
    complemento_arbol: Optional[str] = None


def _producto_dict(p: Producto) -> dict:
    precio = getattr(p, "precio", None)
    return {
        "id": p.id,
        "nombre_cientifico": p.nombre_cientifico,
        "nombre_natural": p.nombre_natural,
        "categoria": p.categoria,
        "subcategoria": p.subcategoria,
        "stock_minimo": int(p.stock_minimo or 0),
        "es_interno": bool(getattr(p, "es_interno", False)),
        "precio": float(precio) if precio is not None else None,
        "complemento_arbol": getattr(p, "complemento_arbol", None),
    }


@app.post("/productos")
def crear_producto(
    payload: ProductoCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico"])),
):
    nombre_c = (payload.nombre_cientifico or "").strip()
    if not nombre_c:
        raise HTTPException(status_code=400, detail="El nombre científico es obligatorio")
    if not (payload.categoria or "").strip():
        raise HTTPException(status_code=400, detail="La categoría es obligatoria")
    if not (payload.subcategoria or "").strip():
        raise HTTPException(status_code=400, detail="La subcategoría es obligatoria")

    existente = db.query(Producto).filter(func.lower(Producto.nombre_cientifico) == nombre_c.lower()).first()
    if existente:
        raise HTTPException(status_code=409, detail=f"Ya existe un producto con nombre científico '{nombre_c}'")

    if payload.precio is not None and payload.precio < 0:
        raise HTTPException(status_code=400, detail="El precio no puede ser negativo")

    p = Producto(
        nombre_cientifico=nombre_c,
        nombre_natural=(payload.nombre_natural or "").strip() or None,
        categoria=payload.categoria.strip(),
        subcategoria=payload.subcategoria.strip(),
        stock_minimo=int(payload.stock_minimo or 0),
        es_interno=bool(payload.es_interno),
        precio=payload.precio,
        complemento_arbol=_norm_complemento_arbol(payload.complemento_arbol),
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return _producto_dict(p)


@app.put("/productos/{producto_id}")
def actualizar_producto(
    producto_id: int,
    payload: ProductoUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico"])),
):
    producto = db.query(Producto).filter(Producto.id == producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    if payload.nombre_cientifico is not None:
        nc = payload.nombre_cientifico.strip()
        if not nc:
            raise HTTPException(status_code=400, detail="El nombre científico no puede estar vacío")
        duplicado = (
            db.query(Producto)
            .filter(func.lower(Producto.nombre_cientifico) == nc.lower(), Producto.id != producto_id)
            .first()
        )
        if duplicado:
            raise HTTPException(status_code=409, detail=f"Ya existe otro producto con nombre científico '{nc}'")
        producto.nombre_cientifico = nc

    if payload.nombre_natural is not None:
        producto.nombre_natural = payload.nombre_natural.strip() or None
    if payload.categoria is not None:
        nueva_cat = payload.categoria.strip()
        if not nueva_cat:
            raise HTTPException(status_code=400, detail="La categoría no puede estar vacía")
        producto.categoria = nueva_cat
    if payload.subcategoria is not None:
        nueva_sub = payload.subcategoria.strip()
        if not nueva_sub:
            raise HTTPException(status_code=400, detail="La subcategoría no puede estar vacía")
        producto.subcategoria = nueva_sub
    if payload.stock_minimo is not None:
        if payload.stock_minimo < 0:
            raise HTTPException(status_code=400, detail="El stock mínimo no puede ser negativo")
        producto.stock_minimo = int(payload.stock_minimo)
    if payload.es_interno is not None:
        producto.es_interno = bool(payload.es_interno)
    if payload.precio is not None:
        if payload.precio < 0:
            raise HTTPException(status_code=400, detail="El precio no puede ser negativo")
        producto.precio = payload.precio
    if payload.complemento_arbol is not None:
        producto.complemento_arbol = _norm_complemento_arbol(payload.complemento_arbol)

    db.commit()
    db.refresh(producto)
    return _producto_dict(producto)


@app.get("/productos/{producto_id}/ficha")
def ficha_producto(
    producto_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    """Ficha de un producto: distribución del stock por zona/tamaño y su historial
    de movimientos. La empresa externa no ve ni distribución ni movimientos."""
    p = db.query(Producto).filter(Producto.id == producto_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    rol = (current_user.rol or "").strip().lower()
    if rol in ("empresa_externa", "ute_manager"):
        return {"distribucion": [], "movimientos": []}

    # Distribución: inventario físico por zona + tamaño (suma), solo con cantidad > 0.
    inv_rows = (
        db.query(
            InventarioLote.zona,
            InventarioLote.tamano,
            func.sum(InventarioLote.cantidad_disponible).label("cantidad"),
        )
        .filter(InventarioLote.producto_id == producto_id)
        .filter(InventarioLote.cantidad_disponible > 0)
        .group_by(InventarioLote.zona, InventarioLote.tamano)
        .all()
    )
    distribucion = [
        {"zona": z, "tamano": t, "cantidad": float(c or 0)}
        for (z, t, c) in inv_rows
        if float(c or 0) > 0
    ]
    distribucion.sort(key=lambda d: (str(d["zona"] or ""), str(d["tamano"] or "")))

    # Movimientos del producto (más recientes primero; límite razonable).
    movs = (
        db.query(Movimiento)
        .filter(Movimiento.producto_id == producto_id)
        .order_by(Movimiento.id.desc())
        .limit(300)
        .all()
    )
    movimientos = [
        {
            "id": m.id,
            "tipo_movimiento": m.tipo_movimiento,
            "cantidad": float(m.cantidad or 0),
            "origen_tipo": m.origen_tipo,
            "destino_tipo": m.destino_tipo,
            "zona_origen": m.zona_origen,
            "zona_destino": m.zona_destino,
            "tamano_origen": m.tamano_origen,
            "tamano_destino": m.tamano_destino,
            "fecha_movimiento": m.fecha_movimiento,
            "distrito_destino": m.distrito_destino,
            "barrio_destino": m.barrio_destino,
            "direccion_destino": m.direccion_destino,
            "observaciones": getattr(m, "observaciones", None),
            "created_by": getattr(m, "created_by", None),
        }
        for m in movs
    ]
    return {"distribucion": distribucion, "movimientos": movimientos}


@app.delete("/productos/{producto_id}")
def eliminar_producto(
    producto_id: int,
    force: bool = False,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico"])),
):
    producto = db.query(Producto).filter(Producto.id == producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    # ── Borrado FORZADO (solo admin): elimina el producto y TODO su historial ──
    if force:
        role = (current_user.rol or "").strip().lower()
        if role != "admin":
            raise HTTPException(
                status_code=403,
                detail="Solo un administrador puede forzar el borrado de un producto con historial.",
            )
        # Cascada manual respetando las claves foráneas.
        movs = db.query(Movimiento).filter(Movimiento.producto_id == producto_id).all()
        for mov in movs:
            db.query(MovimientoLoteDetalle).filter(MovimientoLoteDetalle.movimiento_id == mov.id).delete(synchronize_session=False)
        db.query(MovimientoLoteDetalle).filter(MovimientoLoteDetalle.producto_id == producto_id).delete(synchronize_session=False)
        db.query(Movimiento).filter(Movimiento.producto_id == producto_id).delete(synchronize_session=False)
        db.query(PedidoModificacionItem).filter(PedidoModificacionItem.producto_id == producto_id).delete(synchronize_session=False)
        db.query(PedidoItem).filter(PedidoItem.producto_id == producto_id).delete(synchronize_session=False)
        db.query(InventarioLote).filter(InventarioLote.producto_id == producto_id).delete(synchronize_session=False)
        db.query(Lote).filter(Lote.producto_id == producto_id).delete(synchronize_session=False)
        db.delete(producto)
        db.commit()
        return {"ok": True, "id": producto_id, "forced": True}

    # No se puede eliminar si hay inventario vivo
    inv_con_stock = (
        db.query(InventarioLote)
        .filter(InventarioLote.producto_id == producto_id, InventarioLote.cantidad_disponible > 0)
        .count()
    )
    if inv_con_stock > 0:
        raise HTTPException(
            status_code=400,
            detail="No se puede eliminar: el producto tiene inventario vivo. Mueve o da de baja su stock primero.",
        )

    # Si tiene movimientos históricos, bloquear delete real y sugerir ocultar/inactivo
    mov_count = db.query(Movimiento).filter(Movimiento.producto_id == producto_id).count()
    ped_items_count = db.query(PedidoItem).filter(PedidoItem.producto_id == producto_id).count()
    if mov_count > 0 or ped_items_count > 0:
        raise HTTPException(
            status_code=400,
            detail="No se puede eliminar: el producto tiene historial de movimientos o pedidos. Márcalo como interno para ocultarlo a la empresa externa.",
        )

    db.delete(producto)
    db.commit()
    return {"ok": True, "id": producto_id}


# =============================
# PRODUCTOS - IMPORT CSV / EXCEL
# =============================
def _parse_bool(value) -> bool:
    if value is None:
        return False
    s = str(value).strip().lower()
    return s in ("true", "1", "yes", "si", "sí", "y", "t", "verdadero")


@app.post("/productos/import")
async def importar_productos(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico"])),
):
    try:
        import pandas as pd  # lazy import
    except ImportError:
        raise HTTPException(status_code=500, detail="pandas no está instalado en el backend")

    try:
        content = await file.read()
        name = (file.filename or "").lower()
        buf = io.BytesIO(content)
        if name.endswith(".csv"):
            df = pd.read_csv(buf)
        elif name.endswith((".xlsx", ".xls")):
            df = pd.read_excel(buf)
        else:
            # Intenta CSV por defecto
            df = pd.read_csv(buf)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"No se pudo leer el archivo: {e}")

    # Normaliza columnas (acepta varias variantes)
    alias = {
        "nombre_cientifico": ["nombre_cientifico", "nombre cientifico", "nombre científico", "cientifico"],
        "nombre_natural":    ["nombre_natural", "nombre natural", "nombre comun", "nombre común", "comun"],
        "categoria":         ["categoria", "categoría"],
        "subcategoria":      ["subcategoria", "subcategoría"],
        "stock_minimo":      ["stock_minimo", "stock mínimo", "stock minimo", "minimo"],
        "es_interno":        ["es_interno", "interno", "internal"],
    }

    cols_lower = {str(c).strip().lower(): c for c in df.columns}
    resolved = {}
    for canon, opts in alias.items():
        for o in opts:
            if o.lower() in cols_lower:
                resolved[canon] = cols_lower[o.lower()]
                break

    if "nombre_cientifico" not in resolved:
        raise HTTPException(status_code=400, detail="El archivo debe incluir la columna 'nombre_cientifico'")
    if "categoria" not in resolved:
        raise HTTPException(status_code=400, detail="El archivo debe incluir la columna 'categoria'")
    if "subcategoria" not in resolved:
        raise HTTPException(status_code=400, detail="El archivo debe incluir la columna 'subcategoria'")

    insertados = 0
    actualizados = 0
    saltados = 0
    errores = []

    for idx, row in df.iterrows():
        try:
            nc = str(row[resolved["nombre_cientifico"]]).strip()
            if not nc or nc.lower() == "nan":
                saltados += 1
                continue

            natural = None
            if "nombre_natural" in resolved:
                v = row[resolved["nombre_natural"]]
                if v is not None and str(v).strip().lower() != "nan":
                    natural = str(v).strip() or None

            cat = str(row[resolved["categoria"]]).strip()
            sub = str(row[resolved["subcategoria"]]).strip()
            if not cat or not sub or cat.lower() == "nan" or sub.lower() == "nan":
                errores.append(f"Fila {idx + 2}: categoría o subcategoría vacía")
                saltados += 1
                continue

            minimo = 0
            if "stock_minimo" in resolved:
                try:
                    v = row[resolved["stock_minimo"]]
                    minimo = int(float(v)) if v is not None and str(v).strip().lower() != "nan" else 0
                except (ValueError, TypeError):
                    minimo = 0
                if minimo < 0:
                    minimo = 0

            interno = False
            if "es_interno" in resolved:
                interno = _parse_bool(row[resolved["es_interno"]])

            existente = (
                db.query(Producto)
                .filter(func.lower(Producto.nombre_cientifico) == nc.lower())
                .first()
            )
            if existente:
                existente.nombre_natural = natural
                existente.categoria = cat
                existente.subcategoria = sub
                existente.stock_minimo = minimo
                existente.es_interno = interno
                actualizados += 1
            else:
                p = Producto(
                    nombre_cientifico=nc,
                    nombre_natural=natural,
                    categoria=cat,
                    subcategoria=sub,
                    stock_minimo=minimo,
                    es_interno=interno,
                )
                db.add(p)
                insertados += 1
        except Exception as e:
            errores.append(f"Fila {idx + 2}: {e}")
            saltados += 1

    db.commit()

    return {
        "ok": True,
        "insertados": insertados,
        "actualizados": actualizados,
        "saltados": saltados,
        "errores": errores[:50],  # no devolver listas enormes
    }


# =============================
# PEDIDOS
# =============================
@app.get("/pedidos")
def get_pedidos(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero", "proveedor"])),
):
    # Transiciona pedidos vencidos y repara los que ya están totalmente
    # servidos pero quedaron colgados en APROBADO_PARCIAL, antes de listar.
    _transicionar_pedidos_caducados(db)
    _transicionar_pedidos_servidos(db)

    rol = (current_user.rol or "").strip().lower()
    # Eager-loading para evitar N+1: los items, su producto y sus movimientos se
    # cargan en pocas consultas en vez de una por cada item al serializar.
    q = db.query(Pedido).options(
        selectinload(Pedido.items).selectinload(PedidoItem.producto),
        selectinload(Pedido.items).selectinload(PedidoItem.movimientos),
        selectinload(Pedido.modificaciones).selectinload(PedidoModificacion.items).selectinload(PedidoModificacionItem.producto),
    )

    # Empresa externa: ve dos tipos de pedidos.
    #   1) Sus propios pedidos (cualquier estado), independientemente del tipo.
    #   2) Pedidos de reposición que ya tengan items aprobados (APROBADO,
    #      APROBADO_PARCIAL o SERVIDO) — son los que puede empezar a servir.
    #      APROBADO_PARCIAL se incluye para no perder la esencia de la
    #      aprobación parcial: el proveedor puede servir los items ya
    #      aprobados aunque queden otros pendientes de decisión.
    if rol in ("empresa_externa", "ute_manager"):
        q = q.filter(
            or_(
                # Caso 1: sus propios pedidos
                Pedido.solicitante_username == current_user.username,
                # Caso 2: reposiciones con items servibles
                and_(
                    func.lower(Pedido.tipo) == "reposicion",
                    func.upper(Pedido.estado).in_(SERVICEABLE_STATES),
                ),
            )
        )

    # Proveedor: rol estrictamente de consulta y servicio.  Solo ve los
    # pedidos de REPOSICIÓN con al menos un item aprobado o servido.
    # Nunca pedidos de salida, ni reposiciones aún sin aprobación.
    if rol == "proveedor":
        q = q.filter(
            and_(
                func.lower(Pedido.tipo) == "reposicion",
                func.upper(Pedido.estado).in_(SERVICEABLE_STATES),
            )
        )

    pedidos = q.order_by(Pedido.id.desc()).all()
    out = [_pedido_to_dict(p, viewer_role=rol) for p in pedidos]
    # For proveedor: after filtering items, drop pedidos that ended up with
    # zero visible lines (e.g. all approved items already SERVIDO and the
    # rest were denied — nothing left for them to act on or audit).
    if rol == "proveedor":
        out = [p for p in out if p.get("items")]
    return out


@app.post("/pedidos")
def create_pedido(
    payload: PedidoCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    if not payload.items or len(payload.items) == 0:
        raise HTTPException(status_code=400, detail="Debes añadir al menos una línea al pedido")

    tipo_pedido = (payload.tipo or "salida").strip().lower()
    if tipo_pedido not in ("salida", "reposicion"):
        raise HTTPException(status_code=400, detail="Tipo de pedido inválido")

    # Permiso por rol para pedidos de reposición: solo personal interno del
    # vivero (admin, manager, técnico, gestor_vivero). Empresa externa NO
    # puede generar pedidos de reposición: ella los recibe y los sirve.
    user_role = (current_user.rol or "").strip().lower()
    if tipo_pedido == "reposicion" and user_role in ("empresa_externa", "ute_manager"):
        raise HTTPException(
            status_code=403,
            detail="Las empresas externas no pueden crear pedidos de reposición.",
        )

    if tipo_pedido == "salida":
        if not payload.distrito_destino or not payload.barrio_destino or not payload.direccion_destino:
            raise HTTPException(status_code=400, detail="Debes indicar distrito, barrio y dirección de destino")

    # Transiciona pedidos vencidos para que su stock deje de contar como
    # reservado, y calcula las reservas vigentes una sola vez.
    if tipo_pedido == "salida":
        _transicionar_pedidos_caducados(db)
        reservas_map = _reservas_por_producto_tamano(db)
    else:
        reservas_map = {}
    solicitado_local: dict = {}

    for item in payload.items:
        if item.cantidad <= 0:
            raise HTTPException(status_code=400, detail="Todas las cantidades deben ser mayores que 0")

        if not item.tamano or not str(item.tamano).strip():
            raise HTTPException(status_code=400, detail="Cada línea del pedido debe incluir un tamaño")

        producto = db.query(Producto).filter(Producto.id == item.producto_id).first()
        if not producto:
            raise HTTPException(status_code=404, detail=f"Producto no encontrado: {item.producto_id}")

        if tipo_pedido == "salida":
            if not _tamano_disponible_planta(producto.categoria, producto.subcategoria, item.tamano):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{producto.nombre_cientifico}: el tamaño {item.tamano} no está "
                        f"disponible para pedidos (semillero o tamaño insuficiente para su tipo)."
                    ),
                )
            stock_total = _stock_total_producto_tamano(db, item.producto_id, item.tamano)
            key = (int(item.producto_id), _norm_tam(item.tamano))
            reservado = float(reservas_map.get(key, 0.0))
            ya_pedido = float(solicitado_local.get(key, 0.0))
            disponible = stock_total - reservado - ya_pedido

            if item.cantidad > disponible:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Stock insuficiente para {producto.nombre_cientifico} "
                        f"en tamaño {item.tamano}. Disponible={disponible:g} "
                        f"(stock {stock_total:g} − {reservado:g} reservado por otros pedidos), "
                        f"solicitado={item.cantidad:g}"
                    ),
                )
            solicitado_local[key] = ya_pedido + float(item.cantidad)

    # "Bloquear materiales": solo manager/admin, y solo en pedidos de salida.
    # Reserva el material con caducidad de 1 AÑO en vez de 15 días (p. ej. para
    # una obra futura). Para cualquier otro rol o tipo, se ignora.
    bloqueo = (
        bool(getattr(payload, "bloquear_materiales", False))
        and user_role in ("manager", "admin")
        and tipo_pedido == "salida"
    )

    # Caducidad: por defecto 15 días desde la creación; con "bloqueo" = 1 año.
    # Si nadie gestiona/recoge en ese plazo, el material se libera.
    fecha_cad_pedido = datetime.utcnow().date() + timedelta(days=365 if bloqueo else 15)

    pedido = Pedido(
        solicitante_username=current_user.username,
        estado="RESERVA",
        tipo=tipo_pedido,
        nota=payload.nota,
        distrito_destino=payload.distrito_destino if tipo_pedido == "salida" else None,
        barrio_destino=payload.barrio_destino if tipo_pedido == "salida" else None,
        direccion_destino=payload.direccion_destino if tipo_pedido == "salida" else None,
        fecha_caducidad=fecha_cad_pedido,
        bloqueado=bloqueo,
    )
    db.add(pedido)
    db.flush()

    for item in payload.items:
        # Destino efectivo de la línea: el propio de la línea (pedidos con
        # varios destinos) o, si no lo trae, el del pedido (un solo destino).
        if tipo_pedido == "salida":
            it_distrito = item.distrito_destino or payload.distrito_destino or None
            it_barrio = item.barrio_destino or payload.barrio_destino or None
            it_direccion = item.direccion_destino or payload.direccion_destino or None
        else:
            it_distrito = it_barrio = it_direccion = None
        db.add(
            PedidoItem(
                pedido_id=pedido.id,
                producto_id=item.producto_id,
                tamano=item.tamano,
                cantidad=item.cantidad,
                cantidad_servida=0,
                distrito_destino=it_distrito,
                barrio_destino=it_barrio,
                direccion_destino=it_direccion,
                # Matrículas solo tienen sentido en salidas (árboles/palmeras UTE).
                matriculas=(
                    _normalize_matriculas(item.matriculas)
                    if tipo_pedido == "salida"
                    else None
                ),
            )
        )

    db.commit()
    db.refresh(pedido)

    # Aviso por email a los managers DESACTIVADO a petición del cliente: al
    # crear un pedido NO se envía ningún correo. (La notificación de decisión
    # del pedido —aprobado/denegado— se mantiene intacta.)
    return _pedido_to_dict(pedido)


@app.put("/pedidos/{pedido_id}")
def update_pedido(
    pedido_id: int,
    payload: PedidoCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    _asegurar_no_caducado(pedido, db)

    es_admin = (current_user.rol or "").strip().lower() == "admin"
    estado_normalizado = (pedido.estado or "").upper()
    # Por defecto solo se editan pedidos en RESERVA. El admin (y SOLO el admin)
    # puede además editar directamente un pedido ya APROBADO, sin pasar por el
    # ciclo de solicitud+decisión de modificaciones; el pedido se mantiene
    # APROBADO tras la edición.
    editar_aprobado = estado_normalizado == "APROBADO" and es_admin
    if estado_normalizado != "RESERVA" and not editar_aprobado:
        if estado_normalizado == "APROBADO":
            raise HTTPException(status_code=403, detail="Solo un administrador puede editar un pedido ya aprobado.")
        raise HTTPException(status_code=400, detail="Solo se pueden editar pedidos en estado RESERVA (o aprobados, si eres administrador).")
    if editar_aprobado and _modificacion_pendiente(pedido) is not None:
        raise HTTPException(status_code=400, detail="Este pedido tiene una modificación pendiente de decidir.")

    if not payload.items or len(payload.items) == 0:
        raise HTTPException(status_code=400, detail="Debes añadir al menos una línea al pedido")

    tipo_pedido = (getattr(pedido, "tipo", "salida") or "salida").strip().lower()

    if tipo_pedido == "salida":
        if not payload.distrito_destino or not payload.barrio_destino or not payload.direccion_destino:
            raise HTTPException(status_code=400, detail="Debes indicar distrito, barrio y dirección de destino")

    # Reservas vigentes EXCLUYENDO este pedido (sus propias líneas no cuentan
    # contra sí mismo al re-editarlo).
    if tipo_pedido == "salida":
        _transicionar_pedidos_caducados(db)
        reservas_map = _reservas_por_producto_tamano(db, exclude_pedido_id=pedido_id)
    else:
        reservas_map = {}
    solicitado_local: dict = {}

    for item in payload.items:
        if item.cantidad <= 0:
            raise HTTPException(status_code=400, detail="Todas las cantidades deben ser mayores que 0")

        if not item.tamano or not str(item.tamano).strip():
            raise HTTPException(status_code=400, detail="Cada línea del pedido debe incluir un tamaño")

        producto = db.query(Producto).filter(Producto.id == item.producto_id).first()
        if not producto:
            raise HTTPException(status_code=404, detail=f"Producto no encontrado: {item.producto_id}")

        if tipo_pedido == "salida":
            if not _tamano_disponible_planta(producto.categoria, producto.subcategoria, item.tamano):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{producto.nombre_cientifico}: el tamaño {item.tamano} no está "
                        f"disponible para pedidos (semillero o tamaño insuficiente para su tipo)."
                    ),
                )
            stock_total = _stock_total_producto_tamano(db, item.producto_id, item.tamano)
            key = (int(item.producto_id), _norm_tam(item.tamano))
            reservado = float(reservas_map.get(key, 0.0))
            ya_pedido = float(solicitado_local.get(key, 0.0))
            disponible = stock_total - reservado - ya_pedido

            if item.cantidad > disponible:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Stock insuficiente para {producto.nombre_cientifico} "
                        f"en tamaño {item.tamano}. Disponible={disponible:g} "
                        f"(stock {stock_total:g} − {reservado:g} reservado por otros pedidos), "
                        f"solicitado={item.cantidad:g}"
                    ),
                )
            solicitado_local[key] = ya_pedido + float(item.cantidad)

    pedido.nota = payload.nota
    if tipo_pedido == "salida":
        pedido.distrito_destino = payload.distrito_destino
        pedido.barrio_destino = payload.barrio_destino
        pedido.direccion_destino = payload.direccion_destino

    for existing in list(pedido.items):
        db.delete(existing)

    db.flush()

    # Al editar un pedido APROBADO (solo admin) las nuevas líneas conservan el
    # estado APROBADO para que el pedido siga aprobado y servible; en RESERVA
    # las líneas nacen como RESERVA (comportamiento de siempre).
    nuevo_estado_item = "APROBADO" if editar_aprobado else "RESERVA"

    for item in payload.items:
        if tipo_pedido == "salida":
            it_distrito = item.distrito_destino or payload.distrito_destino or None
            it_barrio = item.barrio_destino or payload.barrio_destino or None
            it_direccion = item.direccion_destino or payload.direccion_destino or None
        else:
            it_distrito = it_barrio = it_direccion = None
        db.add(
            PedidoItem(
                pedido_id=pedido.id,
                producto_id=item.producto_id,
                tamano=item.tamano,
                cantidad=item.cantidad,
                cantidad_servida=0,
                estado_item=nuevo_estado_item,
                distrito_destino=it_distrito,
                barrio_destino=it_barrio,
                direccion_destino=it_direccion,
                # Preserva los IDs/matrículas por unidad al editar (árboles/palmeras).
                matriculas=(
                    _normalize_matriculas(item.matriculas)
                    if tipo_pedido == "salida"
                    else None
                ),
            )
        )

    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/{pedido_id}/cancelar")
def cancelar_pedido_endpoint(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    _asegurar_no_caducado(pedido, db)

    estado = (pedido.estado or "").upper()
    if estado != "RESERVA":
        raise HTTPException(status_code=400, detail="Solo se pueden cancelar pedidos en estado RESERVA")

    pedido.estado = "CANCELADO"
    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.delete("/pedidos/{pedido_id}")
def eliminar_pedido(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Elimina por completo un pedido y todas sus dependencias (líneas,
    movimientos y sus detalles por lote, y solicitudes de modificación).
    Solo administrador — pensado para limpiar pedidos de prueba."""
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    # 1) Movimientos del pedido (su detalle por lote se borra en cascada).
    movs = db.query(Movimiento).filter(Movimiento.pedido_id == pedido_id).all()
    for mov in movs:
        db.query(MovimientoLoteDetalle).filter(MovimientoLoteDetalle.movimiento_id == mov.id).delete(synchronize_session=False)
    db.query(Movimiento).filter(Movimiento.pedido_id == pedido_id).delete(synchronize_session=False)

    # 2) El pedido (líneas y modificaciones se borran en cascada por la relación).
    db.delete(pedido)
    db.commit()
    return {"ok": True, "deleted": pedido_id}


def _select_items_for_action(pedido: Pedido, item_ids):
    """
    Resolve which items the action targets.
      - item_ids = None or [] → ALL items currently in RESERVA (legacy
        "approve / deny whole pedido" semantics).
      - item_ids = [..]       → only items whose id is in the list AND
        whose `estado_item` is still RESERVA (already-decided items are
        immutable and silently skipped — never overwritten).

    Returns the list of PedidoItem rows to mutate.  Raises 400 if the
    caller passed item_ids that don't belong to the pedido at all.
    """
    items = list(getattr(pedido, "items", []) or [])
    items_by_id = {it.id: it for it in items}

    if not item_ids:
        return [it for it in items if _item_estado(it) == "RESERVA"]

    bogus = [iid for iid in item_ids if iid not in items_by_id]
    if bogus:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Items {bogus} no pertenecen al pedido.",
        )

    return [items_by_id[iid] for iid in item_ids if _item_estado(items_by_id[iid]) == "RESERVA"]


@app.post("/pedidos/{pedido_id}/aprobar", response_model=PedidoOut)
def aprobar_pedido(
    pedido_id: int,
    payload: PedidoActionRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager"])),
):
    """
    Approve a pedido — fully or partially.

    Body:
      - No `item_ids` (or empty) → approves every still-RESERVA item.
      - `item_ids: [int, ...]`   → approves only those items; the rest
        stay in RESERVA so the manager can decide them later.

    The pedido's aggregate `estado` is recomputed from its items:
    while any item remains RESERVA the pedido stays RESERVA (so it
    keeps showing up in the approvals queue).
    """
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()

    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pedido no encontrado.",
        )

    _asegurar_no_caducado(pedido, db)

    if (pedido.estado or "").upper() not in DECIDABLE_STATES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Solo se pueden aprobar items mientras el pedido tenga líneas en RESERVA.",
        )

    # Reposición pedidos: los aprueban manager o admin (el admin puede hacer de
    # todo). Salida pedidos: admin o manager vía require_roles de arriba.
    pedido_tipo = (pedido.tipo or "salida").strip().lower()
    user_role = (current_user.rol or "").strip().lower()
    if pedido_tipo == "reposicion" and user_role not in ("manager", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Solo un manager o un administrador puede aprobar pedidos de reposición.",
        )

    targets = _select_items_for_action(pedido, payload.item_ids)
    if not targets:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No hay items en RESERVA que aprobar en este pedido.",
        )

    now = datetime.utcnow()
    for item in targets:
        item.estado_item = "APROBADO"

    # Stamp the pedido's "approved by/at" the FIRST time any item is approved.
    if hasattr(pedido, "aprobado_por") and not getattr(pedido, "aprobado_por", None):
        pedido.aprobado_por = current_user.username
    if hasattr(pedido, "aprobado_at") and not getattr(pedido, "aprobado_at", None):
        pedido.aprobado_at = now
    if hasattr(pedido, "approved_by") and not getattr(pedido, "approved_by", None):
        pedido.approved_by = current_user.username
    if hasattr(pedido, "approved_at") and not getattr(pedido, "approved_at", None):
        pedido.approved_at = now

    recompute_pedido_estado(pedido)

    db.commit()
    db.refresh(pedido)

    # Notify solicitante + técnicos (+ proveedor for reposicion).
    _notificar_pedido_decidido(db, pedido)

    return _pedido_to_dict(pedido)


@app.post("/pedidos/{pedido_id}/denegar", response_model=PedidoOut)
def denegar_pedido(
    pedido_id: int,
    payload: PedidoActionRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager"])),
):
    """
    Deny a pedido — fully or partially.

    Mirrors /aprobar: pass `item_ids` to deny specific items, or omit
    it to deny every still-RESERVA item in the pedido.
    """
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()

    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pedido no encontrado.",
        )

    _asegurar_no_caducado(pedido, db)

    if (pedido.estado or "").upper() not in DECIDABLE_STATES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Solo se pueden denegar items mientras el pedido tenga líneas en RESERVA.",
        )

    targets = _select_items_for_action(pedido, payload.item_ids)
    if not targets:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No hay items en RESERVA que denegar en este pedido.",
        )

    now = datetime.utcnow()
    for item in targets:
        item.estado_item = "DENEGADO"

    if hasattr(pedido, "denegado_por") and not getattr(pedido, "denegado_por", None):
        pedido.denegado_por = current_user.username
    if hasattr(pedido, "denegado_at") and not getattr(pedido, "denegado_at", None):
        pedido.denegado_at = now
    if hasattr(pedido, "motivo_denegacion") and payload.motivo:
        # Append rather than overwrite if there's already a previous reason.
        existing = getattr(pedido, "motivo_denegacion", None) or ""
        pedido.motivo_denegacion = (existing + "\n" + payload.motivo).strip() if existing else payload.motivo

    recompute_pedido_estado(pedido)

    db.commit()
    db.refresh(pedido)

    # Notify solicitante + técnicos (+ proveedor for reposicion).
    warnings = _notificar_pedido_decidido(db, pedido)

    return _pedido_to_dict(pedido, warnings=warnings)


@app.post("/pedidos/{pedido_id}/reabrir", response_model=PedidoOut)
def reabrir_pedido(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager"])),
):
    """Reabre (admin o manager) un pedido ya decidido —DENEGADO / CANCELADO /
    CADUCADO / APROBADO / APROBADO_PARCIAL— devolviéndolo a RESERVA, para poder
    revisarlo y volver a decidirlo. No se permite si el pedido ya tiene material
    servido."""
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")

    estado = (pedido.estado or "").upper()
    reabribles = {"DENEGADO", "CANCELADO", "CADUCADO", "APROBADO", "APROBADO_PARCIAL"}
    if estado not in reabribles:
        raise HTTPException(
            status_code=400,
            detail=f"Solo se pueden reabrir pedidos ya decididos (denegados, cancelados, caducados o aprobados). Estado actual: {estado}.",
        )

    items = getattr(pedido, "items", None) or []
    if not items:
        raise HTTPException(status_code=400, detail="El pedido no tiene líneas.")
    if any(float(getattr(it, "cantidad_servida", 0) or 0) > 0 for it in items):
        raise HTTPException(
            status_code=400,
            detail="No se puede reabrir: el pedido ya tiene material servido.",
        )

    # Vuelve todo a RESERVA y limpia la decisión previa.
    for it in items:
        it.estado_item = "RESERVA"
    pedido.estado = "RESERVA"
    for attr in (
        "denegado_por", "denegado_at", "motivo_denegacion",
        "aprobado_por", "aprobado_at", "served_at", "served_by",
        "leido_at", "leido_por", "aceptado_at", "aceptado_por",
        "fecha_estimada_entrega", "comentario_proveedor",
    ):
        if hasattr(pedido, attr):
            setattr(pedido, attr, None)
    # Renueva la caducidad para que no vuelva a caducar de inmediato.
    if hasattr(pedido, "fecha_caducidad"):
        pedido.fecha_caducidad = datetime.utcnow().date() + timedelta(days=15)

    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/{pedido_id}/revertir-servido", response_model=PedidoOut)
def revertir_servido_pedido(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """SOLO admin: deshace un pedido marcado como SERVIDO por error. Repone al
    stock lo que salió, borra los movimientos de servicio (y su detalle por lote),
    pone a 0 lo servido y deja el pedido en CADUCADO. No se permite si el pedido
    tiene devoluciones registradas (caso que debe revisarse a mano)."""
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")

    estado = (pedido.estado or "").upper()
    if estado not in ("SERVIDO", "APROBADO_PARCIAL"):
        raise HTTPException(
            status_code=400,
            detail=f"Solo se puede revertir un pedido servido (estado actual: {estado}).",
        )

    movs = db.query(Movimiento).filter(Movimiento.pedido_id == pedido_id).all()
    if any(bool(getattr(m, "es_devolucion_pedido", False)) for m in movs):
        raise HTTPException(
            status_code=400,
            detail="El pedido tiene devoluciones registradas. Revísalo manualmente antes de revertir.",
        )

    # Movimientos de servicio = salidas con origen en el vivero (no devoluciones).
    serve_movs = [
        m for m in movs
        if (m.origen_tipo or "").strip().lower() == "vivero"
        and not bool(getattr(m, "es_devolucion_pedido", False))
    ]
    if not serve_movs:
        raise HTTPException(status_code=400, detail="El pedido no tiene movimientos de servicio que revertir.")

    for mov in serve_movs:
        detalles = db.query(MovimientoLoteDetalle).filter(
            MovimientoLoteDetalle.movimiento_id == mov.id
        ).all()
        if detalles:
            for d in detalles:
                _reponer_stock_producto(
                    db,
                    d.producto_id,
                    float(getattr(d, "cantidad", 0) or 0),
                    uuids_hint=[getattr(d, "uuid_lote", None)],
                )
            for d in detalles:
                db.delete(d)
        else:
            # Datos antiguos sin detalle por lote: repone con los datos del movimiento.
            hints = [u.strip() for u in str(getattr(mov, "uuid_lote", "") or "").split(",") if u.strip()]
            _reponer_stock_producto(db, mov.producto_id, float(getattr(mov, "cantidad", 0) or 0), uuids_hint=hints)
        db.delete(mov)

    # Resetea lo servido en todas las líneas.
    for it in (pedido.items or []):
        it.cantidad_servida = 0
        if hasattr(it, "cantidad_devuelta"):
            it.cantidad_devuelta = 0

    # Deja el pedido como CADUCADO y con caducidad en el pasado para que sea coherente.
    pedido.estado = "CADUCADO"
    pedido.served_at = None
    pedido.served_by = None
    if hasattr(pedido, "fecha_caducidad"):
        pedido.fecha_caducidad = date.today() - timedelta(days=1)

    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/{pedido_id}/decidir", response_model=PedidoOut)
def decidir_pedido(
    pedido_id: int,
    payload: PedidoDecidirRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager"])),
):
    """
    Atomic per-item decision over a pedido.

    Business rule: when the manager opens a pedido to decide, they MUST
    take a decision on EVERY item still in RESERVA — there is no
    "leave-for-later" option.  The request body must therefore contain
    `approved_item_ids` and `denied_item_ids` whose union equals exactly
    the current set of RESERVA items in the pedido.

    After applying the decisions the pedido transitions in one shot to
    APROBADO (all approved), DENEGADO (all denied) or APROBADO_PARCIAL
    (mix).  No item is left in RESERVA.
    """
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pedido no encontrado.",
        )

    _asegurar_no_caducado(pedido, db)

    if (pedido.estado or "").upper() not in DECIDABLE_STATES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Este pedido ya no admite decisiones (no hay items en RESERVA).",
        )

    # Reposición: la deciden manager o admin (coincide con /aprobar).
    pedido_tipo = (pedido.tipo or "salida").strip().lower()
    user_role  = (current_user.rol or "").strip().lower()
    if pedido_tipo == "reposicion" and user_role not in ("manager", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Solo un manager o un administrador puede decidir pedidos de reposición.",
        )

    items_by_id = {it.id: it for it in (pedido.items or [])}
    reserva_ids = {it.id for it in (pedido.items or []) if _item_estado(it) == "RESERVA"}

    approved = list(payload.approved_item_ids or [])
    denied   = list(payload.denied_item_ids   or [])

    # Validation 1: every referenced item must belong to the pedido.
    all_referenced = set(approved) | set(denied)
    bogus = [iid for iid in all_referenced if iid not in items_by_id]
    if bogus:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Items {bogus} no pertenecen al pedido.",
        )

    # Validation 2: no item in both lists.
    overlap = set(approved) & set(denied)
    if overlap:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Items {sorted(overlap)} aparecen simultáneamente como aprobados y denegados.",
        )

    # Validation 3: every still-RESERVA item must be covered.
    missing = reserva_ids - all_referenced
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Debes decidir sobre todos los items pendientes. "
                f"Te faltan: {sorted(missing)}."
            ),
        )

    # Validation 4: every referenced item must currently be RESERVA.
    # (Already-decided items are immutable; they can't be re-decided.)
    immutable = [iid for iid in all_referenced if iid not in reserva_ids]
    if immutable:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Items {immutable} ya tienen decisión previa y no pueden modificarse."
            ),
        )

    # Apply.
    now = datetime.utcnow()
    for iid in approved:
        items_by_id[iid].estado_item = "APROBADO"
    for iid in denied:
        items_by_id[iid].estado_item = "DENEGADO"

    # Stamp aprobado_por/at the first time any item gets approved.
    if approved:
        if hasattr(pedido, "aprobado_por") and not getattr(pedido, "aprobado_por", None):
            pedido.aprobado_por = current_user.username
        if hasattr(pedido, "aprobado_at") and not getattr(pedido, "aprobado_at", None):
            pedido.aprobado_at = now
        if hasattr(pedido, "approved_by") and not getattr(pedido, "approved_by", None):
            pedido.approved_by = current_user.username
        if hasattr(pedido, "approved_at") and not getattr(pedido, "approved_at", None):
            pedido.approved_at = now

    # Stamp denegado_por/at + motivo the first time any item gets denied.
    if denied:
        if hasattr(pedido, "denegado_por") and not getattr(pedido, "denegado_por", None):
            pedido.denegado_por = current_user.username
        if hasattr(pedido, "denegado_at") and not getattr(pedido, "denegado_at", None):
            pedido.denegado_at = now
        if hasattr(pedido, "motivo_denegacion") and payload.motivo_denegacion:
            existing = getattr(pedido, "motivo_denegacion", None) or ""
            pedido.motivo_denegacion = (existing + "\n" + payload.motivo_denegacion).strip() if existing else payload.motivo_denegacion

    recompute_pedido_estado(pedido)

    db.commit()
    db.refresh(pedido)

    # Notify solicitante + técnicos (+ proveedor for reposicion).
    warnings = _notificar_pedido_decidido(db, pedido)

    return _pedido_to_dict(pedido, warnings=warnings)


# =============================
# MODIFICACIONES DE PEDIDO
# =============================
class PedidoModCambioIn(BaseModel):
    tipo: str                              # add | update | remove
    pedido_item_id: Optional[int] = None   # línea afectada (update/remove)
    producto_id: int
    tamano: Optional[str] = None
    cantidad_propuesta: float = 0


class PedidoModificacionCreate(BaseModel):
    nota: Optional[str] = None
    cambios: list[PedidoModCambioIn]


class PedidoModDecidirRequest(BaseModel):
    approved_item_ids: Optional[list[int]] = None
    denied_item_ids: Optional[list[int]] = None
    motivo_denegacion: Optional[str] = None


@app.post("/pedidos/{pedido_id}/modificaciones")
def solicitar_modificacion_pedido(
    pedido_id: int,
    payload: PedidoModificacionCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "tecnico", "gestor_vivero"])),
):
    """El técnico (o gestor/admin) solicita cambios sobre un pedido aprobado.
    Cada cambio (add/update/remove) queda en RESERVA hasta que el responsable lo
    decide. Mientras haya una modificación PENDIENTE el pedido no se puede servir."""
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    _asegurar_no_caducado(pedido, db)

    estado = (pedido.estado or "").upper()
    if estado not in ("APROBADO", "APROBADO_PARCIAL", "SERVIDO"):
        raise HTTPException(status_code=400, detail="Solo se puede modificar un pedido aprobado o en servicio.")
    if _modificacion_pendiente(pedido) is not None:
        raise HTTPException(status_code=400, detail="Este pedido ya tiene una modificación pendiente de decidir.")

    items_by_id = {it.id: it for it in (pedido.items or [])}
    cambios_orm: list[PedidoModificacionItem] = []

    for c in (payload.cambios or []):
        tipo = (c.tipo or "").strip().lower()
        if tipo not in ("add", "update", "remove"):
            raise HTTPException(status_code=400, detail=f"Tipo de cambio no válido: {c.tipo}")

        if tipo in ("update", "remove"):
            item = items_by_id.get(c.pedido_item_id)
            if not item:
                raise HTTPException(status_code=400, detail="Una de las líneas a modificar no pertenece al pedido.")
            actual = float(item.cantidad or 0)
            servida = float(item.cantidad_servida or 0)
            propuesta = 0.0 if tipo == "remove" else float(c.cantidad_propuesta or 0)
            if tipo == "update":
                if propuesta < 0:
                    raise HTTPException(status_code=400, detail="La cantidad propuesta no puede ser negativa.")
                if propuesta == actual:
                    continue  # sin cambio real
            if propuesta < servida:
                raise HTTPException(
                    status_code=400,
                    detail=f"No puedes dejar una línea por debajo de lo ya servido ({servida:g}).",
                )
            cambios_orm.append(PedidoModificacionItem(
                tipo=tipo, pedido_item_id=item.id, producto_id=item.producto_id,
                tamano=item.tamano, cantidad_actual=actual, cantidad_propuesta=propuesta,
                estado="RESERVA",
            ))
        else:  # add
            producto = db.query(Producto).filter(Producto.id == c.producto_id).first()
            if not producto:
                raise HTTPException(status_code=404, detail="Producto a añadir no encontrado.")
            propuesta = float(c.cantidad_propuesta or 0)
            if propuesta <= 0:
                raise HTTPException(status_code=400, detail="La cantidad del producto a añadir debe ser mayor que 0.")
            cambios_orm.append(PedidoModificacionItem(
                tipo="add", pedido_item_id=None, producto_id=producto.id,
                tamano=(c.tamano or None), cantidad_actual=0, cantidad_propuesta=propuesta,
                estado="RESERVA",
            ))

    if not cambios_orm:
        raise HTTPException(status_code=400, detail="No has indicado ningún cambio.")

    mod = PedidoModificacion(
        pedido_id=pedido.id, estado="PENDIENTE",
        nota=(payload.nota or None), created_by=current_user.username,
    )
    mod.items = cambios_orm
    db.add(mod)
    # El pedido vuelve a RESERVA (pendiente de decidir): así desaparece de la
    # lista del técnico (que solo ve APROBADO/APROBADO_PARCIAL) y reaparece en
    # Aprobaciones. Las líneas conservan su estado_item; al resolver la
    # modificación, recompute_pedido_estado restaura el estado real.
    pedido.estado = "RESERVA"
    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/modificaciones/{mod_id}/decidir")
def decidir_modificacion_pedido(
    mod_id: int,
    payload: PedidoModDecidirRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager"])),
):
    """El responsable aprueba o deniega cada cambio de la modificación. Los
    cambios aprobados se aplican al pedido; el pedido se descongela."""
    mod = db.query(PedidoModificacion).filter(PedidoModificacion.id == mod_id).first()
    if not mod:
        raise HTTPException(status_code=404, detail="Modificación no encontrada.")
    if (mod.estado or "").upper() != "PENDIENTE":
        raise HTTPException(status_code=400, detail="Esta modificación ya ha sido resuelta.")

    pedido = mod.pedido
    cambios_by_id = {ci.id: ci for ci in (mod.items or [])}
    reserva_ids = {ci.id for ci in (mod.items or []) if (ci.estado or "").upper() == "RESERVA"}

    approved = list(payload.approved_item_ids or [])
    denied = list(payload.denied_item_ids or [])
    referenced = set(approved) | set(denied)

    bogus = [i for i in referenced if i not in cambios_by_id]
    if bogus:
        raise HTTPException(status_code=400, detail=f"Cambios {bogus} no pertenecen a la modificación.")
    overlap = set(approved) & set(denied)
    if overlap:
        raise HTTPException(status_code=400, detail=f"Cambios {sorted(overlap)} aparecen como aprobados y denegados a la vez.")
    missing = reserva_ids - referenced
    if missing:
        raise HTTPException(status_code=400, detail=f"Debes decidir sobre todos los cambios. Te faltan: {sorted(missing)}.")

    items_by_id = {it.id: it for it in (pedido.items or [])}
    hubo_aprobado = False

    for cid in approved:
        ci = cambios_by_id[cid]
        tipo = (ci.tipo or "").lower()
        propuesta = float(ci.cantidad_propuesta or 0)
        if tipo == "add":
            # Se añade a la relación para que recompute_pedido_estado lo vea.
            pedido.items.append(PedidoItem(
                producto_id=ci.producto_id, tamano=ci.tamano,
                cantidad=propuesta, cantidad_servida=0, estado_item="APROBADO",
            ))
        elif tipo == "update":
            item = items_by_id.get(ci.pedido_item_id)
            if item is not None:
                servida = float(item.cantidad_servida or 0)
                item.cantidad = max(propuesta, servida)
                item.estado_item = "APROBADO"
        elif tipo == "remove":
            item = items_by_id.get(ci.pedido_item_id)
            if item is not None:
                servida = float(item.cantidad_servida or 0)
                if servida <= 0:
                    db.delete(item)
                else:
                    item.cantidad = servida  # deja solo lo ya servido
        ci.estado = "APROBADO"
        hubo_aprobado = True

    for cid in denied:
        cambios_by_id[cid].estado = "DENEGADO"

    now = datetime.utcnow()
    mod.estado = "RESUELTA"
    mod.resolved_by = current_user.username
    mod.resolved_at = now

    # Si el pedido estaba SERVIDO y ahora hay líneas nuevas/ampliadas sin servir,
    # lo reabrimos para que vuelva a ser servible.
    if hubo_aprobado and (pedido.estado or "").upper() == "SERVIDO":
        pedido.estado = "APROBADO"

    # Sincroniza altas/bajas de líneas en memoria antes de recalcular el estado.
    db.flush()
    recompute_pedido_estado(pedido)
    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/modificaciones/{mod_id}/cancelar")
def cancelar_modificacion_pedido(
    mod_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "gestor_vivero"])),
):
    """Cancela una modificación pendiente (la retira quien la pidió o un
    responsable). El pedido se descongela sin cambios."""
    mod = db.query(PedidoModificacion).filter(PedidoModificacion.id == mod_id).first()
    if not mod:
        raise HTTPException(status_code=404, detail="Modificación no encontrada.")
    if (mod.estado or "").upper() != "PENDIENTE":
        raise HTTPException(status_code=400, detail="Esta modificación ya ha sido resuelta.")
    mod.estado = "CANCELADA"
    mod.resolved_by = current_user.username
    mod.resolved_at = datetime.utcnow()
    # Restaura el estado real del pedido (deshace el paso a RESERVA al congelarlo).
    recompute_pedido_estado(mod.pedido)
    db.commit()
    db.refresh(mod.pedido)
    return _pedido_to_dict(mod.pedido)


@app.get("/pedidos/{pedido_id}/pdf")
def descargar_pedido_pdf(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "gestor_vivero", "empresa_externa", "ute_manager", "proveedor"])),
):
    """
    Devuelve el PDF imprimible del pedido.

    El PDF está disponible cuando hay **al menos un item APROBADO o SERVIDO**
    en el pedido, aunque su `estado` global siga siendo RESERVA por items
    todavía pendientes (escenario de aprobación parcial).  Esto permite al
    manager descargar el PDF de las líneas ya aprobadas sin esperar a que
    decida el resto.
    """
    pedido = (
        db.query(Pedido)
        .filter(Pedido.id == pedido_id)
        .first()
    )
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")

    estado = (pedido.estado or "").upper()
    has_approved = _has_any_approved_item(pedido)

    # PDF gating: any state where a decision has already been recorded —
    # APROBADO / APROBADO_PARCIAL / SERVIDO (serviceable) plus DENEGADO
    # (so the requester / manager can audit motive + line detail).  We
    # only block pristine RESERVA where nothing is yet decided.
    PDF_VIEWABLE_STATES = SERVICEABLE_STATES + ("DENEGADO",)
    if estado not in PDF_VIEWABLE_STATES and not has_approved:
        raise HTTPException(
            status_code=400,
            detail="El PDF solo está disponible una vez tomada la decisión sobre el pedido.",
        )

    rol = (current_user.rol or "").strip().lower()

    # Empresa externa: only their own pedidos, or public reposiciones.
    if rol in ("empresa_externa", "ute_manager"):
        tipo = (pedido.tipo or "").strip().lower()
        es_reposicion_publica = tipo == "reposicion" and (
            estado in SERVICEABLE_STATES or has_approved
        )
        es_propio = (pedido.solicitante_username or "") == (current_user.username or "")
        if not (es_reposicion_publica or es_propio):
            raise HTTPException(status_code=403, detail="No puedes descargar este pedido.")

    # Proveedor: only reposiciones with at least one approved/served item.
    # Additional belt-and-suspenders check: even if the pedido is in a
    # serviceable state, refuse if there are no APROBADO/SERVIDO items
    # (theoretical edge case after filtering).
    if rol == "proveedor":
        tipo = (pedido.tipo or "").strip().lower()
        has_servible_items = any(
            _item_estado(it) in ("APROBADO", "SERVIDO")
            for it in (pedido.items or [])
        )
        if not (tipo == "reposicion" and (estado in SERVICEABLE_STATES or has_approved) and has_servible_items):
            raise HTTPException(status_code=403, detail="No puedes descargar este pedido.")

    pdf_bytes = generar_pdf_pedido(pedido, viewer_role=rol)
    filename = f"pedido_{pedido.id}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# =============================
# LOTES DISPONIBLES POR PRODUCTO
# =============================
@app.get("/lotes/disponibles/{producto_id}")
def get_lotes_disponibles(
    producto_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    rows = (
        db.query(InventarioLote, Lote)
        .join(Lote, Lote.uuid_lote == InventarioLote.uuid_lote)
        .filter(
            InventarioLote.producto_id == producto_id,
            InventarioLote.cantidad_disponible > 0,
        )
        .filter(_disponible_filter())
        .order_by(Lote.id.asc(), InventarioLote.id.asc())
        .all()
    )

    return [
        {
            "uuid_lote": lote.uuid_lote,
            "zona": inv.zona,
            "tamano": inv.tamano,
            "cantidad_disponible": inv.cantidad_disponible,
        }
        for inv, lote in rows
    ]


# =============================
# CREAR MOVIMIENTO
# =============================
def _crear_movimiento_impl(
    payload: MovimientoCreate,
    db: Session,
    user: Usuario,
    ficha=None,
):
    """Crea un movimiento. `ficha`, si se pasa, es la tupla
    (nombre, tipo_mime, bytes) de la ficha de propagación que se adjunta a la
    fila del movimiento (entradas al vivero con tamaño semillero)."""
    if payload.cantidad <= 0:
        raise HTTPException(status_code=400, detail="La cantidad debe ser mayor que 0")

    producto = db.query(Producto).filter(Producto.id == payload.producto_id).first()
    if not producto:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    origen = _norm_str(payload.origen_tipo)
    destino = _norm_str(payload.destino_tipo)
    tipo = _tipo_movimiento(payload.origen_tipo, payload.destino_tipo)

    # Entradas DIRECTAS al vivero (origen externo → destino Vivero, no asociadas
    # a un pedido) con plantas en tamaño SEMILLERO: exigen una ficha de
    # propagación adjunta. Igual que los fitosanitarios en pedidos, sin ficha no
    # se puede registrar el movimiento. (El servicio de un pedido de reposición
    # —pedido_id presente— no pasa por esta exigencia.)
    es_entrada_vivero = origen != "vivero" and destino == "vivero"
    if (
        es_entrada_vivero
        and payload.pedido_id is None
        and _es_semillero(payload.tamano_destino)
        and ficha is None
    ):
        raise HTTPException(
            status_code=400,
            detail="Las entradas al vivero con plantas en tamaño semillero requieren una ficha de propagación adjunta.",
        )

    pedido = None
    pedido_item = None

    if payload.pedido_id is not None:
        pedido = db.query(Pedido).filter(Pedido.id == payload.pedido_id).first()
        if not pedido:
            raise HTTPException(status_code=404, detail="Pedido no encontrado")

        _asegurar_no_caducado(pedido, db)

        # Pedido congelado por una modificación pendiente: no se puede servir
        # hasta que el responsable la apruebe o deniegue.
        if _modificacion_pendiente(pedido) is not None:
            raise HTTPException(
                status_code=400,
                detail="Este pedido tiene una solicitud de modificación pendiente de aprobación. No se puede servir hasta que se resuelva.",
            )

        # Se admite asociar movimientos a pedidos que ya tienen líneas aprobadas
        # (APROBADO o APROBADO_PARCIAL). El control real de no exceder lo pedido
        # se hace por línea (cantidad_servida vs cantidad) más abajo.
        if (pedido.estado or "").upper() not in ("APROBADO", "APROBADO_PARCIAL"):
            raise HTTPException(
                status_code=400,
                detail="Solo se puede asociar el movimiento a pedidos aprobados",
            )

        if payload.pedido_item_id is None:
            raise HTTPException(
                status_code=400,
                detail="Debes indicar la línea del pedido (pedido_item_id).",
            )

        pedido_item = (
            db.query(PedidoItem)
            .filter(
                PedidoItem.id == payload.pedido_item_id,
                PedidoItem.pedido_id == pedido.id,
            )
            .first()
        )

        if not pedido_item:
            raise HTTPException(status_code=404, detail="Línea de pedido no encontrada")

        if int(pedido_item.producto_id) != int(payload.producto_id):
            raise HTTPException(
                status_code=400,
                detail="El producto del movimiento no coincide con la línea del pedido",
            )

        pedido_tipo = (getattr(pedido, "tipo", "salida") or "salida").strip().lower()
        tamano_comparar = (
            payload.tamano_destino if pedido_tipo == "reposicion" else payload.tamano_origen
        )
        if (pedido_item.tamano or "") != (tamano_comparar or ""):
            raise HTTPException(
                status_code=400,
                detail="El tamaño del movimiento no coincide con el tamaño de la línea del pedido",
            )

        pendiente = float(pedido_item.cantidad or 0) - float(pedido_item.cantidad_servida or 0)
        if payload.cantidad > pendiente:
            raise HTTPException(
                status_code=400,
                detail=f"La cantidad supera la pendiente de servir de la línea del pedido. Pendiente={pendiente}",
            )

    es_traslado_interno = origen == "vivero" and destino == "vivero"

    # Regla de disponibilidad por tamaño: no se puede SACAR del vivero (salida a
    # destino externo) plantas en tamaño no disponible (semillero, o menor al
    # mínimo de su tipo). Entradas y traslados internos SÍ admiten cualquier
    # tamaño (registrar semilleros, reubicar, trasplantar…). La BAJA DE VIVERO
    # (descarte) también admite cualquier tamaño: se elimina stock físico real,
    # no se entrega a nadie.
    es_baja_vivero = destino == "baja vivero"
    if origen == "vivero" and not es_traslado_interno and not es_baja_vivero:
        if not _tamano_disponible_planta(
            getattr(producto, "categoria", None),
            getattr(producto, "subcategoria", None),
            payload.tamano_origen,
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"El tamaño {payload.tamano_origen} no está disponible para salidas de "
                    f"{getattr(producto, 'nombre_cientifico', 'este producto')} "
                    f"(semillero o tamaño insuficiente para su tipo)."
                ),
            )

    if origen == "vivero":
        # La fecha de disponibilidad (M35) NO debe impedir sacar/mover stock que
        # ya existe físicamente en la zona: solo condiciona el "disponible" que
        # se muestra para reservas y nuevos pedidos. Al registrar cualquier
        # movimiento con origen vivero (salida, traslado o servir un pedido)
        # contamos TODO el stock físico de esa zona/tamaño
        # (include_no_disponibles=True), igual que muestra el frontend. Antes se
        # excluía el stock con fecha de disponibilidad futura y eso impedía
        # servir un pedido de M35 aunque hubiera stock de sobra.
        disponible = _stock_en_zona_tamano(
            db,
            payload.producto_id,
            payload.zona_origen,
            payload.tamano_origen,
            include_no_disponibles=True,
        )
        if payload.cantidad > disponible:
            raise HTTPException(
                status_code=400,
                detail=f"Stock insuficiente en zona/tamaño. Disponible={disponible}, solicitado={payload.cantidad}",
            )

    # Fecha del movimiento: la indicada por el usuario (registro a posteriori) o
    # el momento actual. No se admiten fechas futuras.
    fecha_base_movimiento = payload.fecha_movimiento or datetime.utcnow()
    if isinstance(fecha_base_movimiento, datetime) and fecha_base_movimiento.tzinfo is not None:
        fecha_base_movimiento = fecha_base_movimiento.replace(tzinfo=None)
    if fecha_base_movimiento > datetime.utcnow() + timedelta(minutes=5):
        raise HTTPException(status_code=400, detail="No se puede registrar un movimiento con fecha futura")
    tamano_aplicable_caducidad = _tamano_aplicable_para_caducidad(payload)
    fecha_caducidad, dias_caducidad_aplicados = _calcular_fecha_caducidad(
        db=db,
        producto=producto,
        tamano=tamano_aplicable_caducidad,
        fecha_base=fecha_base_movimiento,
    )

    fecha_disp = payload.fecha_disponibilidad
    if fecha_disp is not None:
        if destino != "vivero":
            raise HTTPException(status_code=400, detail="La fecha de disponibilidad solo aplica a movimientos con destino Vivero")
        # La fecha de disponibilidad futura vale para cualquier tamaño de destino
        # (maduración de arbustos a M20, árboles/palmeras a M35, etc.).
        hoy = fecha_base_movimiento.date()
        if fecha_disp <= hoy:
            raise HTTPException(status_code=400, detail="La fecha de disponibilidad debe ser futura")
        if fecha_caducidad is not None and fecha_disp > fecha_caducidad:
            raise HTTPException(status_code=400, detail="La fecha de disponibilidad no puede ser posterior a la fecha de caducidad")

    # Destino del movimiento: al servir una línea de un pedido de SALIDA, el
    # destino lo manda la propia LÍNEA del pedido (pedidos repartidos en varios
    # destinos), con fallback al destino del pedido y luego al del payload. Así,
    # al servir un pedido con varios destinos, cada línea genera un movimiento
    # con su destino correcto.
    mov_distrito = payload.distrito_destino
    mov_barrio = payload.barrio_destino
    mov_direccion = payload.direccion_destino
    if (
        pedido is not None
        and pedido_item is not None
        and (getattr(pedido, "tipo", "salida") or "salida").strip().lower() == "salida"
    ):
        mov_distrito = getattr(pedido_item, "distrito_destino", None) or getattr(pedido, "distrito_destino", None) or mov_distrito
        mov_barrio = getattr(pedido_item, "barrio_destino", None) or getattr(pedido, "barrio_destino", None) or mov_barrio
        mov_direccion = getattr(pedido_item, "direccion_destino", None) or getattr(pedido, "direccion_destino", None) or mov_direccion

    movimiento = Movimiento(
        pedido_id=payload.pedido_id,
        pedido_item_id=payload.pedido_item_id,
        uuid_lote=payload.uuid_lote.strip() if payload.uuid_lote else None,
        producto_id=payload.producto_id,
        tipo_movimiento=tipo,
        origen_tipo=payload.origen_tipo,
        destino_tipo=payload.destino_tipo,
        zona_origen=payload.zona_origen,
        zona_destino=payload.zona_destino,
        tamano_origen=payload.tamano_origen,
        tamano_destino=payload.tamano_destino,
        cantidad=payload.cantidad,
        distrito_destino=mov_distrito,
        barrio_destino=mov_barrio,
        direccion_destino=mov_direccion,
        cp_destino=payload.cp_destino,

        # 🔥 NUEVO
        observaciones=payload.observaciones or payload.nota,
        es_prestamo=payload.es_prestamo,
        es_devolucion=payload.es_devolucion,
        prestamo_referencia_id=payload.prestamo_referencia_id,

        fecha_movimiento=fecha_base_movimiento,
        fecha_caducidad=fecha_caducidad,
        dias_caducidad_aplicados=dias_caducidad_aplicados,
        fecha_disponibilidad=fecha_disp,
        created_by=user.username,
    )

    if ficha is not None:
        movimiento.ficha_nombre, movimiento.ficha_tipo, movimiento.ficha_datos = ficha

    db.add(movimiento)
    db.flush()

    uuids_asociados = []

    if origen != "vivero" and destino == "vivero":
        nuevo_uuid = str(uuid.uuid4())
        uuids_asociados.append(nuevo_uuid)

        lote = Lote(
            uuid_lote=nuevo_uuid,
            producto_id=payload.producto_id,
            cantidad_inicial=payload.cantidad,
            tamano_inicial=payload.tamano_destino,
            origen_tipo=payload.origen_tipo,
            origen_referencia=None,
            zona_inicial=payload.zona_destino,
            created_by=user.username,
        )
        db.add(lote)

        inventario = InventarioLote(
            uuid_lote=nuevo_uuid,
            producto_id=payload.producto_id,
            zona=payload.zona_destino,
            tamano=payload.tamano_destino,
            cantidad_disponible=payload.cantidad,
            fecha_disponibilidad=fecha_disp,
        )
        db.add(inventario)

        detalle = MovimientoLoteDetalle(
            movimiento_id=movimiento.id,
            uuid_lote=nuevo_uuid,
            producto_id=payload.producto_id,
            zona_origen=None,
            zona_destino=payload.zona_destino,
            tamano_origen=None,
            tamano_destino=payload.tamano_destino,
            cantidad=payload.cantidad,
        )
        db.add(detalle)

    elif origen == "vivero":
        restante = payload.cantidad

        # Buscamos los lotes a consumir comparando zona/tamaño NORMALIZADOS
        # (mismo criterio que _stock_en_zona_tamano), no con `==` exacto.
        # Consumimos el stock físico existente de la zona/tamaño con o sin fecha
        # de disponibilidad futura (misma razón que en la validación de arriba):
        # el stock M35 con fecha futura sigue siendo stock real que se puede
        # sacar/servir. Antes se filtraba _disponible_filter() en las salidas y
        # eso dejaba `restante > 0` → "Stock insuficiente" aunque hubiera stock.
        inventarios_q = (
            db.query(InventarioLote)
            .filter(
                InventarioLote.producto_id == payload.producto_id,
                InventarioLote.cantidad_disponible > 0,
            )
        )
        candidatos = inventarios_q.order_by(InventarioLote.id.asc()).all()
        _zn = _normalize_zona_id(payload.zona_origen or "")
        _tn = _norm_tam(payload.tamano_origen or "")
        inventarios = [
            inv for inv in candidatos
            if _normalize_zona_id(getattr(inv, "zona", None) or "") == _zn
            and _norm_tam(getattr(inv, "tamano", None) or "") == _tn
        ]

        if payload.uuid_lote:
            inventarios = [inv for inv in inventarios if (inv.uuid_lote or "").strip() == payload.uuid_lote.strip()]
            if not inventarios:
                raise HTTPException(
                    status_code=400,
                    detail="No hay stock disponible para ese UUID en la zona y tamaño seleccionados",
                )

        if not inventarios:
            raise HTTPException(status_code=400, detail="No hay stock disponible en esa zona y tamaño")

        for inv in inventarios:
            if restante <= 0:
                break

            # Importante: cantidad_disponible es NUMERIC(12, 3) en BD, por
            # lo que SQLAlchemy lo devuelve como Decimal. No podemos mezclar
            # Decimal con float en operaciones aritméticas (-=, +=) sin
            # provocar TypeError. Trabajamos siempre en float y reasignamos
            # con =, dejando que SQLAlchemy convierta a Decimal al persistir.
            disponible_inv = float(inv.cantidad_disponible or 0)
            usar = min(disponible_inv, restante)
            if usar <= 0:
                continue

            inv.cantidad_disponible = disponible_inv - usar
            uuids_asociados.append(inv.uuid_lote)

            if destino == "vivero":
                destino_inv = (
                    db.query(InventarioLote)
                    .filter(
                        InventarioLote.uuid_lote == inv.uuid_lote,
                        InventarioLote.producto_id == payload.producto_id,
                        InventarioLote.zona == payload.zona_destino,
                        InventarioLote.tamano == payload.tamano_destino,
                    )
                    .first()
                )

                fecha_disp_efectiva = fecha_disp if fecha_disp is not None else getattr(inv, "fecha_disponibilidad", None)

                if destino_inv:
                    destino_inv.cantidad_disponible = float(destino_inv.cantidad_disponible or 0) + usar
                    if fecha_disp_efectiva is not None:
                        destino_inv.fecha_disponibilidad = fecha_disp_efectiva
                else:
                    db.add(
                        InventarioLote(
                            uuid_lote=inv.uuid_lote,
                            producto_id=payload.producto_id,
                            zona=payload.zona_destino,
                            tamano=payload.tamano_destino,
                            cantidad_disponible=usar,
                            fecha_disponibilidad=fecha_disp_efectiva,
                        )
                    )

            db.add(
                MovimientoLoteDetalle(
                    movimiento_id=movimiento.id,
                    uuid_lote=inv.uuid_lote,
                    producto_id=payload.producto_id,
                    zona_origen=payload.zona_origen,
                    zona_destino=payload.zona_destino,
                    tamano_origen=payload.tamano_origen,
                    tamano_destino=payload.tamano_destino,
                    cantidad=usar,
                )
            )

            restante -= usar

        if restante > 0:
            raise HTTPException(status_code=400, detail="Stock insuficiente para completar el movimiento")

    movimiento.uuid_lote = _join_uuid_lotes(uuids_asociados) or movimiento.uuid_lote

    pedido_tipo = (getattr(pedido, "tipo", "salida") or "salida").strip().lower() if pedido else "salida"
    es_servicio_pedido = (
        pedido
        and pedido_item
        and (
            (pedido_tipo == "salida" and origen == "vivero" and destino != "vivero")
            or (pedido_tipo == "reposicion" and origen != "vivero" and destino == "vivero")
        )
    )

    if es_servicio_pedido:
        pedido_item.cantidad_servida = float(pedido_item.cantidad_servida or 0) + float(payload.cantidad)

        if float(pedido_item.cantidad_servida or 0) > float(pedido_item.cantidad or 0):
            raise HTTPException(
                status_code=400,
                detail="La cantidad servida supera la cantidad pedida en la línea seleccionada",
            )

        # Un pedido queda SERVIDO cuando TODAS sus líneas aprobadas están
        # servidas por completo (las DENEGADO se excluyen; ver
        # _pedido_totalmente_servido). Mismo criterio que el barrido que repara
        # pedidos colgados en get_pedidos.
        if _pedido_totalmente_servido(pedido):
            pedido.estado = "SERVIDO"
            pedido.served_at = datetime.utcnow()
            pedido.served_by = user.username

    db.commit()
    db.refresh(movimiento)
    return movimiento


@app.post("/movimientos", response_model=MovimientoOut)
def crear_movimiento(
    payload: MovimientoCreate,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "gestor_vivero"])),
):
    return _crear_movimiento_impl(payload, db, user, ficha=None)


@app.post("/movimientos/con-ficha", response_model=MovimientoOut)
async def crear_movimiento_con_ficha(
    payload: str = Form(...),
    ficha: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "gestor_vivero"])),
):
    """Crea un movimiento adjuntando una ficha de propagación. Lo usa el modal
    para las entradas al vivero con tamaño semillero (obligatoria)."""
    try:
        data = json.loads(payload)
    except Exception:
        raise HTTPException(status_code=400, detail="El payload no es un JSON válido.")
    try:
        mc = MovimientoCreate(**data)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Datos del movimiento inválidos: {e}")

    contenido = await ficha.read()
    if not contenido:
        raise HTTPException(status_code=400, detail="La ficha de propagación está vacía.")
    if len(contenido) > _FICHA_MAX_BYTES:
        raise HTTPException(status_code=400, detail="La ficha supera el tamaño máximo permitido (10 MB).")

    return _crear_movimiento_impl(
        mc, db, user,
        ficha=((ficha.filename or "ficha_propagacion"), (ficha.content_type or "application/octet-stream"), contenido),
    )


@app.post("/movimientos/{mov_id}/ficha-propagacion", response_model=MovimientoOut)
async def adjuntar_ficha_propagacion(
    mov_id: int,
    ficha: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_roles(["admin", "tecnico"])),
):
    """admin y técnico: adjuntan la ficha de propagación a una entrada al vivero
    con tamaño semillero YA registrada (no traslados ni salidas)."""
    mov = db.query(Movimiento).filter(Movimiento.id == mov_id).first()
    if not mov:
        raise HTTPException(status_code=404, detail="Movimiento no encontrado")

    origen = _norm_str(mov.origen_tipo)
    destino = _norm_str(mov.destino_tipo)
    es_entrada_vivero = origen != "vivero" and destino == "vivero"
    if not es_entrada_vivero or not _es_semillero(mov.tamano_destino):
        raise HTTPException(
            status_code=400,
            detail="Solo se puede adjuntar una ficha de propagación a entradas al vivero con tamaño semillero.",
        )

    contenido = await ficha.read()
    if not contenido:
        raise HTTPException(status_code=400, detail="La ficha de propagación está vacía.")
    if len(contenido) > _FICHA_MAX_BYTES:
        raise HTTPException(status_code=400, detail="La ficha supera el tamaño máximo permitido (10 MB).")

    mov.ficha_nombre = ficha.filename or "ficha_propagacion"
    mov.ficha_tipo = ficha.content_type or "application/octet-stream"
    mov.ficha_datos = contenido
    db.commit()
    db.refresh(mov)
    return mov


@app.get("/movimientos/{mov_id}/ficha")
def descargar_ficha_movimiento(
    mov_id: int,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "gestor_vivero"])),
):
    """Descarga/visualiza la ficha de propagación adjunta a un movimiento."""
    mov = db.query(Movimiento).filter(Movimiento.id == mov_id).first()
    if not mov or not mov.ficha_datos:
        raise HTTPException(status_code=404, detail="Este movimiento no tiene ficha adjunta")
    nombre = mov.ficha_nombre or f"ficha_{mov.id}"
    return Response(
        content=mov.ficha_datos,
        media_type=(mov.ficha_tipo or "application/octet-stream"),
        headers={"Content-Disposition": f'inline; filename="{nombre}"'},
    )


# =============================
# DEVOLUCIÓN DE MATERIAL DE UN PEDIDO SERVIDO
# =============================
def _uuid_origen_de_linea(db: Session, pedido_item: PedidoItem) -> Optional[str]:
    """UUID del lote del que SALIÓ esta línea al servirse. Se usa para reingresar
    la devolución al MISMO lote y conservar la trazabilidad por UUID
    (entrada original → salida al servir → devolución). Devuelve el primer uuid
    del movimiento de salida más reciente de la línea, o None si no hay traza."""
    mov = (
        db.query(Movimiento)
        .filter(
            Movimiento.pedido_item_id == pedido_item.id,
            Movimiento.tipo_movimiento == "salida",
        )
        .order_by(Movimiento.id.desc())
        .first()
    )
    if not mov:
        return None
    raw = (getattr(mov, "uuid_lote", None) or "").strip()
    if not raw:
        return None
    primero = raw.split(",")[0].strip()
    return primero or None


@app.post("/pedidos/{pedido_id}/devoluciones")
def registrar_devolucion_pedido(
    pedido_id: int,
    payload: DevolucionPedidoCreate,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "gestor_vivero"])),
):
    """Registra la devolución de material de un pedido YA SERVIDO.

    La empresa externa se llevó material con un pedido y devuelve lo que le
    sobró. Cada línea devuelta genera un movimiento de ENTRADA asociado al
    pedido y a la línea, reingresando el stock al MISMO lote del que salió.

    Reglas:
      - Por línea: cantidad <= cantidad_servida - cantidad_devuelta (nunca más
        de lo que salió).
      - El técnico elige la zona de destino (puede ser la de origen u otra).
      - Sin fecha de disponibilidad por defecto (disponible ya); opcional.
      - No cambia el estado del pedido (sigue SERVIDO). Sin límite temporal.
    """
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")

    if (getattr(pedido, "tipo", "salida") or "salida").strip().lower() == "reposicion":
        raise HTTPException(
            status_code=400,
            detail="Solo se puede devolver material de pedidos de salida (no de reposición).",
        )

    if not payload.lineas:
        raise HTTPException(status_code=400, detail="Indica al menos una línea a devolver.")

    ahora = datetime.utcnow()
    hoy = ahora.date()
    resultados = []

    for ln in payload.lineas:
        item = (
            db.query(PedidoItem)
            .filter(PedidoItem.id == ln.pedido_item_id, PedidoItem.pedido_id == pedido.id)
            .first()
        )
        if not item:
            raise HTTPException(
                status_code=404,
                detail=f"La línea {ln.pedido_item_id} no pertenece a este pedido.",
            )

        cant = float(ln.cantidad or 0)
        if cant <= 0:
            raise HTTPException(status_code=400, detail="La cantidad a devolver debe ser mayor que 0.")

        servida = float(item.cantidad_servida or 0)
        devuelta = float(getattr(item, "cantidad_devuelta", 0) or 0)
        devolvible = servida - devuelta
        if cant > devolvible + 1e-9:
            nombre = (
                getattr(getattr(item, "producto", None), "nombre_cientifico", None)
                or f"línea {item.id}"
            )
            raise HTTPException(
                status_code=400,
                detail=(
                    f"No puedes devolver {cant:g} uds de {nombre}: como máximo {devolvible:g} "
                    f"(salieron {servida:g}, ya devueltas {devuelta:g})."
                ),
            )

        zona = (ln.zona_destino or "").strip()
        if not zona:
            raise HTTPException(status_code=400, detail="Indica la zona de destino de la devolución.")

        fdisp = ln.fecha_disponibilidad
        if fdisp is not None and fdisp <= hoy:
            raise HTTPException(
                status_code=400,
                detail="La fecha de disponibilidad, si se indica, debe ser futura.",
            )

        tam = item.tamano

        # Reingreso al MISMO lote del que salió (trazabilidad por UUID). Si no
        # hay traza de salida (datos antiguos), se crea un lote nuevo.
        origen_uuid = _uuid_origen_de_linea(db, item)
        if not origen_uuid:
            origen_uuid = str(uuid.uuid4())
            db.add(Lote(
                uuid_lote=origen_uuid,
                producto_id=item.producto_id,
                cantidad_inicial=cant,
                tamano_inicial=tam,
                origen_tipo="Devolución pedido",
                origen_referencia=f"pedido#{pedido.id}",
                zona_inicial=zona,
                created_by=user.username,
            ))

        movimiento = Movimiento(
            pedido_id=pedido.id,
            pedido_item_id=item.id,
            uuid_lote=origen_uuid,
            producto_id=item.producto_id,
            tipo_movimiento="entrada",
            origen_tipo="Empresa Externa",
            destino_tipo="Vivero",
            zona_origen=None,
            zona_destino=zona,
            tamano_origen=None,
            tamano_destino=tam,
            cantidad=cant,
            observaciones=(payload.nota or f"Devolución de pedido #{pedido.id}"),
            es_prestamo=False,
            es_devolucion=False,
            es_devolucion_pedido=True,
            prestamo_referencia_id=None,
            fecha_movimiento=ahora,
            fecha_disponibilidad=fdisp,
            created_by=user.username,
        )
        db.add(movimiento)
        db.flush()

        # Reingresar stock: (uuid de origen, zona elegida, tamaño de la línea).
        inv = (
            db.query(InventarioLote)
            .filter(
                InventarioLote.uuid_lote == origen_uuid,
                InventarioLote.producto_id == item.producto_id,
                InventarioLote.zona == zona,
                InventarioLote.tamano == tam,
            )
            .first()
        )
        if inv:
            inv.cantidad_disponible = float(inv.cantidad_disponible or 0) + cant
            if fdisp is not None:
                inv.fecha_disponibilidad = fdisp
        else:
            db.add(InventarioLote(
                uuid_lote=origen_uuid,
                producto_id=item.producto_id,
                zona=zona,
                tamano=tam,
                cantidad_disponible=cant,
                fecha_disponibilidad=fdisp,
            ))

        db.add(MovimientoLoteDetalle(
            movimiento_id=movimiento.id,
            uuid_lote=origen_uuid,
            producto_id=item.producto_id,
            zona_origen=None,
            zona_destino=zona,
            tamano_origen=None,
            tamano_destino=tam,
            cantidad=cant,
        ))

        item.cantidad_devuelta = devuelta + cant

        resultados.append({
            "pedido_item_id": item.id,
            "movimiento_id": movimiento.id,
            "uuid_lote": origen_uuid,
            "cantidad": cant,
            "zona_destino": zona,
            "cantidad_servida": servida,
            "cantidad_devuelta": devuelta + cant,
            "devolvible_restante": max(servida - (devuelta + cant), 0.0),
        })

    db.commit()
    return {"ok": True, "pedido_id": pedido.id, "devoluciones": resultados}


# =============================
# FLUJO DEL PROVEEDOR (reposición): LEÍDO / ACEPTADO
# =============================
class AceptarPedidoIn(BaseModel):
    fecha_estimada_entrega: date
    comentario: Optional[str] = None


def _get_reposicion_o_400(db: Session, pedido_id: int) -> Pedido:
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    if (getattr(pedido, "tipo", "salida") or "salida").strip().lower() != "reposicion":
        raise HTTPException(status_code=400, detail="Este flujo solo aplica a pedidos de reposición.")
    return pedido


@app.post("/pedidos/{pedido_id}/leido")
def marcar_pedido_leido(
    pedido_id: int,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_roles(["proveedor"])),
):
    """El proveedor abre el detalle → se marca como 'Leído' (una sola vez).
    Idempotente: si ya estaba leído, no cambia la fecha."""
    pedido = _get_reposicion_o_400(db, pedido_id)
    base = (pedido.estado or "").upper()
    if base in SERVICEABLE_STATES and pedido.leido_at is None:
        pedido.leido_at = datetime.utcnow()
        pedido.leido_por = user.username
        db.commit()
        db.refresh(pedido)
    return {"ok": True, "estado_efectivo": _estado_efectivo_pedido(pedido), "leido_at": pedido.leido_at}


@app.post("/pedidos/{pedido_id}/aceptar")
def aceptar_pedido(
    pedido_id: int,
    payload: AceptarPedidoIn,
    db: Session = Depends(get_db),
    user: Usuario = Depends(require_roles(["proveedor"])),
):
    """El proveedor acepta el pedido y fija la fecha estimada de entrega (obligatoria)."""
    pedido = _get_reposicion_o_400(db, pedido_id)
    base = (pedido.estado or "").upper()
    if base not in ("APROBADO", "APROBADO_PARCIAL"):
        raise HTTPException(status_code=400, detail="Solo se puede aceptar un pedido aprobado.")
    hoy = datetime.utcnow().date()
    if payload.fecha_estimada_entrega < hoy:
        raise HTTPException(status_code=400, detail="La fecha estimada de entrega no puede ser anterior a hoy.")
    ahora = datetime.utcnow()
    if pedido.leido_at is None:
        pedido.leido_at = ahora
        pedido.leido_por = user.username
    pedido.aceptado_at = ahora
    pedido.aceptado_por = user.username
    pedido.fecha_estimada_entrega = payload.fecha_estimada_entrega
    pedido.comentario_proveedor = (payload.comentario or "").strip() or None
    db.commit()
    db.refresh(pedido)
    return {
        "ok": True,
        "estado_efectivo": _estado_efectivo_pedido(pedido),
        "aceptado_at": pedido.aceptado_at,
        "fecha_estimada_entrega": pedido.fecha_estimada_entrega,
    }


# =============================
# LISTAR MOVIMIENTOS
# =============================
@app.get("/movimientos")
def listar_movimientos(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "tecnico", "manager", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    rows = (
        db.query(Movimiento, Producto)
        .join(Producto, Producto.id == Movimiento.producto_id)
        .order_by(Movimiento.id.desc())
        .all()
    )

    out = []
    for mov, prod in rows:
        out.append(
            {
                "id": mov.id,
                "pedido_id": getattr(mov, "pedido_id", None),
                "pedido_item_id": getattr(mov, "pedido_item_id", None),
                "producto_id": mov.producto_id,
                "tipo_movimiento": mov.tipo_movimiento,
                "producto_nombre_cientifico": prod.nombre_cientifico,
                "producto_nombre_natural": prod.nombre_natural,
                "producto_categoria": prod.categoria,
                "producto_subcategoria": prod.subcategoria,
                "cantidad": mov.cantidad,
                "origen_tipo": mov.origen_tipo,
                "destino_tipo": mov.destino_tipo,
                "zona_origen": mov.zona_origen,
                "zona_destino": mov.zona_destino,
                "tamano_origen": mov.tamano_origen,
                "tamano_destino": mov.tamano_destino,
                "fecha_movimiento": mov.fecha_movimiento,
                "fecha_disponibilidad": getattr(mov, "fecha_disponibilidad", None),
                "fecha_caducidad": getattr(mov, "fecha_caducidad", None),
                "dias_caducidad_aplicados": getattr(mov, "dias_caducidad_aplicados", None),
                "distrito_destino": mov.distrito_destino,
                "barrio_destino": mov.barrio_destino,
                "direccion_destino": mov.direccion_destino,
                "cp_destino": mov.cp_destino,
                "observaciones": mov.observaciones,
                "es_prestamo": mov.es_prestamo,
                "es_devolucion": mov.es_devolucion,
                "created_by": getattr(mov, "created_by", None),
                "uuid_lote": getattr(mov, "uuid_lote", None),
                "observaciones": getattr(mov, "observaciones", None),
                "es_prestamo": getattr(mov, "es_prestamo", False),
                "es_devolucion": getattr(mov, "es_devolucion", False),
                "prestamo_referencia_id": getattr(mov, "prestamo_referencia_id", None),
                "devuelto": getattr(mov, "devuelto", False),
                "fecha_devolucion": getattr(mov, "fecha_devolucion", None),
                "tiene_ficha": bool(getattr(mov, "ficha_datos", None)),
            }
        )
    return out


# =============================
# DASHBOARD - ESTADÍSTICAS
# =============================
@app.get("/dashboard/estadisticas")
def dashboard_estadisticas(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "gestor_vivero", "tecnico"])),
):
    """Agregados para los gadgets del panel de control:
      1) Top 5 productos más demandados (los que más aparecen en movimientos).
      2) Destinos externos más frecuentes (barrio o distrito de destino).
      3) Tiempo medio de aprobación (creación del pedido → decisión del manager).
    """
    # --- 1) Productos más demandados (más presentes en movimientos) ---
    total_mov = db.query(func.count(Movimiento.id)).scalar() or 0
    prod_rows = (
        db.query(
            Movimiento.producto_id,
            Producto.nombre_cientifico,
            Producto.nombre_natural,
            func.count(Movimiento.id).label("n"),
        )
        .join(Producto, Producto.id == Movimiento.producto_id)
        .group_by(Movimiento.producto_id, Producto.nombre_cientifico, Producto.nombre_natural)
        .order_by(func.count(Movimiento.id).desc())
        .limit(5)
        .all()
    )
    productos_demandados = [
        {
            "producto_id": pid,
            "nombre": (nc or nn or f"Producto #{pid}"),
            "count": int(n),
            "percent": round((int(n) / total_mov) * 100, 1) if total_mov else 0.0,
        }
        for pid, nc, nn, n in prod_rows
    ]

    # --- 2) Destinos externos más frecuentes (barrio o distrito) ---
    dest_rows = (
        db.query(Movimiento.barrio_destino, Movimiento.distrito_destino)
        .filter(
            or_(
                and_(Movimiento.barrio_destino.isnot(None), Movimiento.barrio_destino != ""),
                and_(Movimiento.distrito_destino.isnot(None), Movimiento.distrito_destino != ""),
            )
        )
        .all()
    )
    dest_count: dict[str, int] = {}
    dest_distrito: dict[str, str] = {}
    for barrio, distrito in dest_rows:
        b = (barrio or "").strip()
        d = (distrito or "").strip()
        label = b or d
        if not label:
            continue
        dest_count[label] = dest_count.get(label, 0) + 1
        if d and label not in dest_distrito:
            dest_distrito[label] = d
    total_dest = sum(dest_count.values())
    destinos_frecuentes = [
        {
            "nombre": label,
            "distrito": dest_distrito.get(label),
            "count": cnt,
            "percent": round((cnt / total_dest) * 100, 1) if total_dest else 0.0,
        }
        for label, cnt in sorted(dest_count.items(), key=lambda kv: kv[1], reverse=True)[:5]
    ]

    # --- 3) Media de pedidos por día de la semana (lunes a viernes) ---
    # Para cada día laborable calculamos: total de pedidos creados ese día de la
    # semana / número de veces que ese día ha ocurrido en el periodo observado
    # (desde el primer pedido hasta hoy). Así "media" = pedidos esperados por,
    # p. ej., un lunes cualquiera. Los fines de semana no se contabilizan.
    fechas = [c for (c,) in db.query(Pedido.created_at).filter(Pedido.created_at.isnot(None)).all()]
    total_por_dia = {i: 0 for i in range(5)}  # 0=lunes ... 4=viernes
    for c in fechas:
        wd = c.weekday()
        if wd < 5:
            total_por_dia[wd] += 1

    def _ocurrencias_dia(start_date, end_date, wd):
        """Cuántas veces cae el día de la semana wd en [start_date, end_date]."""
        if start_date > end_date:
            return 0
        delta = (wd - start_date.weekday()) % 7
        primero = start_date + timedelta(days=delta)
        if primero > end_date:
            return 0
        return (end_date - primero).days // 7 + 1

    dias_fechas = [c.date() for c in fechas]
    hoy = datetime.utcnow().date()
    fecha_min = min(dias_fechas) if dias_fechas else hoy
    fecha_max = hoy  # el periodo llega hasta hoy aunque no haya pedidos recientes

    nombres_dias = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes"]
    pedidos_por_dia = []
    for i in range(5):
        occ = _ocurrencias_dia(fecha_min, fecha_max, i)
        media = round(total_por_dia[i] / occ, 2) if occ else 0.0
        pedidos_por_dia.append({
            "dia": nombres_dias[i],
            "indice": i,
            "media": media,
            "total": total_por_dia[i],
            "ocurrencias": occ,
        })

    return {
        "productos_demandados": productos_demandados,
        "destinos_frecuentes": destinos_frecuentes,
        "pedidos_por_dia": pedidos_por_dia,
    }


# =============================
# TRAZABILIDAD POR UUID
# =============================
@app.get("/lotes/{uuid_lote}")
def get_lote(
    uuid_lote: str,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "tecnico", "manager", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    lote = db.query(Lote).filter(Lote.uuid_lote == uuid_lote).first()

    if not lote:
        raise HTTPException(status_code=404, detail="Lote no encontrado")

    detalles = (
        db.query(MovimientoLoteDetalle, Movimiento)
        .join(Movimiento, Movimiento.id == MovimientoLoteDetalle.movimiento_id)
        .filter(MovimientoLoteDetalle.uuid_lote == uuid_lote)
        .order_by(Movimiento.fecha_movimiento.asc(), Movimiento.id.asc())
        .all()
    )

    inventario_actual = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.uuid_lote == uuid_lote,
            InventarioLote.cantidad_disponible > 0,
        )
        .all()
    )

    return {
        "uuid_lote": lote.uuid_lote,
        "producto_id": lote.producto_id,
        "cantidad_inicial": lote.cantidad_inicial,
        "fecha_entrada": lote.fecha_entrada,
        "movimientos": [
            {
                "movimiento_id": mov.id,
                "cantidad": det.cantidad,
                "origen_tipo": mov.origen_tipo,
                "destino_tipo": mov.destino_tipo,
                "zona_origen": det.zona_origen,
                "zona_destino": det.zona_destino,
                "tamano_origen": det.tamano_origen,
                "tamano_destino": det.tamano_destino,
                "fecha_movimiento": mov.fecha_movimiento,
                "fecha_caducidad": getattr(mov, "fecha_caducidad", None),
            }
            for det, mov in detalles
        ],
        "inventario_actual": [
            {
                "zona": inv.zona,
                "tamano": inv.tamano,
                "cantidad_disponible": inv.cantidad_disponible,
            }
            for inv in inventario_actual
        ],
    }
    
    
 # =============================
# REPORTES - HELPERS
# =============================
def _fmt_ubicacion_externa(distrito, barrio, direccion):
    parts = [distrito, barrio, direccion]
    parts = [p for p in parts if p]
    return " · ".join(parts) if parts else "ubicación externa no especificada"


def _producto_display(prod: Producto | None, producto_id: int | None = None) -> str:
    if prod:
        return prod.nombre_cientifico or prod.nombre_natural or f"Producto #{prod.id}"
    if producto_id:
        return f"Producto #{producto_id}"
    return "Producto"


# =============================
# REPORTES - TRAZABILIDAD
# =============================
@app.get("/reportes/trazabilidad/{uuid_lote}")
def reporte_trazabilidad(
    uuid_lote: str,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "gestor_vivero"])),
):
    lote = (
        db.query(Lote)
        .join(Producto, Producto.id == Lote.producto_id)
        .filter(Lote.uuid_lote == uuid_lote)
        .first()
    )

    if not lote:
        raise HTTPException(status_code=404, detail="UUID no encontrado")

    producto = db.query(Producto).filter(Producto.id == lote.producto_id).first()

    detalles = (
        db.query(MovimientoLoteDetalle, Movimiento)
        .join(Movimiento, Movimiento.id == MovimientoLoteDetalle.movimiento_id)
        .filter(MovimientoLoteDetalle.uuid_lote == uuid_lote)
        .order_by(Movimiento.fecha_movimiento.asc(), Movimiento.id.asc())
        .all()
    )

    inventario_actual = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.uuid_lote == uuid_lote,
            InventarioLote.cantidad_disponible > 0,
        )
        .order_by(InventarioLote.zona.asc(), InventarioLote.tamano.asc())
        .all()
    )

    movimientos_out = []

    for det, mov in detalles:
        origen = (mov.origen_tipo or "").strip().lower()
        destino = (mov.destino_tipo or "").strip().lower()
        cantidad = int(det.cantidad or 0)
        nombre_producto = _producto_display(producto, lote.producto_id)

        if origen != "vivero" and destino == "vivero":
            descripcion = (
                f"El {mov.fecha_movimiento.strftime('%d/%m/%Y')} entraron {cantidad} unidades de "
                f"{nombre_producto}, tamaño {det.tamano_destino or '—'}, en la zona {det.zona_destino or '—'}."
            )
        elif origen == "vivero" and destino == "vivero":
            descripcion = (
                f"El {mov.fecha_movimiento.strftime('%d/%m/%Y')}, {cantidad} unidades de "
                f"{nombre_producto} pasaron de la zona {det.zona_origen or '—'} "
                f"({det.tamano_origen or '—'}) a la zona {det.zona_destino or '—'} "
                f"({det.tamano_destino or '—'})."
            )
        elif origen == "vivero" and destino != "vivero":
            ubicacion = _fmt_ubicacion_externa(
                mov.distrito_destino,
                mov.barrio_destino,
                mov.direccion_destino,
            )
            descripcion = (
                f"El {mov.fecha_movimiento.strftime('%d/%m/%Y')}, {cantidad} unidades de "
                f"{nombre_producto} salieron del vivero hacia {ubicacion}, "
                f"registrado por {mov.created_by or '—'}."
            )
        else:
            descripcion = (
                f"El {mov.fecha_movimiento.strftime('%d/%m/%Y')} se registró un movimiento de "
                f"{cantidad} unidades de {nombre_producto}."
            )

        movimientos_out.append(
            {
                "movimiento_id": mov.id,
                "fecha_movimiento": mov.fecha_movimiento,
                "fecha_caducidad": getattr(mov, "fecha_caducidad", None),
                "cantidad": cantidad,
                "origen_tipo": mov.origen_tipo,
                "destino_tipo": mov.destino_tipo,
                "zona_origen": det.zona_origen,
                "zona_destino": det.zona_destino,
                "tamano_origen": det.tamano_origen,
                "tamano_destino": det.tamano_destino,
                "distrito_destino": mov.distrito_destino,
                "barrio_destino": mov.barrio_destino,
                "direccion_destino": mov.direccion_destino,
                "created_by": mov.created_by,
                "descripcion": descripcion,
            }
        )

    return {
        "uuid_lote": lote.uuid_lote,
        "producto_id": lote.producto_id,
        "producto_nombre": _producto_display(producto, lote.producto_id),
        "cantidad_inicial": lote.cantidad_inicial,
        "fecha_entrada": lote.fecha_entrada,
        "movimientos": movimientos_out,
        "inventario_actual": [
            {
                "zona": inv.zona,
                "tamano": inv.tamano,
                "cantidad_disponible": inv.cantidad_disponible,
            }
            for inv in inventario_actual
        ],
    }


# =============================
# REPORTES - DISTRIBUCION
# =============================
@app.get("/reportes/distribucion")
def reporte_distribucion(
    producto: Optional[str] = None,
    producto_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "gestor_vivero"])),
):
    # Preferimos SIEMPRE el id exacto del producto elegido en el desplegable.
    # La búsqueda por nombre (ILIKE) es solo un respaldo cuando no hay id, y
    # puede devolver otro producto si el texto coincide con varios.
    prod = None
    if producto_id is not None:
        prod = db.query(Producto).filter(Producto.id == producto_id).first()
    else:
        producto = (producto or "").strip()
        if not producto:
            raise HTTPException(status_code=400, detail="Debes indicar el nombre del producto")
        prod = (
            db.query(Producto)
            .filter(
                or_(
                    Producto.nombre_cientifico.ilike(f"%{producto}%"),
                    Producto.nombre_natural.ilike(f"%{producto}%"),
                )
            )
            .order_by(Producto.nombre_cientifico.asc())
            .first()
        )

    if not prod:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    rows = (
        db.query(
            InventarioLote.zona,
            InventarioLote.tamano,
            func.sum(InventarioLote.cantidad_disponible).label("cantidad"),
        )
        .filter(
            InventarioLote.producto_id == prod.id,
            InventarioLote.cantidad_disponible > 0,
        )
        .group_by(InventarioLote.zona, InventarioLote.tamano)
        .order_by(InventarioLote.zona.asc(), InventarioLote.tamano.asc())
        .all()
    )

    distribucion = [
        {
            "zona": zona,
            "tamano": tamano,
            "cantidad": int(cantidad or 0),
        }
        for zona, tamano, cantidad in rows
    ]

    stock_total = sum(int(r["cantidad"]) for r in distribucion)

    return {
        "producto_id": prod.id,
        "producto_nombre": _producto_display(prod, prod.id),
        "producto_nombre_cientifico": prod.nombre_cientifico,
        "producto_nombre_natural": prod.nombre_natural,
        "stock_total": stock_total,
        "distribucion": distribucion,
    }


# =============================
# REPORTES - STOCK BAJO
# =============================
@app.get("/reportes/stock-bajo")
def reporte_stock_bajo(
    margen_pct: int = 20,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "gestor_vivero"])),
):
    productos = db.query(Producto).order_by(Producto.nombre_cientifico.asc()).all()

    stock_rows = (
        db.query(
            InventarioLote.producto_id,
            func.sum(InventarioLote.cantidad_disponible).label("stock_total"),
        )
        .filter(InventarioLote.cantidad_disponible > 0)
        .group_by(InventarioLote.producto_id)
        .all()
    )

    stock_map = {producto_id: int(stock_total or 0) for producto_id, stock_total in stock_rows}

    bajo_minimo = []
    proximos = []

    for p in productos:
        stock_actual = int(stock_map.get(p.id, 0))
        stock_minimo = int(p.stock_minimo or 0)

        if stock_minimo <= 0:
            continue

        umbral_alerta = int(round(stock_minimo * (1 + (max(1, margen_pct) / 100))))

        row = {
            "producto_id": p.id,
            "producto_nombre": _producto_display(p, p.id),
            "stock_actual": stock_actual,
            "stock_minimo": stock_minimo,
            "umbral_alerta": umbral_alerta,
        }

        if stock_actual < stock_minimo:
            bajo_minimo.append(row)
        elif stock_actual <= umbral_alerta:
            proximos.append(row)

    bajo_minimo.sort(key=lambda x: (x["stock_actual"] - x["stock_minimo"], x["producto_nombre"]))
    proximos.sort(key=lambda x: (x["stock_actual"] - x["stock_minimo"], x["producto_nombre"]))

    return {
        "margen_pct": margen_pct,
        "bajo_minimo": bajo_minimo,
        "proximos": proximos,
    }


# =============================
# REPORTES - MOVIMIENTOS EXTERNOS
# =============================
@app.get("/reportes/movimientos-externos")
def reporte_movimientos_externos(
    fecha_desde: str | None = None,
    fecha_hasta: str | None = None,
    distrito: str | None = None,
    barrio: str | None = None,
    direccion: str | None = None,
    categoria: str | None = None,
    subcategoria: str | None = None,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    q = (
        db.query(Movimiento, Producto, PedidoItem)
        .join(Producto, Producto.id == Movimiento.producto_id)
        .outerjoin(PedidoItem, PedidoItem.id == Movimiento.pedido_item_id)
        .filter(func.lower(Movimiento.origen_tipo) == "vivero")
        .filter(
            or_(
                func.lower(Movimiento.destino_tipo) != "vivero",
                Movimiento.distrito_destino.isnot(None),
                Movimiento.barrio_destino.isnot(None),
                Movimiento.direccion_destino.isnot(None),
            )
        )
    )

    if fecha_desde:
        try:
            dt_desde = datetime.strptime(fecha_desde, "%Y-%m-%d")
            q = q.filter(Movimiento.fecha_movimiento >= dt_desde)
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_desde inválida")

    if fecha_hasta:
        try:
            dt_hasta = datetime.strptime(fecha_hasta, "%Y-%m-%d")
            dt_hasta = dt_hasta.replace(hour=23, minute=59, second=59)
            q = q.filter(Movimiento.fecha_movimiento <= dt_hasta)
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_hasta inválida")

    if distrito:
        q = q.filter(Movimiento.distrito_destino.ilike(f"%{distrito.strip()}%"))

    if barrio:
        q = q.filter(Movimiento.barrio_destino.ilike(f"%{barrio.strip()}%"))

    if direccion:
        q = q.filter(Movimiento.direccion_destino.ilike(f"%{direccion.strip()}%"))

    if categoria:
        q = q.filter(func.lower(Producto.categoria) == categoria.strip().lower())

    if subcategoria:
        q = q.filter(func.lower(Producto.subcategoria) == subcategoria.strip().lower())

    rows = q.order_by(Movimiento.fecha_movimiento.desc(), Movimiento.id.desc()).all()

    return [
        {
            "movimiento_id": mov.id,
            "fecha_movimiento": mov.fecha_movimiento,
            "producto_id": mov.producto_id,
            "producto_nombre": _producto_display(prod, mov.producto_id),
            "producto_nombre_cientifico": getattr(prod, "nombre_cientifico", None),
            "producto_nombre_natural": getattr(prod, "nombre_natural", None),
            "producto_categoria": getattr(prod, "categoria", None),
            "producto_subcategoria": getattr(prod, "subcategoria", None),
            "cantidad": mov.cantidad,
            "origen_tipo": mov.origen_tipo,
            "destino_tipo": mov.destino_tipo,
            "zona_origen": mov.zona_origen,
            "zona_destino": mov.zona_destino,
            "tamano_origen": mov.tamano_origen,
            "tamano_destino": mov.tamano_destino,
            "distrito_destino": mov.distrito_destino,
            "barrio_destino": mov.barrio_destino,
            "direccion_destino": mov.direccion_destino,
            "matriculas": _parse_matriculas(getattr(item, "matriculas", None)) if item else [],
            "created_by": mov.created_by,
        }
        for mov, prod, item in rows
    ]
    
    
# =========================
# INVENTARIO POR ZONA
# =========================
def _normalize_zona_id(value: str | None) -> str:
    # Normalización tolerante: lowercase, sin tildes ni separadores, y sin
    # los prefijos "zona"/"zonazona" que añade el editor de mapa. Permite que
    # "Almacén", "almacen", "Zona-Almacen" y "zona_almacén" colapsen al
    # mismo valor canónico al comparar contra inventario_lote.zona.
    raw = (value or "").strip().lower()
    raw = unicodedata.normalize("NFKD", raw)
    raw = "".join(c for c in raw if not unicodedata.combining(c))
    raw = raw.replace("_", "").replace("-", "").replace(" ", "")
    if raw.startswith("zonazona"):
        raw = raw[len("zonazona"):]
    if raw.startswith("zona"):
        raw = raw[len("zona"):]
    return raw


def _num_clean(n) -> float | int:
    """Devuelve int si el valor es entero (unidades) o float redondeado si no
    (kg/litros/m³). Mantiene limpia la respuesta del mapa."""
    f = float(n)
    r = round(f, 3)
    return int(r) if abs(r - round(r)) < 1e-9 else r


@app.get("/zonas/{zona_id}/items")
def get_zona_items(zona_id: str, db: Session = Depends(get_db)):
    zona_norm = _normalize_zona_id(zona_id)

    # El stock de la zona se calcula DESDE LOS MOVIMIENTOS (misma lógica que el
    # modal de movimientos en el frontend), no desde InventarioLote, para que el
    # mapa y la lista de movimientos siempre concuerden: se suma lo que entra a
    # la zona (movimientos con destino Vivero y zona_destino = esta) y se resta
    # lo que sale (origen Vivero y zona_origen = esta). El inventario del vivero
    # es pequeño, así que recorrer los movimientos en Python es barato.
    movimientos = db.query(Movimiento).all()

    # (producto_id, tamaño) -> cantidad neta en esta zona.
    agg: dict[tuple[int, str], float] = {}
    for m in movimientos:
        cant = float(getattr(m, "cantidad", 0) or 0)
        if cant == 0:
            continue
        producto_id = getattr(m, "producto_id", None)
        if producto_id is None:
            continue

        destino = _norm_str(getattr(m, "destino_tipo", None))
        origen = _norm_str(getattr(m, "origen_tipo", None))
        zona_destino = getattr(m, "zona_destino", None)
        zona_origen = getattr(m, "zona_origen", None)
        tam_destino = (getattr(m, "tamano_destino", None) or "").strip()
        tam_origen = (getattr(m, "tamano_origen", None) or "").strip()

        if destino == "vivero" and zona_destino and tam_destino and _normalize_zona_id(zona_destino) == zona_norm:
            key = (producto_id, tam_destino)
            agg[key] = agg.get(key, 0.0) + cant
        if origen == "vivero" and zona_origen and tam_origen and _normalize_zona_id(zona_origen) == zona_norm:
            key = (producto_id, tam_origen)
            agg[key] = agg.get(key, 0.0) - cant

    # Solo productos con stock neto positivo.
    prod_ids = {pid for (pid, _t), q in agg.items() if q > 1e-9}
    prod_rows: dict[int, Producto] = {}
    if prod_ids:
        for prod in db.query(Producto).filter(Producto.id.in_(prod_ids)).all():
            prod_rows[prod.id] = prod

    productos: dict[int, dict] = {}
    for (producto_id, tamano), qty in agg.items():
        if qty <= 1e-9:
            continue
        prod = prod_rows.get(producto_id)
        if producto_id not in productos:
            productos[producto_id] = {
                "producto_id": producto_id,
                "nombre_cientifico": getattr(prod, "nombre_cientifico", None),
                "nombre_natural": getattr(prod, "nombre_natural", None),
                "categoria": getattr(prod, "categoria", None),
                "subcategoria": getattr(prod, "subcategoria", None),
                "es_interno": bool(getattr(prod, "es_interno", False)),
                "cantidad": 0.0,
                "tamanos_map": {},
            }
        tam = tamano or "N/A"
        productos[producto_id]["cantidad"] += qty
        productos[producto_id]["tamanos_map"][tam] = (
            productos[producto_id]["tamanos_map"].get(tam, 0.0) + qty
        )

    items = []
    for item in productos.values():
        tamanos = [
            {"tamano": tamano, "cantidad": _num_clean(cantidad)}
            for tamano, cantidad in sorted(item["tamanos_map"].items(), key=lambda x: x[0])
        ]
        items.append(
            {
                "producto_id": item["producto_id"],
                "nombre_cientifico": item["nombre_cientifico"],
                "nombre_natural": item["nombre_natural"],
                "categoria": item["categoria"],
                "subcategoria": item["subcategoria"],
                "es_interno": item["es_interno"],
                "cantidad": _num_clean(item["cantidad"]),
                "tamanos": tamanos,
            }
        )

    items.sort(key=lambda x: (x.get("nombre_cientifico") or x.get("nombre_natural") or "").lower())

    return {
        "zona": zona_id,
        "zona_normalizada": zona_norm,
        "total_productos": len(items),
        # True si TODOS los productos de la zona son internos (para el checkbox
        # "Marcar como interna"). Si la zona está vacía, es False.
        "todos_internos": bool(items) and all(it.get("es_interno") for it in items),
        "items": items,
    }


class ZonaInternaRequest(BaseModel):
    interno: bool


@app.post("/zonas/{zona_id}/marcar-interna")
def marcar_zona_interna(
    zona_id: str,
    payload: ZonaInternaRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Marca (o desmarca) como INTERNOS todos los productos con stock en la zona.
    Los productos internos no los ve ni puede pedir la empresa externa."""
    zona_norm = _normalize_zona_id(zona_id)
    movimientos = db.query(Movimiento).all()

    # Neto por (producto, tamaño) en la zona (misma lógica que get_zona_items).
    agg: dict[tuple, float] = {}
    for m in movimientos:
        cant = float(getattr(m, "cantidad", 0) or 0)
        if cant == 0:
            continue
        pid = getattr(m, "producto_id", None)
        if pid is None:
            continue
        destino = _norm_str(getattr(m, "destino_tipo", None))
        origen = _norm_str(getattr(m, "origen_tipo", None))
        zd = getattr(m, "zona_destino", None)
        zo = getattr(m, "zona_origen", None)
        td = (getattr(m, "tamano_destino", None) or "").strip()
        to = (getattr(m, "tamano_origen", None) or "").strip()
        if destino == "vivero" and zd and td and _normalize_zona_id(zd) == zona_norm:
            agg[(pid, td)] = agg.get((pid, td), 0.0) + cant
        if origen == "vivero" and zo and to and _normalize_zona_id(zo) == zona_norm:
            agg[(pid, to)] = agg.get((pid, to), 0.0) - cant

    prod_ids = sorted({pid for (pid, _t), q in agg.items() if q > 1e-9})
    if not prod_ids:
        return {"ok": True, "actualizados": 0, "interno": bool(payload.interno), "producto_ids": []}

    actualizados = (
        db.query(Producto)
        .filter(Producto.id.in_(prod_ids))
        .update({Producto.es_interno: bool(payload.interno)}, synchronize_session=False)
    )
    db.commit()
    return {
        "ok": True,
        "actualizados": int(actualizados or 0),
        "interno": bool(payload.interno),
        "producto_ids": prod_ids,
    }


# =============================
# GESTIÓN DE USUARIOS (ADMIN)
# =============================
ALLOWED_ROLES = {"admin", "manager", "tecnico", "gestor_vivero", "empresa_externa", "ute_manager", "proveedor", "observador"}
ALLOWED_STATUSES_FOR_UPDATE = {"activo", "inactivo", "bloqueado", "pendiente"}


class AdminUserCreate(BaseModel):
    username: str
    email: str
    rol: str
    status: Optional[str] = "pendiente"


class AdminUserUpdate(BaseModel):
    email: Optional[str] = None
    rol: Optional[str] = None
    status: Optional[str] = None


def _user_admin_dict(u: Usuario) -> dict:
    last_token = None
    return {
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "rol": u.rol,
        "status": u.status,
        "failed_login_attempts": u.failed_login_attempts or 0,
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "updated_at": u.updated_at.isoformat() if u.updated_at else None,
    }


def _normalize_email(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip().lower()
    return cleaned or None


def _validate_email_or_400(email: Optional[str]) -> str:
    cleaned = _normalize_email(email)
    if not cleaned or "@" not in cleaned or "." not in cleaned.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Email inválido.")
    return cleaned


@app.get("/admin/users")
def admin_list_users(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    users = db.query(Usuario).order_by(Usuario.username.asc()).all()
    return [_user_admin_dict(u) for u in users]


@app.post("/admin/users", status_code=201)
def admin_create_user(
    payload: AdminUserCreate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    username = (payload.username or "").strip()
    if len(username) < 3:
        raise HTTPException(status_code=400, detail="El username debe tener al menos 3 caracteres.")

    email = _validate_email_or_400(payload.email)
    rol = (payload.rol or "").strip().lower()
    if rol not in ALLOWED_ROLES:
        raise HTTPException(status_code=400, detail="Rol no válido.")

    status_norm = (payload.status or "pendiente").strip().lower()
    # Solo permitimos crear en 'pendiente' o 'activo'. Activo será raro pero permitido.
    if status_norm not in {"pendiente", "activo"}:
        raise HTTPException(status_code=400, detail="Estado inicial no válido.")

    # Verificar unicidad
    existing_username = db.query(Usuario).filter(func.lower(Usuario.username) == username.lower()).first()
    if existing_username:
        raise HTTPException(status_code=409, detail="Ya existe un usuario con ese nombre.")

    existing_email = db.query(Usuario).filter(func.lower(Usuario.email) == email).first()
    if existing_email:
        raise HTTPException(status_code=409, detail="Ya existe un usuario con ese email.")

    # Password placeholder hasheado: nunca conocido por nadie. Se reemplaza al activar.
    placeholder = pwd_context.hash(uuid.uuid4().hex)

    user = Usuario(
        username=username,
        email=email,
        password_hash=placeholder,
        status=status_norm,
        rol=rol,
        failed_login_attempts=0,
    )
    db.add(user)
    db.flush()

    # Generar token de activación + enviar email solo si queda en pendiente
    if status_norm == "pendiente":
        raw_token = account_tokens.issue_token(
            db, user, "activate", created_by=current_user.username
        )
        db.commit()
        try:
            email_service.send_invitation_email(
                to=user.email, username=user.username, token=raw_token
            )
        except Exception as e:  # noqa: BLE001
            print(f"[admin_create_user] Email send failed: {e}")
    else:
        db.commit()

    db.refresh(user)
    return _user_admin_dict(user)


@app.patch("/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    payload: AdminUserUpdate,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")

    if payload.email is not None:
        new_email = _validate_email_or_400(payload.email)
        existing = (
            db.query(Usuario)
            .filter(func.lower(Usuario.email) == new_email, Usuario.id != user.id)
            .first()
        )
        if existing:
            raise HTTPException(status_code=409, detail="Otro usuario ya tiene ese email.")
        user.email = new_email

    if payload.rol is not None:
        rol = payload.rol.strip().lower()
        if rol not in ALLOWED_ROLES:
            raise HTTPException(status_code=400, detail="Rol no válido.")
        # Evitar dejar el sistema sin admins
        if user.rol == "admin" and rol != "admin":
            admin_count = db.query(Usuario).filter(
                Usuario.rol == "admin", Usuario.status == "activo", Usuario.id != user.id
            ).count()
            if admin_count == 0:
                raise HTTPException(
                    status_code=400,
                    detail="No puedes quitar el rol de admin al último administrador activo.",
                )
        user.rol = rol

    if payload.status is not None:
        new_status = payload.status.strip().lower()
        if new_status not in ALLOWED_STATUSES_FOR_UPDATE:
            raise HTTPException(status_code=400, detail="Estado no válido.")
        # Si pasamos a activo o inactivo desde bloqueado, reseteamos el contador
        if new_status in {"activo", "inactivo"}:
            user.failed_login_attempts = 0
        # Idem: no dejar al sistema sin admins activos
        if user.rol == "admin" and user.status == "activo" and new_status != "activo":
            admin_count = db.query(Usuario).filter(
                Usuario.rol == "admin", Usuario.status == "activo", Usuario.id != user.id
            ).count()
            if admin_count == 0:
                raise HTTPException(
                    status_code=400,
                    detail="No puedes desactivar al último administrador activo.",
                )
        user.status = new_status

    db.add(user)
    db.commit()
    db.refresh(user)
    return _user_admin_dict(user)


@app.delete("/admin/users/{user_id}")
def admin_delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")

    # No te dejes a ti mismo fuera del sistema.
    if user.id == current_user.id:
        raise HTTPException(
            status_code=400,
            detail="No puedes borrar tu propio usuario.",
        )

    # No dejar al sistema sin admins activos.
    if (user.rol or "").lower() == "admin":
        admin_count = db.query(Usuario).filter(
            Usuario.rol == "admin",
            Usuario.status == "activo",
            Usuario.id != user.id,
        ).count()
        if admin_count == 0:
            raise HTTPException(
                status_code=400,
                detail="No puedes borrar al último administrador activo.",
            )

    # Borrado en cascada manual de tokens (FK sin ondelete=CASCADE).
    db.query(AccountToken).filter(AccountToken.user_id == user.id).delete(
        synchronize_session=False
    )
    db.delete(user)
    db.commit()

    return {"ok": True, "deleted_user_id": user_id}


@app.post("/admin/users/{user_id}/resend-invitation")
def admin_resend_invitation(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if (user.status or "").strip().lower() != "pendiente":
        raise HTTPException(
            status_code=400,
            detail="Solo se puede reenviar invitación a usuarios en estado 'pendiente'.",
        )
    if not user.email:
        raise HTTPException(status_code=400, detail="El usuario no tiene email registrado.")

    raw_token = account_tokens.issue_token(db, user, "activate", created_by=current_user.username)
    db.commit()
    try:
        email_service.send_invitation_email(
            to=user.email, username=user.username, token=raw_token, strict=True
        )
    except Exception as e:  # noqa: BLE001
        print(f"[admin_resend_invitation] Email send failed: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"No se pudo enviar el correo: {e}")
    return {"ok": True, "sent_to": user.email, "driver": email_service.config_status().get("driver")}


@app.post("/admin/users/{user_id}/reset-password")
def admin_reset_password(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if not user.email:
        raise HTTPException(status_code=400, detail="El usuario no tiene email registrado.")

    raw_token = account_tokens.issue_token(db, user, "reset", created_by=current_user.username)
    db.commit()
    try:
        email_service.send_reset_password_email(
            to=user.email, username=user.username, token=raw_token, strict=True
        )
    except Exception as e:  # noqa: BLE001
        print(f"[admin_reset_password] Email send failed: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"No se pudo enviar el correo: {e}")
    return {"ok": True, "sent_to": user.email, "driver": email_service.config_status().get("driver")}


@app.post("/admin/users/{user_id}/unlock")
def admin_unlock_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if (user.status or "").strip().lower() != "bloqueado":
        raise HTTPException(
            status_code=400,
            detail="Solo se puede desbloquear a usuarios en estado 'bloqueado'.",
        )
    if not user.email:
        raise HTTPException(status_code=400, detail="El usuario no tiene email registrado.")

    raw_token = account_tokens.issue_token(db, user, "unlock", created_by=current_user.username)
    db.commit()
    try:
        email_service.send_unlock_email(
            to=user.email, username=user.username, token=raw_token, strict=True
        )
    except Exception as e:  # noqa: BLE001
        print(f"[admin_unlock_user] Email send failed: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"No se pudo enviar el correo: {e}")
    return {"ok": True, "sent_to": user.email, "driver": email_service.config_status().get("driver")}


@app.post("/admin/users/{user_id}/mark-active")
def admin_mark_active(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Desbloqueo DIRECTO desde el panel (sin correo): reactiva la cuenta con su
    contraseña actual y pone a cero el contador de intentos fallidos."""
    user = db.query(Usuario).filter(Usuario.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if (user.status or "").strip().lower() != "bloqueado":
        raise HTTPException(
            status_code=400,
            detail="Solo se puede desbloquear a usuarios en estado 'bloqueado'.",
        )
    user.status = "activo"
    user.failed_login_attempts = 0
    db.add(user)
    db.commit()
    return {"ok": True, "username": user.username, "status": user.status}


# =============================
# TOKENS PÚBLICOS (sin auth)
# Activación inicial · Reset password · Unlock
# =============================
class ConsumeTokenIn(BaseModel):
    new_password: str


# Símbolos aceptados como "carácter especial" en la contraseña.
_PASSWORD_SYMBOLS = "!*#_@"


def _validate_password_or_400(pwd: str) -> str:
    if not pwd or len(pwd) < 8:
        raise HTTPException(
            status_code=400,
            detail="La contraseña debe tener al menos 8 caracteres.",
        )
    if len(pwd) > 200:
        raise HTTPException(
            status_code=400,
            detail="La contraseña es demasiado larga.",
        )
    if not any(c.isupper() for c in pwd):
        raise HTTPException(status_code=400, detail="La contraseña debe incluir al menos una letra mayúscula.")
    if not any(c.islower() for c in pwd):
        raise HTTPException(status_code=400, detail="La contraseña debe incluir al menos una letra minúscula.")
    if not any(c.isdigit() for c in pwd):
        raise HTTPException(status_code=400, detail="La contraseña debe incluir al menos un número.")
    if not any(c in _PASSWORD_SYMBOLS for c in pwd):
        raise HTTPException(status_code=400, detail="La contraseña debe incluir al menos un símbolo (! * # _ @).")
    return pwd


class ForgotPasswordIn(BaseModel):
    email: str


@app.get("/admin/email-config")
def admin_email_config(current_user: Usuario = Depends(require_roles(["admin"]))):
    """Estado de la configuración de correo (sin secretos), para diagnóstico."""
    return email_service.config_status()


@app.post("/admin/email-test")
def admin_email_test(
    to: str,
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Envía un correo de prueba al destino indicado y reporta si funcionó."""
    dest = (to or "").strip()
    if not dest:
        raise HTTPException(status_code=400, detail="Indica un email de destino.")
    try:
        email_service.send_test_email(to=dest)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Fallo al enviar el correo de prueba: {e}")
    return {"ok": True, "driver": email_service.config_status().get("driver"), "to": dest}


@app.post("/auth/forgot-password")
def auth_forgot_password(payload: ForgotPasswordIn, db: Session = Depends(get_db)):
    """
    Endpoint público (sin auth) para solicitar reset de contraseña desde el login.
    Si el email coincide con el de un usuario (activo o bloqueado), envía un email
    con el enlace de reset. Si no coincide, ignora silenciosamente la petición.
    Los emails son únicos por usuario, así que basta con el email.

    En todos los casos devuelve 200 OK con el mismo mensaje genérico para no
    filtrar información sobre qué emails existen en el sistema.
    """
    GENERIC_RESPONSE = {
        "ok": True,
        "message": (
            "Si el email coincide con una cuenta válida, recibirás un email "
            "con instrucciones para restablecer tu contraseña."
        ),
    }

    email = (payload.email or "").strip().lower()

    if not email:
        return GENERIC_RESPONSE

    user = (
        db.query(Usuario)
        .filter(func.lower(Usuario.email) == email)
        .first()
    )

    if not user:
        return GENERIC_RESPONSE

    # Solo procesamos si el usuario está en un estado en el que un reset tiene sentido.
    status_norm = (user.status or "").strip().lower()
    if status_norm not in {"activo", "bloqueado"}:
        return GENERIC_RESPONSE

    try:
        raw_token = account_tokens.issue_token(db, user, "reset", created_by="self-service")
        db.commit()
        email_service.send_reset_password_email(
            to=user.email, username=user.username, token=raw_token
        )
    except Exception as e:  # noqa: BLE001
        # Tampoco filtramos el error al cliente.
        print(f"[auth_forgot_password] Error procesando solicitud: {e}")

    return GENERIC_RESPONSE


@app.get("/auth/token/{token}")
def auth_token_validate(token: str, db: Session = Depends(get_db)):
    """
    Valida un token de activación/reset/unlock y devuelve metadatos seguros para
    pintar el formulario en el frontend. NO devuelve datos sensibles.
    """
    try:
        record = account_tokens.lookup_token(db, token)
    except account_tokens.TokenValidationError as e:
        raise HTTPException(status_code=400, detail={"code": e.code, "message": e.message})

    user = db.query(Usuario).filter(Usuario.id == record.user_id).first()
    if not user:
        raise HTTPException(status_code=400, detail={"code": "invalid", "message": "Token inválido."})

    return {
        "purpose": record.purpose,
        "username": user.username,
        "expires_at": record.expires_at.isoformat() + "Z",
    }


@app.post("/auth/token/{token}/consume")
def auth_token_consume(
    token: str,
    payload: ConsumeTokenIn,
    db: Session = Depends(get_db),
):
    """
    Consume un token y fija la nueva contraseña del usuario asociado.
    Operación atómica: marca el token como usado, actualiza password, ajusta status.
    """
    try:
        record = account_tokens.lookup_token(db, token)
    except account_tokens.TokenValidationError as e:
        raise HTTPException(status_code=400, detail={"code": e.code, "message": e.message})

    user = db.query(Usuario).filter(Usuario.id == record.user_id).first()
    if not user:
        raise HTTPException(status_code=400, detail={"code": "invalid", "message": "Token inválido."})

    new_password = _validate_password_or_400(payload.new_password)

    user.password_hash = pwd_context.hash(new_password)

    # Cualquier propósito deja al usuario activo y con contador de fallos a 0.
    user.status = "activo"
    user.failed_login_attempts = 0

    account_tokens.consume_token(db, record)
    db.add(user)
    db.commit()

    return {"ok": True, "purpose": record.purpose}


# =============================
# CONFIGURACIÓN DE ZONAS DEL MAPA
# =============================
class ZonaPolygonIn(BaseModel):
    id: str
    apiId: Optional[str] = None
    api_id: Optional[str] = None  # acepta ambos por flexibilidad
    nombre: str
    color: str
    puntos: str


def _serialize_zona(z: ZonaPolygon) -> dict:
    return {
        "id": z.id,
        "apiId": z.api_id,
        "nombre": z.nombre,
        "color": z.color,
        "puntos": z.puntos,
    }


@app.get("/zonas-config")
def get_zonas_config(db: Session = Depends(get_db)):
    """
    Devuelve la configuración de zonas del mapa.
    Endpoint público (sin auth): cualquiera con acceso al frontend lo necesita
    para pintar el mapa, igual que las imágenes estáticas.

    Si la tabla está vacía (primer arranque tras el deploy), devuelve []. El
    frontend tiene un fallback al fichero estático `zonasConfig.js` en ese caso.
    """
    rows = db.query(ZonaPolygon).order_by(ZonaPolygon.sort_order.asc(), ZonaPolygon.id.asc()).all()
    return [_serialize_zona(z) for z in rows]


@app.put("/zonas-config")
def put_zonas_config(
    payload: list[ZonaPolygonIn],
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """
    Reemplaza la configuración de zonas completa. Solo admin.

    Estrategia: borrado + insert en bloque, dentro de una transacción.
    Para los volúmenes esperados (decenas de zonas) es la opción más simple
    y robusta. El sort_order se asigna por la posición en el array enviado.
    """
    if not isinstance(payload, list):
        raise HTTPException(status_code=400, detail="Se esperaba un array de zonas.")

    # Validaciones mínimas
    seen_ids = set()
    for idx, z in enumerate(payload):
        zid = (z.id or "").strip()
        if not zid:
            raise HTTPException(status_code=400, detail=f"Zona en posición {idx} sin id.")
        if zid in seen_ids:
            raise HTTPException(status_code=400, detail=f"Id duplicado: {zid}")
        seen_ids.add(zid)
        if not (z.nombre or "").strip():
            raise HTTPException(status_code=400, detail=f"Zona {zid} sin nombre.")
        if not (z.puntos or "").strip():
            raise HTTPException(status_code=400, detail=f"Zona {zid} sin puntos.")

    # Reemplazo atómico: vaciamos y reinsertamos.
    db.query(ZonaPolygon).delete(synchronize_session=False)
    now = datetime.utcnow()
    for idx, z in enumerate(payload):
        api_id = (z.api_id or z.apiId or z.id).strip()
        db.add(
            ZonaPolygon(
                id=z.id.strip(),
                api_id=api_id,
                nombre=z.nombre.strip(),
                color=(z.color or "#cccccc").strip(),
                puntos=z.puntos.strip(),
                sort_order=idx,
                updated_at=now,
                updated_by=current_user.username,
            )
        )
    db.commit()

    rows = db.query(ZonaPolygon).order_by(ZonaPolygon.sort_order.asc(), ZonaPolygon.id.asc()).all()
    return [_serialize_zona(z) for z in rows]


# =============================
# CALENDARIO (agenda compartida)
# =============================
_ROLES_VALIDOS_CAL = ["admin", "manager", "tecnico", "gestor_vivero", "empresa_externa", "ute_manager", "proveedor", "observador"]


def _csv_a_roles(csv: str) -> list[str]:
    return [r.strip().lower() for r in (csv or "").split(",") if r.strip()]


def _csv_a_fechas(csv: str) -> list[str]:
    return [r.strip() for r in (csv or "").split(",") if r.strip()]


def _es_dia_no_laborable(fecha, cfg: "CalendarioConfig") -> bool:
    """True si la fecha es fin de semana (sábado/domingo) o festivo configurado."""
    if fecha.weekday() >= 5:  # 5=sábado, 6=domingo
        return True
    return fecha.isoformat() in set(_csv_a_fechas(getattr(cfg, "festivos", "") or ""))


def _get_calendario_config(db: Session) -> CalendarioConfig:
    cfg = db.query(CalendarioConfig).order_by(CalendarioConfig.id.asc()).first()
    if cfg is None:
        # Por defecto: ven los roles operativos; editan admin y manager.
        cfg = CalendarioConfig(
            roles_ver="admin,manager,tecnico,gestor_vivero,observador,empresa_externa,ute_manager",
            roles_editar="admin,manager,ute_manager",
        )
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def _puede_ver_calendario(cfg: CalendarioConfig, user: Usuario) -> bool:
    rol = (user.rol or "").strip().lower()
    return rol == "admin" or rol in _csv_a_roles(cfg.roles_ver)


def _puede_editar_calendario(cfg: CalendarioConfig, user: Usuario) -> bool:
    rol = (user.rol or "").strip().lower()
    return rol == "admin" or rol in _csv_a_roles(cfg.roles_editar)


def _evento_to_dict(ev: EventoCalendario) -> dict:
    return {
        "id": ev.id,
        "titulo": ev.titulo,
        "descripcion": ev.descripcion,
        "fecha": ev.fecha.isoformat() if ev.fecha else None,
        "hora_inicio": ev.hora_inicio,
        "hora_fin": ev.hora_fin,
        "created_by": ev.created_by,
    }


def _validar_hora(valor):
    """Devuelve 'HH:MM' validada o None (acepta vacío → None)."""
    v = (valor or "").strip()
    if not v:
        return None
    try:
        hh, mm = v.split(":")
        hh_i, mm_i = int(hh), int(mm)
        # Minutos solo en tramos de cuarto de hora y dentro del horario laboral
        # 07:00–19:00 (7 de la mañana a 7 de la tarde), 19:00 incluido.
        en_franja = (7 <= hh_i <= 18 and mm_i in (0, 15, 30, 45)) or (hh_i == 19 and mm_i == 0)
        if en_franja:
            return f"{hh_i:02d}:{mm_i:02d}"
    except (ValueError, AttributeError):
        pass
    raise HTTPException(
        status_code=400,
        detail=f"Hora inválida: solo se permiten entradas entre las 07:00 y las 19:00, en tramos de 15 minutos ({valor}).",
    )


class CalendarioConfigIn(BaseModel):
    roles_ver: List[str] = []
    roles_editar: List[str] = []
    festivos: List[str] = []


class EventoCalendarioIn(BaseModel):
    titulo: str
    descripcion: Optional[str] = None
    fecha: str  # "YYYY-MM-DD"
    hora_inicio: Optional[str] = None
    hora_fin: Optional[str] = None


@app.get("/calendario/config")
def get_calendario_config(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Devuelve la configuración de permisos y lo que ESTE usuario puede hacer."""
    cfg = _get_calendario_config(db)
    return {
        "roles_ver": _csv_a_roles(cfg.roles_ver),
        "roles_editar": _csv_a_roles(cfg.roles_editar),
        "festivos": _csv_a_fechas(cfg.festivos),
        "puede_ver": _puede_ver_calendario(cfg, current_user),
        "puede_editar": _puede_editar_calendario(cfg, current_user),
        "es_admin": (current_user.rol or "").strip().lower() == "admin",
        "roles_disponibles": _ROLES_VALIDOS_CAL,
    }


@app.put("/calendario/config")
def put_calendario_config(
    payload: CalendarioConfigIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Solo admin: define qué roles pueden VER y EDITAR el calendario."""
    cfg = _get_calendario_config(db)

    def _limpiar(roles):
        vistos = []
        for x in (roles or []):
            r = str(x).strip().lower()
            if r in _ROLES_VALIDOS_CAL and r not in vistos:
                vistos.append(r)
        return ",".join(vistos)

    def _limpiar_festivos(fechas):
        vistos = []
        for x in (fechas or []):
            s = str(x).strip()
            if not s:
                continue
            try:
                iso = date.fromisoformat(s).isoformat()
            except ValueError:
                raise HTTPException(status_code=400, detail=f"Festivo con fecha inválida: {x}")
            if iso not in vistos:
                vistos.append(iso)
        return ",".join(sorted(vistos))

    cfg.roles_ver = _limpiar(payload.roles_ver)
    cfg.roles_editar = _limpiar(payload.roles_editar)
    cfg.festivos = _limpiar_festivos(payload.festivos)
    cfg.updated_by = current_user.username
    db.commit()
    db.refresh(cfg)
    return {
        "roles_ver": _csv_a_roles(cfg.roles_ver),
        "roles_editar": _csv_a_roles(cfg.roles_editar),
        "festivos": _csv_a_fechas(cfg.festivos),
    }


@app.get("/calendario/eventos")
def list_calendario_eventos(
    desde: Optional[str] = None,
    hasta: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    cfg = _get_calendario_config(db)
    if not _puede_ver_calendario(cfg, current_user):
        raise HTTPException(status_code=403, detail="No tienes permiso para ver el calendario.")
    q = db.query(EventoCalendario)
    try:
        if desde:
            q = q.filter(EventoCalendario.fecha >= date.fromisoformat(desde))
        if hasta:
            q = q.filter(EventoCalendario.fecha <= date.fromisoformat(hasta))
    except ValueError:
        raise HTTPException(status_code=400, detail="Rango de fechas inválido.")
    eventos = q.order_by(EventoCalendario.fecha.asc(), EventoCalendario.hora_inicio.asc().nullsfirst()).all()
    return [_evento_to_dict(e) for e in eventos]


@app.post("/calendario/eventos")
def crear_calendario_evento(
    payload: EventoCalendarioIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    cfg = _get_calendario_config(db)
    if not _puede_editar_calendario(cfg, current_user):
        raise HTTPException(status_code=403, detail="No tienes permiso para editar el calendario.")
    titulo = (payload.titulo or "").strip()
    if not titulo:
        raise HTTPException(status_code=400, detail="El título es obligatorio.")
    try:
        fecha = date.fromisoformat((payload.fecha or "").strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Fecha inválida.")
    if _es_dia_no_laborable(fecha, cfg):
        raise HTTPException(status_code=400, detail="No se pueden fijar entradas en días no laborables (fines de semana o festivos).")
    ev = EventoCalendario(
        titulo=titulo[:200],
        descripcion=(payload.descripcion or "").strip() or None,
        fecha=fecha,
        hora_inicio=_validar_hora(payload.hora_inicio),
        hora_fin=_validar_hora(payload.hora_fin),
        created_by=current_user.username,
    )
    db.add(ev)
    db.commit()
    db.refresh(ev)
    return _evento_to_dict(ev)


@app.put("/calendario/eventos/{evento_id}")
def actualizar_calendario_evento(
    evento_id: int,
    payload: EventoCalendarioIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    cfg = _get_calendario_config(db)
    # Editar una entrada YA EXISTENTE queda reservado al administrador.
    if (current_user.rol or "").strip().lower() != "admin":
        raise HTTPException(status_code=403, detail="Solo el administrador puede modificar entradas del calendario.")
    ev = db.query(EventoCalendario).filter(EventoCalendario.id == evento_id).first()
    if not ev:
        raise HTTPException(status_code=404, detail="Entrada no encontrada.")
    titulo = (payload.titulo or "").strip()
    if not titulo:
        raise HTTPException(status_code=400, detail="El título es obligatorio.")
    try:
        nueva_fecha = date.fromisoformat((payload.fecha or "").strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Fecha inválida.")
    if _es_dia_no_laborable(nueva_fecha, cfg):
        raise HTTPException(status_code=400, detail="No se pueden fijar entradas en días no laborables (fines de semana o festivos).")
    ev.fecha = nueva_fecha
    ev.titulo = titulo[:200]
    ev.descripcion = (payload.descripcion or "").strip() or None
    ev.hora_inicio = _validar_hora(payload.hora_inicio)
    ev.hora_fin = _validar_hora(payload.hora_fin)
    db.commit()
    db.refresh(ev)
    return _evento_to_dict(ev)


@app.delete("/calendario/eventos/{evento_id}")
def borrar_calendario_evento(
    evento_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    # Eliminar una entrada ya existente queda reservado al administrador.
    if (current_user.rol or "").strip().lower() != "admin":
        raise HTTPException(status_code=403, detail="Solo el administrador puede eliminar entradas del calendario.")
    ev = db.query(EventoCalendario).filter(EventoCalendario.id == evento_id).first()
    if not ev:
        raise HTTPException(status_code=404, detail="Entrada no encontrada.")
    db.delete(ev)
    db.commit()
    return {"ok": True}


# =============================
# AVISO DE MANTENIMIENTO / CONTRATO
# =============================
class MaintenanceConfigIn(BaseModel):
    visibility_mode: str
    titulo: str
    mensaje: str
    footer: Optional[str] = ""
    frecuencia: str
    align: Optional[str] = "left"  # left | center | right | justify
    bold: Optional[bool] = False
    underline: Optional[bool] = False
    fecha_limite: Optional[str] = None  # "AAAA-MM-DD" o null


@app.get("/maintenance-notice")
def get_maintenance_notice(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user),
):
    """Lo que ESTE usuario debe ver: `mostrar` lo decide el backend según el modo
    de visibilidad y el rol. Devuelve también el contenido a pintar."""
    cfg = mnotice.get_or_create_config(db)
    return mnotice.build_notice_payload(cfg, current_user.rol)


@app.get("/maintenance-notice/config")
def get_maintenance_notice_config(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Configuración completa para el panel de administración (solo admin)."""
    cfg = mnotice.get_or_create_config(db)
    data = mnotice.config_to_dict(cfg)
    data["updated_by"] = cfg.updated_by
    data["updated_at"] = cfg.updated_at.isoformat() if cfg.updated_at else None
    data["modos"] = list(mnotice.VISIBILITY_MODES)
    data["frecuencias"] = list(mnotice.FRECUENCIAS)
    return data


@app.put("/maintenance-notice/config")
def put_maintenance_notice_config(
    payload: MaintenanceConfigIn,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Actualiza la configuración (solo admin). Valida y sanea en el backend y
    registra la auditoría (admin, config anterior/nueva, timestamp)."""
    try:
        normalized = mnotice.validate_and_normalize(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    cfg = mnotice.get_or_create_config(db)
    cfg = mnotice.apply_config_update(
        db, cfg, normalized,
        admin_username=current_user.username,
        admin_id=getattr(current_user, "id", None),
    )
    data = mnotice.config_to_dict(cfg)
    data["updated_by"] = cfg.updated_by
    data["updated_at"] = cfg.updated_at.isoformat() if cfg.updated_at else None
    return data


# =============================
# COPIA DE SEGURIDAD / RESTAURACIÓN (solo admin)
# =============================
# Orden de dependencias (padres → hijos). Para borrar se recorre al revés.
_BACKUP_MODELS = [
    Usuario,
    Producto,
    CaducidadConfig,
    ZonaPolygon,
    Lote,
    InventarioLote,
    Pedido,
    PedidoItem,
    PedidoModificacion,
    PedidoModificacionItem,
    Movimiento,
    MovimientoLoteDetalle,
    AccountToken,
    ConexionUsuario,
    CalendarioConfig,
    EventoCalendario,
]


def _jsonable(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _coerce_col(col, value):
    """Convierte el valor del JSON al tipo de la columna al restaurar."""
    if value is None:
        return None
    tname = col.type.__class__.__name__.lower()
    try:
        if "datetime" in tname or tname == "timestamp":
            return datetime.fromisoformat(value) if isinstance(value, str) else value
        if tname == "date":
            return date.fromisoformat(value) if isinstance(value, str) else value
        if "numeric" in tname or "float" in tname or "decimal" in tname:
            return float(value)
        if "integer" in tname or "biginteger" in tname or tname == "int":
            return int(value)
        if "boolean" in tname:
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in ("1", "true", "t", "yes", "si", "sí")
    except (ValueError, TypeError):
        return value
    return value


@app.get("/admin/backup")
def admin_backup(
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Descarga TODA la base de datos como un único fichero JSON."""
    data = {
        "_meta": {
            "version": 1,
            "generated_at": datetime.utcnow().isoformat(),
            "generated_by": getattr(current_user, "username", None),
            "app": "ViverApp",
        },
        "tables": {},
    }
    for model in _BACKUP_MODELS:
        cols = [c.key for c in sa_inspect(model).mapper.column_attrs]
        rows = db.query(model).all()
        data["tables"][model.__tablename__] = [
            {c: _jsonable(getattr(r, c)) for c in cols} for r in rows
        ]

    payload = json.dumps(data, ensure_ascii=False, default=str, indent=2)
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"viverapp_backup_{ts}.json"
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/admin/restore")
async def admin_restore(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin"])),
):
    """Restaura la base de datos completa desde un fichero de copia de seguridad.
    ATENCIÓN: reemplaza TODOS los datos actuales por los del fichero."""
    raw = await file.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="El fichero no es una copia de seguridad válida (JSON).")

    tables = data.get("tables")
    if not isinstance(tables, dict):
        raise HTTPException(status_code=400, detail="El fichero no tiene el formato de copia de seguridad esperado.")

    try:
        # 1) Borrar todo (hijos → padres).
        for model in reversed(_BACKUP_MODELS):
            db.query(model).delete()
        db.flush()

        # 2) Insertar (padres → hijos).
        resumen = {}
        for model in _BACKUP_MODELS:
            filas = tables.get(model.__tablename__, []) or []
            cols_map = {c.key: c for c in sa_inspect(model).mapper.columns}
            for fila in filas:
                kwargs = {}
                for k, v in fila.items():
                    col = cols_map.get(k)
                    if col is None:
                        continue
                    kwargs[k] = _coerce_col(col, v)
                db.add(model(**kwargs))
            db.flush()
            resumen[model.__tablename__] = len(filas)

        db.commit()
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        db.rollback()
        raise HTTPException(status_code=400, detail=f"No se pudo restaurar la copia: {e}")

    # 3) Reajustar las secuencias (Postgres), best-effort y en su propia
    #    transacción para que un fallo aquí no eche atrás la restauración.
    for model in _BACKUP_MODELS:
        tbl = model.__tablename__
        try:
            db.execute(text(
                f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM {tbl}), 1))"
            ))
            db.commit()
        except Exception:
            db.rollback()

    return {"ok": True, "restaurado": resumen}


# =====================================================================
# HELPERS DE FITOSANITARIOS / STOCK (usados por el flujo de pedidos con
# tratamiento: creación con ficha, aplicar un tratamiento interno, etc.)
# =====================================================================

_FICHA_MAX_BYTES = 10 * 1024 * 1024  # 10 MB por ficha


def _es_fitosanitario(prod) -> bool:
    return _norm_txt(getattr(prod, "categoria", None)) in ("fitosanitario", "fitosanitarios")


def _stock_fisico_producto(db: Session, producto_id: int) -> float:
    """Stock físico total de un producto (suma de todos sus lotes, sin filtrar
    por fecha de disponibilidad)."""
    rows = (
        db.query(InventarioLote.cantidad_disponible)
        .filter(InventarioLote.producto_id == producto_id)
        .all()
    )
    return sum(float(r[0] or 0) for r in rows)


def _consumir_stock_producto(db: Session, producto_id: int, cantidad: float) -> list:
    """Descuenta `cantidad` del stock de un producto repartiendo entre sus lotes
    (FIFO por id). Devuelve los UUIDs de lote consumidos. Lanza 400 si no hay
    stock suficiente."""
    restante = float(cantidad or 0)
    usados = []
    if restante <= 0:
        return usados
    lotes = (
        db.query(InventarioLote)
        .filter(
            InventarioLote.producto_id == producto_id,
            InventarioLote.cantidad_disponible > 0,
        )
        .order_by(InventarioLote.id.asc())
        .all()
    )
    for inv in lotes:
        if restante <= 0:
            break
        disp = float(inv.cantidad_disponible or 0)
        usar = min(disp, restante)
        if usar <= 0:
            continue
        inv.cantidad_disponible = disp - usar
        restante -= usar
        if inv.uuid_lote:
            usados.append(inv.uuid_lote)
    if restante > 1e-9:
        raise HTTPException(
            status_code=400,
            detail="Stock insuficiente para aplicar el tratamiento (el stock cambió desde la solicitud).",
        )
    return usados


def _reponer_stock_producto(db: Session, producto_id: int, cantidad: float, uuids_hint=None) -> None:
    """Devuelve `cantidad` al stock de un producto. Si existe algún lote del
    producto (preferentemente uno de los que se consumieron), suma ahí; si no,
    crea un lote nuevo. Usado al eliminar un tratamiento ya aplicado."""
    cant = float(cantidad or 0)
    if cant <= 0:
        return
    inv = None
    # Preferimos reponer sobre uno de los lotes originalmente consumidos.
    for u in (uuids_hint or []):
        if not u:
            continue
        inv = (
            db.query(InventarioLote)
            .filter(InventarioLote.producto_id == producto_id, InventarioLote.uuid_lote == u)
            .first()
        )
        if inv:
            break
    if inv is None:
        inv = (
            db.query(InventarioLote)
            .filter(InventarioLote.producto_id == producto_id)
            .order_by(InventarioLote.id.asc())
            .first()
        )
    if inv is not None:
        inv.cantidad_disponible = float(inv.cantidad_disponible or 0) + cant
    else:
        db.add(InventarioLote(
            uuid_lote=str(uuid.uuid4()),
            producto_id=producto_id,
            zona=None,
            tamano=None,
            cantidad_disponible=cant,
        ))




# =====================================================================
# PEDIDOS CON FICHA DE TRATAMIENTO (empresa externa) + APLICAR INTERNO
# Un pedido con fitosanitario exige ficha por línea fitosanitaria y puede ser
# un "tratamiento interno" (destino Vivero, sin dirección) que el gestor aplica
# consumiendo stock, o una salida externa normal.
# =====================================================================

@app.post("/pedidos/con-fichas")
async def create_pedido_con_fichas(
    payload: str = Form(...),
    fichas: list[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "gestor_vivero"])),
):
    """Crea un pedido de salida que puede incluir fitosanitarios con ficha. Los
    ficheros `fichas` van en el mismo orden que las líneas fitosanitarias del
    `payload`. Si `tratamiento_interno` es True, el destino es el Vivero."""
    try:
        data = json.loads(payload)
    except Exception:
        raise HTTPException(status_code=400, detail="El payload no es un JSON válido.")

    items = data.get("items") or []
    if not items:
        raise HTTPException(status_code=400, detail="Debes añadir al menos una línea al pedido")

    tratamiento_interno = bool(data.get("tratamiento_interno"))
    nota = data.get("nota")
    p_distrito = data.get("distrito_destino")
    p_barrio = data.get("barrio_destino")
    p_direccion = data.get("direccion_destino")

    if not tratamiento_interno:
        if not p_distrito or not p_barrio or not p_direccion:
            raise HTTPException(status_code=400, detail="Debes indicar distrito, barrio y dirección de destino")

    _transicionar_pedidos_caducados(db)
    reservas_map = _reservas_por_producto_tamano(db)
    solicitado_local: dict = {}

    # Validación de cada línea + detección de fitosanitarios.
    prepared = []  # (item_dict, producto, es_fito, tamano, cantidad)
    for it in items:
        try:
            pid = int(it.get("producto_id"))
            cant = float(it.get("cantidad"))
        except Exception:
            raise HTTPException(status_code=400, detail="Línea de pedido inválida.")
        if cant <= 0:
            raise HTTPException(status_code=400, detail="Todas las cantidades deben ser mayores que 0")

        producto = db.query(Producto).filter(Producto.id == pid).first()
        if not producto:
            raise HTTPException(status_code=404, detail=f"Producto no encontrado: {pid}")

        es_fito = _es_fitosanitario(producto)
        tamano = (it.get("tamano") or "").strip()

        if es_fito:
            # Los fitosanitarios no usan tamaño de maceta: el stock se mide por
            # producto (todos sus lotes) y la reserva se suma entre todos los
            # tamaños de ese producto, para evitar descuadres por tamaño/NULL.
            stock_total = _stock_fisico_producto(db, pid)
            reservado = sum(v for (ppid, _t), v in reservas_map.items() if ppid == pid)
            ya_pedido = sum(v for (ppid, _t), v in solicitado_local.items() if ppid == pid)
        else:
            if not tamano:
                raise HTTPException(status_code=400, detail="Cada línea del pedido debe incluir un tamaño")
            if not _tamano_disponible_planta(producto.categoria, producto.subcategoria, tamano):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{producto.nombre_cientifico}: el tamaño {tamano} no está "
                        f"disponible para pedidos (semillero o tamaño insuficiente para su tipo)."
                    ),
                )
            stock_total = _stock_total_producto_tamano(db, pid, tamano)
            reservado = float(reservas_map.get((pid, _norm_tam(tamano)), 0.0))
            ya_pedido = float(solicitado_local.get((pid, _norm_tam(tamano)), 0.0))

        disponible = stock_total - float(reservado) - float(ya_pedido)
        if cant > disponible:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Stock insuficiente para {producto.nombre_cientifico}. "
                    f"Disponible={disponible:g}, solicitado={cant:g}"
                ),
            )
        key = (pid, _norm_tam(tamano))
        solicitado_local[key] = float(solicitado_local.get(key, 0.0)) + cant
        prepared.append((it, producto, es_fito, tamano, cant))

    # Cada línea fitosanitaria necesita su ficha (en orden).
    n_fito = sum(1 for (_, _, ef, _, _) in prepared if ef)
    if len(fichas) != n_fito:
        raise HTTPException(
            status_code=400,
            detail="Cada producto fitosanitario del pedido debe llevar su ficha de tratamiento adjunta.",
        )

    ficha_data = []
    for f in fichas:
        b = await f.read()
        if not b:
            raise HTTPException(status_code=400, detail="Una de las fichas adjuntas está vacía.")
        if len(b) > _FICHA_MAX_BYTES:
            raise HTTPException(status_code=400, detail="Cada ficha no puede superar los 10 MB.")
        ficha_data.append((f.filename or "ficha", f.content_type or "application/octet-stream", b))

    fecha_cad_pedido = datetime.utcnow().date() + timedelta(days=15)
    pedido = Pedido(
        solicitante_username=current_user.username,
        estado="RESERVA",
        tipo="salida",
        nota=nota,
        tratamiento_interno=tratamiento_interno,
        distrito_destino=None if tratamiento_interno else p_distrito,
        barrio_destino=None if tratamiento_interno else p_barrio,
        direccion_destino=None if tratamiento_interno else p_direccion,
        fecha_caducidad=fecha_cad_pedido,
    )
    db.add(pedido)
    db.flush()

    fi = 0
    for (it, producto, es_fito, tamano, cant) in prepared:
        fnombre = ftipo = fdatos = None
        if es_fito:
            fnombre, ftipo, fdatos = ficha_data[fi]
            fi += 1
        if tratamiento_interno:
            it_distrito = it_barrio = it_direccion = None
        else:
            it_distrito = it.get("distrito_destino") or p_distrito or None
            it_barrio = it.get("barrio_destino") or p_barrio or None
            it_direccion = it.get("direccion_destino") or p_direccion or None
        db.add(PedidoItem(
            pedido_id=pedido.id,
            producto_id=producto.id,
            tamano=(tamano or ""),
            cantidad=cant,
            cantidad_servida=0,
            distrito_destino=it_distrito,
            barrio_destino=it_barrio,
            direccion_destino=it_direccion,
            matriculas=(_normalize_matriculas(it.get("matriculas")) if not tratamiento_interno else None),
            ficha_nombre=fnombre,
            ficha_tipo=ftipo,
            ficha_datos=fdatos,
        ))

    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.post("/pedidos/{pedido_id}/aplicar", response_model=PedidoOut)
def aplicar_pedido(
    pedido_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["gestor_vivero", "admin"])),
):
    """Aplica un tratamiento interno (pedido destinado al Vivero): descuenta el
    stock de cada línea por FIFO, genera un movimiento de salida por línea y deja
    el pedido SERVIDO."""
    pedido = db.query(Pedido).filter(Pedido.id == pedido_id).first()
    if not pedido:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    if not bool(getattr(pedido, "tratamiento_interno", False)):
        raise HTTPException(status_code=400, detail="Este pedido no es un tratamiento interno; se sirve, no se aplica.")
    if _modificacion_pendiente(pedido):
        raise HTTPException(status_code=400, detail="El pedido tiene una modificación pendiente. Resuélvela antes de aplicarlo.")
    if (pedido.estado or "").upper() != "APROBADO":
        raise HTTPException(
            status_code=400,
            detail=f"Solo se pueden aplicar tratamientos aprobados (estado actual: {pedido.estado}).",
        )

    ahora = datetime.utcnow()
    for item in (pedido.items or []):
        if _item_estado(item) == "DENEGADO":
            continue
        pend = float(item.cantidad or 0) - float(item.cantidad_servida or 0)
        if pend <= 0:
            continue
        uuids = _consumir_stock_producto(db, item.producto_id, pend)
        db.add(Movimiento(
            pedido_id=pedido.id,
            pedido_item_id=item.id,
            producto_id=item.producto_id,
            # Tratamiento interno del vivero: tipo de movimiento propio
            # "tratamiento" (no es una salida al exterior).
            tipo_movimiento="tratamiento",
            origen_tipo="vivero",
            destino_tipo="tratamiento",
            cantidad=pend,
            uuid_lote=(",".join(uuids) if uuids else None),
            observaciones=f"Aplicación de tratamiento interno (pedido #{pedido.id})",
            fecha_movimiento=ahora,
            created_by=current_user.username,
        ))
        item.cantidad_servida = float(item.cantidad or 0)

    pedido.estado = "SERVIDO"
    pedido.served_at = ahora
    pedido.served_by = current_user.username
    db.commit()
    db.refresh(pedido)
    return _pedido_to_dict(pedido)


@app.get("/pedidos/items/{item_id}/ficha")
def descargar_ficha_pedido(
    item_id: int,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(require_roles(["admin", "manager", "tecnico", "gestor_vivero", "empresa_externa", "ute_manager"])),
):
    """Descarga la ficha de tratamiento adjunta a una línea de pedido."""
    item = db.query(PedidoItem).filter(PedidoItem.id == item_id).first()
    if not item or not item.ficha_datos:
        raise HTTPException(status_code=404, detail="Ficha no encontrada.")
    rol = (current_user.rol or "").strip().lower()
    if rol in ("empresa_externa", "ute_manager"):
        ped = getattr(item, "pedido", None)
        if not ped or (ped.solicitante_username or "") != (current_user.username or ""):
            raise HTTPException(status_code=403, detail="No tienes acceso a esta ficha.")
    nombre = item.ficha_nombre or f"ficha_{item.id}"
    return Response(
        content=item.ficha_datos,
        media_type=(item.ficha_tipo or "application/octet-stream"),
        headers={"Content-Disposition": f'inline; filename="{nombre}"'},
    )
