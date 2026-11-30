"""Shared PubMed vocabulary: publication types, per-route MeSH-major filters, and the
title/abstract design-filter fallback terms (YIR_SPEC §2, §6a.1, §8 lesson 9).

Single source of truth for both query construction (harvest.py's esearch term) and offline
re-classification of already-fetched records (rules.py) -- kept in one place, with no
dependency on either, so the two can never silently diverge.

PubMed query strings are clinical/scientific decisions (bri-gest root CLAUDE.md: "treat
changes to these as clinical/scientific decisions requiring review"), not routine code edits.
The term lists below are a first draft built from YIR_SPEC §2's table and validated against the
pilot's own excluded-record reasons (see dedupe.py); they are not settled methodology and
should be reviewed before a live run relies on them.
"""
from __future__ import annotations

RANDOMIZED_PT = {"Randomized Controlled Trial", "Pragmatic Clinical Trial", "Equivalence Trial"}
PHASE_TAGS = {"Clinical Trial, Phase I", "Clinical Trial, Phase II", "Clinical Trial, Phase III", "Clinical Trial, Phase IV"}
SR_MA_PT = {"Meta-Analysis", "Systematic Review"}
# "Consensus Statement" is included per YIR_SPEC §14 (resolved 27 Nov 2026): "a non-GRADE
# guideline or consensus starts at credibility 0.6" -- consensus reports are guideline-tier.
GUIDELINE_PT = {"Guideline", "Practice Guideline", "Consensus Statement"}

# A phase tag alone (no randomisation marker) is a non-randomised early-phase trial -- outside
# the pilot's design scope ("Non-randomised phase 1/2 -- outside pilot design set"), not an
# ambiguous case: PublicationType says so directly, no text-matching needed.
ELIGIBLE_PT = RANDOMIZED_PT | SR_MA_PT | GUIDELINE_PT

EXCLUDED_PT = {  # never a primary report, regardless of design (dedupe.py)
    "Erratum": "erratum", "Published Erratum": "erratum",
    "Comment": "comment", "Editorial": "editorial", "Letter": "letter", "News": "news",
    "Retraction of Publication": "retraction_notice", "Retracted Publication": "retracted",
}

# Title/abstract fallback for PublicationType-indexing lag (pilot lesson "pt lag"): for a few
# weeks after a record first appears, PubMed may not yet have assigned PublicationType/MeSH.
# Restricted at query time to a short trailing sub-window of the overall [edat] range -- NOT
# applied across the whole year -- which is what keeps its false-positive rate small. Within
# that window, two specific classes are still known to slip through (pilot evidence, see
# rules.is_mendelian_randomisation / is_guideline_title_false_positive); outside it, an
# ineligible record simply isn't fetched at all, no text-matching judgement required.
DESIGN_FALLBACK_TIAB_TERMS = [
    "randomized", "randomised", '"systematic review"', '"meta-analysis"', "guideline", "consensus",
]
DESIGN_FALLBACK_RECENT_DAYS = 60

MR_MESH_TERM = "Mendelian Randomization Analysis"
MR_TEXT_PATTERN = r"mendelian randomi[sz]ation"

# -- Domain/MeSH-major filter per Bri-gest journal-group route (YIR_SPEC §2 table) -----------
# None = no majr filter: the journal itself is already specialty-specific (route "all_designs").
DOMAIN_MAJR_TERMS: dict[str, list[str] | None] = {
    "all_designs": None,
    "endocrine_majr": [
        "Endocrine System Diseases", "Diabetes Mellitus", "Diabetes, Gestational", "Obesity",
        "Dyslipidemias", "Metabolic Syndrome", "Thyroid Diseases", "Pituitary Diseases",
        "Adrenal Gland Diseases", "Parathyroid Diseases", "Bone Diseases, Metabolic", "Osteoporosis",
        "Osteogenesis Imperfecta",
        "Polycystic Ovary Syndrome", "Neuroendocrine Tumors",
        "Multiple Endocrine Neoplasia Type 1", "Multiple Endocrine Neoplasia Type 2a",
        "Pregnancy in Diabetics", "Hypoglycemia", "Hyperglycemia", "Prediabetic State",
        "Diabetic Retinopathy", "Diabetic Nephropathies", "Diabetic Neuropathies",
    ],
    "cardiometabolic_majr": ["Diabetes Mellitus", "Diabetes, Gestational", "Obesity", "Dyslipidemias",
                              "Endocrine System Diseases"],
    "endocrine_neoplasm_majr": [
        "Thyroid Neoplasms", "Adrenal Gland Neoplasms", "Pituitary Neoplasms", "Parathyroid Neoplasms",
        "Neuroendocrine Tumors", "Multiple Endocrine Neoplasia Type 1", "Multiple Endocrine Neoplasia Type 2a",
    ],
}
