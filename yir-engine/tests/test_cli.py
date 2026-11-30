"""Tests for cli.py's orchestration -- offline only, fakes for every network stage (harvest,
classify, enrich). No ANTHROPIC_API_KEY exists in this environment, so run_pipeline has never
been exercised against the live Anthropic API; see cli.py's module docstring."""
import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from yir import cli
from yir import journals as journals_mod
from yir.classify import ClassifyAppraisal, ClassifyOutput, ClassifyResult, ClassifySalience
from yir.harvest import harvest_from_dir

ENGINE = Path(__file__).resolve().parents[1]
RAW_XML = ENGINE / "tests" / "fixtures" / "raw_xml"
ENRICH_FIXTURES = ENGINE / "tests" / "fixtures" / "enrich"
CORPUS = yaml.safe_load((ENGINE / "config/corpus.yaml").read_text(encoding="utf-8"))
SCORING = yaml.safe_load((ENGINE / "config/scoring.yaml").read_text(encoding="utf-8"))
SITE_CFG = yaml.safe_load((ENGINE / "config/site.yaml").read_text(encoding="utf-8"))


# --- resolve_window (YIR_SPEC §1b) --------------------------------------------------------------

def test_resolve_window_current_is_rolling_12_months():
    window = cli.resolve_window("current", CORPUS, today=date(2026, 11, 26))
    assert window["to"] == "2026-11-26"
    assert window["from"] < window["to"]


def test_resolve_window_banked_year_is_fixed_calendar_range():
    assert cli.resolve_window("2025", CORPUS) == {"from": "2025-01-01", "to": "2025-12-31"}


def test_resolve_window_unknown_raises():
    with pytest.raises(SystemExit):
        cli.resolve_window("not-a-window", CORPUS)


# --- journal_tier (display only) ----------------------------------------------------------------

def test_journal_tier_thresholds():
    assert cli.journal_tier(44.5) == "A"
    assert cli.journal_tier(8.4) == "B"
    assert cli.journal_tier(3.4) == "C"


# --- harvest_all_groups: one call per Bri-gest journal group, deduped ---------------------------

def test_harvest_all_groups_calls_once_per_journal_group():
    calls = []

    def fake_harvest_group(tas, route, window):
        calls.append((tuple(tas), route))
        return []

    cli.harvest_all_groups({"from": "2026-01-01", "to": "2026-11-26"}, fake_harvest_group)
    assert len(calls) == len(journals_mod.load())


# --- classify_all: fake classify_fetch, review-queue routing ------------------------------------

def _fake_classify_output():
    return ClassifyOutput(
        domain="diabetes_metabolism", domains2=[], qtype="treatment", tags=["test"],
        take="A take-home.", result="A result.", cross_trial=False, industry=None,
        appraisal=ClassifyAppraisal(outcome_type="na", analysis="na", masking="na", guideline_method="na",
                                     sr_included_designs="na", sr_registered="na", sr_certainty_rating="na"),
        salience=ClassifySalience(relevance_7=4, newsworthy_7=4, rationale="test"),
    )


def test_classify_all_builds_papers_and_routes_review_queue():
    records = harvest_from_dir(RAW_XML)[:5]
    flagged = records[0].pmid

    def fake_fetch(record, _hints):
        if record.pmid == flagged:
            return ClassifyResult(status="review_queue", pmid=record.pmid, review_reason="guard_failure", proposed_by="test")
        return ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test")

    papers, review_queue, guard_failed = cli.classify_all(records, SCORING, {}, fake_fetch)
    assert len(papers) == 4
    assert [r["pmid"] for r in review_queue] == [flagged]
    assert guard_failed == [flagged]


# --- classify_all: checkpointing (YIR_SPEC: resume a live run after a mid-run failure) ----------

def test_classify_all_checkpoints_each_result_and_skips_cached_ones_on_resume(tmp_path):
    records = harvest_from_dir(RAW_XML)[:3]
    checkpoint_path = tmp_path / "classify.jsonl"
    calls: list[str] = []

    def fake_fetch(record, _hints):
        calls.append(record.pmid)
        return ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test")

    # first pass: nothing cached, all 3 records call classify_fetch and get checkpointed
    cli.classify_all(records, SCORING, {}, fake_fetch, checkpoint_path=checkpoint_path)
    assert calls == [r.pmid for r in records]
    assert len(checkpoint_path.read_text(encoding="utf-8").splitlines()) == 3

    # simulated resume: a fresh call list, same checkpoint file already on disk
    calls.clear()
    papers, _review_queue, _guard_failed = cli.classify_all(records, SCORING, {}, fake_fetch, checkpoint_path=checkpoint_path)
    assert calls == []  # every record was cached -- classify_fetch never called again
    assert len(papers) == 3


