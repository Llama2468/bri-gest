"""Tests for classify.py's validation/guard logic, against hand-authored fixture LLM responses
(tests/fixtures/llm_responses/README.md: no ANTHROPIC_API_KEY is available in this environment
to record real ones). `call_llm_live` itself is never exercised here, per CLAUDE.md."""
import json
from pathlib import Path

import pytest

from yir import classify, rules
from yir.harvest import harvest_from_dir

ENGINE = Path(__file__).resolve().parents[1]
RAW_XML = ENGINE / "tests" / "fixtures" / "raw_xml"
LLM_RESPONSES = ENGINE / "tests" / "fixtures" / "llm_responses"


def _by_pmid():
    return {r.pmid: r for r in harvest_from_dir(RAW_XML)}


def _load_response(name: str) -> dict:
    return json.loads((LLM_RESPONSES / f"{name}.json").read_text(encoding="utf-8"))


def _rules_hints(record):
    return {
        "dclass": rules.classify_design(record.pub_types),
        "phase": rules.extract_phase(record.pub_types),
        "n_hint": rules.n_hint(record.abstract_sections),
        "domain_hint": rules.domain_hint(record.mesh),
        "outcome_hint": rules.outcome_hint(record.abstract_sections, ["HbA1c", "BMD"]),
        "funding_statement": rules.funding_statement(record.abstract_sections),
        "registry_ids": rules.registry_ids(record),
    }


def _fake_call_llm(response_name: str):
    def call(system_prompt: str, user_prompt: str):
        assert system_prompt and user_prompt  # prompts must actually be built
        return _load_response(response_name), {"input_tokens": 1000, "output_tokens": 200}
    return call


# --- schema validation -----------------------------------------------------------------------

def test_clean_response_validates_against_schema():
    output = classify.ClassifyOutput.model_validate(_load_response("42962687_clean"))
    assert output.domain == "obesity_metabolic"
    assert output.salience.relevance_7 == 5


def test_out_of_range_relevance_fails_schema_validation():
    with pytest.raises(Exception):  # noqa: B017 -- pydantic ValidationError
        classify.ClassifyOutput.model_validate(_load_response("42962687_schema_invalid"))


# --- guard 1: numbers in result must appear in the abstract ----------------------------------

def test_guard_numbers_passes_for_clean_response():
    rec = _by_pmid()["42962687"]
    output = classify.ClassifyOutput.model_validate(_load_response("42962687_clean"))
    abstract_text = classify.abstract_text_of(rec)
    assert classify.guard_numbers_in_result(output.result, abstract_text) == []


def test_guard_numbers_catches_fabricated_number():
    rec = _by_pmid()["42962687"]
    output = classify.ClassifyOutput.model_validate(_load_response("42962687_numbers_fail"))
    abstract_text = classify.abstract_text_of(rec)
    assert "9.9" in classify.guard_numbers_in_result(output.result, abstract_text)


def test_guard_numbers_normalises_middle_dot_decimal_point():
    """Lancet-family abstracts typeset decimals as "5·9", not "5.9" -- the guard must not
    flag every real decimal number in these abstracts as fabricated."""
    rec = _by_pmid()["42962687"]
    abstract_text = classify.abstract_text_of(rec)
    assert "·" in abstract_text  # confirms the fixture actually exercises this
    assert classify.guard_numbers_in_result("-5.9% to -8.7%", abstract_text) == []


def test_guard_numbers_normalises_spelled_out_abstract_numbers():
    """Real bug this guards against (live run, 2026-11-30): standard scientific-writing style
    spells out small counts ("Eighteen studies", "Seventy seven participants", "Twelve weeks")
    -- the LLM reporting the same count as a digit should not be flagged as fabricated."""
    assert classify.guard_numbers_in_result("18 studies were included", "Eighteen studies were included.") == []
    assert classify.guard_numbers_in_result("77 studies", "Seventy seven studies were identified.") == []
    assert classify.guard_numbers_in_result("At 12 weeks", "Twelve weeks after treatment began") == []
    # a genuinely fabricated number is still caught -- the normalisation doesn't swallow real failures
    assert "42" in classify.guard_numbers_in_result("42 studies were included", "Eighteen studies were included.")


