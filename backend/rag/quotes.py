"""Verbatim-quote verification against the exact passages shown to the model.

A quote verifies when, after normalising case, whitespace, quotes and dashes (the MAUD aligner's
normalisation), it is a substring of the cited passage. The match is mapped back to raw
document offsets, so every stored citation points at real text in the upload.
"""

from __future__ import annotations

from datasets.align import normalize_with_map

MIN_QUOTE_CHARS = 20  # shorter "quotes" ("the Company") match almost anywhere
_STRIP = " \t\n\"'“”‘’.,;:"


def verify_quote(quote: str, passage_text: str, passage_start: int) -> tuple[int, int] | None:
    """Raw (start, end) document offsets of the quote inside the passage, or None."""
    needle, _ = normalize_with_map(quote.strip(_STRIP))
    if len(needle) < MIN_QUOTE_CHARS or "..." in needle or "…" in needle or "<omitted>" in needle:
        return None
    hay, index = normalize_with_map(passage_text)
    at = hay.find(needle)
    if at < 0:
        return None
    return passage_start + index[at], passage_start + index[at + len(needle) - 1] + 1
