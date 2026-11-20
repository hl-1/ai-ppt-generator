"""Run the Python backend and React frontend checks."""

import argparse
import subprocess
import sys

from dev import PYTHON, ROOT, executable


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    commands = [
        ("backend", [str(PYTHON), "-m", "ruff", "check", "."]),
        (
            "backend",
            [
                str(PYTHON),
                "-m",
                "ruff",
                "check",
                "../scripts",
                "--config",
                "pyproject.toml",
            ],
        ),
        ("backend", [str(PYTHON), str(ROOT / "scripts/test_local.py")]),
        ("frontend", ["npm", "run", "lint"]),
        ("frontend", ["npm", "run", "build"]),
    ]
    for directory, command in commands:
        print(f"[{directory}] {' '.join(command)}", flush=True)
        result = subprocess.run(
            [executable(command[0]), *command[1:]], cwd=ROOT / directory, check=False
        )
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
