# AI Analytics Workbench & Data Governance Lab POC

### An Analytics Requirements & Governance Copilot

> **Proof of concept (POC) for demonstration and evaluation only.** The public Streamlit app runs in a dedicated demo environment. Production use is out of scope.

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg?logo=python)](pyproject.toml)
[![dbt Core](https://img.shields.io/badge/Data%20Foundation-dbt%20Core%20%2B%20Neon%20PostgreSQL-FF694B)](examples/jaffle_dbt)
[![SQLGlot AST](https://img.shields.io/badge/SQL%20Guardrails-SQLGlot%20AST-2563EB)](services/sql_validator.py)
[![Langfuse](https://img.shields.io/badge/LLM%20Observability-Langfuse-0F172A)](services/langfuse_tracer.py)
[![Elementary](https://img.shields.io/badge/Data%20Observability-Elementary-10B981)](https://shin7965977.github.io/lakehouse-cockpit-core/elementary_report.html)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **Make AI-generated analytics verifiable today, and make analytics assets governable at scale tomorrow.**
>
> Turn ambiguous business questions into validated, reviewable, and reusable analytics changes—not just one-off SQL answers.

AI Analytics Workbench connects **business exploration** with **Analytics Engineering delivery**. It helps teams clarify business intent, identify gaps against existing dbt models and metrics, validate exploratory SQL, and prepare governed analytics asset proposals for human review.

**We do not replace dbt, BI platforms, catalogs, or observability tools. We bridge the business-to-engineering handoff between them.**

**Core workflow:** `Consult → Confirm Intent → Detect Gaps → Validate → Propose Assets → AE Review`

### Explore the project

- **[Interactive Workbench POC (Streamlit Cloud)](https://hsedemo.streamlit.app/)**
- [Elementary data observability report](https://shin7965977.github.io/lakehouse-cockpit-core/elementary_report.html)
- [dbt Docs & lineage DAG](https://shin7965977.github.io/lakehouse-cockpit-core/dbt_docs_static.html)

> **Project scope:** This repository demonstrates an AI Analytics Engineering control plane and a Neon PostgreSQL + dbt reference environment. Features labeled **Implemented** have repository implementations; live external services and production integrations require separate configuration and verification. The release orchestrator currently prepares **auditable Draft PR bundles**; it does **not** create a remote GitHub PR automatically in the reviewed branch.

---

## Table of contents

1. [The business problem](#1-the-business-problem)
2. [What makes the Workbench different](#2-what-makes-the-workbench-different)
3. [End-to-end workflow and example](#3-end-to-end-workflow-and-example)
4. [Architecture and trust boundaries](#4-architecture-and-trust-boundaries)
5. [POC demo and technical evidence](#5-poc-demo-and-technical-evidence)
6. [Integrations, not reinventions](#6-integrations-not-reinventions)
7. [Implementation status and limitations](#7-implementation-status-and-limitations)
8. [Quick start and verification](#8-quick-start-and-verification)
9. [Roadmap](#9-roadmap)

---

## 1. The business problem

### From AI exploration to trusted analytics delivery

Organizations already use mature tools for SQL generation, transformation, BI, semantic modeling, and observability. However, many data teams still spend significant effort translating exploratory business questions into **agreed definitions and maintainable analytics changes**.

Three related handoff problems motivate this project:

**1. Exploration-to-asset handoff.** Exploratory conversations and one-off SQL may uncover a valuable metric, but teams must still decide whether to reuse an existing asset, extend a model, or propose a new data product. That decision and its context can be lost across chat threads, tickets, and code reviews.

**2. Business-to-engineering alignment.** Business users describe outcomes; Analytics Engineers need precise definitions of metric basis, grain, filters, comparison periods, and join relationships. Unresolved ambiguity can produce apparently valid but misleading results.

**3. Validation of analytics changes.** Syntax-valid SQL does not guarantee correct business semantics or safe downstream changes. Proposals should be checked against metadata, data quality evidence, known aggregation risks, and existing review processes before adoption.

**Product opportunity:** Make the *decision and handoff workflow* explicit, auditable, and connected to existing engineering tools.

---

## 2. What makes the Workbench different

The differentiator is **not** any single SQL parser, LLM, or code generator. It is the combined workflow from business intent to an engineering-reviewable proposal.

### 2.1 Business-confirmed analytics requirements

**From ambiguous conversations to explicit, reviewable intent.**

- Conduct business-oriented exploratory conversations, with evidence-backed query proposals when appropriate.
- Clarify metric basis, grain, timeframe, dimensions, filters, and assumptions.
- Capture structured analytical intent with Pydantic and versioned `QuerySpec`.
- Invalidate prior confirmation when a canonical specification changes (`spec_hash`).
- Keep human confirmation separate from automatic SQL drafting or evaluation.

**Deliverable:** A traceable analytical requirement that can guide downstream engineering work—not merely a conversational answer.

**Core implementation:** [`services/consultant_service.py`](services/consultant_service.py), [`services/intent_clarifier.py`](services/intent_clarifier.py), [`services/query_spec.py`](services/query_spec.py).

### 2.2 Semantic gap detection and change decisions

**Decide what to reuse, extend, or build before creating another metric.**

- Compare user intent and candidate SQL against an existing dbt-derived catalog and certified metric metadata.
- Distinguish reuse, new metrics, new models, transformation gaps, missing sources, semantic ambiguity, and access restrictions.
- Surface structured reasons rather than inventing missing tables or definitions.
- Produce candidates for semantic promotion from recurring unresolved questions.

**Deliverable:** An explainable **reuse / clarify / propose-change / block** decision.

**Core implementation:** [`services/semantic_gap_detector.py`](services/semantic_gap_detector.py), [`services/dbt_catalog.py`](services/dbt_catalog.py), [`services/semantic_promotion.py`](services/semantic_promotion.py).

> The current promotion engine proposes candidates from recorded gap events. Full downstream change-impact analysis and automated semantic certification are future work.

### 2.3 Governed exploration-to-asset proposals

**Turn a validated exploration into reviewable Analytics Engineering artifacts.**

- Apply AST-based SQL policy validation and escalate unsupported complexity for AE review.
- Support bounded SQL repair followed by revalidation and renewed confirmation.
- Generate candidate dbt Gold models, enforced `schema.yml` contracts, and Lightdash-compatible semantic YAML.
- Run isolated validation checks, including nullability and grain uniqueness where applicable.
- Generate a deterministic **BA-First Verification Report** (`READY_FOR_DECISION` / `REVIEW_RECOMMENDED` / `BLOCKED_DO_NOT_USE`) with independent baseline reconciliation, excluded non-completed order impact, SCD Type 2 attribution shift, and static HTML/JSON/Markdown exports.
- Assemble an auditable change bundle with review context and rollback guidance.

**Deliverable:** A proposed analytics change supported by artifacts and validation evidence; **not** an unreviewed production deployment.

**Core implementation:** [`services/sql_validator.py`](services/sql_validator.py), [`services/sql_repair.py`](services/sql_repair.py), [`services/verification_report.py`](services/verification_report.py), [`services/dbt_asset_builder.py`](services/dbt_asset_builder.py), [`services/dbt_validator.py`](services/dbt_validator.py), [`services/release_orchestrator.py`](services/release_orchestrator.py).

### Design principles

1. **Confirm business meaning before formal promotion.** Metric definitions and assumptions should be explicit.
2. **Use deterministic checks where possible.** LLM outputs are proposals, not proofs of correctness.
3. **Escalate ambiguity.** Unsupported or risky operations should require review rather than silent fallback.
4. **Humans approve governed changes.** Business and engineering accountability remain visible.
5. **Integrate established tools.** Avoid replacing warehouse, transformation, BI, or observability platforms.

---

## 3. End-to-end workflow and example

```mermaid
flowchart TD
    A[Business question / AI consultation] --> B[Clarify and confirm analytical intent]
    B --> C[Catalog-grounded semantic gap assessment]
    C --> D{Existing certified asset sufficient?}
    D -->|Yes| E[Reuse existing metric or model]
    D -->|No / ambiguous| F[Clarify, block, or propose a change]
    E --> G[QuerySpec + SQL policy validation]
    F --> G
    G --> H[Read-only preview / verified evidence]
    H --> I{Reusable asset needed?}
    I -->|No| J[Exploratory result with provenance]
    I -->|Yes| K[dbt model + contract + semantic YAML proposal]
    K --> L[Isolated checks + auditable review bundle]
    L --> M[AE / business-owner review]
    M --> N[Existing CI/CD and BI platform]
```

### Illustrative business scenario

**Question (matches the 1-click preset in the live demo):** *“Across our customer tiers, which segment drives the most revenue, and does it come from bigger baskets or more frequent orders?”*

| Step | Workbench role | Output |
|---|---|---|
| Consult | Run read-only evidence queries and explore revenue, basket size, and order frequency drivers | Data-backed findings, hypotheses, and source references |
| Clarify | Confirm single grain (`customer_tier`), weighted basket-size basis, and explicit assumptions | Business intent specification |
| Classify | Check for certified metrics and reusable models in the dbt catalog | Semantic gap decision (`NEW_SEMANTIC_METRIC`) |
| Validate | Enforce read-only AST checks, flag average-of-averages or fanout risks, sign `spec_hash`, and preview in Neon | Reviewed `QuerySpec` and verified preview evidence |
| Propose | Synthesize pretty-printed dbt Gold SQL (`{{ ref(...) }}`), enforced `schema.yml`, and Lightdash semantic YAML | Candidate SQL, contract, and BI YAML |
| Review | Package artifacts, isolated checks, and rollback guidance for AE assessment | Auditable change bundle |

*This scenario describes the intended integrated product workflow. It is not a claim that every step has been autonomously executed in a single production customer deployment.*

---

## 4. Architecture and trust boundaries

```mermaid
flowchart LR
    U["Business user / AE"] --> UI["Workbench UI / host application"]
    UI --> CP["AI Analytics Control Plane<br/>FastAPI + structured intent"]
    CP --> CAT["dbt Catalog / Metric Metadata"]
    CP --> VAL["QuerySpec + SQLGlot policy checks"]
    VAL --> DP["Host-controlled Read-Only Data Plane"]
    DP --> DB[("PostgreSQL / approved sandbox")]
    CP --> BUILD["dbt + Contract + Lightdash proposal builder"]
    BUILD --> REVIEW["Validation + Review Bundle"]
    REVIEW -.-> GIT["Existing GitHub / CI/CD workflow"]
    DB -.-> DQ["dbt Tests / Elementary"]
    CP -.-> OBS["Langfuse traces / evaluation"]
```

### SQL governance and execution

- **AST policy checks:** single-statement/read-only controls, catalog allowlisting, known join-fanout and aggregation-risk checks.
- **Review escalation:** complex CTE/window/subquery cases may require AE review rather than automatic reconciliation.
- **Specification integrity:** canonical SHA-256 `spec_hash` ties confirmation to analytical semantics.
- **Bounded repair:** at most two repair attempts, followed by validation and re-confirmation.
- **Read-only trust boundary:** in the host ERP integration, PostgreSQL execution occurs on the authenticated application side, under tenant-aware transaction controls. A standalone demo is **not** a substitute for production RBAC and RLS verification.

These safeguards reduce risk. They do **not** prove the business correctness of arbitrary SQL or guarantee complete detection of every fanout, time-grain, or aggregation problem.

### Reference data foundation

The demonstration project uses **Neon PostgreSQL + real dbt Core** for:

- Raw source tables and standardized staging models.
- dbt snapshots for customer SCD Type 2 history.
- Fact, dimension, and mart models with explicit grains.
- dbt tests and stored-failure audit artifacts.
- Illustrative candidate-versus-published validation and semantic drift checks.

SCD2, quarantine, and data diffs are **reference patterns and validation evidence**, not proprietary infrastructure that this project attempts to reinvent.

---

## 5. POC demo and technical evidence

### Demo links

- [Streamlit Workbench POC](https://hsedemo.streamlit.app/)
- [Elementary report](https://shin7965977.github.io/lakehouse-cockpit-core/elementary_report.html)
- [dbt Docs and lineage](https://shin7965977.github.io/lakehouse-cockpit-core/dbt_docs_static.html)

> Live service availability and credential-dependent features can change. The linked reports may represent published demonstration artifacts rather than live, continuously refreshed production telemetry.

### Quick-Start Walkthrough for Visitors & Interviewers (2 Guided Tracks)

Open the [Streamlit Workbench POC](https://hsedemo.streamlit.app/) and follow either 3-minute track:

#### Track 1 · From AI Exploration to Governed dbt & BI Asset (`Tab 2 → Tab 5`)
1. **Step 1 (`Tab 2 - Explore & Security Gate`)**: Click the 1-click preset business question (*"Across our customer tiers, which segment drives the most revenue..."*) to inspect the AI consultant's initial hypothesis and read-only **Query Evidence** executed against Neon.
2. **Step 2 (`Tab 2 - Intent Confirmation & Security Gate`)**: Review the **Candidate Governed Query** (`QuerySpec` grain, metric definition, and `spec_hash`), click **Approve & Send to Security Gate**, then run **Validate, Confirm & Execute (Read-Only)** to pass the SQLGlot AST gate and see live rows, followed by **Promote to Build**.
3. **Step 3 (`Tab 3 - Build`)**: Inspect the auto-generated **dbt Gold Model (`.sql`)** (with `{{ ref(...) }}` lineage and stripped `ORDER BY`/`LIMIT`) and **Enforced Data Contract (`schema.yml`)**, then run isolated contract validation.
4. **Step 4 (`Tab 4 - BI Semantic Layer`)**: Inspect the decoupled **Lightdash Semantic YAML** generated from the validated Gold model (BI-agnostic architecture).
5. **Step 5 (`Tab 5 - Review & Release`)**: Inspect the **Auditable Draft PR Bundle** (changed files, validation evidence, and rollback notes) for Analytics Engineer sign-off.

#### Track 2 · Data Quality & CI Governance Gates (`Tab 1: Day 15 & Day 20 → Tab 6`)
1. **Day 15 (Runtime Dirty-Batch Gate & Freshness)**: Click **🛡️ Day 15 Dirty Data WAP** (or **▶ Live Re-run Day 15 on Neon**) to see duplicate/null `order_id`s fail `dbt test --store-failures`, quarantine offending rows in `dbt_dev_dbt_test__audit`, preserve the demo's published Gold at **Last-Known-Good (LKG)**, and flag `STALE` (>24h budget). In Live mode, click **Repair Day 15 and rerun checks** to verify publication and restored `FRESH` status.
2. **Day 20 (CI Semantic Drift Gate)**: Click **🚨 Day 20 Semantic Drift CI** (or **▶ Live Re-run Day 20 on Neon**) to see a PR that removes `WHERE status = 'Completed'` pass Schema Contract checks while failing `day20_realized_revenue_rule` (+25% revenue drift → **BLOCKED**). Click **Restore Completed rule and rerun Day 20** to verify return to baseline.
3. **Visual Flow & Audit History**: Scroll to the bottom of **Tab 1** for the plain-language **Before → During → After** table and interactive two-lane workflow diagram, then open **Tab 6 (Observability)** to inspect the live Elementary OSS `fail → pass` execution history separately from frozen snapshots.

### Six-tab reference walkthrough

| Tab | Demonstrates | Evidence / caveat |
|---|---|---|
| **1. Governance Timeline** | Prebuilt dbt/SCD2, quarantine, and semantic-drift scenarios | Day 0/5/10/15/20 reference snapshots; live re-runs require Neon/dbt configuration |
| **2. Explore & Security Gate** | Sidebar **Before (Ungoverned AI) vs. After (Governed)** demo toggle, evidence-based consultation with **BA Verification Report** (HTML/JSON export), candidate SQL, AST checks, bounded repair, read-only preview | Exposes SQL, independent baseline reconciliation, and SCD2 attribution shifts rather than trusting the narrative alone |
| **3. Build** | Candidate dbt SQL, enforced schema contract, isolated validation | Generated models require engineering review before adoption |
| **4. BI Semantic Layer** | Lightdash-compatible YAML and adapter status | Other BI formats are architectural extension points, not implemented adapters |
| **5. Review & Release** | Review bundle, semantic gap backlog, allowlisted source-ingestion proposal | Remote GitHub Draft PR automation is not implemented in the reviewed branch |
| **6. Observability** | Published Elementary/dbt artifacts and read-only demonstration table exploration | Deployment and freshness depend on the configured environment |

### Reference validation scenarios

The Jaffle/Neon example illustrates why an AI analytics answer needs a sound data foundation:

- **SCD Type 2:** customer tier changes are represented as historical versions so point-in-time analysis can preserve past attribution.
- **Write–Audit–Publish / quarantine:** intentionally invalid records trigger test failures; candidate changes should not replace the last known good published model.
- **Semantic drift:** removing a status filter can change a business KPI even when a schema contract still passes.

These are demonstration scenarios. Inspect the underlying dbt models, test fixtures, and execution evidence before treating a numeric result as independently verified.

### Rehearse the two quality gates

Use the Governance Timeline snapshots for a read-only walkthrough. Use a disposable demo database when running the interactive scenarios because reset and live replay rebuild its demo tables. Initialize the Elementary dbt models on that database before rehearsal.

1. Live replay Day 0, Day 5, and Day 10 to establish the demo baseline.
2. Run Day 15. Compare the failed candidate, the retained Gold version, and its publication age. Open the failed rows, then choose **Repair Day 15 and rerun checks** to verify publication and restored freshness.
3. Run Day 20. Compare the schema result, failed dbt revenue rule, and measured KPI difference. Choose **Restore Completed rule and rerun Day 20** and verify that candidate revenue returns to baseline.
4. Open **Observability** to see the live Elementary test history. Run the Elementary report script after the rehearsal to export the collected history without rebuilding the demo.

Day 20 models a required CI check. Its Workbench result describes the validation decision for the demo.

### Code tour

| Area | Code |
|---|---|
| API control plane | [`api/app.py`](api/app.py) |
| Business consultation | [`services/consultant_service.py`](services/consultant_service.py) |
| Multi-turn intent clarification | [`services/intent_clarifier.py`](services/intent_clarifier.py) |
| Semantic gap classification | [`services/semantic_gap_detector.py`](services/semantic_gap_detector.py) |
| SQL safety and QuerySpec | [`services/sql_validator.py`](services/sql_validator.py), [`services/query_spec.py`](services/query_spec.py) |
| Bounded SQL repair | [`services/sql_repair.py`](services/sql_repair.py) |
| dbt/semantic asset building | [`services/dbt_asset_builder.py`](services/dbt_asset_builder.py) |
| Asset validation and release bundles | [`services/dbt_validator.py`](services/dbt_validator.py), [`services/release_orchestrator.py`](services/release_orchestrator.py) |
| Neon/dbt reference environment | [`services/neon_demo_engine.py`](services/neon_demo_engine.py), [`examples/jaffle_dbt/`](examples/jaffle_dbt/) |
| Observability adapters | [`services/langfuse_tracer.py`](services/langfuse_tracer.py), [`integrations/langfuse_adapter.py`](integrations/langfuse_adapter.py), [`integrations/lightdash_adapter.py`](integrations/lightdash_adapter.py) |
| Automated walkthrough | [`scripts/e2e_workbench_walkthrough.py`](scripts/e2e_workbench_walkthrough.py) |

---

## 6. Integrations, not reinventions

| Concern | Adopted ecosystem | Current role in the Workbench |
|---|---|---|
| Transformations, contracts, history | **dbt Core**, SQLMesh | Real dbt reference implementation; SQLMesh is an alternative, not a current adapter |
| Data quality / observability | **dbt tests**, Elementary | dbt execution and linked Elementary report artifacts |
| LLM monitoring and evaluation | **Langfuse**, Phoenix, LangSmith | Langfuse integration; others are alternatives, not claimed integrations |
| BI / metric consumption | **Lightdash**, Power BI, Looker, Metabase | Lightdash-compatible semantic output; other formats are future adapters |
| Ingestion connectors | **dlt**, Airbyte, Fivetran | Allowlisted dlt proposal/scaffold; no general connector platform |
| Metadata / lineage | **dbt artifacts**, OpenMetadata, DataHub | Current dbt catalog grounding; enterprise catalog synchronization is future work |
| Code review / deployment | **GitHub**, existing CI/CD | Auditable release bundles; remote PR and deployment automation are future milestones |

**Vendor-agnostic by design does not mean every vendor is currently supported.** Each integration requires its own adapter, tests, and version-compatibility guarantees.

---

## 7. Implementation status and limitations

| Capability | Status in reviewed branch | Notes |
|---|---|---|
| Evidence-oriented business consultation | **Implemented** | Structured proposal/answer services |
| Multi-turn intent clarification | **Implemented** | Pydantic-based intent and bounded clarification |
| Seven-state semantic gap classification | **Implemented** | Uses dbt-derived metadata and heuristics |
| Versioned QuerySpec and confirmation invalidation | **Implemented** | Canonical `spec_hash` |
| SQLGlot policy validation | **Implemented** | Known risks checked; complex cases may escalate |
| Bounded SQL auto-repair | **Implemented** | Revalidates repaired SQL |
| dbt model and enforced contract generation | **Implemented** | Produces candidates for review |
| Lightdash semantic YAML generation | **Implemented** | Not a full Power BI / Looker adapter |
| Isolated asset validation | **Implemented** | Scope depends on inputs and environment |
| Semantic promotion candidate generation | **Implemented** | Gap-log-driven proposals, not automatic certification |
| Auditable Draft PR bundle | **Implemented** | `DRY_RUN_BUNDLE` behavior |
| Remote GitHub Draft PR creation | **Planned** | Not yet implemented in `release_orchestrator.py` |
| Complete downstream impact analysis | **Planned** | Requires richer lineage and regression evidence |
| Multi-BI semantic publishing | **Planned** | Current implementation focuses on Lightdash YAML |
| Production-grade RBAC / SSO / cross-tenant governance | **Planned / host-dependent** | Requires deployment-specific enforcement and tests |
| Automatic production promotion | **Not enabled** | Human review is intentional |

**Status legend:** “Implemented” means the reviewed code contains that behavior; core guardrails, contract builders, and UI bindings are verified by deterministic `pytest` unit/contract suites in this branch, while live external service integrations depend on runtime credentials.

---

## 8. Quick start and verification

### Prerequisites

- Python 3.10+
- A PostgreSQL URL for the Neon-backed live demonstration, when needed
- A Gemini API key for LLM-backed workflows
- Optional Lightdash and Langfuse credentials

### Configure a local `.env`

Never commit database passwords or API keys.

```dotenv
DATABASE_URL="postgresql://<user>:<password>@<neon-host>/neondb?sslmode=require"
GEMINI_API_KEY="<your-gemini-api-key>"

# Optional Lightdash connection
LIGHTDASH_URL="https://app.lightdash.cloud"
LIGHTDASH_API_KEY="<your-lightdash-pat>"
LIGHTDASH_PROJECT_UUID="<your-project-uuid>"

# Optional Langfuse observability
LANGFUSE_PUBLIC_KEY="pk-lf-<your-public-key>"
LANGFUSE_SECRET_KEY="sk-lf-<your-secret-key>"
LANGFUSE_BASE_URL="https://cloud.langfuse.com"
```

### Run the Streamlit workbench

```bash
pip install -r requirements.txt
streamlit run examples/workbench_demo.py
```

### Run deterministic tests without live LLM calls

```bash
pytest -v \
  tests/test_verification_report.py \
  tests/test_workbench_before_demo.py \
  tests/test_workbench_demo_contracts.py \
  tests/test_dbt_and_lightdash_builders.py \
  tests/test_langfuse_tracer.py \
  tests/test_showcase.py
```

### Run the optional live end-to-end walkthrough

```bash
python scripts/e2e_workbench_walkthrough.py
```

This walkthrough may call live Neon, Gemini, Lightdash, or externally published artifacts depending on configuration and available services. It writes an audit report to `.scratch/e2e_audit_report.md`; inspect the actual report and service responses before claiming a passing live E2E run.

For API deployment and rollback details, see [`docs/AI_ANALYTICS_DEPLOYMENT_RUNBOOK.md`](docs/AI_ANALYTICS_DEPLOYMENT_RUNBOOK.md).

---

## 9. Product Vision & Roadmap

> **Make AI-generated analytics verifiable today, and make analytics assets governable at scale tomorrow.**

Our short-term and long-term goals are causally linked—not two separate products. **Without verifiable analysis, there is no reliable Asset Admission Control.**

- **Short-term Goal — Verifiable & Observable AI Analytics:** Make AI-generated analysis observable and verifiable so teams know which data was used, which SQL ran, whether data quality/metrics/semantics are valid, and where human approval is required.
- **Long-term Goal — Analytics Asset Governance:** When AI generates analytics assets at scale, decide which assets deserve to exist via explicit **Asset Admission Control**:
  - `REUSE` — Reuse an existing governed asset.
  - `MODIFY` — Extend or update an existing asset.
  - `CREATE` — Create a new governed asset.
  - `REJECT` — Reject unnecessary, redundant, or invalid assets.
  - `DEFER` — Pause decision when evidence or intent is insufficient.
- **Ultimate Vision — Trusted Analytics Asset Lifecycle:** Go from business questions to verifiable, governable, maintainable analytics assets.

### Five-Phase Roadmap

| Phase | Core Capability | Key Outcomes |
| :--- | :--- | :--- |
| **Phase 1** | **AI Observability** | Execution trace, SQL visibility, data lineage |
| **Phase 2** | **AI Verification** | SQL, metric, data quality, and semantic validation |
| **Phase 3** | **Evidence & Review** | Verification reports and human approval gates |
| **Phase 4** | **Asset Admission Control** | `REUSE` / `MODIFY` / `CREATE` / `REJECT` / `DEFER` |
| **Phase 5** | **Asset Lifecycle Governance** | Versioning, ownership, monitoring, deprecation |

### Strategic Guardrail

In the near term, we intentionally avoid rebuilding a full Data Catalog, Data Observability, or Data Governance platform. First, we must prove one thing: **can this system help data teams trust AI-generated analytics without manually re-checking every single step?**

### North-star metric

**Time to Reviewable Analytics Change:** the time from a business stakeholder's initial request to a validated, engineering-reviewable analytics change proposal, measured alongside correctness and human rework—not merely the speed of SQL generation.

---

## License

This project is distributed under the [MIT License](LICENSE).

**Product principle:** *Business users define what they need. AI identifies what is missing. Analytics Engineers approve what gets built.*
