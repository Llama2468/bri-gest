"""Rules pass: design class, phase, registry IDs, funding, and non-binding hints (YIR_SPEC §3, §6a.1).

Everything here is deterministic and code-reviewable, not an LLM call. Three things this
module deliberately does NOT do:

- Classify design from the title. The pilot mis-flagged retrospective cohorts as guidelines
  because their titles happened to contain the word "guideline" -- `classify_design` only ever
  looks at the structured `PublicationType` list for exactly this reason.
- Treat a bare phase tag as a randomised trial. "Clinical Trial, Phase II" with no
  `Randomized Controlled Trial` tag is a non-randomised early-phase study -- outside the
  pilot's design scope, not an rct_p2.
- Commit to a MeSH -> domain mapping as ground truth. `domain_hint` is a narrow, explicitly
  non-authoritative prior (only fires on an unambiguous 1:1 textual match); `domain` itself is
  an LLM output confirmed by a human (classify.py, step 4, YIR_SPEC §5).

Publication-type and MeSH-major vocabulary lives in `yir.taxonomy`, shared with harvest.py's
esearch query construction so the two can't silently diverge.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from yir import taxonomy
from yir.harvest import AbstractSection, Harvested, MeshTerm
from yir.models import DClass, Domain

_REGISTRY_PATTERNS = [
    re.compile(r"\bNCT\d{8}\b"),
    re.compile(r"\bISRCTN\d{8}\b"),
    re.compile(r"\bChiCTR\w{4,}\b", re.IGNORECASE),
    re.compile(r"\bjRCT\w{4,}\b", re.IGNORECASE),
    re.compile(r"\b(?:EUCT|EudraCT)[\w-]{4,}\b", re.IGNORECASE),
    re.compile(r"\bACTRN\d{14}\b"),
]

_MR_TEXT_RE = re.compile(taxonomy.MR_TEXT_PATTERN, re.IGNORECASE)
_GUIDELINE_WORD_RE = re.compile(r"\bguideline", re.IGNORECASE)
_FALLBACK_TERM_RE = re.compile(
    "|".join(re.escape(t.strip('"')) for t in taxonomy.DESIGN_FALLBACK_TIAB_TERMS), re.IGNORECASE,
)

# Non-authoritative. Only an unambiguous 1:1 textual match fires; conflicting or absent matches
# return None rather than guess. Confirmed by classify.py (step 4), never trusted on its own.
_DOMAIN_HINTS: dict[str, Domain] = {
    "Diabetes Mellitus, Type 2": "diabetes_metabolism", "Diabetes Mellitus, Type 1": "diabetes_metabolism",
    "Diabetes Mellitus": "diabetes_metabolism", "Obesity": "obesity_metabolic",
    "Dyslipidemias": "lipids", "Hypercholesterolemia": "lipids",
    "Thyroid Diseases": "thyroid", "Hypothyroidism": "thyroid", "Hyperthyroidism": "thyroid",
    "Thyroid Neoplasms": "thyroid", "Thyroid Nodule": "thyroid",
    "Pituitary Diseases": "pituitary", "Pituitary Neoplasms": "pituitary",
    "Adrenal Gland Diseases": "adrenal", "Adrenal Gland Neoplasms": "adrenal",
    "Osteoporosis": "bone_calcium", "Bone Diseases, Metabolic": "bone_calcium",
    "Calcium Metabolism Disorders": "bone_calcium",
    "Polycystic Ovary Syndrome": "reproductive_endocrinology", "Infertility": "reproductive_endocrinology",
    "Diabetes, Gestational": "pregnancy_endocrinology",
    "Neuroendocrine Tumors": "neuroendocrine",
    "Multiple Endocrine Neoplasia Type 1": "genetics", "Multiple Endocrine Neoplasia Type 2a": "genetics",
}

_N_RE = re.compile(r"\bn\s*=\s*(\d{1,6})\b", re.IGNORECASE)
_PHASE_RE = re.compile(r"Clinical Trial, Phase (I{1,3}V?|IV)")
_ROMAN = {"I": "1", "II": "2", "III": "3", "IV": "4"}


def _haystack(record: Harvested) -> str:
    return record.title + " " + " ".join(s.text for s in record.abstract_sections)


def classify_design(pub_types: list[str]) -> DClass:
    """dclass from PublicationType only -- never from the title."""
    types = set(pub_types)
    if types & taxonomy.GUIDELINE_PT:
        return "guideline"
    if types & taxonomy.SR_MA_PT:
        return "sr_ma"
    if types & taxonomy.RANDOMIZED_PT:
        return "rct_p2" if "Clinical Trial, Phase II" in types and "Clinical Trial, Phase III" not in types else "rct"
    return "secondary"


def extract_phase(pub_types: list[str]) -> str | None:
    for pt in pub_types:
        m = _PHASE_RE.fullmatch(pt)
        if m:
            return _ROMAN.get(m.group(1))
    return None


def is_eligible_design_pt(pub_types: list[str]) -> bool:
    """True if PublicationType alone establishes this as an in-scope design (randomised trial,
    SR/MA, or guideline) -- the esearch [pt] half of the design filter (YIR_SPEC §2)."""
    return bool(set(pub_types) & taxonomy.ELIGIBLE_PT)


def excluded_pt_reason(pub_types: list[str]) -> str | None:
    """rule_id for dedupe.py if this record's publication type makes it a non-primary-report
    (erratum/comment/editorial/letter/retraction), else None."""
    for pt in pub_types:
        if pt in taxonomy.EXCLUDED_PT:
            return taxonomy.EXCLUDED_PT[pt]
    return None


def matches_design_fallback_text(record: Harvested, window: dict) -> bool:
    """Would the live esearch's recency-bound title/abstract fallback have fetched this record
    at all (YIR_SPEC §2, "pt lag")? True only if a fallback term appears AND the record falls
    within the trailing `DESIGN_FALLBACK_RECENT_DAYS` of the window -- outside that, an
    ineligible-by-pt record simply wouldn't be fetched, no text judgement needed."""
    if not record.epub:
        return False
    cutoff = date.fromisoformat(window["to"])
    recent_from = cutoff - timedelta(days=taxonomy.DESIGN_FALLBACK_RECENT_DAYS)
    if not (recent_from <= date.fromisoformat(record.epub) <= cutoff):
        return False
    return bool(_FALLBACK_TERM_RE.search(_haystack(record)))


