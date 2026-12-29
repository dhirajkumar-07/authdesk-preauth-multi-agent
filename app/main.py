import asyncio
from contextlib import asynccontextmanager
import json
import os
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import llm
from .case_record import STORE
from .evaluation import evaluate
from .orchestrator import run_case, apply_review
from .rag import DATA, clause_counts


@asynccontextmanager
async def lifespan(app: FastAPI):
    warmup_task = asyncio.create_task(asyncio.to_thread(llm.warmup))
    try:
        yield
    finally:
        warmup_task.cancel()
        await llm.aclose()


app = FastAPI(
    title="AuthDesk: Treatment Pre-Authorisation Decision Desk",
    lifespan=lifespan,
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


# Directory discovery across local and serverless (Vercel) paths
_candidates = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static"),
    os.path.join(os.getcwd(), "static"),
]
STATIC = next(
    (p for p in _candidates if os.path.isdir(p) and os.path.exists(os.path.join(p, "index.html"))),
    _candidates[0],
)


def _read_index_html():
    for p in (
        os.path.join(STATIC, "index.html"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static", "index.html"),
        os.path.join(os.getcwd(), "static", "index.html"),
    ):
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return f.read()
            except OSError:
                pass
    return "<h1>AuthDesk: Treatment Pre-Authorisation Decision Desk</h1><p>Frontend loading...</p>"


class NewCase(BaseModel):
    request: str = Field(..., min_length=1, max_length=10000)

    @field_validator("request")
    @classmethod
    def must_not_be_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Request text must not be empty.")
        return stripped


class Review(BaseModel):
    verdict: Literal["UPHOLD", "OVERTURN", "REQUEST_INFO"]
    reviewer: str = Field(default="Clinical Peer Reviewer", max_length=200)
    notes: str = Field(default="", max_length=2000)


# Root HTML UI (handles direct, /api, and Vercel internal rewritten destinations)
@app.get("/")
@app.get("/api")
@app.get("/api/")
@app.get("/api/index")
@app.get("/api/index.py")
async def index():
    return HTMLResponse(_read_index_html(), status_code=200)


@app.get("/health")
@app.get("/api/health")
@app.get("/api/index.py/health")
async def health():
    return {
        "status": "ok",
        "cases": len(STORE),
        "clauses": clause_counts(),
        "llm": llm.mode(),
    }


@app.post("/cases")
@app.post("/api/cases")
@app.post("/api/index.py/cases")
async def create(b: NewCase):
    return await run_case(b.request)


@app.get("/cases")
@app.get("/api/cases")
@app.get("/api/index.py/cases")
async def list_cases():
    return sorted(STORE.values(), key=lambda c: c["created"], reverse=True)


@app.get("/cases/{cid}")
@app.get("/api/cases/{cid}")
@app.get("/api/index.py/cases/{cid}")
async def get_case(cid: str):
    if cid not in STORE:
        raise HTTPException(404, "Case not found")
    return STORE[cid]


@app.post("/cases/{cid}/review")
@app.post("/api/cases/{cid}/review")
@app.post("/api/index.py/cases/{cid}/review")
async def review(cid: str, b: Review):
    if cid not in STORE:
        raise HTTPException(404, "Case not found")
    return await apply_review(cid, b.verdict, b.reviewer, b.notes)


@app.post("/evaluate")
@app.post("/api/evaluate")
@app.post("/api/index.py/evaluate")
async def run_eval():
    return await evaluate()


@app.get("/samples")
@app.get("/api/samples")
@app.get("/api/index.py/samples")
async def samples():
    cases_file = os.path.join(DATA, "test_requests.json")
    if not os.path.exists(cases_file):
        cases_file = os.path.join(DATA, "test_cases.json")
    if not os.path.exists(cases_file):
        for c in _candidates:
            for name in ("test_requests.json", "test_cases.json"):
                alt = os.path.join(os.path.dirname(c), "data", name)
                if os.path.exists(alt):
                    cases_file = alt
                    break
            if os.path.exists(cases_file):
                break
    if not os.path.exists(cases_file):
        raise HTTPException(404, "Sample benchmark dataset not found")
    with open(cases_file, encoding="utf-8") as f:
        return json.load(f)


@app.get("/mode")
@app.get("/api/mode")
@app.get("/api/index.py/mode")
async def mode():
    return llm.mode()


if os.path.isdir(STATIC):
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
