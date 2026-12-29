import re

from .. import llm
from ..case_record import log
from ..common import procedure, MISSING
from ..rag import retrieve

RELEVANCE_THRESHOLD = 0.35

_DOMAIN_PATTERNS = {
    "GL-MRI-": r"\bmri\b|lumbar|back pain|spine",
    "GL-KNEE-": r"knee|arthroscop|menisc",
    "GL-TKR-": r"knee|\btkr\b|osteoarthritis|joint replacement",
    "GL-BAR-": r"bariatric|obesity|\bbmi\b|gastric|sleeve",
    "GL-ONC-": r"chemo|cancer|oncolog|tumor|tumour|malignan|carcinoma|biopsy",
    "GL-PT-": r"physiotherap|physical therapy|rehab|rotator cuff|shoulder",
    "GL-CT-": r"\bct\b|head trauma|fall|concussion|intracranial",
    "GL-ENT-": r"rhinoplasty|septoplasty|nasal|nose|sinus|airway",
}


def _is_guideline_relevant(hit, text):
    if not hit or float(hit.get("score") or 0.0) < RELEVANCE_THRESHOLD:
        return False
    cid = hit.get("clause_id", "")
    tl = (text or "").lower()
    for prefix, pattern in _DOMAIN_PATTERNS.items():
        if cid.startswith(prefix):
            return bool(re.search(pattern, tl))
    return True


def _no_guideline_result(hits):
    return (
        "NOT_APPLICABLE",
        [],
        "No matching clinical guideline exists in the knowledge base; specialty clinical criteria require physician peer review.",
        0.5,
    )


async def _rules(c):
    t = c["raw_request"]
    tl = t.lower()
    treatment = c.get("parsed", {}).get("treatment", "")
    p = procedure(t, treatment)
    hits = retrieve(t, "guidelines")
    st, cl, why, conf = "MET", [], "", 0.85

    if re.search(MISSING, tl):
        if p in ("knee_surgery", "ct"):
            st = "INSUFFICIENT"
            cl = ["GL-KNEE-2.1"] if p == "knee_surgery" else ["GL-CT-8.1"]
            why = "Clinical documentation is missing, so criteria cannot be assessed."
            conf = 0.6
        elif hits and _is_guideline_relevant(hits[0], f"{treatment} {t}"):
            st = "INSUFFICIENT"
            cl = [hits[0]["clause_id"]]
            why = "Clinical documentation is missing, so criteria cannot be assessed."
            conf = 0.6
        else:
            st, cl, why, conf = _no_guideline_result(hits)
    elif p == "mri":
        weeks = max([int(x) for x in re.findall(r"(\d+)\s*weeks?", tl)] or [0])
        noflag = re.search(r"\bno\b[^.]*red[- ]flag", tl)
        if weeks >= 6 or (not noflag and re.search(r"neurolog|deficit|cauda equina|infection|malignan", tl)):
            cl, why = ["GL-MRI-3.1"], "Pain persisted 6+ weeks or red flags present."
        else:
            st, cl, why = "NOT_MET", ["GL-MRI-3.2"], "Acute pain under 6 weeks with no red flags: MRI not indicated."
    elif p == "ct":
        has_red_flag = bool(re.search(r"loss of consciousness|vomiting|amnesia|anticoagulant|antiplatelet", tl)) and not bool(
            re.search(r"no loss of consciousness|no vomiting", tl)
        )
        cl = ["GL-CT-8.1"]
        if has_red_flag:
            st, why = "MET", "Head trauma with red-flag criteria documented."
        else:
            st, why, conf = "INSUFFICIENT", "Head CT requires documented red-flag criteria (LOC, vomiting, amnesia, or anticoagulants).", 0.6
    elif p == "physiotherapy":
        ok = bool(re.search(r"surgery|repair|trauma|functional deficit|limitation|restricted", tl))
        cl = ["GL-PT-7.1"]
        st = "MET" if ok else "INSUFFICIENT"
        conf = 0.85 if ok else 0.6
        why = "Post-surgical/functional deficit supports physical therapy." if ok else "Needs documented functional deficit or post-surgical indication."
    elif p == "tkr":
        ok = "severe" in tl and bool(re.search(r"\b([3-9]|\d{2})\s*months", tl))
        cl = ["GL-TKR-4.1"]
        st = "MET" if ok else "NOT_MET"
        why = "Severe OA with 3+ months failed conservative care." if ok else "Criteria for TKR not met."
    elif p == "arthroscopy":
        bad = "degenerative" in tl and "no meniscal" in tl
        cl = ["GL-KNEE-2.1"]
        st = "NOT_MET" if bad else "MET"
        why = "Degenerative OA alone is not an indication." if bad else "Meniscal tear with mechanical symptoms."
    elif p == "chemo":
        confirmed = bool(re.search(r"confirmed|biopsy[- ]proven", tl))
        has_plan = bool(re.search(r"treatment plan|plan attached", tl))
        cl = ["GL-ONC-6.1"]
        st = "MET" if (confirmed and has_plan) else "INSUFFICIENT"
        conf = 0.85 if st == "MET" else 0.6
        why = "Confirmed diagnosis and oncologist plan present." if st == "MET" else "Needs confirmed diagnosis and plan."
    elif p == "bariatric":
        m = re.search(r"bmi\s*(\d+)", tl)
        bmi = int(m.group(1)) if m else 0
        has_diet = bool(re.search(r"diet|supervised weight", tl))
        has_comorbidity = bool(re.search(r"type 2 diabetes|sleep apnea|comorbidit", tl)) and not bool(
            re.search(r"\bno\b[^.]*(?:diabetes|sleep apnea|comorbidit)", tl)
        )
        ok = has_diet and (bmi >= 40 or (bmi >= 35 and has_comorbidity))
        cl = ["GL-BAR-5.1"]
        st = "MET" if ok else "NOT_MET"
        why = "BMI and supervised weight-loss criteria satisfied." if ok else "BMI/comorbidity/diet criteria not met."
    elif p in ("cosmetic", "experimental"):
        st, why = "NOT_APPLICABLE", "Excluded by plan; no clinical review needed."
    elif hits and _is_guideline_relevant(hits[0], f"{treatment} {t}"):
        st, cl, why, conf = (
            "INSUFFICIENT",
            [hits[0]["clause_id"]],
            "Additional clinical documentation is required to apply the matching guideline.",
            0.6,
        )
    else:
        st, cl, why, conf = _no_guideline_result(hits)

    c["necessity_findings"] = {
        "status": st,
        "clauses": cl,
        "reason": why,
        "retrieved": hits,
        "confidence": conf,
    }
    log(c, "Medical Necessity", f"{st}: {', '.join(cl) or '-'}")


