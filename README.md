# Natural-Language-to-SQL API

A FastAPI service that converts plain-English questions into executable SQL, with production-conscious safety guardrails and a self-correction retry loop.

## What it does

Ask a question like *"Which customers have spent more than 40 dollars in total?"* and get back validated, safe-to-run SQL — without writing SQL yourself.

## Key features

- **Schema auto-introspection** — point at a real SQLite file; no manual DDL needed
- **Self-correction loop** — generated SQL is dry-run against the real schema; on failure, the error is fed back to the model for a corrective retry
- **Safety guardrails** — AST-based validation blocks any destructive statement (DROP/DELETE/UPDATE/ALTER); only SELECT/CTE/UNION queries are ever executed
- **Automatic row-limiting** — non-aggregate queries get a safety LIMIT injected to prevent runaway scans
- **Schema-aware caching** — repeated questions are served instantly from cache; cache automatically invalidates if the underlying database file changes
- **API-key authentication** — fails closed; the server refuses to start without a configured key

## Results

Evaluated on the real-world **Chinook database** (digital music store: artists, albums, tracks, customers, invoices) across 20 hand-written questions spanning multi-table joins, date filtering, LIKE patterns, HAVING clauses, NULL handling, and nested subqueries.

| Metric | Result |
|---|---|
| Execution accuracy | **90% (18/20)** |
| SQL validity rate | 95% (19/20) |
| Avg latency | ~700-1100ms |

The self-correction loop alone improved raw accuracy from **60% → 90%** by catching hallucinated columns and SQL-dialect mismatches (e.g. `YEAR()` vs SQLite's `strftime()`) before returning a response.

## Architecture