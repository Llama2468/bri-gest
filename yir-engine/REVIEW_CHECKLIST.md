# Independent review checklist — end of iteration 1

Per `CLAUDE.md`'s owner preferences: "independent architecture, security and dependency review
before anything is hosted publicly." This is that checklist, written by the builder (Claude
Code) for someone else to actually go through — not a self-certification. Iteration 1 (steps
1–7) is code-complete as of 30 Nov 2026; nothing in this list has been independently reviewed
yet.

## Known gaps, flagged up front (not hidden in the detail below)

- [ ] **`classify.py`'s live Anthropic call has never run against the real API.** No `ANTHROPIC_API_KEY` exists in this dev/CI environment. `call_llm_live`'s tool-use request shape is correct per the SDK's type signatures, but the first real call should be watched closely and budget-capped (start with a handful of papers, not the full corpus).
- [ ] **The esearch design/domain filter (`taxonomy.py`) is a first draft**, validated against the 83-paper pilot set (81/83 correctly reproduced) but not reviewed by a second clinician. The MeSH-major-topic term lists, the category-priority mapping for SJR percentiles, and the 60-day fallback window are all judgment calls documented in code comments, not settled methodology.
- [ ] **Two documented residual false-positive classes exist and are *not* filtered**: (a) a paper whose major MeSH topic is genuinely a disease (e.g. "Diabetes Mellitus, Type 2") but the paper itself isn't about that disease (population-tagging, not focus-tagging); (b) a design-eligible-looking paper PubMed itself under-tags. Both rely on the human triage queue (§6.5) to catch, not on code.
- [ ] **The co-publication dedup rule (`dedupe.py`, normalised-title + journal-priority tie-break) is a heuristic pending editorial sign-off** — it reproduces the pilot's three known cases correctly but hasn't been reviewed as a general policy.
- [ ] **No UI currently surfaces a `retracted` flag.** `scripts/check_retractions.py` sets it on a banked year's data file, but the year-selector UI that would read banked-year data doesn't exist yet (deferred in step 6) — a retraction would currently be invisible to a reader.

## Architecture

- [ ] Confirm every live-network call is reachable only through the small set of `*_live`/`fetch_*_live` functions named in each module's docstring (`harvest.py`, `enrich.py`, `classify.py`, `cli.py`, `scripts/record_fixtures.py`, `scripts/record_enrich_fixtures.py`, `scripts/check_retractions.py`) — no network call hiding elsewhere.
- [ ] Review the §5 guard split: `guard_numbers_in_result` and `guard_evidence_quote_verbatim` route a record to the review queue on failure; `force_post_hoc` and `force_cross_trial` silently correct instead. Confirm this is still the intended policy (it's the spec's own design, §5), not an oversight.
- [ ] Confirm `score.py`, `sensitivity.py`, `config/scoring.yaml` and `tests/golden/` are genuinely untouched by steps 3–7 (`git diff` against the step-2 commit) — they were deliberately treated as frozen throughout.
- [ ] Confirm banked-year immutability is enforced at every write path: `build.write_output` (raises `BankedYearImmutable` without `--force`) and `scripts/check_retractions.py` (only ever sets the `retracted` field, nothing else, on any year including banked ones).
- [ ] Confirm `cli.run_pipeline`'s dependency-injection boundaries (`harvest_group`, `classify_fetch`, `fetch_openalex`, `fetch_icite`) are the *only* places `main()` wires in live code — the orchestration itself (window resolution, dedupe, streaming, selection, report assembly) has no network dependency.

## Security

- [ ] No secrets committed: `.env`, `yir-engine/.local-data/` (the raw SCImago export) and `data/raw/` are gitignored. Check `git log -p -- '*.env'` and similar for any historical accidental commit, not just the current working tree.
- [ ] All external calls target a fixed, small host list (`eutils.ncbi.nlm.nih.gov`, `api.openalex.org`, `icite.od.nih.gov`, `api.anthropic.com`) — no URL is ever built from PubMed/OpenAlex-returned text.
- [ ] `doiLink`/`pmLink` in the template regex-validate a DOI/PMID before rendering it as a link (`DOI_RE`, `PMID_RE`); `esc()` escapes every PubMed/LLM-sourced string before insertion into HTML. Spot-check that every render path in `build.py`/the template actually uses these, not a raw string interpolation.
- [ ] The embedded dataset JSON is escaped with `.replace("</", "<\\/")` before being inlined into the page's `<script>` block (`build.render_html`), specifically to stop a crafted title/abstract from breaking out of the script tag. Tested against a literal `</script><script>` payload (`tests/test_build.py`); an independent reviewer should try a wider set of case/encoding variants.
- [ ] Confirm the LLM's raw JSON output never reaches the page without going through `ClassifyOutput`'s strict pydantic schema first (`extra="forbid"`) — no unvalidated LLM field is ever rendered.

## Dependencies

- [ ] `pyproject.toml` pins almost nothing beyond `pydantic>=2`. Decide whether to pin exact versions before any scheduled/automated run (a silent dependency upgrade could change `anthropic`'s tool-use request/response shape without warning).
- [ ] `lxml` and `httpx` are declared dependencies but unused — everything built uses stdlib `xml.etree.ElementTree` and `urllib.request` instead. Confirm this is deliberate (smaller footprint) and either use them or drop them.
- [ ] Review the installed `anthropic` SDK version against Anthropic's current changelog before the first live `classify.py` run — `call_llm_live`'s tool-use call has never been exercised against a real response.
- [ ] Confirm the CI Node version (`.github/workflows/yir-engine-tests.yml` doesn't currently pin one explicitly for `check-syntax.js`) matches what's used for local syntax checks.

## Data and licensing (not a lawyer's sign-off — the spec says to get one before launch, §7a)

- [ ] Re-confirm the `public` display-mode licence gate (full abstract only on a cc-\*/public-domain OpenAlex licence) actually satisfies NLM's PubMed reuse terms for this use case.
- [ ] Confirm `config/journals_sjr.csv` (31 rows: journal name, SCImago category, a derived percentile) is a permissible redistribution under SCImago's terms, even though the raw bulk export it was derived from is never committed or redistributed.
- [ ] OpenAlex (CC0) and iCite (public NIH tool) data reuse is low-risk by design; confirm no change to that status before relying on it further.
