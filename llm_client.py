"""LLM Client with Microsoft Semantic Kernel integration and deterministic offline rule fallback."""
import asyncio
import json
import os
import re
from typing import Dict, Any, Callable, Awaitable

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def provider() -> str:
    if os.getenv("FORCE_RULES") == "1":
        return None
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key and (key.startswith("AIzaSy") or len(key) > 20):
        return "gemini"
    if os.getenv("OPENAI_API_KEY", "").strip():
        return "openai"
    return None


def is_llm_available() -> bool:
    return provider() is not None


def get_model_name() -> str:
    raw = (os.getenv("LLM_MODEL") or "").strip()
    if not raw or (provider() == "gemini" and raw.startswith(("gemini-2.5-", "gemini-2.0-", "gemini-1.5-"))):
        return "gemini-3.5-flash-lite"
    return raw


_sk_kernel = None
_sk_chat = None


def get_chat_service():
    global _sk_kernel, _sk_chat
    if _sk_chat is not None:
        return _sk_chat
    p = provider()
    if p == "gemini":
        from semantic_kernel import Kernel
        from semantic_kernel.connectors.ai.google.google_ai import GoogleAIChatCompletion
        _sk_kernel = Kernel()
        _sk_chat = GoogleAIChatCompletion(
            gemini_model_id=get_model_name(),
            api_key=os.environ["GEMINI_API_KEY"].strip(),
        )
        return _sk_chat
    elif p == "openai":
        from semantic_kernel import Kernel
        from semantic_kernel.connectors.ai.open_ai import OpenAIChatCompletion
        _sk_kernel = Kernel()
        _sk_chat = OpenAIChatCompletion(
            ai_model_id=get_model_name(),
            api_key=os.environ["OPENAI_API_KEY"].strip(),
        )
        return _sk_chat
    return None


async def ask_text(system_prompt: str, user_content: str) -> str:
    svc = get_chat_service()
    if not svc:
        raise RuntimeError("No LLM service configured.")
    from semantic_kernel.contents import ChatHistory
    h = ChatHistory()
    h.add_system_message(system_prompt)
    h.add_user_message(user_content)
    res = await asyncio.wait_for(svc.get_chat_message_content(chat_history=h), timeout=8.0)
    return str(res).strip()


async def ask_json(system_prompt: str, user_content: str) -> Dict[str, Any]:
    prompt = system_prompt + "\nReturn ONLY a single valid JSON object. No markdown fences, no explanation."
    txt = await ask_text(prompt, user_content)
    m = re.search(r"\{.*\}", txt, re.DOTALL)
    if not m:
        raise ValueError(f"No JSON object found in response: {txt[:100]}")
    return json.loads(m.group(0))


async def with_fallback(
    agent_name: str,
    llm_func: Callable[[Any], Awaitable[Any]],
    rule_func: Callable[[Any], Any],
    case_record: Any,
) -> Any:
    """Execute LLM agent function if available, otherwise seamlessly execute rule fallback."""
    if is_llm_available():
        try:
            return await llm_func(case_record)
        except Exception:
            # Fall back to rules on any rate limit, quota, or network exception
            return rule_func(case_record)
    return rule_func(case_record)

