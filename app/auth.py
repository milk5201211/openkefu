"""Password hashing and stateless access tokens.

Deliberately dependency-free: PBKDF2-HMAC-SHA256 from the standard library plus
an HMAC-signed token, so the project has no JWT library to keep patched.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

from . import config

_ITERATIONS = 120_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations)
    )
    return hmac.compare_digest(digest.hex(), digest_hex)


def load_secret(path: Path | None = None) -> bytes:
    """Read the signing key, creating one on first run."""
    path = path or config.SECRET_FILE
    if path.exists():
        data = path.read_bytes()
        if len(data) >= 32:
            return data
    config.ensure_dirs()
    secret = secrets.token_bytes(48)
    path.write_bytes(secret)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return secret


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign_token(payload: dict, secret: bytes, ttl: int | None = None) -> str:
    body = dict(payload)
    body["exp"] = int(time.time()) + (ttl or config.TOKEN_TTL)
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
    part = _b64e(raw)
    sig = hmac.new(secret, part.encode(), hashlib.sha256).digest()
    return f"{part}.{_b64e(sig)}"


def read_token(token: str, secret: bytes) -> dict | None:
    if not token or token.count(".") != 1:
        return None
    part, sig = token.split(".", 1)
    expected = _b64e(hmac.new(secret, part.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig):
        return None
    try:
        payload = json.loads(_b64d(part))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    return payload
