from pathlib import Path

from yir import journals as journals_mod
from yir.dedupe import dedupe
from yir.harvest import harvest_from_dir

ENGINE = Path(__file__).resolve().parents[1]
RAW_XML = ENGINE / "tests" / "fixtures" / "raw_xml"

MR_DECOY_PMIDS = {
    "42922834", "42840209", "42812276", "42780180", "42769090",
    "42630205", "42630198", "42621321", "42614162", "42568478",
}
ERRATUM_COMMENT_DECOY_PMIDS = {"43094546", "43080306", "43063341", "43047442", "43031573"}
PILOT_ERRATA_AND_LETTER = {"42955083", "42814152", "43063331"}
CO_PUBLICATION_KEPT = {"42825450", "42742157", "42734244"}
CO_PUBLICATION_EXCLUDED = {"42825923", "42747450", "42734653"}


def _run():
    records = harvest_from_dir(RAW_XML)
    return dedupe(records, journal_groups=journals_mod.load())


def test_all_mr_decoys_excluded_with_rule_id():
    _, excluded = _run()
    by_pmid = {e.pmid: e for e in excluded}
    for pmid in MR_DECOY_PMIDS:
        assert by_pmid[pmid].rule_id == "mr_not_rct"


def test_erratum_comment_editorial_letter_excluded():
    _, excluded = _run()
    by_pmid = {e.pmid: e for e in excluded}
    for pmid in ERRATUM_COMMENT_DECOY_PMIDS | PILOT_ERRATA_AND_LETTER:
        assert by_pmid[pmid].rule_id in {"erratum", "comment", "editorial", "letter"}


def test_co_publication_keeps_diabetes_care_version():
    kept, excluded = _run()
    kept_pmids = {r.pmid for r in kept}
    by_pmid = {e.pmid: e for e in excluded}
    for pmid in CO_PUBLICATION_KEPT:
        assert pmid in kept_pmids
    for pmid in CO_PUBLICATION_EXCLUDED:
        assert by_pmid[pmid].rule_id == "co_publication"
        assert pmid not in kept_pmids


def test_every_exclusion_carries_a_rule_id():
    _, excluded = _run()
    assert all(e.rule_id for e in excluded)


def test_counts_add_up():
    records = harvest_from_dir(RAW_XML)
    kept, excluded = dedupe(records, journal_groups=journals_mod.load())
    assert len(kept) + len(excluded) == len(records) == 124
