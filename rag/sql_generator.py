"""
Generates SQL using Groq (Llama), given a question + relevant schema.
Includes a self-correction loop: if the generated SQL fails to execute
against the real schema (e.g. hallucinated column, wrong dialect function),
the error is fed back to the model for one corrective retry.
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

    def _build_prompt(self, question: str, schema: str, dialect: str = "sqlite") -> str:
        return f"""You are an expert SQL generator. Given a database schema and a question, output ONLY the SQL query — no explanation, no markdown formatting, no code fences.

### Critical Rules
- Target SQL dialect: {dialect}. Use only functions valid in this dialect (e.g. SQLite date extraction uses strftime('%Y', col), NOT YEAR(col)).
- ONLY use table and column names that appear EXACTLY (including case) in the schema below. Do not invent, guess, or assume a column exists.
- Before writing each column reference, mentally check: does this exact column exist on this exact table in the schema below?
- JOIN PATH RULE: if the question relates two entities that are not directly connected by a foreign key, you MUST join through every intermediate table needed to connect them. Do not stop at the first join — trace the full foreign-key chain. Example: to get a Track's Artist, you must join Track -> Album -> Artist (via Album.ArtistId), not just Track -> Album.
- - For "name" of a person, either return FirstName and LastName as separate columns OR concatenate them — both are acceptable; just be consistent and don't omit either piece of information.
- If the question refers to a real-world entity (a customer, employee, department, artist, etc.) that has a name-like column in the schema, JOIN to that table and return the real name column — but only the column that actually exists for that table.
- Select only the columns needed to answer the question — avoid SELECT * unless asked to "list" or "show" full rows.

### Database Schema
{schema}

### Question
{question}

### SQL
"""

    def _build_correction_prompt(self, question: str, schema: str, dialect: str, failed_sql: str, error: str) -> str:
        return f"""Your previous SQL query failed to execute. Fix it.

### Database Schema
{schema}

### Original Question
{question}

### Target Dialect
{dialect}

### Your Previous (Failing) SQL
{failed_sql}

### Execution Error
{error}

Look closely at the schema above — the error usually means you referenced a column or table that doesn't exist exactly as named, or used a function not supported in {dialect}. Output ONLY the corrected SQL — no explanation, no markdown.

### Corrected SQL
"""

    def generate(self, question: str, schema: str, dialect: str = "sqlite", max_retries: int = 2) -> str:
        prompt = self._build_prompt(question, schema, dialect)
        return self._call_model(prompt, max_retries)

    def generate_with_correction(self, question: str, schema: str, dialect: str, failed_sql: str, error: str, max_retries: int = 2) -> str:
        prompt = self._build_correction_prompt(question, schema, dialect, failed_sql, error)
        return self._call_model(prompt, max_retries)

    def _call_model(self, prompt: str, max_retries: int) -> str:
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
    