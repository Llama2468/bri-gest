"""Select: two-stage top-100 selection per stream, journal caps, boundary report, triage queue
(YIR_SPEC §1a, §6.5, §8 lessons 10-12).

Stage 1 scores the whole per-stream candidate pool with A0 = J only (score.attention() already
falls back to journal_pct alone when attention.cites_pct_cohort is None -- pre-enrichment,
every candidate's is). Stage 2 enriches the top 100 only (enrich.py, one OpenAlex + one iCite
call), recomputes A with K, and re-ranks within the 100.

Enrichment fetchers are injected (same pattern as classify.classify_one's call_llm) so tests
never hit the network.
"""
from __future__ import annotations

from typing import Protocol

import numpy as np

from yir import enrich as enrich_mod
from yir import score as score_mod
from yir import sensitivity as sensitivity_mod
from yir.models import Paper


def stage1_rank(papers: list[Paper], scoring_cfg: dict, as_of: str) -> list[dict]:
    """score_all() rows, sorted by Score1 (composite with A0 = J) descending."""
    rows = score_mod.score_all(papers, scoring_cfg, as_of)
    rows.sort(key=lambda r: -r["composite"])
    return rows


def apply_journal_caps(
    ranked_pmids: list[str], journal_of: dict[str, str], top_n: int, journal_caps: dict[str, int],
) -> tuple[list[str], list[dict]]:
    """Walks the Stage 1 ranking in order; once a capped journal hits its limit, its further
    papers are skipped and the next eligible paper fills the gap in rank order (YIR_SPEC lesson
    12). Returns (kept pmids, up to top_n; skipped-for-report entries with their Stage 1 rank)."""
    counts: dict[str, int] = {}
    kept: list[str] = []
    skipped: list[dict] = []
    for rank, pmid in enumerate(ranked_pmids, start=1):
        if len(kept) >= top_n:
            break
        journal = journal_of[pmid]
        cap = journal_caps.get(journal)
        if cap is not None and counts.get(journal, 0) >= cap:
            skipped.append({"pmid": pmid, "journal": journal, "stage1_rank": rank})
            continue
        counts[journal] = counts.get(journal, 0) + 1
        kept.append(pmid)
    return kept, skipped


def boundary_report(ranked_pmids: list[str], bounds: list[int]) -> list[dict]:
    lo, hi = bounds
    return [{"pmid": pmid, "stage1_rank": i} for i, pmid in enumerate(ranked_pmids, start=1) if lo <= i <= hi]


def calibration_sample(pmids: list[str], n: int, seed: int) -> set[str]:
    """YIR_SPEC §6.5(d): a random calibration sample per stream, drawn once per year, seeded."""
    rng = np.random.default_rng(seed)
    if len(pmids) <= n:
        return set(pmids)
    idx = rng.choice(len(pmids), size=n, replace=False)
    ordered = sorted(pmids)  # stable, deterministic order before sampling
    return {ordered[i] for i in idx}


def triage_queue(
    stage1_rows: list[dict], stage1_bands: dict[str, dict], papers_by_pmid: dict[str, Paper],
    *, top_n: int, boundary_bounds: list[int], calibration_pmids: set[str], guard_failed_pmids: set[str],
) -> list[dict]:
    """YIR_SPEC §6.5: a paper enters the review queue if (a) Stage 1 rank_lo<=20, (b) its band
    crosses the top_n boundary, (c) relevance_7>=6 or newsworthy_7>=6, (d) it's in the seeded
    calibration sample, or (e) a schema guard failed (classify.py; passed in by the caller)."""
    lo_bound, hi_bound = boundary_bounds
    queue = []
    for row in stage1_rows:
        pmid = row["pmid"]
        band = stage1_bands[pmid]
        reasons = []
        if band["rank_lo"] <= 20:
            reasons.append("top20_contender")
        if band["rank_lo"] <= hi_bound and band["rank_hi"] >= lo_bound:
            reasons.append("crosses_boundary")
        salience = papers_by_pmid[pmid].salience
        if salience and (salience.relevance_7 >= 6 or salience.newsworthy_7 >= 6):
            reasons.append("high_salience")
        if pmid in calibration_pmids:
            reasons.append("calibration_sample")
        if pmid in guard_failed_pmids:
            reasons.append("guard_failure")
        if reasons:
            queue.append({"pmid": pmid, "stage1_rank": band["rank"], "reasons": reasons})
    return queue


