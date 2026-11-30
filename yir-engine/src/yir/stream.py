"""Stream assignment: diabetes_metabolism vs endocrinology, by primary domain, with the GDM
tag-based reroute (YIR_SPEC §1a, confirmed decision 26 Nov 2026; §8 lesson 10).

A paper never appears in both streams -- `assign_stream` is a pure function of (domain, tags),
and `assign_streams` is the only place that mutates `Paper.stream`.
"""
from __future__ import annotations

from yir.models import Paper

Stream = str  # "diabetes_metabolism" | "endocrinology"


def assign_stream(domain: str, tags: list[str], corpus_cfg: dict) -> Stream:
    """`domain` decides the stream, except pregnancy_endocrinology: GDM / pre-existing-diabetes-
    in-pregnancy papers reroute to diabetes_metabolism by tag (obesity/lipids are already direct
    diabetes_metabolism domains, not pregnancy_endocrinology, so they need no such reroute)."""
    streams = corpus_cfg["streams"]
    if domain in streams["diabetes_metabolism"]:
        return "diabetes_metabolism"
    if domain == "pregnancy_endocrinology":
        gdm_tags = [t.lower() for t in corpus_cfg["gdm_tags"]]
        haystack = " ".join(tags).lower()
        if any(gdm in haystack for gdm in gdm_tags):
            return "diabetes_metabolism"
    return "endocrinology"


def assign_streams(papers: list[Paper], corpus_cfg: dict) -> list[Paper]:
    out = []
    for p in papers:
        copy = p.model_copy(deep=True)
        copy.stream = assign_stream(p.domain, p.tags, corpus_cfg)
        out.append(copy)
    return out
