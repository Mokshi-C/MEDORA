"""MEDORA / MediFlow AI — Supabase JWT Authentication & Role-Based Access Control.

Implements strict Supabase Auth JWT verification using PyJWT + cryptography:
- HS256 verification via ``SUPABASE_JWT_SECRET`` (never hardcoded, never logged).
- RS256 / ES256 verification via ``SUPABASE_URL/auth/v1/.well-known/jwks.json``.
- Strict checks for signature, ``exp``, ``sub``, ``aud`` ("authenticated"), and ``iss``.
- Rejects ``alg="none"`` and any unsigned/malformed/expired token with HTTP 401.
- Never trusts client-supplied ``reviewer_id``, ``user_id``, ``role``, or user-writable
  Supabase ``user_metadata`` for authorization decisions.
- When PostgreSQL is configured, enriches/authorizes against ``public.users``
  (joined to ``public.hospitals`` for ``hospital_code``) and rejects inactive users (HTTP 403).

Roles (aligned with Member 2's existing ``public.users.role`` enum without altering schema):
  - ``ADMIN``             <- DB ``admin``
  - ``HOSPITAL_ADMIN``    <- DB ``hospital_staff`` / ``doctor`` (scoped strictly to own hospital)
  - ``DISPATCH_OPERATOR`` <- DB ``dispatcher`` / ``paramedic``
  - ``VIEWER``            <- DB ``viewer`` (default least privilege)
"""
from __future__ import annotations

import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

import jwt
from fastapi import Depends, HTTPException, Request, Response, WebSocket
from jwt import InvalidTokenError, PyJWKClient
from sqlalchemy import Engine, text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_ENV_FILE = PROJECT_ROOT / "backend" / ".env"

_ALLOWED_ALGS = ("HS256", "RS256", "ES256")
_ASYMMETRIC_ALGS = ("RS256", "ES256")
_GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
_GOOGLE_CLIENT_ID_RE = re.compile(r"^\d+-[a-z0-9_-]+\.apps\.googleusercontent\.com$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_MEDORA_JWT_ISSUER = "medora-api"
_MEDORA_JWT_AUDIENCE = "medora-web"
_GOOGLE_UUID_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
_LOCAL_UUID_NAMESPACE = uuid.UUID("8f14e45f-ceea-467a-a1d4-22c6a92f1e01")
SESSION_COOKIE_NAME = "medora_access_token"
_REQUIRED_AUTH_COLUMNS = ("password_hash", "google_sub", "avatar_url", "auth_provider", "last_login_at")


class Role(str, Enum):
    ADMIN = "ADMIN"
    HOSPITAL_ADMIN = "HOSPITAL_ADMIN"
    DISPATCH_OPERATOR = "DISPATCH_OPERATOR"
    VIEWER = "VIEWER"


_ROLE_ALIASES: Dict[str, Role] = {
    "admin": Role.ADMIN,
    "super_admin": Role.ADMIN,
    "hospital_admin": Role.HOSPITAL_ADMIN,
    "hospital_staff": Role.HOSPITAL_ADMIN,
    "doctor": Role.HOSPITAL_ADMIN,
    "dispatch_operator": Role.DISPATCH_OPERATOR,
    "dispatcher": Role.DISPATCH_OPERATOR,
    "paramedic": Role.DISPATCH_OPERATOR,
    "viewer": Role.VIEWER,
}


def map_role(raw_role: Optional[str]) -> Role:
    """Map DB or server-controlled app_metadata role strings to a strict Phase 10 Role."""
    if not raw_role:
        return Role.VIEWER
    return _ROLE_ALIASES.get(str(raw_role).strip().lower(), Role.VIEWER)


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: str
    email: Optional[str]
    full_name: Optional[str]
    role: Role
    hospital_code: Optional[str] = None
    hospital_id: Optional[str] = None
    avatar_url: Optional[str] = None
    auth_provider: str = "supabase"
    auth_source: str = "supabase_jwt"
    is_active: bool = True

    @property
    def reviewer_identity(self) -> str:
        """Authoritative reviewer identifier derived from the verified identity."""
        return self.email or self.user_id

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "email": self.email,
            "full_name": self.full_name,
            "role": self.role.value,
            "hospital_code": self.hospital_code,
            "avatar_url": self.avatar_url,
            "auth_provider": self.auth_provider,
            "auth_source": self.auth_source,
        }


def _read_backend_env(key: str) -> Optional[str]:
    """Read a key from process env first, then backend/.env (never prints values)."""
    val = os.environ.get(key)
    if val is not None and val.strip() != "":
        return val.strip()
    if BACKEND_ENV_FILE.is_file():
        for raw_line in BACKEND_ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith(f"{key}=") and not line.startswith("#"):
                parsed = line.split("=", 1)[1].strip().strip('"').strip("'")
                if parsed:
                    return parsed
    return None


@dataclass(frozen=True)
class AuthConfig:
    supabase_url: Optional[str]
    jwt_secret: Optional[str]
    jwt_issuer: Optional[str]
    jwt_audience: str
    auth_required: bool
    require_db_user: bool
    auth_mode: str
    google_client_id: Optional[str] = None
    jwt_secret_key: Optional[str] = None
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60
    cookie_secure: bool = False


