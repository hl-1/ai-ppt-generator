"""Create the macOS disk image using system tooling; no native npm addon required."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
app = ROOT / "out/AI 工作台-darwin-arm64/AI 工作台.app"
if not app.is_dir():
    raise SystemExit("Run the Forge package step first")
output = ROOT / "out/make/AI-Workspace-0.1.0-arm64.dmg"
output.parent.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory(prefix="aippt-dmg-") as directory:
    stage = Path(directory)
    shutil.copytree(app, stage / app.name, symlinks=True)
    (stage / "Applications").symlink_to("/Applications")
    subprocess.run(
        [
            "hdiutil",
            "create",
            "-volname",
            "AI 工作台",
            "-srcfolder",
            str(stage),
            "-ov",
            "-format",
            "ULFO",
            "-o",
            str(output),
        ],
        check=True,
    )
if os.environ.get("AIPPT_RELEASE_ORIGIN"):
    identity = os.environ["AIPPT_SIGN_IDENTITY"]
    subprocess.run(
        ["codesign", "--force", "--timestamp", "--sign", identity, str(output)], check=True
    )
    subprocess.run(
        [
            "xcrun",
            "notarytool",
            "submit",
            str(output),
            "--key",
            os.environ["AIPPT_APPLE_API_KEY"],
            "--key-id",
            os.environ["AIPPT_APPLE_API_KEY_ID"],
            "--issuer",
            os.environ["AIPPT_APPLE_API_ISSUER"],
            "--wait",
        ],
        check=True,
    )
    subprocess.run(["xcrun", "stapler", "staple", str(output)], check=True)
subprocess.run(["hdiutil", "verify", str(output)], check=True)
print(output)
