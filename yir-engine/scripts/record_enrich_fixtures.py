"""Record real OpenAlex + iCite responses for enrich.py tests (YIR_SPEC v0.8, step 5).

A live-network script, same shape as scripts/record_fixtures.py: run it once, review the diff,
commit tests/fixtures/enrich/. No test ever calls OpenAlex or iCite directly.

    PYTHONIOENCODING=utf-8 python scripts/record_enrich_fixtures.py

OpenAlex needs OPENALEX_API_KEY (and OPENALEX_EMAIL for the polite pool) in the environment;
iCite needs no key. Fetches one representative paper per Bri-gest journal from the pilot
fixture set (12 PMIDs/DOIs spanning General High-Impact, Diabetes & Metabolism and
Endocrinology groups) -- enough real-shape variety (OA status, licence, citation counts, RCR
availability) without burning the OpenAlex daily budget on the full pilot set.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
OUT_DIR = ENGINE / "tests" / "fixtures" / "enrich"
OPENALEX_URL = "https://api.openalex.org/works"
ICITE_URL = "https://icite.od.nih.gov/api/pubs"

# One representative paper per Bri-gest journal present in the pilot set (pmid, doi).
PICKS = [
    ("42962687", "10.1016/S2213-8587(26)00232-9"),  # Lancet Diabetes Endocrinol
    ("43020520", "10.1136/bmj-2026-101209"),  # BMJ
    ("42814954", "10.1056/NEJMoa2604169"),  # N Engl J Med
    ("42834229", "10.1038/s41591-026-04713-y"),  # Nat Med
    ("42815506", "10.1016/S0140-6736(26)01865-9"),  # Lancet
    ("42295772", "10.1001/jama.2026.8492"),  # JAMA
    ("42825450", "10.2337/dci26-0141"),  # Diabetes Care
    ("42744915", "10.1007/s00125-026-06840-0"),  # Diabetologia
    ("43077345", "10.1093/ejendo/lvag228"),  # Eur J Endocrinol
    ("43049183", "10.1093/jbmr/zjag162"),  # J Bone Miner Res
    ("42460773", "10.1210/clinem/dgag279"),  # J Clin Endocrinol Metab
    ("42210493", "10.1177/10507256261442596"),  # Thyroid
]


def fetch_openalex(dois: list[str], email: str | None, api_key: str | None) -> dict:
    doi_filter = "|".join(dois)
    params = {
        "filter": f"doi:{doi_filter}",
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


def fetch_icite(pmids: list[str]) -> dict:
    url = ICITE_URL + "?" + urllib.parse.urlencode({"pmids": ",".join(pmids)})
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read())


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pmids = [p for p, _ in PICKS]
    dois = [d for _, d in PICKS]

    try:
        openalex = fetch_openalex(dois, os.environ.get("OPENALEX_EMAIL"), os.environ.get("OPENALEX_API_KEY"))
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"OpenAlex fetch failed: {exc}") from exc
    (OUT_DIR / "openalex_response.json").write_text(json.dumps(openalex, indent=2) + "\n", encoding="utf-8")
    print(f"wrote OpenAlex response: {len(openalex.get('results', []))} of {len(dois)} DOIs matched")

    time.sleep(0.5)

    try:
        icite = fetch_icite(pmids)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"iCite fetch failed: {exc}") from exc
    (OUT_DIR / "icite_response.json").write_text(json.dumps(icite, indent=2) + "\n", encoding="utf-8")
    print(f"wrote iCite response: {len(icite.get('data', []))} of {len(pmids)} PMIDs matched")

    manifest = {"fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "picks": PICKS}
    (OUT_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