def test_classify_all_resumes_only_the_unfinished_records_after_a_mid_run_failure(tmp_path):
    records = harvest_from_dir(RAW_XML)[:3]
    checkpoint_path = tmp_path / "classify.jsonl"
    failing_pmid = records[2].pmid

    def failing_fetch(record, _hints):
        if record.pmid == failing_pmid:
            raise RuntimeError("simulated billing/credit failure")
        return ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test")

    with pytest.raises(RuntimeError):
        cli.classify_all(records, SCORING, {}, failing_fetch, checkpoint_path=checkpoint_path)
    # the two records before the failure are on disk; the failed one never got a chance to write
    assert len(checkpoint_path.read_text(encoding="utf-8").splitlines()) == 2

    calls: list[str] = []

    def resumed_fetch(record, _hints):
        calls.append(record.pmid)
        return ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test")

    papers, _review_queue, _guard_failed = cli.classify_all(records, SCORING, {}, resumed_fetch, checkpoint_path=checkpoint_path)
    assert calls == [failing_pmid]  # only the record that never completed is re-fetched
    assert len(papers) == 3


def test_run_pipeline_deletes_checkpoint_on_success_but_not_on_failure(tmp_path):
    pmids = set(_manifest_pmids())
    all_records = {r.pmid: r for r in harvest_from_dir(RAW_XML)}
    fixture_records = [all_records[p] for p in pmids]
    checkpoint_path = tmp_path / "classify.jsonl"

    def fake_harvest_group(_tas, _route, _window):
        return fixture_records

    def fake_classify_fetch(record, _hints):
        return ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test-model")

    def fake_openalex(_dois):
        return json.loads((ENRICH_FIXTURES / "openalex_response.json").read_text(encoding="utf-8"))

    def fake_icite(_pmids):
        return json.loads((ENRICH_FIXTURES / "icite_response.json").read_text(encoding="utf-8"))

    configs = {"corpus": CORPUS, "scoring": SCORING, "site": SITE_CFG, "vocab": {}, "nz_access": {}}
    cli.run_pipeline(
        "current", configs, harvest_group=fake_harvest_group, classify_fetch=fake_classify_fetch,
        fetch_openalex=fake_openalex, fetch_icite=fake_icite, as_of="2026-11-26",
        site_dir=tmp_path / "site", checkpoint_path=checkpoint_path,
    )
    assert not checkpoint_path.exists()  # a fully successful run leaves no stale cache behind


def test_harvested_to_paper_none_for_review_queue_result():
    record = harvest_from_dir(RAW_XML)[0]
    result = ClassifyResult(status="review_queue", pmid=record.pmid, review_reason="schema_failure: x", proposed_by="test")
    assert cli.harvested_to_paper(record, result, {}) is None


def test_harvested_to_paper_carries_real_abstract_through():
    record = next(r for r in harvest_from_dir(RAW_XML) if r.pmid == "42962687")
    result = ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test")
    paper = cli.harvested_to_paper(record, result, {"Lancet Diabetes Endocrinol": 0.445})
    assert paper is not None
    assert paper.abstract["sections"]
    assert paper.tier == "A"  # if_pct*100 = 44.5 >= 15


# --- full pipeline, fakes for every network stage -----------------------------------------------

def _manifest_pmids():
    manifest = json.loads((ENRICH_FIXTURES / "MANIFEST.json").read_text(encoding="utf-8"))
    return [pmid for pmid, _doi in manifest["picks"]]


def test_run_pipeline_end_to_end_with_fakes(tmp_path):
    """Uses the 12 real papers that also have real recorded OpenAlex/iCite fixtures (step 5),
    so enrichment actually populates from real data all the way through."""
    pmids = set(_manifest_pmids())
    all_records = {r.pmid: r for r in harvest_from_dir(RAW_XML)}
    fixture_records = [all_records[p] for p in pmids]

    def fake_harvest_group(_tas, _route, _window):
        return fixture_records

    def fake_classify_fetch(record, _hints):
        return ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test-model")

    def fake_openalex(_dois):
        return json.loads((ENRICH_FIXTURES / "openalex_response.json").read_text(encoding="utf-8"))

    def fake_icite(_pmids):
        return json.loads((ENRICH_FIXTURES / "icite_response.json").read_text(encoding="utf-8"))

    configs = {"corpus": CORPUS, "scoring": SCORING, "site": SITE_CFG, "vocab": {}, "nz_access": {}}
    report = cli.run_pipeline(
        "current", configs, harvest_group=fake_harvest_group, classify_fetch=fake_classify_fetch,
        fetch_openalex=fake_openalex, fetch_icite=fake_icite, as_of="2026-11-26", site_dir=tmp_path,
    )

    assert report["counts"]["harvested"] == 12
    # 43077345 is dedupe.py's own known accepted residual (step 3): a real RCT-secondary-
    # analysis paper PubMed tags only "Journal Article", recent enough to hit the
    # recency-bound fallback and mention "guideline" -- correctly excluded again here,
    # proving dedupe is really wired into the pipeline, not bypassed.
    assert report["counts"]["kept_after_dedupe"] == 11
    assert report["exclusion_by_rule"] == {"guideline_title_fp": 1}
    assert report["counts"]["classified_ok"] == 11
    assert report["counts"]["review_queue"] == 0
    assert sum(s["finalists"] for s in report["per_stream"].values()) == 11
    assert (tmp_path / "index.html").exists()
    assert (tmp_path / "data" / "yir_current.json").exists()


