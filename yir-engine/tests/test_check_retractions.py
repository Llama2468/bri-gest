"""Tests for scripts/check_retractions.py against real recorded PubMed XML (fetched live and
committed once, same as the other scripts/record_*.py fixtures -- see
tests/fixtures/retraction_check/)."""
import importlib.util
import sys
from pathlib import Path
from xml.etree import ElementTree

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("check_retractions", SCRIPTS / "check_retractions.py")
check_retractions = importlib.util.module_from_spec(spec)
sys.modules["check_retractions"] = check_retractions
spec.loader.exec_module(check_retractions)

FIXTURES = Path(__file__).resolve().parents[0] / "fixtures" / "retraction_check"
RETRACTED_PMID = "41468368"
NOT_RETRACTED_PMID = "42962687"  # ATTAIN-J, from the step-3 fixtures -- a genuine, unretracted RCT


def test_is_retracted_true_for_real_retracted_record():
    xml_bytes = (FIXTURES / "retracted_41468368.xml").read_bytes()
    root = ElementTree.fromstring(xml_bytes)
    article = root.find("PubmedArticle")
    assert check_retractions.is_retracted(article) is True


def test_is_retracted_false_for_genuine_rct():
    xml_bytes = Path(__file__).resolve().parents[1].joinpath(
        "tests", "fixtures", "raw_xml", f"{NOT_RETRACTED_PMID}.xml",
    ).read_bytes()
    root = ElementTree.fromstring(xml_bytes)
    article = root if root.tag == "PubmedArticle" else root.find("PubmedArticle")
    assert check_retractions.is_retracted(article) is False


def test_check_pmids_xml_finds_only_the_retracted_one_in_a_mixed_batch():
    xml_bytes = (FIXTURES / "batch_one_retracted_one_not.xml").read_bytes()
    retracted = check_retractions.check_pmids_xml(xml_bytes)
    assert retracted == {RETRACTED_PMID}


def _dataset_with(pmids):
    return {"streams": {"diabetes_metabolism": {"papers": [{"pmid": p, "retracted": False} for p in pmids]}}}


def test_apply_retraction_flags_sets_flag_only_on_matching_papers():
    dataset = _dataset_with(["11111111", "22222222", "33333333"])
    result = check_retractions.apply_retraction_flags(dataset, {"22222222"})
    papers = {p["pmid"]: p for p in dataset["streams"]["diabetes_metabolism"]["papers"]}
    assert papers["22222222"]["retracted"] is True
    assert papers["11111111"]["retracted"] is False
    assert papers["33333333"]["retracted"] is False
    assert result["changed_pmids"] == ["22222222"]


def test_apply_retraction_flags_does_not_re_flag_already_retracted():
    dataset = _dataset_with(["11111111"])
    dataset["streams"]["diabetes_metabolism"]["papers"][0]["retracted"] = True
    result = check_retractions.apply_retraction_flags(dataset, {"11111111"})
    assert result["changed_pmids"] == []  # already True -- not reported as newly changed


def test_apply_retraction_flags_touches_no_other_field():
    dataset = {"streams": {"diabetes_metabolism": {"papers": [
        {"pmid": "11111111", "title": "t", "scores": {"rank": 5}, "retracted": False},
    ]}}}
    check_retractions.apply_retraction_flags(dataset, {"11111111"})
    paper = dataset["streams"]["diabetes_metabolism"]["papers"][0]
    assert paper["title"] == "t"
    assert paper["scores"] == {"rank": 5}


def test_check_dataset_batches_pmids_and_merges_results():
    dataset = _dataset_with([RETRACTED_PMID, NOT_RETRACTED_PMID])
    calls = []

    def fake_fetch(pmids):
        calls.append(pmids)
        return (FIXTURES / "batch_one_retracted_one_not.xml").read_bytes()

    result = check_retractions.check_dataset(dataset, fetch=fake_fetch)
    assert len(calls) == 1  # both pmids fit in one batch (<=400)
    assert result["changed_pmids"] == [RETRACTED_PMID]


def test_check_dataset_empty_streams_makes_no_fetch_calls():
    calls = []
    result = check_retractions.check_dataset({"streams": {}}, fetch=lambda ids: calls.append(ids))
    assert calls == []
    assert result["changed_pmids"] == []
