"""Record PubMed efetch XML fixtures for harvest/dedupe/rules tests (YIR_SPEC v0.8, step 3).

The ONLY live-network script in yir-engine. Everything under tests/ reads the XML this
writes; no test ever calls NCBI. Run it once, review the diff, then commit tests/fixtures/raw_xml/.

    PYTHONIOENCODING=utf-8 python scripts/record_fixtures.py

Set NCBI_API_KEY (10 req/s) and NCBI_EMAIL (required by NCBI's usage policy even without a
key) in the environment or .env. Without a key, requests are throttled to NCBI's unauthenticated
limit (3 req/s) -- fine here since the whole run is one or two efetch calls.

Fetches three groups of real PMIDs, each saved as one file per record under
tests/fixtures/raw_xml/<pmid>.xml, plus a MANIFEST.json recording group membership and the
query used to find each group (so a reviewer can re-run the search and see where they came from):

  1. pilot       -- the 83 included + 26 excluded pilot papers (tests/fixtures/pilot_83.json).
  2. mr_decoy    -- 10 real Mendelian-randomisation studies (YIR_SPEC lesson 9): found via
                    esearch for "Mendelian Randomization Analysis"[mesh] in the Bri-gest journal
                    list, within the pilot's Entrez-date window. None were in the pilot set --
                    the pilot's design filter already used a stricter query than the
                    randomized[tiab] fallback lesson 9 warns about, so this group exists purely
                    to give rules.py's MR exclusion something real to catch.
  3. erratum_decoy -- 5 real Comment/Editorial-type records (rounding out the pilot's own 2
                    Erratum + 1 Letter to a small but varied set for the publication-type
                    exclusion path), found via esearch for Comment[pt] OR Editorial[pt] in the
                    same journals and window.

Both decoy groups' exact PMIDs are pinned below rather than re-searched on every run, so the
fixture set stays stable across re-runs -- re-running this script only re-fetches the same 124
records. Change the pinned lists (and document why) if the decoy set ever needs to change.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from xml.etree import ElementTree

ENGINE = Path(__file__).resolve().parents[1]
PILOT_FIXTURE = ENGINE / "tests" / "fixtures" / "pilot_83.json"
RAW_XML_DIR = ENGINE / "tests" / "fixtures" / "raw_xml"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

# Found 2026-11-30 via esearch, see MANIFEST.json "query" fields for the exact search strings.
MR_DECOY_PMIDS = [
    "42922834", "42840209", "42812276", "42780180", "42769090",
    "42630205", "42630198", "42621321", "42614162", "42568478",
]
ERRATUM_COMMENT_DECOY_PMIDS = ["43094546", "43080306", "43063341", "43047442", "43031573"]

MR_QUERY = (
    '"Mendelian Randomization Analysis"[mesh] AND '
    '("Front Endocrinol (Lausanne)"[ta] OR "Diabetes Care"[ta] OR "Diabetologia"[ta] OR '
    '"J Clin Endocrinol Metab"[ta] OR "Lancet Diabetes Endocrinol"[ta] OR "Obes Rev"[ta] OR '
    '"Thyroid"[ta]) AND ("2026/01/01"[edat] : "2026/11/26"[edat])'
)
ERRATUM_COMMENT_QUERY = (
    "(Comment[pt] OR Editorial[pt]) AND "
    '("Front Endocrinol (Lausanne)"[ta] OR "Diabetes Care"[ta] OR "Diabetologia"[ta] OR '
    '"J Clin Endocrinol Metab"[ta] OR "Lancet Diabetes Endocrinol"[ta] OR "Thyroid"[ta]) AND '
    '("2026/01/01"[edat] : "2026/11/26"[edat])'
)


def pilot_pmids() -> dict[str, str]:
    """pmid -> group, for every pilot record (included + excluded)."""
    data = json.loads(PILOT_FIXTURE.read_text(encoding="utf-8"))
    out = {p["pmid"]: "pilot_included" for p in data["papers"]}
    out.update({e["pmid"]: "pilot_excluded" for e in data["excluded"]})
    return out


def efetch(pmids: list[str], email: str, api_key: str | None) -> bytes:
    params = {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml", "rettype": "abstract", "email": email, "tool": "yir-engine"}
    if api_key:
        params["api_key"] = api_key
    url = EFETCH_URL + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=60) as resp:
        return resp.read()


def split_articles(xml_bytes: bytes) -> dict[str, bytes]:
    """One PubmedArticleSet response -> {pmid: single-article XML bytes}."""
    root = ElementTree.fromstring(xml_bytes)
    out: dict[str, bytes] = {}
    for article in root.findall("PubmedArticle"):
        pmid_el = article.find("./MedlineCitation/PMID")
        if pmid_el is None or not pmid_el.text:
            continue
        out[pmid_el.text] = ElementTree.tostring(article, encoding="utf-8")
    return out


def main() -> None:
    email = os.environ.get("NCBI_EMAIL")
    api_key = os.environ.get("NCBI_API_KEY")
    if not email:
        raise SystemExit("Set NCBI_EMAIL before running (required by NCBI usage policy, even unkeyed).")

    groups = pilot_pmids()
    groups.update({pmid: "mr_decoy" for pmid in MR_DECOY_PMIDS})
    groups.update({pmid: "erratum_comment_decoy" for pmid in ERRATUM_COMMENT_DECOY_PMIDS})
    all_pmids = sorted(groups, key=int)

    RAW_XML_DIR.mkdir(parents=True, exist_ok=True)
    rate_delay = 0.11 if api_key else 0.35  # 10 req/s keyed, 3 req/s unkeyed; one batch call either way
    batch_size = 190  # NCBI efetch limit is 200 ids per call

    fetched: dict[str, bytes] = {}
    for i in range(0, len(all_pmids), batch_size):
        batch = all_pmids[i : i + batch_size]
        try:
            xml_bytes = efetch(batch, email, api_key)
        except urllib.error.HTTPError as exc:
            raise SystemExit(f"efetch failed for batch starting {batch[0]}: {exc}") from exc
        fetched.update(split_articles(xml_bytes))
        time.sleep(rate_delay)

    missing = [pmid for pmid in all_pmids if pmid not in fetched]
    if missing:
        print(f"WARNING: {len(missing)} pmid(s) not returned by efetch: {missing}")

    for pmid, xml_bytes in fetched.items():
        (RAW_XML_DIR / f"{pmid}.xml").write_bytes(xml_bytes)

    manifest = {
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "PubMed efetch",
        "groups": {
            "pilot_included": {"pmids": sorted((p for p, g in groups.items() if g == "pilot_included"), key=int)},
            "pilot_excluded": {"pmids": sorted((p for p, g in groups.items() if g == "pilot_excluded"), key=int)},
            "mr_decoy": {"pmids": MR_DECOY_PMIDS, "query": MR_QUERY},
            "erratum_comment_decoy": {"pmids": ERRATUM_COMMENT_DECOY_PMIDS, "query": ERRATUM_COMMENT_QUERY},
        },
        "missing": missing,
    }
    (RAW_XML_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(fetched)} XML files + MANIFEST.json to {RAW_XML_DIR}")


if __name__ == "__main__":
    main()
