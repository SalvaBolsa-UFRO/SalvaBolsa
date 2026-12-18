"""Probar el orden y los fallos del receptor Bash en Linux sin acceso a Docker."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest
import yaml

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="El receptor de la VPS usa Bash y flock")
SHA = "a" * 40
REVISION = "revision:" + "b" * 64
AUTOMATICO = "automatico:" + "c" * 64


@pytest.fixture
def recibir(tmp_path):
    ruta = Path(__file__).resolve().parents[1] / "deploy" / "recibir.sh"
    shutil.copyfile(ruta, tmp_path / "recibir.sh")
    (tmp_path / "compose.yaml").touch()
    doble = tmp_path / "docker"
    doble.write_text("""#!/bin/bash
set -eu
echo "$*" >> pasos
case "$*" in
  "image inspect --format "*revision*) echo "$REVISION" ;;
  "image inspect "*) echo "imagen" ;;
  *"app.migraciones plan") echo "$PLAN" ;;
  *"app.migraciones aplicar"*) test "$FALLAR" != aplicar ;;
  *"pg_dump "*) echo "copia"; test "$FALLAR" != dump ;;
  *"pg_restore "*) grep -q copia; test "$FALLAR" != restore ;;
esac
""", encoding="utf-8")
    doble.chmod(0o700)

    def ejecutar(plan=AUTOMATICO, fallo="", componente="backend", comando="migrar-v1 " + SHA):
        (tmp_path / "pasos").write_text("", encoding="utf-8")
        resultado = subprocess.run(
            ["bash", "./recibir.sh", componente], cwd=tmp_path,
            env={**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
                 "SSH_ORIGINAL_COMMAND": comando, "PLAN": plan, "FALLAR": fallo, "REVISION": SHA},
            capture_output=True, text=True, timeout=10,
        )
        return resultado.returncode, (tmp_path / "pasos").read_text(encoding="utf-8")
    return ejecutar


def test_respaldo_antes_de_aplicar_y_retencion(recibir, tmp_path):
    for _ in range(6):
        codigo, pasos = recibir()
        assert codigo == 0
        assert pasos.index("pg_dump") < pasos.index("pg_restore") < pasos.index("migraciones aplicar")
        assert pasos.index("migraciones aplicar") < pasos.index("image tag") < pasos.index("up -d")
        assert "--aprobar" not in pasos
    archivos = list((tmp_path / "respaldos").glob("*.dump"))
    assert len(archivos) == 5
    assert all(not p.stat().st_mode & 0o077 for p in archivos)


@pytest.mark.parametrize("fallo", ["dump", "restore", "aplicar"])
def test_fallo_no_reemplaza_servicios(recibir, tmp_path, fallo):
    codigo, pasos = recibir(fallo=fallo)
    assert codigo != 0
    assert "image tag" not in pasos and "up -d" not in pasos
    assert not list((tmp_path / "respaldos").glob(".parcial.*"))
    if fallo != "aplicar":
        assert "migraciones aplicar" not in pasos
        assert not list((tmp_path / "respaldos").glob("*.dump"))


def test_revision_requiere_commit_y_plan_y_se_consume(recibir, tmp_path):
    codigo, pasos = recibir(REVISION)
    assert codigo != 0 and "pg_dump" not in pasos
    permiso = tmp_path / "aprobaciones" / SHA
    permiso.write_text("revision:" + "a" * 64)
    assert recibir(REVISION)[0] != 0
    permiso.write_text(REVISION + "\n")
    codigo, pasos = recibir(REVISION)
    assert codigo == 0 and f"--aprobar {REVISION}" in pasos
    assert not permiso.exists()


def test_sin_pendientes_no_respalda_y_frontend_no_migra(recibir):
    codigo, pasos = recibir(plan="actual")
    assert codigo == 0 and "pg_dump" not in pasos and "migraciones aplicar" not in pasos
    codigo, pasos = recibir(componente="frontend", comando=SHA)
    assert codigo == 0 and "migraciones" not in pasos and "pg_dump" not in pasos
    assert recibir(comando=SHA) == (2, "")
    assert recibir(plan="invalido")[0] != 0


def test_receptor_espera_las_sondas_de_ambos_servicios(recibir):
    codigo, pasos = recibir(plan="actual")
    assert codigo == 0
    espera = int(re.search(r"up -d --wait --wait-timeout (\d+)", pasos)[1])
    compose = Path(__file__).resolve().parents[1] / "deploy" / "compose.yaml"
    servicios = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]
    for nombre in ("api", "planificador"):
        sonda = servicios[nombre]["healthcheck"]
        limite = int(sonda["timeout"].removesuffix("s"))
        inicio = int(sonda["start_period"].removesuffix("s"))
        intervalo = int(sonda["interval"].removesuffix("s"))
        # En la VPS, las importaciones tardaron 10,35 s antes de consultar la base.
        assert limite >= 15
        assert espera >= inicio + sonda["retries"] * (intervalo + limite)
