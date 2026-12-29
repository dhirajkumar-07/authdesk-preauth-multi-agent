"""Gemini Interactions REST / Semantic Kernel LLM layer.
Set GEMINI_API_KEY (aistudio.google.com) or OPENAI_API_KEY in .env / Vercel env vars.
No key (or FORCE_RULES=1) -> agents fall back to the built-in rule engine so the desk stays available."""
import asyncio
import json
import os
import re
import threading

try:
    import httpx
except ImportError:
    httpx = None

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from .case_record import log

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
_DEPRECATED_MODEL_PREFIXES = ("gemini-2.5-", "gemini-2.0-", "gemini-1.5-")
_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1/interactions"


def provider():
    if os.getenv("FORCE_RULES") == "1":
        return None
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key and (key.startswith("AIza") or len(key) > 20):
        return "gemini"
    if os.getenv("OPENAI_API_KEY", "").strip():
        return "openai"
    return None


def available():
    return provider() is not None


def MODEL():
    raw = (os.getenv("LLM_MODEL") or "").strip()
    if not raw:
        return DEFAULT_GEMINI_MODEL
    if provider() == "gemini" and raw.startswith(_DEPRECATED_MODEL_PREFIXES):
        return DEFAULT_GEMINI_MODEL
    return raw


def mode():
    p, m = provider(), MODEL()
    if p and not _auth_failed and (p != "gemini" or httpx is not None):
        label = "Google Gemini (Interactions API)" if p == "gemini" else "OpenAI (Semantic Kernel)"
        return {"mode": label, "provider": p, "model": m, "auth_failed": False}
    return {
        "mode": "Deterministic Grounded RAG (Offline)",
        "provider": p or "none",
        "model": m,
        "auth_failed": _auth_failed,
    }


_svc = _cfg = None
_svc_lock = threading.Lock()
_auth_failed = False


def _service():
    global _svc, _cfg
    if _svc:
        return _svc
    with _svc_lock:
        if _svc:
            return _svc
        from semantic_kernel import Kernel
        k = Kernel()
        if provider() == "gemini":
            from semantic_kernel.connectors.ai.google.google_ai import (
                GoogleAIChatCompletion,
                GoogleAIChatPromptExecutionSettings as S,
            )
            svc = GoogleAIChatCompletion(
                gemini_model_id=MODEL(),
                api_key=os.environ["GEMINI_API_KEY"].strip(),
            )
        else:
            from semantic_kernel.connectors.ai.open_ai import (
                OpenAIChatCompletion,
                OpenAIChatPromptExecutionSettings as S,
            )
            svc = OpenAIChatCompletion(
                ai_model_id=MODEL(),
                api_key=os.environ["OPENAI_API_KEY"].strip(),
            )
        k.add_service(svc)
        _svc, _cfg = svc, S()
        return _svc


def warmup():
    if provider() == "openai":
        try:
            _service()
        except Exception:
            pass


_http_client = None
_http_loop = None


def _get_http_client():
    global _http_client, _http_loop
    if httpx is None:
        raise RuntimeError("httpx is required for Gemini REST requests")
    current_loop = asyncio.get_running_loop()
    if _http_client is None or _http_client.is_closed or _http_loop is not current_loop:
        _http_client = httpx.AsyncClient(timeout=8.0)
        _http_loop = current_loop
    return _http_client


async def aclose():
    global _http_client, _http_loop
    if _http_client is not None and not _http_client.is_closed:
        await _http_client.aclose()
    _http_client = None
    _http_loop = None


def _scrub_secret(text: str) -> str:
    msg = str(text)
    for var in ("GEMINI_API_KEY", "OPENAI_API_KEY"):
        secret = os.getenv(var, "").strip()
        if secret and secret in msg:
            msg = msg.replace(secret, "[REDACTED]")
    return msg


