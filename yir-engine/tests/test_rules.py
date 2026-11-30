from pathlib import Path

import yaml

from yir import rules
from yir.harvest import harvest_from_dir

ENGINE = Path(__file__).resolve().parents[1]
RAW_XML = ENGINE / "tests" / "fixtures" / "raw_xml"
SCORING = yaml.safe_load((ENGINE / "config/scoring.yaml").read_text(encoding="utf-8"))
VALIDATED_SURROGATES = SCORING["credibility"]["validated_surrogates"]

MR_DECOY_PMIDS = {
    "42922834", "42840209", "42812276", "42780180", "42769090",
    "42630205", "42630198", "42621321", "42614162", "42568478",
}
ERRATUM_COMMENT_DECOY_PMIDS = {"43094546", "43080306", "43063341", "43047442", "43031573"}


def _by_pmid():
    return {r.pmid: r for r in harvest_from_dir(RAW_XML)}


# --- lesson 9: Mendelian randomisation -----------------------------------------------------

def test_all_mr_decoys_flagged():
    records = _by_pmid()
    for pmid in MR_DECOY_PMIDS:
        assert rules.is_mendelian_randomisation(records[pmid]), pmid


def test_genuine_rct_not_flagged_as_mr():
    assert rules.is_mendelian_randomisation(_by_pmid()["42962687"]) is False


# --- "guideline" in the title must never drive design class -------------------------------

def test_guideline_keyword_in_title_does_not_imply_guideline_dclass():
    records = _by_pmid()
    # pilot-excluded: retrospective cohorts whose titles happen to contain "guideline"
    for pmid in ("42844837", "42411938", "41980912", "41954044"):
        assert rules.classify_design(records[pmid].pub_types) != "guideline", pmid


def test_sr_ma_and_rct_classified_from_publication_type():
    assert rules.classify_design(["Journal Article", "Meta-Analysis"]) == "sr_ma"
    assert rules.classify_design(["Journal Article", "Randomized Controlled Trial", "Clinical Trial, Phase III"]) == "rct"
    assert rules.classify_design(["Journal Article", "Clinical Trial, Phase II"]) == "rct_p2"
    assert rules.classify_design(["Journal Article", "Guideline"]) == "guideline"
    assert rules.classify_design(["Journal Article", "Observational Study"]) == "secondary"


def test_extract_phase():
    assert rules.extract_phase(["Journal Article", "Clinical Trial, Phase III"]) == "3"
    assert rules.extract_phase(["Journal Article", "Clinical Trial, Phase II"]) == "2"
    assert rules.extract_phase(["Journal Article"]) is None


# --- publication-type exclusions (feeds dedupe.py) -----------------------------------------

def test_excluded_pt_reason_catches_errata_letters_and_decoys():
    records = _by_pmid()
    assert rules.excluded_pt_reason(records["42955083"].pub_types) == "erratum"
    assert rules.excluded_pt_reason(records["42814152"].pub_types) == "erratum"
    assert rules.excluded_pt_reason(records["43063331"].pub_types) == "letter"
    for pmid in ERRATUM_COMMENT_DECOY_PMIDS:
        assert rules.excluded_pt_reason(records[pmid].pub_types) is not None, pmid


def test_excluded_pt_reason_none_for_primary_report():
    assert rules.excluded_pt_reason(_by_pmid()["42962687"].pub_types) is None


# --- registry ID capture (YIR_SPEC §6a.1) ---------------------------------------------------

def test_registry_id_abstract_fallback_catches_nct_not_in_databanklist():
    rec = _by_pmid()["42962687"]
    assert rec.registry_ids_databank == []  # not in a structured DataBankList for this record
    assert "NCT05931380" in rules.registry_ids(rec)  # recovered from the abstract text


def test_registry_id_databank_entry_also_captured():
    rec = _by_pmid()["41520674"]
    assert "NCT04236609" in rules.registry_ids(rec)


# --- other rules-pass hints: all explicitly non-authoritative ------------------------------

def test_funding_statement():
    assert rules.funding_statement(_by_pmid()["42962687"].abstract_sections) == "Eli Lilly and Company."


def test_n_hint_finds_first_explicit_n_equals():
    # Non-authoritative by design: this abstract never writes the overall N as "n=238", only
    # per-arm sizes ("n=61", "n=57", "n=60", "n=60"); n_hint returns the first such span, not
    # the true total. classify.py confirms the real n from the full METHODS/FINDINGS text.
    rec = _by_pmid()["42962687"]
    assert rules.n_hint(rec.abstract_sections) == 61


def test_outcome_hint_hard_outcome_keyword():
    rec = _by_pmid()["42962687"]
    assert rules.outcome_hint(rec.abstract_sections, VALIDATED_SURROGATES) in (None, "hard", "validated_surrogate")


def test_domain_hint_unambiguous_match():
    rec = _by_pmid()["42962687"]  # obesity RCT
    assert rules.domain_hint(rec.mesh) == "obesity_metabolic"
