import sqlite3

conn = sqlite3.connect("sample.db")
conn.execute("INSERT INTO employees VALUES (5, 'New Person', 3, 60000, '2024-01-01')")
conn.commit()
conn.close()
print("row added")