def _extract_interaction_text(data):
    """Extract concatenated trailing text from a Gemini Interactions API response."""
    if not isinstance(data, dict):
        raise RuntimeError("Malformed Gemini interaction response: expected JSON object")
    output_text = data.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    steps = data.get("steps") or []
    parts = []
    for step in reversed(steps):
        if not isinstance(step, dict):
            continue
        if step.get("type") != "model_output":
            if parts:
                break
            continue
        step_texts = [
            item["text"]
            for item in (step.get("content") or [])
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        ]
        if step_texts:
            parts.insert(0, "".join(step_texts))
    text = "".join(parts).strip()
    if not text:
        status = data.get("status", "unknown")
        raise RuntimeError(f"Empty Gemini interaction output (status={status})")
    return text


def _extract_gemini_text(data):
    """Extract text from either Interactions API or legacy generateContent payloads."""
    if isinstance(data, dict) and ("steps" in data or "output_text" in data):
        return _extract_interaction_text(data)
    candidates = data.get("candidates") or [] if isinstance(data, dict) else []
    if not candidates:
        raise RuntimeError(f"Empty Gemini response: {str(data)[:160]}")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    if not parts or "text" not in parts[0]:
        raise RuntimeError(f"Malformed Gemini candidate: {str(candidates[0])[:160]}")
    return parts[0]["text"].strip()


async def ask_text(system, user, retries=2):
    global _auth_failed
    p = provider()
    if p == "gemini":
        if httpx is None:
            raise RuntimeError("httpx is required for Gemini REST requests")
        payload = {
            "model": MODEL(),
            "system_instruction": system,
            "input": user,
            "store": False,
        }
        headers = {
            "x-goog-api-key": os.environ["GEMINI_API_KEY"].strip(),
            "Content-Type": "application/json",
        }
        client = _get_http_client()
        for i in range(max(1, retries)):
            try:
                r = await client.post(_INTERACTIONS_URL, headers=headers, json=payload)
                if r.status_code in (401, 403):
                    _auth_failed = True
                    raise RuntimeError(f"HTTP {r.status_code}: {_scrub_secret(r.text[:200])}")
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {_scrub_secret(r.text[:200])}")
                return _extract_gemini_text(r.json())
            except Exception as e:
                err_msg = _scrub_secret(str(e))
                if any(k in err_msg for k in ("UNAUTHENTICATED", "API key not valid", "HTTP 401", "HTTP 403")):
                    _auth_failed = True
                    raise RuntimeError(err_msg) from None
                if any(k in err_msg for k in ("RESOURCE_EXHAUSTED", "daily limit", "HTTP 404", "NOT_FOUND", "HTTP 400")) or i == retries - 1:
                    raise RuntimeError(err_msg) from None
                await asyncio.sleep(0.4 * (i + 1))

    from semantic_kernel.contents import ChatHistory
    for i in range(max(1, retries)):
        try:
            h = ChatHistory()
            h.add_system_message(system)
            h.add_user_message(user)
            res = await asyncio.wait_for(
                _service().get_chat_message_content(chat_history=h, settings=_cfg),
                timeout=8.0,
            )
            return str(res).strip()
        except Exception as e:
            err_msg = _scrub_secret(str(e))
            if any(k in err_msg for k in ("UNAUTHENTICATED", "API key not valid", "401", "403")):
                _auth_failed = True
                raise RuntimeError(err_msg) from None
            if any(k in err_msg for k in ("RESOURCE_EXHAUSTED", "daily limit", "404", "NOT_FOUND")) or i == retries - 1:
                raise RuntimeError(err_msg) from None
            await asyncio.sleep(0.4 * (i + 1))


async def ask_json(system, user):
    t = await ask_text(system + "\nReply with ONE valid JSON object only. No markdown, no commentary.", user)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        raise ValueError(f"No JSON object in LLM response: {t[:120]}")
    return json.loads(m.group(0))


async def with_fallback(c, name, llm_fn, rules_fn):
    """LLM first (grounded on retrieved clauses, validated); on any error fall back to rules and say so in the audit log."""
    if available() and not _auth_failed:
        try:
            return await llm_fn(c)
        except Exception as e:
            c.setdefault("rule_fallbacks", [])
            if name not in c["rule_fallbacks"]:
                c["rule_fallbacks"].append(name)
            log(c, name, f"LLM failed ({type(e).__name__}: {_scrub_secret(e)[:80]}); used rule fallback")
    await rules_fn(c)
