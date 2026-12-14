"""Lógica del aviso de mantenimiento/contrato.

Se mantiene aislado de `main.py` (no abre conexiones a BD al importar) para poder
testear la lógica pura y los servicios con SQLite. La autorización por rol se
aplica en el backend (los endpoints de `main.py` usan `require_roles`), y aquí
viven las reglas de visibilidad, validación, saneado anti-XSS y persistencia.
"""

import json
import re
from datetime import date, datetime

from models import MaintenanceNoticeConfig, MaintenanceNoticeAudit

# --- Constantes de configuración ---
VISIBILITY_MODES = ("DISABLED", "ADMIN_ONLY", "ALL_USERS")
FRECUENCIAS = ("EVERY_LOGIN", "ONCE_PER_DAY", "EVERY_ENTRY")
ALIGNS = ("left", "center", "right", "justify")

DEFAULT_VISIBILITY = "ADMIN_ONLY"
DEFAULT_FRECUENCIA = "EVERY_LOGIN"
DEFAULT_ALIGN = "left"
DEFAULT_FECHA_LIMITE = date(2027, 1, 10)

DEFAULT_TITULO = "Aviso importante de servicio"
# El mensaje por defecto son los párrafos del aviso; la fecha límite se muestra
# aparte (resaltada) a partir de `fecha_limite`, por eso no se incluye aquí.
DEFAULT_MENSAJE = (
    "El período de soporte y mantenimiento de esta aplicación ha finalizado.\n"
    "Actualmente, el servicio continúa disponible de manera excepcional durante "
    "el período de renovación contractual.\n"
    "En caso de no formalizarse la renovación antes de dicha fecha (quedan "
    "{dias} días), el acceso a la aplicación quedará deshabilitado.\n"
    "Para más información, contacte con el responsable del servicio de su "
    "organización."
)
DEFAULT_FOOTER = "DevCon8 · Soporte y mantenimiento de aplicaciones."

_MESES_ES = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]

_TAG_RE = re.compile(r"<[^>]*>")
_ANGLE_RE = re.compile(r"[<>]")


# --- Helpers puros ---

def _to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "t", "yes", "si", "sí", "on")


def is_admin_role(rol) -> bool:
    return (rol or "").strip().lower() == "admin"


def should_show(mode, rol) -> bool:
    """¿Debe ver el aviso un usuario con este rol según el modo de visibilidad?"""
    m = (mode or "").strip().upper()
    if m == "ALL_USERS":
        return True
    if m == "ADMIN_ONLY":
        return is_admin_role(rol)
    return False  # DISABLED o desconocido


def can_edit_config(rol) -> bool:
    """Solo el administrador de la plataforma puede cambiar la configuración."""
    return is_admin_role(rol)


def format_deadline_es(d) -> str:
    """Fecha en español: date(2027,1,10) -> '10 de enero de 2027'."""
    if d is None:
        return ""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return f"{d.day} de {_MESES_ES[d.month - 1]} de {d.year}"


def sanitize_text(value, max_len: int) -> str:
    """Quita etiquetas HTML y neutraliza `<`/`>` para evitar XSS; recorta a
    `max_len`. Conserva saltos de línea (texto plano)."""
    s = "" if value is None else str(value)
    s = _TAG_RE.sub("", s)          # elimina <...>
    s = _ANGLE_RE.sub("", s)         # elimina < o > sueltos
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = s.strip()
    if max_len and len(s) > max_len:
        s = s[:max_len].rstrip()
    return s


