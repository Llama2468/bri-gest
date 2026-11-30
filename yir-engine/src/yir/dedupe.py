"""Dedupe: publication-type exclusions, Mendelian-randomisation exclusion, and co-publication
merge (YIR_SPEC §3, §8 lessons 2 and 9).

Every exclusion carries a `rule_id` (yir-engine CLAUDE.md: "on a failure, the record goes to
the review queue; never silently fix it" -- the same bar applies to exclusions, which must be
traceable, not silent).
"""
from __future__ import annotations

import re

from yir import journals as journals_mod
from yir import rules
from yir.harvest import Harvested

_TITLE_NORM_RE = re.compile(r"[^a-z0-9 ]")


def _normalise_title(title: str) -> str:
    """Society consensus reports are co-published near-verbatim across two journals (pilot
    lesson: three ADA/EASD reports each appeared in both Diabetes Care and Diabetologia). An
    exact match after normalising case/punctuation/US-UK spelling catches these with no false-
    positive risk; deliberately not fuzzy-matched beyond that (guards before trust)."""
    t = _TITLE_NORM_RE.sub(" ", title.lower())
    t = re.sub(r"\bpaediatric\b", "pediatric", t)
    return re.sub(r"\s+", " ", t).strip()


class Excluded:
    def __init__(self, pmid: str, title: str, journal_ta: str, rule_id: str, detail: str = ""):
        self.pmid = pmid
        self.title = title
        self.journal_ta = journal_ta
        self.rule_id = rule_id
        self.detail = detail

    def as_dict(self) -> dict:
        return {"pmid": self.pmid, "title": self.title, "journal": self.journal_ta,
                "rule_id": self.rule_id, "detail": self.detail}


def _journal_priority(groups: list[dict]) -> dict[str, int]:
    """Lower is higher priority, in Bri-gest JOURNAL_GROUPS order (YIR_SPEC §2 table)."""
    priority: dict[str, int] = {}
    rank = 0
    for group in groups:
        for j in group["journals"]:
            priority[j["ta"]] = rank
            rank += 1
    return priority


def _pick_co_publication_survivor(records: list[Harvested], priority: dict[str, int]) -> Harvested:
    """Heuristic pending editorial sign-off: keep the highest-priority-journal version, earliest
    epub as tie-break. The pilot's three co-publication calls (e.g. "kept Diabetes Care version")
    were made by a human; this rule reproduces that outcome for the pilot set but should be
    reviewed, not treated as settled methodology."""
    return min(records, key=lambda r: (priority.get(r.journal_ta, 10_000), r.epub or "9999-99-99", r.pmid))


def dedupe(records: list[Harvested], journal_groups: list[dict] | None = None) -> tuple[list[Harvested], list[Excluded]]:
    groups = journal_groups if journal_groups is not None else journals_mod.load()
    priority = _journal_priority(groups)

    excluded: list[Excluded] = []
    survivors: list[Harvested] = []

    for rec in records:
        pt_reason = rules.excluded_pt_reason(rec.pub_types)
        if pt_reason:
            excluded.append(Excluded(rec.pmid, rec.title, rec.journal_ta, pt_reason,
                                      f"PublicationType: {', '.join(rec.pub_types)}"))
            continue
        if rules.is_mendelian_randomisation(rec):
            excluded.append(Excluded(rec.pmid, rec.title, rec.journal_ta, "mr_not_rct",
                                      "Mendelian-randomisation study matched by title/abstract/MeSH; "
                                      "no genuine RCT publication type (YIR_SPEC lesson 9)"))
            continue
        survivors.append(rec)

    # Co-publication: group remaining records by normalised title (pilot lesson 2).
    by_title: dict[str, list[Harvested]] = {}
    for rec in survivors:
        by_title.setdefault(_normalise_title(rec.title), []).append(rec)

    excluded_pmids: set[str] = set()
    for group in by_title.values():
        if len(group) < 2:
            continue
        survivor = _pick_co_publication_survivor(group, priority)
        for rec in group:
            if rec.pmid != survivor.pmid:
                excluded_pmids.add(rec.pmid)
                excluded.append(Excluded(rec.pmid, rec.title, rec.journal_ta, "co_publication",
                                          f"Same title as kept PMID {survivor.pmid} ({survivor.journal_ta})"))

    kept = [r for r in survivors if r.pmid not in excluded_pmids]
    return kept, excluded