def get_auth_config() -> AuthConfig:
    """Resolve current auth configuration from environment (safe for live & tests)."""
    supabase_url = _read_backend_env("SUPABASE_URL")
    if supabase_url:
        supabase_url = supabase_url.rstrip("/")
    jwt_secret = _read_backend_env("SUPABASE_JWT_SECRET")
    jwt_issuer = _read_backend_env("SUPABASE_JWT_ISSUER") or (
        f"{supabase_url}/auth/v1" if supabase_url else None
    )
    jwt_audience = _read_backend_env("SUPABASE_JWT_AUDIENCE") or "authenticated"
    require_db_user = (_read_backend_env("MEDORA_REQUIRE_DB_USER") or "").lower() in (
        "1",
        "true",
        "yes",
    )

    google_client_id = _read_backend_env("GOOGLE_CLIENT_ID")
    if google_client_id and not _GOOGLE_CLIENT_ID_RE.match(google_client_id):
        google_client_id = None
    jwt_secret_key = _read_backend_env("JWT_SECRET_KEY")
    if jwt_secret_key and (jwt_secret_key.startswith("<") or "generate-a-long" in jwt_secret_key.lower()):
        jwt_secret_key = None
    jwt_algorithm = (_read_backend_env("JWT_ALGORITHM") or "HS256").upper()
    if jwt_algorithm not in ("HS256", "HS384", "HS512"):
        jwt_algorithm = "HS256"
    try:
        jwt_expire_minutes = max(5, min(1440, int(_read_backend_env("JWT_ACCESS_TOKEN_EXPIRE_MINUTES") or "60")))
    except ValueError:
        jwt_expire_minutes = 60
    cookie_secure = (_read_backend_env("COOKIE_SECURE") or "").lower() in ("1", "true", "yes")

    explicit = (_read_backend_env("MEDORA_AUTH_REQUIRED") or "").lower()
    if explicit in ("1", "true", "yes"):
        auth_required = True
        auth_mode = "supabase_strict"
    elif explicit in ("0", "false", "no"):
        auth_required = False
        auth_mode = "dev_unauthenticated"
    elif jwt_secret or supabase_url or (google_client_id and jwt_secret_key):
        auth_required = True
        auth_mode = "supabase_auto"
    else:
        auth_required = False
        auth_mode = "unconfigured_local_dev"

    return AuthConfig(
        supabase_url=supabase_url,
        jwt_secret=jwt_secret,
        jwt_issuer=jwt_issuer,
        jwt_audience=jwt_audience,
        auth_required=auth_required,
        require_db_user=require_db_user,
        auth_mode=auth_mode,
        google_client_id=google_client_id,
        jwt_secret_key=jwt_secret_key,
        jwt_algorithm=jwt_algorithm,
        jwt_expire_minutes=jwt_expire_minutes,
        cookie_secure=cookie_secure,
    )


def public_auth_status() -> Dict[str, Any]:
    """Non-sensitive auth configuration summary for frontend discovery."""
    cfg = get_auth_config()
    return {
        "auth_required": cfg.auth_required,
        "auth_mode": cfg.auth_mode,
        "supabase_configured": bool(cfg.jwt_secret or cfg.supabase_url),
        "hs256_configured": bool(cfg.jwt_secret),
        "jwks_configured": bool(cfg.supabase_url),
        "issuer_enforced": bool(cfg.jwt_issuer),
        "local_auth_configured": bool(cfg.jwt_secret_key),
        "google_configured": bool(cfg.google_client_id and cfg.jwt_secret_key),
        "google_client_id": cfg.google_client_id,
    }


_jwk_lock = threading.Lock()
_jwk_clients: Dict[str, PyJWKClient] = {}


def _get_jwk_client(supabase_url: str) -> PyJWKClient:
    jwks_url = f"{supabase_url.rstrip('/')}/auth/v1/.well-known/jwks.json"
    with _jwk_lock:
        client = _jwk_clients.get(jwks_url)
        if client is None:
            client = PyJWKClient(jwks_url, cache_keys=True, lifespan=300)
            _jwk_clients[jwks_url] = client
        return client


def _unauthorized(detail: str = "Authentication required.") -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden(detail: str = "You do not have permission to perform this action.") -> HTTPException:
    return HTTPException(status_code=403, detail=detail)


def decode_supabase_jwt(token: str, cfg: Optional[AuthConfig] = None) -> Dict[str, Any]:
    """Cryptographically verify a Supabase Auth JWT and return its validated claims.

    Raises HTTPException(401) for any missing, malformed, unsigned, invalid-signature,
    wrong-issuer, wrong-audience, or expired token.
    """
    if not token or not isinstance(token, str) or token.count(".") != 2:
        raise _unauthorized("Invalid authentication token.")

    cfg = cfg or get_auth_config()
    if not cfg.jwt_secret and not cfg.supabase_url:
        raise HTTPException(
            status_code=503,
            detail="Authentication service is not configured on the server.",
        )

    try:
        header = jwt.get_unverified_header(token)
    except InvalidTokenError:
        raise _unauthorized("Invalid authentication token.")

    alg = str(header.get("alg") or "")
    if alg not in _ALLOWED_ALGS:
        raise _unauthorized("Unsupported authentication token algorithm.")

    decode_kwargs: Dict[str, Any] = {
        "algorithms": [alg],
        "audience": cfg.jwt_audience,
        "options": {
            "require": ["exp", "sub"],
            "verify_signature": True,
            "verify_exp": True,
            "verify_aud": True,
            "verify_iss": bool(cfg.jwt_issuer),
        },
    }
    if cfg.jwt_issuer:
        decode_kwargs["issuer"] = cfg.jwt_issuer

    try:
        if alg == "HS256":
            if not cfg.jwt_secret:
                raise _unauthorized("Invalid authentication token.")
            claims = jwt.decode(token, cfg.jwt_secret, **decode_kwargs)
        elif alg in _ASYMMETRIC_ALGS:
            if not cfg.supabase_url:
                raise _unauthorized("Invalid authentication token.")
            jwk_client = _get_jwk_client(cfg.supabase_url)
            signing_key = jwk_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(token, signing_key.key, **decode_kwargs)
        else:
            raise _unauthorized("Unsupported authentication token algorithm.")
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Session expired. Please sign in again.")
    except InvalidTokenError:
        raise _unauthorized("Invalid authentication token.")
    except HTTPException:
        raise
    except Exception:
        raise _unauthorized("Authentication verification failed.")

    if not claims.get("sub"):
        raise _unauthorized("Invalid authentication token.")
    return claims


