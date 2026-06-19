"""
SQL validation and safety layer.

Two layers of defense before any generated SQL is trusted:
1. validate_sql()      -> syntax check / auto-fix (existing)
2. is_safe_select_only() -> hard block on anything that isn't a read-only SELECT,
                             and blocks multi-statement injection attempts.
"""

import re
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

COMMON_FIXES = [
    (r"```sql", ""),
    (r"```", ""),
    (r";;+", ";"),
]


def clean_sql(raw: str) -> str:
    sql = raw
    for pattern, replacement in COMMON_FIXES:
        sql = re.sub(pattern, replacement, sql, flags=re.IGNORECASE)
    return sql.strip()


def validate_sql(sql: str, dialect: str = "sqlite") -> dict:
    sql = clean_sql(sql)

    if not sql:
        return {"valid": False, "sql": "", "error": "Empty SQL returned", "dialect": dialect}

    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
        canonical = parsed.sql(dialect=dialect, pretty=True)
        return {"valid": True, "sql": canonical, "error": None, "dialect": dialect}
    except ParseError as e:
        try:
            transpiled = sqlglot.transpile(sql, write=dialect, pretty=True)[0]
            return {"valid": True, "sql": transpiled, "error": f"Auto-fixed: {str(e)}", "dialect": dialect}
        except Exception:
            return {"valid": False, "sql": sql, "error": str(e), "dialect": dialect}


def is_safe_select_only(sql: str, dialect: str = "sqlite"):
    """
    Hard safety gate. Returns (is_safe: bool, reason: str | None).

    Rejects:
    - multiple statements in one payload (classic injection pattern:
      "SELECT 1; DROP TABLE users;")
    - any root statement that isn't a SELECT / WITH(CTE) / UNION
    - any destructive sub-expression anywhere in the parse tree
      (covers cases like a destructive statement smuggled inside a
      subquery or CTE, not just at the top level)

    This is a heuristic AST-level guard, not a substitute for running
    the generated SQL against a database user that itself only has
    SELECT privileges -- that's the real defense-in-depth layer a
    production system needs (see README "Known limitations").
    """
    try:
        statements = sqlglot.parse(sql, dialect=dialect)
    except Exception as e:
        return False, f"parse error: {e}"

    statements = [
        s for s in statements
        if s is not None and type(s).__name__ != "Semicolon"
    ]

    if len(statements) == 0:
        return False, "empty statement"
    if len(statements) > 1:
        return False, "multiple statements detected (possible injection attempt)"

    root = statements[0]

    if not isinstance(root, (exp.Select, exp.Union, exp.With, exp.Subquery)):
        return False, f"root statement is not a SELECT (got {type(root).__name__})"

    blocked_keywords = ["INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE"]
    for node in root.walk():
        node_obj = node[0] if isinstance(node, tuple) else node
        type_name = type(node_obj).__name__.upper()
        if any(kw in type_name for kw in blocked_keywords):
            return False, f"destructive sub-expression found: {type(node_obj).__name__}"

    return True, None


def dialect_from_db(db_type: str) -> str:
    mapping = {
        "sqlite": "sqlite",
        "mysql": "mysql",
        "postgres": "postgres",
        "postgresql": "postgres",
    }
    return mapping.get(db_type.lower(), "sqlite")

def enforce_row_limit(sql: str, dialect: str = "sqlite", max_rows: int = 1000) -> str:
    """
    Safety net against runaway queries. If the query is a plain SELECT
    with no LIMIT clause and isn't a single-row aggregate query (COUNT,
    SUM, AVG with no GROUP BY), inject a LIMIT cap.

    Aggregate-only queries (e.g. SELECT COUNT(*) FROM employees) already
    return exactly one row, so they're left untouched -- capping them
    would be pointless and could even truncate legitimate GROUP BY result
    sets unexpectedly if we weren't careful here.
    """
    try:
        parsed = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:
        return sql  # if it doesn't parse, let validate_sql's error handling deal with it

    if not isinstance(parsed, exp.Select):
        return sql

    has_limit = parsed.args.get("limit") is not None
    has_group_by = parsed.args.get("group") is not None

    is_pure_aggregate = (
        not has_group_by
        and all(
            isinstance(e, (exp.Count, exp.Sum, exp.Avg, exp.Max, exp.Min))
            or (isinstance(e, exp.Alias) and isinstance(e.this, (exp.Count, exp.Sum, exp.Avg, exp.Max, exp.Min)))
            for e in parsed.expressions
        )
    )

    if has_limit or is_pure_aggregate:
        return sql

    parsed.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
    return parsed.sql(dialect=dialect, pretty=True)

import sqlite3


def try_execute_sqlite(sql: str, db_path: str):
    """
    Attempts to actually run the SQL against the real database (LIMIT 1,
    just to validate it executes -- not to fetch real results for the
    user). Returns (success: bool, error: str | None).

    This is what catches hallucinated columns/tables and wrong-dialect
    functions BEFORE the SQL is ever returned to the caller -- the gap
    identified in chinook eval (model inventing columns like 'a.Title'
    or using YEAR() instead of SQLite's strftime()).
    """
    if not db_path:
        return True, None  # can't dry-run without a real file; skip silently

    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        # Wrap in a subquery LIMIT to avoid pulling real data unnecessarily
        cur.execute(f"SELECT * FROM ({sql.rstrip(';')}) LIMIT 1")
        conn.close()
        return True, None
    except Exception as e:
        return False, str(e)