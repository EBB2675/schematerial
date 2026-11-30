"""Words, and how much two pieces of text share.

Shared words are weighted by how rare they are in the target schema, so
"stress" counts for more than "sample" when almost every type mentions samples.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable

_STOPWORDS = """
a an the of and or in on at for to by with without is are be been being that which who whose
this these those as from its it their into per via any all each other such can may must should
used use using e g eg i ie etc not no
"""
STOPWORDS = frozenset(_STOPWORDS.split())
UNIT_SUFFIX = re.compile(r"\s*(?:\(|\[)[^)\]]{1,20}(?:\)|\])\s*$")
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
WORD = re.compile(r"[^\W_]+")


def stem(word: str) -> str:
    """A light, predictable stem: plural endings only."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def words(text: str | None) -> list[str]:
    if not text:
        return []
    spaced = CAMEL.sub(" ", text)
    return [
        stem(word)
        for word in (w.casefold() for w in WORD.findall(spaced))
        if word not in STOPWORDS and not word.isdigit()
    ]


def name_words(*names: str | None) -> set[str]:
    """Words of codes and labels, without a trailing unit like '(mm)' or '[MPa]'."""
    found: set[str] = set()
    for name in names:
        if name:
            found.update(words(UNIT_SUFFIX.sub("", name.lstrip("$"))))
    return found


class Weights:
    """Inverse document frequency over a collection of texts."""

    def __init__(self, documents: Iterable[set[str]]):
        counts: Counter[str] = Counter()
        total = 0
        for document in documents:
            counts.update(document)
            total += 1
        self.total = max(total, 1)
        self.counts = counts

    def __call__(self, word: str) -> float:
        return math.log((self.total + 1) / (self.counts.get(word, 0) + 1)) + 1

    def overlap(self, left: set[str], right: set[str]) -> float:
        """Weighted Jaccard: shared weight over combined weight, between 0 and 1."""
        if not left or not right:
            return 0.0
        union = sum(self(word) for word in left | right)
        return sum(self(word) for word in left & right) / union if union else 0.0


def normalized(text: str | None) -> str:
    return " ".join(words(text))
