"""Enrich: Stage 2 finalists only -- one OpenAlex call and one iCite call per stream
(YIR_SPEC §1a, §3, §6.3). Journal attention prior (J) from SJR category percentiles once
config/journals_sjr.csv is populated; falls back to the existing IF-percentile method
(journals.if_percentiles) until then -- see README for why it isn't switched yet.

Pure parsing/computation lives here and is what tests exercise against recorded fixtures
(tests/fixtures/enrich/, from scripts/record_enrich_fixtures.py). The live fetches are thin,
untested wrappers, per "No live network calls in tests."
"""
from __future__ import annotations

import csv
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

from yir.models import Strict

OPENALEX_URL = "https://api.openalex.org/works"
ICITE_URL = "https://icite.od.nih.gov/api/pubs"
ENGINE = Path(__file__).resolve().parents[2]
SJR_CSV = ENGINE / "config" / "journals_sjr.csv"


class OpenAlexEnrichment(Strict):
    doi: str
    cites: int
    oa_status: str | None = None
    license: str | None = None
    oa_url: str | None = None
    publication_date: str | None = None


class ICiteEnrichment(Strict):
    pmid: str
    citation_count: int | None = None
    rcr: float | None = None
    rcr_provisional: bool = False
    apt: float | None = None
    cited_by_clin: int | None = None


def normalise_doi(doi_or_url: str) -> str:
    """OpenAlex returns DOIs lower-cased (e.g. "10.1056/NEJMoa2604169" comes back as
    "10.1056/nejmoa2604169") -- a naive dict lookup keyed by our PubMed-cased DOI would
    silently miss every match. Callers must normalise their own DOI before looking up a result
    from parse_openalex_response, which keys its dict the same way."""
    return doi_or_url.removeprefix("https://doi.org/").lower()


def parse_openalex_response(data: dict) -> dict[str, OpenAlexEnrichment]:
    """YIR_SPEC §7a: licence comes from primary_location.license, else best_oa_location.license.
    Keyed by normalise_doi(doi) -- see its docstring."""
    out: dict[str, OpenAlexEnrichment] = {}
    for rec in data.get("results", []):
        doi = normalise_doi(rec["doi"])
        primary = rec.get("primary_location") or {}
        best_oa = rec.get("best_oa_location") or {}
        oa = rec.get("open_access") or {}
        out[doi] = OpenAlexEnrichment(
            doi=doi, cites=rec.get("cited_by_count", 0),
            oa_status=oa.get("oa_status"),
            license=primary.get("license") or best_oa.get("license"),
            oa_url=oa.get("oa_url"),
            publication_date=rec.get("publication_date"),
        )
    return out


def parse_icite_response(data: dict) -> dict[str, ICiteEnrichment]:
    """YIR_SPEC §3: "treat RCR under 12 months as provisional" -- iCite's own `provisional`
    flag, kept as-is (not re-derived from age; iCite's definition isn't documented as being
    exactly "under 12 months", so this doesn't assume it is)."""
    out: dict[str, ICiteEnrichment] = {}
    for rec in data.get("data", []):
        pmid = str(rec["pmid"])
        out[pmid] = ICiteEnrichment(
            pmid=pmid, citation_count=rec.get("citation_count"),
            rcr=rec.get("relative_citation_ratio"), rcr_provisional=bool(rec.get("provisional", False)),
            apt=rec.get("apt"), cited_by_clin=rec.get("cited_by_clin"),
        )
    return out


def fetch_openalex_live(dois: list[str], email: str | None = None, api_key: str | None = None) -> dict:
    """Live OpenAlex call -- used only by the CLI (step 7). One call per stream (<=100 DOIs,
    YIR_SPEC §1a); never exercised in tests."""
    params = {
        "filter": "doi:" + "|".join(dois),
        "select": "doi,cited_by_count,publication_date,open_access,primary_location,best_oa_location",
        "per_page": 100,
    }
    if email:
        params["mailto"] = email
    if api_key:
        params["api_key"] = api_key
    url = OPENALEX_URL + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read())


def fetch_icite_live(pmids: list[str]) -> dict:
    """Live iCite call -- used only by the CLI (step 7); never exercised in tests."""
    url = ICITE_URL + "?" + urllib.parse.urlencode({"pmids": ",".join(pmids)})
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read())


