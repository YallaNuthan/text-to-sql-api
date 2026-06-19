"""
Expanded execution-accuracy evaluation against the real Chinook database.
Covers: multi-table joins (3+), date/time filtering, LIKE patterns,
HAVING clauses, NULL handling, and nested subqueries -- the gaps in the
original 15-question synthetic test suite.

Run this in a SEPARATE terminal while uvicorn is running in another.
Usage: python evaluate_chinook.py
"""

import os
import sqlite3
import requests
import time
from dotenv import load_dotenv

load_dotenv()
APP_API_KEY = os.getenv("APP_API_KEY")

API_URL = "http://localhost:8000/generate-sql"
DB_PATH = "chinook.db"

# ---------------------------------------------------------------------------
# Test cases: (question, gold_sql, ordered, category)
# ---------------------------------------------------------------------------
TEST_CASES = [
    # --- Simple aggregation (baseline) ---
    ("How many tracks are there in total?",
     "SELECT COUNT(*) FROM Track;", False, "aggregation"),

    ("How many customers are there from Canada?",
     "SELECT COUNT(*) FROM Customer WHERE Country = 'Canada';", False, "filter"),

    # --- 2-table joins ---
    ("List all albums by the artist named AC/DC.",
     "SELECT al.Title FROM Album al JOIN Artist ar ON al.ArtistId = ar.ArtistId WHERE ar.Name = 'AC/DC';", False, "join"),

    ("How many tracks belong to the genre Rock?",
     "SELECT COUNT(*) FROM Track t JOIN Genre g ON t.GenreId = g.GenreId WHERE g.Name = 'Rock';", False, "join"),

    # --- 3+ table joins ---
    ("List the track names and artist names for tracks in the album 'Let There Be Rock'.",
     "SELECT t.Name, ar.Name FROM Track t JOIN Album al ON t.AlbumId = al.AlbumId JOIN Artist ar ON al.ArtistId = ar.ArtistId WHERE al.Title = 'Let There Be Rock';", False, "multi_join"),

    ("How many tracks has each customer purchased? Show customer name and count.",
     "SELECT c.FirstName || ' ' || c.LastName AS name, COUNT(il.InvoiceLineId) AS cnt FROM Customer c JOIN Invoice i ON c.CustomerId = i.CustomerId JOIN InvoiceLine il ON i.InvoiceId = il.InvoiceId GROUP BY c.CustomerId;", False, "multi_join"),

    ("List the genre name and artist name for each track in the playlist 'Music'.",
     "SELECT g.Name, ar.Name FROM PlaylistTrack pt JOIN Track t ON pt.TrackId = t.TrackId JOIN Genre g ON t.GenreId = g.GenreId JOIN Album al ON t.AlbumId = al.AlbumId JOIN Artist ar ON al.ArtistId = ar.ArtistId JOIN Playlist p ON pt.PlaylistId = p.PlaylistId WHERE p.Name = 'Music';", False, "multi_join"),

    # --- Date / time filtering ---
    ("How many invoices were created in the year 2010?",
     "SELECT COUNT(*) FROM Invoice WHERE strftime('%Y', InvoiceDate) = '2010';", False, "date"),

    ("List invoices with a total greater than 15 dollars, ordered by date.",
     "SELECT InvoiceId, InvoiceDate, Total FROM Invoice WHERE Total > 15 ORDER BY InvoiceDate;", True, "date"),

    ("What is the total invoice amount for invoices between 2009-01-01 and 2009-12-31?",
     "SELECT SUM(Total) FROM Invoice WHERE InvoiceDate >= '2009-01-01' AND InvoiceDate <= '2009-12-31';", False, "date"),

    # --- LIKE / pattern matching ---
    ("Find all tracks with 'Love' in the track name.",
     "SELECT Name FROM Track WHERE Name LIKE '%Love%';", False, "pattern"),

    ("List customers whose email ends with '@gmail.com'.",
     "SELECT FirstName, LastName, Email FROM Customer WHERE Email LIKE '%@gmail.com';", False, "pattern"),

    # --- HAVING clauses ---
    ("List genres that have more than 100 tracks.",
     "SELECT g.Name FROM Genre g JOIN Track t ON g.GenreId = t.GenreId GROUP BY g.Name HAVING COUNT(t.TrackId) > 100;", False, "having"),

    ("Which customers have spent more than 40 dollars in total? Show name and total spent.",
     "SELECT c.FirstName || ' ' || c.LastName AS name, SUM(i.Total) AS total FROM Customer c JOIN Invoice i ON c.CustomerId = i.CustomerId GROUP BY c.CustomerId HAVING SUM(i.Total) > 40;", False, "having"),

    # --- NULL handling ---
    ("List employees who have no manager (ReportsTo is null).",
     "SELECT FirstName, LastName FROM Employee WHERE ReportsTo IS NULL;", False, "null"),

    ("How many tracks have no composer listed?",
     "SELECT COUNT(*) FROM Track WHERE Composer IS NULL;", False, "null"),

    # --- Nested subqueries ---
    ("List tracks that are longer than the average track length.",
     "SELECT Name FROM Track WHERE Milliseconds > (SELECT AVG(Milliseconds) FROM Track);", False, "subquery"),

    ("Which customers have never placed an invoice?",
     "SELECT FirstName, LastName FROM Customer WHERE CustomerId NOT IN (SELECT CustomerId FROM Invoice);", False, "subquery"),

    ("Find the artist with the most albums.",
     "SELECT ar.Name FROM Artist ar JOIN Album al ON ar.ArtistId = al.ArtistId GROUP BY ar.ArtistId ORDER BY COUNT(al.AlbumId) DESC LIMIT 1;", True, "subquery"),

    # --- Top-N / ordering ---
    ("Who are the top 5 customers by total amount spent?",
     "SELECT c.FirstName || ' ' || c.LastName AS name, SUM(i.Total) AS total FROM Customer c JOIN Invoice i ON c.CustomerId = i.CustomerId GROUP BY c.CustomerId ORDER BY total DESC LIMIT 5;", True, "topn"),
]


