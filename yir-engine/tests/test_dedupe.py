import json
from pathlib import Path

from yir import journals as journals_mod
from yir.dedupe import dedupe
from yir.harvest import harvest_from_dir

ENGINE = Path(__file__).resolve().parents[1]
RAW_XML = ENGINE / "tests" / "fixtures" / "raw_xml"
PILOT = json.loads((ENGINE / "tests/fixtures/pilot_83.json").read_text(encoding="utf-8"))
WINDOW = {"from": "2026-01-01", "to": "2026-11-26"}  # matches the pilot's own Entrez-date window

ERRATUM_COMMENT_DECOY_PMIDS = {"43094546", "43080306", "43063341", "43047442", "43031573"}
PILOT_ERRATA_AND_LETTER = {"42955083", "42814152", "43063331"}
CO_PUBLICATION_KEPT = {"42825450", "42742157", "42734244"}
CO_PUBLICATION_EXCLUDED = {"42825923", "42747450", "42734653"}

# Accepted residuals (documented, not bugs): PubMed itself under-tags these two pilot-included
# records -- neither carries any eligible PublicationType, and both are genuine design/domain
# matches a human curator would catch but a [pt]-based filter structurally cannot given what
# PubMed actually assigned. See rules.py docstrings for design_exclusion_reason and
# is_guideline_title_false_positive.
ACCEPTED_RESIDUAL_EXCLUSIONS = {
    "43077345": "guideline_title_fp",  # "RCT secondary analysis" per the pilot, tagged only Journal Article
    "42489130": "design_ineligible",   # a genuine national guideline, tagged only Journal Article, too old for the recency fallback
}


def _run():
    records = harvest_from_dir(RAW_XML)
    return dedupe(records, WINDOW, journal_groups=journals_mod.load())


def test_every_pilot_included_paper_survives_except_documented_residuals():
    kept, excluded = _run()
    kept_pmids = {r.pmid for r in kept}
    by_pmid = {e.pmid: e for e in excluded}
    wrongly_excluded = []
    for p in PILOT["papers"]:
        if p["pmid"] in kept_pmids:
            continue
        if p["pmid"] in ACCEPTED_RESIDUAL_EXCLUSIONS:
            assert by_pmid[p["pmid"]].rule_id == ACCEPTED_RESIDUAL_EXCLUSIONS[p["pmid"]]
            continue
        wrongly_excluded.append((p["pmid"], by_pmid[p["pmid"]].rule_id if p["pmid"] in by_pmid else "MISSING"))
    assert wrongly_excluded == []


def test_mr_decoy_studies_excluded_unless_genuinely_eligible():
    """9 of the 10 hand-picked decoys carry no eligible PublicationType and are excluded
    (design_ineligible or mr_not_rct, depending on recency). The 10th, 42769090, turns out to be
    a genuine Meta-Analysis/Systematic Review that merely uses MR methodology -- a legitimate
    design, correctly kept; its lower credibility is score.py's job, not a design-filter one."""
    _, excluded = _run()
    by_pmid = {e.pmid: e for e in excluded}
    decoys_minus_genuine_sr_ma = {
        "42922834", "42840209", "42812276", "42780180",
        "42630205", "42630198", "42621321", "42614162", "42568478",
    }
    for pmid in decoys_minus_genuine_sr_ma:
        assert by_pmid[pmid].rule_id in {"design_ineligible", "mr_not_rct"}, pmid


def test_genuine_sr_ma_with_mr_methodology_is_kept():
    kept, _ = _run()
    kept_pmids = {r.pmid for r in kept}
    assert "42769090" in kept_pmids


def test_erratum_comment_editorial_letter_excluded():
    _, excluded = _run()
    by_pmid = {e.pmid: e for e in excluded}
    for pmid in ERRATUM_COMMENT_DECOY_PMIDS | PILOT_ERRATA_AND_LETTER:
        assert by_pmid[pmid].rule_id in {"erratum", "comment", "editorial", "letter"}


def test_co_publication_keeps_diabetes_care_version_and_labels_both_sides_consistently():
    kept, excluded = _run()
    kept_pmids = {r.pmid for r in kept}
    by_pmid = {e.pmid: e for e in excluded}
    for pmid in CO_PUBLICATION_KEPT:
        assert pmid in kept_pmids
    for pmid in CO_PUBLICATION_EXCLUDED:
        assert by_pmid[pmid].rule_id == "co_publication"
        assert pmid not in kept_pmids


def test_off_domain_pancreatic_and_ovarian_oncology_rcts_excluded():
    """General High-Impact journals (endocrine_majr route): real RCTs with no endocrine-disease
    major topic at all must not leak in just because the journal also publishes endocrinology."""
    _, excluded = _run()
    by_pmid = {e.pmid: e for e in excluded}
    for pmid in ("42223072", "41981308", "42386316", "41974150", "41974149", "41912809"):
        assert by_pmid[pmid].rule_id == "off_domain"


def test_cardiac_surgery_trial_in_diabetic_subgroup_is_an_accepted_residual():
    """41520674: a coronary stent trial whose major MeSH topics genuinely include Diabetes
    Mellitus Type 1/2 (the population studied), even though the trial itself is not about
    diabetes care. MeSH tags the population, not always the paper's actual focus -- this is an
    accepted, documented limitation of a majr-based filter, resolved downstream by classify.py
    and the triage review (YIR_SPEC §6.5), not by this filter."""
    kept, _ = _run()
    assert "41520674" in {r.pmid for r in kept}


def test_every_exclusion_carries_a_rule_id():
    _, excluded = _run()
    assert all(e.rule_id for e in excluded)


def test_counts_add_up():
    records = harvest_from_dir(RAW_XML)
    kept, excluded = dedupe(records, WINDOW, journal_groups=journals_mod.load())
    assert len(kept) + len(excluded) == len(records) == 124
