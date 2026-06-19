"""
Run with: uvicorn api.main:app --reload --port 8000
"""

import os
import time
from fastapi import FastAPI, HTTPException, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
from dotenv import load_dotenv

from rag.sql_generator import SQLGenerator
from rag.schema_retriever import SchemaRetriever
from rag.cache import get_cached_sql, set_cached_sql
from rag.schema_introspector import introspect_sqlite_schema, get_file_fingerprint
from api.validator import validate_sql, dialect_from_db, is_safe_select_only, enforce_row_limit, try_execute_sqlite

load_dotenv()

APP_API_KEY = os.getenv("APP_API_KEY")
if not APP_API_KEY:
    raise RuntimeError(
        "APP_API_KEY is not set in .env. Refusing to start an unauthenticated "
        "API. Add APP_API_KEY=<your-secret> to .env and restart."
    )

app = FastAPI(title="Text-to-SQL API", version="1.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

generator = SQLGenerator()
retriever = SchemaRetriever()


def verify_api_key(x_api_key: str = Header(None)):
    """
    Every protected endpoint requires a matching X-API-Key header.
    Fails closed: missing/wrong key -> 401, no fallback to "open" mode.
    """
    if x_api_key != APP_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key header")


class GenerateRequest(BaseModel):
    question: str
    schema: Optional[str] = None
    db_path: Optional[str] = None
    db_id: Optional[str] = "default"
    db_type: Optional[str] = "sqlite"
    use_rag: Optional[bool] = True


class GenerateResponse(BaseModel):
    question: str
    sql: str
    valid: bool
    safe: bool
    cached: bool
    corrected: bool
    error: Optional[str]
    dialect: str
    latency_ms: float


@app.get("/health")
def health():
    # Intentionally NOT behind auth -- standard practice so load
    # balancers / uptime monitors can check liveness without a credential.
    return {"status": "ok"}


@app.post("/generate-sql", response_model=GenerateResponse, dependencies=[Depends(verify_api_key)])
def generate_sql(req: GenerateRequest):
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="Question cannot be empty")
    if not req.schema and not req.db_path:
        raise HTTPException(status_code=400, detail="Either 'schema' or 'db_path' must be provided")

    start = time.time()

    file_fingerprint = ""
    if req.db_path:
        try:
            resolved_schema = introspect_sqlite_schema(req.db_path)
            file_fingerprint = get_file_fingerprint(req.db_path)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Could not read schema from db_path: {e}")
    else:
        resolved_schema = req.schema

    schema_for_model = resolved_schema
    if req.use_rag:
        schema_for_model = retriever.get_relevant_schema(
            db_id=req.db_id,
            question=req.question,
            full_ddl=resolved_schema,
            top_k=12
        )

    dialect = dialect_from_db(req.db_type)

    cached_sql = get_cached_sql(req.question, schema_for_model, req.db_id, file_fingerprint)
    was_corrected = False

    if cached_sql is not None:
        raw_sql = cached_sql
        was_cached = True
    else:
        raw_sql = generator.generate(question=req.question, schema=schema_for_model, dialect=dialect)

        # Self-correction: dry-run against the real DB file if we have one.
        # Catches hallucinated columns/tables and wrong-dialect functions
        # before ever returning bad SQL to the caller.
        if req.db_path:
            ok, exec_error = try_execute_sqlite(raw_sql, req.db_path)
            if not ok:
                corrected_sql = generator.generate_with_correction(
                    question=req.question,
                    schema=schema_for_model,
                    dialect=dialect,
                    failed_sql=raw_sql,
                    error=exec_error
                )
                ok2, _ = try_execute_sqlite(corrected_sql, req.db_path)
                if ok2:
                    raw_sql = corrected_sql
                    was_corrected = True

        set_cached_sql(req.question, schema_for_model, req.db_id, raw_sql, file_fingerprint)
        was_cached = False

    result = validate_sql(raw_sql, dialect=dialect)

    # Safety gate runs regardless of syntax validity -- a syntactically
    # valid DROP TABLE is still rejected here.
    is_safe, safety_reason = is_safe_select_only(result["sql"], dialect=dialect)

    if is_safe:
        result["sql"] = enforce_row_limit(result["sql"], dialect=dialect)

    if not is_safe:
        latency = round((time.time() - start) * 1000, 2)
        return GenerateResponse(
            question=req.question,
            sql="",
            valid=False,
            safe=False,
            cached=was_cached,
            corrected=was_corrected,
            error=f"Blocked by safety guard: {safety_reason}",
            dialect=dialect,
            latency_ms=latency
        )

    latency = round((time.time() - start) * 1000, 2)

    return GenerateResponse(
        question=req.question,
        sql=result["sql"],
        valid=result["valid"],
        safe=True,
        cached=was_cached,
        corrected=was_corrected,
        error=result.get("error"),
        dialect=dialect,
        latency_ms=latency
    )