def normalize(rows):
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
    Subset match, plus tolerance for concatenated-vs-separate name columns:
    if gold has "John Smith" as one value and gen has "John" and "Smith"
    as two separate values (or vice versa), treat that as equivalent --
    it's the same data, just formatted differently.
    """
    gold_set, gen_set = set(gold_row), set(gen_row)
    if gold_set.issubset(gen_set) or gen_set.issubset(gold_set):
        return True

    # Try concatenation equivalence: does joining adjacent string values
    # in one row reproduce a value in the other row?
    def concatenated_variants(row):
        strs = [v for v in row if isinstance(v, str)]
        variants = set()
        for i in range(len(strs) - 1):
            variants.add(f"{strs[i]} {strs[i+1]}")
        return variants

    gold_concat = concatenated_variants(gold_row)
    gen_concat = concatenated_variants(gen_row)

    gold_augmented = gold_set | gold_concat
    gen_augmented = gen_set | gen_concat

    return gold_augmented.issubset(gen_augmented) or gen_augmented.issubset(gold_augmented)

def rows_match(gold_rows, gen_rows, ordered):
    if len(gold_rows) != len(gen_rows):
        return False
    if ordered:
        return all(row_values_compatible(g, r) for g, r in zip(gold_rows, gen_rows))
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
        print("ERROR: APP_API_KEY not found in .env")
        return

    results = []
    print(f"{'#':<3} {'Category':<12} {'Question':<50} {'Valid':<6} {'Match':<6} {'Latency(ms)':<10}")
    print("-" * 100)

    for i, (question, gold_sql, ordered, category) in enumerate(TEST_CASES, 1):
        conn = sqlite3.connect(DB_PATH)

        try:
            resp = requests.post(
                API_URL,
                headers={"X-API-Key": APP_API_KEY},
                json={
                    "question": question,
                    "db_path": DB_PATH,
                    "db_id": "chinook",
                    "db_type": "sqlite",
                    "use_rag": True
                },
                timeout=30
            )
            data = resp.json()
        except Exception as e:
            print(f"{i:<3} REQUEST FAILED: {e}")
            results.append({"question": question, "category": category, "match": False, "valid": False, "latency": 0, "gen_sql": "", "gold_sql": gold_sql, "gen_err": str(e)})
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
            "question": question, "category": category, "gold_sql": gold_sql, "gen_sql": gen_sql,
            "match": match, "valid": is_valid, "latency": latency, "gen_err": gen_err
        })

        q_display = (question[:47] + "...") if len(question) > 50 else question
        print(f"{i:<3} {category:<12} {q_display:<50} {str(is_valid):<6} {str(match):<6} {latency:<10}")

    total = len(results)
    matched = sum(r["match"] for r in results)
    valid = sum(r["valid"] for r in results)
    avg_latency = sum(r["latency"] for r in results) / total

    print("\n" + "=" * 60)
    print(f"Execution Accuracy : {matched}/{total} ({100*matched/total:.1f}%)")
    print(f"SQL Validity Rate  : {valid}/{total} ({100*valid/total:.1f}%)")
    print(f"Avg Latency        : {avg_latency:.0f} ms")
    print("=" * 60)

    print("\n--- Accuracy by category ---")
    categories = sorted(set(r["category"] for r in results))
    for cat in categories:
        cat_results = [r for r in results if r["category"] == cat]
        cat_matched = sum(r["match"] for r in cat_results)
        print(f"  {cat:<12}: {cat_matched}/{len(cat_results)}")

    failures = [r for r in results if not r["match"]]
    if failures:
        print("\n--- Failed cases ---")
        for r in failures:
            print(f"\nQ [{r['category']}]: {r['question']}")
            print(f"  Gold:      {r['gold_sql']}")
            print(f"  Generated: {r['gen_sql']}")
            if r.get("gen_err"):
                print(f"  Error:     {r['gen_err']}")


if __name__ == "__main__":
    main()