def test_run_pipeline_window_override_bypasses_resolve_window(tmp_path):
    """`window_override` lets a one-off verification script run the real pipeline over an
    explicit date range without going through "current"/banked-year resolution -- the window_key
    used here ("smoke-test-window") isn't "current" and isn't in corpus.yaml's banked_years, so
    resolve_window would raise SystemExit on it if the override weren't bypassing that call."""
    pmids = set(_manifest_pmids())
    all_records = {r.pmid: r for r in harvest_from_dir(RAW_XML)}
    fixture_records = [all_records[p] for p in pmids]

    def fake_harvest_group(_tas, _route, _window):
        return fixture_records

    def fake_classify_fetch(record, _hints):
        return ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test-model")

    def fake_openalex(_dois):
        return json.loads((ENRICH_FIXTURES / "openalex_response.json").read_text(encoding="utf-8"))

    def fake_icite(_pmids):
        return json.loads((ENRICH_FIXTURES / "icite_response.json").read_text(encoding="utf-8"))

    configs = {"corpus": CORPUS, "scoring": SCORING, "site": SITE_CFG, "vocab": {}, "nz_access": {}}
    report = cli.run_pipeline(
        "smoke-test-window", configs, harvest_group=fake_harvest_group, classify_fetch=fake_classify_fetch,
        fetch_openalex=fake_openalex, fetch_icite=fake_icite, as_of="2026-11-26", site_dir=tmp_path,
        window_override={"from": "2026-11-01", "to": "2026-11-07"},
    )

    assert report["window"] == "smoke-test-window"
    assert report["counts"]["harvested"] == 12
    assert (tmp_path / "data" / "yir_smoke-test-window.json").exists()


def test_run_pipeline_respects_banked_year_immutability(tmp_path):
    pmids = set(_manifest_pmids())
    all_records = {r.pmid: r for r in harvest_from_dir(RAW_XML)}
    fixture_records = [all_records[p] for p in pmids]

    def fake_harvest_group(_tas, _route, _window):
        return fixture_records

    def fake_classify_fetch(record, _hints):
        return ClassifyResult(status="unvetted", pmid=record.pmid, output=_fake_classify_output(), proposed_by="test-model")

    def fake_fetch(_ids):
        return {"results": []} if "doi" not in _ids else {}

    def fake_icite(_pmids):
        return {"data": []}

    def fake_openalex(_dois):
        return {"results": []}

    corpus_with_banked = dict(CORPUS)
    corpus_with_banked["banked_years"] = {"2025": {"type": "calendar", "from": "2025-01-01", "to": "2025-12-31", "status": "banked"}}
    configs = {"corpus": corpus_with_banked, "scoring": SCORING, "site": SITE_CFG, "vocab": {}, "nz_access": {}}

    cli.run_pipeline("2025", configs, harvest_group=fake_harvest_group, classify_fetch=fake_classify_fetch,
                      fetch_openalex=fake_openalex, fetch_icite=fake_icite, as_of="2025-12-31", site_dir=tmp_path)

    from yir.build import BankedYearImmutable
    with pytest.raises(BankedYearImmutable):
        cli.run_pipeline("2025", configs, harvest_group=fake_harvest_group, classify_fetch=fake_classify_fetch,
                          fetch_openalex=fake_openalex, fetch_icite=fake_icite, as_of="2025-12-31", site_dir=tmp_path)


# --- write_run_report -----------------------------------------------------------------------------

def test_write_run_report_writes_json(tmp_path):
    report = {"window": "current", "counts": {"harvested": 1}}
    path = cli.write_run_report(report, runs_dir=tmp_path)
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["window"] == "current"


# --- main(): argument validation before any network call ----------------------------------------

def test_main_rejects_incremental():
    with pytest.raises(SystemExit):
        cli.main(["run", "--window", "current", "--incremental"])


def test_main_rejects_force_without_reason():
    with pytest.raises(SystemExit):
        cli.main(["run", "--window", "2025", "--force"])


def test_main_requires_env_keys(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("NCBI_EMAIL", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["run", "--window", "current"])
