"""Validated portal settings with fail-closed DevAuth and local-write startup guards."""

from __future__ import annotations

import os
import secrets
from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
RoleCode = Literal[
    "FOUNDER",
    "HR",
    "APPROVER_BAN_HANG",
    "APPROVER_KHO_HANG",
    "OPS_PAYROLL",
    "AUDITOR",
    "EMPLOYEE",
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "local"
    base_url: str = "http://127.0.0.1:8080"
    bind_host: str = "127.0.0.1"
    bind_port: int = 8080
    tz: str = "Asia/Ho_Chi_Minh"

    database_url: str = "postgresql+psycopg2://hr_portal_ro@127.0.0.1:5436/pmk_hr_local"
    database_write_url: str = "postgresql+psycopg2://hr_portal_rw@127.0.0.1:5436/pmk_hr_local"

    auth_mode: Literal["dev", "iap"] = "dev"
    iap_expected_audience: str = ""

    # Writes are FAIL-CLOSED (503) in DevAuth unless explicitly opted in locally.
    allow_local_dev_writes: bool = False
    csrf_secret: str = ""
    session_secret: str = ""

    # Server-side local DevAuth identity (client headers are NEVER trusted).
    dev_user_email: str = "founder@local.pmk"
    dev_user_role: RoleCode = "FOUNDER"
    dev_employee_code: str = ""
    dev_auth_enabled_user: bool = True

    def effective_csrf_secret(self) -> str:
        if self.csrf_secret.strip():
            return self.csrf_secret.strip()
        # Ephemeral per-process secret for local runs when not supplied via env.
        return _PROCESS_CSRF_SECRET

    def effective_session_secret(self) -> str:
        if self.session_secret.strip():
            return self.session_secret.strip()
        # Dedicated ephemeral per-process secret for local runs (decoupled from CSRF_SECRET).
        return _PROCESS_SESSION_SECRET

    def validate_startup_security(self) -> None:
        """Fail closed when DevAuth or local writes are used outside a strict local loopback env."""
        if self.auth_mode == "dev":
            if "K_SERVICE" in os.environ:
                raise RuntimeError("DevAuth refused to start: K_SERVICE environment variable is present.")
            if self.app_env != "local":
                raise RuntimeError(f"DevAuth refused to start: APP_ENV must be 'local', got {self.app_env!r}.")
            if self.bind_host not in LOOPBACK_HOSTS:
                raise RuntimeError(f"DevAuth refused to start: non-loopback bind host {self.bind_host!r}.")
        elif self.auth_mode == "iap":
            if not self.iap_expected_audience.strip():
                raise RuntimeError("IapAuth refused to start: IAP_EXPECTED_AUDIENCE must be configured.")
            if not self.csrf_secret.strip():
                raise RuntimeError("IapAuth refused to start: CSRF_SECRET must be configured (Secret Manager).")
            if not self.session_secret.strip():
                raise RuntimeError("IapAuth refused to start: SESSION_SECRET must be configured (Secret Manager).")
            if self.allow_local_dev_writes:
                raise RuntimeError("ALLOW_LOCAL_DEV_WRITES cannot be enabled when AUTH_MODE=iap.")
        else:
            raise RuntimeError(f"Unsupported AUTH_MODE: {self.auth_mode!r}.")

        if self.allow_local_dev_writes:
            if "K_SERVICE" in os.environ or self.app_env != "local" or self.bind_host not in LOOPBACK_HOSTS:
                raise RuntimeError("ALLOW_LOCAL_DEV_WRITES refused outside strict local loopback environment.")


_PROCESS_CSRF_SECRET = secrets.token_hex(32)
_PROCESS_SESSION_SECRET = secrets.token_hex(32)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
