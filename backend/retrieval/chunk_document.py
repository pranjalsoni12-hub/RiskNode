"""Small-to-big chunking for uploaded matter documents, by character offset.

Same sizes as the reference corpus (ingestion/chunk.py), but every parent and child is a span
of the original text rather than re-joined words. Retrieved passages are therefore verbatim
slices, which the quote verifier and the MAUD span-recall check both depend on.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass

from ingestion.chunk import CHILD_OVERLAP, CHILD_WORDS, MAX_CHILD_TOKENS, MAX_PARENT_WORDS

_PARAGRAPH_BREAK = re.compile(r"\n[ \t\r\f\v]*\n\s*")
_WORD = re.compile(r"\S+")
_ARTICLE = re.compile(r"(?:ARTICLE|Article)\s+[IVXLC\d]+\b")  # a new article starts a new parent


@dataclass(frozen=True)
class Span:
    start: int
    end: int


@dataclass(frozen=True)
class DocChunk:
    id: str
    position: int
    start: int
    end: int
    parent_start: int
    parent_end: int


def chunk_id(document_id: str, start: int, end: int) -> str:
    return hashlib.sha256(f"{document_id}:{start}:{end}".encode()).hexdigest()[:32]


def _paragraphs(text: str):
    start = 0
    for brk in _PARAGRAPH_BREAK.finditer(text):
        yield start, brk.start()
        start = brk.end()
    yield start, len(text)


def parent_spans(text: str) -> list[Span]:
    """Pack paragraphs into parents of at most MAX_PARENT_WORDS, breaking at each ARTICLE heading."""
    parents: list[Span] = []
    start = end = None
    words = 0
    for p_from, p_to in _paragraphs(text):
        spans = [m.span() for m in _WORD.finditer(text, p_from, p_to)]
        if not spans:
            continue
        # A paragraph longer than a parent is cut into word windows of its own.
        for i in range(0, len(spans), MAX_PARENT_WORDS):
            piece = spans[i : i + MAX_PARENT_WORDS]
            p_start, p_end = piece[0][0], piece[-1][1]
            heading = i == 0 and _ARTICLE.match(text, p_start)
            if start is not None and (words + len(piece) > MAX_PARENT_WORDS or heading):
                parents.append(Span(start, end))
                start = None
            if start is None:
                start, words = p_start, 0
            end, words = p_end, words + len(piece)
    if start is not None:
        parents.append(Span(start, end))
    return parents


def chunk_document(
    document_id: str, text: str, count_tokens: Callable[[str], int] | None = None
) -> list[DocChunk]:
    stride = CHILD_WORDS - CHILD_OVERLAP

    def fit(start: int, end: int, words: list[tuple[int, int]]) -> list[tuple[int, int]]:
        if count_tokens is None or count_tokens(text[start:end]) <= MAX_CHILD_TOKENS:
            return [(start, end)]
        if len(words) <= 1:  # one unbroken run (URL, table row, OCR junk): cut by characters
            middle = (start + end) // 2
            return fit(start, middle, []) + fit(middle, end, [])
        half = len(words) // 2
        left, right = words[:half], words[half:]
        return fit(left[0][0], left[-1][1], left) + fit(right[0][0], right[-1][1], right)

    chunks: list[DocChunk] = []
    for parent in parent_spans(text):
        words = [m.span() for m in _WORD.finditer(text, parent.start, parent.end)]
        for i in range(0, max(1, len(words) - CHILD_OVERLAP), stride):
            window = words[i : i + CHILD_WORDS]
            for start, end in fit(window[0][0], window[-1][1], window):
                chunks.append(
                    DocChunk(chunk_id(document_id, start, end), len(chunks), start, end, parent.start, parent.end)
                )
    return chunks