def fetch_icite_live_batched(pmids: list[str]) -> dict:
    """iCite in batches of <=400 PMIDs (yir-engine CLAUDE.md rate limits), merging `data`."""
    merged: dict = {"data": []}
    for i in range(0, len(pmids), 400):
        batch = fetch_icite_live(pmids[i : i + 400])
        merged["data"].extend(batch.get("data", []))
        time.sleep(0.2)
    return merged


# -- Percentiles (YIR_SPEC §6.3) ---------------------------------------------------------------

def percentile_rank(values: dict[str, float]) -> dict[str, float]:
    """Mid-rank percentile in (0, 1], ties sharing the average rank. Same method as
    journals.if_percentiles, reused here for both the citation and RCR cohorts."""
    items = sorted(values.items(), key=lambda kv: kv[1])
    n = len(items)
    out: dict[str, float] = {}
    for rank, (key, value) in enumerate(items):
        ties = [i for i, (_, v) in enumerate(items) if v == value]
        out[key] = (sum(ties) / len(ties) + 1) / n
    return out


# -- Journal prior J: SJR once populated, else the existing IF-percentile fallback -----------

def load_sjr_percentiles(path: Path = SJR_CSV) -> dict[str, float]:
    """31 of the 32 Bri-gest journals, derived from a real SCImago 2025 Medicine export via
    scripts/build_journals_sjr.py (YIR_SPEC §14: scimagojr.com blocks programmatic access, so
    this was a manual export, not fetched by code). "Endocrinology" (the journal) has no entry
    -- it isn't classified under Medicine in SCImago -- and correctly falls back to the
    IF-percentile method in journal_prior() below. Returns {} if the file is ever missing."""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as fh:
        return {row["ta"]: float(row["sjr_percentile"]) for row in csv.DictReader(fh) if row.get("sjr_percentile")}


def journal_prior(ta: str, sjr_percentiles: dict[str, float], if_percentiles: dict[str, float]) -> tuple[float | None, str]:
    """Returns (J, source_label). SJR when available for this journal, else the IF-percentile
    fallback (config/scoring.yaml `attention.journal_prior_source` stays "if_percentile_within_
    brigest" until journals_sjr.csv has real data for the whole journal list)."""
    if ta in sjr_percentiles:
        return sjr_percentiles[ta], "sjr_category_percentile"
    if ta in if_percentiles:
        return if_percentiles[ta], "if_percentile_within_brigest"
    return None, "unavailable"


# -- K: citation percentile, switching to RCR percentile at >=12 months (YIR_SPEC §6.3) ------

def select_K(cites_pct: float | None, rcr_pct: float | None, months_since_epub: float) -> float | None:
    """K = article citation percentile; switches to the RCR percentile within the corpus once
    RCR exists and the paper is >=12 months old. Returns None only if neither is available."""
    if months_since_epub >= 12 and rcr_pct is not None:
        return rcr_pct
    return cites_pct if cites_pct is not None else rcr_pct


def months_since(epub: str, as_of: str) -> float:
    y1, m1, d1 = (int(x) for x in epub.split("-"))
    y2, m2, d2 = (int(x) for x in as_of.split("-"))
    return max(0.0, (y2 - y1) * 12 + (m2 - m1) + (d2 - d1) / 30.4)


def build_attention_fields(
    *, epub: str, as_of: str, journal_pct: float | None,
    openalex: OpenAlexEnrichment | None, icite: ICiteEnrichment | None,
    cites_pct_cohort: float | None, rcr_pct_cohort: float | None,
) -> dict:
    """Assembles a dict matching the `Attention` model (models.py) from enrichment data plus
    the two percentile cohorts the caller computed across the finalist set (percentile_rank)."""
    m = months_since(epub, as_of)
    return {
        "journal_pct": journal_pct,
        "cites": openalex.cites if openalex else (icite.citation_count if icite else None),
        "cites_pct_cohort": select_K(cites_pct_cohort, rcr_pct_cohort, m),
        "rcr": icite.rcr if icite else None,
        "apt": icite.apt if icite else None,
        "cited_by_clin": icite.cited_by_clin if icite else None,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
