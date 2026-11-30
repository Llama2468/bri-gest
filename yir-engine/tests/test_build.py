import json
from pathlib import Path

import pytest

from yir import build
from yir.models import Paper, Scores


def _paper(**overrides) -> Paper:
    base = {
        "pmid": "12345678", "doi": "10.1000/x", "title": "A trial", "journal": "Diabetes Care",
        "tier": "A", "epub": "2026-06-01", "design": "RCT", "dclass": "rct",
        "domain": "diabetes_metabolism", "qtype": "treatment", "take": "t", "result": "r",
    }
    base.update(overrides)
    return Paper.model_validate(base)


CC_ABSTRACT = {"sections": [{"label": "BACKGROUND", "text": "Some background."}], "copyright": None,
               "source": "PubMed efetch", "fetched_at": "2026-11-26T00:00:00Z"}


# --- licence_gate_abstract (YIR_SPEC §7a) ----------------------------------------------------

def test_licence_gate_shows_full_abstract_for_cc_license():
    abstract, gated = build.licence_gate_abstract(CC_ABSTRACT, "cc-by", "public")
    assert abstract == CC_ABSTRACT
    assert gated is False


def test_licence_gate_shows_full_abstract_for_public_domain():
    _abstract, gated = build.licence_gate_abstract(CC_ABSTRACT, "public-domain", "public")
    assert gated is False


def test_licence_gate_hides_abstract_without_open_licence():
    abstract, gated = build.licence_gate_abstract(CC_ABSTRACT, None, "public")
    assert abstract is None
    assert gated is True
    abstract2, gated2 = build.licence_gate_abstract(CC_ABSTRACT, "publisher-specific-oa", "public")
    assert abstract2 is None
    assert gated2 is True


def test_licence_gate_private_mode_always_shows_abstract():
    abstract, gated = build.licence_gate_abstract(CC_ABSTRACT, None, "private")
    assert abstract == CC_ABSTRACT
    assert gated is False


def test_licence_gate_no_abstract_at_all():
    assert build.licence_gate_abstract(None, "cc-by", "public") == (None, False)


# --- paper_to_dict -----------------------------------------------------------------------------

def test_paper_to_dict_gates_abstract_in_public_mode():
    p = _paper(abstract=CC_ABSTRACT, license=None)
    d = build.paper_to_dict(p, "public")
    assert d["abstract"] is None
    assert d["abstract_gated"] is True
    assert d["links"]["pubmed"] == "https://pubmed.ncbi.nlm.nih.gov/12345678/"
    assert d["links"]["doi"] == "https://doi.org/10.1000/x"


def test_paper_to_dict_includes_scores_and_salience_when_present():
    p = _paper(scores=Scores(C=0.8, S=0.5, A=0.6, composite=65.0, rank=3, rank_lo=1, rank_hi=7,
                              p_topN=0.9, scoring_version="0.6.0"),
               salience={"relevance_7": 5, "newsworthy_7": 4})
    d = build.paper_to_dict(p, "public")
    assert d["scores"]["rank"] == 3
    assert d["salience"]["relevance_7"] == 5
    assert d["salience"]["confirmed_by"] is None


def test_paper_to_dict_none_scores_and_salience_when_absent():
    p = _paper()
    d = build.paper_to_dict(p, "public")
    assert d["scores"] is None
    assert d["salience"] is None


# --- build_dataset -------------------------------------------------------------------------------

def test_build_dataset_sorts_by_rank_and_carries_stream_metadata():
    p1 = _paper(pmid="11111111", scores=Scores(C=1, S=1, A=1, composite=10, rank=2, rank_lo=1, rank_hi=3,
                                                 p_topN=1, scoring_version="x"))
    p2 = _paper(pmid="22222222", scores=Scores(C=1, S=1, A=1, composite=20, rank=1, rank_lo=1, rank_hi=2,
                                                 p_topN=1, scoring_version="x"))
    streams = {"diabetes_metabolism": {"papers": [p1, p2], "boundary_report": [{"pmid": "x", "stage1_rank": 90}],
                                        "skipped_for_cap": []}}
    dataset = build.build_dataset(streams, [], {"as_of": "2026-11-26"}, {"display_mode": "public"},
                                   {"diabetes_metabolism": "Diabetes & Metabolism"})
    rendered = dataset["streams"]["diabetes_metabolism"]["papers"]
    assert [d["pmid"] for d in rendered] == ["22222222", "11111111"]  # rank 1 before rank 2
    assert dataset["streams"]["diabetes_metabolism"]["label"] == "Diabetes & Metabolism"
    assert len(dataset["streams"]["diabetes_metabolism"]["boundary_report"]) == 1


