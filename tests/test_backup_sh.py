"""COST-15 · deploy/vps/backup.sh: .part borrado al fallar, aborto sin espacio y rotación a 3 dumps.

La lógica vive en deploy/vps/test-backup.sh (POSIX sh, `docker` falso en el PATH); aquí solo se
lanza para que entre en el dod. En CI corre con el dash de Ubuntu, el mismo /bin/sh que el VPS.
"""
import pathlib
import shutil
import subprocess

import pytest

VPS = pathlib.Path(__file__).resolve().parent.parent / "deploy" / "vps"
SH = shutil.which("sh")


@pytest.mark.skipif(SH is None, reason="sin sh en el PATH")
def test_backup_sh() -> None:
    assert SH is not None
    r = subprocess.run(  # noqa: S603 — argumentos fijos, sin entrada externa
        [SH, "test-backup.sh", "backup.sh"], cwd=VPS, capture_output=True, text=True, timeout=60
    )
    assert r.returncode == 0, r.stdout + r.stderr
