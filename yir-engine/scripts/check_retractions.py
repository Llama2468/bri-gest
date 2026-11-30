"""Light-pass retraction check for banked years (YIR_SPEC §1b, §7a).

Not part of `yir run` / cli.py. Run manually, or annually, against one banked year's
data/yir_<year>.json. Checks each paper's PMID for a retraction and flips `retracted: true`
where found -- nothing else. Scores, abstracts, rank and every other field on a banked year
stay genuinely immutable; this is the one narrow exception the spec allows.

Usage:
    PYTHONIOENCODING=utf-8 python scripts/check_retractions.py ../yir/data/yir_2025.json
    PYTHONIOENCODING=utf-8 python scripts/check_retractions.py ../yir/data/yir_2025.json --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from xml.etree import ElementTree

EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
BATCH_SIZE = 400  # NCBI rate-limit convention used elsewhere in this engine


def is_retracted(article: ElementTree.Element) -> bool:
    """True if PubMed itself marks this record as retracted: either the "Retracted
    Publication" PublicationType on the record, or a CommentsCorrectionsList entry with
    RefType="RetractionIn" pointing at a retraction notice. Verified against a real retracted
    PubMed record (tests/fixtures/retraction_check/)."""
    pub_types = {pt.text for pt in article.findall(".//PublicationTypeList/PublicationType")}
    if "Retracted Publication" in pub_types:
        return True
    return any(
        cc.get("RefType") == "RetractionIn"
        for cc in article.findall(".//CommentsCorrectionsList/CommentsCorrections")
    )


def check_pmids_xml(xml_bytes: bytes) -> set[str]:
    """The subset of PMIDs in one efetch response that are retracted."""
    root = ElementTree.fromstring(xml_bytes)
    articles = root.findall("PubmedArticle") if root.tag == "PubmedArticleSet" else [root]
    retracted = set()
    for art in articles:
        pmid = art.findtext("MedlineCitation/PMID")
        if pmid and is_retracted(art):
            retracted.add(pmid)
    return retracted


def apply_retraction_flags(dataset: dict, retracted_pmids: set[str]) -> dict:
    """Sets `retracted: true` on matching papers across every stream. Touches no other field."""
    changed = []
    for stream in dataset.get("streams", {}).values():
        for paper in stream.get("papers", []):
            if paper["pmid"] in retracted_pmids and not paper.get("retracted"):
                paper["retracted"] = True
                changed.append(paper["pmid"])
    return {"dataset": dataset, "changed_pmids": changed}


def check_dataset(dataset: dict, fetch: Callable[[list[str]], bytes]) -> dict:
    """`fetch` is injected so tests never hit the network -- the CLI entry point below passes
    the live efetch wrapper; tests pass a fixture-backed fake."""
    pmids = sorted({p["pmid"] for s in dataset.get("streams", {}).values() for p in s.get("papers", [])}, key=int)
    retracted: set[str] = set()
    for i in range(0, len(pmids), BATCH_SIZE):
        retracted |= check_pmids_xml(fetch(pmids[i : i + BATCH_SIZE]))
        time.sleep(0.2)
    return apply_retraction_flags(dataset, retracted)


def fetch_live(pmids: list[str], email: str, api_key: str | None = None) -> bytes:
    """Live efetch. Used only by main() below -- never exercised in tests."""
    params = {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml", "email": email, "tool": "yir-engine"}
    if api_key:
        params["api_key"] = api_key
    url = EFETCH_URL + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=60) as resp:
        return resp.read()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_path", type=Path, help="path to a banked year's data/yir_<year>.json")
    parser.add_argument("--dry-run", action="store_true", help="report what would change, don't write")
    args = parser.parse_args()

    email = os.environ.get("NCBI_EMAIL")
    if not email:
        raise SystemExit("Set NCBI_EMAIL before running.")
    api_key = os.environ.get("NCBI_API_KEY")

    dataset = json.loads(args.data_path.read_text(encoding="utf-8"))
    result = check_dataset(dataset, fetch=lambda ids: fetch_live(ids, email, api_key))

    if not result["changed_pmids"]:
        print("no new retractions found")
        return
    print(f"newly retracted: {result['changed_pmids']}")
    if args.dry_run:
        print("(dry run, not written)")
        return
    args.data_path.write_text(json.dumps(result["dataset"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {args.data_path}")


if __name__ == "__main__":
    main()