def validate_and_normalize(data: dict) -> dict:
    """Valida y normaliza el payload de configuración. Lanza ValueError con un
    mensaje en español si algo no es válido. Saneado anti-XSS incluido."""
    if not isinstance(data, dict):
        raise ValueError("Datos de configuración inválidos.")

    mode = str(data.get("visibility_mode", "") or "").strip().upper()
    if mode not in VISIBILITY_MODES:
        raise ValueError(
            "El modo de visibilidad debe ser DISABLED, ADMIN_ONLY o ALL_USERS."
        )

    frecuencia = str(data.get("frecuencia", "") or "").strip().upper()
    if frecuencia not in FRECUENCIAS:
        raise ValueError(
            "La frecuencia debe ser EVERY_LOGIN, ONCE_PER_DAY o EVERY_ENTRY."
        )

    titulo = sanitize_text(data.get("titulo", ""), 200)
    if not titulo:
        raise ValueError("El título es obligatorio.")

    mensaje = sanitize_text(data.get("mensaje", ""), 4000)
    if not mensaje:
        raise ValueError("El mensaje es obligatorio.")

    footer = sanitize_text(data.get("footer", ""), 300)

    align = str(data.get("align", "") or "").strip().lower()
    if align not in ALIGNS:
        align = DEFAULT_ALIGN

    bold = _to_bool(data.get("bold"))
    underline = _to_bool(data.get("underline"))

    fecha_raw = data.get("fecha_limite", None)
    fecha_limite = None
    if fecha_raw not in (None, ""):
        try:
            if isinstance(fecha_raw, date):
                fecha_limite = fecha_raw
            else:
                fecha_limite = date.fromisoformat(str(fecha_raw).strip())
        except (ValueError, TypeError):
            raise ValueError("La fecha límite no es una fecha válida (AAAA-MM-DD).")

    return {
        "visibility_mode": mode,
        "frecuencia": frecuencia,
        "titulo": titulo,
        "mensaje": mensaje,
        "footer": footer,
        "align": align,
        "bold": bold,
        "underline": underline,
        "fecha_limite": fecha_limite,
    }


def config_to_dict(cfg) -> dict:
    """Serializa la configuración para la API y para la auditoría."""
    fecha = getattr(cfg, "fecha_limite", None)
    fecha_iso = fecha.isoformat() if fecha else None
    return {
        "visibility_mode": cfg.visibility_mode,
        "titulo": cfg.titulo,
        "mensaje": cfg.mensaje,
        "fecha_limite": fecha_iso,
        "fecha_limite_texto": format_deadline_es(fecha) if fecha else "",
        "footer": cfg.footer,
        "frecuencia": cfg.frecuencia,
        "align": getattr(cfg, "align", None) or DEFAULT_ALIGN,
        "bold": bool(getattr(cfg, "bold", False)),
        "underline": bool(getattr(cfg, "underline", False)),
    }


# --- Servicios (operan sobre una sesión `db`) ---

def get_or_create_config(db) -> "MaintenanceNoticeConfig":
    cfg = (
        db.query(MaintenanceNoticeConfig)
        .order_by(MaintenanceNoticeConfig.id.asc())
        .first()
    )
    if cfg is None:
        cfg = MaintenanceNoticeConfig(
            visibility_mode=DEFAULT_VISIBILITY,
            titulo=DEFAULT_TITULO,
            mensaje=DEFAULT_MENSAJE,
            fecha_limite=DEFAULT_FECHA_LIMITE,
            footer=DEFAULT_FOOTER,
            frecuencia=DEFAULT_FRECUENCIA,
            align=DEFAULT_ALIGN,
            bold=False,
            underline=False,
        )
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def apply_config_update(db, cfg, normalized: dict, admin_username, admin_id=None):
    """Aplica la actualización y registra la auditoría (config anterior/nueva,
    admin, timestamp)."""
    anterior = config_to_dict(cfg)

    cfg.visibility_mode = normalized["visibility_mode"]
    cfg.frecuencia = normalized["frecuencia"]
    cfg.titulo = normalized["titulo"]
    cfg.mensaje = normalized["mensaje"]
    cfg.footer = normalized["footer"]
    cfg.align = normalized["align"]
    cfg.bold = normalized["bold"]
    cfg.underline = normalized["underline"]
    cfg.fecha_limite = normalized["fecha_limite"]
    cfg.updated_by = admin_username

    nueva = config_to_dict(cfg)

    db.add(MaintenanceNoticeAudit(
        admin_id=admin_id,
        admin_username=admin_username,
        config_anterior=json.dumps(anterior, ensure_ascii=False),
        config_nueva=json.dumps(nueva, ensure_ascii=False),
        created_at=datetime.utcnow(),
    ))

    db.commit()
    db.refresh(cfg)
    return cfg


def build_notice_payload(cfg, rol) -> dict:
    """Respuesta de `/maintenance-notice` para ESTE usuario: incluye si debe
    mostrarse (según el modo y su rol) más el contenido a pintar."""
    data = config_to_dict(cfg)
    data["mostrar"] = should_show(cfg.visibility_mode, rol)
    data["es_admin"] = is_admin_role(rol)
    return data