_engine_provider: Optional[Callable[[], Optional[Engine]]] = None
_user_cache_lock = threading.Lock()
_user_cache_by_sub: Dict[str, Tuple[float, Any]] = {}
_user_cache_by_id: Dict[str, Tuple[float, Any]] = {}
_USER_CACHE_TTL_SEC = float(os.environ.get("MEDORA_USER_CACHE_TTL_SECONDS", "30"))


def invalidate_user_cache(user_id: Optional[str] = None) -> None:
    """Immediately drop cached DB user rows after any role/status update."""
    with _user_cache_lock:
        if user_id is None:
            _user_cache_by_sub.clear()
            _user_cache_by_id.clear()
        else:
            _user_cache_by_id.pop(str(user_id), None)
            _user_cache_by_sub.clear()


def configure_user_db_engine(provider: Callable[[], Optional[Engine]]) -> None:
    """Register the SQLAlchemy Engine provider used for authoritative public.users lookups."""
    global _engine_provider
    _engine_provider = provider


def _lookup_db_user(sub: str) -> Optional[Tuple[str, Optional[str], Optional[str], Role, Optional[str], Optional[str], bool]]:
    """Query public.users by auth_user_id with short TTL cache (invalidated on role/status edits)."""
    if _engine_provider is None:
        return None
    engine = _engine_provider()
    if engine is None:
        return None
    try:
        sub_uuid = str(uuid.UUID(sub))
    except ValueError:
        return None

    if _USER_CACHE_TTL_SEC > 0:
        now_m = time.monotonic()
        with _user_cache_lock:
            cached = _user_cache_by_sub.get(sub_uuid)
            if cached is not None and (now_m - cached[0]) <= _USER_CACHE_TTL_SEC:
                return cached[1]

    sql = text(
        """
        SELECT
            u.id::text AS id,
            u.email AS email,
            u.full_name AS full_name,
            u.role::text AS role,
            u.is_active AS is_active,
            u.hospital_id::text AS hospital_id,
            h.code AS hospital_code
        FROM public.users u
        LEFT JOIN public.hospitals h ON h.id = u.hospital_id
        WHERE u.auth_user_id = CAST(:sub AS uuid)
        LIMIT 1
        """
    )
    try:
        with engine.connect() as conn:
            row = conn.execute(sql, {"sub": sub_uuid}).mappings().first()
    except Exception:
        return None
    result = (
        (
            str(row["id"]),
            row["email"],
            row["full_name"],
            map_role(row["role"]),
            str(row["hospital_id"]) if row["hospital_id"] else None,
            str(row["hospital_code"]).upper() if row["hospital_code"] else None,
            bool(row["is_active"]),
        )
        if row
        else None
    )
    if _USER_CACHE_TTL_SEC > 0:
        with _user_cache_lock:
            _user_cache_by_sub[sub_uuid] = (time.monotonic(), result)
    return result


def _user_from_claims(claims: Dict[str, Any], cfg: AuthConfig) -> AuthenticatedUser:
    sub = str(claims["sub"])
    db_row = _lookup_db_user(sub)
    if db_row is not None:
        _uid, db_email, db_name, db_role, db_hid, db_hcode, is_active = db_row
        if not is_active:
            raise _forbidden("Account is deactivated. Contact an administrator.")
        return AuthenticatedUser(
            user_id=sub,
            email=db_email or (str(claims["email"]) if claims.get("email") else None),
            full_name=db_name,
            role=db_role,
            hospital_id=db_hid,
            hospital_code=db_hcode,
            auth_source="supabase_jwt+db_user",
            is_active=True,
        )

    if cfg.require_db_user:
        raise _forbidden("Account is not provisioned for MEDORA access.")

    # Only trust server-controlled app_metadata (NEVER user-writable user_metadata!).
    app_meta = claims.get("app_metadata")
    if not isinstance(app_meta, dict):
        app_meta = {}
    role_val = app_meta.get("role")
    hcode = app_meta.get("hospital_code") or app_meta.get("hospital_id")
    user_meta = claims.get("user_metadata")
    full_name = None
    if isinstance(user_meta, dict):
        full_name = user_meta.get("full_name") or user_meta.get("name")

    return AuthenticatedUser(
        user_id=sub,
        email=str(claims["email"]) if claims.get("email") else None,
        full_name=str(full_name) if full_name else None,
        role=map_role(role_val),
        hospital_code=str(hcode).strip().upper() if hcode else None,
        auth_source="supabase_jwt",
        is_active=True,
    )


def _extract_bearer_token(request: Request) -> Optional[str]:
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        return token or None
    cookie_tok = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    return cookie_tok or None


# ---------------------------------------------------------------------------
# Google Identity Services Verification & MEDORA Application JWTs
# ---------------------------------------------------------------------------

def verify_google_id_token(credential: str, cfg: Optional[AuthConfig] = None) -> Dict[str, Any]:
    """Verify a Google Identity Services ID token using the official google-auth library.

    Checks cryptographic RS256 signature, issuer, audience == GOOGLE_CLIENT_ID,
    expiration, and email_verified == True. Rejects plain user IDs or invalid tokens.
    """
    if not credential or not isinstance(credential, str) or credential.count(".") != 2:
        raise _unauthorized("Invalid Google credential.")
    cfg = cfg or get_auth_config()
    if not cfg.google_client_id:
        raise HTTPException(
            status_code=503,
            detail="Google Sign-In is not configured on the server.",
        )

    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token

        idinfo = google_id_token.verify_oauth2_token(
            credential,
            google_requests.Request(),
            audience=cfg.google_client_id,
        )
    except ValueError as exc:
        msg = str(exc).lower()
        if "expired" in msg:
            raise _unauthorized("Google sign-in token expired. Please try again.")
        if "audience" in msg:
            raise _unauthorized("Invalid Google token audience.")
        raise _unauthorized("Invalid Google sign-in token.")
    except HTTPException:
        raise
    except Exception as exc:
        print(f"Google verification error: {type(exc).__name__}: {exc}")
        raise _unauthorized("Google token verification failed.")

    iss = str(idinfo.get("iss") or "")
    if iss not in _GOOGLE_ISSUERS:
        raise _unauthorized("Invalid Google token issuer.")
    sub = str(idinfo.get("sub") or "").strip()
    email = str(idinfo.get("email") or "").strip().lower()
    if not sub or not email:
        raise _unauthorized("Google token missing required identity claims.")
    if idinfo.get("email_verified") is not True:
        raise _unauthorized("Google account email must be verified.")

    return {
        "sub": sub,
        "email": email,
        "name": str(idinfo.get("name") or email.split("@")[0]).strip()[:150],
        "picture": str(idinfo.get("picture") or "").strip()[:512] or None,
    }


