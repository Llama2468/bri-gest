import json
from pathlib import Path

from yir.harvest import harvest_from_dir

ENGINE = Path(__file__).resolve().parents[1]
RAW_XML = ENGINE / "tests" / "fixtures" / "raw_xml"
PILOT = json.loads((ENGINE / "tests/fixtures/pilot_83.json").read_text(encoding="utf-8"))
PILOT_PMIDS = {p["pmid"] for p in PILOT["papers"]} | {e["pmid"] for e in PILOT["excluded"]}


def _by_pmid():
    return {r.pmid: r for r in harvest_from_dir(RAW_XML)}


def test_harvests_every_recorded_record_with_unique_pmids():
    records = harvest_from_dir(RAW_XML)
    assert len(records) == 124
    assert len({r.pmid for r in records}) == 124


def test_pilot_pmids_all_present():
    records = _by_pmid()
    assert PILOT_PMIDS <= set(records)


def test_rct_record_parses_bibliographic_fields():
    rec = _by_pmid()["42962687"]
    assert rec.doi == "10.1016/S2213-8587(26)00232-9"
    assert rec.journal_ta == "Lancet Diabetes Endocrinol"
    assert rec.epub == "2026-10-30"
    assert rec.date_note is None  # has an electronic ArticleDate, no imputation needed
    assert "Randomized Controlled Trial" in rec.pub_types
    assert rec.title.endswith("phase 3 trial")  # trailing period stripped


def test_abstract_sections_and_copyright_captured():
    rec = _by_pmid()["42962687"]
    labels = [s.label for s in rec.abstract_sections]
    assert "BACKGROUND" in labels
    assert "FUNDING" in labels
    funding = next(s.text for s in rec.abstract_sections if s.label == "FUNDING")
    assert funding == "Eli Lilly and Company."
    assert rec.abstract_copyright and "Elsevier" in rec.abstract_copyright


def test_mesh_major_topics_flagged():
    rec = _by_pmid()["42962687"]
    major_terms = {m.term for m in rec.mesh if m.major}
    assert "Obesity" in major_terms
    assert "Anti-Obesity Agents" in major_terms
    non_major = {m.term for m in rec.mesh if not m.major}
    assert "Adult" in non_major  # present but not a major topic -- must not leak into ids.mesh_major later


def test_mr_decoy_mesh_descriptor_present():
    rec = _by_pmid()["42922834"]
    assert any(m.term == "Mendelian Randomization Analysis" for m in rec.mesh)
    assert "Randomized Controlled Trial" not in rec.pub_types
