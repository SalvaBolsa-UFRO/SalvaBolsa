"""Catálogo inmutable y clasificación de los cambios SQL de PostgreSQL 17."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

from pglast import ast, enums, parse_sql
from pglast.parser import ParseError


DIRECTORIO = Path(__file__).resolve().parents[2] / "migrations"
# Versiones de la instalación original. Solo estos SQL pueden darse por aplicados.
INICIALES = {
    "001_fechas_plantillas.sql": "56a4c7bc26be4d546a0cde95eb5fa955bfe585528505a62f8a8a18222262fb7d",
    "002_idempotencia.sql": "86f5722f880ab4e685a5d86c512f467ca1061cb1f3368c4be4e7753eb6a1c421",
    "003_numero_pedido.sql": "d89f5a4b107be17917c8ed2f1ced80ebb2aa3798bd02300b61049e5310169f87",
}


class ErrorMigracion(Exception):
    pass


@dataclass(frozen=True)
class Migracion:
    version: int
    nombre: str
    huella: str
    sql: str
    revision: bool


def _aditiva(sentencia) -> bool:
    """Solo automatizar tablas simples y columnas opcionales sin restricciones."""
    if not isinstance(sentencia, (ast.CreateStmt, ast.AlterTableStmt)):
        return False
    tabla = sentencia.relation
    if tabla.schemaname != "salvabolsa" or tabla.relname == "migraciones":
        return False
    if isinstance(sentencia, ast.CreateStmt):
        return (tabla.relpersistence == "p" and not sentencia.inhRelations
                and not sentencia.partbound and not sentencia.ofTypename
                and not sentencia.if_not_exists and bool(sentencia.tableElts)
                and all(isinstance(c, ast.ColumnDef) and all(
                    r.contype in (enums.ConstrType.CONSTR_PRIMARY, enums.ConstrType.CONSTR_NOTNULL)
                    for r in c.constraints or ()) for c in sentencia.tableElts))
    return (not sentencia.missing_ok and all(
        cmd.subtype == enums.AlterTableType.AT_AddColumn
        and not cmd.missing_ok and not cmd.def_.constraints
        for cmd in sentencia.cmds))


def leer(directorio: Path = DIRECTORIO) -> list[Migracion]:
    archivos = sorted(p for p in directorio.iterdir() if p.suffix.lower() == ".sql")
    if [p.name for p in archivos[:len(INICIALES)]] != list(INICIALES):
        raise ErrorMigracion("Faltan o se renombraron las migraciones iniciales 001 a 003.")
    resultado = []
    for version, archivo in enumerate(archivos, 1):
        nombre = archivo.name
        if not re.fullmatch(rf"{version:03d}_[a-z][a-z0-9_]*\.sql", nombre):
            raise ErrorMigracion(f"Se esperaba {version:03d}_descripcion.sql, encontrado {nombre}.")
        texto = archivo.read_text(encoding="utf-8")
        huella = sha256(texto.encode()).hexdigest()
        if nombre in INICIALES and huella != INICIALES[nombre]:
            raise ErrorMigracion(f"Se modificó la migración inicial {nombre}.")
        # Conservar los scripts originales ejecutables con psql. El lote controla la transacción.
        sql = texto.strip()
        if sql.startswith("BEGIN;") and sql.endswith("COMMIT;"):
            sql = sql[len("BEGIN;"):-len("COMMIT;")]
        try:
            sentencias = [n.stmt for n in parse_sql(sql)]
        except ParseError as exc:
            raise ErrorMigracion(f"SQL inválido en {nombre}.") from exc
        if not sentencias or any(isinstance(s, ast.TransactionStmt) for s in sentencias):
            raise ErrorMigracion(f"{nombre} está vacío o controla la transacción.")
        revision = nombre not in INICIALES and not all(map(_aditiva, sentencias))
        resultado.append(Migracion(version, nombre, huella, sql, revision))
    return resultado
