# yir-engine — Endocrine Year in Review

Pipeline that produces the static page at `../yir/`. It is published at https://llama2468.github.io/bri-gest/yir/.

- `YIR_SPEC.md`: the build specification (v0.9). Start with its "Status and handover" section.
- `REVIEW_CHECKLIST.md`: the independent architecture/security/dependency review checklist (not yet actioned by anyone but the builder) — required before any public hosting.
- `CLAUDE.md`: conventions for Claude Code in this folder. The repo-root `CLAUDE.md` still applies.
- `template/index.src.html`: the page template. `build.py` replaces `/*DATA*/null` with the dataset JSON.
- `tests/fixtures/pilot_83.json`: the pilot dataset (83 included, 26 excluded, 109 screened; PubMed, 1 Jan – 26 Nov 2026).

## Iteration 1 progress

- **Steps 1–2 done and accepted** (27 Nov 2026): models (`src/yir/models.py`), config loaders, the journal list generated from Bri-gest with a sync test, C/S/A scoring (`score.py`), and Monte Carlo sensitivity (`sensitivity.py`). Checkpoint reviewed and accepted — `score.py`, `sensitivity.py`, `config/scoring.yaml` and `tests/golden/` stay frozen unless asked.
- **Step 3 done**: `harvest.py` (XML parsing + `build_esearch_term`), `dedupe.py`, `rules.py`. Recorded fixtures in `tests/fixtures/raw_xml/` (`scripts/record_fixtures.py`).
- **Step 4 done**: `classify.py` — one Anthropic tool-use call per paper, the §5 guards. Fixture LLM responses in `tests/fixtures/llm_responses/` are hand-authored (no `ANTHROPIC_API_KEY` here), clearly labelled as such.
- **Step 5 done**: `enrich.py` — OpenAlex + iCite, one call per stream. Real recorded responses in `tests/fixtures/enrich/` (`scripts/record_enrich_fixtures.py`). `config/journals_sjr.csv` is now populated (31/32 journals) from a real SCImago 2025 export Brian supplied — see `scripts/build_journals_sjr.py`; the raw export stays local (`.local-data/`, gitignored), only the derived table is committed.
- **Step 6 done**: `stream.py`, `select.py` (two-stage selection, journal caps, boundary report, triage queue), `build.py` + a rewritten `template/index.src.html` (two-stream tabs, C/S/A profile + rank bands, licence-gated abstracts). Core v0.2 scope only — the interactive weight explorer, year-selector UI, citation-list export and "new since last visit" are deferred, not dropped.
- **Step 7 done — iteration 1 is code-complete.** `cli.py` (`yir run --window current|<year>`) wires harvest → dedupe → rules → classify → stream → select → build; every network stage is injected, so the orchestration is fully tested offline (`tests/test_cli.py`) but has **never run live** — no `ANTHROPIC_API_KEY` in this environment. The run report (counts per stage, exclusion-by-rule, triage queue size, sensitivity warnings) is written to `runs/`. `scripts/check_retractions.py` is the light-pass retraction checker for banked years (§7a) — sets `retracted: true` and nothing else. `REVIEW_CHECKLIST.md` is the independent-review checklist the spec calls for before any public hosting; nothing on it is ticked yet.

```bash
cd yir-engine
pip install -e .[dev]
PYTHONPATH=src python -m pytest -q
PYTHONPATH=src python -m yir.checkpoint          # prints the step-2 scoring and sensitivity report
PYTHONPATH=src python -m yir.journals            # regenerate config/journals.yaml after changing the Bri-gest selector
PYTHONIOENCODING=utf-8 python scripts/build_journals_sjr.py --source <path>  # regenerate journals_sjr.csv from a fresh SCImago export
```

The attention prior J now reads SJR category percentiles (`config/journals_sjr.csv`) per journal, falling back to the IF-percentile method (`attention.journal_prior_source` in `config/scoring.yaml`) for any journal outside that table.

## Current state

No live run has produced a full-corpus page yet (`classify.py`'s/`cli.py`'s Anthropic call needs a key this environment doesn't have). `../yir/index.html` is a genuine step-6 demo build — real pipeline, real abstracts, real SJR-derived scores — over the 10 pilot papers with hand-filled appraisal/salience (`tests/fixtures/appraisal_10.json`), not the full 2026 corpus. `VERSION` is `yir-v0.2`. `cli.py` exists and is fully tested with injected fakes for every network stage, but `yir run` itself has never executed against live APIs end to end.

## How YIR differs from the Bri-gest digests

The Bri-gest digests render abstracts verbatim, with no AI content. YIR is different by design. It contains AI-assisted classification, take-homes, appraisal and scoring, and the page discloses this prominently; every record is `status: unvetted` until a human confirms it. In `public` display mode, full abstracts are licence-gated (spec section 7a) — shown only on a cc-*/public-domain licence, otherwise just the take-home, result and links.