def _ensure_auth_columns(conn: Any) -> None:
    """Verify additive auth migration columns exist before querying/updating public.users."""
    col_check = conn.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'users' "
            "AND column_name IN ('password_hash', 'google_sub', 'avatar_url', 'auth_provider', 'last_login_at')"
        )
    ).scalar_one()
    if int(col_check) < len(_REQUIRED_AUTH_COLUMNS):
        raise HTTPException(
            status_code=503,
            detail="Authentication database migration (a3e8c1f40b21) has not been applied yet.",
        )


def validate_email_address(raw_email: str) -> str:
    email = str(raw_email or "").strip().lower()
    if not email or len(email) > 255 or not _EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="Please enter a valid email address.")
    return email


def validate_password_strength(password: str) -> str:
    if not password or len(password) < 8:
        raise HTTPException(status_code=422, detail="Password must be at least 8 characters.")
    if len(password) > 128:
        raise HTTPException(status_code=422, detail="Password must be 128 characters or fewer.")
    if not any(c.isupper() for c in password):
        raise HTTPException(status_code=422, detail="Password must include at least one uppercase letter.")
    if not any(c.islower() for c in password):
        raise HTTPException(status_code=422, detail="Password must include at least one lowercase letter.")
    if not any(c.isdigit() for c in password):
        raise HTTPException(status_code=422, detail="Password must include at least one number.")
    return password


def register_local_user(full_name: str, email: str, password: str) -> AuthenticatedUser:
    """Create a new local email/password user in public.users with Argon2id hash & VIEWER role."""
    from ai_engine_api.security import hash_password

    clean_name = str(full_name or "").strip()[:150]
    if len(clean_name) < 2:
        raise HTTPException(status_code=422, detail="Full name must be at least 2 characters.")
    clean_email = validate_email_address(email)
    validate_password_strength(password)
    pw_hash = hash_password(password)

    if _engine_provider is None:
        raise HTTPException(status_code=503, detail="Database service is unavailable.")
    engine = _engine_provider()
    if engine is None:
        raise HTTPException(status_code=503, detail="Database service is unavailable.")

    now_utc = datetime.now(timezone.utc)
    det_auth_uuid = str(uuid.uuid5(_LOCAL_UUID_NAMESPACE, f"local:{clean_email}"))

    try:
        with engine.begin() as conn:
            _ensure_auth_columns(conn)
            dup = conn.execute(
                text("SELECT id::text AS id FROM public.users WHERE lower(email) = lower(:email) LIMIT 1"),
                {"email": clean_email},
            ).mappings().first()
            if dup is not None:
                raise HTTPException(
                    status_code=409,
                    detail="An account with this email already exists.",
                )

            new_row = conn.execute(
                text(
                    """
                    INSERT INTO public.users
                        (id, auth_user_id, email, full_name, role, is_active,
                         password_hash, auth_provider, last_login_at, created_at, updated_at)
                    VALUES
                        (gen_random_uuid(), CAST(:auth_uid AS uuid), :email, :name, 'viewer', true,
                         :pw_hash, 'local', :now, :now, :now)
                    RETURNING id::text AS id, email, full_name, role::text AS role, avatar_url, auth_provider
                    """
                ),
                {
                    "auth_uid": det_auth_uuid,
                    "email": clean_email,
                    "name": clean_name,
                    "pw_hash": pw_hash,
                    "now": now_utc,
                },
            ).mappings().one()
            return AuthenticatedUser(
                user_id=str(new_row["id"]),
                email=str(new_row["email"]),
                full_name=str(new_row["full_name"]),
                role=Role.VIEWER,
                hospital_id=None,
                hospital_code=None,
                avatar_url=new_row["avatar_url"],
                auth_provider="local",
                auth_source="local_jwt+db_user",
                is_active=True,
            )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Unable to access user records right now. Please try again.",
        )


def authenticate_local_user(email: str, password: str) -> AuthenticatedUser:
    """Verify email/password against Argon2id password_hash in public.users."""
    from ai_engine_api.security import verify_password

    clean_email = validate_email_address(email)
    if not password:
        raise _unauthorized("Incorrect email or password.")

    if _engine_provider is None:
        raise HTTPException(status_code=503, detail="Database service is unavailable.")
    engine = _engine_provider()
    if engine is None:
        raise HTTPException(status_code=503, detail="Database service is unavailable.")

    now_utc = datetime.now(timezone.utc)
    try:
        with engine.begin() as conn:
            _ensure_auth_columns(conn)
            row = conn.execute(
                text(
                    """
                    SELECT u.id::text AS id, u.email, u.full_name, u.role::text AS role,
                           u.is_active, u.hospital_id::text AS hospital_id, h.code AS hospital_code,
                           u.password_hash, u.avatar_url, u.auth_provider
                    FROM public.users u
                    LEFT JOIN public.hospitals h ON h.id = u.hospital_id
                    WHERE lower(u.email) = lower(:email)
                    LIMIT 1
                    """
                ),
                {"email": clean_email},
            ).mappings().first()

            if row is None or not row["password_hash"]:
                raise _unauthorized("Incorrect email or password.")
            if not verify_password(str(row["password_hash"]), password):
                raise _unauthorized("Incorrect email or password.")
            if not bool(row["is_active"]):
                raise _forbidden("Account is deactivated. Contact an administrator.")

            conn.execute(
                text(
                    """
                    UPDATE public.users
                    SET last_login_at = :now,
                        updated_at = :now
                    WHERE id = CAST(:uid AS uuid)
                    """
                ),
                {"now": now_utc, "uid": str(row["id"])},
            )
            return AuthenticatedUser(
                user_id=str(row["id"]),
                email=str(row["email"]),
                full_name=str(row["full_name"]),
                role=map_role(row["role"]),
                hospital_id=str(row["hospital_id"]) if row["hospital_id"] else None,
                hospital_code=str(row["hospital_code"]).upper() if row["hospital_code"] else None,
                avatar_url=row["avatar_url"],
                auth_provider=str(row["auth_provider"] or "local"),
                auth_source="local_jwt+db_user",
                is_active=True,
            )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Unable to access user records right now. Please try again.",
        )


