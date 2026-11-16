"""Locate MAUD clause excerpts inside their contract text.

MAUD excerpts join several contract passages with "<omitted>" and append page notes such as
"(page 64)", so they rarely match the contract as a whole. Each passage is aligned on its own,
in order, after normalising whitespace, quotes and dashes.
"""

from __future__ import annotations

import re

_TRANSLATE = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "―": "-",
    " ": " ",
})
_PAGE_NOTE = re.compile(r"\((?:page|pages)\s+[\d\s,\-–and]+\)", re.I)
MIN_SEGMENT_CHARS = 80  # shorter segments are headings that also match the table of contents
_ANCHOR_CHARS = 120


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Lower-cased, whitespace-collapsed text plus each output char's offset in the input."""
    out, index = [], []
    for i, ch in enumerate(text.translate(_TRANSLATE)):
        if ch == "​":
            continue
        if ch.isspace():
            if not out or out[-1] == " ":
                continue
            ch = " "
        out.append(ch.lower())
        index.append(i)
    if out and out[-1] == " ":
        out.pop()
        index.pop()
    return "".join(out), index


def segments(excerpt: str) -> list[str]:
    cleaned = _PAGE_NOTE.sub(" ", excerpt)
    parts = [normalize_with_map(p)[0] for p in cleaned.split("<omitted>")]
    return [p for p in parts if len(p) >= MIN_SEGMENT_CHARS]


def align(excerpt: str, contract: str, normalized_contract: tuple[str, list[int]] | None = None) -> tuple[list[list[int]], str]:
    """Return ([[start, end], ...] offsets into `contract`, status).

    status: "exact" (every segment found verbatim after normalisation), "anchored" (some only by
    their first and last 120 characters), "partial" (some segments not found) or "none".
    """
    norm, index = normalized_contract or normalize_with_map(contract)
    parts = segments(excerpt)
    spans, anchored, missing, cursor = [], 0, 0, 0
    for part in parts:
        start = norm.find(part, cursor)
        if start < 0:
            start = norm.find(part)
        if start >= 0:
            end = start + len(part)
        else:
            head, tail = part[:_ANCHOR_CHARS], part[-_ANCHOR_CHARS:]
            start = norm.find(head, cursor)
            end = norm.find(tail, start + 1) + len(tail) if start >= 0 else -1
            if start < 0 or end < len(tail) or end - start > 1.2 * len(part):
                missing += 1
                continue
            anchored += 1
        spans.append([index[start], index[end - 1] + 1])
        cursor = end

    if not parts or len(spans) == 0:
        return [], "none"
    if missing:
        return spans, "partial"
    return spans, "anchored" if anchored else "exact"
