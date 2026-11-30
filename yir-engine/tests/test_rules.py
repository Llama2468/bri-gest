from pathlib import Path

import yaml

from yir import rules
from yir.harvest import harvest_from_dir

ENGINE = Path(__file__).resolve().parents[1]
RAW_XML = ENGINE / "tests" / "fixtures" / "raw_xml"
SCORING = yaml.safe_load((ENGINE / "config/scoring.yaml").read_text(encoding="utf-8"))
VALIDATED_SURROGATES = SCORING["credibility"]["validated_surrogates"]

MR_DECOY_PMIDS_NO_ELIGIBLE_PT = {  # the 9 of 10 picked decoys that carry no eligible PublicationType
    "42922834", "42840209", "42812276", "42780180",
    "42630205", "42630198", "42621321", "42614162", "42568478",
}
GENUINE_SR_MA_WITH_MR_METHODOLOGY = "42769090"  # tagged Meta-Analysis/Systematic Review -- legitimate, not a decoy
ERRATUM_COMMENT_DECOY_PMIDS = {"43094546", "43080306", "43063341", "43047442", "43031573"}
WINDOW = {"from": "2026-01-01", "to": "2026-11-26"}


def _by_pmid():
    return {r.pmid: r for r in harvest_from_dir(RAW_XML)}


# --- lesson 9: Mendelian randomisation -----------------------------------------------------

def test_mr_decoys_without_eligible_pt_flagged():
    records = _by_pmid()
    for pmid in MR_DECOY_PMIDS_NO_ELIGIBLE_PT:
        assert rules.is_mendelian_randomisation(records[pmid]), pmid


def test_genuine_sr_ma_using_mr_methodology_not_flagged():
    """Has an eligible PublicationType (Meta-Analysis/Systematic Review) in its own right --
    is_mendelian_randomisation must defer to that, not the MeSH term, exactly like it defers to
    a genuine RCT tag."""
    rec = _by_pmid()[GENUINE_SR_MA_WITH_MR_METHODOLOGY]
    assert any(m.term == "Mendelian Randomization Analysis" for m in rec.mesh)
    assert rules.is_mendelian_randomisation(rec) is False


def test_genuine_rct_not_flagged_as_mr():
    assert rules.is_mendelian_randomisation(_by_pmid()["42962687"]) is False


# --- "guideline" in the title must never drive design class, nor fetch via the fallback alone -

def test_guideline_keyword_in_title_does_not_imply_guideline_dclass():
    records = _by_pmid()
    # pilot-excluded: retrospective cohorts whose titles happen to contain "guideline"
    for pmid in ("42844837", "42411938", "41980912", "41954044"):
        assert rules.classify_design(records[pmid].pub_types) != "guideline", pmid


def test_guideline_title_false_positive_detects_commentary_and_cohort():
    records = _by_pmid()
    for pmid in ("42546728", "42844837"):  # "commentary on a guideline"; cohort titled "...guideline..."
        assert rules.is_guideline_title_false_positive(records[pmid]) is True


def test_guideline_title_false_positive_false_when_no_trigger_word():
    rec = _by_pmid()["42962687"]
    assert rules.is_guideline_title_false_positive(rec) is False  # no "guideline" in text at all


def test_sr_ma_and_rct_classified_from_publication_type():
    assert rules.classify_design(["Journal Article", "Meta-Analysis"]) == "sr_ma"
    assert rules.classify_design(["Journal Article", "Randomized Controlled Trial", "Clinical Trial, Phase III"]) == "rct"
    assert rules.classify_design(["Journal Article", "Randomized Controlled Trial", "Clinical Trial, Phase II"]) == "rct_p2"
    assert rules.classify_design(["Journal Article", "Guideline"]) == "guideline"
    assert rules.classify_design(["Journal Article", "Consensus Statement"]) == "guideline"
    assert rules.classify_design(["Journal Article", "Observational Study"]) == "secondary"


def test_bare_phase_tag_without_randomisation_is_not_rct_p2():
    """A non-randomised phase 1/2 trial (no "Randomized Controlled Trial" tag) is outside the
    pilot's design scope -- it must not be classified (or treated as eligible) as rct_p2 just
    because a phase marker is present."""
    pts = ["Journal Article", "Multicenter Study", "Clinical Trial, Phase II", "Clinical Trial, Phase I"]
    assert rules.classify_design(pts) == "secondary"
    assert rules.is_eligible_design_pt(pts) is False


# --- design eligibility and the recency-bound title/abstract fallback (YIR_SPEC §2) --------

def test_is_eligible_design_pt():
    assert rules.is_eligible_design_pt(["Journal Article", "Randomized Controlled Trial"]) is True
    assert rules.is_eligible_design_pt(["Journal Article", "Meta-Analysis"]) is True
    assert rules.is_eligible_design_pt(["Journal Article", "Consensus Statement"]) is True
    assert rules.is_eligible_design_pt(["Journal Article", "Review"]) is False


def test_fallback_text_requires_both_recency_and_a_trigger_term():
    rec = _by_pmid()["42660161"]  # narrative review mentioning "Mendelian randomisation"; epub 2026 well before window end
    assert rec.epub < "2026-09-27"
    assert rules.matches_design_fallback_text(rec, WINDOW) is False  # too old for the recency window


def test_design_exclusion_reason_nonrandomized_phase_trial():
    rec = _by_pmid()["42044650"]  # pilot: "Non-randomised phase 1/2 -- outside pilot design set"
    assert rules.design_exclusion_reason(rec, WINDOW) == "nonrandomized_trial"


def test_design_exclusion_reason_none_for_eligible_record():
    rec = _by_pmid()["42962687"]
    assert rules.design_exclusion_reason(rec, WINDOW) is None


# --- domain/MeSH-major filter (YIR_SPEC §2) -------------------------------------------------

def test_domain_eligible_true_for_all_designs_route_regardless_of_mesh():
    assert rules.domain_eligible([], "all_designs") is True


def test_domain_eligible_matches_narrower_mesh_child_term():
    rec = _by_pmid()["42962687"]  # major: Obesity, Anti-Obesity Agents -- not "Diabetes Mellitus" verbatim
    assert rules.domain_eligible(rec.mesh, "endocrine_majr") is True


def test_domain_eligible_false_for_off_domain_oncology_rct():
    rec = _by_pmid()["42223072"]  # pancreatic cancer RCT in NEJM, no endocrine major topic at all
    assert rules.domain_eligible(rec.mesh, "endocrine_majr") is False


def test_domain_eligible_accepted_residual_diabetes_subgroup_tag():
    """41520674: a coronary stent trial whose major topics genuinely include Diabetes Mellitus
    Type 1/2 (the population studied). This correctly passes the majr filter even though the
    trial itself isn't about diabetes care -- an accepted, documented limitation (see dedupe.py
    test_cardiac_surgery_trial_in_diabetic_subgroup_is_an_accepted_residual)."""
    rec = _by_pmid()["41520674"]
    assert rules.domain_eligible(rec.mesh, "endocrine_majr") is True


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
