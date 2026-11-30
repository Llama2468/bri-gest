"""Rules pass: design class, phase, registry IDs, funding, and non-binding hints (YIR_SPEC §3, §6a.1).

Everything here is deterministic and code-reviewable, not an LLM call. Two things this module
deliberately does NOT do:

- Classify design from the title. The pilot mis-flagged retrospective cohorts as guidelines
  because their titles happened to contain the word "guideline" -- `classify_design` only ever
  looks at the structured `PublicationType` list for exactly this reason.
- Commit to a MeSH -> domain mapping as ground truth. `domain_hint` is a narrow, explicitly
  non-authoritative prior (only fires on an unambiguous 1:1 textual match); `domain` itself is
  an LLM output confirmed by a human (classify.py, step 4, YIR_SPEC §5).
"""
from __future__ import annotations

import re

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

_MR_TEXT_RE = re.compile(r"mendelian randomi[sz]ation", re.IGNORECASE)
_MR_MESH_TERM = "Mendelian Randomization Analysis"

_SR_MA_TYPES = {"Meta-Analysis", "Systematic Review"}
_GUIDELINE_TYPES = {"Guideline", "Practice Guideline"}
_RCT_TYPES = {"Randomized Controlled Trial", "Clinical Trial, Phase III", "Clinical Trial, Phase IV",
              "Pragmatic Clinical Trial", "Equivalence Trial", "Clinical Trial"}
_RCT_P2_TYPES = {"Clinical Trial, Phase II", "Clinical Trial, Phase I"}
_EXCLUDED_PT = {  # pub types that are never a review-worthy primary report (dedupe.py)
    "Erratum": "erratum", "Published Erratum": "erratum",
    "Comment": "comment", "Editorial": "editorial", "Letter": "letter", "News": "news",
    "Retraction of Publication": "retraction_notice", "Retracted Publication": "retracted",
}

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


def classify_design(pub_types: list[str]) -> DClass:
    """dclass from PublicationType only -- never from the title (pilot lesson: "guideline" in
    cohort titles false-positived a retrospective cohort as a guideline)."""
    types = set(pub_types)
    if types & _GUIDELINE_TYPES:
        return "guideline"
    if types & _SR_MA_TYPES:
        return "sr_ma"
    if types & _RCT_TYPES:
        return "rct"
    if types & _RCT_P2_TYPES:
        return "rct_p2"
    return "secondary"


def extract_phase(pub_types: list[str]) -> str | None:
    for pt in pub_types:
        m = _PHASE_RE.fullmatch(pt)
        if m:
            return _ROMAN.get(m.group(1))
    return None


def excluded_pt_reason(pub_types: list[str]) -> str | None:
    """rule_id for dedupe.py if this record's publication type makes it a non-primary-report
    (erratum/comment/editorial/letter/retraction), else None."""
    for pt in pub_types:
        if pt in _EXCLUDED_PT:
            return _EXCLUDED_PT[pt]
    return None


def is_mendelian_randomisation(record: Harvested) -> bool:
    """Lesson 9: the `randomized[tiab]` design fallback pulls in Mendelian randomisation
    studies. We can't replay the original esearch query against a recorded/cached record, so
    this operationalises "the design match came only from the fallback" as: it reads like a
    trial (title/abstract mentions "Mendelian randomi[sz]ation", or the MeSH descriptor is
    present) but carries no genuine RCT publication type. rule_id = mr_not_rct."""
    if set(record.pub_types) & (_RCT_TYPES | _RCT_P2_TYPES):
        return False
    if any(m.term == _MR_MESH_TERM for m in record.mesh):
        return True
    haystack = record.title + " " + " ".join(s.text for s in record.abstract_sections)
    return bool(_MR_TEXT_RE.search(haystack))


def registry_ids(record: Harvested) -> list[str]:
    """DataBankList accession numbers plus the abstract-text regex fallback (YIR_SPEC §6a.1) --
    not every registered trial gets a DataBankList entry (e.g. ATTAIN-J/NCT05931380 in the pilot
    set has its NCT number only in free text)."""
    found = set(record.registry_ids_databank)
    haystack = record.title + " " + " ".join(s.text for s in record.abstract_sections)
    for pattern in _REGISTRY_PATTERNS:
        found.update(m.group(0).upper() for m in pattern.finditer(haystack))
    return sorted(found)


def mesh_major(mesh: list[MeshTerm]) -> list[dict]:
    return [{"ui": m.ui, "term": m.term} for m in mesh if m.major]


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
