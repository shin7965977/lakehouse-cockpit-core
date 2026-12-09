"""Unit tests for dynamic Hybrid Search (BM25 + Vector RRF) and Faithfulness 20-row window."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.erp_copilot import LLMReply, _judge_faithfulness, _judge_faithfulness_and_logic
from services.erp_entity_lookup import (
    CachedERPEntityLookup,
    EntityRecord,
    HybridEntityIndex,
)


class _DeterministicEmbedder:
    """Stub embedder mapping cross-lingual financial concepts into shared unit vectors."""

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            low = t.lower()
            if "operating revenue" in low or "營業收入" in low or "收入" in low:
                out.append([1.0, 0.0, 0.0])
            elif "cogs" in low or "營業成本" in low or "成本" in low:
                out.append([0.0, 1.0, 0.0])
            elif "總經理室" in low or "department" in low:
                out.append([0.0, 0.0, 1.0])
            else:
                out.append([0.1, 0.1, 0.1])
        return out


def test_hybrid_search_matches_cross_lingual_vector_and_exact_bm25() -> None:
    records = [
        EntityRecord("erp_gold.mart_executive_monthly_pl", "pl_section", "Operating Revenue"),
        EntityRecord("erp_gold.mart_executive_monthly_pl", "pl_section", "COGS"),
        EntityRecord("erp_gold.mart_executive_monthly_pl", "pl_section", "Operating Expense"),
        EntityRecord("erp_gold.mart_executive_monthly_pl", "department_name", "總經理室"),
        EntityRecord("erp_gold.mart_executive_monthly_pl", "department_name", "業務一部"),
        EntityRecord("erp_gold.mart_sales_customer_performance", "department_name", "課程行銷部門"),
    ]
    idx = HybridEntityIndex(records, embedder=_DeterministicEmbedder())
    assert idx.vector_enabled is True

    # 1. Cross-lingual query: Chinese "營業收入" -> English "Operating Revenue" via Vector RRF
    hits_rev = idx.search("第三季營業收入為什麼衰退？", top_k=5)
    assert hits_rev
    assert hits_rev[0].column == "pl_section"
    assert hits_rev[0].value == "Operating Revenue"

    # 2. Exact & abbreviated CJK mention: "總經理室" and "課程行銷部" -> "課程行銷部門"
    hits_dept = idx.search("總經理室今年費用多少？", top_k=5)
    assert any(h.column == "department_name" and h.value == "總經理室" for h in hits_dept)
    hits_abbr = idx.search("幫課程行銷部訂一個 NSM", top_k=5)
    assert any(h.column == "department_name" and h.value == "課程行銷部門" for h in hits_abbr)

    # 3. Low-cardinality summary exposes all pl_section values
    low_card = idx.low_cardinality_summary(max_distinct=12)
    assert set(low_card["erp_gold.mart_executive_monthly_pl.pl_section"]) == {
        "Operating Revenue",
        "COGS",
        "Operating Expense",
    }


def test_cached_entity_lookup_reuses_index_within_ttl() -> None:
    calls = {"count": 0}

    def _loader(tid: int) -> list[EntityRecord]:
        calls["count"] += 1
        return [EntityRecord("erp_gold.mart_executive_monthly_pl", "pl_section", "Operating Revenue")]

    cache = CachedERPEntityLookup(
        loader=_loader,
        embedder_factory=lambda: _DeterministicEmbedder(),
        ttl_seconds=900,
    )
    h1 = cache.build_prompt_hints("營業收入", tenant_id=1)
    h2 = cache.build_prompt_hints("營業收入", tenant_id=1)
    assert calls["count"] == 1
    assert h1["mode"] == "hybrid_bm25_vector"
    assert h2["matched_entities"][0]["exact_value"] == "Operating Revenue"


def test_faithfulness_judge_receives_up_to_20_rows_not_truncated_at_8() -> None:
    captured_payload: dict = {}

    class _CapturingLLM:
        def generate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = False) -> LLMReply:
            captured_payload.update(json.loads(user_prompt))
            return LLMReply(text=json.dumps({"faithful": True, "reason": "All 12 rows visible."}))

    rows = [{"account": f"acc_{i}", "qoq_diff": -i * 1000.0} for i in range(1, 13)]
    res = _judge_faithfulness(
        _CapturingLLM(),
        question="哪些收入衰退？",
        rows=rows,
        primary_value=-12000.0,
        unit="TWD",
        metrics=[],
        answer="acc_12 衰退 -12000.0",
    )
    assert res["passed"] is True
    assert len(captured_payload["sql_rows"]) == 12
    assert captured_payload["sql_rows"][-1]["account"] == "acc_12"


def test_unified_judge_catches_business_logic_contamination_in_single_call() -> None:
    calls = {"count": 0}

    class _LogicFlaggingLLM:
        def generate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = False) -> LLMReply:
            calls["count"] += 1
            return LLMReply(
                text=json.dumps(
                    {
                        "faithful": True,
                        "reason": "Numbers match SQL rows.",
                        "logic_ok": False,
                        "logic_reason": "Rows contain income tax (4110) inside operating revenue query.",
                    }
                )
            )

    faith, logic = _judge_faithfulness_and_logic(
        _LogicFlaggingLLM(),
        question="營業收入有哪些項目？",
        sql="SELECT account_name, signed_pl_amount FROM mart_executive_monthly_pl WHERE account_number LIKE '4%'",
        rows=[{"account_name": "所得稅費用(4110)", "signed_pl_amount": 5792.0}],
        primary_value=5792.0,
        unit="TWD",
        metrics=[],
        answer="包含所得稅費用 5792.0 TWD。",
    )
    assert calls["count"] == 1
    assert faith["passed"] is True
    assert logic["passed"] is False
    assert "4110" in logic["reason"]


def test_max_question_length_allows_long_prompts_and_free_key_failover_order() -> None:
    from api.erp_copilot import GeminiCopilotLLM, MAX_QUESTION_LENGTH

    assert MAX_QUESTION_LENGTH >= 5000

    # Verify Free-Key-First -> Paid-Key failover without calling live network
    llm = GeminiCopilotLLM.__new__(GeminiCopilotLLM)
    llm._model = "gemini-4-hydrogen"
    llm._types = type("T", (), {"GenerateContentConfig": lambda **kw: kw})

    tried: list[str] = []

    class _FailFreeClient:
        class models:
            @staticmethod
            def generate_content(**kwargs):
                tried.append("free")
                raise RuntimeError("429 RESOURCE_EXHAUSTED")

    class _OkPaidClient:
        class models:
            @staticmethod
            def generate_content(**kwargs):
                tried.append("paid")
                return type("R", (), {"text": "ok-from-paid", "usage_metadata": None})()

    llm._clients = [("free", _FailFreeClient()), ("paid", _OkPaidClient())]
    reply = llm.generate("sys", "user")
    assert tried == ["free", "paid"]
    assert reply.text == "ok-from-paid"
