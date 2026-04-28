"""Authentication helpers for the CopyTrade FastAPI service.

Intentionally stdlib-only: we avoid the ``python-jose`` / ``passlib``
dependency chain and implement the two primitives we actually need —
PBKDF2-HMAC-SHA256 password hashing and HS256 JWT signing/verification.

Two auth flows coexist in the API:

* **Panel auth (JWT)** — admins and traders log in with email + password
  and get an HS256 bearer token containing ``user_id`` / ``role`` /
  ``email``.
* **Box auth (API token)** — B2B customers authenticate with a long-lived
  opaque token stored in the ``boxes`` table (handled elsewhere).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time

import orjson
import structlog
from pydantic import BaseModel

log = structlog.get_logger(__name__)

PBKDF2_ITERATIONS = 100_000
SALT_BYTES = 32
JWT_ALG = "HS256"
JWT_DEFAULT_EXPIRES_IN = 86_400  # 24 h


# ---------------------------------------------------------------------------
# Password hashing — PBKDF2-HMAC-SHA256
# ---------------------------------------------------------------------------


def hash_password(password: str) -> str:
    """Hash ``password`` with a fresh random salt.

    Returns a ``salt_hex:hash_hex`` string suitable for storage in
    ``users.password_hash``.
    """
    salt = os.urandom(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time password verification.

    Any malformed input (missing delimiter, non-hex, wrong length) is
    treated as a verification failure — never raises.
    """
    try:
        salt_hex, hash_hex = stored_hash.split(":", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, AttributeError):
        return False

    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return hmac.compare_digest(actual, expected)


# ---------------------------------------------------------------------------
# JWT — minimal HS256 implementation
# ---------------------------------------------------------------------------


def _b64url_encode(data: bytes) -> str:
    """URL-safe base64 encode with padding stripped."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    """URL-safe base64 decode, restoring padding as needed."""
    remainder = len(s) % 4
    if remainder:
        s = s + "=" * (4 - remainder)
    return base64.urlsafe_b64decode(s)


def create_jwt(
    payload: dict,
    secret: str,
    expires_in: int = JWT_DEFAULT_EXPIRES_IN,
) -> str:
    """Mint an HS256 JWT containing ``payload`` plus ``iat`` and ``exp``."""
    header = {"alg": JWT_ALG, "typ": "JWT"}
    now = int(time.time())
    full_payload = {**payload, "iat": now, "exp": now + expires_in}

    h = _b64url_encode(orjson.dumps(header))
    p = _b64url_encode(orjson.dumps(full_payload))
    signing_input = f"{h}.{p}"

    signature = hmac.new(
        secret.encode("utf-8"),
        signing_input.encode("ascii"),
        hashlib.sha256,
    ).digest()
    s = _b64url_encode(signature)

    return f"{signing_input}.{s}"


def decode_jwt(token: str, secret: str) -> dict | None:
    """Verify and decode a JWT. Returns ``None`` on *any* failure.

    Failure modes handled:
      * not three dot-separated segments
      * bad base64 in any segment
      * signature mismatch (constant-time compared)
      * ``exp`` in the past
      * non-JSON payload
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        header_b64, payload_b64, sig_b64 = parts

        signing_input = f"{header_b64}.{payload_b64}"
        expected_sig = hmac.new(
            secret.encode("utf-8"),
            signing_input.encode("ascii"),
            hashlib.sha256,
        ).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None

        payload = orjson.loads(_b64url_decode(payload_b64))
        if not isinstance(payload, dict):
            return None

        if int(payload.get("exp", 0)) < int(time.time()):
            return None

        return payload
    except Exception:  # noqa: BLE001 — any decode failure means "invalid"
        return None


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class LoginRequest(BaseModel):
    """Panel login request body."""

    email: str
    password: str


class LoginResponse(BaseModel):
    """Panel login response — returned after successful authentication."""

    access_token: str
    token_type: str = "bearer"
    user_id: int
    role: str
    name: str | None = None


class TokenPayload(BaseModel):
    """Validated JWT payload contents."""

    user_id: int
    role: str
    email: str
    exp: int
    iat: int
