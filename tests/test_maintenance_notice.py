"""Tests del aviso de mantenimiento/contrato.

No requieren una base de datos real: montan una sesión SQLite en memoria con solo
las tablas del aviso. Cubren las tres modalidades de visibilidad, permisos de
admin vs usuario normal, persistencia, auditoría, validación, saneado anti-XSS y
formato de la fecha límite.
"""

import json
import os
import sys
from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Permite importar los módulos del proyecto (raíz) al correr pytest.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import maintenance_notice as mn  # noqa: E402
from models import MaintenanceNoticeConfig, MaintenanceNoticeAudit  # noqa: E402


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    # Solo las tablas del aviso (evita depender del resto del esquema).
    MaintenanceNoticeConfig.__table__.create(engine)
    MaintenanceNoticeAudit.__table__.create(engine)
    Session = sessionmaker(bind=engine)
    s = Session()
    try:
        yield s
    finally:
        s.close()


# --- Visibilidad por modo y rol ---

@pytest.mark.parametrize("rol", ["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "observador"])
def test_disabled_no_lo_ve_nadie(rol):
    assert mn.should_show("DISABLED", rol) is False


def test_admin_only_solo_admin():
    assert mn.should_show("ADMIN_ONLY", "admin") is True
    for rol in ("manager", "tecnico", "empresa_externa", "ute_manager", "observador", "proveedor"):
        assert mn.should_show("ADMIN_ONLY", rol) is False


@pytest.mark.parametrize("rol", ["admin", "manager", "tecnico", "empresa_externa", "ute_manager", "observador", "proveedor"])
def test_all_users_lo_ven_todos(rol):
    assert mn.should_show("ALL_USERS", rol) is True


def test_modo_desconocido_no_muestra():
    assert mn.should_show("CUALQUIERA", "admin") is False
    assert mn.should_show(None, "admin") is False


def test_rol_admin_case_insensitive():
    assert mn.should_show("ADMIN_ONLY", "  Admin ") is True


# --- Permisos de configuración ---

def test_solo_admin_puede_editar():
    assert mn.can_edit_config("admin") is True
    for rol in ("manager", "tecnico", "empresa_externa", "ute_manager", "observador", "proveedor", "", None):
        assert mn.can_edit_config(rol) is False


# --- Formato de la fecha límite ---

def test_formato_fecha_es():
    assert mn.format_deadline_es(date(2027, 1, 10)) == "10 de enero de 2027"
    assert mn.format_deadline_es("2027-12-31") == "31 de diciembre de 2027"
    assert mn.format_deadline_es(None) == ""


# --- Saneado anti-XSS ---

def test_sanitize_elimina_html_y_scripts():
    assert mn.sanitize_text("<script>alert('x')</script>Hola", 200) == "alert('x')Hola"
    assert mn.sanitize_text("<b>Texto</b>", 200) == "Texto"
    # Un "<" suelto (sin cierre) no es etiqueta, pero igual se elimina el ángulo.
    assert mn.sanitize_text("a < b", 200) == "a  b"
    safe = mn.sanitize_text("<img src=x onerror=alert(1)>texto", 200)
    assert "<" not in safe and ">" not in safe
    assert safe == "texto"


def test_sanitize_respeta_saltos_y_recorta():
    assert mn.sanitize_text("l1\r\nl2", 200) == "l1\nl2"
    assert mn.sanitize_text("abcdef", 3) == "abc"


# --- Validación ---

def test_validacion_ok():
    out = mn.validate_and_normalize({
        "visibility_mode": "all_users",
        "frecuencia": "once_per_day",
        "titulo": "  Aviso  ",
        "mensaje": "Cuerpo",
        "footer": "Pie",
        "fecha_limite": "2027-01-10",
    })
    assert out["visibility_mode"] == "ALL_USERS"
    assert out["frecuencia"] == "ONCE_PER_DAY"
    assert out["titulo"] == "Aviso"
    assert out["fecha_limite"] == date(2027, 1, 10)


def test_validacion_modo_invalido():
    with pytest.raises(ValueError):
        mn.validate_and_normalize({"visibility_mode": "NOPE", "frecuencia": "EVERY_LOGIN", "titulo": "t", "mensaje": "m"})


def test_validacion_frecuencia_invalida():
    with pytest.raises(ValueError):
        mn.validate_and_normalize({"visibility_mode": "DISABLED", "frecuencia": "NOPE", "titulo": "t", "mensaje": "m"})


def test_validacion_titulo_y_mensaje_obligatorios():
    with pytest.raises(ValueError):
        mn.validate_and_normalize({"visibility_mode": "DISABLED", "frecuencia": "EVERY_LOGIN", "titulo": "", "mensaje": "m"})
    with pytest.raises(ValueError):
        mn.validate_and_normalize({"visibility_mode": "DISABLED", "frecuencia": "EVERY_LOGIN", "titulo": "t", "mensaje": "  "})


def test_validacion_fecha_invalida():
    with pytest.raises(ValueError):
        mn.validate_and_normalize({"visibility_mode": "DISABLED", "frecuencia": "EVERY_LOGIN", "titulo": "t", "mensaje": "m", "fecha_limite": "no-fecha"})


def test_validacion_align_y_estilos():
    out = mn.validate_and_normalize({
        "visibility_mode": "DISABLED", "frecuencia": "EVERY_LOGIN",
        "titulo": "t", "mensaje": "m",
        "align": "JUSTIFY", "bold": "true", "underline": 1,
    })
    assert out["align"] == "justify"
    assert out["bold"] is True
    assert out["underline"] is True
    # Alineación inválida -> por defecto 'left'; estilos ausentes -> False.
    out2 = mn.validate_and_normalize({
        "visibility_mode": "DISABLED", "frecuencia": "EVERY_LOGIN",
        "titulo": "t", "mensaje": "m", "align": "diagonal",
    })
    assert out2["align"] == "left"
    assert out2["bold"] is False and out2["underline"] is False


def test_validacion_fecha_vacia_es_nula():
    out = mn.validate_and_normalize({"visibility_mode": "DISABLED", "frecuencia": "EVERY_LOGIN", "titulo": "t", "mensaje": "m", "fecha_limite": ""})
    assert out["fecha_limite"] is None


# --- Persistencia y valores por defecto ---

def test_get_or_create_defaults(db):
    cfg = mn.get_or_create_config(db)
    assert cfg.visibility_mode == "ADMIN_ONLY"
    assert cfg.frecuencia == "EVERY_LOGIN"
    assert cfg.fecha_limite == date(2027, 1, 10)
    assert cfg.titulo == mn.DEFAULT_TITULO
    # No duplica: una segunda llamada devuelve la misma fila.
    cfg2 = mn.get_or_create_config(db)
    assert cfg2.id == cfg.id
    assert db.query(MaintenanceNoticeConfig).count() == 1


def test_update_persiste_y_audita(db):
    cfg = mn.get_or_create_config(db)
    normalized = mn.validate_and_normalize({
        "visibility_mode": "ALL_USERS",
        "frecuencia": "ONCE_PER_DAY",
        "titulo": "Nuevo título",
        "mensaje": "Nuevo mensaje",
        "footer": "Nuevo pie",
        "fecha_limite": "2027-02-01",
    })
    mn.apply_config_update(db, cfg, normalized, admin_username="ivan", admin_id=7)

    # Persistencia
    fresh = mn.get_or_create_config(db)
    assert fresh.visibility_mode == "ALL_USERS"
    assert fresh.frecuencia == "ONCE_PER_DAY"
    assert fresh.titulo == "Nuevo título"
    assert fresh.fecha_limite == date(2027, 2, 1)
    assert fresh.updated_by == "ivan"

    # Auditoría: admin, config anterior/nueva y timestamp
    audits = db.query(MaintenanceNoticeAudit).all()
    assert len(audits) == 1
    a = audits[0]
    assert a.admin_username == "ivan"
    assert a.admin_id == 7
    assert a.created_at is not None
    anterior = json.loads(a.config_anterior)
    nueva = json.loads(a.config_nueva)
    assert anterior["visibility_mode"] == "ADMIN_ONLY"   # estado previo
    assert nueva["visibility_mode"] == "ALL_USERS"        # estado nuevo


# --- Payload para el usuario ---

def test_build_notice_payload(db):
    cfg = mn.get_or_create_config(db)  # ADMIN_ONLY por defecto
    admin_payload = mn.build_notice_payload(cfg, "admin")
    assert admin_payload["mostrar"] is True
    assert admin_payload["es_admin"] is True
    assert admin_payload["fecha_limite_texto"] == "10 de enero de 2027"

    user_payload = mn.build_notice_payload(cfg, "tecnico")
    assert user_payload["mostrar"] is False
    assert user_payload["es_admin"] is False
