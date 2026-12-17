"""Las pruebas de integración crean bases efímeras en el PostgreSQL de CI."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from app.migraciones import BLOQUEO, migrar
from app.migraciones.catalogo import DIRECTORIO, INICIALES, ErrorMigracion, leer


BASE = Path(__file__).resolve().parents[1] / "db" / "SalvaBolsa_PostgreSQL.sql"
AGREGAR = "ALTER TABLE salvabolsa.usuarios ADD COLUMN alias text;"


@pytest.fixture
def carpeta(tmp_path):
    for nombre in INICIALES:
        shutil.copyfile(DIRECTORIO / nombre, tmp_path / nombre)
    return tmp_path


def agregar(carpeta, sentencia=AGREGAR, nombre="004_alias.sql"):
    (carpeta / nombre).write_text(sentencia, encoding="utf-8")
    return leer(carpeta)


def test_base_inmutable_y_catalogo_valido():
    # Las bases existentes no vuelven a ejecutar el esquema inicial.
    assert sha256(BASE.read_text(encoding="utf-8").encode()).hexdigest() == (
        "39be41009cfb77f424a3074992763061f97d5754f4fc9c2c58c28244a094d28e")
    assert len(leer()) >= 3


@pytest.mark.parametrize("nombre", ["005_salto.sql", "003_repetida.sql", "004.sql", "otra.SQL"])
def test_rechaza_numeracion_invalida(carpeta, nombre):
    with pytest.raises(ErrorMigracion):
        agregar(carpeta, nombre=nombre)


def test_rechaza_ediciones_del_legado(carpeta):
    with pytest.raises(ErrorMigracion, match="modificó"):
        agregar(carpeta, nombre="002_idempotencia.sql")


@pytest.mark.parametrize("sentencia", [
    "-- vacío", "ADD COLUMNA", "COMMIT;", AGREGAR + " END;", "BEGIN; ROLLBACK; COMMIT;",
])
def test_rechaza_control_de_transaccion_y_sql_invalido(carpeta, sentencia):
    with pytest.raises(ErrorMigracion):
        agregar(carpeta, sentencia)


@pytest.mark.parametrize(("sentencia", "revision"), [
    (AGREGAR, False),
    ("BEGIN;\n" + AGREGAR + "\nCOMMIT;", False),
    ("CREATE TABLE salvabolsa.nueva(id uuid PRIMARY KEY, dato text NOT NULL);", False),
    ("ALTER TABLE salvabolsa.usuarios ADD COLUMN dato text NOT NULL;", True),
    ("ALTER TABLE salvabolsa.usuarios ADD COLUMN dato text DEFAULT 'texto';", True),
    ("ALTER TABLE salvabolsa.usuarios ADD COLUMN dato text, DROP COLUMN nombre;", True),
    (AGREGAR + " /* otro cambio */ DELETE FROM salvabolsa.usuarios;", True),
    ("DROP TABLE salvabolsa.usuarios;", True),
    ("TRUNCATE salvabolsa.usuarios;", True),
    ("DO $$ BEGIN DELETE FROM salvabolsa.usuarios; END $$;", True),
    ("CREATE TABLE public.ejemplo(id int);", True),
    ("CREATE INDEX ejemplo ON salvabolsa.usuarios(nombre);", True),
])
def test_revision_conservadora(carpeta, sentencia, revision):
    assert agregar(carpeta, sentencia)[-1].revision is revision


@pytest.fixture
def db():
    if os.getenv("SALVA_TEST_MIGRACIONES") != "1":
        pytest.skip("Requiere PostgreSQL desechable con permiso CREATEDB")
    nombre = "sb_migrar_" + uuid4().hex
    identificador = sql.Identifier(nombre)
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identificador))
        try:
            with psycopg.connect(dbname=nombre, autocommit=True) as conn:
                conn.execute(BASE.read_text(encoding="utf-8"))
                yield conn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(identificador))


def test_aplicar_una_vez_y_conservar_datos(db, carpeta):
    inicial = leer(carpeta)
    plan = migrar(db, inicial)
    assert plan.startswith("automatico:")
    assert db.execute("SELECT to_regclass('salvabolsa.migraciones')").fetchone() == (None,)
    migrar(db, inicial, aplicar=True, esperado=plan)
    db.execute("INSERT INTO salvabolsa.categorias (nombre) VALUES ('Prueba')")
    nuevo = agregar(carpeta)
    migrar(db, nuevo, aplicar=True)
    assert migrar(db, nuevo, aplicar=True) == "actual"
    assert db.execute("SELECT alias FROM salvabolsa.usuarios LIMIT 0").rowcount == 0
    assert db.execute("SELECT count(*) FROM salvabolsa.migraciones WHERE NOT adoptada").fetchone() == (4,)
    assert db.execute("SELECT count(*) FROM salvabolsa.categorias WHERE nombre = 'Prueba'").fetchone() == (1,)


def test_adopcion_no_repite_la_secuencia(db, carpeta):
    for nombre in INICIALES:
        db.execute((carpeta / nombre).read_bytes().decode("utf-8"))
    db.execute("SELECT setval('salvabolsa.pedidos_numero_seq', 43)")
    nuevo = agregar(carpeta)
    migrar(db, nuevo, aplicar=True)
    assert db.execute("SELECT nextval('salvabolsa.pedidos_numero_seq')").fetchone() == (44,)
    assert db.execute("SELECT version, adoptada FROM salvabolsa.migraciones ORDER BY version").fetchall() == [
        (1, True), (2, True), (3, True), (4, False)]


@pytest.mark.parametrize("alteracion", [
    "DROP TRIGGER fechas_plantilla ON salvabolsa.plantillas_bolsa",
    "DROP INDEX salvabolsa.ix_idempotencia_expira_at",
    "DROP SEQUENCE salvabolsa.pedidos_numero_seq",
])
def test_no_adopta_esquema_parcial(db, carpeta, alteracion):
    for nombre in INICIALES:
        db.execute((carpeta / nombre).read_text(encoding="utf-8"))
    db.execute(alteracion)
    with pytest.raises(ErrorMigracion, match="parcial"):
        migrar(db, leer(carpeta), aplicar=True)
    assert db.execute("SELECT to_regclass('salvabolsa.migraciones')").fetchone() == (None,)


def test_rechaza_historial_editado_o_truncado(db, carpeta):
    inicial = leer(carpeta)
    migrar(db, agregar(carpeta), aplicar=True)
    for catalogo in (inicial, agregar(carpeta, AGREGAR + " -- modificado")):
        with pytest.raises(ErrorMigracion, match="historial"):
            migrar(db, catalogo, aplicar=True)


def test_bloqueo_concurrente(db, carpeta):
    with psycopg.connect(dbname=db.info.dbname) as otra:
        otra.execute("SELECT pg_advisory_xact_lock(%s)", (BLOQUEO,))
        with pytest.raises(ErrorMigracion, match="otra migración"):
            migrar(db, leer(carpeta), aplicar=True)
    migrar(db, leer(carpeta), aplicar=True)


def test_aprobar_solo_el_plan_revisado(db, carpeta):
    migrar(db, agregar(carpeta), aplicar=True)
    lote = agregar(carpeta, "ALTER TABLE salvabolsa.usuarios DROP COLUMN alias;", "005_quitar.sql")
    plan = migrar(db, lote)
    assert plan.startswith("revision:")
    with pytest.raises(ErrorMigracion, match="aprobación"):
        migrar(db, lote, aplicar=True)
    with pytest.raises(ErrorMigracion, match="cambió"):
        migrar(db, lote, aplicar=True, esperado="distinto", aprobar=plan)
    modificado = agregar(carpeta, "DELETE FROM salvabolsa.usuarios;", "005_quitar.sql")
    with pytest.raises(ErrorMigracion, match="aprobación"):
        migrar(db, modificado, aplicar=True, aprobar=plan)
    migrar(db, lote, aplicar=True, aprobar=plan)
    assert migrar(db, lote) == "actual"


def test_revierte_el_lote_completo_si_falla_la_segunda(db, carpeta):
    migrar(db, leer(carpeta), aplicar=True)
    agregar(carpeta)
    lote = agregar(carpeta, AGREGAR, "005_duplicada.sql")
    with pytest.raises(psycopg.errors.DuplicateColumn):
        migrar(db, lote, aplicar=True)
    assert db.execute("SELECT max(version) FROM salvabolsa.migraciones").fetchone() == (3,)
    assert db.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema = 'salvabolsa' "
                      "AND table_name = 'usuarios' AND column_name = 'alias'").fetchone() == (0,)
