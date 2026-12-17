"""Ejecutar desde la raíz del proyecto con python -m app.migraciones."""
import argparse
import sys

import psycopg

from . import migrar
from .catalogo import ErrorMigracion, leer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("accion", choices=("plan", "aplicar"))
    parser.add_argument("--esperado", help="Exigir el mismo plan que se respaldó")
    parser.add_argument("--aprobar", help="Plan exacto autorizado para un cambio con revisión")
    args = parser.parse_args()
    try:
        catalogo = leer()
        with psycopg.connect(connect_timeout=10, autocommit=True) as conn:
            print(migrar(conn, catalogo, aplicar=args.accion == "aplicar",
                         aprobar=args.aprobar, esperado=args.esperado))
    except psycopg.Error as exc:
        # Evitar datos de filas, consultas y credenciales en el registro de Actions.
        sys.exit(f"PostgreSQL rechazó la operación ({type(exc).__name__}, SQLSTATE {exc.sqlstate}).")
    except (ErrorMigracion, OSError, UnicodeError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
