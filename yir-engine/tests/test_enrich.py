"""Tests for enrich.py against real recorded OpenAlex/iCite responses
(tests/fixtures/enrich/, from scripts/record_enrich_fixtures.py -- a live run, not a test).
Live fetch functions are never exercised here, per CLAUDE.md."""
import json
from pathlib import Path

from yir import enrich

ENGINE = Path(__file__).resolve().parents[1]
ENRICH_FIXTURES = ENGINE / "tests" / "fixtures" / "enrich"

OUR_DOIS = {
    "42962687": "10.1016/S2213-8587(26)00232-9",
    "42815506": "10.1016/S0140-6736(26)01865-9",
    "42744915": "10.1007/s00125-026-06840-0",
}


def _openalex():
    return enrich.parse_openalex_response(json.loads((ENRICH_FIXTURES / "openalex_response.json").read_text(encoding="utf-8")))


def _icite():
    return enrich.parse_icite_response(json.loads((ENRICH_FIXTURES / "icite_response.json").read_text(encoding="utf-8")))


# --- OpenAlex parsing -------------------------------------------------------------------------

def test_parses_all_recorded_results():
    oa = _openalex()
    assert len(oa) == 12


def test_doi_normalisation_matches_our_pubmed_cased_doi():
    """OpenAlex returns DOIs lower-cased -- a naive exact-string lookup with our PubMed-cased
    DOI would silently miss every record."""
    oa = _openalex()
    our_doi = OUR_DOIS["42815506"]
    assert our_doi not in oa  # the bug this guards against
    assert enrich.normalise_doi(our_doi) in oa


def test_licence_from_primary_location_cc_by():
    oa = _openalex()
    rec = oa[enrich.normalise_doi(OUR_DOIS["42744915"])]
    assert rec.license == "cc-by"
    assert rec.oa_status == "hybrid"


def test_closed_record_has_no_licence():
    oa = _openalex()
    rec = oa[enrich.normalise_doi(OUR_DOIS["42962687"])]
    assert rec.oa_status == "closed"
    assert rec.license is None


# --- iCite parsing ----------------------------------------------------------------------------

def test_parses_all_recorded_icite_records():
    ic = _icite()
    assert len(ic) == 12


def test_rcr_present_and_marked_provisional_for_recent_paper():
    ic = _icite()
    rec = ic["42744915"]
    assert rec.rcr is not None
    assert rec.rcr_provisional is True  # YIR_SPEC §3: "treat RCR under 12 months as provisional"


def test_rcr_null_for_most_very_recent_papers():
    """Real finding: iCite doesn't always populate RCR even for papers with some citations --
    enrich.py must tolerate this, not assume RCR always exists."""
    ic = _icite()
    rec = ic["42962687"]
    assert rec.rcr is None
    assert rec.citation_count == 0


# --- percentile_rank ----------------------------------------------------------------------------

def test_percentile_rank_orders_low_to_high():
    pct = enrich.percentile_rank({"a": 0, "b": 5, "c": 10})
    assert pct["a"] < pct["b"] < pct["c"]
    assert pct["c"] == 1.0


def test_percentile_rank_ties_share_mid_rank():
    pct = enrich.percentile_rank({"a": 5, "b": 5, "c": 10})
    assert pct["a"] == pct["b"]
    assert pct["a"] < pct["c"]


# --- SJR / journal prior fallback --------------------------------------------------------------

def test_sjr_percentiles_now_populated_from_real_scimago_data():
    """config/journals_sjr.csv was derived (scripts/build_journals_sjr.py) from Brian's own
    SCImago 2025 Medicine export on 30 Nov 2026 -- 31 of the 32 Bri-gest journals resolved.
    "Endocrinology" (the journal) isn't in that export (its primary SCImago subject area is
    Biochemistry/Genetics/Molecular Biology, not Medicine) and correctly has no entry here --
    journal_prior() falls back to the IF-percentile method for it."""
    sjr = enrich.load_sjr_percentiles()
    assert len(sjr) == 31
    assert "Endocrinology" not in sjr
    assert 0 < sjr["Diabetes Care"] <= 1
    assert sjr["Lancet Diabetes Endocrinol"] == 1.0  # top of its SCImago category in this export


def test_journal_prior_falls_back_to_if_percentile_when_sjr_missing():
    j, source = enrich.journal_prior("Diabetes Care", sjr_percentiles={}, if_percentiles={"Diabetes Care": 0.42})
    assert j == 0.42
    assert source == "if_percentile_within_brigest"


def test_journal_prior_prefers_sjr_when_present():
    j, source = enrich.journal_prior(
        "Diabetes Care", sjr_percentiles={"Diabetes Care": 0.9}, if_percentiles={"Diabetes Care": 0.42},
    )
    assert j == 0.9
    assert source == "sjr_category_percentile"


def test_journal_prior_unavailable_when_neither_source_has_it():
    j, source = enrich.journal_prior("Unknown Journal", sjr_percentiles={}, if_percentiles={})
    assert j is None
    assert source == "unavailable"


# --- select_K: citation percentile, switching to RCR at >=12 months (YIR_SPEC §6.3) -----------

def test_select_k_uses_citation_percentile_when_young():
    assert enrich.select_K(cites_pct=0.6, rcr_pct=0.9, months_since_epub=3) == 0.6


def test_select_k_switches_to_rcr_at_12_months_when_rcr_exists():
    assert enrich.select_K(cites_pct=0.6, rcr_pct=0.9, months_since_epub=12) == 0.9


def test_select_k_stays_on_citations_past_12_months_if_rcr_missing():
    assert enrich.select_K(cites_pct=0.6, rcr_pct=None, months_since_epub=18) == 0.6


def test_select_k_none_when_neither_available():
    assert enrich.select_K(cites_pct=None, rcr_pct=None, months_since_epub=18) is None


# --- build_attention_fields end-to-end, real recorded enrichment -------------------------------

def test_build_attention_fields_young_paper_uses_citation_percentile():
    oa = _openalex()
    ic = _icite()
    rec = oa[enrich.normalise_doi(OUR_DOIS["42962687"])]
    icite_rec = ic["42962687"]
    fields = enrich.build_attention_fields(
        epub="2026-10-30", as_of="2026-11-26", journal_pct=0.8,
        openalex=rec, icite=icite_rec, cites_pct_cohort=0.5, rcr_pct_cohort=0.9,
    )
    assert fields["journal_pct"] == 0.8
    assert fields["cites"] == 2  # from OpenAlex, preferred over iCite's citation_count
    assert fields["cites_pct_cohort"] == 0.5  # young paper, RCR not switched in
    assert fields["rcr"] is None
    assert fields["fetched_at"]


def test_build_attention_fields_falls_back_to_icite_cites_when_no_openalex():
    fields = enrich.build_attention_fields(
        epub="2025-10-01", as_of="2026-11-26", journal_pct=0.5,  # >=12 months before as_of
        openalex=None, icite=_icite()["42744915"], cites_pct_cohort=0.5, rcr_pct_cohort=0.95,
    )
    assert fields["cites"] == 11
    assert fields["cites_pct_cohort"] == 0.95  # >=12 months, RCR exists -> switched
    assert fields["rcr"] is not None
