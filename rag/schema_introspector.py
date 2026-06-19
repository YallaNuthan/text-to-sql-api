"""
Reads schema directly from a real SQLite database file, so callers
don't need to hand-write DDL text.
"""

import sqlite3


def introspect_sqlite_schema(db_path: str) -> str:
    """
    Connects to a SQLite file and reconstructs CREATE TABLE statements
    for every user table, in the same DDL format the rest of the
    pipeline (sql_generator, validator) already expects.
    """
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        tables = [row[0] for row in cur.fetchall()]

        if not tables:
            raise ValueError(f"No user tables found in '{db_path}'")

        ddl_statements = []
        for table in tables:
            cur.execute(f"PRAGMA table_info('{table}')")
            columns = cur.fetchall()
            # columns: (cid, name, type, notnull, dflt_value, pk)
            col_defs = [f"  {col[1]} {col[2]}" for col in columns]
            ddl = f"CREATE TABLE {table} (\n" + ",\n".join(col_defs) + "\n);"
            ddl_statements.append(ddl)

        return "\n\n".join(ddl_statements)
    finally:
        conn.close()


def list_tables(db_path: str) -> list[str]:
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()
        
import os


def get_file_fingerprint(db_path: str) -> str:
    """
    Cheap fingerprint for cache-busting: last-modified time + file size.
    Changes the instant the underlying .db file is edited, even if the
    schema text we'd generate from it happens to look the same.
    """
    try:
        stat = os.stat(db_path)
        return f"{stat.st_mtime}:{stat.st_size}"
    except FileNotFoundError:
        return ""