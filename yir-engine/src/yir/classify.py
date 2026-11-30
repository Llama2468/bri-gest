"""Classify: one Anthropic call per paper, strict JSON output, the §5 code guards (YIR_SPEC §5).

Non-negotiable (yir-engine CLAUDE.md): "guards before trust... on a failure, the record goes
to the review queue; never silently fix it." Two of the four §5 guards are, by the spec's own
design, deterministic *corrections* rather than failures (post_hoc, cross_trial) -- the other
two (numbers-in-result, evidence_quote verbatim) are failures that route to the review queue,
never silently patched.

`classify_one` takes `call_llm` as a parameter so tests can inject a fixture response instead
of calling Anthropic -- the live call (`call_llm_live`) is a thin, untested wrapper, per
"No live network calls in tests."
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Literal, Protocol

from jinja2 import Template
from pydantic import Field

from yir.harvest import Harvested
from yir.models import Domain, QType, Strict

MODEL_ID = "claude-sonnet-5"  # YIR_SPEC §5: "one Sonnet-class model for the whole call in iteration 1"

ENGINE = Path(__file__).resolve().parents[2]
PROMPTS = ENGINE / "prompts"

# Common INN pharmaceutical suffixes, for guard 4 (cross_trial). Not exhaustive -- a best-effort
# signal, not a drug-name NER system; see force_cross_trial.
_AGENT_SUFFIX_RE = re.compile(
    r"\b\w*(?:glutide|gliflozin|glinide|glitazone|mab|nib|tide|parib|statin|sartan|pril|olol|"
    r"azole|cycline|mycin|oxacin|vir|platin|taxel|rubicin|ciclib)\b",
    re.IGNORECASE,
)
_POST_HOC_RE = re.compile(r"post[- ]hoc|exploratory", re.IGNORECASE)


class ClassifyAppraisal(Strict):
    outcome_type: Literal["hard", "validated_surrogate", "unvalidated_surrogate", "na"]
    analysis: Literal["primary", "secondary", "post_hoc", "na"]
    masking: Literal["blinded", "open_objective", "open_subjective", "na"]
    events: int | None = None
    guideline_method: Literal["grade", "other", "none", "na"]
    sr_included_designs: Literal["rct", "mixed", "observational", "na"]
    sr_registered: Literal["yes", "no", "na"]
    sr_certainty_rating: Literal["yes", "no", "na"]
    evidence_quote: str | None = Field(default=None, description="<=25-word verbatim span from the abstract")


class ClassifySalience(Strict):
    relevance_7: int = Field(ge=1, le=7)
    newsworthy_7: int = Field(ge=1, le=7)
    rationale: str = Field(max_length=200)  # ~30 words


class ClassifyOutput(Strict):
    """The LLM's strict-JSON contract (YIR_SPEC §5 "Required outputs"). Deliberately excludes
    nz_available (config/nz_access.yaml, not the LLM) and anything scored/enriched later."""

    domain: Domain
    domains2: list[Domain] = Field(default_factory=list)
    qtype: QType
    tags: list[str] = Field(default_factory=list)
    take: str
    result: str
    cross_trial: bool
    industry: bool | None
    appraisal: ClassifyAppraisal
    salience: ClassifySalience


SCHEMA_PATH = ENGINE / "schema" / "paper_llm.json"


def write_schema() -> None:
    SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_PATH.write_text(json.dumps(ClassifyOutput.model_json_schema(), indent=2) + "\n", encoding="utf-8")


# -- Prompts ----------------------------------------------------------------------------------

def render_system_prompt(vocab: dict, validated_surrogates: list[str]) -> str:
    """Cached system prompt: the rubric and vocabularies, config-driven, no magic numbers."""
    template = (PROMPTS / "classify_system.jinja").read_text(encoding="utf-8")
    return Template(template).render(
        domains=vocab["domains"], qtypes=vocab["qtypes"], validated_surrogates=validated_surrogates,
    )


def abstract_text_of(record: Harvested) -> str:
    return "\n".join(f"{s.label}: {s.text}" for s in record.abstract_sections)


def render_user_prompt(record: Harvested, rules_hints: dict) -> str:
    template = (PROMPTS / "classify_user.jinja").read_text(encoding="utf-8")
    return Template(template).render(
        title=record.title, journal=record.journal_ta, epub=record.epub,
        pub_types=record.pub_types, mesh_major=[m.term for m in record.mesh if m.major],
        abstract=abstract_text_of(record), **rules_hints,
    )


# -- Guards (YIR_SPEC §5) -----------------------------------------------------------------

def _normalise_decimal_point(text: str) -> str:
    """Some journals (observed: Lancet-family titles) typeset the decimal point as U+00B7
    MIDDLE DOT ("5·9%"), not ".". Without normalising this, every decimal number in those
    abstracts would fail guard_numbers_in_result as a false positive."""
    return text.replace("·", ".")


_NUMBER_WORD_ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_NUMBER_WORD_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}
_NUMBER_WORD_RE = re.compile(
    r"\b(" + "|".join(sorted({*_NUMBER_WORD_ONES, *_NUMBER_WORD_TENS}, key=len, reverse=True)) + r")"
    r"(?:[\s-](" + "|".join(sorted(_NUMBER_WORD_ONES, key=len, reverse=True)) + r"))?\b",
    re.IGNORECASE,
)


def _words_to_digits(text: str) -> str:
    """Standard scientific-writing style spells out small counts ("Eighteen studies", "Seventy
    seven participants", "Twelve weeks") where the LLM (reasonably) reports the digit form --
    without this, guard_numbers_in_result would false-positive on every such paper. Applied to
    both sides (same pattern as _normalise_decimal_point) in case the model itself ever spells a
    number out. Deliberately covers only 0-99: these are common-word false-positive risk (e.g.
    "one", "two" as pronouns) traded for catching the much more common spelled-out-count case;
    genuinely fabricated multi-digit statistics (odds ratios, percentages, large Ns) are unaffected."""
    def repl(match: re.Match) -> str:
        first, second = match.group(1).lower(), match.group(2)
        value = _NUMBER_WORD_TENS.get(first, _NUMBER_WORD_ONES.get(first, 0))
        if second:
            value += _NUMBER_WORD_ONES.get(second.lower(), 0)
        return str(value)
    return _NUMBER_WORD_RE.sub(repl, text)


def guard_numbers_in_result(result: str, abstract_text: str) -> list[str]:
    """Guard 1: every number in `result` must appear in the abstract. Returns the numbers that
    don't (empty list = guard passes). A failure routes the record to the review queue."""
    result_n = _words_to_digits(_normalise_decimal_point(result))
    abstract_n = _words_to_digits(_normalise_decimal_point(abstract_text))
    return [n for n in re.findall(r"\d+(?:\.\d+)?", result_n) if n not in abstract_n]


_INVISIBLE_SPACE_RE = re.compile(r"[\s\xa0\u2000-\u200b\u202f\u2060\ufeff]+")

# Live run finding (2026-11-30): this field's outputs occasionally carry a short garbled/
# repeated fragment appended after an otherwise-correct verbatim quote (observed: 2-25 char
# artifacts like ".co.nz.co.nz", "', 'events': None" -- a strict-mode constrained-decoding
# boundary quirk on this nullable free-text field, confirmed stochastic across re-runs with no
# code change). Tolerating a SHORT trailing suffix catches this specific pattern without
# accepting a quote that's mostly fabricated: a genuinely long/degenerate corruption (observed:
# a ~60-char repeated-phrase loop) still fails because it exceeds _MAX_TRAILING_TRIM or eats too
# much of the quote's own length.
_MAX_TRAILING_TRIM = 40
_MIN_KEPT_RATIO = 0.6
_MIN_KEPT_LEN = 20


def _normalise_invisible_spaces(text: str) -> str:
    """Journal typesetting commonly inserts invisible Unicode spacing around numbers/units/
    punctuation (observed: U+2009 thin space in "-1.98 kg", U+202F narrow no-break space in
    "n = 51", U+00A0 non-breaking space in "RR = 1.49") that the LLM (reasonably)
    renders as a plain ASCII space when quoting. Collapsing all of these (and any run of ordinary
    whitespace) to a single space before comparison is a pure correctness fix, not a loosening --
    it recognises an actually-correct quote that only differs by invisible typography. Same
    pattern as _normalise_decimal_point, applied to both sides of the comparison."""
    return _INVISIBLE_SPACE_RE.sub(" ", text)


def guard_evidence_quote_verbatim(evidence_quote: str | None, abstract_text: str) -> bool:
    """Guard 2: evidence_quote must be a verbatim substring of the abstract, after normalising
    invisible Unicode spacing and tolerating a short trailing corruption artifact (see
    _normalise_invisible_spaces and _MAX_TRAILING_TRIM above). True = guard passes."""
    if evidence_quote is None:
        return True
    quote_n = _normalise_invisible_spaces(evidence_quote)
    abstract_n = _normalise_invisible_spaces(abstract_text)
    if quote_n in abstract_n:
        return True
    max_trim = min(_MAX_TRAILING_TRIM, len(quote_n))
    for trim in range(1, max_trim + 1):
        kept = len(quote_n) - trim
        if kept < _MIN_KEPT_LEN or kept < len(quote_n) * _MIN_KEPT_RATIO:
            break
        if quote_n[:kept] in abstract_n:
            return True
    return False


def force_post_hoc(analysis: str, haystack: str) -> str:
    """Guard 3 (deterministic correction, not a failure): forced to post_hoc when the title or
    abstract matches /post[- ]hoc|exploratory/i, regardless of what the LLM proposed."""
    return "post_hoc" if _POST_HOC_RE.search(haystack) else analysis


def force_cross_trial(take: str, cross_trial: bool, abstract_text: str) -> bool:
    """Guard 4 (deterministic correction, not a failure): a take-home naming an agent not
    studied in the trial forces cross_trial=True. Best-effort: flags any take-home word matching
    a common INN suffix that doesn't appear anywhere in the abstract. Catches a hallucinated/
    misattributed agent; does not catch a comparator that's named in the abstract but wrongly
    implied to be the studied arm -- that subtler case needs classify.py's human+LLM review."""
    if cross_trial:
        return True
    abstract_lower = abstract_text.lower()
    named_agents = {m.group(0).lower() for m in _AGENT_SUFFIX_RE.finditer(take)}
    return any(agent not in abstract_lower for agent in named_agents)


class GuardFailure(Strict):
    rule: Literal["numbers_in_result", "evidence_quote_verbatim"]
    detail: str


def run_guards(output: ClassifyOutput, record: Harvested) -> tuple[ClassifyOutput, list[GuardFailure]]:
    """Applies all four §5 guards. Returns the (possibly auto-corrected) output plus any
    failures of the two review-queue-triggering guards."""
    abstract_text = abstract_text_of(record)
    haystack = record.title + "\n" + abstract_text

    failures: list[GuardFailure] = []
    missing_numbers = guard_numbers_in_result(output.result, abstract_text)
    if missing_numbers:
        failures.append(GuardFailure(rule="numbers_in_result", detail=f"not found in abstract: {missing_numbers}"))
    if not guard_evidence_quote_verbatim(output.appraisal.evidence_quote, abstract_text):
        failures.append(GuardFailure(rule="evidence_quote_verbatim",
                                      detail=f"not a verbatim substring: {output.appraisal.evidence_quote!r}"))

    corrected = output.model_copy(deep=True)
    corrected.appraisal.analysis = force_post_hoc(corrected.appraisal.analysis, haystack)
    corrected.cross_trial = force_cross_trial(corrected.take, corrected.cross_trial, abstract_text)
    return corrected, failures


# -- nz_available (config/nz_access.yaml, never the LLM) -----------------------------------

def nz_available_lookup(tags: list[str], nz_access: dict) -> Literal["funded", "registered", "neither", "unknown"]:
    for tag in tags:
        value = nz_access.get(tag.lower())
        if value in ("funded", "registered", "neither"):
            return value
    return "unknown"


# -- Orchestration ----------------------------------------------------------------------------

class LLMCall(Protocol):
    def __call__(self, system_prompt: str, user_prompt: str) -> tuple[dict, dict]: ...  # (raw_json, usage)


class ClassifyResult(Strict):
    status: Literal["unvetted", "review_queue"]
    pmid: str
    output: ClassifyOutput | None = None
    nz_available: Literal["funded", "registered", "neither", "unknown"] = "unknown"
    proposed_by: str = MODEL_ID
    guard_failures: list[GuardFailure] = Field(default_factory=list)
    review_reason: str | None = None
    usage: dict = Field(default_factory=dict)


def classify_one(
    record: Harvested, rules_hints: dict, nz_access: dict, call_llm: LLMCall, *,
    system_prompt: str, model_id: str = MODEL_ID,
) -> ClassifyResult:
    """One paper, one call, one retry on schema failure, then the review queue. Never silently
    fixes a guard failure (yir-engine CLAUDE.md)."""
    user_prompt = render_user_prompt(record, rules_hints)

    last_error = ""
    for _attempt in range(2):
        raw, usage = call_llm(system_prompt, user_prompt)
        try:
            output = ClassifyOutput.model_validate(raw)
        except Exception as exc:  # noqa: BLE001 -- any schema failure retries once, then review queue
            last_error = str(exc)
            continue

        corrected, failures = run_guards(output, record)
        if failures:
            return ClassifyResult(
                status="review_queue", pmid=record.pmid, output=corrected, guard_failures=failures,
                review_reason="guard_failure", proposed_by=model_id, usage=usage,
            )
        return ClassifyResult(
            status="unvetted", pmid=record.pmid, output=corrected,
            nz_available=nz_available_lookup(corrected.tags, nz_access),
            proposed_by=model_id, usage=usage,
        )

    return ClassifyResult(status="review_queue", pmid=record.pmid, review_reason=f"schema_failure: {last_error}",
                           proposed_by=model_id)


_STRICT_UNSUPPORTED_KEYS = {
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "minItems", "maxItems",
}


def _strip_unsupported_strict_keys(schema: dict) -> dict:
    """Anthropic strict tool use rejects numeric/string-length JSON Schema constraints (YIR_SPEC
    classify.py note: pydantic's `ge`/`le`/`max_length` on ClassifySalience generate `minimum`/
    `maximum`/`maxLength`). Pydantic still enforces those at `ClassifyOutput.model_validate` time
    regardless of what we send on the wire, so stripping them here loses no real validation."""
    if isinstance(schema, dict):
        return {
            k: _strip_unsupported_strict_keys(v) for k, v in schema.items() if k not in _STRICT_UNSUPPORTED_KEYS
        }
    if isinstance(schema, list):
        return [_strip_unsupported_strict_keys(v) for v in schema]
    return schema


def call_llm_live(system_prompt: str, user_prompt: str, *, api_key: str, model_id: str = MODEL_ID) -> tuple[dict, dict]:
    """Live Anthropic call. Used only by the CLI (step 7) -- never exercised in tests."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    tool = {
        "name": "emit_classification",
        "description": "Emit the paper's taxonomy, take-home, appraisal and salience assessment.",
        "input_schema": _strip_unsupported_strict_keys(ClassifyOutput.model_json_schema()),
        "strict": True,
    }
    response = client.messages.create(
        model=model_id, max_tokens=2000, system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
        tools=[tool], tool_choice={"type": "tool", "name": "emit_classification"},
    )
    tool_use = next(b for b in response.content if b.type == "tool_use")
    usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
    return tool_use.input, usage


def log_run_usage(runs_dir: Path, run_id: str, results: list[ClassifyResult]) -> None:
    """Appends per-run token usage (YIR_SPEC §5: "Record per-run token usage in runs/<date>.json")."""
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{run_id}.json"
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"calls": []}
    for r in results:
        existing["calls"].append({"pmid": r.pmid, "status": r.status, "usage": r.usage, "proposed_by": r.proposed_by})
    existing["logged_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
