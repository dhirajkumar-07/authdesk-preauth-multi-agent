import re

from .. import llm
from ..case_record import log

_INTERNAL_GAP_RE = re.compile(
    r"only cover|provided guideline|provided plan|retrieved|chromadb|knowledge base|"
    r"no matching guideline|available criteria|not covered by the available|"
    r"could not match a covered service|rule fallback|llm failed|ungrounded|total knee replacement.*chemotherapy",
    re.I,
)


def _is_safe_provider_text(text):
    t = (text or "").strip()
    return bool(t) and not _INTERNAL_GAP_RE.search(t)


def _join_clauses(c):
    clauses = c.get("cited_clauses") or []
    return ", ".join(clauses)


def synthesize_provider_rationale(c):
    """Build a single, cohesive, provider-facing clinical rationale paragraph without exposing internal RAG/KB gaps."""
    p = c.get("parsed") or {}
    cov = c.get("coverage_findings") or {}
    nec = c.get("necessity_findings") or {}
    d = c.get("decision") or c.get("ai_decision") or "MORE_INFO"
    treatment = p.get("treatment") or "the requested procedure"
    clause_str = _join_clauses(c)
    cov_st = cov.get("status")
    nec_st = nec.get("status")
    cov_reason = (cov.get("reason") or "").strip()
    nec_reason = (nec.get("reason") or "").strip()

    if d == "APPROVE":
        if _is_safe_provider_text(nec_reason) and not nec_reason.endswith("."):
            nec_reason += "."
        basis = f" under {clause_str}" if clause_str else ""
        if _is_safe_provider_text(nec_reason):
            return (
                f"Following benefit and clinical utilisation review, {treatment} is a covered benefit{basis} "
                f"and the submitted clinical documentation satisfies applicable medical necessity criteria. {nec_reason}"
            )
        return (
            f"Following benefit and clinical utilisation review, {treatment} is a covered benefit{basis} "
            f"and the submitted clinical documentation satisfies applicable medical necessity criteria."
        )

    if d == "DENY":
        basis = f" under {clause_str}" if clause_str else ""
        if cov_st == "EXCLUDED":
            reason_bit = f" {cov_reason.rstrip('.')}." if _is_safe_provider_text(cov_reason) else ""
            return (
                f"Following benefit review, {treatment} is not eligible for coverage{basis}.{reason_bit} "
                "This adverse determination is subject to clinical peer review and appeal rights under PLAN-7.3."
            )
        reason_bit = f" {nec_reason.rstrip('.')}." if _is_safe_provider_text(nec_reason) else ""
        return (
            f"Following clinical utilisation review, the submitted documentation for {treatment} does not meet "
            f"applicable medical necessity criteria{basis}.{reason_bit} "
            "This adverse determination is subject to clinical peer review and appeal rights under PLAN-7.3."
        )

    # MORE_INFO
    basis = f" ({clause_str})" if clause_str else ""
    parts = [
        f"The pre-authorisation request for {treatment} requires additional review prior to determination{basis}."
    ]
    if _is_safe_provider_text(cov_reason):
        parts.append(cov_reason.rstrip(".") + ".")
    elif cov_st == "UNCLEAR":
        parts.append("Additional clinical documentation and benefit verification are needed to complete the assessment under PLAN-7.2.")

    if nec_st == "NOT_APPLICABLE":
        parts.append("Specialty clinical criteria for this procedure require physician peer review under PLAN-7.3.")
    elif _is_safe_provider_text(nec_reason):
        parts.append(nec_reason.rstrip(".") + ".")
    else:
        parts.append("Please submit any supporting clinical notes, diagnostic findings, and prior treatment history required to complete the review.")

    return " ".join(parts)


def _template(c):
    p = c.get("parsed", {})
    d = c.get("decision") or c.get("ai_decision") or "MORE_INFO"
    hr = c.get("human_review") or {}
    cites = "\n".join(f"  - {i}: {c.get('clause_text', {}).get(i, '')}" for i in c.get("cited_clauses", []))
    treatment = p.get("treatment") or "the requested service"
    rationale = synthesize_provider_rationale(c)
    if d == "APPROVE":
        body = f"We are pleased to confirm that pre-authorisation for {treatment} has been APPROVED."
        closing = "Please retain this approval notice for billing and scheduling purposes."
    elif d == "DENY":
        review_note = (
            f" This decision was reviewed by {hr.get('reviewer') or 'a human peer reviewer'} ({hr['verdict']})."
            if hr.get("verdict")
            else " This adverse determination is subject to clinical peer review."
        )
        body = f"After clinical and benefit review, pre-authorisation for {treatment} has been DENIED.{review_note}"
        closing = "Under PLAN-7.3, you may appeal this decision within 60 calendar days or request a peer-to-peer review."
    else:
        body = f"We need additional information before deciding on {treatment}. Please send the missing clinical documentation."
        closing = "Please submit the requested documentation to complete this pre-authorisation review."

    return (
        f"Re: Pre-authorisation request, patient {p.get('patient') or 'N/A'} (Case {c['case_id']})\n"
        f"Provider: {p.get('provider') or 'N/A'}\n"
        f"Plan: {p.get('plan') or 'Gold-500'}\n\n"
        f"Dear Provider,\n\n"
        f"{body}\n\n"
        f"CLINICAL RATIONALE:\n{rationale}\n\n"
        f"Basis for this decision:\n{cites}\n\n"
        f"{closing}\n\n"
        f"Sincerely,\nSynthCare Utilisation Management"
    )


SYS = (
    "You are the Letter Drafter agent for a health insurer. Write a professional pre-authorisation response letter that matches the FINAL DECISION exactly "
    "(approval / denial / request for more information). Synthesize the benefit and clinical findings into a single, cohesive, provider-facing clinical rationale paragraph. "
    "CRITICAL: NEVER expose internal knowledge-base or RAG limitations, NEVER mention what guidelines are 'provided' or 'missing' in the database, and NEVER list unrelated diseases or procedures. "
    'If medical necessity status is NOT_APPLICABLE, state professionally: "Specialty clinical criteria for this procedure require physician peer review under PLAN-7.3." '
    "Cite every clause ID provided with its text. Do not add clauses, facts or promises not provided. "
    "For a denial, mention the human peer review and the right to appeal. Plain text, under 250 words."
)


async def _llm(c):
    cites = "\n".join(f"{i}: {c.get('clause_text', {}).get(i, '')}" for i in c.get("cited_clauses", []))
    rationale = synthesize_provider_rationale(c)
    c["provider_rationale"] = rationale
    c["letter"] = await llm.ask_text(
        SYS,
        f"FINAL DECISION: {c['decision']}\n"
        f"CASE: {c['case_id']}\n"
        f"PARSED: {c['parsed']}\n"
        f"HUMAN REVIEW: {c['human_review']}\n"
        f"SYNTHESIZED PROVIDER RATIONALE:\n{rationale}\n"
        f"NECESSITY STATUS: {(c.get('necessity_findings') or {}).get('status')}\n"
        f"CLAUSES:\n{cites}",
    )
    log(c, "Letter Drafter", f"[LLM] Drafted {c['decision']} letter")


async def _rules(c):
    c["provider_rationale"] = synthesize_provider_rationale(c)
    c["letter"] = _template(c)
    log(c, "Letter Drafter", f"Drafted {c['decision']} letter")


async def run(c):
    await llm.with_fallback(c, "Letter Drafter", _llm, _rules)
