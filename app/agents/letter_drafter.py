from .. import llm
from ..case_record import log


def _template(c):
    p = c.get("parsed", {})
    d = c.get("decision") or c.get("ai_decision") or "MORE_INFO"
    hr = c.get("human_review") or {}
    cites = "\n".join(f"  - {i}: {c.get('clause_text', {}).get(i, '')}" for i in c.get("cited_clauses", []))
    treatment = p.get("treatment") or "the requested service"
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
        f"Basis for this decision:\n{cites}\n\n"
        f"{closing}\n\n"
        f"Sincerely,\nSynthCare Utilisation Management"
    )


SYS = (
    "You are the Letter Drafter agent for a health insurer. Write a professional pre-authorisation response letter that matches the FINAL DECISION exactly "
    "(approval / denial / request for more information). Cite every clause ID provided with its text. Do not add clauses, facts or promises not provided. "
    "For a denial, mention the human peer review and the right to appeal. Plain text, under 250 words."
)


async def _llm(c):
    cites = "\n".join(f"{i}: {c.get('clause_text', {}).get(i, '')}" for i in c.get("cited_clauses", []))
    c["letter"] = await llm.ask_text(
        SYS,
        f"FINAL DECISION: {c['decision']}\nCASE: {c['case_id']}\nPARSED: {c['parsed']}\nHUMAN REVIEW: {c['human_review']}\nCLAUSES:\n{cites}",
    )
    log(c, "Letter Drafter", f"[LLM] Drafted {c['decision']} letter")


async def _rules(c):
    c["letter"] = _template(c)
    log(c, "Letter Drafter", f"Drafted {c['decision']} letter")


async def run(c):
    await llm.with_fallback(c, "Letter Drafter", _llm, _rules)
