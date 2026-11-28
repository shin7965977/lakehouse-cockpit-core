# AI Analytics Governance Workbench (`lakehouse-cockpit-core`)

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg?logo=python)](pyproject.toml)
[![dbt Core](https://img.shields.io/badge/Data%20Foundation-dbt%20Core%20%2B%20Neon%20PostgreSQL-FF694B)](examples/jaffle_dbt)
[![SQLGlot AST](https://img.shields.io/badge/Guardrails-SQLGlot%20AST-2563EB)](services/sql_validator.py)
[![Langfuse v5](https://img.shields.io/badge/LLM%20Observability-Langfuse%20v5%20OTel-0F172A)](services/langfuse_tracer.py)
[![Elementary](https://img.shields.io/badge/Data%20Observability-Elementary-10B981)](https://shin7965977.github.io/lakehouse-cockpit-core/elementary_report.html)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **An AI Analytics Governance Control Plane that bridges ad-hoc LLM exploration and production Analytics Engineering.**  
> Instead of building yet another Text-to-SQL chatbot, this workbench enforces deterministic SQL guardrails, promotes validated explorations into enforced dbt Data Contracts and BI-agnostic semantic models via atomic Draft PRs, and pairs Data Observability (Elementary + dbt Docs) with LLM Observability (Langfuse v5).

**Live Interactive Demo & Observability Artifacts:**
- [Live AI Analytics Governance Workbench (Streamlit Cloud)](https://hsedemo.streamlit.app/)
- [Official Elementary Data Observability Report UI (GitHub Pages)](https://shin7965977.github.io/lakehouse-cockpit-core/elementary_report.html)
- [Official dbt Docs & Lineage DAG (GitHub Pages)](https://shin7965977.github.io/lakehouse-cockpit-core/dbt_docs_static.html)

---

## Table of contents

- [1. The business problem](#1-the-business-problem)
- [2. Strategic scope: what we build vs. what we do not reinvent](#2-strategic-scope-what-we-build-vs-what-we-do-not-reinvent)
- [3. System architecture](#3-system-architecture)
- [4. End-to-end walkthrough (Tab 1 to Tab 6)](#4-end-to-end-walkthrough-tab-1-to-tab-6)
- [5. Quick start and automated verification](#5-quick-start-and-automated-verification)
- [6. Future work and enterprise roadmap](#6-future-work-and-enterprise-roadmap)

---

## 1. The business problem

Most enterprise "Chat with your Data" / Text-to-SQL pilots fail when moving from prototype to production—not because LLMs cannot write SQL, but because **three governance gaps destroy executive trust**:

1. **Unreliable data foundations ("Garbage In, Confident Answers Out")**:
   - Naive overwrites (SCD Type 1) retroactively rewrite historical revenue when a customer upgrades tier.
   - Upstream dirty rows (duplicate primary keys, negative amounts, null foreign keys) silently corrupt Gold tables or get masked by unauthorized `ROW_NUMBER() = 1` hacks.
   - Schema contracts alone pass 100% even when an engineer accidentally removes `WHERE status = 'Completed'`, silently inflating revenue by +25% (Semantic Drift).
2. **Silent mathematical and security failures in LLM-generated SQL**:
   - Prompting alone cannot guarantee safety. LLMs routinely generate 1:N join fanouts (`fct_orders JOIN fct_order_items` inflating `SUM(order_total)`), average-of-averages distortions (`AVG(average_order_value)` overstating basket size by 10%–24%), missing primary keys (merging same-name customers), or dialect errors (`ROUND(double precision, 2)` in PostgreSQL).
3. **One-off SQL sprawl instead of governed data assets**:
   - Standard Text-to-SQL tools stop once a table is printed in chat. Validated business definitions stay trapped in chat history, creating metric fragmentation instead of graduating into version-controlled dbt models, enforced contracts, and BI semantic layers.

---

## 2. Strategic scope: what we build vs. what we do not reinvent

A core architectural principle of this project is **vendor-agnostic composability**: adopt best-in-class open-source and commercial tools for solved problems, and focus engineering effort strictly on the **missing governance control plane** between them.

### What we focus on (the missing governance gap)

| Control Plane Capability | Why It Matters | Implementation |
|---|---|---|
| **Deterministic SQLGlot AST Guardrails** | Enforces read-only `SELECT`, catalog allowlist, 1:N join fanout blocking (`JOIN_FANOUT_RISK`), and average-of-averages detection (`AVERAGE_OF_AVERAGES_RISK`) deterministically before any query touches the warehouse. | [`services/sql_validator.py`](services/sql_validator.py) |
| **Mandatory Validate-Confirm-Execute Gate** | Single-click mandatory AST validation + canonical SHA-256 `spec_hash` sign-off + PostgreSQL `SET TRANSACTION READ ONLY` execution, paired with Bounded Auto-Repair (max 2 attempts + SQL Diff). | [`services/sql_repair.py`](services/sql_repair.py), [`services/query_spec.py`](services/query_spec.py) |
| **7-State Semantic Gap Classification** | Classifies every question against the dbt catalog (`REUSE_EXISTING`, `NEW_SEMANTIC_METRIC`, `NEW_DBT_MODEL`, `TRANSFORMATION_GAP`, `SOURCE_GAP`, `SEMANTIC_AMBIGUITY`, `ACCESS_BLOCKED`)—forcing honest abstention instead of hallucinated tables. | [`services/semantic_gap_detector.py`](services/semantic_gap_detector.py) |
| **Automated Asset Promotion (Explore → PR)** | Converts validated exploration SQL (including complex window functions and ratios) via SQLGlot AST into pretty-printed dbt Gold SQL (`{{ ref(...) }}`), enforced `schema.yml` (`contract.enforced: true`, PostgreSQL `Decimal` → `numeric` inference), BI-agnostic semantic output, and an atomic Draft PR (or allowlisted `dlt` ingestion scaffold on `SOURCE_GAP`). | [`services/dbt_asset_builder.py`](services/dbt_asset_builder.py), [`services/release_orchestrator.py`](services/release_orchestrator.py), [`services/source_ingestion.py`](services/source_ingestion.py) |
| **SRE-Grade LLM Resilience & Programmatic Eval** | Automatic `503 / 429` failover chain (`gemini-3.8-flash` → `3.7` → `3.6` → `3.5` → `3.5-flash-lite`) with PII-redacted Langfuse v5 OTel tracing and automatic zero-token scores (`sql_first_pass_ok`, `ast_gate_status`, `auto_repair_attempts`). | [`services/duckdb_executor.py`](services/duckdb_executor.py), [`services/langfuse_tracer.py`](services/langfuse_tracer.py) |

### What we deliberately do NOT build (adopt best-in-class tools)

| Solved Problem | Best-in-Class Tools | How This Workbench Integrates |
|---|---|---|
| **ETL transformations, SCD2 & audit quarantine** | **dbt Core** (`dbt snapshot`, `dbt test --store-failures`, Data Contracts), SQLMesh | Runs real `dbtRunner` against Neon PostgreSQL (`examples/jaffle_dbt`); zero custom ETL engine. |
| **Data observability UI** | **Elementary**, Monte Carlo, Soda | Generates and embeds the official Elementary React UI via GitHub Pages. |
| **LLM tracing & cost dashboard** | **Langfuse**, Arize Phoenix, LangSmith | Instruments directly with Langfuse v5 OTel SDK (`start_as_current_observation`, `score_current_trace`). |
| **General-purpose Text-to-SQL engine** | **Snowflake Cortex Analyst**, **Databricks Genie**, **Wren AI** | Keeps SQL drafting behind a pluggable service boundary (`services/consultant_service.py`) so enterprise engines can swap in without changing downstream guardrails or PR workflows. |
| **BI visualization & self-serve dashboards** | **Lightdash**, Power BI, Looker, Metabase | Emits decoupled semantic definitions (Lightdash YAML example today; `.tmdl` / `.lkml` adaptable). |
| **Data ingestion connectors** | **dlt**, Airbyte, Fivetran | Generates allowlisted declarative `dlt` scaffolds instead of maintaining custom scrapers. |
| **Enterprise multi-BI asset catalog** | **dbt `manifest.json`**, **OpenMetadata**, **DataHub** | Relies on native dbt `manifest.json` after PR merge; avoids reinventing a custom BI Asset Manifest UI. |

---

## 3. System architecture

```mermaid
flowchart TD
    subgraph Foundation["1. Data Foundation Plane (Neon PostgreSQL + Real dbt Core)"]
        RAW["Raw ERP / E-Commerce Tables"] --> SILVER["Silver Views (stg_orders, stg_customers)"]
        SILVER --> SNAP["dbt snapshot (SCD Type 2)"]
        SILVER --> CAND["WAP Candidate Table + dbt test --store-failures"]
        CAND -->|"All Tests Pass"| GOLD["Gold Marts (fct_orders_dbt, mart_customer_value, mart_scd_comparison)"]
        CAND -->|"Tests Fail"| AUDIT["Native Quarantine (dbt_test__audit.* + LKG Preserved)"]
    end

    subgraph ControlPlane["2. AI Exploration & Deterministic Guardrail Plane"]
        USER["Business Stakeholder Question"] --> CONSULT["2-Step Evidence Consultant<br/>(Gemini 3.8 -> 3.5-lite Failover)"]
        GOLD -->|"Read-Only Evidence"| CONSULT
        CONSULT --> DRAFT["Candidate Governed Query (v1 -> v2)<br/>Single Grain + Weighted Ratios + Assumptions"]
        DRAFT --> GATE["Mandatory SQLGlot AST Security Gate<br/>(Read-Only, Allowlist, 1:N Fanout, Avg-of-Avg)"]
        GATE -->|"Blocked / Error"| REPAIR["Bounded Auto-Repair (Max 2 Attempts + SQL Diff)"]
        REPAIR --> GATE
        GATE -->|"Verified + spec_hash Signed"| SANDBOX["Neon READ ONLY Sandbox Preview"]
    end

    subgraph Promotion["3. Asset Promotion & CI/CD Plane"]
        SANDBOX --> GAP["7-State Semantic Gap Classifier"]
        GAP -->|"NEW_SEMANTIC_METRIC / NEW_DBT_MODEL"| BUILD["dbt Asset Builder (SQLGlot AST)"]
        BUILD --> ART["3 Standard Artifacts:<br/>1. dbt Model (.sql with ref)<br/>2. Enforced schema.yml<br/>3. BI Semantic YAML (Lightdash Example)"]
        ART --> PR["Atomic Draft PR Bundle (AE + Owner Review)"]
        GAP -->|"SOURCE_GAP"| DLT["Allowlisted dlt Ingestion Contract"]
    end

    subgraph Observability["4. Dual Observability Plane"]
        GOLD -.->|"dbt + edr"| ELEM["Elementary UI & Official dbt Docs (GitHub Pages)"]
        CONSULT -.->|"OTel + PII Redaction"| LF["Langfuse v5 Cloud (Traces, Tokens, Auto-Scores)"]
        GATE -.-> LF
        SANDBOX -.-> LF
    end
```

### Repository layout

| Path | Purpose |
|---|---|
| [`examples/workbench_demo.py`](examples/workbench_demo.py) | Standalone 6-tab Streamlit Governance Workbench (deployed on Streamlit Cloud). |
| [`examples/jaffle_dbt/`](examples/jaffle_dbt) | Authentic dbt Core project (`dbt_project.yml`, `packages.yml`, Silver/Staging/Gold models, SCD2 snapshot, `dbt_utils` + `elementary` tests). |
| [`services/neon_demo_engine.py`](services/neon_demo_engine.py) | Live Neon PostgreSQL + `dbtRunner` lifecycle engine (Day 0 / 5 / 10 / 15 / 20) and Jaffle metadata catalog. |
| [`services/consultant_service.py`](services/consultant_service.py) | Two-step evidence consultation, candidate SQL drafting, structured abstention, and AE modeling standards. |
| [`services/sql_validator.py`](services/sql_validator.py) | SQLGlot AST validator (read-only, allowlist, tenant isolation, 1:N join fanout, average-of-averages, AST → `QuerySpec` reconciler). |
| [`services/dbt_asset_builder.py`](services/dbt_asset_builder.py) | AST-driven synthesizer for pretty-printed dbt Gold SQL (`{{ ref(...) }}`), enforced `schema.yml`, and Lightdash Semantic YAML. |
| [`services/langfuse_tracer.py`](services/langfuse_tracer.py) | Langfuse v5 OTel wrapper with recursive PII/secret redaction, nested spans, and programmatic trace scoring. |
| [`scripts/e2e_workbench_walkthrough.py`](scripts/e2e_workbench_walkthrough.py) | Automated Tab 1 → Tab 6 end-to-end walkthrough and audit report generator. |
| [`tests/test_workbench_demo_contracts.py`](tests/test_workbench_demo_contracts.py) | Zero-token AST attribute/signature contract suite and TDD regression tests. |

---

## 4. End-to-end walkthrough (Tab 1 to Tab 6)

Below is how a complete governance lifecycle runs in the workbench (using the Jaffle Shop single-company e-commerce scenario on Neon PostgreSQL):

### Tab 1 — Governance Timeline (Prove the Data Foundation First)
- Instant switching across pre-built real-dbt snapshots (**Day 0 → Day 5 → Day 10 → Day 15 → Day 20**), plus a **`▶ Live Re-run Day X on Neon`** button to execute `dbt build` / `dbt snapshot` / `dbt test --store-failures` live on demand.
- **Day 10 (SCD Type 2)**: 15 Standard customers upgrade to VIP. `dbt snapshot` preserves historical point-in-time attribution, exposing how naive SCD Type 1 would distort H1 2025 revenue by `$7,474.50`.
- **Day 15 (WAP Quarantine & LKG)**: 5 dirty rows (duplicate PKs, negative totals, null `customer_id`) fail `dbt test --store-failures`, auto-populate `dbt_dev_dbt_test__audit.*`, and preserve production Gold at its **Last-Known-Good** state (560 rows).
- **Day 20 (CI Semantic Drift)**: Removing `WHERE status = 'Completed'` passes Schema Contract 10/10, but the CI Data Diff (+25% revenue drift) and GL reconciliation gate block the PR merge.

### Tab 2 — Explore & Security Gate (Governed AI Consultation)
1. **Ask a business question** (or click the unified preset):
   > *"Across our customer tiers, which segment drives the most revenue, and does it come from bigger baskets or more frequent orders?"*
2. **2-Step Evidence Consultation**: The consultant proposes 1 read-only evidence query against `mart_customer_value`, executes it on Neon, and synthesizes data-backed findings & hypotheses.
3. **Draft Candidate Governed Query (v1 → v2)**: Converges the conversation into a single-grain, pretty-printed SQL query—automatically upgrading rough `AVG(average_order_value)` into weighted `SUM(total_revenue) / NULLIF(SUM(order_count), 0)` with PostgreSQL `ROUND(CAST(... AS DECIMAL), 2)` casting and explicit business assumptions.
4. **Mandatory Security Gate**: Clicking **`🛡️ Validate, Confirm & Execute (Read-Only)`** runs SQLGlot AST validation (blocking writes, unlisted tables, 1:N fanout, or average-of-averages), signs the canonical `spec_hash`, executes inside Neon's `SET TRANSACTION READ ONLY` sandbox, and logs `sql_first_pass_ok` to Langfuse. If execution fails, **`🔧 Auto-Repair (Bounded)`** attempts up to 2 repairs with a line-by-line SQL Diff.
5. **Catalog & Lineage**: Browse all governed Gold models via dropdown or open the full DAG directly in Official dbt Docs.

### Tab 3 — Build (dbt + Enforced Data Contract)
- One-click **`🚀 Promote to Build →`** carries the verified `QuerySpec`, `spec_hash`, and Neon preview into Tab 3.
- Synthesizes two production-ready dbt files and runs isolated `not_null` + grain uniqueness checks:
  - **`dbt Model (.sql)`**: Pretty-printed multi-line SQL with outer `ORDER BY` / `LIMIT` stripped and `FROM {{ ref('mart_customer_value') }}` wired for dbt lineage.
  - **`Enforced Data Contract (schema.yml)`**: `contract: {enforced: true}` with all output columns, accurate PostgreSQL types (including `Decimal` → `numeric`), and primary key tests.

### Tab 4 — BI Semantic Layer Adapter (BI-Agnostic · Lightdash Example)
- Demonstrates live connection status to Lightdash Cloud (`DEPLOYED` / `STAGING_LOCAL_ONLY`) and previews the decoupled **`Generated Lightdash Semantic YAML`** (with pre-aggregated counts properly configured as `type: sum` and ratios as `type: average`).
- The same builder pattern adapts to **Power BI (`.tmdl`)** or **Looker (`.lkml`)**, while asset registration is handled natively by dbt's `manifest.json` upon PR merge.

### Tab 5 — Review & Release
- **Atomic Draft PR Bundle**: Packages `.sql`, `_schema.yml`, and `_lightdash.yml` with isolated validation evidence and rollback steps into a single Draft PR (never auto-merges).
- **Semantic Gap Backlog**: Tracks `NEW_SEMANTIC_METRIC` / `SOURCE_GAP` items from exploration.
- **Missing Source `dlt` Proposal**: For `SOURCE_GAP` domains, validates connectors against an allowlist (`approved_local_csv` → declarative `dlt` scaffold; `unapproved_scraper` → Fail-Loud `BLOCKED`).

### Tab 6 — Observability & Live dbt Tables
- Embedded **Official Elementary UI**, **Official dbt Docs & Lineage DAG**, and a live read-only **Neon dbt Table Explorer** (`dbt_dev_dbt_gold`, `dbt_snapshots`, `dbt_dev_dbt_test__audit`).

---

## 5. Quick start and automated verification

### Prerequisites

- Python 3.10+
- A PostgreSQL database URL (Neon recommended) and a Google Gemini API key
- Optional: Lightdash Cloud credentials and Langfuse Cloud keys

### Configure environment variables

Create a local `.env` file (never commit `.env` to Git):

```env
DATABASE_URL="postgresql://<user>:<password>@<neon-host>/neondb?sslmode=require"
GEMINI_API_KEY="<your-gemini-api-key>"

# Optional: Lightdash Cloud (Tab 4 & 5)
LIGHTDASH_URL="https://app.lightdash.cloud"
LIGHTDASH_API_KEY="<your-lightdash-pat>"
LIGHTDASH_PROJECT_UUID="<your-project-uuid>"

# Optional: Langfuse v5 Cloud Observability
LANGFUSE_PUBLIC_KEY="pk-lf-<your-public-key>"
LANGFUSE_SECRET_KEY="sk-lf-<your-secret-key>"
LANGFUSE_BASE_URL="https://cloud.langfuse.com"
```

### Install and run the workbench

```bash
pip install -r requirements.txt
streamlit run examples/workbench_demo.py
```

### Run automated tests (zero LLM tokens)

```bash
# Layer 1: Deterministic AST guardrails, dbt builder, Langfuse redaction, and UI contract suite
pytest -v tests/test_workbench_demo_contracts.py tests/test_dbt_and_lightdash_builders.py tests/test_langfuse_tracer.py tests/test_showcase.py
```

### Run full live E2E walkthrough (Tab 1 → Tab 6)

```bash
# Exercises live Neon, Gemini, Lightdash, and GitHub Pages and writes .scratch/e2e_audit_report.md
python scripts/e2e_workbench_walkthrough.py
```

---

## 6. Future work and enterprise roadmap

To evolve this workbench from a single-company reference control plane into a multi-team enterprise deployment, the next priorities are:

### 1. Security, RBAC, and multi-tenant governance
- **Server-enforced Row-Level Security (RLS) & SSO claims**: Bind authenticated identity (OIDC/SAML) to mandatory `tenant_id` / region predicates inside `sql_validator.py` so users and AI agents can only query authorized rows.
- **Column-level PII policies**: Enforce dynamic masking or automatic projection stripping on PII columns (`email`, `phone`, `address`) before query results ever reach the LLM context or UI.
- **Role-based approval separation**: Enforce two-stage sign-off where **Analytics Engineers** approve SQL/contract integrity and **Business Domain Owners** certify KPI definitions (`PROPOSED` → `CERTIFIED`).

### 2. Automated review, CI/CD, and documentation freshness
- **GitHub Actions CI/CD for dbt Docs & Elementary**: Automatically rebuild `dbt docs generate --static` and `edr report` and deploy to `gh-pages` whenever a PR touching `examples/jaffle_dbt/**` is merged.
- **Automated Staging-vs-Prod Data Diff in CI**: Run real dbt slim CI (`state:modified+`) with automated KPI variance thresholds on every Draft PR before allowing merge.

### 3. AI output governance and 3-tier evaluation pyramid
- **Layer 1 (Deterministic `pytest`, 0 tokens)**: Expand SQLGlot AST rules (e.g., strict `bigint` vs `integer` contract checks for PostgreSQL `COUNT(*)`, `completed_order_count` separation in marts).
- **Layer 2 (Passive online scoring in Langfuse)**: Add explicit user feedback (👍 / 👎) tied to `trace_id` alongside automated `sql_first_pass_ok` and `failover_used` metrics.
- **Layer 3 (Curated Golden Evaluation Dataset)**: Maintain a 5–15 question Langfuse Dataset testing single-grain convergence, primary key preservation, `SOURCE_GAP` abstention, date/status accuracy, and 1:N fanout avoidance whenever changing models or prompts.
- **Narrative-to-Data Fact Checking**: Add a lightweight post-generation verifier that cross-checks numerical claims in the AI's executive summary against the actual SQL result set (preventing subtle interpretation slips such as conflating low gross profit dollars with low gross margin percentage).

### 4. Multi-BI enterprise catalog & pluggable agent integration
- **OpenMetadata / DataHub synchronization**: At enterprise multi-BI scale (Power BI + Lightdash + Looker), sync dbt `manifest.json` and BI semantic assets into **OpenMetadata** or **DataHub** for cross-tool lineage and lifecycle governance (`CERTIFIED` / `DEPRECATED`).
- **MCP Server / Enterprise AI Action**: Expose the SQLGlot AST Security Gate and dbt Asset Builder as a **Model Context Protocol (MCP) server** or custom action so enterprise AI platforms (e.g., Langdock, Slack/Teams agents) can reuse the exact same governance control plane.
