"""
Generates SQL using Groq (Llama), given a question + relevant schema.
"""

import os
import re
import time
from groq import Groq
from dotenv import load_dotenv

load_dotenv()


class SQLGenerator:
    def __init__(self, model_name: str = "llama-3.3-70b-versatile"):
        self.client = Groq(api_key=os.getenv("GROQ_API_KEY"))
        self.model_name = model_name

    def _build_prompt(self, question: str, schema: str) -> str:
        return f"""You are an expert SQL generator. Given a database schema and a question, output ONLY the SQL query — no explanation, no markdown formatting, no code fences.

### Rules
- If the question refers to a real-world entity (a customer, employee, department, product, etc.) that has a `name` column in the schema, JOIN to that table and return the name — do not return a raw foreign-key id like customer_id or department_id unless the question explicitly asks for the id.
- Select only the columns needed to answer the question — avoid SELECT * unless the question asks to "list" or "show" full rows/records.

### Database Schema
{schema}

### Examples
Question: How many records are in the users table?
SQL: SELECT COUNT(*) FROM users;

Question: List the top 5 customers by total order amount.
SQL: SELECT c.name, SUM(o.amount) AS total FROM customers c JOIN orders o ON c.id = o.customer_id GROUP BY c.name ORDER BY total DESC LIMIT 5;

### Question
{question}

### SQL
"""

    def generate(self, question: str, schema: str, max_retries: int = 2) -> str:
        prompt = self._build_prompt(question, schema)

        for attempt in range(max_retries + 1):
            try:
                response = self.client.chat.completions.create(
                    model=self.model_name,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.1,
                    max_tokens=300,
                )
                raw_text = response.choices[0].message.content
                return self._clean_output(raw_text)
            except Exception as e:
                if attempt < max_retries:
                    wait = 5 * (attempt + 1)
                    print(f"Generation failed ({e}); retrying in {wait}s...")
                    time.sleep(wait)
                else:
                    raise

    def _clean_output(self, raw: str) -> str:
        raw = re.sub(r"```sql|```", "", raw, flags=re.IGNORECASE).strip()
        if ";" in raw:
            raw = raw[: raw.index(";") + 1]
        return raw.strip()