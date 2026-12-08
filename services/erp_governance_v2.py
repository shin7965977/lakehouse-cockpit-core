"""Stage 4 v2 Governance: Signed erp_token SSO, 3-Way Asset Triage & BI-Agnostic Adapters."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
import zlib
from typing import Any, Literal

from pydantic import BaseModel, Field

from services.erp_bigquery_catalog import (
    CERTIFIED_ERP_TABLES,
    DEFAULT_BQ_PROJECT,
    ERP_SEMANTIC_MANIFEST_PATH,
)

BITarget = Literal["evidence_dev", "lightdash", "looker", "power_bi"]
TriageAction = Literal["ADD_SEMANTIC_METRIC_ONLY", "EXTEND_EXISTING_MODEL", "NEW_GOLD_MODEL"]


class ERPAuthError(ValueError):
    """Fail-Loud error raised when a signed erp_token is malformed, tampered, or expired."""


class ERPIdentity(BaseModel):
    user_id: str
    tenant_id: int = 1
    department: str
    role: str = "analyst"
    auth_mode: Literal["erp_sso_token", "demo_role"] = "demo_role"


DEMO_ERP_USERS: dict[str, ERPIdentity] = {
    "u_fin_01": ERPIdentity(user_id="u_fin_01", tenant_id=1, department="Finance", role="Finance Manager"),
    "u_sales_01": ERPIdentity(user_id="u_sales_01", tenant_id=1, department="Sales", role="Sales Ops Lead"),
    "u_ops_01": ERPIdentity(user_id="u_ops_01", tenant_id=1, department="Operations", role="Supply Chain Lead"),
}


def _resolve_sso_secret(secret: str | None = None) -> bytes:
    raw = (
        secret
        if secret is not None
        else os.getenv("ERP_SSO_SECRET", os.getenv("ERP_HANDOFF_SECRET", "dev-local-erp-handoff-secret-change-in-prod"))
    ).strip()
    if not raw:
        raise ERPAuthError("ERP_SSO_SECRET cannot be empty.")
    return raw.encode("utf-8")


def encode_erp_identity_token(
    *,
    user_id: str,
    tenant_id: int,
    department: str,
    role: str = "analyst",
    secret: str | None = None,
    ttl_seconds: int = 8 * 3600,
) -> str:
    """Sign an ERP SSO identity token (HMAC-SHA256) for cross-origin ERP -> Evidence.dev -> Workbench auth."""
    now = int(time.time())
    payload = {
        "iat": now,
        "exp": now + max(60, int(ttl_seconds)),
        "user_id": user_id,
        "tenant_id": int(tenant_id),
        "department": department,
        "role": role,
    }
    compressed = zlib.compress(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), level=6)
    body_b64 = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    sig = hmac.new(_resolve_sso_secret(secret), body_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{body_b64}.{sig_b64}"


def decode_erp_identity_token(token: str, *, secret: str | None = None) -> ERPIdentity:
    """Verify signed erp_token and return locked ERPIdentity (Fail-Loud on tampering or expiry)."""
    raw = (token or "").strip()
    if "." not in raw:
        raise ERPAuthError("Invalid erp_token format (missing signature).")
    body_b64, sig_b64 = raw.split(".", 1)
    expected = hmac.new(_resolve_sso_secret(secret), body_b64.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected).decode("ascii").rstrip("=")
    if not hmac.compare_digest(sig_b64, expected_b64):
        raise ERPAuthError("erp_token signature verification failed (tampered or wrong secret).")
    try:
        padded = body_b64 + "=" * (-len(body_b64) % 4)
        obj = json.loads(zlib.decompress(base64.urlsafe_b64decode(padded.encode("ascii"))).decode("utf-8"))
    except Exception as exc:
        raise ERPAuthError(f"Failed to decode erp_token payload: {exc}") from exc
    if int(obj.get("exp", 0) or 0) and int(time.time()) > int(obj["exp"]):
        raise ERPAuthError("erp_token has expired. Please re-open BI from ERP.")
    return ERPIdentity(
        user_id=str(obj["user_id"]),
        tenant_id=int(obj["tenant_id"]),
        department=str(obj["department"]),
        role=str(obj.get("role", "analyst")),
        auth_mode="erp_sso_token",
    )


def resolve_erp_identity(
    *,
    erp_token: str | None = None,
    demo_user_id: str | None = None,
    secret: str | None = None,
) -> ERPIdentity:
    """Resolve authoritative ERPIdentity: verified erp_token wins; otherwise fall back to explicit Demo Mode user."""
    if erp_token and erp_token.strip():
        return decode_erp_identity_token(erp_token, secret=secret)
    if demo_user_id and demo_user_id in DEMO_ERP_USERS:
        return DEMO_ERP_USERS[demo_user_id]
    return DEMO_ERP_USERS["u_fin_01"]


def load_table_owners() -> dict[str, str]:
    if ERP_SEMANTIC_MANIFEST_PATH.exists():
        doc = json.loads(ERP_SEMANTIC_MANIFEST_PATH.read_text(encoding="utf-8"))
        owners = doc.get("table_owners")
        if isinstance(owners, dict):
            return {str(k): str(v) for k, v in owners.items()}
    return {}


class AssetTriageDecision(BaseModel):
    action: TriageAction
    target_existing_table: str | None = None
    model_owner: str
    requested_by_user: str
    requested_by_dept: str
    stakeholders: list[str] = Field(default_factory=list)
    rationale: str


def triage_erp_asset_proposal(
    *,
    sql: str,
    referenced_tables: list[str],
    proposed_grain: list[str],
    identity: ERPIdentity,
) -> AssetTriageDecision:
    """3-Way Asset Triage preventing Model Sprawl: ADD_SEMANTIC_METRIC_ONLY vs EXTEND_EXISTING_MODEL vs NEW_GOLD_MODEL."""
    owners = load_table_owners()
    norm_grain = {g.strip().lower() for g in proposed_grain if g.strip()}
    dept_email = f"{identity.department.lower().replace(' ', '-')}-analytics@yubon.erp"

    if len(referenced_tables) == 1:
        tbl = referenced_tables[0]
        tbl_meta = CERTIFIED_ERP_TABLES.get(tbl, {})
        existing_grain = {g.lower() for g in tbl_meta.get("grain", [])}
        existing_owner = owners.get(tbl, dept_email)
        stakeholders = list(dict.fromkeys([existing_owner, f"dept:{identity.department}"]))

        # Case 1: Same grain as existing Gold mart -> EXTEND_EXISTING_MODEL (preserve original owner!)
        if existing_grain and norm_grain == existing_grain:
            return AssetTriageDecision(
                action="EXTEND_EXISTING_MODEL",
                target_existing_table=tbl,
                model_owner=existing_owner,
                requested_by_user=identity.user_id,
                requested_by_dept=identity.department,
                stakeholders=stakeholders,
                rationale=(
                    f"Proposed grain {sorted(norm_grain)} matches existing Gold mart `{tbl}`. "
                    f"Extend `{tbl}` with a new column instead of creating a duplicate model; "
                    f"original owner `{existing_owner}` is preserved and `{identity.department}` is recorded as column requester/stakeholder."
                ),
            )

        # Case 2: Simple single-table aggregation over existing columns without CTE/window/JOIN -> ADD_SEMANTIC_METRIC_ONLY
        low_sql = (sql or "").lower()
        has_complex_transform = any(tok in low_sql for tok in ("with ", " over(", " over (", " join ", " union "))
        has_group_by = "group by" in low_sql
        if not has_complex_transform and not has_group_by:
            return AssetTriageDecision(
                action="ADD_SEMANTIC_METRIC_ONLY",
                target_existing_table=tbl,
                model_owner=existing_owner,
                requested_by_user=identity.user_id,
                requested_by_dept=identity.department,
                stakeholders=stakeholders,
                rationale=(
                    f"All required columns already exist in `{tbl}` with no new grain or transformation needed. "
                    f"Register this directly as a certified metric in `erp_semantic_manifest.json` (zero new dbt model)."
                ),
            )

    # Case 3: Distinct aggregated grain or multi-table join -> NEW_GOLD_MODEL
    primary_owner = owners.get(referenced_tables[0], dept_email) if referenced_tables else dept_email
    stakeholders = list(dict.fromkeys([primary_owner, f"dept:{identity.department}"]))
    return AssetTriageDecision(
        action="NEW_GOLD_MODEL",
        target_existing_table=referenced_tables[0] if referenced_tables else None,
        model_owner=primary_owner,
        requested_by_user=identity.user_id,
        requested_by_dept=identity.department,
        stakeholders=stakeholders,
        rationale=(
            f"Proposed grain {sorted(norm_grain)} introduces a new aggregation grain / join across "
            f"{referenced_tables}. Synthesizing a new governed dbt Gold mart owned by `{primary_owner}` "
            f"with `{identity.department}` listed in stakeholders."
        ),
    )


def render_bi_semantic_artifact(
    *,
    bi_target: BITarget,
    model_name: str,
    question: str,
    grain: list[str],
    lightdash_yaml: str,
    triage: AssetTriageDecision,
) -> dict[str, str]:
    """BI-Agnostic Adapter: emits the exact semantic/source artifact for Evidence.dev, Lightdash, Looker, or Power BI."""
    safe = re.sub(r"[^a-zA-Z0-9_]+", "_", model_name.strip().lower()).strip("_") or "mart_erp_custom"
    fqn = f"`{DEFAULT_BQ_PROJECT}.erp_gold.{safe}`"

    if bi_target == "evidence_dev":
        sql_content = (
            f"-- Evidence.dev BigQuery Gold Source (auto-generated by ERP Governance Workbench)\n"
            f"-- Business Question: {question}\n"
            f"-- Owner: {triage.model_owner} | Requested by: {triage.requested_by_user} ({triage.requested_by_dept})\n"
            f"SELECT *\n"
            f"FROM {fqn}\n"
        )
        return {
            "bi_target": "evidence_dev",
            "label": "Evidence.dev Source (.sql)",
            "file_path": f"dataops/evidence/sources/erp_gold/{safe}.sql",
            "content": sql_content,
        }

    if bi_target == "looker":
        dims = "\n".join(
            f"  dimension: {g} {{\n    type: string\n    sql: ${{TABLE}}.{g} ;;\n  }}"
            for g in (grain or ["tenant_id"])
        )
        lkml = (
            f"# LookML View (BI-agnostic semantic output)\n"
            f"# Owner: {triage.model_owner} | Requested by: {triage.requested_by_dept}\n"
            f"view: {safe} {{\n"
            f"  sql_table_name: {fqn} ;;\n\n"
            f"{dims}\n"
            f"}}\n"
        )
        return {
            "bi_target": "looker",
            "label": "Looker LookML (.view.lkml)",
            "file_path": f"dataops/looker/views/{safe}.view.lkml",
            "content": lkml,
        }

    if bi_target == "power_bi":
        cols = "\n".join(f"    column {g}\n        dataType: string\n        sourceColumn: {g}\n" for g in (grain or ["tenant_id"]))
        tmdl = (
            f"/// Power BI TMDL Table (Owner: {triage.model_owner}, Dept: {triage.requested_by_dept})\n"
            f"table {safe}\n"
            f"{cols}"
        )
        return {
            "bi_target": "power_bi",
            "label": "Power BI TMDL (.tmdl)",
            "file_path": f"dataops/powerbi/tables/{safe}.tmdl",
            "content": tmdl,
        }

    return {
        "bi_target": "lightdash",
        "label": "Lightdash Semantic YAML (.yml)",
        "file_path": f"dataops/lightdash/{safe}_explore.yml",
        "content": lightdash_yaml,
    }


def build_manifest_metric_patch(
    *,
    metric_key: str,
    table_name: str,
    sql: str,
    question: str,
    triage: AssetTriageDecision,
) -> dict[str, Any]:
    """Build a reviewable JSON patch entry for services/erp_semantic_manifest.json."""
    safe_key = re.sub(r"[^a-zA-Z0-9_]+", "_", metric_key.strip().lower()).strip("_") or "custom_erp_metric"
    return {
        "target_file": "services/erp_semantic_manifest.json",
        "metric_key": safe_key,
        "entry": {
            "table": table_name,
            "formula": sql.strip(),
            "description": question.strip(),
            "owner": triage.model_owner,
            "requested_by_user": triage.requested_by_user,
            "requested_by_dept": triage.requested_by_dept,
            "stakeholders": triage.stakeholders,
            "triage_action": triage.action,
        },
    }
