"""Business dictionary (Thermor + competitors) used in two places:

1. Before transcription: the most important terms are passed to Whisper as `hotwords`,
   which biases decoding toward those spellings on every 30 s window.
2. After transcription: known mis-transcriptions ("terre mort" -> "Thermor") and
   near-misses are replaced by the canonical term. The raw Whisper output is kept, so
   corrections can be re-applied any time the dictionary changes.

Matching works on a normalised key (lowercase, no accents, no spaces/hyphens/punctuation),
over windows of 1-4 consecutive words, so "Aéro-max", "aero max" and "AEROMAX" all match.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

import yaml
from rapidfuzz import fuzz
from sqlalchemy import select

from .config import settings
from .db import SessionLocal, Term

MAX_WINDOW = 4
WORD_RE = re.compile(r"[\w’']+(?:-[\w’']+)*", re.UNICODE)


# spoken numbers -> digits, so "Riva quatre" matches "Riva 4" ("un/une" left alone: too ambiguous)
NUMBERS = {"deux": "2", "trois": "3", "quatre": "4", "cinq": "5", "six": "6", "sept": "7", "huit": "8", "neuf": "9", "dix": "10"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = " ".join(NUMBERS.get(w, w) for w in re.split(r"[\s\-]+", s))
    return re.sub(r"[^a-z0-9]", "", s)


@dataclass
class Matcher:
    exact: dict[str, str]            # normalised key -> canonical term
    fuzzy: list[tuple[str, str]]     # (normalised key, term) eligible for fuzzy matching
    fuzzy_threshold: float

    def correct(self, text: str) -> tuple[str, list[dict]]:
        """Returns (corrected_text, corrections)."""
        if not text:
            return text, []
        words = list(WORD_RE.finditer(text))
        out, changes, pos, i = [], [], 0, 0
        while i < len(words):
            hit = None
            spans = [text[words[i].start(): words[i + n - 1].end()]
                     for n in range(1, min(MAX_WINDOW, len(words) - i) + 1)]
            # 1) exact (normalised) match, longest window first
            for n in range(len(spans), 0, -1):
                term = self.exact.get(norm(spans[n - 1]))
                if term:
                    hit = (n, spans[n - 1], term, "dictionnaire")
                    break
            # 2) near-miss on 1-2 words; prefer the shorter window unless clearly better
            if hit is None and self.fuzzy:
                best = None
                for n in (1, 2)[: len(spans)]:
                    key = norm(spans[n - 1])
                    if len(key) < 7:
                        continue
                    term, score = self._fuzzy(key)
                    if term and (best is None or score > best[3] + 3):
                        best = (n, spans[n - 1], term, score)
                if best:
                    hit = (best[0], best[1], best[2], "approchant")
            if hit:
                n, span, term, kind = hit
                start, end = words[i].start(), words[i + n - 1].end()
                out.append(text[pos:start])
                out.append(term)
                if span != term:
                    changes.append({"from": span, "to": term, "type": kind})
                pos = end
                i += n
            else:
                i += 1
        out.append(text[pos:])
        return "".join(out), changes

    def _fuzzy(self, key: str) -> tuple[str | None, float]:
        best, best_score = None, 0.0
        for k, term in self.fuzzy:
            if abs(len(k) - len(key)) > 2 or k[0] != key[0]:
                continue
            score = fuzz.ratio(k, key)
            if score > best_score:
                best, best_score = term, score
        return (best, best_score) if best_score >= self.fuzzy_threshold else (None, 0.0)


# ------------------------------------------------------------------ persistence
def seed_from_yaml(force: bool = False) -> int:
    """Load config/vocabulary.yml into the DB if the table is empty (or force=True: merge new terms)."""
    path = settings.vocabulary_file
    if not path.exists():
        return 0
    with open(path, encoding="utf-8") as f:
        doc = yaml.safe_load(f) or {}
    added = 0
    with SessionLocal() as s:
        existing = {t.term.lower() for t in s.scalars(select(Term))}
        if existing and not force:
            return 0
        for t in doc.get("terms", []):
            if t["term"].lower() in existing:
                continue
            s.add(Term(term=t["term"], kind=t.get("kind", "produit"), brand=t.get("brand"),
                       variants=t.get("variants", []), prompt=bool(t.get("prompt", False)),
                       correct=bool(t.get("correct", True)), source=t.get("source")))
            added += 1
        s.commit()
    return added


def load_terms() -> list[Term]:
    with SessionLocal() as s:
        return list(s.scalars(select(Term).where(Term.active.is_(True)).order_by(Term.id)))


def build_matcher(terms: list[Term] | None = None) -> Matcher:
    terms = terms if terms is not None else load_terms()
    exact, fuzzy = {}, []
    for t in terms:
        # explicit variants are always applied: a human wrote them
        for v in t.variants or []:
            if norm(v):
                exact[norm(v)] = t.term
    for t in terms:
        if not t.correct:
            continue
        k = norm(t.term)
        if k:
            exact.setdefault(k, t.term)
            # near-miss matching only for the names that matter most (Thermor, brands,
            # terms sent to Whisper): keeps ordinary words like "chauffe" from being rewritten
            if len(k) >= 7 and (t.brand == "Thermor" or t.kind == "marque" or t.prompt):
                fuzzy.append((k, t.term))
    return Matcher(exact=exact, fuzzy=fuzzy if settings.fuzzy_correction else [],
                   fuzzy_threshold=settings.fuzzy_threshold)


_KIND_ORDER = {"marque": 0, "service": 1, "produit": 2, "gamme": 2, "technique": 3}


def hotwords(terms: list[Term] | None = None) -> str | None:
    """Short list of key spellings for Whisper. Thermor first, then other brands/services."""
    terms = terms if terms is not None else load_terms()
    chosen = [t for t in terms if t.prompt]
    chosen.sort(key=lambda t: (t.brand != "Thermor", _KIND_ORDER.get(t.kind, 9), t.id))
    out, size = [], 0
    for t in chosen:
        if size + len(t.term) + 2 > settings.hotwords_max_chars:
            break
        out.append(t.term)
        size += len(t.term) + 2
    return ", ".join(out) if out else None


def correct_segments(segments: list[dict], matcher: Matcher | None = None) -> tuple[list[dict], str, list[dict]]:
    matcher = matcher or build_matcher()
    new_segments, changes = [], []
    for seg in segments:
        txt, ch = matcher.correct(seg["text"])
        for c in ch:
            c["start"] = seg.get("start")
        changes.extend(ch)
        new_segments.append({**seg, "text": txt})
    return new_segments, " ".join(s["text"] for s in new_segments).strip(), changes
