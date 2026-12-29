import re

from .. import llm
from ..case_record import log


def _grab(pattern, text):
    m = re.search(pattern, text, re.I | re.S)
    return (m.group(1) or "").strip(" .") if m else ""


async def _rules(c):
    t = c["raw_request"]
    treat = _grab(r"request\s+(.+?)\s+for\b", t) or t.split(".")[0].strip()
    patient = _grab(r"\b(P-?\d+)\b", t)
    if patient and not patient.upper().startswith("P-"):
        patient = f"P-{patient[1:]}"
    diagnosis = _grab(r"diagnosis:\s*(.+?)(?:\.\s*(?:provider|plan):|(?:provider|plan):|$)", t)
    provider = _grab(r"provider:\s*(.+?)(?:\.\s*plan:|\s+plan:|$)", t)
    plan = _grab(r"plan:\s*([^.\n]+)", t)
    c["parsed"] = {
        "patient": patient,
        "treatment": treat,
        "diagnosis": diagnosis,
        "provider": provider,
        "plan": plan or "Gold-500",
    }
    log(c, "Request Parser", f"Structured request: {treat}")


async def _llm(c):
    r = await llm.ask_json(
        "You are the Request Parser agent for a health insurer. Extract from the pre-authorisation request: "
        '{"patient": str, "treatment": str, "diagnosis": str, "provider": str, "plan": str}. '
        'Use "" if absent. Do not invent facts.',
        c["raw_request"],
    )
    c["parsed"] = {
        "patient": str(r.get("patient") or "").strip(),
        "treatment": str(r.get("treatment") or "").strip(),
        "diagnosis": str(r.get("diagnosis") or "").strip(),
        "provider": str(r.get("provider") or "").strip(),
        "plan": str(r.get("plan") or "").strip() or "Gold-500",
    }
    log(c, "Request Parser", f"[LLM] Structured request: {c['parsed']['treatment']}")


async def run(c):
    await llm.with_fallback(c, "Request Parser", _llm, _rules)
