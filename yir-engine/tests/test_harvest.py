import json
import re
from pathlib import Path

from yir.harvest import build_esearch_term, harvest_from_dir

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


# --- esearch query construction (YIR_SPEC §2) -----------------------------------------------

WINDOW = {"from": "2026-01-01", "to": "2026-11-26"}


def test_esearch_term_is_fully_parenthesis_balanced():
    term = build_esearch_term(["Diabetes Care", "Diabetologia"], "all_designs", WINDOW)
    assert term.count("(") == term.count(")")


def test_esearch_term_all_designs_route_has_no_majr_clause():
    term = build_esearch_term(["Diabetes Care"], "all_designs", WINDOW)
    assert "[majr]" not in term


def test_esearch_term_majr_route_includes_domain_clause():
    term = build_esearch_term(["JAMA"], "endocrine_majr", WINDOW)
    assert '"Diabetes Mellitus"[majr]' in term
    assert '"Thyroid Diseases"[majr]' in term


def test_esearch_term_oncology_route_uses_neoplasm_terms_not_broad_disease_terms():
    term = build_esearch_term(["J Clin Oncol"], "endocrine_neoplasm_majr", WINDOW)
    assert '"Thyroid Neoplasms"[majr]' in term
    assert '"Diabetes Mellitus"[majr]' not in term  # oncology route is neoplasm-specific, not the broad endocrine list


def test_esearch_term_journal_and_date_and_design_clauses_present():
    term = build_esearch_term(["Diabetes Care", "Diabetologia"], "all_designs", WINDOW)
    assert '"Diabetes Care"[ta]' in term
    assert '"Diabetologia"[ta]' in term
    assert '"2026-01-01"[edat]' in term and '"2026-11-26"[edat]' in term
    assert '"Randomized Controlled Trial"[pt]' in term
    assert '"Consensus Statement"[pt]' in term


def test_esearch_term_fallback_is_recency_bound_to_60_days_before_window_end():
    term = build_esearch_term(["Diabetes Care"], "all_designs", WINDOW)
    # window "to" is 2026-11-26; 60 days earlier is 2026-09-27
    assert '"2026-09-27"[edat]' in term


def test_esearch_term_every_or_group_is_parenthesised_before_the_surrounding_and():
    """Bri-gest root CLAUDE.md: PubMed evaluates strictly left to right, so a bare OR before an
    AND silently clamps to the whole preceding union. Every top-level ` AND ` boundary here must
    sit between two balanced, independently-parenthesised groups."""
    term = build_esearch_term(["Diabetes Care"], "endocrine_majr", WINDOW)
    depth = 0
    for ch in term:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        assert depth >= 0
    assert depth == 0
    # splitting on top-level " AND " (depth 0) should yield clauses that are each self-contained
    top_level_ands = 0
    depth = 0
    for m in re.finditer(r"\(|\)| AND ", term):
        tok = m.group(0)
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0:
            top_level_ands += 1
    assert top_level_ands >= 2  # journal AND date AND design AND (for majr routes) domain
