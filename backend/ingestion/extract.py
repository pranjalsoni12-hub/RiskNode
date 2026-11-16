"""Turn each reference source into titled sections of plain text."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_RULE = re.compile(r"^\s*-{3,}\s*$")  # LlamaParse page separators
TIMESTAMP = re.compile(r"^\s*\[\d{1,2}:\d{2}(?::\d{2})?\]\s*", re.M)


@dataclass(frozen=True)
class Section:
    title: str
    text: str
    pages: tuple[int, int] | None = None


def markdown_sections(text: str) -> list[Section]:
    sections: list[Section] = []
    title, lines = "", []

    def flush():
        body = "\n".join(lines).strip()
        if body:
            sections.append(Section(title=title, text=body))

    for line in text.splitlines():
        if _RULE.match(line):
            lines.append("")
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            title, lines = heading.group(2).strip(), []
        else:
            lines.append(line)
    flush()
    return sections


def transcript_sections(text: str) -> list[Section]:
    """Khaitan talk transcripts: one "[mm:ss] words" line per caption, no punctuation."""
    lines = text.splitlines()
    title = ""
    if lines and lines[0].startswith("#"):
        title = lines[0].lstrip("#").strip()
        lines = lines[1:]
    body = " ".join(TIMESTAMP.sub("", line).strip() for line in lines if line.strip())
    return [Section(title=title, text=re.sub(r"\s+", " ", body).strip())]


def pdf_sections(path: Path) -> list[Section]:
    import fitz  # PyMuPDF

    with fitz.open(path) as document:
        return [
            Section(title="", text=page.get_text().strip(), pages=(number, number))
            for number, page in enumerate(document, start=1)
            if page.get_text().strip()
        ]


def benchmark_snippets(path: Path) -> list[dict]:
    """Unique snippets from RiskNode_Benchmark_GroundTruth.json with their categories and source."""
    data = json.loads(path.read_text(encoding="utf-8"))
    snippets: dict[str, dict] = {}
    for category, block in data.items():
        for snippet in block["snippets"]:
            entry = snippets.setdefault(snippet["text"], {"text": snippet["text"], "source": snippet["source"], "categories": set()})
            entry["categories"].add(category)
    return [{**s, "categories": sorted(s["categories"])} for s in snippets.values()]


def sections_for(kind: str, path: Path) -> list[Section]:
    if kind == "markdown":
        return markdown_sections(path.read_text(encoding="utf-8", errors="ignore"))
    if kind == "transcript":
        return transcript_sections(path.read_text(encoding="utf-8", errors="ignore"))
    if kind == "pdf":
        return pdf_sections(path)
    raise ValueError(f"Unknown source kind {kind!r}")
