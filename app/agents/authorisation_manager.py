from .. import llm
from ..case_record import log
from ..rag import clause_text


def _used_rule_fallback(c):
    if c.get("rule_fallbacks"):
        return True
    return any("used rule fallback" in (e.get("action") or "").lower() for e in c.get("audit_log", []))


def calibrate_confidence(c, decision, raw_conf):
    cov = c.get("coverage_findings") or {}
    nec = c.get("necessity_findings") or {}
    cov_st = cov.get("status")
    nec_st = nec.get("status")
    cov_conf = float(cov["confidence"]) if cov.get("confidence") is not None else 0.7
    nec_conf = float(nec["confidence"]) if nec.get("confidence") is not None else 0.7
    conf = max(0.0, min(1.0, float(raw_conf)))

    is_clear_exclusion = decision == "DENY" and cov_st == "EXCLUDED" and bool(cov.get("clauses"))
    is_clear_approval = (
        decision == "APPROVE"
        and cov_st == "COVERED_PRIOR_AUTH"
        and nec_st == "MET"
        and bool(cov.get("clauses"))
        and bool(nec.get("clauses"))
    )

    if not (is_clear_exclusion or is_clear_approval):
        conf = min(conf, 0.94)

    if decision == "MORE_INFO" and nec_st == "NOT_APPLICABLE":
        upstream_blend = round((min(cov_conf, nec_conf) + (cov_conf + nec_conf) / 2.0) / 2.0, 2)
        conf = min(conf, upstream_blend, 0.85)
    elif decision == "MORE_INFO":
        upstream_avg = round((cov_conf + nec_conf) / 2.0, 2)
        conf = min(conf, upstream_avg, 0.85)

    if _used_rule_fallback(c):
        conf = min(conf, 0.75)

    return round(max(0.0, min(1.0, conf)), 2)


async def _rules(c):
    cov, nec = c["coverage_findings"], c["necessity_findings"]
    if cov["status"] == "EXCLUDED":
        d, cl, raw_conf = "DENY", cov["clauses"], 0.95
    elif nec["status"] == "INSUFFICIENT":
        d, cl, raw_conf = "MORE_INFO", ["PLAN-7.2"] + nec["clauses"], 0.7
    elif nec["status"] == "NOT_MET":
        d, cl, raw_conf = "DENY", cov["clauses"] + nec["clauses"], 0.88
    elif cov["status"] == "UNCLEAR":
        d, cl, raw_conf = "MORE_INFO", ["PLAN-7.2"] + cov["clauses"] + nec["clauses"], 0.65
    else:
        d = "APPROVE"
        cl = cov["clauses"] + nec["clauses"]
        raw_conf = min(1.0, min(cov["confidence"], nec["confidence"]) + 0.05)
    conf = calibrate_confidence(c, d, raw_conf)
    cl = list(dict.fromkeys(cl))
    c.update(
        decision=d,
        ai_decision=d,
        confidence=conf,
        cited_clauses=cl,
        clause_text={i: clause_text(i) for i in cl},
    )
    log(c, "Authorisation Manager", f"{d} (confidence {conf}) citing {', '.join(cl)}")


SYS = (
    "You are the Authorisation Manager. Combine the Coverage and Medical Necessity findings into ONE decision. Rules: plan EXCLUDED -> DENY; "
    "medical criteria NOT_MET -> DENY; documentation INSUFFICIENT or coverage UNCLEAR -> MORE_INFO (cite PLAN-7.2); both fine -> APPROVE. "
    "Calibrate confidence honestly: only use >= 0.95 for a clear grounded exclusion or when full coverage and medical necessity criteria are unambiguously met. "
    "When coverage is UNCLEAR or necessity is NOT_APPLICABLE/INSUFFICIENT, confidence MUST be below 0.85 to reflect uncertainty. "
    'Return {"decision": "APPROVE"|"DENY"|"MORE_INFO", "cited_clauses": [IDs taken ONLY from the findings, plus PLAN-7.2 for MORE_INFO], "confidence": 0-1, "rationale": str}.'
)


async def _llm(c):
    cov, nec = c["coverage_findings"], c["necessity_findings"]
    pick = lambda f: {k: f[k] for k in ("status", "clauses", "reason")}
    r = await llm.ask_json(SYS, f"REQUEST:\n{c['raw_request']}\n\nCOVERAGE: {pick(cov)}\nNECESSITY: {pick(nec)}")
    allowed = set(cov["clauses"]) | set(nec["clauses"]) | {"PLAN-7.2"}
    cl = list(dict.fromkeys(i for i in (r.get("cited_clauses") or []) if i in allowed))
    assert r.get("decision") in ("APPROVE", "DENY", "MORE_INFO") and cl, "invalid decision"
    raw_conf = r.get("confidence")
    conf = calibrate_confidence(c, r["decision"], 0.8 if raw_conf is None else float(raw_conf))
    c.update(
        decision=r["decision"],
        ai_decision=r["decision"],
        confidence=conf,
        cited_clauses=cl,
        clause_text={i: clause_text(i) for i in cl},
    )
    c["rationale"] = str(r.get("rationale") or "")
    log(c, "Authorisation Manager", f"[LLM] {r['decision']} (confidence {c['confidence']}) citing {', '.join(cl)}")


async def run(c):
    await llm.with_fallback(c, "Authorisation Manager", _llm, _rules)
