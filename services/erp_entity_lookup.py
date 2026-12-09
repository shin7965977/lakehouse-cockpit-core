"""Dynamic Hybrid Search (BM25 + Gemini Vector RRF) for ERP Dimensions & Entities."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
import re
import time
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class EntityRecord:
    table: str
    column: str
    value: str
    aliases: tuple[str, ...] = ()

    @property
    def search_text(self) -> str:
        extra = f" {' '.join(self.aliases)}" if self.aliases else ""
        return f"{self.table}.{self.column}: {self.value}{extra}"


@dataclass(frozen=True)
class EntityMatch:
    table: str
    column: str
    value: str
    rrf_score: float
    lexical_score: float
    vector_score: float


class Embedder(Protocol):
    def embed_texts(self, texts: list[str]) -> list[list[float]]: ...


class GeminiEmbedder:
    """Thin wrapper around google-genai batch embeddings."""

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self._api_key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
        self._model = (model or os.getenv("ERP_GEMINI_EMBED_MODEL") or "gemini-embedding-001").strip()
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is missing for Hybrid Search vector embeddings.")
        from google import genai

        self._client = genai.Client(api_key=self._api_key)

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        # Batch in chunks of 64 to stay well within API limits
        for start in range(0, len(texts), 64):
            batch = texts[start : start + 64]
            resp = self._client.models.embed_content(model=self._model, contents=batch)
            for emb in resp.embeddings:
                vectors.append([float(x) for x in emb.values])
        return vectors


def _tokenize_hybrid(text: str) -> list[str]:
    """Tokenize mixed English words + CJK character unigrams/bigrams for BM25."""
    low = (text or "").lower().strip()
    if not low:
        return []
    tokens: list[str] = []
    # Alphanumeric words
    tokens.extend(re.findall(r"[a-z0-9_]+", low))
    # CJK characters + 2-grams
    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", low)
    for run in cjk_runs:
        for ch in run:
            tokens.append(ch)
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])
    return tokens


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class HybridEntityIndex:
    """In-memory BM25 + Vector (RRF) hybrid index over dynamic ERP dimension & entity values."""

    def __init__(
        self,
        records: list[EntityRecord],
        *,
        embedder: Embedder | None = None,
    ) -> None:
        self.records = list(records)
        self._embedder = embedder
        self._doc_tokens: list[list[str]] = [_tokenize_hybrid(r.search_text) for r in self.records]
        self._avgdl = (
            sum(len(t) for t in self._doc_tokens) / len(self._doc_tokens)
            if self._doc_tokens
            else 1.0
        )
        self._df: dict[str, int] = {}
        for toks in self._doc_tokens:
            for tok in set(toks):
                self._df[tok] = self._df.get(tok, 0) + 1

        self._vectors: list[list[float]] = []
        self.vector_enabled: bool = False
        if self._embedder is not None and self.records:
            self._vectors = self._embedder.embed_texts([r.search_text for r in self.records])
            self.vector_enabled = len(self._vectors) == len(self.records)

    def _bm25_scores(self, query: str) -> list[float]:
        q_toks = _tokenize_hybrid(query)
        n_docs = len(self.records)
        if not q_toks or n_docs == 0:
            return [0.0] * n_docs
        k1 = 1.5
        b = 0.75
        scores: list[float] = []
        for idx, doc_toks in enumerate(self._doc_tokens):
            dl = len(doc_toks) or 1
            tf_map: dict[str, int] = {}
            for t in doc_toks:
                tf_map[t] = tf_map.get(t, 0) + 1
            score = 0.0
            for qt in q_toks:
                tf = tf_map.get(qt, 0)
                if tf == 0:
                    continue
                df = self._df.get(qt, 0)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                score += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / self._avgdl))
            # Exact & partial-prefix substring boost (handles e.g. "課程行銷部" -> "課程行銷部門")
            val_low = self.records[idx].value.lower()
            q_low = query.lower()
            if val_low and val_low in q_low:
                score += 5.0
            elif len(val_low) >= 4 and val_low[:-1] in q_low:
                score += 4.0
            scores.append(score)
        return scores

    def search(self, query: str, *, top_k: int = 8) -> list[EntityMatch]:
        if not self.records or not (query or "").strip():
            return []

        lex_scores = self._bm25_scores(query)
        vec_scores = [0.0] * len(self.records)
        if self.vector_enabled and self._embedder is not None:
            q_vecs = self._embedder.embed_texts([query])
            if q_vecs:
                q_vec = q_vecs[0]
                vec_scores = [_cosine_similarity(q_vec, dv) for dv in self._vectors]

        # Rank indices descending for both signals
        lex_order = sorted(range(len(self.records)), key=lambda i: lex_scores[i], reverse=True)
        vec_order = sorted(range(len(self.records)), key=lambda i: vec_scores[i], reverse=True)
        lex_rank = {idx: rank + 1 for rank, idx in enumerate(lex_order)}
        vec_rank = {idx: rank + 1 for rank, idx in enumerate(vec_order)}

        rrf_k = 60.0
        scored: list[EntityMatch] = []
        for i, rec in enumerate(self.records):
            has_lex = lex_scores[i] > 0.0
            has_vec = self.vector_enabled and vec_scores[i] > 0.25
            if not has_lex and not has_vec:
                continue
            rrf = (1.0 / (rrf_k + lex_rank[i]) if has_lex else 0.0) + (
                1.0 / (rrf_k + vec_rank[i]) if has_vec else 0.0
            )
            scored.append(
                EntityMatch(
                    table=rec.table,
                    column=rec.column,
                    value=rec.value,
                    rrf_score=round(rrf, 6),
                    lexical_score=round(lex_scores[i], 4),
                    vector_score=round(vec_scores[i], 4),
                )
            )
        scored.sort(key=lambda m: (m.rrf_score, m.vector_score, m.lexical_score), reverse=True)
        return scored[:top_k]

    def low_cardinality_summary(self, *, max_distinct: int = 12) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {}
        for rec in self.records:
            key = f"{rec.table}.{rec.column}"
            grouped.setdefault(key, []).append(rec.value)
        return {
            key: sorted(set(vals))
            for key, vals in grouped.items()
            if 0 < len(set(vals)) <= max_distinct
        }


# Dynamic dimension/entity targets pulled from BigQuery erp_gold
DYNAMIC_ENTITY_TARGETS: tuple[tuple[str, str, int], ...] = (
    ("erp_gold.mart_executive_monthly_pl", "pl_section", 20),
    ("erp_gold.mart_executive_monthly_pl", "account_type", 20),
    ("erp_gold.mart_executive_monthly_pl", "department_name", 100),
    ("erp_gold.mart_executive_monthly_pl", "account_name", 150),
    ("erp_gold.mart_sales_customer_performance", "department_name", 100),
    ("erp_gold.mart_customer_rfm", "rfm_segment", 20),
    ("erp_gold.mart_sales_customer_performance", "customer_city", 100),
    ("erp_gold.mart_procurement_supplier_spend", "supplier_category", 50),
    ("erp_gold.mart_procurement_supplier_spend", "supplier_name", 150),
)


class CachedERPEntityLookup:
    """TTL-cached dynamic BigQuery -> HybridEntityIndex manager."""

    def __init__(
        self,
        *,
        loader: Callable[[int], list[EntityRecord]],
        embedder_factory: Callable[[], Embedder | None],
        ttl_seconds: int = 900,
    ) -> None:
        self._loader = loader
        self._embedder_factory = embedder_factory
        self._ttl_seconds = ttl_seconds
        self._cache: dict[int, tuple[float, HybridEntityIndex]] = {}

    def get_index(self, tenant_id: int) -> HybridEntityIndex:
        now = time.time()
        cached = self._cache.get(tenant_id)
        if cached is not None and (now - cached[0]) < self._ttl_seconds:
            return cached[1]
        records = self._loader(tenant_id)
        embedder = self._embedder_factory()
        index = HybridEntityIndex(records, embedder=embedder)
        self._cache[tenant_id] = (now, index)
        return index

    def build_prompt_hints(self, question: str, *, tenant_id: int, top_k: int = 8) -> dict[str, Any]:
        index = self.get_index(tenant_id)
        matches = index.search(question, top_k=top_k)
        return {
            "mode": "hybrid_bm25_vector" if index.vector_enabled else "bm25_only",
            "low_cardinality_dimensions": index.low_cardinality_summary(max_distinct=30),
            "matched_entities": [
                {
                    "table": m.table,
                    "column": m.column,
                    "exact_value": m.value,
                    "rrf_score": m.rrf_score,
                }
                for m in matches
            ],
        }


def load_erp_entities_from_bigquery(bq_adapter: Any, project_id: str, tenant_id: int) -> list[EntityRecord]:
    """Dynamically fetch distinct dimension & entity values from BigQuery erp_gold."""
    records: list[EntityRecord] = []
    for table_ref, col_name, limit_n in DYNAMIC_ENTITY_TARGETS:
        sql = (
            f"SELECT DISTINCT CAST({col_name} AS STRING) AS val "
            f"FROM `{project_id}.{table_ref}` "
            f"WHERE tenant_id = {int(tenant_id)} AND {col_name} IS NOT NULL AND TRIM(CAST({col_name} AS STRING)) != '' "
            f"LIMIT {int(limit_n)}"
        )
        res = bq_adapter.execute_query(sql)
        for row in res.rows:
            val = str(row.get("val") or "").strip()
            if val:
                records.append(EntityRecord(table=table_ref, column=col_name, value=val))
    return records