def upsert_google_user(google_claims: Dict[str, Any]) -> AuthenticatedUser:
    """Find or create a Google user in public.users using the existing SQLAlchemy engine.

    Security invariants:
      - Uses verified Google `sub` as unique external identity.
      - New accounts ALWAYS receive least-privilege `viewer` role (never `admin`).
      - Existing accounts keep their DB role; deactivated accounts are rejected (HTTP 403).
      - Conflicts where an email is already bound to a different google_sub return HTTP 409.
    """
    if _engine_provider is None:
        raise HTTPException(status_code=503, detail="Database service is unavailable.")
    engine = _engine_provider()
    if engine is None:
        raise HTTPException(status_code=503, detail="Database service is unavailable.")

    google_sub = google_claims["sub"]
    email = google_claims["email"]
    full_name = google_claims["name"]
    avatar_url = google_claims["picture"]
    now_utc = datetime.now(timezone.utc)
    det_auth_uuid = str(uuid.uuid5(_GOOGLE_UUID_NAMESPACE, f"google:{google_sub}"))

    try:
        with engine.begin() as conn:
            _ensure_auth_columns(conn)

            existing = conn.execute(
                text(
                    """
                    SELECT u.id::text AS id, u.email, u.full_name, u.role::text AS role,
                           u.is_active, u.hospital_id::text AS hospital_id, h.code AS hospital_code,
                           u.google_sub, u.avatar_url, u.auth_provider
                    FROM public.users u
                    LEFT JOIN public.hospitals h ON h.id = u.hospital_id
                    WHERE u.google_sub = :gsub
                    LIMIT 1
                    """
                ),
                {"gsub": google_sub},
            ).mappings().first()

            if existing is None:
                existing = conn.execute(
                    text(
                        """
                        SELECT u.id::text AS id, u.email, u.full_name, u.role::text AS role,
                               u.is_active, u.hospital_id::text AS hospital_id, h.code AS hospital_code,
                               u.google_sub, u.avatar_url, u.auth_provider
                        FROM public.users u
                        LEFT JOIN public.hospitals h ON h.id = u.hospital_id
                        WHERE lower(u.email) = lower(:email)
                        LIMIT 1
                        """
                    ),
                    {"email": email},
                ).mappings().first()
                if existing is not None and existing["google_sub"] and existing["google_sub"] != google_sub:
                    raise HTTPException(
                        status_code=409,
                        detail="This email is already linked to a different Google account.",
                    )

            if existing is not None:
                if not bool(existing["is_active"]):
                    raise _forbidden("Account is deactivated. Contact an administrator.")
                conn.execute(
                    text(
                        """
                        UPDATE public.users
                        SET google_sub = :gsub,
                            full_name = :name,
                            avatar_url = :avatar,
                            last_login_at = :now,
                            updated_at = :now
                        WHERE id = CAST(:uid AS uuid)
                        """
                    ),
                    {
                        "gsub": google_sub,
                        "name": full_name,
                        "avatar": avatar_url,
                        "now": now_utc,
                        "uid": str(existing["id"]),
                    },
                )
                return AuthenticatedUser(
                    user_id=str(existing["id"]),
                    email=str(existing["email"]),
                    full_name=full_name,
                    role=map_role(existing["role"]),
                    hospital_id=str(existing["hospital_id"]) if existing["hospital_id"] else None,
                    hospital_code=str(existing["hospital_code"]).upper() if existing["hospital_code"] else None,
                    avatar_url=avatar_url,
                    auth_provider="google",
                    auth_source="google_jwt+db_user",
                    is_active=True,
                )

            # Brand-new Google user -> strictly least-privilege VIEWER role.
            new_row = conn.execute(
                text(
                    """
                    INSERT INTO public.users
                        (id, auth_user_id, email, full_name, role, is_active,
                         google_sub, avatar_url, auth_provider, last_login_at, created_at, updated_at)
                    VALUES
                        (gen_random_uuid(), CAST(:auth_uid AS uuid), :email, :name, 'viewer', true,
                         :gsub, :avatar, 'google', :now, :now, :now)
                    RETURNING id::text AS id, email, full_name, role::text AS role, avatar_url, auth_provider
                    """
                ),
                {
                    "auth_uid": det_auth_uuid,
                    "email": email,
                    "name": full_name,
                    "gsub": google_sub,
                    "avatar": avatar_url,
                    "now": now_utc,
                },
            ).mappings().one()
            return AuthenticatedUser(
                user_id=str(new_row["id"]),
                email=str(new_row["email"]),
                full_name=str(new_row["full_name"]),
                role=Role.VIEWER,
                hospital_id=None,
                hospital_code=None,
                avatar_url=new_row["avatar_url"],
                auth_provider="google",
                auth_source="google_jwt+db_user",
                is_active=True,
            )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Unable to access user records right now. Please try again.",
        )


