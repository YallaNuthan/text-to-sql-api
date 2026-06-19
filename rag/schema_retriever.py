"""
Schema-aware retrieval: indexes table/column info and returns
only the most relevant tables for a given question.
"""

import re
from sentence_transformers import SentenceTransformer
import chromadb
from chromadb.config import Settings


class SchemaRetriever:
    def __init__(self, collection_name: str = "schema_store"):
        self.embed_model = SentenceTransformer("all-MiniLM-L6-v2")
        self.client = chromadb.Client(Settings(anonymized_telemetry=False))
        try:
            self.client.delete_collection(collection_name)
        except Exception:
            pass
        self.collection = self.client.create_collection(collection_name)
        self._indexed_dbs = set()

    def index_schema_from_ddl(self, db_id: str, ddl: str):
        if db_id in self._indexed_dbs:
            return

        docs, ids, metas = [], [], []
        table_blocks = re.findall(
            r"CREATE TABLE (\w+)\s*\(([\s\S]*?)\);",
            ddl, re.IGNORECASE
        )

        for table_name, cols_block in table_blocks:
            for line in cols_block.split(","):
                line = line.strip()
                if not line or line.upper().startswith(
                    ("PRIMARY", "FOREIGN", "UNIQUE", "INDEX")
                ):
                    continue
                parts = line.split()
                if not parts:
                    continue
                col_name = parts[0]
                col_type = parts[1] if len(parts) > 1 else "TEXT"
                doc = f"Table {table_name}, column {col_name} of type {col_type}"
                uid = f"{db_id}__{table_name}__{col_name}"
                docs.append(doc)
                ids.append(uid)
                metas.append({"db_id": db_id, "table": table_name, "column": col_name})

        if docs:
            embeddings = self.embed_model.encode(docs).tolist()
            self.collection.add(
                documents=docs, embeddings=embeddings, ids=ids, metadatas=metas
            )
            self._indexed_dbs.add(db_id)

    def get_relevant_schema(self, db_id: str, question: str, full_ddl: str, top_k: int = 12) -> str:
        try:
            self.index_schema_from_ddl(db_id, full_ddl)
            q_embedding = self.embed_model.encode([question]).tolist()
            results = self.collection.query(
                query_embeddings=q_embedding,
                n_results=min(top_k, self.collection.count()),
                where={"db_id": db_id}
            )
            relevant_tables = set(m["table"] for m in results["metadatas"][0])
            filtered = self._filter_ddl(full_ddl, relevant_tables)
            return filtered if filtered.strip() else full_ddl
        except Exception as e:
            print(f"RAG retrieval failed: {e} — using full schema")
            return full_ddl

    def _filter_ddl(self, ddl: str, tables: set) -> str:
        blocks = re.findall(r"(CREATE TABLE \w+\s*\([\s\S]*?\);)", ddl, re.IGNORECASE)
        kept = []
        for block in blocks:
            match = re.match(r"CREATE TABLE (\w+)", block, re.IGNORECASE)
            if match and match.group(1) in tables:
                kept.append(block)
        return "\n\n".join(kept)