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