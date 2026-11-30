"""Build: render the scored, streamed dataset into ../yir/index.html (YIR_SPEC §3, §7, §7a, §12).

Core v0.2 scope only (decided when kicking off step 6): two-stream tabs, the C/S/A profile with
rank bands, licence-gated abstracts, sort/filter, and an updated Method tab. Deferred, not
dropped: the year selector (needs a banked year to actually switch to, §1b), copy-as-citation-
list, and "new since last visit" -- `template/index.src.html` stays on one embedded dataset
until those are built.

Refuses to overwrite a banked year's data file without `--force` (YIR_SPEC §1b).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from yir.models import Paper

ENGINE = Path(__file__).resolve().parents[2]
TEMPLATE = ENGINE / "template" / "index.src.html"
SITE_DIR = ENGINE.parent / "yir"
PAGE_VERSION = "yir-v0.2"

_OPEN_LICENSES_RE = re.compile(r"^(cc-|public-domain)", re.IGNORECASE)


class BankedYearImmutable(Exception):
    pass


def licence_gate_abstract(abstract: dict | None, license_: str | None, display_mode: str) -> tuple[dict | None, bool]:
    """YIR_SPEC §7a: in `public` mode, the full abstract shows only on a cc-*/public-domain
    licence; otherwise the card shows the structured take-home/result and links only. `private`
    mode (not publicly indexed) always shows the full abstract. Returns (abstract_or_None,
    gated: bool) -- `gated=True` tells the template to render the licence-gated notice."""
    if abstract is None:
        return None, False
    if display_mode == "private":
        return abstract, False
    if license_ and _OPEN_LICENSES_RE.match(license_):
        return abstract, False
    return None, True


def paper_to_dict(p: Paper, display_mode: str) -> dict:
    abstract, gated = licence_gate_abstract(p.abstract, p.license, display_mode)
    scores = p.scores
    return {
        "pmid": p.pmid, "doi": p.doi, "title": p.title, "acronym": p.acronym, "journal": p.journal,
        "tier": p.tier, "epub": p.epub, "design": p.design, "dclass": p.dclass, "phase": p.phase,
        "n": p.n, "domain": p.domain, "domains2": p.domains2, "qtype": p.qtype, "tags": p.tags,
        "take": p.take, "result": p.result, "cross_trial": p.cross_trial, "industry": p.industry,
        "co_published": p.co_published, "oa_status": p.oa_status, "license": p.license,
        "month": p.month, "abstract": abstract, "abstract_gated": gated,
        "scores": None if scores is None else {
            "C": scores.C, "S": scores.S, "A": scores.A, "composite": scores.composite,
            "rank": scores.rank, "rank_lo": scores.rank_lo, "rank_hi": scores.rank_hi, "p_topN": scores.p_topN,
        },
        "salience": None if p.salience is None else {
            "relevance_7": p.salience.relevance_7, "newsworthy_7": p.salience.newsworthy_7,
            "confirmed_by": p.salience.confirmed_by,
        },
        "links": {
            "pubmed": f"https://pubmed.ncbi.nlm.nih.gov/{p.pmid}/",
            "doi": f"https://doi.org/{p.doi}",
        },
    }


def build_dataset(
    streams: dict[str, dict], excluded: list[dict], meta: dict, site_cfg: dict, stream_labels: dict,
) -> dict:
    """`streams[key]` = {"papers": [Paper...], "boundary_report": [...], "skipped_for_cap": [...]}."""
    display_mode = site_cfg.get("display_mode", "public")
    out_streams = {}
    for key, s in streams.items():
        rows = sorted(
            (paper_to_dict(p, display_mode) for p in s["papers"]),
            key=lambda d: (d["scores"] or {}).get("rank") or 10**9,
        )
        out_streams[key] = {
            "label": stream_labels.get(key, key), "papers": rows,
            "boundary_report": s.get("boundary_report", []), "skipped_for_cap": s.get("skipped_for_cap", []),
        }
    return {"meta": meta, "streams": out_streams, "excluded": excluded}


def render_html(dataset: dict, *, version: str = PAGE_VERSION, template_path: Path = TEMPLATE) -> str:
    template_text = template_path.read_text(encoding="utf-8")
    data_json = json.dumps(dataset, ensure_ascii=False).replace("</", "<\\/")
    html = template_text.replace("/*DATA*/null", data_json, 1)
    html = re.sub(r"var VERSION='[^']*';", f"var VERSION='{version}';", html, count=1)
    return html


def write_output(
    html: str, dataset: dict, *, window_key: str, out_dir: Path = SITE_DIR,
    banked_years_cfg: dict | None = None, force: bool = False,
) -> dict:
    """Writes index.html (the published page, always the current window) plus
    data/yir_<window_key>.json (raw dataset). Refuses to overwrite a `banked` window's data
    file without `force=True` (YIR_SPEC §1b) -- banked years are frozen once built."""
    banked_years_cfg = banked_years_cfg or {}
    entry = banked_years_cfg.get(window_key)
    data_path = out_dir / "data" / f"yir_{window_key}.json"
    if entry and entry.get("status") == "banked" and data_path.exists() and not force:
        raise BankedYearImmutable(
            f"window '{window_key}' is banked; re-run with force=True and a logged reason to overwrite {data_path}"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "data").mkdir(parents=True, exist_ok=True)
    index_path = out_dir / "index.html"
    index_path.write_text(html, encoding="utf-8")
    data_path.write_text(json.dumps(dataset, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"index": index_path, "data": data_path, "written_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
