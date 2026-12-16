"""Resolve model-supplied quotes to source offsets before constructing the durable IR."""

import re

from pydantic import Field

from .schemas import ID, IR, EvidenceRef, Schema, SemanticUnit, Text
from .streaming import Stop


class Citation(Schema):
    source_id: ID
    quote: Text | None = None
    start: int | None = None
    end: int | None = None


class ExtractedUnit(SemanticUnit):
    evidence_refs: list[Citation] = Field(min_length=1)


class Extraction(Schema):
    units: list[ExtractedUnit] = Field(min_length=1, max_length=100)


# Map typography only. Do not case-fold names, drop punctuation or join digits.
TYPOGRAPHY = str.maketrans(
    {
        **{chr(i): chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)},
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "　": " ",
        "\u00a0": " ",
    }
)


def locate(text, needle, hint=None):
    """Only an exact hint or a unique match can select a source passage."""
    if not needle.strip():
        return None
    for haystack, target in (
        (text, needle),
        (text.translate(TYPOGRAPHY), needle.translate(TYPOGRAPHY)),
    ):
        if hint and haystack[slice(*hint)] == target:
            return hint
        pos = haystack.find(target)
        if pos >= 0:
            if haystack.find(target, pos + 1) < 0:
                return pos, pos + len(target)
            return None
    return None


def resolve(ref, sources):
    text = sources.get(ref.source_id)
    if text is None:
        return None
    span = None
    if (
        ref.start is not None
        and ref.end is not None
        and 0 <= ref.start < ref.end <= len(text)
    ):
        span = (ref.start, ref.end)
    if ref.quote is not None:
        span = locate(text, ref.quote, span)
    if not span or not text[slice(*span)].strip():
        return None
    return EvidenceRef(source_id=ref.source_id, start=span[0], end=span[1])


def literal_in_refs(literal, refs, sources, *, allow_edge):
    literal = literal.strip()
    if not literal:
        return None
    for ref in refs:
        text = sources[ref.source_id]
        if literal in text[ref.start : ref.end]:
            return literal
    matches = []
    for ref in refs:
        text = sources[ref.source_id]
        # Older models count endpoints inclusively. Repair only a clipped word
        # that overlaps the citation, never borrow an unrelated occurrence.
        margin = 2 if allow_edge else 0
        left = max(0, ref.start - margin)
        span = locate(text[left : ref.end + margin], literal)
        if not span:
            continue
        start, end = span[0] + left, span[1] + left
        if start >= ref.end or end <= ref.start:
            continue
        if re.search(r"[。！？\n]", text[start : ref.start] + text[ref.end : end]):
            continue
        matches.append((ref, start, end, text[start:end]))
    if len(matches) != 1:
        return None
    ref, start, end, original = matches[0]
    ref.start = min(ref.start, start)
    ref.end = max(ref.end, end)
    return original


def align(extraction, sources, problems):
    units = []
    for unit in extraction.units:
        refs = [resolve(ref, sources) for ref in unit.evidence_refs]
        bad = next(
            (ref for ref, match in zip(unit.evidence_refs, refs) if match is None), None
        )
        if bad:
            problems.append(
                dict(
                    code="invalid_evidence",
                    unit_id=unit.unit_id,
                    source_id=bad.source_id,
                    quote=(bad.quote or "")[:200],
                    start=bad.start,
                    end=bad.end,
                )
            )
            continue
        literals = []
        for raw in unit.protected_literals:
            value = literal_in_refs(
                raw,
                refs,
                sources,
                allow_edge=all(r.quote is None for r in unit.evidence_refs),
            )
            if value is None:
                problems.append(
                    dict(
                        code="unsupported_literal",
                        unit_id=unit.unit_id,
                        literal=raw[:120],
                        quotes=[
                            sources[r.source_id][r.start : r.end][:200]
                            for r in refs[:3]
                        ],
                    )
                )
                break
            literals.append(value)
        units.append(
            SemanticUnit(
                **unit.model_dump(exclude={"evidence_refs", "protected_literals"}),
                evidence_refs=refs,
                protected_literals=literals,
            )
        )
    if problems:
        raise Stop(problems[0]["code"])
    return IR(units=units)
