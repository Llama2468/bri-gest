"""Tests for scripts/build_journals_sjr.py's pure parsing/percentile logic. The real SCImago
export it transforms is a gitignored, locally-held third-party dataset (yir-engine/.local-
data/, not committed -- see the script's own docstring) and is never read in tests; these use
small synthetic rows matching the export's real column shapes instead."""
import importlib.util
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("build_journals_sjr", SCRIPTS / "build_journals_sjr.py")
build_journals_sjr = importlib.util.module_from_spec(spec)
sys.modules["build_journals_sjr"] = build_journals_sjr
spec.loader.exec_module(build_journals_sjr)


def test_parse_sjr_handles_european_decimal_comma():
    assert build_journals_sjr._parse_sjr("104,065") == 104.065
    assert build_journals_sjr._parse_sjr("0,616") == 0.616


def test_parse_categories_handles_names_with_their_own_parentheses():
    """Real bug this guards against: "Medicine (miscellaneous) (Q1)" has two parenthetical
    groups; a naive "no parens inside the name" regex silently drops it entirely."""
    cats = build_journals_sjr._parse_categories("Medicine (miscellaneous) (Q1)")
    assert cats == ["Medicine (miscellaneous)"]


def test_parse_categories_multiple_segments():
    cats = build_journals_sjr._parse_categories("Hematology (Q1); Oncology (Q1)")
    assert cats == ["Hematology", "Oncology"]


def test_parse_categories_with_internal_parens_in_a_multi_segment_list():
    cats = build_journals_sjr._parse_categories("Cardiology and Cardiovascular Medicine (Q1); Physiology (medical) (Q1)")
    assert cats == ["Cardiology and Cardiovascular Medicine", "Physiology (medical)"]


def test_pick_category_prefers_endocrinology_over_first_listed():
    cats = ["Hematology", "Oncology", "Endocrinology, Diabetes and Metabolism"]
    assert build_journals_sjr.pick_category(cats) == "Endocrinology, Diabetes and Metabolism"


def test_pick_category_falls_back_to_first_listed_when_no_priority_match():
    assert build_journals_sjr.pick_category(["Some Other Category"]) == "Some Other Category"


def test_pick_category_none_when_no_categories():
    assert build_journals_sjr.pick_category([]) is None


def test_percentile_within_category_ranks_only_within_that_category():
    rows = [
        {"_sjr": 10.0, "_categories": ["Endocrinology, Diabetes and Metabolism"]},
        {"_sjr": 5.0, "_categories": ["Endocrinology, Diabetes and Metabolism"]},
        {"_sjr": 1.0, "_categories": ["Endocrinology, Diabetes and Metabolism"]},
        {"_sjr": 999.0, "_categories": ["Oncology"]},  # must not pollute the Endocrinology pool
    ]
    pct = build_journals_sjr.percentile_within_category(rows, "Endocrinology, Diabetes and Metabolism", 10.0)
    assert pct == 1.0  # top of its own category, unaffected by the unrelated Oncology outlier


def test_build_reports_missing_journals_without_crashing(tmp_path, capsys):
    csv_text = (
        "Rank;Title;SJR;Categories\n"
        '1;"Diabetes Care";9,0;"Endocrinology, Diabetes and Metabolism (Q1)"\n'
    )
    source = tmp_path / "scimago.csv"
    source.write_text(csv_text, encoding="utf-8")

    entries = build_journals_sjr.build(source, 2025)
    out = {e["ta"] for e in entries}
    assert "Diabetes Care" in out
    assert len(out) < len(build_journals_sjr.TA_TO_SCIMAGO_TITLE)  # most journals absent from this tiny fixture
    captured = capsys.readouterr()
    assert "fall back to IF-percentile" in captured.out
