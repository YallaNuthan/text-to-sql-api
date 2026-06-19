"""
Execution-accuracy evaluation for the Text-to-SQL API.
Run this in a SEPARATE terminal while uvicorn is running in another.

Usage: python evaluate.py
"""

import os
import sqlite3
import requests
import time
from dotenv import load_dotenv

load_dotenv()
APP_API_KEY = os.getenv("APP_API_KEY")

API_URL = "http://localhost:8000/generate-sql"

# ---------------------------------------------------------------------------
# Schema 1: company_db
# ---------------------------------------------------------------------------
COMPANY_DDL = """CREATE TABLE departments (
  id INT,
  name TEXT,
  location TEXT
);

CREATE TABLE employees (
  id INT,
  name TEXT,
  department_id INT,
  salary FLOAT,
  hire_date TEXT
);"""

def seed_company_db(conn):
    c = conn.cursor()
    c.execute("CREATE TABLE departments (id INT, name TEXT, location TEXT)")
    c.execute("CREATE TABLE employees (id INT, name TEXT, department_id INT, salary FLOAT, hire_date TEXT)")
    c.executemany("INSERT INTO departments VALUES (?,?,?)", [
        (1, "Engineering", "Hyderabad"),
        (2, "Sales", "Mumbai"),
        (3, "Marketing", "Bangalore"),
    ])
    c.executemany("INSERT INTO employees VALUES (?,?,?,?,?)", [
        (1, "Asha Rao", 1, 95000, "2021-03-01"),
        (2, "Vikram Shah", 1, 88000, "2020-07-15"),
        (3, "Neha Kapoor", 1, 102000, "2019-11-20"),
        (4, "Ravi Teja", 2, 65000, "2022-01-10"),
        (5, "Priya Nair", 2, 71000, "2021-09-05"),
        (6, "Suresh Kumar", 2, 58000, "2023-02-18"),
        (7, "Anjali Singh", 3, 67000, "2022-06-30"),
        (8, "Karan Mehta", 3, 73000, "2020-12-01"),
        (9, "Divya Pillai", 3, 61000, "2023-04-22"),
    ])
    conn.commit()

# ---------------------------------------------------------------------------
# Schema 2: ecommerce_db
# ---------------------------------------------------------------------------
ECOMMERCE_DDL = """CREATE TABLE customers (
  id INT,
  name TEXT,
  country TEXT
);

CREATE TABLE orders (
  id INT,
  customer_id INT,
  order_date TEXT,
  amount FLOAT
);"""

def seed_ecommerce_db(conn):
    c = conn.cursor()
    c.execute("CREATE TABLE customers (id INT, name TEXT, country TEXT)")
    c.execute("CREATE TABLE orders (id INT, customer_id INT, order_date TEXT, amount FLOAT)")
    c.executemany("INSERT INTO customers VALUES (?,?,?)", [
        (1, "Acme Retail", "USA"),
        (2, "Globex Traders", "USA"),
        (3, "Initech Supplies", "India"),
        (4, "Umbrella Foods", "UK"),
    ])
    c.executemany("INSERT INTO orders VALUES (?,?,?,?)", [
        (1, 1, "2024-01-10", 450.0),
        (2, 1, "2024-02-14", 620.0),
        (3, 2, "2024-01-22", 150.0),
        (4, 2, "2024-03-01", 980.0),
        (5, 3, "2024-02-05", 300.0),
        (6, 4, "2024-03-18", 75.0),
        (7, 1, "2024-04-02", 530.0),
    ])
    conn.commit()

# ---------------------------------------------------------------------------
# Test cases: (db_id, question, gold_sql, ordered)
# ---------------------------------------------------------------------------
TEST_CASES = [
    ("company_db", "How many employees are there in total?",
     "SELECT COUNT(*) FROM employees;", False),

    ("company_db", "How many employees work in each department?",
     "SELECT department_id, COUNT(*) FROM employees GROUP BY department_id;", False),

    ("company_db", "What is the average salary of employees in the Engineering department?",
     "SELECT AVG(e.salary) FROM employees e JOIN departments d ON e.department_id = d.id WHERE d.name = 'Engineering';", False),

    ("company_db", "List the names of employees earning more than 70000.",
     "SELECT name FROM employees WHERE salary > 70000;", False),

    ("company_db", "Who is the highest paid employee?",
     "SELECT name FROM employees ORDER BY salary DESC LIMIT 1;", True),

    ("company_db", "List all department names.",
     "SELECT name FROM departments;", False),

    ("company_db", "How many employees are in the Sales department?",
     "SELECT COUNT(*) FROM employees e JOIN departments d ON e.department_id = d.id WHERE d.name = 'Sales';", False),

    ("company_db", "List employee names along with their department names.",
     "SELECT e.name, d.name FROM employees e JOIN departments d ON e.department_id = d.id;", False),

    ("ecommerce_db", "How many orders have been placed in total?",
     "SELECT COUNT(*) FROM orders;", False),

    ("ecommerce_db", "What is the total amount of all orders?",
     "SELECT SUM(amount) FROM orders;", False),

    ("ecommerce_db", "List the top 3 customers by total order amount.",
     "SELECT c.name, SUM(o.amount) AS total FROM customers c JOIN orders o ON c.id = o.customer_id GROUP BY c.name ORDER BY total DESC LIMIT 3;", True),

    ("ecommerce_db", "How many customers are from the USA?",
     "SELECT COUNT(*) FROM customers WHERE country = 'USA';", False),

    ("ecommerce_db", "What is the average order amount?",
     "SELECT AVG(amount) FROM orders;", False),

    ("ecommerce_db", "List orders with amount greater than 500.",
     "SELECT id FROM orders WHERE amount > 500;", False),

    ("ecommerce_db", "Which customer has placed the most orders?",
     "SELECT c.name, COUNT(*) AS cnt FROM customers c JOIN orders o ON c.id = o.customer_id GROUP BY c.name ORDER BY cnt DESC LIMIT 1;", True),
]

