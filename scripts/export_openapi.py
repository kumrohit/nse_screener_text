"""Write the API contract to frontend/src/api/openapi.json, from which
`npm run gen:api` generates the TypeScript types (openapi-typescript).
Run after changing any /api/v2 model:  python scripts/export_openapi.py"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from screener import webapp  # noqa: E402

out = pathlib.Path(__file__).resolve().parent.parent / "frontend/src/api/openapi.json"
out.parent.mkdir(parents=True, exist_ok=True)
spec = webapp.app.openapi()
spec["paths"] = {k: v for k, v in spec["paths"].items() if k.startswith("/api/v2")}
out.write_text(json.dumps(spec, indent=1))
print(f"wrote {out} ({len(spec['paths'])} v2 paths)")
