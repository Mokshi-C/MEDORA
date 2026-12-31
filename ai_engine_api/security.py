"""MEDORA / MediFlow AI — Security & Privacy Utilities.

Provides:
- AES-256-GCM authenticated field encryption/decryption (keys strictly from env).
- Argon2id password hashing & verification via ``argon2-cffi``.
- Safe error/path sanitization so internal Windows/Linux paths or model filenames
  never leak in API responses or logs.
- Lightweight in-memory sliding-window rate limiter middleware.
- Security response headers middleware.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Request
from fastapi.responses import JSONResponse

# Matches Windows drive paths (C:\...), POSIX paths (/content/...), and .joblib/.csv filenames.
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)*[^\\/:*?\"<>|\r\n]*")
_POSIX_PATH_RE = re.compile(r"/(?:home|root|content|Users|app|var|tmp)/[^\s\"',)]+")
_ARTIFACT_RE = re.compile(r"[\w.-]+\.(?:joblib|pkl|pickle|csv)", re.IGNORECASE)

_ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)


def sanitize_public_text(text: Optional[str]) -> Optional[str]:
    """Redact internal filesystem paths and model/dataset filenames from API text."""
    if not text:
        return text
    cleaned = _WIN_PATH_RE.sub("[internal-path]", str(text))
    cleaned = _POSIX_PATH_RE.sub("[internal-path]", cleaned)
    cleaned = _ARTIFACT_RE.sub("[protected-asset]", cleaned)
    return cleaned


# ---------------------------------------------------------------------------
# AES-256-GCM Authenticated Encryption (Data at Rest for Sensitive Patient Fields)
# ---------------------------------------------------------------------------

def _load_encryption_key() -> bytes:
    """Read 32-byte AES-256 key from MEDORA_ENCRYPTION_KEY (base64 or hex). Never hardcoded."""
    raw = os.environ.get("MEDORA_ENCRYPTION_KEY", "").strip()
    if not raw:
        raise RuntimeError(
            "MEDORA_ENCRYPTION_KEY environment variable is not set. "
            "Provide a base64-encoded 32-byte secret outside source code."
        )
    try:
        key = base64.b64decode(raw)
        if len(key) == 32:
            return key
    except Exception:
        pass
    try:
        key = bytes.fromhex(raw)
        if len(key) == 32:
            return key
    except Exception:
        pass
    raise ValueError("MEDORA_ENCRYPTION_KEY must decode to exactly 32 bytes (256 bits).")


def encrypt_sensitive_field(plaintext: str, associated_data: Optional[str] = None) -> str:
    """Encrypt a UTF-8 sensitive string using AES-256-GCM; returns base64(nonce || ciphertext)."""
    key = _load_encryption_key()
    nonce = os.urandom(12)  # 96-bit unique GCM nonce per encryption
    aad = associated_data.encode("utf-8") if associated_data else None
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return base64.b64encode(nonce + ct).decode("ascii")


def decrypt_sensitive_field(token: str, associated_data: Optional[str] = None) -> str:
    """Decrypt and authenticate an AES-256-GCM token created by ``encrypt_sensitive_field``."""
    key = _load_encryption_key()
    blob = base64.b64decode(token)
    if len(blob) < 13:
        raise ValueError("Invalid encrypted payload length.")
    nonce, ct = blob[:12], blob[12:]
    aad = associated_data.encode("utf-8") if associated_data else None
    pt = AESGCM(key).decrypt(nonce, ct, aad)
    return pt.decode("utf-8")


# ---------------------------------------------------------------------------
# Argon2id Password Hashing
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    """Hash a password using Argon2id."""
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    return _ph.hash(password)


def verify_password(password_hash: str, candidate: str) -> bool:
    """Verify a candidate password against an Argon2id hash in constant time."""
    try:
        return bool(_ph.verify(password_hash, candidate))
    except VerifyMismatchError:
        return False
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Optional API-Key Guard (enabled when AI_ENGINE_API_KEY is configured in env)
# ---------------------------------------------------------------------------

def verify_optional_api_key(request: Request) -> bool:
    """Enforce X-API-Key / Bearer token when AI_ENGINE_API_KEY env var is set."""
    expected = os.environ.get("AI_ENGINE_API_KEY", "").strip()
    if not expected:
        return True  # Local dev mode: allow frontend without secret key.
    provided = request.headers.get("x-api-key", "").strip()
    if not provided:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            provided = auth[7:].strip()
    if not provided:
        return False
    return hmac.compare_digest(
        hashlib.sha256(provided.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )


# ---------------------------------------------------------------------------
# Sliding-Window Rate Limiter
# ---------------------------------------------------------------------------

class SlidingWindowRateLimiter:
    """Simple per-IP rate limiter protecting inference & orchestration endpoints."""

    def __init__(self, max_requests_per_minute: int = 120) -> None:
        self.max_requests = max(10, int(max_requests_per_minute))
        self._lock = threading.Lock()
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)

    def allow(self, client_key: str) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            q = self._buckets[client_key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                return False
            q.append(now)
            return True


def security_headers_payload() -> Dict[str, str]:
    return {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Cache-Control": "no-store",
    }