def stage1_select(
    papers: list[Paper], scoring_cfg: dict, corpus_cfg: dict, as_of: str, *, guard_failed_pmids: set[str] | None = None,
) -> dict:
    """Full Stage 1 for one already-streamed set of papers (one stream's whole candidate pool).
    Returns finalist pmids (post-cap top 100), the skipped-for-cap list, the boundary report,
    and the triage queue -- everything needed before any enrichment call."""
    rows = stage1_rank(papers, scoring_cfg, as_of)
    ranked_pmids = [r["pmid"] for r in rows]
    journal_of = {p.pmid: p.journal for p in papers}
    papers_by_pmid = {p.pmid: p for p in papers}

    top_n = corpus_cfg["top_n_per_stream"]
    finalists, skipped = apply_journal_caps(ranked_pmids, journal_of, top_n, corpus_cfg["journal_caps"])
    boundary = boundary_report(ranked_pmids, corpus_cfg["boundary_report"])

    sens = sensitivity_mod.analyse(rows, scoring_cfg)
    bands = {r["pmid"]: r for r in sens["per_paper"]}

    triage_cfg = corpus_cfg.get("triage", {"calibration_sample_size": 25, "calibration_seed": 20261126})
    calibration = calibration_sample(ranked_pmids, triage_cfg["calibration_sample_size"], triage_cfg["calibration_seed"])
    queue = triage_queue(
        rows, bands, papers_by_pmid, top_n=top_n, boundary_bounds=corpus_cfg["boundary_report"],
        calibration_pmids=calibration, guard_failed_pmids=guard_failed_pmids or set(),
    )

    return {
        "finalist_pmids": finalists, "skipped_for_cap": skipped, "boundary_report": boundary,
        "triage_queue": queue, "stage1_rows": rows, "stage1_bands": bands,
    }


class EnrichmentFetch(Protocol):
    def __call__(self, ids: list[str]) -> dict: ...  # raw OpenAlex/iCite response


def stage2_enrich_and_rerank(
    finalists: list[Paper], scoring_cfg: dict, as_of: str,
    *, fetch_openalex: EnrichmentFetch, fetch_icite: EnrichmentFetch, journal_pct_of: dict[str, float],
) -> dict:
    """Stage 2: one OpenAlex call + one iCite call for the finalists only (YIR_SPEC §1a), then
    recompute A with K and re-rank within the 100. Enrichment fetchers are injected -- see the
    module docstring."""
    dois = [p.doi for p in finalists]
    pmids = [p.pmid for p in finalists]
    openalex = enrich_mod.parse_openalex_response(fetch_openalex(dois))
    icite = enrich_mod.parse_icite_response(fetch_icite(pmids))

    cites_by_pmid = {
        p.pmid: openalex[enrich_mod.normalise_doi(p.doi)].cites
        for p in finalists if enrich_mod.normalise_doi(p.doi) in openalex
    }
    cites_pct = enrich_mod.percentile_rank(cites_by_pmid) if cites_by_pmid else {}
    rcr_by_pmid = {pmid: rec.rcr for pmid, rec in icite.items() if rec.rcr is not None}
    rcr_pct = enrich_mod.percentile_rank(rcr_by_pmid) if rcr_by_pmid else {}

    enriched: list[Paper] = []
    for p in finalists:
        copy = p.model_copy(deep=True)
        oa = openalex.get(enrich_mod.normalise_doi(p.doi))
        ic = icite.get(p.pmid)
        fields = enrich_mod.build_attention_fields(
            epub=p.epub, as_of=as_of, journal_pct=journal_pct_of.get(p.journal),
            openalex=oa, icite=ic,
            cites_pct_cohort=cites_pct.get(p.pmid), rcr_pct_cohort=rcr_pct.get(p.pmid),
        )
        copy.attention = copy.attention.model_copy(update=fields)
        if oa is not None:
            copy.oa_status = oa.oa_status
        enriched.append(copy)

    rows = score_mod.score_all(enriched, scoring_cfg, as_of)
    rows.sort(key=lambda r: -r["composite"])
    sens = sensitivity_mod.analyse(rows, scoring_cfg)

    return {"papers": enriched, "stage2_rows": rows, "sensitivity": sens}
