"""`yir run --window current|<year>` -- the full pipeline, end to end (YIR_SPEC §3, §9, §13 step 7).

Wires harvest -> dedupe -> rules -> classify -> stream -> select -> build. The three
live-network stages (harvest per journal group, classify's LLM call, enrich's OpenAlex/iCite
fetch) are injected, defaulting to each module's own real live wrapper -- so run_pipeline's
orchestration is fully testable offline (tests/test_cli.py); only main() touches the network.

ANTHROPIC_API_KEY is required for a real run (classify_paper_live). This repo's CI/dev
environment has no such key, so run_pipeline has never been exercised against the live
Anthropic API -- only against injected fakes. Flagged, not hidden.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import yaml

from yir import build, rules
from yir import classify as classify_mod
from yir import dedupe as dedupe_mod
from yir import enrich as enrich_mod
from yir import harvest as harvest_mod
from yir import journals as journals_mod
from yir import select as select_mod
from yir import stream as stream_mod
from yir.harvest import Harvested
from yir.models import Appraisal, Paper, Salience, Scores

ENGINE = Path(__file__).resolve().parents[2]
CONFIG_DIR = ENGINE / "config"
RUNS_DIR = ENGINE / "runs"
STREAM_LABELS = {"diabetes_metabolism": "Diabetes & Metabolism", "endocrinology": "Endocrinology"}

HarvestGroupFetch = Callable[[list[str], str, dict], list[Harvested]]
ClassifyFetch = Callable[[Harvested, dict], classify_mod.ClassifyResult]
EnrichFetch = Callable[[list[str]], dict]


def load_configs() -> dict:
    def y(name: str) -> dict:
        return yaml.safe_load((CONFIG_DIR / name).read_text(encoding="utf-8"))
    return {
        "corpus": y("corpus.yaml"), "scoring": y("scoring.yaml"), "site": y("site.yaml"),
        "vocab": y("vocab.yaml"), "nz_access": y("nz_access.yaml") or {},
    }


def resolve_window(window_key: str, corpus_cfg: dict, *, today: date | None = None) -> dict:
    """"current" -> a rolling window ending today; a banked year -> its fixed calendar range
    (YIR_SPEC §1b)."""
    if window_key == "current":
        today = today or date.today()
        months_back = corpus_cfg["current_window"]["months_back"]
        start = today - timedelta(days=round(30.44 * months_back))
        return {"from": start.isoformat(), "to": today.isoformat()}
    banked = corpus_cfg["banked_years"].get(window_key)
    if banked is None:
        raise SystemExit(f"unknown window '{window_key}': not \"current\" and not in corpus.yaml banked_years")
    return {"from": banked["from"], "to": banked["to"]}


def journal_tier(impact_factor: float) -> str:
    """Display-only journal tier (not read by scoring -- C/S/A replaced the pilot's tier-based
    score). Simple IF threshold; not a methodology claim."""
    if impact_factor >= 15:
        return "A"
    if impact_factor >= 5:
        return "B"
    return "C"


# -- Stage 1: harvest ---------------------------------------------------------------------------

def harvest_journal_group_live(journal_tas: list[str], route: str, window: dict) -> list[Harvested]:
    """Live esearch + efetch for one journal group. Used only by main(); never exercised in tests."""
    email = os.environ["NCBI_EMAIL"]
    api_key = os.environ.get("NCBI_API_KEY")
    term = harvest_mod.build_esearch_term(journal_tas, route, window)
    pmids = harvest_mod.esearch_live(term, email, api_key)
    return harvest_mod.fetch_live(pmids, email, api_key) if pmids else []


def harvest_all_groups(window: dict, harvest_group: HarvestGroupFetch) -> list[Harvested]:
    """One call per Bri-gest journal group (YIR_SPEC §2 table), deduplicated by pmid."""
    seen: dict[str, Harvested] = {}
    for g in journals_mod.load():
        tas = [j["ta"] for j in g["journals"]]
        for rec in harvest_group(tas, g["route"], window):
            seen[rec.pmid] = rec
    return list(seen.values())


# -- Stage 2/3: dedupe + rules hints --------------------------------------------------------------

def build_rules_hints(record: Harvested, scoring_cfg: dict) -> dict:
    validated_surrogates = scoring_cfg["credibility"]["validated_surrogates"]
    return {
        "dclass": rules.classify_design(record.pub_types), "phase": rules.extract_phase(record.pub_types),
        "n_hint": rules.n_hint(record.abstract_sections), "domain_hint": rules.domain_hint(record.mesh),
        "outcome_hint": rules.outcome_hint(record.abstract_sections, validated_surrogates),
        "funding_statement": rules.funding_statement(record.abstract_sections),
        "registry_ids": rules.registry_ids(record),
    }


# -- Stage 4: classify -> Paper -------------------------------------------------------------------

def harvested_to_paper(record: Harvested, result: classify_mod.ClassifyResult, if_pct: dict[str, float]) -> Paper | None:
    """None if still in the review queue (schema/guard failure) -- not part of the corpus yet."""
    if result.status != "unvetted" or result.output is None:
        return None
    out = result.output
    dclass = rules.classify_design(record.pub_types)
    epub = record.epub or "1970-01-01"
    return Paper(
        pmid=record.pmid, doi=record.doi or "", title=record.title, journal=record.journal_ta,
        tier=journal_tier(if_pct.get(record.journal_ta, 0.0) * 100), epub=epub, date_note=record.date_note,
        design=dclass, dclass=dclass, phase=rules.extract_phase(record.pub_types),
        domain=out.domain, domains2=out.domains2, qtype=out.qtype, tags=out.tags,
        take=out.take, result=out.result, cross_trial=out.cross_trial, industry=out.industry,
        appraisal=Appraisal(**out.appraisal.model_dump()),
        salience=Salience(
            relevance_7=out.salience.relevance_7, newsworthy_7=out.salience.newsworthy_7,
            nz_available=result.nz_available, rationale=out.salience.rationale, proposed_by=result.proposed_by,
            llm_original={"relevance_7": out.salience.relevance_7, "newsworthy_7": out.salience.newsworthy_7},
        ),
        abstract={
            "sections": [{"label": s.label, "text": s.text} for s in record.abstract_sections],
            "copyright": record.abstract_copyright, "source": "PubMed efetch",
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
        month=epub[:7],
    )


def _load_checkpoint(checkpoint_path: Path | None) -> dict[str, classify_mod.ClassifyResult]:
    if checkpoint_path is None or not checkpoint_path.exists():
        return {}
    done: dict[str, classify_mod.ClassifyResult] = {}
    for line in checkpoint_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            result = classify_mod.ClassifyResult.model_validate_json(line)
            done[result.pmid] = result
    return done


def classify_all(
    records: list[Harvested], scoring_cfg: dict, if_pct: dict[str, float], classify_fetch: ClassifyFetch,
    *, checkpoint_path: Path | None = None,
) -> tuple[list[Paper], list[dict], list[str]]:
    """Returns (papers, review_queue_entries, guard_failed_pmids). `classify_fetch` already has
    nz_access and the system prompt bound in (see main()'s closure) -- not re-passed here.

    `checkpoint_path`, if given, persists each ClassifyResult as it completes (one JSON object
    per line, keyed by pmid) and is read first to skip already-classified records. A live run's
    only metered, billable, failure-prone stage is classify -- harvest/dedupe/rules are free and
    enrich/select/build are deterministic given the papers -- so this is the one stage worth
    resuming rather than losing entirely if the process dies partway through (e.g. hitting a
    billing/credit limit). None (the default, used by every existing call site and test) disables
    checkpointing entirely -- no behavior change."""
    done = _load_checkpoint(checkpoint_path)
    papers: list[Paper] = []
    review_queue: list[dict] = []
    guard_failed: list[str] = []
    checkpoint_file = checkpoint_path.open("a", encoding="utf-8") if checkpoint_path else None
    try:
        for record in records:
            cached = done.get(record.pmid)
            if cached is not None:
                result = cached
            else:
                hints = build_rules_hints(record, scoring_cfg)
                result = classify_fetch(record, hints)
                if checkpoint_file is not None:
                    checkpoint_file.write(result.model_dump_json() + "\n")
                    checkpoint_file.flush()
            if result.status == "review_queue":
                review_queue.append({
                    "pmid": record.pmid, "title": record.title, "reason": result.review_reason,
                    "guard_failures": [f.model_dump() for f in result.guard_failures],
                })
                if result.review_reason == "guard_failure":
                    guard_failed.append(record.pmid)
                continue
            paper = harvested_to_paper(record, result, if_pct)
            if paper:
                papers.append(paper)
    finally:
        if checkpoint_file is not None:
            checkpoint_file.close()
    return papers, review_queue, guard_failed


# -- Full pipeline ---------------------------------------------------------------------------------

def run_pipeline(
    window_key: str, configs: dict, *, harvest_group: HarvestGroupFetch, classify_fetch: ClassifyFetch,
    fetch_openalex: EnrichFetch, fetch_icite: EnrichFetch, as_of: str,
    force: bool = False, site_dir: Path | None = None, window_override: dict | None = None,
    checkpoint_path: Path | None = None,
) -> dict:
    """`classify_fetch` must already have nz_access and the rendered system prompt bound in
    (see main()'s closure) -- run_pipeline itself is prompt-agnostic.

    `window_override` bypasses `resolve_window` with an explicit {"from", "to"} dict. Not exposed
    on the CLI (YIR_SPEC's windows are strictly "current" or a named banked year) -- it exists so
    a one-off verification script can run the real pipeline over a short, cheap live date range
    before trusting a full `--window current` run. `window_key` still only names the report/output
    file in that case; it is never looked up in `corpus_cfg["banked_years"]`, so pass something
    that isn't "current" or a real banked year name to avoid confusing provenance.

    `checkpoint_path` is forwarded to classify_all (see its docstring) and deleted once this
    function returns successfully -- a checkpoint only outlives a run that didn't finish, so the
    next invocation resumes from it; a clean run never leaves a stale cache behind."""
    corpus_cfg, scoring_cfg, site_cfg = configs["corpus"], configs["scoring"], configs["site"]
    window = window_override or resolve_window(window_key, corpus_cfg)

    harvested = harvest_all_groups(window, harvest_group)
    kept, excluded_log = dedupe_mod.dedupe(harvested, window)

    if_pct = journals_mod.if_percentiles(journals_mod.load())
    papers, review_queue, guard_failed = classify_all(
        kept, scoring_cfg, if_pct, classify_fetch, checkpoint_path=checkpoint_path,
    )

    streamed = stream_mod.assign_streams(papers, corpus_cfg)
    sjr = enrich_mod.load_sjr_percentiles()
    for p in streamed:
        j_value, _source = enrich_mod.journal_prior(p.journal, sjr, if_pct)
        p.attention.journal_pct = round(j_value, 4) if j_value is not None else None

    stage_reports: dict[str, dict] = {}
    by_stream: dict[str, dict] = {}
    for key in STREAM_LABELS:
        stream_papers = [p for p in streamed if p.stream == key]
        if not stream_papers:
            by_stream[key] = {"papers": [], "boundary_report": [], "skipped_for_cap": []}
            continue
        s1 = select_mod.stage1_select(stream_papers, scoring_cfg, corpus_cfg, as_of, guard_failed_pmids=set(guard_failed))
        finalists = [p for p in stream_papers if p.pmid in s1["finalist_pmids"]]
        s2 = select_mod.stage2_enrich_and_rerank(
            finalists, scoring_cfg, as_of, fetch_openalex=fetch_openalex, fetch_icite=fetch_icite,
            journal_pct_of={p.journal: p.attention.journal_pct for p in finalists},
        )
        band_by_pmid = {r["pmid"]: r for r in s2["sensitivity"]["per_paper"]}
        for p in s2["papers"]:
            row = next(r for r in s2["stage2_rows"] if r["pmid"] == p.pmid)
            band = band_by_pmid[p.pmid]
            p.scores = Scores(C=row["C"], S=row["S"], A=row["A"], composite=row["composite"],
                               rank=band["rank"], rank_lo=band["rank_lo"], rank_hi=band["rank_hi"],
                               p_topN=band["p_topN"], scoring_version=scoring_cfg["scoring_version"])
        by_stream[key] = {"papers": s2["papers"], "boundary_report": s1["boundary_report"], "skipped_for_cap": s1["skipped_for_cap"]}
        stage_reports[key] = {
            "stage1_candidates": len(stream_papers), "finalists": len(finalists),
            "skipped_for_cap": len(s1["skipped_for_cap"]), "triage_queue": len(s1["triage_queue"]),
            "warnings": s2["sensitivity"]["warnings"],
        }

    meta = {"window": f"{window['from']} to {window['to']}", "as_of": as_of, "screened": len(harvested),
            "scoring_version": scoring_cfg["scoring_version"], "weights": scoring_cfg["composite"]["weights"]}
    excluded_dicts = [e.as_dict() for e in excluded_log]
    dataset = build.build_dataset(by_stream, excluded_dicts, meta, site_cfg, STREAM_LABELS)
    html = build.render_html(dataset)
    written = build.write_output(
        html, dataset, window_key=window_key, out_dir=site_dir or (ENGINE.parent / "yir"),
        banked_years_cfg=corpus_cfg.get("banked_years"), force=force,
    )

    report = {
        "window": window_key, "as_of": as_of,
        "counts": {
            "harvested": len(harvested), "kept_after_dedupe": len(kept), "excluded_by_dedupe": len(excluded_log),
            "classified_ok": len(papers), "review_queue": len(review_queue),
        },
        "exclusion_by_rule": _count_by(excluded_log, lambda e: e.rule_id),
        "per_stream": stage_reports, "review_queue_size": len(review_queue),
        "written": {k: str(v) for k, v in written.items()},
    }
    if checkpoint_path is not None:
        checkpoint_path.unlink(missing_ok=True)
    return report


def _count_by(items: list, key_fn) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        k = key_fn(item)
        out[k] = out.get(k, 0) + 1
    return out


def write_run_report(report: dict, runs_dir: Path = RUNS_DIR) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{time.strftime('%Y-%m-%d', time.gmtime())}-{report['window']}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


# -- main ---------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="yir")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the pipeline for one window")
    run.add_argument("--window", required=True, help='"current" or a banked year, e.g. "2025"')
    run.add_argument("--force", action="store_true", help="overwrite a banked year's data (logs a reason)")
    run.add_argument("--reason", default=None, help="required with --force on a banked year")
    run.add_argument("--incremental", action="store_true", help="not implemented (iteration 2)")
    args = parser.parse_args(argv)

    if args.incremental:
        raise SystemExit("--incremental is iteration 2 scope; not implemented")
    if args.force and not args.reason:
        raise SystemExit("--force requires --reason (logged against a banked year, YIR_SPEC §1b)")

    for key in ("NCBI_EMAIL", "ANTHROPIC_API_KEY"):
        if not os.environ.get(key):
            raise SystemExit(f"{key} is required for a live run")

    configs = load_configs()
    system_prompt = classify_mod.render_system_prompt(configs["vocab"], configs["scoring"]["credibility"]["validated_surrogates"])
    anthropic_key = os.environ["ANTHROPIC_API_KEY"]
    openalex_key = os.environ.get("OPENALEX_API_KEY")
    openalex_email = os.environ.get("OPENALEX_EMAIL")

    def classify_fetch(record: Harvested, hints: dict) -> classify_mod.ClassifyResult:
        def call_llm(system_prompt: str, user_prompt: str) -> tuple[dict, dict]:
            return classify_mod.call_llm_live(system_prompt, user_prompt, api_key=anthropic_key)
        return classify_mod.classify_one(record, hints, configs["nz_access"], call_llm, system_prompt=system_prompt)

    checkpoint_path = RUNS_DIR / "checkpoints" / f"classify-{args.window}-{date.today().isoformat()}.jsonl"
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    if checkpoint_path.exists():
        print(f"resuming from checkpoint: {checkpoint_path} ({len(checkpoint_path.read_text(encoding='utf-8').splitlines())} records already classified)")

    report = run_pipeline(
        args.window, configs,
        harvest_group=harvest_journal_group_live, classify_fetch=classify_fetch,
        fetch_openalex=lambda dois: enrich_mod.fetch_openalex_live(dois, openalex_email, openalex_key),
        fetch_icite=enrich_mod.fetch_icite_live_batched,
        as_of=date.today().isoformat(), force=args.force, checkpoint_path=checkpoint_path,
    )
    if args.force:
        report["force_reason"] = args.reason
    path = write_run_report(report)
    print(json.dumps(report, indent=2))
    print(f"\nrun report written to {path}")


if __name__ == "__main__":
    main()