# --- render_html ---------------------------------------------------------------------------------

def test_render_html_embeds_data_and_bumps_version():
    dataset = {"meta": {}, "streams": {}, "excluded": []}
    html = build.render_html(dataset, version="yir-v0.2-test")
    assert "/*DATA*/null" not in html
    assert "var VERSION='yir-v0.2-test';" in html
    assert '"excluded": []' in html or '"excluded":[]' in html


def test_render_html_escapes_closing_script_tags_in_data():
    """A title/abstract containing "</script>" must not be able to break out of the embedded
    <script> block."""
    dataset = {"meta": {}, "streams": {}, "excluded": [{"title": "</script><script>evil()</script>", "pmid": "1",
                                                          "journal": "J", "reason": "x"}]}
    html = build.render_html(dataset)
    assert "</script><script>evil()" not in html
    assert "<\\/script>" in html


# --- write_output: banked-year immutability (YIR_SPEC §1b) --------------------------------------

def test_write_output_writes_index_and_data(tmp_path):
    dataset = {"meta": {}, "streams": {}, "excluded": []}
    html = build.render_html(dataset)
    result = build.write_output(html, dataset, window_key="current", out_dir=tmp_path)
    assert result["index"].exists()
    assert result["data"].exists()
    assert json.loads(result["data"].read_text(encoding="utf-8")) == dataset


def test_write_output_refuses_to_overwrite_banked_year_without_force(tmp_path):
    dataset = {"meta": {}, "streams": {}, "excluded": []}
    html = build.render_html(dataset)
    banked_cfg = {"2025": {"status": "banked"}}
    build.write_output(html, dataset, window_key="2025", out_dir=tmp_path, banked_years_cfg=banked_cfg)

    with pytest.raises(build.BankedYearImmutable):
        build.write_output(html, {"meta": {}, "streams": {}, "excluded": ["changed"]},
                            window_key="2025", out_dir=tmp_path, banked_years_cfg=banked_cfg)


def test_write_output_banked_year_allows_overwrite_with_force(tmp_path):
    dataset = {"meta": {}, "streams": {}, "excluded": []}
    html = build.render_html(dataset)
    banked_cfg = {"2025": {"status": "banked"}}
    build.write_output(html, dataset, window_key="2025", out_dir=tmp_path, banked_years_cfg=banked_cfg)

    new_dataset = {"meta": {}, "streams": {}, "excluded": ["changed"]}
    result = build.write_output(build.render_html(new_dataset), new_dataset, window_key="2025",
                                 out_dir=tmp_path, banked_years_cfg=banked_cfg, force=True)
    assert json.loads(result["data"].read_text(encoding="utf-8"))["excluded"] == ["changed"]


def test_write_output_pending_banked_year_does_not_need_force(tmp_path):
    """Only an already-built (`status: banked`, existing file) year is protected -- a
    `pending` one (not yet built) writes freely the first time."""
    dataset = {"meta": {}, "streams": {}, "excluded": []}
    html = build.render_html(dataset)
    banked_cfg = {"2025": {"status": "pending"}}
    result = build.write_output(html, dataset, window_key="2025", out_dir=tmp_path, banked_years_cfg=banked_cfg)
    assert result["data"].exists()


def test_write_output_current_window_never_gated():
    dataset = {"meta": {}, "streams": {}, "excluded": []}
    html = build.render_html(dataset)
    # "current" is never in banked_years_cfg -- always writable, no force needed
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        result = build.write_output(html, dataset, window_key="current", out_dir=Path(d),
                                     banked_years_cfg={"2025": {"status": "banked"}})
        assert result["index"].exists()
