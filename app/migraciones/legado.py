"""Reconocer solo la instalación original completa, sin reejecutar sus scripts."""
from .catalogo import ErrorMigracion


def _columnas(conn, tabla):
    return conn.execute("""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               pg_get_expr(d.adbin, d.adrelid)
        FROM pg_attribute a
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attrelid = to_regclass(%s) AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum
    """, (f"salvabolsa.{tabla}",)).fetchall()


def reconocer(conn, primera) -> bool:
    """La base sin historial puede estar vacía de migraciones o tener exactamente 001–003."""
    if not conn.execute("SELECT to_regclass('salvabolsa.plantillas_bolsa') IS NOT NULL "
                        "AND to_regclass('salvabolsa.pedidos') IS NOT NULL").fetchone()[0]:
        raise ErrorMigracion("Falta el esquema base de SalvaBolsa. Revisa la base de destino.")
    fechas = [c for c in _columnas(conn, "plantillas_bolsa") if c[0] in ("creada_at", "actualizada_at")]
    funcion, tabla, secuencia = conn.execute("""
        SELECT to_regprocedure('salvabolsa.fijar_fechas_plantilla()') IS NOT NULL,
               to_regclass('salvabolsa.idempotencia') IS NOT NULL,
               to_regclass('salvabolsa.pedidos_numero_seq') IS NOT NULL
    """).fetchone()
    if not any((fechas, funcion, tabla, secuencia)):
        return False

    trigger = conn.execute("""
        SELECT p.prosrc FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
        WHERE t.tgrelid = 'salvabolsa.plantillas_bolsa'::regclass
          AND t.tgname = 'fechas_plantilla' AND t.tgtype = 19 AND t.tgenabled = 'O'
          AND t.tgfoid = to_regprocedure('salvabolsa.fijar_fechas_plantilla()')
    """).fetchone()
    cuerpo = primera.sql.split("LANGUAGE plpgsql AS $$")[1].split("$$;")[0]
    if (fechas != [(n, "timestamp with time zone", True, "statement_timestamp()")
                   for n in ("creada_at", "actualizada_at")]
            or not trigger or trigger[0].replace("\r\n", "\n") != cuerpo):
        raise ErrorMigracion("Instalación parcial o incompatible con 001. Revisa las fechas y el trigger.")

    columnas = _columnas(conn, "idempotencia")
    restricciones = dict(conn.execute("""
        SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = to_regclass('salvabolsa.idempotencia') AND convalidated
    """).fetchall())
    indice = conn.execute("""
        SELECT 1 FROM pg_index WHERE indrelid = to_regclass('salvabolsa.idempotencia')
          AND indexrelid = to_regclass('salvabolsa.ix_idempotencia_expira_at')
          AND indisvalid AND indpred IS NULL AND pg_get_indexdef(indexrelid, 1, true) = 'expira_at'
    """).fetchone()
    if (columnas != [
            ("usuario_id", "uuid", True, None), ("operacion", "character varying(60)", True, None),
            ("clave", "uuid", True, None), ("cuerpo_hash", "bytea", True, None),
            ("estado_http", "smallint", False, None), ("respuesta", "jsonb", False, None),
            ("creada_at", "timestamp with time zone", True, "now()"),
            ("expira_at", "timestamp with time zone", True, "(now() + '24:00:00'::interval)")]
            or not indice or restricciones.get("idempotencia_pkey") != "PRIMARY KEY (usuario_id, operacion, clave)"
            or restricciones.get("fk_idempotencia_usuario") != "FOREIGN KEY (usuario_id) REFERENCES salvabolsa.usuarios(id)"
            or restricciones.get("ck_idempotencia_expira") != "CHECK ((expira_at > creada_at))"):
        raise ErrorMigracion("Instalación parcial o incompatible con 002. Revisa idempotencia.")

    if not conn.execute("""
        SELECT 1 FROM pg_sequence WHERE seqrelid = to_regclass('salvabolsa.pedidos_numero_seq')
          AND seqtypid = 'bigint'::regtype AND seqincrement = 1 AND NOT seqcycle
    """).fetchone():
        raise ErrorMigracion("Instalación parcial o incompatible con 003. Revisa la secuencia de pedidos.")
    return True
