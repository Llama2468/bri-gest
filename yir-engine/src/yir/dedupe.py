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


def _journal_route(groups: list[dict]) -> dict[str, str]:
    return {j["ta"]: group["route"] for group in groups for j in group["journals"]}


def _pick_co_publication_survivor(records: list[Harvested], priority: dict[str, int]) -> Harvested:
    """Heuristic pending editorial sign-off: keep the highest-priority-journal version, earliest
    epub as tie-break. The pilot's three co-publication calls (e.g. "kept Diabetes Care version")
    were made by a human; this rule reproduces that outcome for the pilot set but should be
    reviewed, not treated as settled methodology."""
    return min(records, key=lambda r: (priority.get(r.journal_ta, 10_000), r.epub or "9999-99-99", r.pmid))


def dedupe(
    records: list[Harvested], window: dict, journal_groups: list[dict] | None = None,
) -> tuple[list[Harvested], list[Excluded]]:
    """`window` is the corpus.yaml window being harvested (e.g. the current rolling window or a
    banked calendar year, §1b) -- needed to decide whether a design-ineligible record could
    even have matched the live esearch's recency-bound title/abstract fallback (§2)."""
    groups = journal_groups if journal_groups is not None else journals_mod.load()
    priority = _journal_priority(groups)
    routes = _journal_route(groups)

    excluded: list[Excluded] = []

    # Co-publication first, across ALL records, before any design/pt/domain filtering. Society
    # consensus reports are sometimes co-published with incomplete PublicationType tags on the
    # duplicate copy (observed directly: two of three pilot duplicates lack the "Consensus
    # Statement" tag their survivor has) -- running dedup first means a duplicate is always
    # labelled `co_publication`, never misreported as e.g. `design_ineligible` depending on
    # which twin got the weaker metadata.
    by_title: dict[str, list[Harvested]] = {}
    for rec in records:
        by_title.setdefault(_normalise_title(rec.title), []).append(rec)

    co_pub_excluded_pmids: set[str] = set()
    for group in by_title.values():
        if len(group) < 2:
            continue
        survivor = _pick_co_publication_survivor(group, priority)
        for rec in group:
            if rec.pmid != survivor.pmid:
                co_pub_excluded_pmids.add(rec.pmid)
                excluded.append(Excluded(rec.pmid, rec.title, rec.journal_ta, "co_publication",
                                          f"Same title as kept PMID {survivor.pmid} ({survivor.journal_ta})"))

    kept: list[Harvested] = []
    for rec in records:
        if rec.pmid in co_pub_excluded_pmids:
            continue
        pt_reason = rules.excluded_pt_reason(rec.pub_types)
        if pt_reason:
            excluded.append(Excluded(rec.pmid, rec.title, rec.journal_ta, pt_reason,
                                      f"PublicationType: {', '.join(rec.pub_types)}"))
            continue
        design_reason = rules.design_exclusion_reason(rec, window)
        if design_reason:
            excluded.append(Excluded(rec.pmid, rec.title, rec.journal_ta, design_reason,
                                      f"PublicationType: {', '.join(rec.pub_types) or '(none)'}"))
            continue
        route = routes.get(rec.journal_ta)
        if route and not rules.domain_eligible(rec.mesh, route):
            major = ", ".join(m.term for m in rec.mesh if m.major) or "(none)"
            excluded.append(Excluded(rec.pmid, rec.title, rec.journal_ta, "off_domain",
                                      f"route={route}; major MeSH topics: {major}"))
            continue
        kept.append(rec)

    return kept, excluded
