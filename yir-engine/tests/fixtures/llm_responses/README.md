# LLM response fixtures

These are **hand-authored, synthetic** fixtures, not recorded live Anthropic responses — this
environment has no `ANTHROPIC_API_KEY`. They exist to test `classify.py`'s validation and guard
logic (schema validation, the four §5 guards, retry-then-review-queue) against realistic-looking
output for real pilot papers, without a network call.

Before this engine is used for a live run, these should be supplemented (or replaced) with
actual recorded responses — analogous to `scripts/record_fixtures.py` for the PubMed XML — run
once with a real key, saved, and committed. See YIR_SPEC §5 and §13.

Each filename says what it's testing; see `tests/test_classify.py` for what each one exercises.
The JSON files are the raw tool-call payload shape only — no extra fields (the schema is strict).
