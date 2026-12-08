"""Stateless HMAC-SHA256 Handoff Token for Evidence.dev Chat -> Governance Workbench."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import zlib
from typing import Any

DEFAULT_TTL_SECONDS = 24 * 3600


class HandoffTokenError(ValueError):
    """Fail-Loud error raised when a handoff token is malformed, tampered, or expired."""


def _resolve_secret(secret: str | None = None) -> bytes:
    raw = (
        secret
        if secret is not None
        else os.getenv("ERP_HANDOFF_SECRET", "dev-local-erp-handoff-secret-change-in-prod")
    ).strip()
    if not raw:
        raise HandoffTokenError("ERP_HANDOFF_SECRET cannot be empty.")
    return raw.encode("utf-8")


def encode_handoff_token(
    payload: dict[str, Any],
    *,
    secret: str | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
) -> str:
    """Compress JSON payload with zlib, encode as base64url, and append HMAC-SHA256 signature."""
    now = int(time.time())
    envelope = {
        "iat": now,
        "exp": now + max(60, int(ttl_seconds)),
        "data": payload,
    }
    raw_bytes = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    compressed = zlib.compress(raw_bytes, level=6)
    body_b64 = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    sig = hmac.new(_resolve_secret(secret), body_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{body_b64}.{sig_b64}"


def decode_handoff_token(token: str, *, secret: str | None = None) -> dict[str, Any]:
    """Verify HMAC-SHA256 signature and TTL, then return the decoded handoff payload (Fail-Loud)."""
    raw = (token or "").strip()
    if "." not in raw:
        raise HandoffTokenError("Invalid handoff token format (missing signature separator).")
    parts = raw.split(".", 1)
    body_b64, sig_b64 = parts[0], parts[1]

    expected_sig = hmac.new(_resolve_secret(secret), body_b64.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    if not hmac.compare_digest(sig_b64, expected_b64):
        raise HandoffTokenError("Handoff token signature verification failed (tampered or wrong secret).")

    try:
        padded = body_b64 + "=" * (-len(body_b64) % 4)
        decompressed = zlib.decompress(base64.urlsafe_b64decode(padded.encode("ascii")))
        envelope = json.loads(decompressed.decode("utf-8"))
    except Exception as exc:
        raise HandoffTokenError(f"Failed to decode handoff token payload: {exc}") from exc

    if not isinstance(envelope, dict) or "data" not in envelope:
        raise HandoffTokenError("Malformed handoff token envelope.")

    exp_ts = int(envelope.get("exp", 0) or 0)
    if exp_ts and int(time.time()) > exp_ts:
        raise HandoffTokenError("Handoff token has expired. Please re-run the query in Evidence.dev Copilot.")

    data = envelope["data"]
    if not isinstance(data, dict):
        raise HandoffTokenError("Handoff token data must be a JSON object.")
    return data
