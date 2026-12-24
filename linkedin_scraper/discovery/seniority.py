"""A seniority from a job title, in Lead Finder's 12 words.

LinkedIn has no seniority field, and OpenOutFind's ``lead_seniority`` filter takes one
of 12 values, which its local matcher compares to a row's ``contact_seniority`` for
equality. So the adapter derives one from the title with word rules, first match
wins, and leaves it blank when no rule matches (the contract allows none; a blank
row never matches a seniority search).

The rules read the title as the fork's title analyzer splits it (``title_words``):
lowercased, stopwords dropped, and a hyphenated word also joined, so ``Co-Founder``
holds ``co``, ``founder`` and ``cofounder``, and ``C.E.O`` is ``ceo``.

Order (approved 2026-12-21): owner > founder > c_suite > partner > vp > head >
director > manager > senior > intern > entry. ``Founder & CEO`` is a founder,
``Senior Manager`` a manager, ``Assistant Director`` a director.
"""

from __future__ import annotations

from typing import Callable, FrozenSet, List, Optional, Tuple

from .analyzers import title_words, words

_C_SUITE = frozenset({
    "ceo", "cto", "cfo", "coo", "cmo", "cio", "ciso", "cpo", "cdo", "chro", "chief",
})


def _has_phrase(sequence: List[str], phrase: Tuple[str, ...]) -> bool:
    span = len(phrase)
    return any(tuple(sequence[i:i + span]) == phrase for i in range(len(sequence) - span + 1))


def _is_vp(found: FrozenSet[str], sequence: List[str]) -> bool:
    return bool(found & {"vp", "svp", "evp", "avp", "vicepresident"}) or (
        "vice" in found and "president" in found
    )


def _is_c_suite(found: FrozenSet[str], sequence: List[str]) -> bool:
    if found & _C_SUITE:
        return True
    if "president" in found and not _is_vp(found, sequence):
        return True
    return _has_phrase(sequence, ("managing", "director"))


Rule = Tuple[str, Callable[[FrozenSet[str], List[str]], bool]]

RULES: Tuple[Rule, ...] = (
    ("owner", lambda f, s: bool(f & {"owner", "proprietor"})),
    ("founder", lambda f, s: bool(f & {"founder", "cofounder"})),
    ("c_suite", _is_c_suite),
    ("partner", lambda f, s: "partner" in f),
    ("vp", _is_vp),
    ("head", lambda f, s: "head" in f),
    ("director", lambda f, s: "director" in f),
    ("manager", lambda f, s: "manager" in f),
    ("senior", lambda f, s: bool(f & {"senior", "sr", "lead", "principal"})),
    ("intern", lambda f, s: bool(f & {"intern", "internship", "attachee"})),
    ("entry", lambda f, s: bool(f & {"junior", "jr", "graduate", "trainee", "apprentice"})),
)


def seniority_for(title: Optional[str]) -> Optional[str]:
    """The first rule's seniority that ``title`` meets, or ``None``."""
    if not title or not title.strip():
        return None
    found = title_words(title)
    sequence = words(title)
    for seniority, rule in RULES:
        if rule(found, sequence):
            return seniority
    return None


__all__ = ["RULES", "seniority_for"]