def is_mendelian_randomisation(record: Harvested) -> bool:
    """Lesson 9: the `randomized[tiab]` design fallback pulls in Mendelian randomisation
    studies. Operationalised as: reads like a trial (title/abstract mentions "Mendelian
    randomi[sz]ation", or the MeSH descriptor is present) but carries no genuine eligible
    publication type. rule_id = mr_not_rct."""
    if is_eligible_design_pt(record.pub_types):
        return False
    if any(m.term == taxonomy.MR_MESH_TERM for m in record.mesh):
        return True
    return bool(_MR_TEXT_RE.search(_haystack(record)))


def is_guideline_title_false_positive(record: Harvested) -> bool:
    """Lessons 5-6 (§8, short names "guideline commentaries" / "'guideline' in cohort titles"):
    a commentary on a guideline, or a cohort/review whose title merely contains the word
    "guideline", can pass the title/abstract fallback without being a genuine Guideline/Practice
    Guideline record. rule_id = guideline_title_fp."""
    if is_eligible_design_pt(record.pub_types):
        return False
    return bool(_GUIDELINE_WORD_RE.search(_haystack(record)))


def design_exclusion_reason(record: Harvested, window: dict) -> str | None:
    """None if in-scope; else the rule_id dedupe.py should exclude with (YIR_SPEC §2, §8)."""
    pts = set(record.pub_types)
    if is_eligible_design_pt(pts):
        return None
    if pts & taxonomy.PHASE_TAGS:
        return "nonrandomized_trial"
    if not matches_design_fallback_text(record, window):
        return "design_ineligible"
    if is_mendelian_randomisation(record):
        return "mr_not_rct"
    if is_guideline_title_false_positive(record):
        return "guideline_title_fp"
    return None  # fallback-matched within the recent window; not a known false-positive class -- deferred to classify.py


