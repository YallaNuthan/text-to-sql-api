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
from api.validator import validate_sql, dialect_from_db, is_safe_select_only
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
    schema: str
    db_id: Optional[str] = "default"
    db_type: Optional[str] = "sqlite"
    use_rag: Optional[bool] = True


class GenerateResponse(BaseModel):
    question: str
    sql: str
    valid: bool
    safe: bool
    cached: bool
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
    if not req.schema.strip():
        raise HTTPException(status_code=400, detail="Schema cannot be empty")

    start = time.time()

    schema_for_model = req.schema
    if req.use_rag:
        schema_for_model = retriever.get_relevant_schema(
            db_id=req.db_id,
            question=req.question,
            full_ddl=req.schema,
            top_k=12
        )

    cached_sql = get_cached_sql(req.question, schema_for_model, req.db_id)
    if cached_sql is not None:
        raw_sql = cached_sql
        was_cached = True
    else:
        raw_sql = generator.generate(question=req.question, schema=schema_for_model)
        set_cached_sql(req.question, schema_for_model, req.db_id, raw_sql)
        was_cached = False
    dialect = dialect_from_db(req.db_type)
    result = validate_sql(raw_sql, dialect=dialect)

    # Safety gate runs regardless of syntax validity -- a syntactically
    # valid DROP TABLE is still rejected here.
    is_safe, safety_reason = is_safe_select_only(result["sql"], dialect=dialect)

    if not is_safe:
        latency = round((time.time() - start) * 1000, 2)
        return GenerateResponse(
            question=req.question,
            sql="",
            valid=False,
            safe=False,
            cached=was_cached,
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
        error=result.get("error"),
        dialect=dialect,
        latency_ms=latency
    )