# --- guard 2: evidence_quote must be verbatim -------------------------------------------------

def test_guard_evidence_quote_passes_for_clean_response():
    rec = _by_pmid()["42962687"]
    output = classify.ClassifyOutput.model_validate(_load_response("42962687_clean"))
    assert classify.guard_evidence_quote_verbatim(output.appraisal.evidence_quote, classify.abstract_text_of(rec))


def test_guard_evidence_quote_fails_for_paraphrase():
    rec = _by_pmid()["42962687"]
    output = classify.ClassifyOutput.model_validate(_load_response("42962687_evidence_quote_fail"))
    assert not classify.guard_evidence_quote_verbatim(output.appraisal.evidence_quote, classify.abstract_text_of(rec))


def test_guard_evidence_quote_normalises_invisible_unicode_spacing():
    """Real bug this guards against (live run, 2026-11-30): journal typesetting uses invisible
    Unicode spacing (thin space U+2009, narrow no-break space U+202F, non-breaking space U+00A0)
    around numbers/units that the LLM reasonably renders as a plain ASCII space when quoting."""
    abstract = "Weight loss was -1.98 kg (RR = 1.49) with n = 51 participants."
    assert classify.guard_evidence_quote_verbatim("-1.98 kg (RR = 1.49) with n = 51 participants.", abstract)


def test_guard_evidence_quote_tolerates_short_trailing_corruption():
    """Real bug this guards against (live run, 2026-11-30): a strict-mode decoding artifact
    occasionally appends a short garbled fragment after an otherwise-correct verbatim quote
    (observed: ".co.nz.co.nz", "', 'events': None"). A short trailing suffix is tolerated;
    the underlying quote must still genuinely be verbatim up to that point."""
    abstract = "Secondary outcomes included changes in brain MRI characteristics. Further results follow."
    quote_with_garbage = "Secondary outcomes included changes in brain MRI characteristics.ates.co.nz.co.nz"
    assert classify.guard_evidence_quote_verbatim(quote_with_garbage, abstract)


def test_guard_evidence_quote_rejects_long_degenerate_corruption():
    """The trailing-corruption tolerance is bounded -- a long/degenerate repeated-phrase loop
    (observed live: a ~60-char repeat appended after a 67-char correct quote) still fails, since
    it isn't a short artifact on an otherwise-verbatim quote."""
    abstract = "The certainty of evidence was assessed using the GRADE approach. Other findings follow."
    quote_with_loop = (
        "The certainty of evidence was assessed using the GRADE approach."
        "ted using the GRADE approach.ed using the GRADE approach."
    )
    assert not classify.guard_evidence_quote_verbatim(quote_with_loop, abstract)


def test_guard_evidence_quote_still_rejects_genuine_fabrication():
    """A quote that isn't verbatim anywhere near its end (not a short-trailing-artifact shape)
    still fails -- the tolerance doesn't generally loosen the verbatim requirement."""
    abstract = "The study found no significant difference between groups."
    assert not classify.guard_evidence_quote_verbatim(
        "The study found a dramatic and highly significant difference between groups.", abstract
    )


def test_guard_evidence_quote_passes_when_none():
    assert classify.guard_evidence_quote_verbatim(None, "anything") is True


# --- guard 3: post_hoc is forced, not flagged as a failure ------------------------------------

def test_force_post_hoc_overrides_llm_proposed_secondary():
    rec = _by_pmid()["41540105"]
    output = classify.ClassifyOutput.model_validate(_load_response("41540105_post_hoc"))
    assert output.appraisal.analysis == "secondary"  # what the LLM proposed
    corrected, failures = classify.run_guards(output, rec)
    assert corrected.appraisal.analysis == "post_hoc"  # forced by the guard
    assert failures == []  # a correction, not a review-queue failure


