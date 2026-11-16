"""Deterministic checks on the executive summary (architecture.md sections 6 and 9).

A summary passes only when every sentence cites at least one finding with a tag like [F2],
every tag resolves to a finding of this analysis, every Red finding is cited, and every figure
in a sentence (money, percentages, durations, multiples, dates, section numbers) also appears in
the findings that sentence cites. Figures are compared as normalized values, so "$76M",
"$76 million" and "$76,000,000" are the same figure. No LLM is involved.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

# Words before a period that do not end a sentence.
_ABBREVIATIONS = {
    "e.g", "i.e", "u.s", "u.k", "inc", "no", "nos", "sec", "secs", "co", "corp", "ltd", "llc", "vs", "etc",
    "approx", "art", "para", "cf", "mr", "ms", "dr", "st", "jan", "feb", "mar", "apr", "jun", "jul", "aug",
    "sep", "sept", "oct", "nov", "dec", "fig", "ex", "sch", "s",
}
_TAG = re.compile(r"\[\s*(F\s*\d+(?:\s*[,;]\s*F?\s*\d+)*)\s*\]", re.I)
_BOUNDARY = re.compile(r"[.!?]+[\"”’')]*(?P<tags>(?:\s*\[\s*F\s*\d+(?:\s*[,;]\s*F?\s*\d+)*\s*\])*)(?=\s|$)", re.I)

_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45,
    "fifty": 50, "sixty": 60, "ninety": 90, "twenty-four": 24, "thirty-six": 36, "one hundred twenty": 120,
}
_NUM = r"\d[\d,]*(?:\.\d+)?"
_WORDS = "|".join(sorted((re.escape(w) for w in _WORD_NUMBERS), key=len, reverse=True))
_SCALE = {"thousand": 1e3, "k": 1e3, "million": 1e6, "mm": 1e6, "m": 1e6, "mn": 1e6, "billion": 1e9, "bn": 1e9, "b": 1e9}
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"], 1)}

_MONEY = re.compile(rf"(US\$|USD\s?|\$|€|EUR\s?|£|GBP\s?)\s?({_NUM})(?:\s?(thousand|million|billion|mm|mn|bn|[mbk])\b)?", re.I)
_PCT_RANGE = re.compile(rf"({_NUM})\s?(?:%|percent)?\s?(?:-|–|to)\s?({_NUM})\s?(?:%|percent|per cent)", re.I)
_PCT = re.compile(rf"({_NUM})\s?(?:%|percent\b|per cent\b)", re.I)
_DURATION = re.compile(rf"\b({_NUM}|{_WORDS})(?:\s?\(\d+\))?[\s-]?(business[\s-]day|calendar[\s-]day|day|week|month|year)s?\b", re.I)
_MULTIPLE = re.compile(rf"\b({_NUM})\s?(?:x|times)\b", re.I)
_DATE = re.compile(r"\b(january|february|march|april|may|june|july|august|september|october|november|december)"
                   r"\s+(\d{1,2}),?\s+((?:19|20)\d{2})\b", re.I)
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
_SECTION = re.compile(r"\b(?:Section|§)\s?(\d+(?:\.\d+)+)", re.I)


def _number(text: str) -> float:
    text = text.lower()
    return float(_WORD_NUMBERS[text]) if text in _WORD_NUMBERS else float(text.replace(",", ""))


def figures(text: str) -> set[tuple]:
    """Normalized figures in a text, e.g. ("money", "$", 76000000.0) or ("duration", 6.0, "year")."""
    found: set[tuple] = set()
    taken: list[tuple[int, int]] = []

    def claim(m) -> bool:
        if any(s < m.end() and m.start() < e for s, e in taken):
            return False
        taken.append((m.start(), m.end()))
        return True

    for m in _MONEY.finditer(text):
        if claim(m):
            symbol = {"us$": "$", "usd": "$", "eur": "€", "gbp": "£"}.get(m.group(1).strip().lower(), m.group(1).strip())
            scale = _SCALE.get((m.group(3) or "").lower(), 1.0)
            found.add(("money", symbol, round(_number(m.group(2)) * scale, 2)))
    for m in _PCT_RANGE.finditer(text):
        if claim(m):
            found.update({("percent", _number(m.group(1))), ("percent", _number(m.group(2)))})
    for m in _PCT.finditer(text):
        if claim(m):
            found.add(("percent", _number(m.group(1))))
    for m in _DATE.finditer(text):
        if claim(m):
            found.add(("date", int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2))))
    for m in _DURATION.finditer(text):
        if claim(m):
            unit = re.sub(r"[\s-]", "_", m.group(2).lower())
            found.add(("duration", _number(m.group(1)), unit))
    for m in _MULTIPLE.finditer(text):
        if claim(m):
            found.add(("multiple", _number(m.group(1))))
    for m in _SECTION.finditer(text):
        if claim(m):
            found.add(("section", m.group(1)))
    for m in _YEAR.finditer(text):
        if claim(m):
            found.add(("year", int(m.group(1))))
    return found


def _supported(figure: tuple, support: set[tuple]) -> bool:
    if figure in support:
        return True
    if figure[0] == "year":  # "2025" is supported by any full date in 2025
        return any(f[0] == "date" and f[1] == figure[1] for f in support)
    if figure[0] == "section":  # "Section 7.5" is supported by "Section 7.5(b)" and vice versa
        return any(f[0] == "section" and (f[1].startswith(figure[1]) or figure[1].startswith(f[1])) for f in support)
    return False


def finding_tags(text: str) -> list[int]:
    numbers = []
    for m in _TAG.finditer(text):
        for n in re.findall(r"\d+", m.group(1)):
            if int(n) not in numbers:
                numbers.append(int(n))
    return numbers


def strip_tags(text: str) -> str:
    text = _TAG.sub("", text)
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def split_sentences(text: str) -> list[str]:
    """Split on sentence-ending punctuation, keeping trailing [F#] tags with their sentence."""
    text = " ".join(text.split())
    sentences, start = [], 0
    for m in _BOUNDARY.finditer(text):
        before = text[start : m.start()].rsplit(None, 1)
        word = before[-1].lower().lstrip("(\"“") if before else ""
        after = text[m.end() :].lstrip()
        if word in _ABBREVIATIONS or re.fullmatch(r"(?:[a-z]\.)*[a-z]", word) or (after and not re.match(r"[A-Z0-9\"“(\[]", after)):
            continue
        sentences.append(text[start : m.end()].strip())
        start = m.end()
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return [s for s in sentences if strip_tags(s)]


@dataclass
class SummaryFinding:
    """One finding as the summarizer sees it; `number` is its [F#] tag."""

    number: int
    rating: str
    dimension: str
    rationale: str
    action: str
    key_terms: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join([self.rationale, self.action, *self.key_terms])

    def digest_line(self) -> str:
        line = f"F{self.number} [{self.rating}] {self.dimension}: {self.rationale} Action: {self.action}"
        if self.key_terms:
            line += " Key terms: " + "; ".join(self.key_terms)
        return line


@dataclass
class SentenceCheck:
    text: str                      # the sentence without its tags
    findings: list[int]            # cited finding numbers
    problems: list[str] = field(default_factory=list)
    generated: bool = False        # written by code, not the LLM

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class SummaryCheck:
    sentences: list[SentenceCheck]
    uncovered_red: list[int]

    @property
    def passed(self) -> bool:
        return bool(self.sentences) and all(s.ok for s in self.sentences) and not self.uncovered_red

    @property
    def reward(self) -> float:
        if not self.sentences:
            return 0.0
        share = sum(s.ok for s in self.sentences) / len(self.sentences)
        return share * (0.5 if self.uncovered_red else 1.0)

    def problems(self) -> list[str]:
        out = [f"sentence {i}: {p}" for i, s in enumerate(self.sentences, 1) for p in s.problems]
        out += [f"Red finding F{n} is not cited" for n in self.uncovered_red]
        return out


def _describe(figure: tuple) -> str:
    kind, *value = figure
    return f"{kind} {' '.join(str(v) for v in value)}"


def check_summary(summary: str, findings: Sequence[SummaryFinding]) -> SummaryCheck:
    by_number = {f.number: f for f in findings}
    support = {f.number: figures(f.text) for f in findings}
    checked = []
    for sentence in split_sentences(summary or ""):
        cites = finding_tags(sentence)
        text = strip_tags(sentence)
        problems = []
        known = [n for n in cites if n in by_number]
        if not cites:
            problems.append("cites no finding")
        problems += [f"cites unknown finding F{n}" for n in cites if n not in by_number]
        if known:
            cited = set().union(*(support[n] for n in known))
            problems += [f"{_describe(f)} is not in the cited findings" for f in sorted(figures(text), key=str)
                         if not _supported(f, cited)]
        checked.append(SentenceCheck(text, known, problems))
    cited_numbers = {n for s in checked if s.ok for n in s.findings}
    uncovered = [f.number for f in findings if f.rating == "Red" and f.number not in cited_numbers]
    return SummaryCheck(checked, uncovered)


def fail_closed(check: SummaryCheck, findings: Sequence[SummaryFinding]) -> tuple[list[SentenceCheck], int]:
    """Keep only sentences that pass, then add a code-written line for every Red left uncited.
    Returns (sentences, dropped_count)."""
    kept = [s for s in check.sentences if s.ok]
    dropped = len(check.sentences) - len(kept)
    cited = {n for s in kept for n in s.findings}
    for f in findings:
        if f.rating == "Red" and f.number not in cited:
            action = f.action.strip().rstrip(".")
            kept.append(SentenceCheck(f"{f.dimension} is rated Red: {action}.", [f.number], generated=True))
    if not kept and findings:
        counts = {r: sum(f.rating == r for f in findings) for r in ("Red", "Amber", "Green")}
        parts = [f"{n} {r}" for r, n in counts.items() if n]
        kept.append(SentenceCheck(
            f"The review produced {len(findings)} findings ({', '.join(parts)}); see the Priority Issues Matrix.",
            [f.number for f in findings], generated=True))
    return kept, dropped


def render(sentences: Sequence[SentenceCheck]) -> str:
    """The checked summary as text, each sentence followed by its tags."""
    return " ".join(f"{s.text} {' '.join(f'[F{n}]' for n in s.findings)}".strip() for s in sentences)
