"""Authentication, functional RBAC permission guards, and CSRF protection (fail-closed)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, status

from app.config import RoleCode, Settings, get_settings

SESSION_COOKIE_NAME = "pmk_session"
SESSION_TTL_SECONDS = 12 * 3600
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1


def hash_pin(pin: str) -> str:
    """Hash a 4-12 character PIN/passcode with stdlib scrypt (zero plaintext storage)."""
    clean = (pin or "").strip()
    if len(clean) < 4 or len(clean) > 32:
        raise ValueError("PIN phải có từ 4 đến 32 ký tự.")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(clean.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_pin(pin: str, stored_hash: str | None) -> bool:
    """Constant-time verification of a PIN against a scrypt hash (fail-closed)."""
    if not stored_hash or not pin:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        actual = hashlib.scrypt(pin.strip().encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def make_session_token(user: PortalUser, settings: Settings, ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    """Create an HMAC-SHA256 signed session token bound to server secret & expiration."""
    payload = {
        "email": user.email,
        "role": user.role_code,
        "emp": user.employee_code,
        "src": user.auth_source,
        "exp": int(time.time()) + ttl_seconds,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    key = settings.effective_session_secret().encode("utf-8")
    sig = hmac.new(key, b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def parse_session_token(token: str, settings: Settings) -> PortalUser | None:
    """Verify HMAC signature and expiry; return None on any malformed/tampered/expired token."""
    raw_tok = (token or "").strip()
    if "." not in raw_tok:
        return None
    b64, sig = raw_tok.rsplit(".", 1)
    if not b64 or not sig:
        return None
    key = settings.effective_session_secret().encode("utf-8")
    expected_sig = hmac.new(key, b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        pad = "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode((b64 + pad).encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        email = str(data.get("email", "")).strip()
        role = str(data.get("role", "")).strip().upper()
        emp = str(data.get("emp", "")).strip().upper()
        src = str(data.get("src", "SESSION")).strip().upper()
        if not email or role not in VALID_ROLES:
            return None
        if role == "EMPLOYEE" and not emp:
            return None
        return PortalUser(
            email=email,
            role_code=cast(RoleCode, role),
            auth_source=src,
            employee_code=emp,
        )
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None

VALID_ROLES: frozenset[str] = frozenset(
    {
        "FOUNDER",
        "HR",
        "APPROVER_BAN_HANG",
        "APPROVER_KHO_HANG",
        "OPS_PAYROLL",
        "AUDITOR",
        "EMPLOYEE",
    }
)

# Functional RBAC matrix mirrored with hr."coreRolePermission" (migration 004, 069).
ROLE_PERMISSIONS: dict[RoleCode, frozenset[str]] = {
    "EMPLOYEE": frozenset({"punch:read", "workhours:read"}),
    "AUDITOR": frozenset(
        {
            "punch:read",
            "workhours:read",
            "punch:adjust:history",
            "fraud:read",
            "directory:read",
        }
    ),
    "HR": frozenset(
        {
            "punch:read",
            "workhours:read",
            "punch:adjust:propose",
            "punch:adjust:history",
            "fraud:read",
            "directory:read",
            "export:csv",
        }
    ),
    "APPROVER_BAN_HANG": frozenset(
        {
            "punch:read",
            "workhours:read",
            "punch:adjust:propose",
            "punch:adjust:approve",
            "punch:adjust:history",
            "fraud:read",
            "directory:read",
            "export:csv",
        }
    ),
    "APPROVER_KHO_HANG": frozenset(
        {
            "punch:read",
            "workhours:read",
            "punch:adjust:propose",
            "punch:adjust:approve",
            "punch:adjust:history",
            "fraud:read",
            "directory:read",
            "export:csv",
        }
    ),
    "OPS_PAYROLL": frozenset(
        {
            "punch:read",
            "workhours:read",
            "punch:adjust:approve",
            "punch:adjust:history",
            "payroll:verify",
            "directory:read",
            "export:csv",
        }
    ),
    "FOUNDER": frozenset(
        {
            "punch:read",
            "workhours:read",
            "punch:adjust:propose",
            "punch:adjust:approve",
            "punch:adjust:founderApprove",
            "punch:adjust:history",
            "payroll:verify",
            "payroll:lock",
            "fraud:read",
            "directory:read",
            "export:csv",
            "pii:read",
            "role:admin",
        }
    ),
}


@dataclass(frozen=True)
class PortalUser:
    email: str
    role_code: RoleCode
    auth_source: str
    employee_code: str = ""

    def can(self, permission: str) -> bool:
        return permission in ROLE_PERMISSIONS.get(self.role_code, frozenset())


def team_scope_group(user: PortalUser) -> str | None:
    """Return the forced scheduleGroup for team-scoped approver roles, or None if unscoped."""
    if user.role_code == "APPROVER_BAN_HANG":
        return "BAN_HANG"
    if user.role_code == "APPROVER_KHO_HANG":
        return "KHO_HANG"
    return None


def enforce_self_scope(user: PortalUser, requested_employee_code: str = "") -> str:
    """Fail-closed self-only scoping for EMPLOYEE role across reads and exports."""
    if user.role_code != "EMPLOYEE":
        return requested_employee_code
    own = user.employee_code.strip().upper()
    if not own:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tài khoản nhân viên chưa được gắn mã NV — chặn truy cập (fail-closed).",
        )
    req = requested_employee_code.strip().upper()
    if req and req != own:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Nhân viên chỉ được phép xem dữ liệu của chính mình.",
        )
    return own


def _refresh_session_user_from_db(user: PortalUser, settings: Settings) -> PortalUser:
    """Re-verify isActive and sync latest roleCode/employeeCode for signed session cookies."""
    if user.auth_source == "DEV_LOCAL":
        return user
    try:
        from app.db import fetch_portal_user_status, get_engine

        eng = get_engine()
        row = fetch_portal_user_status(eng, user.email)
    except Exception:
        if settings.auth_mode == "iap":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Không thể xác minh trạng thái tài khoản — chặn truy cập (fail-closed).",
            )
        return user
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản không còn tồn tại trong hệ thống.",
        )
    if not bool(row.get("isActive", False)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản đã bị khóa hoặc vô hiệu hóa.",
        )
    latest_role = str(row.get("roleCode") or "").strip().upper()
    if latest_role not in VALID_ROLES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Vai trò tài khoản không hợp lệ.",
        )
    latest_emp = str(row.get("employeeCode") or "").strip().upper()
    if latest_role == "EMPLOYEE" and not latest_emp:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tài khoản nhân viên chưa được gắn mã NV.",
        )
    return PortalUser(
        email=user.email,
        role_code=cast(RoleCode, latest_role),
        auth_source=user.auth_source,
        employee_code=latest_emp,
    )


def get_current_user(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> PortalUser:
    """Resolve the caller identity strictly from signed session cookie, DevAuth, or IAP JWT.

    Client-supplied identity headers (e.g. X-User-Email, X-Dev-Role) are intentionally ignored.
    """
    session_tok = request.cookies.get(SESSION_COOKIE_NAME, "")
    if session_tok:
        session_user = parse_session_token(session_tok, settings)
        if session_user is not None:
            return _refresh_session_user_from_db(session_user, settings)

    if settings.auth_mode == "dev":
        if not settings.dev_auth_enabled_user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Chưa đăng nhập.",
            )
        if settings.dev_user_role not in VALID_ROLES:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Vai trò không hợp lệ.",
            )
        return PortalUser(
            email=settings.dev_user_email,
            role_code=settings.dev_user_role,
            auth_source="DEV_LOCAL",
            employee_code=settings.dev_employee_code.strip().upper(),
        )

    # IapAuth mode: fail closed until Week 5 IAP JWT signature verification is wired.
    iap_jwt = request.headers.get("X-Goog-IAP-JWT-Assertion", "").strip()
    if not iap_jwt:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Thiếu xác thực Google IAP.",
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Xác thực chữ ký IAP JWT chưa được kích hoạt trong bản nội bộ Tuần 4.",
    )


def require_roles(*allowed_roles: RoleCode) -> Callable[[PortalUser], PortalUser]:
    allowed = frozenset(allowed_roles)

    def _checker(user: PortalUser = Depends(get_current_user)) -> PortalUser:
        if user.role_code not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền truy cập trang này.",
            )
        return user

    return _checker


def require_permission(permission: str) -> Callable[[PortalUser], PortalUser]:
    """Fail-closed functional RBAC guard checking ROLE_PERMISSIONS."""

    def _checker(user: PortalUser = Depends(get_current_user)) -> PortalUser:
        if not user.can(permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Bạn không có quyền thực hiện chức năng ({permission}).",
            )
        return user

    return _checker


def require_writes_enabled(settings: Settings = Depends(get_settings)) -> None:
    """Fail closed (HTTP 503) for all mutating routes unless explicitly enabled."""
    if settings.auth_mode == "dev" and not settings.allow_local_dev_writes:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Chế độ ghi đang khóa mặc định trên DevAuth (an toàn). "
                "Đặt ALLOW_LOCAL_DEV_WRITES=1 trên máy local để thử nghiệm, "
                "hoặc chờ xác thực Google IAP ở Tuần 5."
            ),
        )


def _raw_csrf_digest(user: PortalUser, settings: Settings) -> bytes:
    msg = f"{user.email}|{user.role_code}".encode("utf-8")
    key = settings.effective_csrf_secret().encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).digest()


def make_csrf_token(user: PortalUser, settings: Settings) -> str:
    """Return a BREACH-safe per-response XOR-masked HMAC CSRF token (128 hex chars)."""
    digest = _raw_csrf_digest(user, settings)
    pad = secrets.token_bytes(len(digest))
    masked = bytes(a ^ b for a, b in zip(digest, pad))
    return (pad + masked).hex()


def verify_csrf(request: Request, user: PortalUser, settings: Settings, form_token: str = "") -> None:
    """Verify masked HMAC CSRF token + Origin/Referer host on mutating POST requests."""
    expected = _raw_csrf_digest(user, settings)
    provided = (request.headers.get("X-CSRF-Token") or form_token or "").strip()
    unmasked: bytes | None = None
    if len(provided) == 128:
        try:
            raw = bytes.fromhex(provided)
            pad, masked = raw[:32], raw[32:]
            unmasked = bytes(a ^ b for a, b in zip(masked, pad))
        except ValueError:
            unmasked = None
    if unmasked is None or not hmac.compare_digest(unmasked, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Mã bảo mật CSRF không hợp lệ hoặc bị thiếu.",
        )

    origin = request.headers.get("Origin", "").strip()
    if origin:
        origin_host = urlparse(origin).netloc.lower()
        req_host = request.headers.get("Host", "").lower()
        if req_host and origin_host != req_host:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Origin không hợp lệ (chống CSRF).",
            )
