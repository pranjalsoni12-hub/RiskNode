"""Small-to-big chunking: parents are what the LLM reads, children are what gets embedded.

Children are capped at 256 tokens, the limit of the original dense model (all-MiniLM-L6-v2).
The current model, bge-small-en-v1.5, accepts 512, but the cap is kept: small children retrieve
precisely and the parent supplies context. At about 1.5 tokens per word on this corpus, 140-word
children fit with room to spare, and any child that still exceeds the cap is split.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ingestion.extract import Section

MAX_PARENT_WORDS = 900  # about 1,200 tokens
MIN_SECTION_WORDS = 40  # smaller sections (headings, short tables) merge into a neighbour
CHILD_WORDS = 140
CHILD_OVERLAP = 25
MAX_CHILD_TOKENS = 256  # including [CLS] and [SEP]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def content_id(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(normalize(p) for p in parts).encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Parent:
    id: str
    source: str
    title: str
    text: str
    pages: tuple[int, int] | None


@dataclass(frozen=True)
class Child:
    id: str
    parent_id: str
    text: str
    position: int
    tokens: int | None


def _split_long(section: Section) -> list[Section]:
    words = section.text.split()
    if len(words) <= MAX_PARENT_WORDS:
        return [section]
    pieces, current = [], []
    for paragraph in re.split(r"\n\s*\n", section.text):
        paragraph_words = paragraph.split()
        while len(paragraph_words) > MAX_PARENT_WORDS:  # one huge paragraph: cut by words
            pieces.append(" ".join(paragraph_words[:MAX_PARENT_WORDS]))
            paragraph_words = paragraph_words[MAX_PARENT_WORDS:]
        if len(current) + len(paragraph_words) > MAX_PARENT_WORDS and current:
            pieces.append(" ".join(current))
            current = []
        current += paragraph_words
    if current:
        pieces.append(" ".join(current))
    return [Section(title=section.title, text=piece, pages=section.pages) for piece in pieces]


def _merge(a: Section, b: Section) -> Section:
    pages = None
    if a.pages and b.pages:
        pages = (a.pages[0], b.pages[1])
    title = a.title or b.title
    return Section(title=title, text=f"{a.text}\n\n{b.text}", pages=pages)


def build_parents(sections: Sequence[Section], source: str, *, fill: bool = False) -> list[Parent]:
    """Merge small sections into neighbours and split oversized ones.

    fill=True (PDF pages, which have no headings) keeps merging until a parent is full.
    """
    merged: list[Section] = []
    for section in sections:
        if merged:
            last_words = len(merged[-1].text.split())
            words = len(section.text.split())
            small = last_words < MIN_SECTION_WORDS or words < MIN_SECTION_WORDS
            if (fill or small) and last_words + words <= MAX_PARENT_WORDS:
                merged[-1] = _merge(merged[-1], section)
                continue
        merged.append(section)

    parents = []
    for section in merged:
        for piece in _split_long(section):
            parents.append(Parent(content_id(source, piece.text), source, piece.title, piece.text, piece.pages))
    return parents


def build_children(parent: Parent, count_tokens: Callable[[str], int] | None = None) -> list[Child]:
    words = parent.text.split()
    stride = CHILD_WORDS - CHILD_OVERLAP
    windows = [words[i : i + CHILD_WORDS] for i in range(0, max(1, len(words) - CHILD_OVERLAP), stride)]

    def fit(window: list[str]) -> list[list[str]]:
        if count_tokens is None or count_tokens(" ".join(window)) <= MAX_CHILD_TOKENS:
            return [window]
        if len(window) == 1:  # one unbroken run (URL, table row, OCR junk): cut by characters
            word = window[0]
            return fit([word[: len(word) // 2]]) + fit([word[len(word) // 2 :]])
        half = len(window) // 2
        return fit(window[:half]) + fit(window[half:])

    children = []
    for window in windows:
        for piece in fit(window):
            text = " ".join(piece)
            children.append(
                Child(
                    id=content_id(text),
                    parent_id=parent.id,
                    text=text,
                    position=len(children),
                    tokens=count_tokens(text) if count_tokens else None,
                )
            )
    return children
