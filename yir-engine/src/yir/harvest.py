"""Harvest: parse recorded/live PubMed efetch XML into intermediate records (YIR_SPEC §3, §6a.1).

Pure parsing lives here and is what tests exercise against tests/fixtures/raw_xml/. Live
network I/O (`fetch_live`) is a thin wrapper used only by the CLI (step 7); it is never
called from a test (yir-engine CLAUDE.md: "No live network calls in tests").

Taxonomy (domain, qtype), the take-home, appraisal and salience are LLM outputs
(classify.py, step 4) and are deliberately not part of `Harvested` -- this module only
carries what is parsable straight from the XML.
"""
from __future__ import annotations

import time
import urllib.parse
import urllib.request
from pathlib import Path
from xml.etree import ElementTree

from pydantic import Field

from yir.models import Strict

EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

_MONTHS = {
    "Jan": "1", "Feb": "2", "Mar": "3", "Apr": "4", "May": "5", "Jun": "6",
    "Jul": "7", "Aug": "8", "Sep": "9", "Oct": "10", "Nov": "11", "Dec": "12",
}


class MeshTerm(Strict):
    ui: str
    term: str
    major: bool = False


class AbstractSection(Strict):
    label: str
    text: str


class Harvested(Strict):
    pmid: str
    doi: str | None = None
    pmcid: str | None = None
    title: str
    journal_ta: str
    epub: str | None = None  # YYYY-MM-DD, from the electronic ArticleDate when present
    date_note: str | None = None  # set when falling back to an issue-dated PubDate (lesson: issue-dated records)
    pub_types: list[str] = Field(default_factory=list)
    mesh: list[MeshTerm] = Field(default_factory=list)
    registry_ids_databank: list[str] = Field(default_factory=list)  # from <DataBankList> only; rules.py adds the abstract-regex fallback
    abstract_sections: list[AbstractSection] = Field(default_factory=list)
    abstract_copyright: str | None = None


def _text(el: ElementTree.Element | None, path: str) -> str | None:
    if el is None:
        return None
    found = el.find(path)
    return found.text if found is not None and found.text else None


def _month_num(month: str | None) -> str | None:
    if not month:
        return None
    if month.isdigit():
        return month
    return _MONTHS.get(month[:3])


def _ymd(date_el: ElementTree.Element | None) -> str | None:
    if date_el is None:
        return None
    year, month, day = _text(date_el, "Year"), _month_num(_text(date_el, "Month")), _text(date_el, "Day")
    if not (year and month and day):
        return None
    return f"{year}-{int(month):02d}-{int(day):02d}"


def parse_record(article: ElementTree.Element) -> Harvested:
    citation = article.find("MedlineCitation")
    art = citation.find("Article")
    pmid = _text(citation, "PMID")
    journal_ta = _text(art, "Journal/ISOAbbreviation") or _text(citation, "MedlineJournalInfo/MedlineTA") or ""
    title = (_text(art, "ArticleTitle") or "").rstrip(".")

    epub = _ymd(art.find("ArticleDate[@DateType='Electronic']"))
    date_note = None
    if epub is None:
        pubdate = art.find("Journal/JournalIssue/PubDate")
        year, month = _text(pubdate, "Year"), _month_num(_text(pubdate, "Month"))
        if year:
            epub = f"{year}-{int(month or 1):02d}-01"
            date_note = "issue-dated; day (and month, if absent) imputed as 01 -- no electronic ArticleDate"

    pub_types = [pt.text for pt in art.findall("PublicationTypeList/PublicationType") if pt.text]

    mesh = [
        MeshTerm(ui=d.get("UI", ""), term=d.text or "", major=d.get("MajorTopicYN") == "Y")
        for h in citation.findall("MeshHeadingList/MeshHeading")
        for d in (h.find("DescriptorName"),)
        if d is not None
    ]

    registry_databank = sorted({
        acc.text.strip().upper()
        for bank in art.findall(".//DataBankList/DataBank")
        for acc in bank.findall("AccessionNumberList/AccessionNumber")
        if acc.text
    })

    sections = [
        AbstractSection(label=a.get("Label", "UNLABELLED"), text="".join(a.itertext()))
        for a in art.findall("Abstract/AbstractText")
    ]
    copyright_ = _text(art, "Abstract/CopyrightInformation")

    ids = article.findall("PubmedData/ArticleIdList/ArticleId")
    doi = next((i.text for i in ids if i.get("IdType") == "doi"), None)
    pmcid = next((i.text for i in ids if i.get("IdType") == "pmc"), None)

    return Harvested(
        pmid=pmid, doi=doi, pmcid=pmcid, title=title, journal_ta=journal_ta,
        epub=epub, date_note=date_note, pub_types=pub_types, mesh=mesh,
        registry_ids_databank=registry_databank, abstract_sections=sections,
        abstract_copyright=copyright_,
    )


def parse_xml_bytes(xml_bytes: bytes) -> list[Harvested]:
    """Parse one PubmedArticleSet response, or a single lone PubmedArticle (the per-record
    files scripts/record_fixtures.py writes)."""
    root = ElementTree.fromstring(xml_bytes)
    articles = root.findall("PubmedArticle") if root.tag == "PubmedArticleSet" else [root]
    return [parse_record(a) for a in articles]


def harvest_from_dir(xml_dir: Path) -> list[Harvested]:
    """Read every *.xml file in xml_dir. Pure and offline: what tests call against
    tests/fixtures/raw_xml/."""
    records = []
    for path in sorted(xml_dir.glob("*.xml")):
        records.extend(parse_xml_bytes(path.read_bytes()))
    return records


def fetch_live(pmids: list[str], email: str, api_key: str | None = None) -> list[Harvested]:
    """Live efetch. Used only by the CLI (step 7) -- never exercised in tests."""
    delay = 0.11 if api_key else 0.35
    out: list[Harvested] = []
    for i in range(0, len(pmids), 190):
        batch = pmids[i : i + 190]
        params = {
            "db": "pubmed", "id": ",".join(batch), "retmode": "xml", "rettype": "abstract",
            "email": email, "tool": "yir-engine",
        }
        if api_key:
            params["api_key"] = api_key
        url = EFETCH_URL + "?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(url, timeout=60) as resp:
            out.extend(parse_xml_bytes(resp.read()))
        time.sleep(delay)
    return out
