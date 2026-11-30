"""Derive config/journals_sjr.csv from a locally-held SCImago export (YIR_SPEC §6.3, §14 item 6).

Not a live-network script -- a one-off, rerun-when-the-source-updates transform, like
journals.py's write_yaml(). Takes a raw SCImago "Subject Area" CSV export (semicolon-delimited,
European decimal commas) as input, from Brian's own SCImago access -- scimagojr.com blocks
programmatic/bot fetches (Cloudflare), so this is never fetched by code.

The raw export must NOT be committed (it's a large third-party dataset of unclear
redistribution terms) -- keep it under yir-engine/.local-data/ (gitignored) or pass an
explicit --source path elsewhere outside the repo. Only the narrow, derived output
(journal, category, percentile) is committed.

Usage:
    PYTHONIOENCODING=utf-8 python scripts/build_journals_sjr.py --source "/path/to/scimagojr export.csv"
"""
from __future__ import annotations

import argparse
import csv
import re
import time
from pathlib import Path

from yir import journals as journals_mod

ENGINE = Path(__file__).resolve().parents[1]
OUT_CSV = ENGINE / "config" / "journals_sjr.csv"

# Maps each Bri-gest journal (by `ta`) to its full SCImago title, since `ta` is an NLM
# abbreviation and SCImago lists full names. Verified by hand against the 2025 Medicine export.
TA_TO_SCIMAGO_TITLE = {
    "N Engl J Med": "New England Journal of Medicine", "Lancet": "The Lancet", "JAMA": "JAMA",
    "BMJ": "BMJ", "Nat Med": "Nature Medicine", "Ann Intern Med": "Annals of Internal Medicine",
    "JAMA Intern Med": "JAMA Internal Medicine",
    "Lancet Diabetes Endocrinol": "The Lancet Diabetes and Endocrinology", "Diabetes Care": "Diabetes Care",
    "Diabetologia": "Diabetologia", "Diabetes": "Diabetes", "Metabolism": "Metabolism: Clinical and Experimental",
    "J Clin Endocrinol Metab": "Journal of Clinical Endocrinology and Metabolism",
    "Obes Rev": "Obesity Reviews", "Obesity (Silver Spring)": "Obesity",
    "Endocr Rev": "Endocrine Reviews", "Eur J Endocrinol": "European Journal of Endocrinology",
    "Clin Endocrinol (Oxf)": "Clinical Endocrinology",
    "Endocrinology": None,  # not in the Medicine subject-area export (its primary SCImago
                             # subject area is Biochemistry/Genetics/Molecular Biology) --
                             # falls back to the existing IF-percentile method (enrich.journal_prior)
    "Front Endocrinol (Lausanne)": "Frontiers in Endocrinology", "Thyroid": "Thyroid",
    "Neuroendocrinology": "Neuroendocrinology",
    "J Bone Miner Res": "Journal of Bone and Mineral Research", "Osteoporos Int": "Osteoporosis International",
    "Bone": "Bone", "Calcif Tissue Int": "Calcified Tissue International",
    "Eur Heart J": "European Heart Journal", "Circulation": "Circulation",
    "J Am Coll Cardiol": "Journal of the American College of Cardiology",
    "J Clin Oncol": "Journal of Clinical Oncology", "JAMA Oncol": "JAMA Oncology", "Ann Oncol": "Annals of Oncology",
}

# Preference order for "its category" (YIR_SPEC §6.3) when a journal lists several -- matches
# each Bri-gest journal-group's natural SCImago category (journals.ROUTES), picked by hand so a
# journal is compared against true subject-matter peers, not whichever category the CSV lists
# first (e.g. Annals of Oncology lists "Hematology" before "Oncology").
CATEGORY_PRIORITY = [
    "Endocrinology, Diabetes and Metabolism", "Cardiology and Cardiovascular Medicine",
    "Oncology", "Internal Medicine", "Medicine (miscellaneous)",
]

_CATEGORY_RE = re.compile(r"^(.*)\s\(Q\d\)$")


def _parse_sjr(raw: str) -> float:
    return float(raw.replace(",", "."))


def _parse_categories(raw: str) -> list[str]:
    """Each ';'-separated segment is "<name> (Q<n>)" -- anchored at the end, so category names
    that themselves contain parentheses (e.g. "Medicine (miscellaneous)") parse correctly."""
    out = []
    for segment in raw.split(";"):
        m = _CATEGORY_RE.match(segment.strip())
        if m:
            out.append(m.group(1).strip())
    return out


def load_scimago_rows(source: Path) -> list[dict]:
    with source.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    for r in rows:
        r["_sjr"] = _parse_sjr(r["SJR"]) if r.get("SJR") else None
        r["_categories"] = _parse_categories(r.get("Categories", ""))
    return rows


def pick_category(categories: list[str]) -> str | None:
    for preferred in CATEGORY_PRIORITY:
        if preferred in categories:
            return preferred
    return categories[0] if categories else None


def percentile_within_category(rows: list[dict], category: str, target_sjr: float) -> float:
    """Mid-rank percentile (0,1], same method as journals.if_percentiles / enrich.percentile_rank."""
    pool = sorted(r["_sjr"] for r in rows if category in r["_categories"] and r["_sjr"] is not None)
    n = len(pool)
    ties = [i for i, v in enumerate(pool) if v == target_sjr]
    return (sum(ties) / len(ties) + 1) / n


def build(source: Path, year: int) -> list[dict]:
    rows = load_scimago_rows(source)
    by_title = {r["Title"]: r for r in rows}
    out = []
    missing = []
    for ta, title in TA_TO_SCIMAGO_TITLE.items():
        if title is None:
            missing.append((ta, "not mapped -- outside this export's subject area"))
            continue
        row = by_title.get(title)
        if row is None or row["_sjr"] is None:
            missing.append((ta, f"'{title}' not found in export"))
            continue
        category = pick_category(row["_categories"])
        pct = percentile_within_category(rows, category, row["_sjr"])
        out.append({"ta": ta, "sjr_category": category, "sjr_percentile": round(pct, 4), "year": year})
    if missing:
        print(f"{len(missing)} journal(s) without an SJR percentile (fall back to IF-percentile):")
        for ta, reason in missing:
            print(f"  {ta}: {reason}")
    return out


def write_csv(entries: list[dict]) -> None:
    with OUT_CSV.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["ta", "sjr_category", "sjr_percentile", "year"])
        writer.writeheader()
        for e in sorted(entries, key=lambda e: e["ta"]):
            writer.writerow(e)


def verify_against_journals_yaml(entries: list[dict]) -> None:
    configured = {j["ta"] for g in journals_mod.load() for j in g["journals"]}
    produced = {e["ta"] for e in entries}
    extra = produced - configured
    if extra:
        raise SystemExit(f"journals_sjr.csv has entries not in journals.yaml: {extra}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True, help="Path to the raw SCImago export CSV (not committed)")
    parser.add_argument("--year", type=int, default=time.gmtime().tm_year)
    args = parser.parse_args()

    entries = build(args.source, args.year)
    verify_against_journals_yaml(entries)
    write_csv(entries)
    print(f"wrote {len(entries)} journals to {OUT_CSV}")