def create_medora_access_token(user: AuthenticatedUser, cfg: Optional[AuthConfig] = None) -> Tuple[str, int]:
    """Sign a short-lived MEDORA application JWT using JWT_SECRET_KEY."""
    cfg = cfg or get_auth_config()
    if not cfg.jwt_secret_key:
        raise HTTPException(
            status_code=503,
            detail="Application JWT signing is not configured on the server.",
        )
    now = datetime.now(timezone.utc)
    expires_in = cfg.jwt_expire_minutes * 60
    exp = now + timedelta(seconds=expires_in)
    payload: Dict[str, Any] = {
        "sub": user.user_id,
        "iss": _MEDORA_JWT_ISSUER,
        "aud": _MEDORA_JWT_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "email": user.email,
        "full_name": user.full_name,
        "avatar_url": user.avatar_url,
        "role": user.role.value,
        "hospital_code": user.hospital_code,
        "auth_provider": user.auth_provider,
    }
    token = jwt.encode(payload, cfg.jwt_secret_key, algorithm=cfg.jwt_algorithm)
    return token, expires_in


_VALID_DB_ROLES = frozenset({"admin", "dispatcher", "hospital_staff", "doctor", "paramedic", "viewer"})


def _get_required_db_engine() -> Engine:
    if _engine_provider is None:
        raise HTTPException(status_code=503, detail="Database service is unavailable.")
    engine = _engine_provider()
    if engine is None:
        raise HTTPException(status_code=503, detail="Database service is unavailable.")
    return engine


def list_db_users(
    *,
    search: Optional[str] = None,
    role_filter: Optional[str] = None,
    is_active_filter: Optional[bool] = None,
    limit: int = 100,
    offset: int = 0,
) -> Dict[str, Any]:
    """List real registered users from public.users (never returns password_hash)."""
    engine = _get_required_db_engine()
    where_clauses: List[str] = []
    params: Dict[str, Any] = {"lim": max(1, min(500, limit)), "off": max(0, offset)}

    if search and search.strip():
        where_clauses.append("(lower(u.email) LIKE :q OR lower(u.full_name) LIKE :q)")
        params["q"] = f"%{search.strip().lower()}%"
    if role_filter and role_filter.strip() and role_filter.strip().upper() != "ALL":
        rf = role_filter.strip().lower()
        if rf not in _VALID_DB_ROLES:
            raise HTTPException(status_code=422, detail=f"Invalid role filter '{role_filter}'.")
        where_clauses.append("u.role::text = :rf")
        params["rf"] = rf
    if is_active_filter is not None:
        where_clauses.append("u.is_active = :ia")
        params["ia"] = bool(is_active_filter)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    try:
        with engine.connect() as conn:
            total = conn.execute(
                text(f"SELECT COUNT(*) FROM public.users u {where_sql}"),
                params,
            ).scalar_one()
            rows = conn.execute(
                text(
                    f"""
                    SELECT
                        u.id::text AS id,
                        u.email,
                        u.full_name,
                        u.role::text AS role,
                        u.is_active,
                        u.avatar_url,
                        u.auth_provider,
                        h.code AS hospital_code,
                        u.created_at,
                        u.updated_at,
                        u.last_login_at
                    FROM public.users u
                    LEFT JOIN public.hospitals h ON h.id = u.hospital_id
                    {where_sql}
                    ORDER BY u.last_login_at DESC NULLS LAST, u.created_at DESC
                    LIMIT :lim OFFSET :off
                    """
                ),
                params,
            ).mappings().all()
            summary_rows = conn.execute(
                text(
                    """
                    SELECT
                        COUNT(*) AS total_users,
                        COUNT(*) FILTER (WHERE is_active = true) AS active_users,
                        COUNT(*) FILTER (WHERE is_active = false) AS inactive_users,
                        COUNT(*) FILTER (WHERE role::text = 'admin') AS admin_count,
                        COUNT(*) FILTER (WHERE role::text = 'viewer') AS viewer_count
                    FROM public.users
                    """
                )
            ).mappings().one()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="Unable to load user list right now.")

    items = [
        {
            "id": str(r["id"]),
            "email": str(r["email"]),
            "full_name": str(r["full_name"]),
            "db_role": str(r["role"]).upper(),
            "role": map_role(r["role"]).value,
            "is_active": bool(r["is_active"]),
            "avatar_url": r["avatar_url"],
            "auth_provider": str(r["auth_provider"] or "supabase"),
            "hospital_code": str(r["hospital_code"]).upper() if r["hospital_code"] else None,
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            "last_login_at": r["last_login_at"].isoformat() if r["last_login_at"] else None,
        }
        for r in rows
    ]
    return {
        "items": items,
        "total": int(total),
        "limit": params["lim"],
        "offset": params["off"],
        "summary": {k: int(v) for k, v in dict(summary_rows).items()},
    }


