"""Export the bundled method/path allowlist without connecting to online services."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.main import app  # noqa: E402

routes = {
    path: sorted(
        method.upper()
        for method in methods
        if method in {"get", "post", "put", "patch", "delete", "head", "options"}
    )
    for path, methods in app.openapi()["paths"].items()
    if not path.startswith("/api/v1/documents/local-files")
}
(ROOT / "desktop/main/api-routes.json").write_text(
    json.dumps(routes, ensure_ascii=False, indent=2) + "\n"
)
print(f"Exported {len(routes)} API route templates")
