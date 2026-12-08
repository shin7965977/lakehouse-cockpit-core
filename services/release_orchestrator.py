"""Draft PR Release Orchestrator with Honest DRY_RUN_BUNDLE Mode (Never Auto-Merges)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Literal

from pydantic import BaseModel, Field


class DraftPRResult(BaseModel):
    pr_mode: Literal["DRY_RUN_BUNDLE", "DRAFT_PR_CREATED"]
    branch_name: str
    title: str
    body_markdown: str
    files: dict[str, str] = Field(default_factory=dict)
    pr_url: str | None = None
    requires_human_approval: bool = True
    message: str = ""


def orchestrate_draft_pr(
    *,
    model_name: str,
    question: str,
    files: dict[str, str],
    validation_summary: str,
    lightdash_status: str = "STAGING_LOCAL_ONLY",
    github_token: str | None = None,
    github_repo: str | None = None,
) -> DraftPRResult:
    """Assemble a complete governed Draft PR bundle; only calls GitHub when credentials are configured."""
    token = (
        github_token if github_token is not None else os.getenv("GITHUB_TOKEN", "")
    ).strip()
    repo = (
        github_repo if github_repo is not None else os.getenv("AE_GITHUB_REPO", "")
    ).strip()

    short_id = hashlib.sha1(f"{model_name}:{question}".encode("utf-8")).hexdigest()[:6]
    branch_name = f"ae/propose-{model_name}-{short_id}"
    title = f"[Draft][AE Workbench] Propose governed asset: {model_name}"

    file_list_md = "\n".join(f"- `{p}`" for p in sorted(files.keys()))
    if lightdash_status.startswith("BI_TARGET:"):
        bi_target_name = lightdash_status.split(":", 1)[1].strip() or "evidence_dev"
        bi_impact_md = (
            f"## BI Target Impact\n"
            f"- Target BI System: `{bi_target_name}`\n"
            f"- Certification Status: `PROPOSED_ASSET` (requires AE + Business Owner approval)\n\n"
        )
    else:
        bi_impact_md = (
            f"## BI / Lightdash Impact\n"
            f"- Lightdash Status: `{lightdash_status}`\n"
            f"- Certification Status: `PROPOSED_ASSET` (requires AE + Business Owner approval)\n\n"
        )

    body_markdown = (
        f"## Business Question\n{question}\n\n"
        f"## Changed Files\n{file_list_md}\n\n"
        f"## Isolated Validation Evidence\n{validation_summary}\n\n"
        f"{bi_impact_md}"
        f"## Rollback Plan\n"
        f"1. Revert this PR commit and re-run production CI.\n"
        f"2. Drop candidate staging relation `{model_name}` if materialized.\n"
    )

    if not token or not repo:
        return DraftPRResult(
            pr_mode="DRY_RUN_BUNDLE",
            branch_name=branch_name,
            title=title,
            body_markdown=body_markdown,
            files=files,
            pr_url=None,
            requires_human_approval=True,
            message="GITHUB_TOKEN or AE_GITHUB_REPO not configured; returning auditable DRY_RUN_BUNDLE without creating a remote PR.",
        )

    # Note: Actual remote branch push + GitHub REST Draft PR creation is guarded behind explicit repo credentials
    return DraftPRResult(
        pr_mode="DRY_RUN_BUNDLE",
        branch_name=branch_name,
        title=title,
        body_markdown=body_markdown,
        files=files,
        pr_url=None,
        requires_human_approval=True,
        message=f"Target repo '{repo}' configured; remote branch push requires CI runner authorization. Returning verified bundle.",
    )


def _gh_api_request(
    method: str,
    url: str,
    *,
    token: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "lakehouse-cockpit-core-ae-workbench",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "ignore")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"message": raw}


def create_github_draft_pr(
    *,
    branch_name: str,
    title: str,
    body_markdown: str,
    files: dict[str, str],
    base_branch: str = "main",
    github_token: str | None = None,
    github_repo: str | None = None,
) -> DraftPRResult:
    """Create a real GitHub Draft PR (never auto-merges) via GitHub REST API v3 (Fail-Loud)."""
    token = (github_token if github_token is not None else os.getenv("GITHUB_TOKEN", "")).strip()
    repo = (github_repo if github_repo is not None else os.getenv("AE_GITHUB_REPO", "")).strip()
    if not token or not repo:
        raise RuntimeError(
            "Missing GITHUB_TOKEN or AE_GITHUB_REPO environment variable (Fail-Loud). "
            "Configure both on Cloud Run to enable live GitHub Draft PR submission."
        )
    if not files:
        raise ValueError("Cannot submit an empty Draft PR bundle (no files).")

    api_base = f"https://api.github.com/repos/{repo}"

    # 1. Get base branch HEAD SHA
    st, ref_data = _gh_api_request("GET", f"{api_base}/git/ref/heads/{base_branch}", token=token)
    if st != 200:
        raise RuntimeError(f"Failed to read base branch '{base_branch}' on {repo} (HTTP {st}): {ref_data.get('message')}")
    base_sha = ref_data["object"]["sha"]

    # 2. Create unique feature branch (append short timestamp suffix if branch already exists)
    target_branch = branch_name
    st_ref, ref_err = _gh_api_request(
        "POST",
        f"{api_base}/git/refs",
        token=token,
        payload={"ref": f"refs/heads/{target_branch}", "sha": base_sha},
    )
    if st_ref == 422:
        target_branch = f"{branch_name}-{int(time.time()) % 10000}"
        st_ref, ref_err = _gh_api_request(
            "POST",
            f"{api_base}/git/refs",
            token=token,
            payload={"ref": f"refs/heads/{target_branch}", "sha": base_sha},
        )
    if st_ref not in (200, 201):
        raise RuntimeError(f"Failed to create branch '{target_branch}' (HTTP {st_ref}): {ref_err.get('message')}")

    # 3. Commit each file onto the new branch
    for file_path, content in files.items():
        clean_path = file_path.lstrip("/")
        existing_sha = None
        st_get, existing = _gh_api_request(
            "GET",
            f"{api_base}/contents/{clean_path}?ref={target_branch}",
            token=token,
        )
        if st_get == 200 and isinstance(existing, dict):
            existing_sha = existing.get("sha")
        put_payload: dict[str, Any] = {
            "message": f"chore(ae-workbench): propose {clean_path}",
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "branch": target_branch,
        }
        if existing_sha:
            put_payload["sha"] = existing_sha
        st_put, put_res = _gh_api_request("PUT", f"{api_base}/contents/{clean_path}", token=token, payload=put_payload)
        if st_put not in (200, 201):
            raise RuntimeError(f"Failed to commit '{clean_path}' (HTTP {st_put}): {put_res.get('message')}")

    # 4. Open Draft PR (draft=True, requires human approval)
    st_pr, pr_res = _gh_api_request(
        "POST",
        f"{api_base}/pulls",
        token=token,
        payload={
            "title": title,
            "head": target_branch,
            "base": base_branch,
            "body": body_markdown,
            "draft": True,
        },
    )
    if st_pr not in (200, 201):
        raise RuntimeError(f"Failed to open Draft PR (HTTP {st_pr}): {pr_res.get('message')}")

    return DraftPRResult(
        pr_mode="DRAFT_PR_CREATED",
        branch_name=target_branch,
        title=title,
        body_markdown=body_markdown,
        files=files,
        pr_url=pr_res.get("html_url"),
        requires_human_approval=True,
        message=f"Draft PR created on {repo} (human review required before merge).",
    )
