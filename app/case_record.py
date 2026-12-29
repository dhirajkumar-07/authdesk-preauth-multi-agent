"""Shared Case Record: every agent reads and writes this dict. Includes the audit log and write history."""
import datetime
import json
import os
import tempfile
import threading
import uuid

STORE = {}
_STORE_LOCK = threading.Lock()
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "cases.json")
TMP_PATH = os.path.join(tempfile.gettempdir(), "cases.json")


def _load_file(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            disk_cases = json.load(f)
        if isinstance(disk_cases, dict):
            return disk_cases
        if isinstance(disk_cases, list):
            return {c["case_id"]: c for c in disk_cases if isinstance(c, dict) and "case_id" in c}
    except Exception:
        return {}
    return {}


# Persistent storage: load existing cases from disk (and serverless /tmp fallback if present)
STORE.update(_load_file(PATH))
_tmp_cases = _load_file(TMP_PATH)
if _tmp_cases:
    STORE.update(_tmp_cases)


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def new_case(raw, register=True):
    c = {
        "case_id": uuid.uuid4().hex[:8],
        "created": now(),
        "raw_request": raw,
        "status": "RUNNING",
        "parsed": {},
        "coverage_findings": {},
        "necessity_findings": {},
        "decision": None,
        "ai_decision": None,
        "confidence": 0.0,
        "cited_clauses": [],
        "clause_text": {},
        "human_review": {"required": False, "reviewer": None, "verdict": None, "notes": None},
        "letter": "",
        "audit_log": [],
        "history": [],
    }
    if register:
        with _STORE_LOCK:
            STORE[c["case_id"]] = c
    return c


def record_write(c, field, value, written_by):
    c[field] = value
    c.setdefault("history", []).append({
        "field": field,
        "value": value,
        "written_by": written_by,
        "timestamp": now(),
    })


def log(c, agent, action):
    c["audit_log"].append({"agent": agent, "timestamp": now(), "action": action})


def _atomic_write_json(target_path, data):
    target_dir = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(target_dir, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target_dir, prefix=".cases_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp_name, target_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save():
    with _STORE_LOCK:
        snapshot = dict(STORE)
    try:
        _atomic_write_json(PATH, snapshot)
    except OSError:
        try:
            _atomic_write_json(TMP_PATH, snapshot)
        except OSError:
            pass
