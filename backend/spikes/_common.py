"""Shared helpers for the Phase 0 spikes. Run spikes from backend/: python3 -m spikes.<name>"""

import os
import sys
from pathlib import Path

WORKSPACE_DIR = Path(__file__).resolve().parents[2]
SPIKE_VAR_DIR = WORKSPACE_DIR / "backend" / "var" / "spikes"


def load_env() -> None:
    """Load RiskNode_Workspace/.env. Its values win over the shell, so a stale export can't shadow it."""
    env_file = WORKSPACE_DIR / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]  # dotenv-style quoting: KEY="value"
        if value:
            os.environ[key] = value


def require(*names: str) -> None:
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        print(f"SKIP: set {', '.join(missing)} in RiskNode_Workspace/.env")
        sys.exit(2)


def require_module(module: str, install: str) -> None:
    import importlib.util

    try:
        found = importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:  # a parent package is missing
        found = False
    if not found:
        print(f"SKIP: {module} is not installed. Run: pip install {install}")
        sys.exit(2)
