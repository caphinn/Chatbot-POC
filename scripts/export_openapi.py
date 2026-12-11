"""Export the Governed API contract for the Go owner:  python scripts/export_openapi.py"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gov_service.main import app  # noqa: E402

out = ROOT / "contracts" / "governed_api.openapi.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2), encoding="utf-8")
print(f"wrote {out}")
