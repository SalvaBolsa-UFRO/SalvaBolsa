"""Planificar y aplicar las migraciones pendientes en una sola transacción."""
from hashlib import sha256
import sys

from .catalogo import ErrorMigracion, INICIALES, Migracion
from .legado import reconocer


BLOQUEO = 73900845163012


def _historial(conn):
    return conn.execute("""
        SELECT version, archivo, sha256 FROM salvabolsa.migraciones ORDER BY version
    """).fetchall()


def migrar(conn, catalogo: list[Migracion], *, aplicar=False, aprobar=None, esperado=None) -> str:
    with conn.transaction():
        conn.execute("SET LOCAL lock_timeout = '5s'")
        conn.execute("SET LOCAL statement_timeout = '120s'")
        conn.execute("SET LOCAL search_path = pg_catalog")
        conn.execute("SET LOCAL intervalstyle = 'postgres'")
        if not conn.execute("SELECT pg_try_advisory_xact_lock(%s)", (BLOQUEO,)).fetchone()[0]:
            raise ErrorMigracion("Hay otra migración en curso.")
        existe = conn.execute("SELECT to_regclass('salvabolsa.migraciones') IS NOT NULL").fetchone()[0]
        registros = [(m.version, m.nombre, m.huella) for m in catalogo]
        historial = _historial(conn) if existe else []
        if existe:
            if not historial or historial != registros[:len(historial)]:
                raise ErrorMigracion("El historial no coincide. Verifica versiones, nombres y SHA-256.")
            inicio = len(historial)
        else:
            inicio = len(INICIALES) if reconocer(conn, catalogo[0]) else 0
            if inicio:
                print("Se verificaron las versiones 001 a 003 instaladas sin historial.", file=sys.stderr)

        pendientes = catalogo[inicio:]
        if existe and not pendientes:
            if esperado:
                raise ErrorMigracion("El plan cambió antes de la ejecución.")
            return "actual"
        revision = any(m.revision for m in pendientes)
        for m in pendientes:
            modo = "aprobar" if m.revision else "automática"
            print(f"Pendiente {m.nombre} ({modo})", file=sys.stderr)
        estado = "revision" if revision else "automatico"
        contenido = f"{existe}:{inicio}:" + "".join(f"{m.nombre}:{m.huella};" for m in catalogo)
        plan = f"{estado}:{sha256(contenido.encode()).hexdigest()}"
        if not aplicar:
            return plan
        if esperado and plan != esperado:
            raise ErrorMigracion("El plan cambió antes de la ejecución.")
        if revision and aprobar != plan:
            raise ErrorMigracion("El lote requiere aprobación explícita del plan revisado.")

        if not existe:
            conn.execute("""
                CREATE TABLE salvabolsa.migraciones (
                    version integer PRIMARY KEY,
                    archivo text UNIQUE NOT NULL,
                    sha256 text NOT NULL,
                    registrada_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                    adoptada boolean NOT NULL
                )
            """)
        for m in catalogo[len(historial):]:
            adoptada = m.version <= inicio
            if not adoptada:
                print(f"Aplicando {m.nombre}", file=sys.stderr)
                conn.execute(m.sql)
            conn.execute("""
                INSERT INTO salvabolsa.migraciones(version, archivo, sha256, adoptada)
                VALUES (%s, %s, %s, %s)
            """, (m.version, m.nombre, m.huella, adoptada))
        if _historial(conn) != registros:
            raise ErrorMigracion("El historial final es inconsistente.")
    return "actual"
