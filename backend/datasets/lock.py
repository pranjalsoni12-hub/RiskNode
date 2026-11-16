"""Hash lock for the frozen regression suite.

    python3 -m datasets.lock verify

LOCK.json records the SHA-256 and row count of every suite file plus the hashes of the MAUD
sources they were built from. Any change to the suite fails verification until it is rebuilt
with a version bump (python3 -m datasets.build_maud --bump-version).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

FROZEN_DIR = Path(__file__).with_name("frozen")
LOCK_NAME = "LOCK.json"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def row_count(path: Path) -> int:
    if path.suffix == ".jsonl":
        with path.open(encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())
    return len(json.loads(path.read_text(encoding="utf-8")))


def describe(frozen_dir: Path) -> dict[str, dict]:
    return {
        p.name: {"sha256": file_sha256(p), "rows": row_count(p)}
        for p in sorted(frozen_dir.iterdir())
        if p.is_file() and p.name != LOCK_NAME and p.suffix in (".jsonl", ".json")
    }


def write_lock(frozen_dir: Path, *, version: int, sources: dict[str, str]) -> dict:
    lock = {"suite_version": version, "files": describe(frozen_dir), "sources": sources}
    (frozen_dir / LOCK_NAME).write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n")
    return lock


def read_lock(frozen_dir: Path) -> dict | None:
    path = frozen_dir / LOCK_NAME
    return json.loads(path.read_text()) if path.exists() else None


def verify_lock(frozen_dir: Path = FROZEN_DIR, *, sources: dict[str, str] | None = None) -> list[str]:
    """Problems with the suite; an empty list means it matches its lock.

    Pass `sources` (from datasets.build_maud.source_hashes) to also check the MAUD inputs.
    """
    lock = read_lock(frozen_dir)
    if lock is None:
        return [f"{LOCK_NAME} missing in {frozen_dir}"]
    problems = []
    actual = describe(frozen_dir)
    for name in sorted(set(lock["files"]) | set(actual)):
        if name not in actual:
            problems.append(f"{name}: listed in lock but missing")
        elif name not in lock["files"]:
            problems.append(f"{name}: not in lock")
        elif actual[name] != lock["files"][name]:
            problems.append(f"{name}: hash or row count differs from lock")
    if sources is not None and sources != lock["sources"]:
        changed = sorted(k for k in set(sources) | set(lock["sources"]) if sources.get(k) != lock["sources"].get(k))
        problems.append(f"MAUD sources changed since the suite was built: {changed}")
    return problems


def main() -> int:
    if sys.argv[1:] != ["verify"]:
        print("usage: python3 -m datasets.lock verify")
        return 2
    from datasets.build_maud import maud_dir, source_hashes

    sources = source_hashes(maud_dir()) if maud_dir().exists() else None
    problems = verify_lock(sources=sources)
    lock = read_lock(FROZEN_DIR) or {}
    if problems:
        print("LOCK VERIFY FAILED:\n  " + "\n  ".join(problems))
        return 1
    files = lock["files"]
    print(f"LOCK OK: suite v{lock['suite_version']}, {len(files)} files, {sum(f['rows'] for f in files.values())} rows"
          + ("" if sources is not None else " (MAUD sources not present; inputs not checked)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
