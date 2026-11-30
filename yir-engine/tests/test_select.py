import json
from pathlib import Path

import yaml

from yir import journals as journals_mod
from yir import select
from yir.models import Appraisal, Salience, from_pilot

ENGINE = Path(__file__).resolve().parents[1]
CORPUS = yaml.safe_load((ENGINE / "config/corpus.yaml").read_text(encoding="utf-8"))
SCORING = yaml.safe_load((ENGINE / "config/scoring.yaml").read_text(encoding="utf-8"))
PILOT = json.loads((ENGINE / "tests/fixtures/pilot_83.json").read_text(encoding="utf-8"))
APPRAISAL_10 = json.loads((ENGINE / "tests/fixtures/appraisal_10.json").read_text(encoding="utf-8"))


# --- apply_journal_caps: lesson 12 ------------------------------------------------------------

def test_journal_cap_skips_and_backfills_in_rank_order():
    """YIR_SPEC lesson 12: Front Endocrinol holds 30 of the Stage 1 top 100 -> final list has
    exactly 15 from Front Endocrinol, the next 15 eligible papers fill the gap in rank order,
    and the 15 displaced papers appear in the skip report."""
    ranked = []
    journal_of = {}
    for i in range(30):  # ranks 1-30: Front Endocrinol
        pmid = f"fe{i}"
        ranked.append(pmid)
        journal_of[pmid] = "Front Endocrinol (Lausanne)"
    for i in range(100):  # ranks 31-130: other journals (enough left after the 15 FE skips to still fill top_n=100)
        pmid = f"other{i}"
        ranked.append(pmid)
        journal_of[pmid] = "Diabetes Care"

    kept, skipped = select.apply_journal_caps(ranked, journal_of, top_n=100, journal_caps={"Front Endocrinol (Lausanne)": 15})

    fe_kept = [p for p in kept if journal_of[p] == "Front Endocrinol (Lausanne)"]
    assert len(fe_kept) == 15
    assert fe_kept == [f"fe{i}" for i in range(15)]  # the top-ranked 15, not an arbitrary 15
    assert len(kept) == 100
    assert len(skipped) == 15
    assert {s["pmid"] for s in skipped} == {f"fe{i}" for i in range(15, 30)}
    assert all(s["journal"] == "Front Endocrinol (Lausanne)" for s in skipped)
    # the 15 displaced slots are filled by the next 15 eligible (ranks 31-45), in order
    assert kept[15:30] == [f"other{i}" for i in range(15)]


def test_journal_cap_noop_when_under_cap():
    ranked = ["a", "b", "c"]
    journal_of = {"a": "X", "b": "X", "c": "Y"}
    kept, skipped = select.apply_journal_caps(ranked, journal_of, top_n=100, journal_caps={"X": 15})
    assert kept == ranked
    assert skipped == []


# --- boundary_report ----------------------------------------------------------------------------

def test_boundary_report_covers_exactly_the_configured_range():
    ranked = [f"p{i}" for i in range(1, 151)]
    report = select.boundary_report(ranked, [90, 120])
    assert [r["stage1_rank"] for r in report] == list(range(90, 121))
    assert report[0]["pmid"] == "p90"
    assert report[-1]["pmid"] == "p120"


# --- calibration_sample: deterministic, seeded --------------------------------------------------

def test_calibration_sample_is_deterministic():
    pmids = [f"p{i}" for i in range(500)]
    a = select.calibration_sample(pmids, 25, seed=20261126)
    b = select.calibration_sample(pmids, 25, seed=20261126)
    assert a == b
    assert len(a) == 25


def test_calibration_sample_smaller_than_pool_returns_everything():
    pmids = ["a", "b", "c"]
    assert select.calibration_sample(pmids, 25, seed=1) == {"a", "b", "c"}


# --- triage_queue: each of the five criteria -----------------------------------------------------

def _paper_with_salience(pmid, relevance_7, newsworthy_7):
    from yir.models import Paper
    return Paper.model_validate({
        "pmid": pmid, "doi": "10.1000/x", "title": "t", "journal": "J", "tier": "A",
        "epub": "2026-01-01", "design": "RCT", "dclass": "rct", "domain": "diabetes_metabolism",
        "qtype": "treatment", "take": "t", "result": "r",
        "salience": {"relevance_7": relevance_7, "newsworthy_7": newsworthy_7},
    })