def test_force_post_hoc_noop_when_no_trigger_words():
    rec = _by_pmid()["42962687"]
    output = classify.ClassifyOutput.model_validate(_load_response("42962687_clean"))
    corrected, _ = classify.run_guards(output, rec)
    assert corrected.appraisal.analysis == "primary"


# --- guard 4: cross_trial is forced when the take-home names an unstudied agent --------------

def test_force_cross_trial_true_when_take_names_unstudied_agent():
    abstract = "This trial studied orforglipron in adults with obesity."
    assert classify.force_cross_trial("Semaglutide reduced weight by 10%.", False, abstract) is True


def test_force_cross_trial_false_when_agent_matches_abstract():
    abstract = "This trial studied orforglipron in adults with obesity."
    assert classify.force_cross_trial("Orforglipron reduced weight.", False, abstract) is False


def test_force_cross_trial_stays_true_once_already_true():
    assert classify.force_cross_trial("No agent mentioned here.", True, "anything") is True


# --- nz_available: config, never the LLM ------------------------------------------------------

def test_nz_available_matches_tag_case_insensitively():
    nz = {"orforglipron": "funded"}
    assert classify.nz_available_lookup(["Orforglipron", "oral GLP-1 RA"], nz) == "funded"


def test_nz_available_unknown_when_no_match():
    assert classify.nz_available_lookup(["some drug"], {}) == "unknown"


# --- end-to-end orchestration (classify_one), call_llm injected, no network ------------------

def test_classify_one_clean_response_is_unvetted():
    rec = _by_pmid()["42962687"]
    result = classify.classify_one(
        rec, _rules_hints(rec), nz_access={"orforglipron": "funded"},
        call_llm=_fake_call_llm("42962687_clean"), system_prompt="SYSTEM",
    )
    assert result.status == "unvetted"
    assert result.nz_available == "funded"
    assert result.output.domain == "obesity_metabolic"
    assert result.guard_failures == []


def test_classify_one_guard_failure_routes_to_review_queue():
    rec = _by_pmid()["42962687"]
    result = classify.classify_one(
        rec, _rules_hints(rec), nz_access={}, call_llm=_fake_call_llm("42962687_numbers_fail"), system_prompt="SYSTEM",
    )
    assert result.status == "review_queue"
    assert result.review_reason == "guard_failure"
    assert any(f.rule == "numbers_in_result" for f in result.guard_failures)


def test_classify_one_schema_failure_retries_once_then_review_queue():
    calls = []

    def flaky_call(system_prompt, user_prompt):
        calls.append(1)
        return _load_response("42962687_schema_invalid"), {"input_tokens": 1, "output_tokens": 1}

    rec = _by_pmid()["42962687"]
    result = classify.classify_one(rec, _rules_hints(rec), nz_access={}, call_llm=flaky_call, system_prompt="SYSTEM")
    assert len(calls) == 2  # one retry, exactly
    assert result.status == "review_queue"
    assert result.review_reason.startswith("schema_failure")


def test_classify_one_recovers_on_retry():
    responses = iter(["42962687_schema_invalid", "42962687_clean"])

    def recovering_call(system_prompt, user_prompt):
        return _load_response(next(responses)), {"input_tokens": 1, "output_tokens": 1}

    rec = _by_pmid()["42962687"]
    result = classify.classify_one(rec, _rules_hints(rec), nz_access={}, call_llm=recovering_call, system_prompt="SYSTEM")
    assert result.status == "unvetted"


def test_classify_one_applies_post_hoc_force_end_to_end():
    rec = _by_pmid()["41540105"]
    result = classify.classify_one(
        rec, _rules_hints(rec), nz_access={}, call_llm=_fake_call_llm("41540105_post_hoc"), system_prompt="SYSTEM",
    )
    assert result.status == "unvetted"
    assert result.output.appraisal.analysis == "post_hoc"