SYS = (
    "You are the Medical Necessity agent. Judge ONLY against the GUIDELINE CLAUSES given (retrieved by RAG). Never use outside medical knowledge. "
    "CRITICAL: If NONE of the retrieved clinical guidelines apply to the requested procedure or diagnosis (for example, an unseen specialty procedure or biologic medication not covered by the retrieved clauses), "
    'you MUST return "status": "NOT_APPLICABLE" and "clauses": [] rather than inventing a clause ID or forcing an unrelated guideline. '
    "If the treatment is excluded by the plan (cosmetic/experimental) use NOT_APPLICABLE with clauses []. "
    "If a retrieved guideline DOES apply to the procedure but the request lacks documentation needed to evaluate its criteria, use INSUFFICIENT and cite that guideline ID. "
    "Only use MET or NOT_MET when a directly applicable retrieved guideline clearly supports the determination, and cite that ID. "
    'Return {"status": "MET" | "NOT_MET" | "INSUFFICIENT" | "NOT_APPLICABLE", "clauses": [guideline IDs used], "reason": str, "confidence": 0-1}. Cite only IDs in the GUIDELINE CLAUSES.'
)


async def _llm(c):
    hits = retrieve(c["raw_request"], "guidelines", 5)
    r = await llm.ask_json(
        SYS,
        f"REQUEST:\n{c['raw_request']}\n\nGUIDELINE CLAUSES:\n"
        + "\n".join(f"{h['clause_id']}: {h['text']}" for h in hits),
    )
    ids = {h["clause_id"] for h in hits}
    raw_clauses = [str(i) for i in (r.get("clauses") or []) if i is not None]
    ungrounded = [i for i in raw_clauses if i not in ids]
    if ungrounded:
        raise AssertionError(f"ungrounded output: unknown clause(s) {', '.join(ungrounded)}")

    status = r.get("status")
    assert status in ("MET", "NOT_MET", "INSUFFICIENT", "NOT_APPLICABLE"), "invalid status"

    cl = list(dict.fromkeys(i for i in raw_clauses if i in ids))
    if status == "NOT_APPLICABLE":
        cl = []
    elif status in ("MET", "NOT_MET"):
        assert cl, "ungrounded output: MET/NOT_MET requires a valid retrieved clause"

    raw_conf = r.get("confidence")
    default_conf = 0.5 if status == "NOT_APPLICABLE" else 0.8
    conf = default_conf if raw_conf is None else float(raw_conf)
    if status == "NOT_APPLICABLE":
        conf = min(conf, 0.8)
    c["necessity_findings"] = {
        "status": status,
        "clauses": cl,
        "reason": str(r.get("reason") or ""),
        "retrieved": hits,
        "confidence": max(0.0, min(1.0, conf)),
    }
    log(c, "Medical Necessity", f"[LLM] {status}: {', '.join(cl) or '-'}")


async def run(c):
    await llm.with_fallback(c, "Medical Necessity", _llm, _rules)