def test_triage_top20_contender():
    rows = [{"pmid": "11111111"}]
    bands = {"11111111": {"rank": 15, "rank_lo": 10, "rank_hi": 25, "p_topN": 0.9}}
    papers = {"11111111": _paper_with_salience("11111111", 2, 2)}
    q = select.triage_queue(rows, bands, papers, top_n=100, boundary_bounds=[90, 120],
                             calibration_pmids=set(), guard_failed_pmids=set())
    assert q[0]["reasons"] == ["top20_contender"]


def test_triage_crosses_boundary():
    rows = [{"pmid": "11111111"}]
    bands = {"11111111": {"rank": 95, "rank_lo": 85, "rank_hi": 105, "p_topN": 0.3}}
    papers = {"11111111": _paper_with_salience("11111111", 2, 2)}
    q = select.triage_queue(rows, bands, papers, top_n=100, boundary_bounds=[90, 120],
                             calibration_pmids=set(), guard_failed_pmids=set())
    assert "crosses_boundary" in q[0]["reasons"]


def test_triage_high_salience():
    rows = [{"pmid": "11111111"}]
    bands = {"11111111": {"rank": 200, "rank_lo": 190, "rank_hi": 210, "p_topN": 0.0}}
    papers = {"11111111": _paper_with_salience("11111111", 6, 2)}
    q = select.triage_queue(rows, bands, papers, top_n=100, boundary_bounds=[90, 120],
                             calibration_pmids=set(), guard_failed_pmids=set())
    assert q[0]["reasons"] == ["high_salience"]


def test_triage_calibration_and_guard_failure():
    rows = [{"pmid": "11111111"}, {"pmid": "22222222"}]
    bands = {pmid: {"rank": 300, "rank_lo": 290, "rank_hi": 310, "p_topN": 0.0} for pmid in ("11111111", "22222222")}
    papers = {pmid: _paper_with_salience(pmid, 1, 1) for pmid in ("11111111", "22222222")}
    q = select.triage_queue(rows, bands, papers, top_n=100, boundary_bounds=[90, 120],
                             calibration_pmids={"11111111"}, guard_failed_pmids={"22222222"})
    by_pmid = {r["pmid"]: r for r in q}
    assert by_pmid["11111111"]["reasons"] == ["calibration_sample"]
    assert by_pmid["22222222"]["reasons"] == ["guard_failure"]


def test_triage_queue_excludes_papers_matching_no_criterion():
    rows = [{"pmid": "11111111"}]
    bands = {"11111111": {"rank": 300, "rank_lo": 290, "rank_hi": 310, "p_topN": 0.0}}
    papers = {"11111111": _paper_with_salience("11111111", 1, 1)}
    q = select.triage_queue(rows, bands, papers, top_n=100, boundary_bounds=[90, 120],
                             calibration_pmids=set(), guard_failed_pmids=set())
    assert q == []


# --- stage1_select: integration on the 10 hand-filled pilot papers -----------------------------

def _hand_filled_papers():
    pilot = {r["pmid"]: r for r in PILOT["papers"]}
    jpct = journals_mod.if_percentiles(journals_mod.load())
    papers = []
    for pmid, f in APPRAISAL_10["papers"].items():
        p = from_pilot(pilot[pmid])
        p.appraisal = Appraisal(**f["appraisal"])
        p.salience = Salience(**f["salience"], proposed_by="test fixture")
        p.attention.journal_pct = round(jpct[p.journal], 4)
        papers.append(p)
    return papers


def test_stage1_select_runs_end_to_end_on_hand_filled_papers():
    papers = _hand_filled_papers()
    dm_papers = [p for p in papers if p.domain in CORPUS["streams"]["diabetes_metabolism"]]
    assert len(dm_papers) == 7  # sanity on the fixture itself

    result = select.stage1_select(dm_papers, SCORING, CORPUS, APPRAISAL_10["as_of"])
    assert len(result["finalist_pmids"]) == 7  # pool smaller than top_n_per_stream -> all kept
    assert result["skipped_for_cap"] == []  # no journal anywhere near its cap at this scale
    assert result["boundary_report"] == []  # pool smaller than the boundary window
    assert all(r["rank"] >= 1 for r in result["stage1_bands"].values())