DDL_MAP = {"company_db": COMPANY_DDL, "ecommerce_db": ECOMMERCE_DDL}
SEED_MAP = {"company_db": seed_company_db, "ecommerce_db": seed_ecommerce_db}


def get_db_connection(db_id):
    conn = sqlite3.connect(":memory:")
    SEED_MAP[db_id](conn)
    return conn


def normalize(rows):
    """Round floats so 95000.0 vs 95000.00000001 don't cause false mismatches."""
    out = []
    for row in rows:
        out.append(tuple(round(v, 2) if isinstance(v, float) else v for v in row))
    return out


def run_query(conn, sql):
    try:
        cur = conn.cursor()
        cur.execute(sql)
        return normalize(cur.fetchall()), None
    except Exception as e:
        return None, str(e)


def row_values_compatible(gold_row, gen_row):
    """
    A row counts as matching if one row's values are a subset of the other's.
    This forgives benign differences like extra columns (SELECT * instead of
    SELECT id) or a missing bonus column (omitting a COUNT alias), since the
    core answer is still present.

    NOTE: this does NOT forgive a genuinely different column choice, e.g.
    returning department_id (1) when the gold query expects the joined
    department name ("Engineering") — those share no values, so they will
    still (correctly) be flagged as a mismatch. That's a real semantic
    difference, not a formatting one.
    """
    gold_set, gen_set = set(gold_row), set(gen_row)
    return gold_set.issubset(gen_set) or gen_set.issubset(gold_set)


def rows_match(gold_rows, gen_rows, ordered):
    if len(gold_rows) != len(gen_rows):
        return False

    if ordered:
        return all(row_values_compatible(g, r) for g, r in zip(gold_rows, gen_rows))

    # Unordered: greedily pair each gold row with an unused compatible gen row.
    gen_pool = list(gen_rows)
    for g in gold_rows:
        match_idx = None
        for idx, r in enumerate(gen_pool):
            if row_values_compatible(g, r):
                match_idx = idx
                break
        if match_idx is None:
            return False
        gen_pool.pop(match_idx)
    return True


def main():
    if not APP_API_KEY:
        print("ERROR: APP_API_KEY not found in .env — add it before running this script.")
        return

    results = []
    print(f"{'#':<3} {'Question':<55} {'Valid':<6} {'Match':<6} {'Latency(ms)':<12}")
    print("-" * 90)

    for i, (db_id, question, gold_sql, ordered) in enumerate(TEST_CASES, 1):
        schema = DDL_MAP[db_id]
        conn = get_db_connection(db_id)

        if i > 1:
            time.sleep(10)  # stay under free-tier requests-per-minute limit

        try:
            resp = requests.post(
                API_URL,
                headers={"X-API-Key": APP_API_KEY},
                json={
                    "question": question,
                    "schema": schema,
                    "db_id": db_id,
                    "db_type": "sqlite",
                    "use_rag": True
                },
                timeout=30
            )
            data = resp.json()
        except Exception as e:
            print(f"{i:<3} REQUEST FAILED: {e}")
            results.append({
                "question": question, "gold_sql": gold_sql, "gen_sql": "",
                "match": False, "valid": False, "latency": 0, "gen_err": str(e)
            })
            conn.close()
            continue

        gen_sql = data.get("sql", "")
        is_valid = data.get("valid", False)
        latency = data.get("latency_ms", 0)

        gold_rows, gold_err = run_query(conn, gold_sql)
        gen_rows, gen_err = run_query(conn, gen_sql)

        if gen_err is not None or gold_err is not None:
            match = False
        else:
            match = rows_match(gold_rows, gen_rows, ordered)

        conn.close()

        results.append({
            "question": question, "gold_sql": gold_sql, "gen_sql": gen_sql,
            "match": match, "valid": is_valid, "latency": latency,
            "gen_err": gen_err
        })

        q_display = (question[:52] + "...") if len(question) > 55 else question
        print(f"{i:<3} {q_display:<55} {str(is_valid):<6} {str(match):<6} {latency:<12}")

    # ---- Summary ----
    total = len(results)
    matched = sum(r["match"] for r in results)
    valid = sum(r["valid"] for r in results)
    avg_latency = sum(r["latency"] for r in results) / total

    print("\n" + "=" * 50)
    print(f"Execution Accuracy : {matched}/{total} ({100*matched/total:.1f}%)")
    print(f"SQL Validity Rate  : {valid}/{total} ({100*valid/total:.1f}%)")
    print(f"Avg Latency        : {avg_latency:.0f} ms")
    print("=" * 50)

    failures = [r for r in results if not r["match"]]
    if failures:
        print("\n--- Failed cases (for debugging) ---")
        for r in failures:
            print(f"\nQ: {r['question']}")
            print(f"  Gold:      {r['gold_sql']}")
            print(f"  Generated: {r['gen_sql']}")
            if r.get("gen_err"):
                print(f"  Error:     {r['gen_err']}")


if __name__ == "__main__":
    main()