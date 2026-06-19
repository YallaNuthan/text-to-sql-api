"""
Lightweight response cache: avoids re-calling the LLM for identical
(question, schema, db_id) combinations. Saves API quota, cost, and
latency on repeated/test traffic. Stored as a local JSON file so it
survives server restarts.
"""

import os
import json
import hashlib
import threading

CACHE_FILE = os.path.join(os.path.dirname(__file__), "..", "sql_cache.json")
_lock = threading.Lock()


def _cache_key(question: str, schema: str, db_id: str, file_fingerprint: str = "") -> str:
    """
    file_fingerprint is an optional extra signal (e.g. a db file's last-modified
    timestamp) so that if someone edits the underlying database file -- adds a
    column, renames a table -- without changing db_id, the cache key still
    changes and we don't serve a stale answer computed against the old schema.
    """
    raw = f"{db_id}|{question.strip().lower()}|{schema.strip()}|{file_fingerprint}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()

def _load_cache() -> dict:
    if not os.path.exists(CACHE_FILE):
        return {}
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_cache(cache: dict):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2)


def get_cached_sql(question: str, schema: str, db_id: str, file_fingerprint: str = ""):
    with _lock:
        cache = _load_cache()
    return cache.get(_cache_key(question, schema, db_id, file_fingerprint))


def set_cached_sql(question: str, schema: str, db_id: str, sql: str, file_fingerprint: str = ""):
    with _lock:
        cache = _load_cache()
        cache[_cache_key(question, schema, db_id, file_fingerprint)] = sql
        _save_cache(cache)