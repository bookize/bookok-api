"""openapi.json 생성: uv run python -m app.openapi_export"""

import json
from pathlib import Path

from app.main import app

if __name__ == "__main__":
    output = Path(__file__).parents[1] / "openapi.json"
    output.write_text(
        json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