def test_stage1_select_finalists_are_a_subset_of_input():
    papers = _hand_filled_papers()
    result = select.stage1_select(papers, SCORING, CORPUS, APPRAISAL_10["as_of"])
    assert set(result["finalist_pmids"]) <= {p.pmid for p in papers}


# --- stage2_enrich_and_rerank: real recorded OpenAlex/iCite fixtures ---------------------------

def _synthetic_scoreable_papers_from_enrich_fixtures():
    """The 12 enrich-fixture papers don't have hand-filled appraisal/salience (they're outside
    the 10-paper checkpoint set) -- synthesize plausible values so score_all() can run. This
    tests enrichment wiring, not scoring correctness (score.py is already accepted/tested)."""
    pilot = {r["pmid"]: r for r in PILOT["papers"]}
    manifest = json.loads((ENGINE / "tests/fixtures/enrich/MANIFEST.json").read_text(encoding="utf-8"))
    jpct = journals_mod.if_percentiles(journals_mod.load())
    papers = []
    for pmid, _doi in manifest["picks"]:
        p = from_pilot(pilot[pmid])
        p.appraisal = Appraisal(outcome_type="na", analysis="na", masking="na",
                                 guideline_method="na", sr_included_designs="na", sr_registered="na",
                                 sr_certainty_rating="na")
        p.salience = Salience(relevance_7=4, newsworthy_7=4, proposed_by="test fixture")
        p.attention.journal_pct = round(jpct.get(p.journal, 0.5), 4)
        papers.append(p)
    return papers


def _fake_fetch(fixture_name):
    def fetch(_ids):
        return json.loads((ENGINE / "tests/fixtures/enrich" / fixture_name).read_text(encoding="utf-8"))
    return fetch


def test_stage2_enrich_and_rerank_populates_attention_from_real_fixtures():
    papers = _synthetic_scoreable_papers_from_enrich_fixtures()
    journal_pct_of = {p.journal: p.attention.journal_pct for p in papers}

    result = select.stage2_enrich_and_rerank(
        papers, SCORING, as_of="2026-11-26",
        fetch_openalex=_fake_fetch("openalex_response.json"), fetch_icite=_fake_fetch("icite_response.json"),
        journal_pct_of=journal_pct_of,
    )

    assert len(result["papers"]) == 12
    assert all(p.attention.cites is not None for p in result["papers"])
    assert all(p.attention.cites_pct_cohort is not None for p in result["papers"])
    assert len(result["stage2_rows"]) == 12
    assert "effective_importance" in result["sensitivity"]


def test_stage2_attention_reflects_real_citation_signal():
    """42744915 (Diabetologia) and 42814954 (NEJM) are tied for the most OpenAlex citations
    (17) among the 12 recorded papers -- both must come out tied for the highest
    cites_pct_cohort (K), directly reflecting that real signal. (The blended A score needn't
    put either at the top overall: A = lambda*K + (1-lambda)*J, and at this age the journal
    prior J still dominates -- that's the formula working as specified, YIR_SPEC lesson 7,
    not tested here.)"""
    papers = _synthetic_scoreable_papers_from_enrich_fixtures()
    journal_pct_of = {p.journal: p.attention.journal_pct for p in papers}
    result = select.stage2_enrich_and_rerank(
        papers, SCORING, as_of="2026-11-26",
        fetch_openalex=_fake_fetch("openalex_response.json"), fetch_icite=_fake_fetch("icite_response.json"),
        journal_pct_of=journal_pct_of,
    )
    cites_pct = {p.pmid: p.attention.cites_pct_cohort for p in result["papers"]}
    top_value = max(cites_pct.values())
    top_pmids = {pmid for pmid, v in cites_pct.items() if v == top_value}
    assert top_pmids == {"42744915", "42814954"}
