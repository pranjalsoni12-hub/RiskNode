"""Write the API's OpenAPI document, for the frontend's generated types.

    .venv/bin/python -m app.openapi ../frontend/src/lib/api/openapi.json

Builds the app with stub services: no Qdrant, no LLM and no startup sweep are needed to
describe the routes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from app.analysis import Services
from app.main import create_app


def openapi_document() -> dict:
    stub = Services(db_path=Path(":memory:"), qdrant=None, encoder=None, lm_factory=lambda *_: None)  # type: ignore[arg-type]
    return create_app(stub).openapi()


def main() -> int:
    text = json.dumps(openapi_document(), indent=2, sort_keys=True) + "\n"
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