def admin_update_user_role(
    *,
    target_user_id: str,
    new_role: str,
    actor: AuthenticatedUser,
    hospital_code: Optional[str] = None,
) -> Dict[str, Any]:
    """Update a user's DB role (ADMIN only; prevents self-role change)."""
    if actor.role != Role.ADMIN:
        raise _forbidden("Administrator privileges are required.")
    clean_target = str(target_user_id or "").strip()
    if clean_target == actor.user_id:
        raise _forbidden("You cannot change your own role.")
    try:
        target_uuid = str(uuid.UUID(clean_target))
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid user ID format.")

    role_norm = str(new_role or "").strip().lower()
    if role_norm not in _VALID_DB_ROLES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid role '{new_role}'. Allowed: {sorted(r.upper() for r in _VALID_DB_ROLES)}",
        )

    engine = _get_required_db_engine()
    now_utc = datetime.now(timezone.utc)
    try:
        with engine.begin() as conn:
            existing = conn.execute(
                text("SELECT id::text AS id, role::text AS role FROM public.users WHERE id = CAST(:uid AS uuid) LIMIT 1"),
                {"uid": target_uuid},
            ).mappings().first()
            if existing is None:
                raise HTTPException(status_code=404, detail="User not found.")

            resolved_hospital_id: Optional[str] = None
            clean_hcode = (hospital_code or "").strip().upper() or None
            if clean_hcode:
                h_row = conn.execute(
                    text("SELECT id::text AS id FROM public.hospitals WHERE upper(code) = :code LIMIT 1"),
                    {"code": clean_hcode},
                ).mappings().first()
                if h_row is None:
                    raise HTTPException(status_code=404, detail=f"Hospital '{clean_hcode}' not found.")
                resolved_hospital_id = str(h_row["id"])

            if hospital_code is not None:
                conn.execute(
                    text(
                        """
                        UPDATE public.users
                        SET role = :role,
                            hospital_id = CASE WHEN :hid IS NULL THEN NULL ELSE CAST(:hid AS uuid) END,
                            updated_at = :now
                        WHERE id = CAST(:uid AS uuid)
                        """
                    ),
                    {"role": role_norm, "hid": resolved_hospital_id, "now": now_utc, "uid": target_uuid},
                )
            else:
                conn.execute(
                    text("UPDATE public.users SET role = :role, updated_at = :now WHERE id = CAST(:uid AS uuid)"),
                    {"role": role_norm, "now": now_utc, "uid": target_uuid},
                )

            updated = conn.execute(
                text(
                    """
                    SELECT u.id::text AS id, u.email, u.full_name, u.role::text AS role,
                           u.is_active, u.avatar_url, u.auth_provider,
                           h.code AS hospital_code, u.updated_at, u.last_login_at
                    FROM public.users u
                    LEFT JOIN public.hospitals h ON h.id = u.hospital_id
                    WHERE u.id = CAST(:uid AS uuid)
                    LIMIT 1
                    """
                ),
                {"uid": target_uuid},
            ).mappings().one()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="Unable to update user role right now.")

    invalidate_user_cache(target_uuid)
    return {
        "id": str(updated["id"]),
        "email": str(updated["email"]),
        "full_name": str(updated["full_name"]),
        "previous_db_role": str(existing["role"]).upper(),
        "db_role": str(updated["role"]).upper(),
        "role": map_role(updated["role"]).value,
        "is_active": bool(updated["is_active"]),
        "hospital_code": str(updated["hospital_code"]).upper() if updated["hospital_code"] else None,
        "updated_at": updated["updated_at"].isoformat() if updated["updated_at"] else None,
    }


def admin_update_user_status(
    *,
    target_user_id: str,
    is_active: bool,
    actor: AuthenticatedUser,
) -> Dict[str, Any]:
    """Activate or deactivate a user account (ADMIN only; prevents self-deactivation)."""
    if actor.role != Role.ADMIN:
        raise _forbidden("Administrator privileges are required.")
    clean_target = str(target_user_id or "").strip()
    if clean_target == actor.user_id and not is_active:
        raise _forbidden("You cannot deactivate your own account.")
    try:
        target_uuid = str(uuid.UUID(clean_target))
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid user ID format.")

    engine = _get_required_db_engine()
    now_utc = datetime.now(timezone.utc)
    try:
        with engine.begin() as conn:
            updated = conn.execute(
                text(
                    """
                    UPDATE public.users
                    SET is_active = :ia, updated_at = :now
                    WHERE id = CAST(:uid AS uuid)
                    RETURNING id::text AS id, email, full_name, role::text AS role, is_active, updated_at
                    """
                ),
                {"ia": bool(is_active), "now": now_utc, "uid": target_uuid},
            ).mappings().first()
            if updated is None:
                raise HTTPException(status_code=404, detail="User not found.")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="Unable to update account status right now.")

    invalidate_user_cache(target_uuid)
    return {
        "id": str(updated["id"]),
        "email": str(updated["email"]),
        "full_name": str(updated["full_name"]),
        "db_role": str(updated["role"]).upper(),
        "role": map_role(updated["role"]).value,
        "is_active": bool(updated["is_active"]),
        "updated_at": updated["updated_at"].isoformat() if updated["updated_at"] else None,
    }


