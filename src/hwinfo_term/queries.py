"""A shared, case-insensitive sensor search language for CLI and dashboard."""

from __future__ import annotations

import shlex
from dataclasses import dataclass

from .hwinfo import Reading


# Shared by persisted filters, interactive editors and recording selections.
# Truncating a query can change which sensors it matches, so callers reject
# oversized input instead of applying an arbitrary prefix.
MAX_QUERY_LENGTH = 4096
FIELDS = ("sensor", "label", "unit", "kind", "key")


@dataclass(frozen=True, slots=True)
class QueryTerm:
    text: str
    field: str | None = None
    excluded: bool = False


def compile_query(query: str) -> tuple[QueryTerm, ...]:
    """Compile words, quoted phrases, field prefixes and ``-`` exclusions.

    Every term must match (or fail to match if excluded). A quoted phrase must
    occur within one field; text from adjacent fields is never concatenated to
    create an accidental phrase. Incomplete quotes stay literal while typing.
    """
    try:
        words = shlex.split(query.casefold())
    except ValueError:
        words = query.casefold().split()
    terms = []
    for word in words:
        excluded = word.startswith("-") and len(word) > 1
        word = word[1:] if excluded else word
        prefix, separator, text = word.partition(":")
        if separator and prefix in FIELDS:
            terms.append(QueryTerm(text, prefix, excluded))
        else:
            terms.append(QueryTerm(word, None, excluded))
    # AND terms are idempotent. Preserve their first-occurrence order without
    # rechecking repeated pasted words for every reading on every UI refresh.
    return tuple(dict.fromkeys(terms))


def matches_reading(reading: Reading, query: str | tuple[QueryTerm, ...]) -> bool:
    """Match a reading against text, or against one reusable compiled query."""
    terms = compile_query(query) if isinstance(query, str) else query
    if not terms:
        return True
    fields = {name: getattr(reading, name).casefold() for name in FIELDS}
    for term in terms:
        haystacks = (fields[term.field],) if term.field is not None else fields.values()
        matches = any(term.text in haystack for haystack in haystacks)
        if matches == term.excluded:
            return False
    return True
