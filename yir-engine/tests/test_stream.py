import json
from pathlib import Path

import yaml

from yir.models import from_pilot
from yir.stream import assign_stream, assign_streams

ENGINE = Path(__file__).resolve().parents[1]
CORPUS = yaml.safe_load((ENGINE / "config/corpus.yaml").read_text(encoding="utf-8"))
PILOT = json.loads((ENGINE / "tests/fixtures/pilot_83.json").read_text(encoding="utf-8"))


def test_direct_diabetes_metabolism_domains():
    for domain in ("diabetes_metabolism", "obesity_metabolic", "lipids"):
        assert assign_stream(domain, [], CORPUS) == "diabetes_metabolism"


def test_direct_endocrinology_domains():
    for domain in ("thyroid", "pituitary", "adrenal", "bone_calcium", "neuroendocrine"):
        assert assign_stream(domain, [], CORPUS) == "endocrinology"


def test_pregnancy_endocrinology_reroutes_on_gdm_tag():
    assert assign_stream("pregnancy_endocrinology", ["gestational diabetes", "prevention"], CORPUS) == "diabetes_metabolism"
    assert assign_stream("pregnancy_endocrinology", ["pre-existing diabetes"], CORPUS) == "diabetes_metabolism"


def test_pregnancy_endocrinology_stays_endocrinology_without_gdm_tag():
    assert assign_stream("pregnancy_endocrinology", ["thyroid disease", "pregnancy"], CORPUS) == "endocrinology"


def test_real_pilot_gdm_paper_reroutes():
    p = next(from_pilot(r) for r in PILOT["papers"] if r["pmid"] == "41494781")
    assert p.domain == "pregnancy_endocrinology"
    assert assign_stream(p.domain, p.tags, CORPUS) == "diabetes_metabolism"


def test_every_pilot_paper_lands_in_exactly_one_stream():
    """YIR_SPEC §8 lesson 10."""
    papers = [from_pilot(r) for r in PILOT["papers"]]
    streamed = assign_streams(papers, CORPUS)
    assert all(p.stream in ("diabetes_metabolism", "endocrinology") for p in streamed)
    dm = {p.pmid for p in streamed if p.stream == "diabetes_metabolism"}
    endo = {p.pmid for p in streamed if p.stream == "endocrinology"}
    assert dm.isdisjoint(endo)
    assert len(dm) + len(endo) == len(streamed) == 83


def test_assign_streams_does_not_mutate_input():
    papers = [from_pilot(r) for r in PILOT["papers"][:3]]
    originals = [p.stream for p in papers]
    assign_streams(papers, CORPUS)
    assert [p.stream for p in papers] == originals
