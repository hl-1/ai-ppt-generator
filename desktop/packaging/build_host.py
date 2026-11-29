"""Freeze the standard-library local host; never bundle backend configuration."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop"
command = [
    str(ROOT / "backend/.venv/bin/uvx"),
    "--python",
    str(ROOT / "backend/.venv/bin/python"),
    "--from",
    "pyinstaller==6.17.0",
    "pyinstaller",
    "--noconfirm",
    "--clean",
    "--onedir",
    "--name",
    "aippt-local-host",
    "--distpath",
    str(DESKTOP / "build/local-host"),
    "--workpath",
    str(DESKTOP / "build/pyinstaller"),
    "--specpath",
    str(DESKTOP / "build"),
    "--paths",
    str(ROOT / "backend/app/modules/documents"),
    "--paths",
    str(DESKTOP / "local-host"),
    "--hidden-import",
    "local_file_core",
    "--hidden-import",
    "local_file_helper",
    str(DESKTOP / "local-host/entry.py"),
]
subprocess.run(command, check=True, cwd=ROOT)
identity = os.environ.get("AIPPT_SIGN_IDENTITY")
if identity:
    for item in sorted(
        (DESKTOP / "build/local-host").rglob("*"), key=lambda p: len(p.parts), reverse=True
    ):
        if item.is_file() and (
            item.suffix in {".so", ".dylib"} or item.name.startswith(("aippt-local-host", "Python"))
        ):
            subprocess.run(
                [
                    "codesign",
                    "--force",
                    "--options",
                    "runtime",
                    "--timestamp",
                    "--sign",
                    identity,
                    str(item),
                ],
                check=True,
            )