def _lookup_db_user_by_id(user_id: str) -> Optional[Tuple[str, Optional[str], Optional[str], Role, Optional[str], Optional[str], bool, Optional[str], Optional[str]]]:
    """Refresh live role & is_active for a MEDORA JWT subject with short TTL cache."""
    if _engine_provider is None:
        return None
    engine = _engine_provider()
    if engine is None:
        return None
    try:
        uid = str(uuid.UUID(user_id))
    except ValueError:
        return None

    if _USER_CACHE_TTL_SEC > 0:
        now_m = time.monotonic()
        with _user_cache_lock:
            cached = _user_cache_by_id.get(uid)
            if cached is not None and (now_m - cached[0]) <= _USER_CACHE_TTL_SEC:
                return cached[1]

    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT u.id::text AS id, u.email, u.full_name, u.role::text AS role,
                           u.is_active, u.hospital_id::text AS hospital_id, h.code AS hospital_code,
                           u.avatar_url, u.auth_provider
                    FROM public.users u
                    LEFT JOIN public.hospitals h ON h.id = u.hospital_id
                    WHERE u.id = CAST(:uid AS uuid)
                    LIMIT 1
                    """
                ),
                {"uid": uid},
            ).mappings().first()
    except Exception:
        return None
    result = (
        (
            str(row["id"]),
            row["email"],
            row["full_name"],
            map_role(row["role"]),
            str(row["hospital_id"]) if row["hospital_id"] else None,
            str(row["hospital_code"]).upper() if row["hospital_code"] else None,
            bool(row["is_active"]),
            row["avatar_url"],
            row["auth_provider"],
        )
        if row
        else None
    )
    if _USER_CACHE_TTL_SEC > 0:
        with _user_cache_lock:
            _user_cache_by_id[uid] = (time.monotonic(), result)
    return result


def decode_medora_jwt(token: str, cfg: Optional[AuthConfig] = None) -> AuthenticatedUser:
    """Verify a MEDORA-issued application JWT and return the authenticated user."""
    cfg = cfg or get_auth_config()
    if not cfg.jwt_secret_key:
        raise _unauthorized("Invalid authentication token.")
    try:
        header = jwt.get_unverified_header(token)
        alg = str(header.get("alg") or "")
        if alg != cfg.jwt_algorithm or alg.lower() == "none":
            raise _unauthorized("Unsupported authentication token algorithm.")
        claims = jwt.decode(
            token,
            cfg.jwt_secret_key,
            algorithms=[cfg.jwt_algorithm],
            issuer=_MEDORA_JWT_ISSUER,
            audience=_MEDORA_JWT_AUDIENCE,
            options={"require": ["exp", "sub", "iss", "aud"], "verify_signature": True},
        )
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Session expired. Please sign in again.")
    except HTTPException:
        raise
    except InvalidTokenError:
        raise _unauthorized("Invalid authentication token.")

    sub = str(claims["sub"])
    live_row = _lookup_db_user_by_id(sub)
    if live_row is not None:
        _uid, db_email, db_name, db_role, db_hid, db_hcode, is_active, db_avatar, db_prov = live_row
        if not is_active:
            raise _forbidden("Account is deactivated. Contact an administrator.")
        return AuthenticatedUser(
            user_id=sub,
            email=db_email or (str(claims["email"]) if claims.get("email") else None),
            full_name=db_name or (str(claims["full_name"]) if claims.get("full_name") else None),
            role=db_role,
            hospital_id=db_hid,
            hospital_code=db_hcode,
            avatar_url=db_avatar or (str(claims["avatar_url"]) if claims.get("avatar_url") else None),
            auth_provider=str(db_prov or claims.get("auth_provider") or "google"),
            auth_source="medora_jwt+db_user",
            is_active=True,
        )

    return AuthenticatedUser(
        user_id=sub,
        email=str(claims["email"]) if claims.get("email") else None,
        full_name=str(claims["full_name"]) if claims.get("full_name") else None,
        role=map_role(claims.get("role")),
        hospital_code=str(claims["hospital_code"]).upper() if claims.get("hospital_code") else None,
        avatar_url=str(claims["avatar_url"]) if claims.get("avatar_url") else None,
        auth_provider=str(claims.get("auth_provider") or "google"),
        auth_source="medora_jwt",
        is_active=True,
    )


def _authenticate_token(token: str, cfg: AuthConfig) -> AuthenticatedUser:
    """Route verified JWT decoding between MEDORA app JWTs and Supabase JWTs."""
    try:
        unverified_claims = jwt.decode(token, options={"verify_signature": False, "verify_exp": False})
    except InvalidTokenError:
        raise _unauthorized("Invalid authentication token.")
    if isinstance(unverified_claims, dict) and unverified_claims.get("iss") == _MEDORA_JWT_ISSUER:
        return decode_medora_jwt(token, cfg)
    claims = decode_supabase_jwt(token, cfg)
    return _user_from_claims(claims, cfg)


def set_session_cookie(response: Response, token: str, expires_in: int, cfg: AuthConfig) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=expires_in,
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response, cfg: AuthConfig) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="lax",
    )


def _local_dev_user() -> AuthenticatedUser:
    """Explicit local-dev-only fallback when auth is disabled / unconfigured."""
    return AuthenticatedUser(
        user_id="local-dev",
        email="local-dev@medora.local",
        full_name="Local Dev Mode",
        role=Role.ADMIN,
        hospital_code=None,
        auth_source="local_dev_unauthenticated",
        is_active=True,
    )


def get_current_user(request: Request) -> AuthenticatedUser:
    """FastAPI dependency returning the verified caller or raising HTTP 401/403."""
    cfg = get_auth_config()
    if not cfg.auth_required:
        token = _extract_bearer_token(request)
        if not token:
            return _local_dev_user()
        return _authenticate_token(token, cfg)

    token = _extract_bearer_token(request)
    if not token:
        raise _unauthorized("Authentication required.")
    return _authenticate_token(token, cfg)


def require_roles(*allowed_roles: Role) -> Callable[[AuthenticatedUser], AuthenticatedUser]:
    """Build a FastAPI dependency enforcing role membership (HTTP 403 on denial)."""
    allowed_set = frozenset(allowed_roles)

    def _checker(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
        if user.role not in allowed_set:
            raise _forbidden("You do not have permission to perform this action.")
        return user

    return _checker


def require_hospital_scope(hospital_code: str, user: AuthenticatedUser) -> None:
    """Ensure HOSPITAL_ADMIN can only access/modify their own assigned hospital."""
    if user.role == Role.ADMIN:
        return
    if user.role == Role.HOSPITAL_ADMIN:
        target = str(hospital_code or "").strip().upper()
        owned = str(user.hospital_code or "").strip().upper()
        if owned and owned == target:
            return
        raise _forbidden("You can only manage your assigned hospital.")
    raise _forbidden("You do not have permission to perform this action.")


def is_hospital_admin_for(user: AuthenticatedUser, hospital_codes: Iterable[Optional[str]]) -> bool:
    """Return True iff user is a HOSPITAL_ADMIN assigned to one of the given hospital codes."""
    if user.role != Role.HOSPITAL_ADMIN or not user.hospital_code:
        return False
    owned = user.hospital_code.strip().upper()
    return any(code and str(code).strip().upper() == owned for code in hospital_codes)


async def authenticate_websocket(ws: WebSocket) -> Optional[AuthenticatedUser]:
    """Authenticate a WebSocket connection via ?token= or Authorization Bearer header.

    When auth is required and the token is missing, invalid, or expired, closes the
    socket with RFC 6455 Policy Violation code 1008 and returns None.
    """
    cfg = get_auth_config()
    token = (ws.query_params.get("token") or "").strip() or None
    if not token:
        auth_header = ws.headers.get("authorization") or ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip() or None
    if not token:
        token = (ws.cookies.get(SESSION_COOKIE_NAME) or "").strip() or None

    if not cfg.auth_required and not token:
        return _local_dev_user()

    if not token:
        await ws.close(code=1008, reason="Authentication required")
        return None
    try:
        return _authenticate_token(token, cfg)
    except HTTPException as exc:
        reason = "Forbidden" if exc.status_code == 403 else "Unauthorized"
        await ws.close(code=1008, reason=reason)
        return None