def registry_ids(record: Harvested) -> list[str]:
    """DataBankList accession numbers plus the abstract-text regex fallback (YIR_SPEC §6a.1) --
    not every registered trial gets a DataBankList entry (e.g. ATTAIN-J/NCT05931380 in the pilot
    set has its NCT number only in free text)."""
    found = set(record.registry_ids_databank)
    haystack = _haystack(record)
    for pattern in _REGISTRY_PATTERNS:
        found.update(m.group(0).upper() for m in pattern.finditer(haystack))
    return sorted(found)


def mesh_major(mesh: list[MeshTerm]) -> list[dict]:
    return [{"ui": m.ui, "term": m.term} for m in mesh if m.major]


def _mesh_major_satisfies(major_term: str, required_term: str) -> bool:
    """Approximates PubMed's [majr] tree explosion (e.g. "Diabetes Mellitus"[majr] also
    matches a record whose major topic is the narrower "Diabetes Mellitus, Type 2") without a
    full MeSH tree: an exact match, or `major_term` being a comma-qualified child of
    `required_term` (covers the Type 1/Type 2/etc. pattern, which is most of what's observed in
    practice). Terms that aren't textually related to their parent (e.g. "Diabetes, Gestational"
    under Diabetes Mellitus) are listed explicitly in DOMAIN_MAJR_TERMS instead."""
    return major_term == required_term or major_term.startswith(required_term + ", ")


def domain_eligible(mesh: list[MeshTerm], route: str) -> bool:
    """Does a MAJOR MeSH topic satisfy this journal-group route's domain filter (YIR_SPEC §2)?
    Always True for `all_designs` routes (the journal is already specialty-specific). A known,
    accepted residual: a record whose major topic genuinely is e.g. "Diabetes Mellitus, Type 2"
    passes even when the paper itself isn't actually about diabetes care (e.g. a cardiology
    device trial run in a diabetic subgroup) -- MeSH tags the population studied, not always the
    paper's actual focus. classify.py/the triage review (§6.5), not this filter, resolves that."""
    required = taxonomy.DOMAIN_MAJR_TERMS.get(route)
    if not required:
        return True
    majors = {m.term for m in mesh if m.major}
    return any(_mesh_major_satisfies(major, req) for major in majors for req in required)


def domain_hint(mesh: list[MeshTerm]) -> Domain | None:
    hits = {_DOMAIN_HINTS[m.term] for m in mesh if m.term in _DOMAIN_HINTS}
    return hits.pop() if len(hits) == 1 else None


def funding_statement(sections: list[AbstractSection]) -> str | None:
    return next((s.text for s in sections if s.label.upper() == "FUNDING"), None)


def n_hint(sections: list[AbstractSection]) -> int | None:
    """Non-authoritative: looks for an explicit "n=123"/"N = 123" in the abstract. Returns None
    rather than guess when no such span exists; appraisal.events/n are confirmed by classify.py."""
    for s in sections:
        m = _N_RE.search(s.text)
        if m:
            return int(m.group(1))
    return None


def outcome_hint(sections: list[AbstractSection], validated_surrogates: list[str]) -> str | None:
    """Non-authoritative hint for appraisal.outcome_type (classify.py decides); matches the
    `credibility.validated_surrogates` whitelist from config/scoring.yaml against the abstract."""
    haystack = " ".join(s.text for s in sections).lower()
    hard_terms = ("death", "mortality", "stroke", "myocardial infarction", "fracture", "hospitalization",
                  "hospitalisation")
    if any(t in haystack for t in hard_terms):
        return "hard"
    if any(surrogate.lower() in haystack for surrogate in validated_surrogates):
        return "validated_surrogate"
    return None
