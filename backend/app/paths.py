"""Filesystem locations shared by ingestion, datasets and the app."""

import os
from pathlib import Path

WORKSPACE_DIR = Path(__file__).resolve().parents[2]  # RiskNode_Workspace/
BACKEND_DIR = WORKSPACE_DIR / "backend"
VAR_DIR = BACKEND_DIR / "var"


def db_path() -> Path:
    """The shared SQLite database. RISKNODE_DB_PATH may be absolute or relative to RiskNode_Workspace/."""
    path = Path(os.environ.get("RISKNODE_DB_PATH", "backend/var/risknode.db"))
    return path if path.is_absolute() else WORKSPACE_DIR / path


def data_root() -> Path:
    """Folder holding MAUD_Dataset/, Parsed_Markdown_Knowledge/ and "M&A reference "/.

    DATA_ROOT may be absolute or relative to RiskNode_Workspace/ (default: its parent).
    """
    path = Path(os.environ.get("DATA_ROOT", ".."))
    return (path if path.is_absolute() else WORKSPACE_DIR / path).resolve()
