"""FastAPI read-only Vietnamese-first HR Portal (Week 3 local-first)."""

from __future__ import annotations

import asyncio
import csv
import datetime
import json
import threading
import re
import html
import io
import logging
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from app.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    PortalUser,
    enforce_self_scope,
    hash_pin,
    make_csrf_token,
    make_session_token,
    require_permission,
    require_roles,
    require_writes_enabled,
    team_scope_group,
    verify_csrf,
    verify_pin,
)
from app.config import Settings, get_settings
from app.db import (
    ALL_BRANCHES,
    ALL_MONTHS,
    ALL_YEARS,
    DEFAULT_PAGE_SIZE,
    DIRECTORY_SORT,
    FRAUD_SORT,
    RISK_SORT,
    SUMMARY_SORT,
    WORKHOURS_SORT,
    decide_punch_adjustment,
    fetch_adjustment_history,
    fetch_adjustments,
    fetch_alias_dashboard,
    fetch_branch_summary,
    fetch_cockpit,
    fetch_daily_attendance_page,
    fetch_directory_page,
    fetch_dq_scorecard,
    fetch_employee_autocomplete,
    fetch_employee_detail_rollup,
    fetch_employee_options,
    fetch_employee_summary_page,
    fetch_explorer_tree,
    fetch_fraud_30d,
    fetch_fraud_signals_page,
    fetch_fraud_tier_counts,
    fetch_heartbeats,
    fetch_mita_sync_panel,
    fetch_mita_sync_status,
    fetch_target_week_approval_gate,
    fetch_periods,
    fetch_punch_day_detail,
    fetch_schedule_cell,
    approve_attendance_decision,
    bulk_approve_attendance_decisions,
    fetch_pending_decision_ids,
    PRELIM_COLUMNS,
    PRELIM_DROPDOWN_FILTER_COLS,
    DEFAULT_PRELIM_COL_KEYS,
    prelim_columns_by_group,
    parse_prelim_columns,
    fetch_day_so_bo_summary,
    fetch_mita_punch_days,
    admin_set_portal_user_role,
    fetch_brd_ssot_config,
    fetch_portal_users_admin,
    fetch_employee_day_schedule_groups,
    fetch_prelim_review,
    fetch_role_permission_matrix,
    fetch_prelim_brd_context,
    fetch_reviewed_ledger,
    fetch_rotation_pattern_options,
    fetch_mita_unmapped_employees,
    upsert_employee_preferred_alias,
    create_employee_with_alias,
    fetch_shift_expected_punches,
    fetch_shift_target_headcounts,
    set_shift_target_headcount,
    fetch_substitute_candidates,
    fetch_employee_week_snapshot,
    fetch_unresolved_schedule_employees,
    fetch_all_employee_aliases,
    ensure_schedule_version,
    commit_drive_excel_import_atomic,
    resolve_unresolved_schedule_employee,
    dismiss_unresolved_schedule_employee,
    record_attendance_decision,
    fetch_schedule_dashboard,
    fetch_schedule_matrix,
    fetch_schedule_matrix_unified,
    fetch_schedule_rules_page,
    generate_weeks_from_anchor,
    transition_schedule_approval,
    transition_schedule_group_batch,
    generate_rotation_draft,
    get_write_engine,
    add_schedule_cell,
    update_schedule_cell_flags,
    move_schedule_cell,
    clone_schedule_week,
    clone_schedule_week_all,
    fetch_week_version_ids,
    fetch_schedule_cell_diagnostics,
    fetch_shift_template_options,
    is_schedule_day_locked,
    learn_employee_alias,
    update_employee_alias,
    retire_employee_alias,
    resolve_alias_queue,
    search_schedule_employee_aliases,
    set_preferred_display_alias,
    check_schedule_day_lock_status,
    record_schedule_day_lock_audit,
    toggle_schedule_day_lock,
    toggle_schedule_day_lock_all,
    propose_punch_adjustment,
    request_mita_sync,
    revoke_punch_adjustment,
    update_schedule_cell,
    fetch_risk_flag_counts,
    fetch_risk_queue_page,
    fetch_risk_tier_counts,
    fetch_tong_cong_matrix,
    fetch_my_attendance_daily,
    fetch_my_employee_options,
    fetch_my_upcoming_shifts,
    fetch_attendance_day_locks,
    toggle_attendance_day_lock,
    fetch_payroll_period_summary,
    fetch_payroll_corrections,
    close_payroll_period,
    request_payroll_correction,
    decide_payroll_correction,
    lookup_portal_login_by_code,
    lookup_portal_login_by_email,
    record_portal_login_result,
    set_portal_user_pin,
    get_engine,
    parse_open_paths,
)

APP_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(APP_DIR / "templates"))
TEMPLATES.env.autoescape = True
logger = logging.getLogger("hrportal")
MAX_EXPORT_ROWS = 5000
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def sanitize_csv_cell(value: Any) -> Any:
    """Neutralize CSV formula injection on string cells ONLY (keeps numeric values numeric)."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    text_val = str(value)
    stripped = text_val.lstrip(" ")
    if stripped and (stripped[0] in FORMULA_PREFIXES or text_val[0] in FORMULA_PREFIXES):
        return "'" + text_val
    return text_val


def _csv_response(filename: str, headers: list[str], rows: list[list[Any]], *, grid: str, role: str) -> StreamingResponse:
    """Stream Excel-safe UTF-8-BOM CSV with formula neutralization & audit log (zero PII logged)."""
    logger.info("csv_export grid=%s role=%s rows=%d", grid, role, len(rows))

    def _gen():
        buf = io.StringIO()
        writer = csv.writer(buf)
        buf.write("\ufeff")
        writer.writerow(headers)
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)
        for row in rows:
            writer.writerow([sanitize_csv_cell(c) for c in row])
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)

    safe_name = "".join(ch for ch in filename if ch.isalnum() or ch in ("-", "_", "."))
    return StreamingResponse(
        _gen(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "Cache-Control": "no-store, max-age=0",
            "X-Content-Type-Options": "nosniff",
        },
    )

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)

ALL_TIERS: tuple[str, ...] = ("HIGH", "MED", "LOW")
ALL_RISK_CLASSES: tuple[str, ...] = ("FRAUD_REVIEW", "POLICY_REVIEW", "ERROR")
ALL_SIGNALS: tuple[tuple[str, str], ...] = (
    ("DEVICE_VELOCITY", "DEVICE_VELOCITY (+35)"),
    ("TX_PUNCH_PADDING", "TX_PUNCH_PADDING (+30)"),
    ("FIXED10H_THIN", "FIXED10H_THIN (+30)"),
    ("CO_PUNCH_PAIR", "CO_PUNCH_PAIR (+20)"),
    ("BR002_EXCESS_OR_MISSING", "BR002_EXCESS_OR_MISSING (+20)"),
    ("DEBOUNCE_EDGE", "DEBOUNCE_EDGE (+15)"),
)


def _query_url(base_path: str, **params: Any) -> str:
    clean: dict[str, Any] = {}
    for k, v in params.items():
        if v in ("", None, False) or v == []:
            continue
        clean[k] = v
    return f"{base_path}?{urlencode(clean, doseq=True)}" if clean else base_path


def _resolve_saved_columns(
    raw_param: list[str],
    raw_cookie: str,
    valid_keys: set[str] | frozenset[str],
) -> tuple[list[str], bool]:
    """Keep the user's last-used column selection across navigations & redirects.

    Returns ``(raw_values_to_parse, should_persist_cookie)``.
    Invalid query params (e.g. garbage/SQLi) never overwrite a valid saved cookie.
    """
    has_valid_param = any(
        tok.strip() in valid_keys for item in raw_param for tok in item.split(",") if tok.strip()
    )
    if has_valid_param:
        return raw_param, True
    has_valid_cookie = any(
        tok.strip() in valid_keys for tok in raw_cookie.split(",") if tok.strip()
    )
    if has_valid_cookie:
        return [raw_cookie], False
    return [], False


ALLOWED_RETURN_PATHS: frozenset[str] = frozenset(
    {
        "/",
        "/explorer",
        "/summary",
        "/tong-cong",
        "/detail-by-employee",
        "/workhours",
        "/risk",
        "/fraud",
        "/directory",
        "/rule-trace",
        "/duyet-cong/so-bo",
    }
)


def _ui_writes_enabled(settings: Settings) -> bool:
    """Match require_writes_enabled(): IAP always allows writes; dev requires ALLOW_LOCAL_DEV_WRITES=1."""
    return bool(settings.auth_mode == "iap" or settings.allow_local_dev_writes)


def sanitize_return_to(raw: str) -> str:
    """Allow ONLY relative internal paths on the allowlist (zero open redirect)."""
    candidate = (raw or "").strip()
    if not candidate or len(candidate) > 900:
        return ""
    if candidate.startswith("//") or "\\" in candidate or "\r" in candidate or "\n" in candidate:
        return ""
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return ""
    if parsed.path not in ALLOWED_RETURN_PATHS:
        return ""
    base = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
    frag = parsed.fragment.strip()
    if frag and re.fullmatch(r"pr-row-[A-Za-z0-9_-]{1,100}", frag):
        return f"{base}#{frag}"
    return base


def _toggle_open_paths(open_list: list[str], target_path: str) -> list[str]:
    """Toggle a node path; collapsing removes the node AND all descendants."""
    if target_path in open_list:
        prefix = f"{target_path}/"
        return [p for p in open_list if p != target_path and not p.startswith(prefix)]
    next_list = list(open_list)
    parts = target_path.split("/")
    for i in range(1, len(parts) + 1):
        anc = "/".join(parts[:i])
        if anc not in next_list:
            next_list.append(anc)
    return next_list[:20]


def _build_explorer_urls(
    tree: dict[str, Any],
    open_list: list[str],
    focus: str,
    filters: dict[str, Any],
) -> tuple[dict[str, dict[str, str]], list[dict[str, str]], str]:
    """Precompute toggle href/hx_url per node, drill-up breadcrumb, and current canonical URL."""
    base_state = {**filters, "open": ",".join(open_list) if open_list else None, "focus": focus or None}
    current_url = _query_url("/explorer", **base_state)

    node_urls: dict[str, dict[str, str]] = {}

    def _reg(path: str) -> None:
        toggled = _toggle_open_paths(open_list, path)
        next_focus = "/".join(path.split("/")[:-1]) if path in open_list else path
        dom_id = "n-" + path.replace("/", "-")
        state = {**filters, "open": ",".join(toggled) if toggled else None, "focus": next_focus or None}
        href = _query_url("/explorer", **state) + (f"#{dom_id}" if path not in open_list else "")
        hx_url = _query_url("/partials/explorer", **state)
        node_urls[path] = {"href": href, "hx_url": hx_url}

    for br in tree["branches"]:
        _reg(br["path"])
        for emp in br["employees"]:
            _reg(emp["path"])
            for dt in emp["dates"]:
                _reg(dt["path"])

    # Drill-up breadcrumb from focus prefix
    crumbs: list[dict[str, str]] = [
        {
            "label": "Toàn công ty",
            "href": _query_url("/explorer", **filters),
            "hx_url": _query_url("/partials/explorer", **filters),
        }
    ]
    focus_parts = [p for p in (focus or "").split("/") if p]
    for i in range(1, len(focus_parts) + 1):
        prefix = "/".join(focus_parts[:i])
        anc_open = ["/".join(focus_parts[:j]) for j in range(1, i + 1)]
        state = {**filters, "open": ",".join(anc_open), "focus": prefix}
        crumbs.append(
            {
                "label": focus_parts[i - 1],
                "href": _query_url("/explorer", **state),
                "hx_url": _query_url("/partials/explorer", **state),
            }
        )

    return node_urls, crumbs, current_url


def _build_sort_meta(
    base_path: str,
    hx_path: str,
    keys: tuple[str, ...],
    current_sort: str,
    current_dir: str,
    filters: dict[str, Any],
) -> dict[str, dict[str, str]]:
    """Build safe sort href/hx_url + aria-sort metadata (always resets to page=1)."""
    out: dict[str, dict[str, str]] = {}
    for k in keys:
        is_active = current_sort == k
        next_dir = "desc" if (is_active and current_dir == "asc") else "asc"
        aria = "ascending" if (is_active and current_dir == "asc") else ("descending" if is_active else "none")
        arrow = "▲" if (is_active and current_dir == "asc") else ("▼" if is_active else "⇅")
        out[k] = {
            "href": _query_url(base_path, sort=k, dir=next_dir, **filters),
            "hx_url": _query_url(hx_path, sort=k, dir=next_dir, **filters) if hx_path else "",
            "aria": aria,
            "arrow": arrow,
            "active": "1" if is_active else "",
        }
    return out


def _build_active_filters(base_path: str, params: dict[str, Any]) -> list[dict[str, str]]:
    """Build removable chip descriptors for every currently active filter."""
    label_map = {
        "branch": "Chi nhánh",
        "flag": "Cờ",
        "tier": "Mức",
        "rclass": "Loại",
        "signal": "Tín hiệu",
        "year": "Năm",
        "month": "Tháng",
        "start_date": "Từ ngày",
        "end_date": "Đến ngày",
        "q": "Tìm",
        "include_demo": "Dữ liệu mẫu",
    }
    chips: list[dict[str, str]] = []
    for key, val in params.items():
        if val in ("", None, False) or val == []:
            continue
        label = label_map.get(key, key)
        if isinstance(val, list):
            for item in val:
                remaining = [x for x in val if x != item]
                next_params = {**params, key: remaining}
                display = f"T{item}" if key == "month" else str(item)
                chips.append({"label": label, "value": display, "remove_url": _query_url(base_path, **next_params)})
        elif key == "include_demo":
            next_params = {**params, key: None}
            chips.append({"label": label, "value": "Đang hiện", "remove_url": _query_url(base_path, **next_params)})
        else:
            next_params = {**params, key: None}
            chips.append({"label": label, "value": str(val), "remove_url": _query_url(base_path, **next_params)})
    return chips


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    get_settings().validate_startup_security()
    yield


_DRIVE_IMPORT_THREAD_LOCK = threading.Lock()


def _extract_drive_excel_rows_serialized(fn, **kwargs):
    """Hold a thread lock for the full worker lifetime (survives asyncio cancellation)."""
    with _DRIVE_IMPORT_THREAD_LOCK:
        return fn(**kwargs)


def create_app() -> FastAPI:
    application = FastAPI(
        title="PMK Foods HR Portal",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.add_middleware(GZipMiddleware, minimum_size=1024)

    @application.middleware("http")
    async def security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP_POLICY
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    application.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

    @application.get("/healthz", response_class=JSONResponse)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/", response_class=HTMLResponse)
    def founder_cockpit(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        context: dict[str, Any] = {
            "request": request,
            "user": user,
            "active_nav": "cockpit",
            "page_title": "Bảng điều khiển",
            "cockpit": fetch_cockpit(engine),
            "branches": fetch_branch_summary(engine),
            "periods": fetch_periods(engine),
            "heartbeats": fetch_heartbeats(engine, limit=5),
            "risk_flags": fetch_risk_flag_counts(engine, include_demo=False),
            "fraud_tiers": fetch_fraud_tier_counts(engine),
        }
        return TEMPLATES.TemplateResponse(request=request, name="cockpit.html", context=context)

    @application.get("/workhours", response_class=HTMLResponse)
    def workhours(
        request: Request,
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        page: int = Query(default=1, ge=1),
        sort: str = Query(default="date", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        return_to: str = Query(default="", max_length=600),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "EMPLOYEE")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        effective_q = enforce_self_scope(user, q)
        exact_code = user.employee_code.strip().upper() if user.role_code == "EMPLOYEE" else ""
        pager = fetch_daily_attendance_page(
            engine,
            branches=branch,
            search="" if exact_code else effective_q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            include_demo=include_demo,
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
            sort=sort,
            sort_dir=dir,
            exact_employee_code=exact_code,
        )
        filters = {
            "branch": branch,
            "q": effective_q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
            "include_demo": include_demo or None,
        }
        page_filters = {**filters, "sort": pager["sort"], "dir": pager["dir"]}
        sort_meta = _build_sort_meta("/workhours", "/partials/workhours", tuple(WORKHOURS_SORT), pager["sort"], pager["dir"], filters)
        context: dict[str, Any] = {
            "request": request,
            "user": user,
            "active_nav": "workhours",
            "page_title": "Giờ công hàng ngày",
            "pager": pager,
            "sort_meta": sort_meta,
            "all_branches": ALL_BRANCHES,
            "all_years": ALL_YEARS,
            "all_months": ALL_MONTHS,
            "selected_branches": branch,
            "selected_years": [str(y) for y in year],
            "selected_months": [str(m) for m in month],
            "q": q,
            "start_date": start_date,
            "end_date": end_date,
            "include_demo": include_demo,
            "active_filters": _build_active_filters("/workhours", filters),
            "clear_url": "/workhours",
            "return_to": sanitize_return_to(return_to),
            "export_url": _query_url("/export/workhours", **page_filters),
            "prev_url": _query_url("/workhours", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
            "next_url": _query_url("/workhours", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
            "prev_hx_url": _query_url("/partials/workhours", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
            "next_hx_url": _query_url("/partials/workhours", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
        }
        return TEMPLATES.TemplateResponse(request=request, name="workhours.html", context=context)

    @application.get("/partials/workhours", response_class=HTMLResponse)
    def workhours_partial(
        request: Request,
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        page: int = Query(default=1, ge=1),
        sort: str = Query(default="date", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        return_to: str = Query(default="", max_length=600),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "EMPLOYEE")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        effective_q = enforce_self_scope(user, q)
        exact_code = user.employee_code.strip().upper() if user.role_code == "EMPLOYEE" else ""
        pager = fetch_daily_attendance_page(
            engine,
            branches=branch,
            search="" if exact_code else effective_q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            include_demo=include_demo,
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
            sort=sort,
            sort_dir=dir,
            exact_employee_code=exact_code,
        )
        filters = {
            "branch": branch,
            "q": effective_q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
            "include_demo": include_demo or None,
        }
        page_filters = {**filters, "sort": pager["sort"], "dir": pager["dir"]}
        sort_meta = _build_sort_meta("/workhours", "/partials/workhours", tuple(WORKHOURS_SORT), pager["sort"], pager["dir"], filters)
        resp = TEMPLATES.TemplateResponse(
            request=request,
            name="partials/workhours_panel.html",
            context={
                "request": request,
                "user": user,
                "pager": pager,
                "sort_meta": sort_meta,
                "active_filters": _build_active_filters("/workhours", filters),
                "clear_url": "/workhours",
                "export_url": _query_url("/export/workhours", **page_filters),
                "prev_url": _query_url("/workhours", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_url": _query_url("/workhours", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
                "prev_hx_url": _query_url("/partials/workhours", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_hx_url": _query_url("/partials/workhours", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
            },
        )
        resp.headers["HX-Push-Url"] = _query_url("/workhours", page=pager["page"] if pager["page"] > 1 else None, **page_filters)
        return resp

    @application.get("/rule-trace", response_class=HTMLResponse)
    def rule_trace(
        request: Request,
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        page: int = Query(default=1, ge=1),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "EMPLOYEE")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        effective_q = enforce_self_scope(user, q)
        exact_code = user.employee_code.strip().upper() if user.role_code == "EMPLOYEE" else ""
        pager = fetch_daily_attendance_page(
            engine,
            search="" if exact_code else effective_q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            include_demo=include_demo,
            page=page,
            page_size=50,
            exact_employee_code=exact_code,
        )
        filters = {
            "q": effective_q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
            "include_demo": include_demo or None,
        }
        return TEMPLATES.TemplateResponse(
            request=request,
            name="rule_trace.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "rule_trace",
                "page_title": "Giải trình quy tắc",
                "auto_10h_codes": fetch_brd_ssot_config(engine)["auto_10h_codes"],
                "pager": pager,
                "all_years": ALL_YEARS,
                "all_months": ALL_MONTHS,
                "selected_years": [str(y) for y in year],
                "selected_months": [str(m) for m in month],
                "start_date": start_date,
                "end_date": end_date,
                "q": q,
                "include_demo": include_demo,
                "active_filters": _build_active_filters("/rule-trace", filters),
                "clear_url": "/rule-trace",
                "prev_url": _query_url("/rule-trace", page=pager["page"] - 1, **filters) if pager["has_prev"] else "",
                "next_url": _query_url("/rule-trace", page=pager["page"] + 1, **filters) if pager["has_next"] else "",
            },
        )

    @application.get("/risk", response_class=HTMLResponse)
    def risk_queue(
        request: Request,
        q: str = Query(default="", max_length=50),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
    ) -> Response:
        # /risk is retired — merged into /duyet-cong/so-bo?tab=attention
        qs_params: dict[str, str] = {"tab": "attention"}
        if q.strip():
            qs_params["q"] = q.strip()
        return RedirectResponse(
            url=f"/duyet-cong/so-bo?{urlencode(qs_params)}",
            status_code=status.HTTP_302_FOUND,
        )

    @application.get("/_legacy_risk_disabled", response_class=HTMLResponse)
    def _legacy_risk_disabled(
        request: Request,
        tier: str = Query(default="ATTENTION", max_length=20),
        branch: list[str] = Query(default=[]),
        flag: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        page: int = Query(default=1, ge=1),
        sort: str = Query(default="date", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        safe_tier = tier.strip().upper()
        if safe_tier not in {"ATTENTION", "ESCALATION", "GOOD"}:
            safe_tier = "ATTENTION"
        pager = fetch_risk_queue_page(
            engine,
            branches=branch,
            flags=flag,
            search=q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            include_demo=include_demo,
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
            sort=sort,
            sort_dir=dir,
            tier=safe_tier,
        )
        tier_counts = fetch_risk_tier_counts(engine, include_demo=include_demo)
        flag_counts = fetch_risk_flag_counts(engine, include_demo=include_demo, tier=safe_tier)
        filters = {
            "tier": safe_tier,
            "branch": branch,
            "flag": flag,
            "q": q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
            "include_demo": include_demo or None,
        }
        page_filters = {**filters, "sort": pager["sort"], "dir": pager["dir"]}
        sort_meta = _build_sort_meta("/risk", "/partials/risk", tuple(RISK_SORT), pager["sort"], pager["dir"], filters)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="risk.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "risk",
                "page_title": "Cảnh báo bất thường",
                "pager": pager,
                "sort_meta": sort_meta,
                "selected_tier": safe_tier,
                "tier_counts": tier_counts,
                "flag_counts": flag_counts,
                "all_branches": ALL_BRANCHES,
                "all_years": ALL_YEARS,
                "all_months": ALL_MONTHS,
                "selected_branches": branch,
                "selected_flags": flag,
                "selected_years": [str(y) for y in year],
                "selected_months": [str(m) for m in month],
                "q": q,
                "start_date": start_date,
                "end_date": end_date,
                "include_demo": include_demo,
                "active_filters": _build_active_filters("/risk", {k: v for k, v in filters.items() if k != "tier"}),
                "clear_url": f"/risk?tier={safe_tier}",
                "export_url": _query_url("/export/risk", **page_filters),
                "prev_url": _query_url("/risk", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_url": _query_url("/risk", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
                "prev_hx_url": _query_url("/partials/risk", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_hx_url": _query_url("/partials/risk", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
            },
        )

    @application.get("/partials/risk", response_class=HTMLResponse)
    def risk_partial(
        request: Request,
        tier: str = Query(default="ATTENTION", max_length=20),
        branch: list[str] = Query(default=[]),
        flag: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        page: int = Query(default=1, ge=1),
        sort: str = Query(default="date", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        safe_tier = tier.strip().upper()
        if safe_tier not in {"ATTENTION", "ESCALATION", "GOOD"}:
            safe_tier = "ATTENTION"
        pager = fetch_risk_queue_page(
            engine,
            branches=branch,
            flags=flag,
            search=q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            include_demo=include_demo,
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
            sort=sort,
            sort_dir=dir,
            tier=safe_tier,
        )
        filters = {
            "tier": safe_tier,
            "branch": branch,
            "flag": flag,
            "q": q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
            "include_demo": include_demo or None,
        }
        page_filters = {**filters, "sort": pager["sort"], "dir": pager["dir"]}
        sort_meta = _build_sort_meta("/risk", "/partials/risk", tuple(RISK_SORT), pager["sort"], pager["dir"], filters)
        resp = TEMPLATES.TemplateResponse(
            request=request,
            name="partials/risk_panel.html",
            context={
                "request": request,
                "user": user,
                "pager": pager,
                "sort_meta": sort_meta,
                "selected_tier": safe_tier,
                "active_filters": _build_active_filters("/risk", {k: v for k, v in filters.items() if k != "tier"}),
                "clear_url": f"/risk?tier={safe_tier}",
                "export_url": _query_url("/export/risk", **page_filters),
                "prev_url": _query_url("/risk", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_url": _query_url("/risk", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
                "prev_hx_url": _query_url("/partials/risk", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_hx_url": _query_url("/partials/risk", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
            },
        )
        resp.headers["HX-Push-Url"] = _query_url("/risk", page=pager["page"] if pager["page"] > 1 else None, **page_filters)
        return resp

    @application.get("/adjustments", response_class=HTMLResponse)
    def adjustments(
        request: Request,
        founder_only: bool = Query(default=False),
        q: str = Query(default=""),
        msg: str = Query(default=""),
        user: PortalUser = Depends(require_permission("punch:adjust:history")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        statuses = [s.strip().upper() for s in request.query_params.getlist("status") if s.strip()]
        status_filter = ",".join(statuses)
        forced_group = team_scope_group(user)
        rows = fetch_adjustments(
            engine,
            status_filter=statuses,
            founder_only=founder_only,
            employee_code=q.strip(),
            schedule_group=forced_group,
        )
        history = fetch_adjustment_history(
            engine,
            employee_code=q.strip(),
            limit=100,
            schedule_group=forced_group,
        )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="adjustments.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "adjustments",
                "page_title": "Yêu cầu điều chỉnh (SCD2)",
                "rows": rows,
                "history": history,
                "status_filter": status_filter.strip().upper(),
                "founder_only": founder_only,
                "q": q.strip(),
                "msg": msg.strip(),
                "csrf_token": make_csrf_token(user, settings),
                "writes_enabled": settings.auth_mode == "iap" or settings.allow_local_dev_writes,
            },
        )

    @application.get("/directory", response_class=HTMLResponse)
    def directory(
        request: Request,
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        include_demo: bool = Query(default=False),
        page: int = Query(default=1, ge=1),
        sort: str = Query(default="code", max_length=20),
        dir: str = Query(default="asc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        pager = fetch_directory_page(
            engine,
            branches=branch,
            search=q,
            include_demo=include_demo,
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
            sort=sort,
            sort_dir=dir,
        )
        filters = {"branch": branch, "q": q, "include_demo": include_demo or None}
        page_filters = {**filters, "sort": pager["sort"], "dir": pager["dir"]}
        sort_meta = _build_sort_meta("/directory", "", tuple(DIRECTORY_SORT), pager["sort"], pager["dir"], filters)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="directory.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "directory",
                "page_title": "Danh bạ nhân sự",
                "pager": pager,
                "sort_meta": sort_meta,
                "all_branches": ALL_BRANCHES,
                "selected_branches": branch,
                "q": q,
                "include_demo": include_demo,
                "active_filters": _build_active_filters("/directory", filters),
                "clear_url": "/directory",
                "export_url": _query_url("/export/directory", **page_filters),
                "prev_url": _query_url("/directory", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_url": _query_url("/directory", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
            },
        )

    @application.get("/summary", response_class=HTMLResponse)
    def employee_summary(
        request: Request,
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        include_demo: bool = Query(default=False),
        page: int = Query(default=1, ge=1),
        sort: str = Query(default="cong", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        pager = fetch_employee_summary_page(
            engine,
            branches=branch,
            search=q,
            include_demo=include_demo,
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
            sort=sort,
            sort_dir=dir,
        )
        filters = {"branch": branch, "q": q, "include_demo": include_demo or None}
        page_filters = {**filters, "sort": pager["sort"], "dir": pager["dir"]}
        sort_meta = _build_sort_meta("/summary", "", tuple(SUMMARY_SORT), pager["sort"], pager["dir"], filters)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="summary.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "summary",
                "page_title": "Tổng hợp theo NV",
                "pager": pager,
                "sort_meta": sort_meta,
                "all_branches": ALL_BRANCHES,
                "selected_branches": branch,
                "q": q,
                "include_demo": include_demo,
                "active_filters": _build_active_filters("/summary", filters),
                "clear_url": "/summary",
                "export_url": _query_url("/export/summary", **page_filters),
                "prev_url": _query_url("/summary", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_url": _query_url("/summary", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
            },
        )

    @application.get("/fraud", response_class=HTMLResponse)
    def fraud_review(
        request: Request,
        branch: list[str] = Query(default=[]),
        tier: list[str] = Query(default=[]),
        rclass: list[str] = Query(default=[]),
        signal: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        page: int = Query(default=1, ge=1),
        sort: str = Query(default="score", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        # Strictly restricted to FOUNDER & HR (OPS_PAYROLL / EMPLOYEE get 403)
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        pager = fetch_fraud_signals_page(
            engine,
            branches=branch,
            tiers=tier,
            rclasses=rclass,
            signals=signal,
            search=q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
            sort=sort,
            sort_dir=dir,
        )
        filters = {
            "branch": branch,
            "tier": tier,
            "rclass": rclass,
            "signal": signal,
            "q": q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
        }
        page_filters = {**filters, "sort": pager["sort"], "dir": pager["dir"]}
        sort_meta = _build_sort_meta("/fraud", "/partials/fraud", tuple(FRAUD_SORT), pager["sort"], pager["dir"], filters)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="fraud.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "fraud",
                "page_title": "Kiểm tra gian lận",
                "pager": pager,
                "sort_meta": sort_meta,
                "tier_counts": fetch_fraud_tier_counts(engine),
                "patterns_30d": fetch_fraud_30d(engine, limit=20),
                "all_branches": ALL_BRANCHES,
                "all_tiers": ALL_TIERS,
                "all_classes": ALL_RISK_CLASSES,
                "all_signals": ALL_SIGNALS,
                "all_years": ALL_YEARS,
                "all_months": ALL_MONTHS,
                "selected_branches": branch,
                "selected_tiers": tier,
                "selected_classes": rclass,
                "selected_signals": signal,
                "selected_years": [str(y) for y in year],
                "selected_months": [str(m) for m in month],
                "start_date": start_date,
                "end_date": end_date,
                "q": q,
                "active_filters": _build_active_filters("/fraud", filters),
                "clear_url": "/fraud",
                "export_url": _query_url("/export/fraud", **page_filters),
                "prev_url": _query_url("/fraud", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_url": _query_url("/fraud", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
                "prev_hx_url": _query_url("/partials/fraud", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_hx_url": _query_url("/partials/fraud", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
            },
        )

    @application.get("/partials/fraud", response_class=HTMLResponse)
    def fraud_partial(
        request: Request,
        branch: list[str] = Query(default=[]),
        tier: list[str] = Query(default=[]),
        rclass: list[str] = Query(default=[]),
        signal: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        page: int = Query(default=1, ge=1),
        sort: str = Query(default="score", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        pager = fetch_fraud_signals_page(
            engine,
            branches=branch,
            tiers=tier,
            rclasses=rclass,
            signals=signal,
            search=q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            page=page,
            page_size=DEFAULT_PAGE_SIZE,
            sort=sort,
            sort_dir=dir,
        )
        filters = {
            "branch": branch,
            "tier": tier,
            "rclass": rclass,
            "signal": signal,
            "q": q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
        }
        page_filters = {**filters, "sort": pager["sort"], "dir": pager["dir"]}
        sort_meta = _build_sort_meta("/fraud", "/partials/fraud", tuple(FRAUD_SORT), pager["sort"], pager["dir"], filters)
        resp = TEMPLATES.TemplateResponse(
            request=request,
            name="partials/fraud_panel.html",
            context={
                "request": request,
                "user": user,
                "pager": pager,
                "sort_meta": sort_meta,
                "active_filters": _build_active_filters("/fraud", filters),
                "clear_url": "/fraud",
                "export_url": _query_url("/export/fraud", **page_filters),
                "prev_url": _query_url("/fraud", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_url": _query_url("/fraud", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
                "prev_hx_url": _query_url("/partials/fraud", page=pager["page"] - 1, **page_filters) if pager["has_prev"] else "",
                "next_hx_url": _query_url("/partials/fraud", page=pager["page"] + 1, **page_filters) if pager["has_next"] else "",
            },
        )
        resp.headers["HX-Push-Url"] = _query_url("/fraud", page=pager["page"] if pager["page"] > 1 else None, **page_filters)
        return resp

    @application.get("/partials/employee-options", response_class=HTMLResponse)
    def employee_options(
        request: Request,
        q: str = Query(default="", max_length=50),
        include_demo: bool = Query(default=False),
        # Strictly restricted to prevent staff enumeration by EMPLOYEE role.
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        items = fetch_employee_autocomplete(engine, query=q, include_demo=include_demo, limit=12)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/employee_options.html",
            context={"request": request, "user": user, "items": items},
        )

    @application.get("/tong-cong", response_class=HTMLResponse)
    def tong_cong(
        request: Request,
        year: int = Query(default=2026, ge=2020, le=2100),
        month: int = Query(default=12, ge=1, le=12),
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        include_demo: bool = Query(default=False),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        matrix = fetch_tong_cong_matrix(
            engine,
            year=year,
            month=month,
            branches=branch,
            search=q,
            include_demo=include_demo,
        )
        filters = {
            "year": year if year != 2026 else None,
            "month": month if month != 12 else None,
            "branch": branch,
            "q": q,
            "include_demo": include_demo or None,
        }
        return TEMPLATES.TemplateResponse(
            request=request,
            name="tong_cong.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "tong_cong",
                "page_title": "Tổng Công (Giờ)",
                "matrix": matrix,
                "all_branches": ALL_BRANCHES,
                "all_years": ALL_YEARS,
                "all_months": ALL_MONTHS,
                "selected_branches": branch,
                "selected_year": year,
                "selected_month": month,
                "q": q,
                "include_demo": include_demo,
                "active_filters": _build_active_filters("/tong-cong", filters),
                "clear_url": "/tong-cong",
                "export_url": _query_url("/export/tong-cong", year=year, month=month, branch=branch, q=q, include_demo=include_demo or None),
            },
        )

    @application.get("/detail-by-employee", response_class=HTMLResponse)
    def detail_by_employee(
        request: Request,
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        rollup = fetch_employee_detail_rollup(
            engine,
            branches=branch,
            search=q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            include_demo=include_demo,
        )
        filters = {
            "branch": branch,
            "q": q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
            "include_demo": include_demo or None,
        }
        return TEMPLATES.TemplateResponse(
            request=request,
            name="detail_by_employee.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "detail_emp",
                "page_title": "Chi tiết theo NV",
                "rollup": rollup,
                "all_branches": ALL_BRANCHES,
                "all_years": ALL_YEARS,
                "all_months": ALL_MONTHS,
                "selected_branches": branch,
                "selected_years": [str(y) for y in year],
                "selected_months": [str(m) for m in month],
                "start_date": start_date,
                "end_date": end_date,
                "q": q,
                "include_demo": include_demo,
                "active_filters": _build_active_filters("/detail-by-employee", filters),
                "clear_url": "/detail-by-employee",
            },
        )

    @application.get("/explorer", response_class=HTMLResponse)
    def explorer(
        request: Request,
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        open: str = Query(default="", max_length=600),
        focus: str = Query(default="", max_length=80),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        open_list = parse_open_paths(open)
        include_fraud = user.role_code in ("FOUNDER", "HR")
        tree = fetch_explorer_tree(
            engine,
            open_paths=open_list,
            branches=branch,
            search=q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            include_demo=include_demo,
            include_fraud=include_fraud,
        )
        filters = {
            "branch": branch,
            "q": q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
            "include_demo": include_demo or None,
        }
        node_urls, crumbs, current_url = _build_explorer_urls(tree, open_list, focus, filters)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="explorer.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "explorer",
                "page_title": "Khám phá lồng nhau",
                "tree": tree,
                "node_urls": node_urls,
                "crumbs": crumbs,
                "focus": focus,
                "current_url": current_url,
                "include_fraud": include_fraud,
                "all_branches": ALL_BRANCHES,
                "all_years": ALL_YEARS,
                "all_months": ALL_MONTHS,
                "selected_branches": branch,
                "selected_years": [str(y) for y in year],
                "selected_months": [str(m) for m in month],
                "start_date": start_date,
                "end_date": end_date,
                "q": q,
                "include_demo": include_demo,
                "active_filters": _build_active_filters("/explorer", filters),
                "clear_url": "/explorer",
            },
        )

    @application.get("/partials/explorer", response_class=HTMLResponse)
    def explorer_partial(
        request: Request,
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        open: str = Query(default="", max_length=600),
        focus: str = Query(default="", max_length=80),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        open_list = parse_open_paths(open)
        include_fraud = user.role_code in ("FOUNDER", "HR")
        tree = fetch_explorer_tree(
            engine,
            open_paths=open_list,
            branches=branch,
            search=q,
            start_date=start_date,
            end_date=end_date,
            years=year,
            months=month,
            include_demo=include_demo,
            include_fraud=include_fraud,
        )
        filters = {
            "branch": branch,
            "q": q,
            "start_date": start_date,
            "end_date": end_date,
            "year": year,
            "month": month,
            "include_demo": include_demo or None,
        }
        node_urls, crumbs, current_url = _build_explorer_urls(tree, open_list, focus, filters)
        resp = TEMPLATES.TemplateResponse(
            request=request,
            name="partials/explorer_tree.html",
            context={
                "request": request,
                "user": user,
                "tree": tree,
                "node_urls": node_urls,
                "crumbs": crumbs,
                "focus": focus,
                "current_url": current_url,
                "include_fraud": include_fraud,
                "active_filters": _build_active_filters("/explorer", filters),
                "clear_url": "/explorer",
            },
        )
        resp.headers["HX-Push-Url"] = current_url
        return resp

    @application.get("/export/workhours")
    def export_workhours(
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        sort: str = Query(default="date", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "EMPLOYEE")),
        engine: Engine = Depends(get_engine),
    ) -> StreamingResponse:
        effective_q = enforce_self_scope(user, q)
        exact_code = user.employee_code.strip().upper() if user.role_code == "EMPLOYEE" else ""
        rows_data: list[dict[str, Any]] = []
        page_num = 1
        while len(rows_data) < MAX_EXPORT_ROWS:
            batch = fetch_daily_attendance_page(
                engine, branches=branch, search="" if exact_code else effective_q, start_date=start_date, end_date=end_date,
                years=year, months=month, include_demo=include_demo, page=page_num, page_size=200,
                sort=sort, sort_dir=dir, exact_employee_code=exact_code,
            )
            rows_data.extend(batch["rows"])
            if not batch["has_next"]:
                break
            page_num += 1
        rows_data = rows_data[:MAX_EXPORT_ROWS]
        headers = ["Ngày", "Mã NV", "Họ tên", "Chi nhánh", "Ca", "Tổng (Giờ)", "Ngày (Giờ)", "Đêm (Giờ)", "OT (Giờ)", "Công", "Trạng thái"]
        csv_rows = [
            [
                r["attendanceDate"], r["employeeCode"], r["displayName"], r["branchCode"] or "",
                r["shiftCode"], round(r["totalWorkingMin"] / 60.0, 1), round(r["dayMin"] / 60.0, 1),
                round(r["nightMin"] / 60.0, 1), round(r["otMin"] / 60.0, 1),
                round(float(r["totalManDay"]), 2), r["punchStatusFlag"] or "",
            ]
            for r in rows_data
        ]
        return _csv_response("pmk_gio_cong.csv", headers, csv_rows, grid="workhours", role=user.role_code)

    @application.get("/export/summary")
    def export_summary(
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        include_demo: bool = Query(default=False),
        sort: str = Query(default="cong", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> StreamingResponse:
        rows_all: list[dict[str, Any]] = []
        pg = 1
        while len(rows_all) < MAX_EXPORT_ROWS:
            batch = fetch_employee_summary_page(
                engine, branches=branch, search=q, include_demo=include_demo, page=pg, page_size=200,
                sort=sort, sort_dir=dir,
            )
            rows_all.extend(batch["rows"])
            if not batch.get("has_next"):
                break
            pg += 1
        rows_all = rows_all[:MAX_EXPORT_ROWS]
        headers = ["Mã NV", "Họ tên", "Chi nhánh", "Ngày", "Ca", "Tổng Công", "Tổng (Giờ)", "Ngày (Giờ)", "Đêm (Giờ)", "OT (Giờ)", "Ngoại lệ"]
        csv_rows = [
            [
                r["employeeCode"], r["displayName"], r["branchCode"], r["workdayCount"], r["shiftCount"],
                round(float(r["totalManDay"]), 2), round(r["totalWorkingMin"] / 60.0, 1),
                round(r["dayMin"] / 60.0, 1), round(r["nightMin"] / 60.0, 1),
                round(r["otMin"] / 60.0, 1), r["exceptionCount"],
            ]
            for r in rows_all
        ]
        return _csv_response("pmk_tong_hop_nv.csv", headers, csv_rows, grid="summary", role=user.role_code)

    @application.get("/export/risk")
    def export_risk(
        branch: list[str] = Query(default=[]),
        flag: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        include_demo: bool = Query(default=False),
        sort: str = Query(default="date", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> StreamingResponse:
        rows_data: list[dict[str, Any]] = []
        page_num = 1
        while len(rows_data) < MAX_EXPORT_ROWS:
            batch = fetch_risk_queue_page(
                engine, branches=branch, flags=flag, search=q, start_date=start_date, end_date=end_date,
                years=year, months=month, include_demo=include_demo, page=page_num, page_size=200,
                sort=sort, sort_dir=dir,
            )
            rows_data.extend(batch["rows"])
            if not batch["has_next"]:
                break
            page_num += 1
        rows_data = rows_data[:MAX_EXPORT_ROWS]
        headers = ["Ngày", "Mã NV", "Họ tên", "Chi nhánh", "Ca", "Giờ", "Cờ cảnh báo", "Nguồn"]
        csv_rows = [
            [
                r["attendanceDate"], r["employeeCode"], r["displayName"], r["branchCode"] or "",
                r["shiftCode"], round(r["totalWorkingMin"] / 60.0, 1), r["punchStatusFlag"], r["dataKind"],
            ]
            for r in rows_data
        ]
        return _csv_response("pmk_canh_bao.csv", headers, csv_rows, grid="risk", role=user.role_code)

    @application.get("/export/fraud")
    def export_fraud(
        branch: list[str] = Query(default=[]),
        tier: list[str] = Query(default=[]),
        rclass: list[str] = Query(default=[]),
        signal: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        start_date: str = Query(default="", max_length=10),
        end_date: str = Query(default="", max_length=10),
        year: list[int] = Query(default=[]),
        month: list[int] = Query(default=[]),
        sort: str = Query(default="score", max_length=20),
        dir: str = Query(default="desc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        engine: Engine = Depends(get_engine),
    ) -> StreamingResponse:
        rows_data: list[dict[str, Any]] = []
        page_num = 1
        while len(rows_data) < MAX_EXPORT_ROWS:
            batch = fetch_fraud_signals_page(
                engine, branches=branch, tiers=tier, rclasses=rclass, signals=signal, search=q,
                start_date=start_date, end_date=end_date, years=year, months=month,
                page=page_num, page_size=200, sort=sort, sort_dir=dir,
            )
            rows_data.extend(batch["rows"])
            if not batch["has_next"]:
                break
            page_num += 1
        rows_data = rows_data[:MAX_EXPORT_ROWS]
        headers = ["Điểm", "Mức", "Phân loại", "Ngày", "Mã NV", "Họ tên", "Chi nhánh", "Ca", "Quẹt", "Biên độ (Giờ)", "Trả (Giờ)", "Tín hiệu"]
        csv_rows = [
            [
                r["riskScore"], r["riskTier"], r["riskClass"], r["attendanceDate"], r["employeeCode"],
                r["displayName"], r["branchCode"], r["shiftCode"], r["rawPunchCount"],
                round(r["rawSpanMin"] / 60.0, 1), round(r["paidMin"] / 60.0, 1), r["signalCodes"],
            ]
            for r in rows_data
        ]
        return _csv_response("pmk_can_kiem_tra.csv", headers, csv_rows, grid="fraud", role=user.role_code)

    @application.get("/export/directory")
    def export_directory(
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        include_demo: bool = Query(default=False),
        sort: str = Query(default="code", max_length=20),
        dir: str = Query(default="asc", max_length=10),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> StreamingResponse:
        dir_rows: list[dict[str, Any]] = []
        pg = 1
        while len(dir_rows) < MAX_EXPORT_ROWS:
            batch = fetch_directory_page(
                engine, branches=branch, search=q, include_demo=include_demo, page=pg, page_size=200,
                sort=sort, sort_dir=dir,
            )
            dir_rows.extend(batch["rows"])
            if not batch.get("has_next"):
                break
            pg += 1
        dir_rows = dir_rows[:MAX_EXPORT_ROWS]
        headers = ["Mã NV", "Họ tên", "Chi nhánh", "Phòng ban", "Chức vụ", "Hoạt động"]
        csv_rows = [
            [r["employeeCode"], r["displayName"], r["branchCode"] or "", r["deptName"] or "", r["title"] or "", r["isActive"]]
            for r in dir_rows
        ]
        return _csv_response("pmk_danh_ba.csv", headers, csv_rows, grid="directory", role=user.role_code)

    @application.get("/export/tong-cong")
    def export_tong_cong(
        year: int = Query(default=2026, ge=2020, le=2100),
        month: int = Query(default=12, ge=1, le=12),
        branch: list[str] = Query(default=[]),
        q: str = Query(default="", max_length=50),
        include_demo: bool = Query(default=False),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> StreamingResponse:
        matrix = fetch_tong_cong_matrix(
            engine, year=year, month=month, branches=branch, search=q, include_demo=include_demo,
        )
        headers = ["Mã NV", "Họ tên", "Chi nhánh"] + [f"Ngày {d}" for d in matrix["days"]] + ["Tổng (Giờ)", "Ngày (Giờ)", "Đêm (Giờ)", "OT (Giờ)", "Công"]
        csv_rows: list[list[Any]] = []
        for grp in matrix["groups"]:
            for e in grp["employees"]:
                day_vals = [round(e["dailyHours"][d], 1) if e["dailyHours"].get(d, 0) > 0 else "" for d in matrix["days"]]
                csv_rows.append(
                    [e["employeeCode"], e["displayName"], e["branchCode"]]
                    + day_vals
                    + [round(e["totalHours"], 1), round(e["dayHours"], 1), round(e["nightHours"], 1), round(e["otHours"], 1), round(e["totalManDay"], 2)]
                )
        fname = f"pmk_tong_cong_{year}_{month:02d}.csv"
        return _csv_response(fname, headers, csv_rows, grid="tong_cong", role=user.role_code)

    @application.get("/dq", response_class=HTMLResponse)
    def dq_scorecard(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request=request,
            name="dq.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "dq",
                "page_title": "DQ Scorecard",
                "dq": fetch_dq_scorecard(engine),
            },
        )

    @application.get("/export/phase1.xlsx")
    def export_phase1_xlsx(
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> Response:
        import openpyxl

        wb = openpyxl.Workbook()
        # 1. Summary
        ws_sum = wb.active
        ws_sum.title = "Summary"
        ws_sum.append(["Mã NV", "Họ tên", "Chi nhánh", "Ngày", "Ca", "Tổng Công", "Tổng (Giờ)", "Ngày (Giờ)", "Đêm (Giờ)", "OT (Giờ)", "Ngoại lệ"])
        sum_rows: list[dict[str, Any]] = []
        pg = 1
        while len(sum_rows) < MAX_EXPORT_ROWS:
            sum_batch = fetch_employee_summary_page(engine, include_demo=False, page=pg, page_size=200)
            sum_rows.extend(sum_batch["rows"])
            if not sum_batch.get("has_next"):
                break
            pg += 1
        for r in sum_rows[:MAX_EXPORT_ROWS]:
            ws_sum.append([
                sanitize_csv_cell(r["employeeCode"]), sanitize_csv_cell(r["displayName"]),
                sanitize_csv_cell(r["branchCode"]), r["workdayCount"], r["shiftCount"],
                round(float(r["totalManDay"]), 2), round(r["totalWorkingMin"] / 60.0, 1),
                round(r["dayMin"] / 60.0, 1), round(r["nightMin"] / 60.0, 1),
                round(r["otMin"] / 60.0, 1), r["exceptionCount"],
            ])

        # 2. Detail (capped at MAX_EXPORT_ROWS)
        ws_det = wb.create_sheet("Detail")
        ws_det.append(["Ngày", "Mã NV", "Họ tên", "Chi nhánh", "Ca", "Tổng (Giờ)", "Ngày (Giờ)", "Đêm (Giờ)", "OT (Giờ)", "Công", "Trạng thái"])
        det_rows: list[dict[str, Any]] = []
        pg = 1
        while len(det_rows) < MAX_EXPORT_ROWS:
            b = fetch_daily_attendance_page(engine, include_demo=False, page=pg, page_size=200)
            det_rows.extend(b["rows"])
            if not b["has_next"]:
                break
            pg += 1
        det_rows = det_rows[:MAX_EXPORT_ROWS]
        for r in det_rows:
            ws_det.append([
                str(r["attendanceDate"]), sanitize_csv_cell(r["employeeCode"]),
                sanitize_csv_cell(r["displayName"]), sanitize_csv_cell(r["branchCode"] or ""),
                sanitize_csv_cell(r["shiftCode"]), round(r["totalWorkingMin"] / 60.0, 1),
                round(r["dayMin"] / 60.0, 1), round(r["nightMin"] / 60.0, 1),
                round(r["otMin"] / 60.0, 1), round(float(r["totalManDay"]), 2),
                sanitize_csv_cell(r["punchStatusFlag"] or ""),
            ])

        # 3. Tổng Công (Hours by employee / day 1..31 matrix)
        ws_tc = wb.create_sheet("Tổng Công")
        tc = fetch_tong_cong_matrix(engine, include_demo=False)
        tc_days = tc.get("days", [])
        ws_tc.append(["Chi nhánh", "Mã NV", "Họ tên", "Tổng (Giờ)", "Tổng Công", *[f"N{d}" for d in tc_days]])
        for grp in tc.get("groups", []):
            for emp in grp.get("employees", []):
                day_map = emp.get("dailyHours") or emp.get("dayHoursMap") or emp.get("days") or {}
                ws_tc.append([
                    sanitize_csv_cell(emp.get("branchCode") or grp.get("branchCode") or ""),
                    sanitize_csv_cell(emp["employeeCode"]),
                    sanitize_csv_cell(emp["displayName"]),
                    round(float(emp.get("totalHours", 0.0)), 1),
                    round(float(emp.get("totalManDay", 0.0)), 2),
                    *[round(float(day_map.get(d, 0.0) or 0.0), 1) for d in tc_days],
                ])

        # 4. Rule Trace (SSOT from hr.vwBrdEmployeeOverrideCurrent)
        brd_ssot = fetch_brd_ssot_config(engine)
        auto_10h_codes = brd_ssot["auto_10h_codes"]
        ws_rt = wb.create_sheet("Rule Trace")
        ws_rt.append(["Ngày", "Mã NV", "Ca", "Tổng (Phút)", "OT (Phút)", "Đêm (Phút)", "Trạng thái", "Quy tắc áp dụng"])
        for r in det_rows:
            rules = []
            if str(r["employeeCode"]).strip().upper() in auto_10h_codes:
                rules.append("BRD_AUTO_10H")
            if r["shiftCode"] and "TX" in str(r["shiftCode"]).upper():
                rules.append("TX_600M_FLOOR")
            if (r.get("otMin") or 0) > 0:
                rules.append(f"OT+{r['otMin']}p")
            if (r.get("nightMin") or 0) > 0:
                rules.append(f"NIGHT+{r['nightMin']}p")
            rules.append("4P_SPLIT_BREAK" if r.get("punchStatusFlag") == "4 Punches" else (r.get("punchStatusFlag") or "STANDARD"))
            ws_rt.append([
                str(r["attendanceDate"]), sanitize_csv_cell(r["employeeCode"]),
                sanitize_csv_cell(r["shiftCode"]), r["totalWorkingMin"],
                r.get("otMin") or 0, r.get("nightMin") or 0,
                sanitize_csv_cell(r.get("punchStatusFlag") or ""),
                sanitize_csv_cell(", ".join(rules)),
            ])

        # 5. Discrepancy (ATTENTION + ESCALATION)
        ws_dis = wb.create_sheet("Discrepancy")
        ws_dis.append(["Tầng", "Lý do", "Ngày", "Mã NV", "Chi nhánh", "Ca", "Trạng thái", "Công"])
        for tier_name in ("ATTENTION", "ESCALATION"):
            q_rows: list[dict[str, Any]] = []
            pg = 1
            while len(q_rows) < MAX_EXPORT_ROWS:
                q_batch = fetch_risk_queue_page(engine, tier=tier_name, include_demo=False, page=pg, page_size=200)
                q_rows.extend(q_batch["rows"])
                if not q_batch.get("has_next"):
                    break
                pg += 1
            for r in q_rows[:MAX_EXPORT_ROWS]:
                ws_dis.append([
                    sanitize_csv_cell(r.get("reviewTier") or tier_name),
                    sanitize_csv_cell(r.get("reviewReason") or ""),
                    str(r["attendanceDate"]), sanitize_csv_cell(r["employeeCode"]),
                    sanitize_csv_cell(r.get("branchCode") or ""),
                    sanitize_csv_cell(r.get("shiftCode") or ""),
                    sanitize_csv_cell(r.get("punchStatusFlag") or ""),
                    round(float(r.get("totalManDay") or 0.0), 2),
                ])

        buf = io.BytesIO()
        wb.save(buf)
        logger.info("xlsx_export workbook=phase1 role=%s detail_rows=%d", user.role_code, len(det_rows))
        return Response(
            content=buf.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": 'attachment; filename="pmk_phase1_report.xlsx"',
                "Cache-Control": "no-store, max-age=0",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/rules", response_class=HTMLResponse)
    def business_rules(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR", "EMPLOYEE")),
    ) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request=request,
            name="rules.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "rules",
                "page_title": "Quy tắc nghiệp vụ",
            },
        )

    def _parse_vn_local_iso(date_str: str, time_str: str) -> str:
        """Build an explicit Asia/Ho_Chi_Minh (+07:00) ISO timestamp on the server."""
        raw_d = date_str.strip()
        raw_t = time_str.strip()
        try:
            d = datetime.date.fromisoformat(raw_d)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Ngày không hợp lệ.") from exc
        parts = raw_t.split(":")
        if len(parts) not in (2, 3):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Giờ không hợp lệ (HH:MM).")
        try:
            hh, mm = int(parts[0]), int(parts[1])
            ss = int(parts[2]) if len(parts) == 3 else 0
            t = datetime.time(hh, mm, ss)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Giờ không hợp lệ (HH:MM).") from exc
        return f"{d.isoformat()}T{t.isoformat()}+07:00"

    def _map_pg_error(exc: DBAPIError) -> HTTPException:
        msg = str(getattr(exc, "orig", exc)).splitlines()[0]
        if "42501" in str(exc.orig) or "permission" in msg.lower() or "forbidden" in msg.lower() or "self-approval" in msg.lower() or "founder approval" in msg.lower():
            return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        if "40001" in str(exc.orig) or "55000" in str(exc.orig) or "stale revision" in msg.lower() or "already" in msg.lower() or "cannot be modified" in msg.lower() or "blocked" in msg.lower() or "duplicate key" in msg.lower():
            return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=msg)
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=msg)

    @application.get("/punches/{employee_code}/{attendance_date}", response_class=HTMLResponse)
    def punch_day_detail(
        request: Request,
        employee_code: str,
        attendance_date: str,
        msg: str = Query(default=""),
        err: str = Query(default=""),
        user: PortalUser = Depends(require_permission("punch:read")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        canonical_emp = enforce_self_scope(user, employee_code)
        try:
            att_date = datetime.date.fromisoformat(attendance_date.strip())
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Ngày không hợp lệ.") from exc
        forced_group = team_scope_group(user)
        if forced_group:
            all_groups = fetch_employee_day_schedule_groups(
                engine, employee_code=canonical_emp.upper(), attendance_date=att_date
            )
            if all_groups != {forced_group}:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Bạn chỉ có quyền xem chấm công thuộc đội {forced_group}.",
                )
            from app.drive_import import normalize_shift_code

            scope_res = fetch_prelim_review(
                engine,
                tab="all",
                group="ALL",
                date_from=att_date,
                date_to=att_date,
                query=canonical_emp.upper(),
                col_filters={"employeeCode": [canonical_emp.upper()]},
                include_filter_options=False,
                limit=200,
            )
            emp_day_rows = [
                r
                for r in scope_res.get("rows", [])
                if str(r.get("employeeCode", "")).strip().upper() == canonical_emp.upper()
            ]
            if not emp_day_rows or any(
                str(r.get("scheduleGroup") or "").strip().upper() != forced_group
                or normalize_shift_code(str(r.get("shiftCode", ""))) == "UNSCHEDULED"
                for r in emp_day_rows
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Bạn chỉ có quyền xem chấm công thuộc đội {forced_group}.",
                )
        detail = fetch_punch_day_detail(engine, canonical_emp, att_date)
        if not detail["employee"]:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy nhân viên.")
        settings = get_settings()
        history = fetch_adjustment_history(
            engine,
            employee_code=canonical_emp,
            limit=50,
            schedule_group=forced_group,
        )
        day_history = [h for h in history if h["attendanceDate"] == att_date]
        flags = {str(s.get("punchStatusFlag") or "") for s in detail["shifts"]}
        is_excess = "Excess Punches" in flags or "> 2 Shifts" in flags
        is_missed = any("Missed Clock" in f or f == "No Punch" for f in flags)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="punch_detail.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "risk",
                "page_title": f"Chấm công {canonical_emp.upper()} — {att_date.isoformat()}",
                "detail": detail,
                "day_history": day_history,
                "is_excess": is_excess,
                "is_missed": is_missed,
                "msg": msg.strip(),
                "err": err.strip(),
                "csrf_token": make_csrf_token(user, settings),
                "writes_enabled": settings.auth_mode == "iap" or settings.allow_local_dev_writes,
                "period_open": detail["period"]["periodStatus"] in {"OPEN", "REOPENED"},
            },
        )

    async def _read_form_dict(request: Request) -> dict[str, str]:
        ctype = (request.headers.get("content-type") or "").lower()
        if "application/json" in ctype:
            raw = await request.json()
            return {str(k): "" if v is None else str(v) for k, v in dict(raw).items()}
        body = (await request.body()).decode("utf-8", errors="replace")
        parsed = parse_qs(body, keep_blank_values=True)
        return {k: vals[0] if vals else "" for k, vals in parsed.items()}

    @application.post("/api/punches/propose")
    async def api_propose_punch(
        request: Request,
        user: PortalUser = Depends(require_permission("punch:adjust:propose")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        employee_code = form.get("employee_code", "")
        attendance_date = form.get("attendance_date", "")
        action_code = form.get("action_code", "")
        target_punch_id = form.get("target_punch_id", "")
        new_date = form.get("new_date", "")
        new_time = form.get("new_time", "")
        reason_code = form.get("reason_code", "")
        evidence_ref = form.get("evidence_ref", "")
        note = form.get("note", "")
        idempotency_key = form.get("idempotency_key", "")
        csrf_token = form.get("csrf_token", "")
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=csrf_token)
        try:
            att_date = datetime.date.fromisoformat(attendance_date.strip())
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Ngày không hợp lệ.") from exc
        emp_norm = employee_code.strip().upper()
        forced_group = team_scope_group(user)
        ro_engine = get_engine()
        if forced_group:
            all_groups = fetch_employee_day_schedule_groups(
                ro_engine, employee_code=emp_norm, attendance_date=att_date
            )
            if all_groups != {forced_group}:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Bạn chỉ có quyền đề xuất chỉnh chấm công thuộc đội {forced_group}.",
                )
            from app.drive_import import normalize_shift_code

            scope_res = fetch_prelim_review(
                ro_engine,
                tab="all",
                group="ALL",
                date_from=att_date,
                date_to=att_date,
                query=emp_norm,
                col_filters={"employeeCode": [emp_norm]},
                include_filter_options=False,
                limit=200,
            )
            emp_day_rows = [
                r
                for r in scope_res.get("rows", [])
                if str(r.get("employeeCode", "")).strip().upper() == emp_norm
            ]
            if not emp_day_rows or any(
                str(r.get("scheduleGroup") or "").strip().upper() != forced_group
                or normalize_shift_code(str(r.get("shiftCode", ""))) == "UNSCHEDULED"
                for r in emp_day_rows
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Bạn chỉ có quyền đề xuất chỉnh chấm công thuộc đội {forced_group}.",
                )
        act = action_code.strip().upper()
        tid = int(target_punch_id) if target_punch_id.strip().isdigit() else None
        if tid is not None:
            day_detail = fetch_punch_day_detail(ro_engine, emp_norm, att_date)
            allowed_punch_ids = {
                int(p["punchId"])
                for p in day_detail.get("punches", [])
                if p.get("punchId") is not None
            }
            if tid not in allowed_punch_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Lượt chấm không thuộc nhân viên hoặc ngày đang khai báo.",
                )
        new_iso = _parse_vn_local_iso(new_date or att_date.isoformat(), new_time) if act in {"ADD", "RETIME"} else None
        idem = idempotency_key.strip() or str(uuid.uuid4())
        try:
            res = propose_punch_adjustment(
                get_write_engine(),
                employee_code=emp_norm,
                attendance_date=att_date,
                action_code=act,
                target_punch_id=tid,
                new_punch_date_iso=new_iso,
                reason_code=reason_code,
                evidence_ref=evidence_ref,
                note=note,
                actor_email=user.email,
                actor_role=user.role_code,
                idempotency_key=idem,
            )
        except DBAPIError as exc:
            raise _map_pg_error(exc) from exc
        logger.info("punch_adjust_propose emp=%s date=%s action=%s brdPass=%s actorRole=%s", employee_code.upper(), att_date, act, res["brdPass"], user.role_code)
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({**res, "adjustmentKey": str(res["adjustmentKey"])})
        tag = "ĐẠT BRD (chờ OPS_PAYROLL/FOUNDER)" if res["brdPass"] else f"KHÔNG ĐẠT BRD ({res['brdViolationCodes']}) — CHỜ FOUNDER"
        return RedirectResponse(
            url=f"/punches/{employee_code.upper()}/{att_date.isoformat()}?msg={tag}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/punches/decide")
    async def api_decide_punch(
        request: Request,
        user: PortalUser = Depends(require_permission("punch:adjust:approve")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        adjustment_key = form.get("adjustment_key", "")
        try:
            expected_revision = int(form.get("expected_revision", "0"))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Revision không hợp lệ.") from exc
        decision = form.get("decision", "")
        decision_note = form.get("decision_note", "")
        csrf_token = form.get("csrf_token", "")
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=csrf_token)
        try:
            res = decide_punch_adjustment(
                get_write_engine(),
                adjustment_key=adjustment_key,
                expected_revision=expected_revision,
                decision=decision,
                decision_note=decision_note,
                actor_email=user.email,
                actor_role=user.role_code,
            )
        except DBAPIError as exc:
            raise _map_pg_error(exc) from exc
        logger.info("punch_adjust_decide key=%s decision=%s rev=%s actorRole=%s", adjustment_key, decision.upper(), res["revision"], user.role_code)
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({**res, "adjustmentKey": str(res["adjustmentKey"])})
        return RedirectResponse(
            url=f"/adjustments?msg=Đã cập nhật {res['statusCode']} (rev {res['revision']})",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/punches/revoke")
    async def api_revoke_punch(
        request: Request,
        user: PortalUser = Depends(require_permission("punch:adjust:history")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        adjustment_key = form.get("adjustment_key", "")
        try:
            expected_revision = int(form.get("expected_revision", "0"))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Revision không hợp lệ.") from exc
        decision_note = form.get("decision_note", "")
        csrf_token = form.get("csrf_token", "")
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=csrf_token)
        try:
            res = revoke_punch_adjustment(
                get_write_engine(),
                adjustment_key=adjustment_key,
                expected_revision=expected_revision,
                decision_note=decision_note,
                actor_email=user.email,
                actor_role=user.role_code,
            )
        except DBAPIError as exc:
            raise _map_pg_error(exc) from exc
        logger.info("punch_adjust_revoke key=%s rev=%s actorRole=%s", adjustment_key, res["revision"], user.role_code)
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({**res, "adjustmentKey": str(res["adjustmentKey"])})
        return RedirectResponse(
            url=f"/adjustments?msg=Đã thu hồi điều chỉnh (rev {res['revision']})",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/sync", response_class=HTMLResponse)
    def sync_page(
        request: Request,
        msg: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        return TEMPLATES.TemplateResponse(
            request=request,
            name="sync.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "sync",
                "page_title": "Đồng bộ MITA",
                "msg": msg,
                "panel": fetch_mita_sync_panel(engine),
                "writes_enabled": _ui_writes_enabled(settings),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.get("/partials/sync-badge", response_class=HTMLResponse)
    def partial_sync_badge(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        can_trigger = bool(
            _ui_writes_enabled(settings) and user.role_code in ("FOUNDER", "HR", "OPS_PAYROLL")
        )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/sync_badge.html",
            context={
                "request": request,
                "sync": fetch_mita_sync_status(engine),
                "can_trigger_sync": can_trigger,
                "csrf_token": make_csrf_token(user, settings) if can_trigger else "",
            },
        )

    @application.get("/partials/sync-panel", response_class=HTMLResponse)
    def partial_sync_panel(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/sync_panel.html",
            context={
                "request": request,
                "user": user,
                "panel": fetch_mita_sync_panel(engine),
                "writes_enabled": _ui_writes_enabled(settings),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.post("/api/sync/request")
    async def api_request_mita_sync(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        csrf_token = form.get("csrf_token", "")
        reason = form.get("reason", "MANUAL_UI")
        scope_start_raw = form.get("scope_start", "").strip()
        scope_end_raw = form.get("scope_end", "").strip()
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=csrf_token)
        # Hard backend gate: ALL 4 branches (CN1..CN4) of yesterday's week must be APPROVED before pulling MITA
        gate = fetch_target_week_approval_gate(get_engine())
        if not gate["allApproved"]:
            pending_txt = ", ".join(gate["pendingBranches"])
            block_msg = (
                f"⚠ Chưa thể Update from MITA: cần duyệt đủ 4 CN của Tuần {gate['targetWeekNum']} "
                f"({gate['approvedCount']}/{gate['requiredCount']} đã duyệt). Chưa duyệt: {pending_txt}."
            )
            return RedirectResponse(
                url=f"/lich?{urlencode({'group': 'KHO_HANG', 'week': gate['targetWeekStart'].isoformat(), 'msg': block_msg})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        scope_start: datetime.date | None = None
        scope_end: datetime.date | None = None
        if scope_start_raw or scope_end_raw:
            try:
                scope_start = datetime.date.fromisoformat(scope_start_raw)
                scope_end = datetime.date.fromisoformat(scope_end_raw)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Khoảng ngày không hợp lệ (YYYY-MM-DD).",
                ) from exc
        try:
            res = request_mita_sync(
                get_write_engine(),
                actor_email=user.email,
                actor_role=user.role_code,
                reason=reason,
                scope_start=scope_start,
                scope_end=scope_end,
            )
        except DBAPIError as exc:
            raise _map_pg_error(exc) from exc
        triggered = False
        if settings.allow_local_dev_writes and not os.environ.get("K_SERVICE"):
            pg_url = (
                os.environ.get("SYNC_PG_URL")
                or os.environ.get("WRITE_DATABASE_URL")
                or os.environ.get("DATABASE_URL")
                or ""
            )
            log_path = Path("/tmp/hrportal_sync_once.log")
            cmd = [sys.executable, "-m", "ingest.mitaco.syncDaemon", "--once"]
            if pg_url:
                cmd.extend(["--pg-url", pg_url])
            try:
                log_fh = log_path.open("a", encoding="utf-8")
                subprocess.Popen(
                    cmd,
                    cwd=str(APP_DIR.parent),
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                log_fh.close()
                triggered = True
            except OSError:
                logger.exception("Failed to spawn local syncDaemon --once")
        msg_text = str(res["message"])
        if triggered:
            msg_text += f" — Đã kích hoạt đồng bộ Tuần {gate['targetWeekNum']} (chỉ đọc)."
        referer = request.headers.get("Referer", "").strip()
        dest_path = "/sync"
        if referer:
            parsed_ref = urlsplit(referer)
            if parsed_ref.path and parsed_ref.path.startswith("/") and not parsed_ref.path.startswith("/api/"):
                dest_path = parsed_ref.path
        if dest_path == "/sync":
            dest_url = f"/sync?{urlencode({'msg': msg_text, 'sync_msg': msg_text})}"
        else:
            dest_url = f"{dest_path}?{urlencode({'sync_msg': msg_text})}"
        logger.info(
            "mita_sync_request id=%s status=%s coalesced=%s triggered=%s actorRole=%s",
            res["requestId"],
            res["statusCode"],
            res["coalesced"],
            triggered,
            user.role_code,
        )
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse(
                {
                    "requestId": int(res["requestId"]),
                    "statusCode": res["statusCode"],
                    "coalesced": bool(res["coalesced"]),
                    "triggered": triggered,
                    "requestedDate": res["requestedDate"].isoformat() if res.get("requestedDate") else None,
                    "message": msg_text,
                }
            )
        return RedirectResponse(
            url=dest_url,
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/aliases", response_class=HTMLResponse)
    def aliases_page(
        request: Request,
        msg: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        return TEMPLATES.TemplateResponse(
            request=request,
            name="aliases.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "aliases",
                "page_title": "Alias nhân sự",
                "msg": msg,
                "data": fetch_alias_dashboard(engine),
                "mita_unmapped": fetch_mita_unmapped_employees(engine),
                "writes_enabled": _ui_writes_enabled(settings),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.post("/api/aliases/employee/create")
    async def api_create_employee_alias(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            res = upsert_employee_preferred_alias(
                get_write_engine(),
                employee_code=form.get("employee_code", ""),
                display_name=form.get("display_name", ""),
                alias_raw=form.get("alias_raw", ""),
                branch_code=form.get("branch_code", ""),
                dept_name=form.get("dept_name", ""),
                device_code=form.get("device_code", ""),
                actor_email=user.email,
                actor_role=user.role_code,
            )
            verb = "Đã thêm nhân viên mới" if res.get("actionCode") == "CREATED" else "Đã map/cập nhật alias cho"
            msg = f"✓ {verb} {res['employeeCode']} ({res['aliasRaw']})."
        except DBAPIError as exc:
            orig = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể thêm nhân viên: {orig}"
        return RedirectResponse(
            url=f"/aliases?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/aliases/learn")
    async def api_learn_alias(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        eff_raw = form.get("effective_from", "").strip()
        try:
            eff_from = datetime.date.fromisoformat(eff_raw) if eff_raw else datetime.date.today()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày hiệu lực không hợp lệ (YYYY-MM-DD).",
            ) from exc
        raw_bid = form.get("branch_id", "").strip()
        branch_id = int(raw_bid) if raw_bid.isdigit() else None
        try:
            res = learn_employee_alias(
                get_write_engine(),
                employee_code=form.get("employee_code", ""),
                alias_raw=form.get("alias_raw", ""),
                branch_id=branch_id,
                effective_from=eff_from,
                actor_email=user.email,
                actor_role=user.role_code,
            )
        except DBAPIError as exc:
            raise _map_pg_error(exc) from exc
        msg = f"Đã lưu alias #{res['aliasId']} (đã xử lý {res['resolvedCount']} dòng chờ)."
        return RedirectResponse(
            url=f"/aliases?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/aliases/{alias_id}/prefer")
    async def api_prefer_alias(
        alias_id: int,
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        raw_date = form.get("effective_from", "").strip()
        try:
            eff_from = datetime.date.fromisoformat(raw_date) if raw_date else datetime.date.today()
        except ValueError:
            eff_from = datetime.date.today()
        try:
            res = set_preferred_display_alias(
                get_write_engine(),
                alias_id=alias_id,
                effective_from=eff_from,
                actor_email=user.email,
                actor_role=user.role_code,
            )
        except DBAPIError as exc:
            raise _map_pg_error(exc) from exc
        msg = f"Đã đặt ★ '{res['aliasRaw']}' làm tên hiển thị ưu tiên trên /lich."
        return RedirectResponse(
            url=f"/aliases?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/aliases/{alias_id}/update")
    async def api_update_alias(
        alias_id: int,
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        eff_from_raw = form.get("effective_from", "").strip()
        eff_to_raw = form.get("effective_to", "").strip()
        try:
            eff_from = datetime.date.fromisoformat(eff_from_raw) if eff_from_raw else datetime.date.today()
            eff_to = datetime.date.fromisoformat(eff_to_raw) if eff_to_raw else datetime.date(9999, 12, 31)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày hiệu lực không hợp lệ.",
            ) from exc
        try:
            res = update_employee_alias(
                get_write_engine(),
                alias_id=alias_id,
                new_alias_raw=form.get("alias_raw", ""),
                branch_code=form.get("branch_code", ""),
                effective_from=eff_from,
                effective_to=eff_to,
                is_preferred=(form.get("is_preferred", "") == "1"),
                actor_email=user.email,
                actor_role=user.role_code,
                dept_name=form.get("dept_name", ""),
            )
            action_vn = "Đã xoay SCD2 (giữ lịch sử cũ)" if res["actionTaken"] == "SCD2_ROTATED" else "Đã cập nhật"
            msg = f"✓ {action_vn}: alias #{res['aliasId']} ('{res['aliasRaw']}')."
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật alias: {orig_msg}"
        return RedirectResponse(
            url=f"/aliases?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/aliases/{alias_id}/retire")
    async def api_retire_alias(
        alias_id: int,
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        end_raw = form.get("end_date", "").strip()
        try:
            end_dt = datetime.date.fromisoformat(end_raw) if end_raw else None
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày kết thúc không hợp lệ.",
            ) from exc
        try:
            res = retire_employee_alias(
                get_write_engine(),
                alias_id=alias_id,
                end_date=end_dt,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = f"✓ Đã ngừng hiệu lực alias #{res['aliasId']} tại ngày {res['effectiveTo']} (giữ nguyên lịch sử SCD2)."
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể ngừng hiệu lực alias: {orig_msg}"
        return RedirectResponse(
            url=f"/aliases?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/aliases/queue/{queue_id}/resolve")
    async def api_resolve_alias_queue(
        queue_id: int,
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        eff_raw = form.get("effective_from", "").strip()
        try:
            eff_from = datetime.date.fromisoformat(eff_raw) if eff_raw else None
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày hiệu lực không hợp lệ.",
            ) from exc
        try:
            res = resolve_alias_queue(
                get_write_engine(),
                queue_id=queue_id,
                employee_code=form.get("employee_code", ""),
                effective_from=eff_from,
                is_preferred=(form.get("is_preferred", "") == "1"),
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = f"✓ Đã xử lý hàng đợi #{res['queueId']} → alias #{res['aliasId']}."
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể xử lý hàng đợi: {orig_msg}"
        return RedirectResponse(
            url=f"/aliases?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/lich/export.png")
    def export_schedule_png_route(
        branch: str = Query(default="CN1"),
        week: str = Query(default=""),
        group: str = Query(default="KHO_HANG"),
        add: list[str] = Query(default=[]),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> Response:
        from app.schedule_png import render_schedule_png
        week_date: datetime.date | None = None
        if week.strip():
            try:
                week_date = datetime.date.fromisoformat(week.strip())
            except ValueError:
                week_date = None
        safe_branch = "".join(ch for ch in branch.strip().upper() if ch.isalnum())[:12] or "CN1"
        safe_group = "BAN_HANG" if group.strip().upper() == "BAN_HANG" else "KHO_HANG"
        if safe_group == "BAN_HANG":
            matrix = fetch_schedule_matrix_unified(
                engine,
                week_start=week_date,
                schedule_group=safe_group,
                added_shifts=add,
            )
            fname = f"lich_ban_hang_ALL_{matrix['activeWeek']}.png"
        else:
            matrix = fetch_schedule_matrix(
                engine,
                branch_code=safe_branch,
                week_start=week_date,
                added_shifts=add,
                schedule_group=safe_group,
            )
            fname = f"lich_{safe_group.lower()}_{matrix['activeBranch']}_{matrix['activeWeek']}.png"
        png_bytes = render_schedule_png(matrix)
        return Response(
            content=png_bytes,
            media_type="image/png",
            headers={
                "Content-Disposition": f'attachment; filename="{fname}"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/lich", response_class=HTMLResponse)
    def schedule_page(
        request: Request,
        branch: str = Query(default="CN1"),
        week: str = Query(default=""),
        group: str = Query(default="KHO_HANG"),
        add: list[str] = Query(default=[]),
        version_id: int | None = Query(default=None),
        msg: str = Query(default=""),
        lock_check: str = Query(default=""),
        lock_branch: str = Query(default=""),
        lock_mode: str = Query(default="LOCK"),
        retry_sync: str = Query(default="0"),
        focus_emp: str = Query(default="", max_length=40),
        focus_date: str = Query(default="", max_length=20),
        return_to: str = Query(default="", max_length=900),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        week_date: datetime.date | None = None
        if week.strip():
            try:
                week_date = datetime.date.fromisoformat(week.strip())
            except ValueError:
                week_date = None
        safe_branch = branch.strip().upper() or "CN1"
        safe_group = "BAN_HANG" if group.strip().upper() == "BAN_HANG" else "KHO_HANG"
        grp_title = "Bán Hàng" if safe_group == "BAN_HANG" else "Kho Hàng"
        matrix_data = (
            fetch_schedule_matrix_unified(
                engine,
                week_start=week_date,
                schedule_group=safe_group,
                added_shifts=add,
            )
            if safe_group == "BAN_HANG"
            else fetch_schedule_matrix(
                engine,
                branch_code=safe_branch,
                week_start=week_date,
                added_shifts=add,
                schedule_group=safe_group,
            )
        )
        today_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).date()
        locked_payroll_months = {
            p["periodMonth"] for p in fetch_payroll_period_summary(engine) if p.get("periodStatus") == "LOCKED"
        }
        lock_verify: dict[str, Any] | None = None
        if lock_check.strip() and user.role_code in ("FOUNDER", "HR"):
            try:
                lc_date = datetime.date.fromisoformat(lock_check.strip())
                raw_lb = lock_branch.strip().upper() or safe_branch
                is_all = raw_lb == "ALL"
                lc_branches = list(matrix_data.get("branches") or ["CN1", "CN2", "CN3", "CN4"]) if is_all else [raw_lb]
                items = check_schedule_day_lock_status(
                    engine, branch_codes=lc_branches, attendance_date=lc_date
                )
                lv_mode = "UNLOCK" if lock_mode.strip().upper() == "UNLOCK" else "LOCK"
                all_approved = bool(items) and all(it.get("allGroupsApproved") for it in items)
                total_punches = sum(int(it.get("mitaPunchCount") or 0) for it in items)
                total_approved_dec = sum(int(it.get("approvedDecisionCount") or 0) for it in items)
                sync_queued_msg = ""
                # Lock button strictly locks/unlocks editing — does NOT trigger MITA / so-bo sync.
                # Only trigger sync when user explicitly clicks retry_sync=1.
                if (
                    lv_mode == "LOCK"
                    and all_approved
                    and retry_sync == "1"
                    and settings.allow_local_dev_writes
                ):
                    try:
                        req = request_mita_sync(
                            get_write_engine(),
                            actor_email=user.email,
                            actor_role=user.role_code,
                            reason="PRE_LOCK_VERIFY",
                            scope_start=lc_date,
                            scope_end=lc_date,
                        )
                        sync_queued_msg = f"↻ Đã gửi yêu cầu đồng bộ MITA (#{req['requestId']})."
                    except DBAPIError:
                        sync_queued_msg = "⚠ Không gửi được yêu cầu đồng bộ LAN (kiểm tra /sync)."
                lock_verify = {
                    "attendanceDate": lc_date,
                    "isAll": is_all,
                    "branchCodes": lc_branches,
                    "branchLabel": "CN1–CN4" if is_all else lc_branches[0],
                    "mode": lv_mode,
                    "items": items,
                    "allApproved": all_approved,
                    "totalPunches": total_punches,
                    "totalApprovedDecisions": total_approved_dec,
                    "syncQueuedMsg": sync_queued_msg,
                }
            except (ValueError, DBAPIError):
                lock_verify = None
        safe_focus_emp = re.sub(r"[^A-Za-z0-9_-]", "", focus_emp.strip().upper())[:40]
        safe_focus_date = ""
        focus_date_fmt = ""
        if focus_date.strip():
            try:
                _fd = datetime.date.fromisoformat(focus_date.strip())
                safe_focus_date = _fd.isoformat()
                focus_date_fmt = _fd.strftime("%d/%m/%Y")
            except ValueError:
                safe_focus_date = ""
        safe_return_to = sanitize_return_to(return_to)
        _wk_days = list(matrix_data.get("days") or [])
        mita_days = (
            fetch_mita_punch_days(
                engine,
                date_from=_wk_days[0],
                date_to=_wk_days[-1],
                branch_code="" if safe_group == "BAN_HANG" else str(matrix_data.get("activeBranch") or safe_branch),
            )
            if _wk_days
            else set()
        )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="schedule.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "lich",
                "active_group": safe_group,
                "page_title": f"Lịch xoay ca · {grp_title}",
                "msg": msg,
                "lock_verify": lock_verify,
                "mita_days": mita_days,
                "focus_emp": safe_focus_emp,
                "focus_date": safe_focus_date,
                "focus_date_fmt": focus_date_fmt,
                "return_to": safe_return_to,
                "target_map": fetch_shift_target_headcounts(engine),
                "unresolved_items": fetch_unresolved_schedule_employees(
                    engine,
                    branch_code=None if safe_group == "BAN_HANG" else str(matrix_data.get("activeBranch") or ""),
                    schedule_group=safe_group,
                ),
                "matrix": matrix_data,
                "today_vn": today_vn,
                "locked_payroll_months": locked_payroll_months,
                "data": fetch_schedule_dashboard(engine, version_id=version_id),
                "rotation_patterns": fetch_rotation_pattern_options(engine),
                "writes_enabled": _ui_writes_enabled(settings),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.get("/partials/lich/employees/search", response_class=HTMLResponse)
    def partial_schedule_employee_search(
        request: Request,
        q: str = Query(default=""),
        picker_id: str = Query(default="picker"),
        field_name: str = Query(default="employee_code"),
        branch_code: str = Query(default=""),
        attendance_date: str = Query(default=""),
        employee_code: str = Query(default=""),
        new_employee_code: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        safe_field = "new_employee_code" if field_name == "new_employee_code" else "employee_code"
        selected_code = new_employee_code if safe_field == "new_employee_code" else employee_code
        as_of: datetime.date | None = None
        if attendance_date.strip():
            try:
                as_of = datetime.date.fromisoformat(attendance_date.strip())
            except ValueError:
                as_of = None
        safe_picker_id = "".join(ch for ch in picker_id if ch.isalnum() or ch in ("-", "_"))[:64] or "picker"
        employees = search_schedule_employee_aliases(
            engine,
            query=q[:50],
            selected_code=selected_code,
            branch_code=branch_code,
            attendance_date=as_of,
            limit=20,
        )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/schedule_employee_results.html",
            context={
                "request": request,
                "picker_id": safe_picker_id,
                "field_name": safe_field,
                "employees": employees,
                "branch_code": branch_code.strip().upper(),
                "writes_enabled": _ui_writes_enabled(settings),
            },
        )

    @application.get("/partials/lich/cell/add", response_class=HTMLResponse)
    def partial_schedule_cell_add(
        request: Request,
        version_id: str = Query(default="0"),
        shift_code: str = Query(...),
        attendance_date: str = Query(...),
        branch_code: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        as_of: datetime.date | None = None
        try:
            as_of = datetime.date.fromisoformat(attendance_date.strip())
        except ValueError:
            as_of = None
        raw_vid = (version_id or "").strip()
        resolved_vid = int(raw_vid) if raw_vid.isdigit() else 0
        if resolved_vid <= 0:
            if not settings.allow_local_dev_writes or as_of is None or not branch_code.strip():
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Không thể khởi tạo phiên bản lịch cho tuần trống này.",
                )
            resolved_vid = ensure_schedule_version(
                get_write_engine(),
                branch_code=branch_code.strip().upper(),
                attendance_date=as_of,
                actor_email=user.email,
                actor_role=user.role_code,
            )
        version_id = resolved_vid
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/schedule_cell_add.html",
            context={
                "request": request,
                "version_id": version_id,
                "shift_code": shift_code.strip().upper(),
                "attendance_date": attendance_date.strip(),
                "branch_code": branch_code.strip().upper(),
                "employees": search_schedule_employee_aliases(
                    engine,
                    branch_code=branch_code,
                    attendance_date=as_of,
                    limit=20,
                ),
                "writes_enabled": _ui_writes_enabled(settings),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.get("/partials/lich/cell/add-btn", response_class=HTMLResponse)
    def partial_schedule_cell_add_btn(
        request: Request,
        version_id: int = Query(...),
        shift_code: str = Query(...),
        attendance_date: str = Query(...),
        branch_code: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
    ) -> HTMLResponse:
        from urllib.parse import quote
        sc = shift_code.strip().upper()
        ad = attendance_date.strip()
        bc = branch_code.strip().upper()
        sc_esc = html.escape(sc)
        ad_esc = html.escape(ad)
        sc_url = quote(sc, safe="")
        ad_url = quote(ad, safe="")
        bc_url = quote(bc, safe="")
        return HTMLResponse(
            content=(
                f'<button type="button" class="lich-add-btn" '
                f'hx-get="/partials/lich/cell/add?version_id={int(version_id)}&amp;shift_code={sc_url}&amp;attendance_date={ad_url}&amp;branch_code={bc_url}" '
                f'hx-target="this" hx-swap="outerHTML" '
                f'title="Thêm nhân viên vào {sc_esc} ngày {ad_esc}">+</button>'
            )
        )

    def _make_add_confirm_token(
        *,
        settings: Settings,
        actor_email: str,
        version_id: int,
        shift_code: str,
        attendance_date: str,
        employee_code: str,
        cell_suffix: str,
        exp_ts: int,
    ) -> str:
        import hashlib
        import hmac
        msg = f"{exp_ts}|{actor_email}|{version_id}|{shift_code.upper()}|{attendance_date}|{employee_code.upper()}|{cell_suffix}".encode("utf-8")
        key = settings.effective_csrf_secret().encode("utf-8")
        sig = hmac.new(key, msg, hashlib.sha256).hexdigest()
        return f"{exp_ts}.{sig}"

    def _verify_add_confirm_token(
        *,
        token: str,
        settings: Settings,
        actor_email: str,
        version_id: int,
        shift_code: str,
        attendance_date: str,
        employee_code: str,
        cell_suffix: str,
    ) -> bool:
        import hmac
        import time
        parts = (token or "").split(".", 1)
        if len(parts) != 2 or not parts[0].isdigit():
            return False
        exp_ts = int(parts[0])
        if exp_ts < int(time.time()):
            return False
        expected = _make_add_confirm_token(
            settings=settings,
            actor_email=actor_email,
            version_id=version_id,
            shift_code=shift_code,
            attendance_date=attendance_date,
            employee_code=employee_code,
            cell_suffix=cell_suffix,
            exp_ts=exp_ts,
        )
        return hmac.compare_digest(token, expected)

    @application.get("/partials/lich/cell/diagnostics", response_class=HTMLResponse)
    def partial_schedule_cell_diagnostics(
        version_id: int = Query(...),
        shift_code: str = Query(...),
        attendance_date: str = Query(...),
        branch_code: str = Query(default=""),
        employee_code: str = Query(...),
        cell_suffix: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        try:
            adate = datetime.date.fromisoformat(attendance_date.strip())
        except ValueError:
            return HTMLResponse(content="")
        sc = shift_code.strip()
        bc = branch_code.strip().upper()
        emp_code = employee_code.strip().upper()
        if not emp_code:
            return HTMLResponse(content="")
        matches = search_schedule_employee_aliases(
            engine,
            query=emp_code,
            selected_code=emp_code,
            branch_code=bc,
            attendance_date=adate,
            limit=5,
        )
        emp = next((m for m in matches if m["employeeCode"].upper() == emp_code), None)
        emp_label = str(emp.get("aliasRaw") or emp.get("displayName") or emp_code) if emp else emp_code
        home_bc = str(emp.get("branchCode") or "").upper() if emp else ""
        is_cross = bool(bc and home_bc and home_bc not in ("?", "—") and home_bc != bc)
        diagnostics = fetch_schedule_cell_diagnostics(
            engine,
            version_id=version_id,
            shift_code=sc,
            attendance_date=adate,
            employee_code=emp_code,
            cell_suffix=cell_suffix.strip(),
        )
        blocks = [d for d in diagnostics if d["level"] == "BLOCK"]
        warn_priority = {
            "SHIFT_OVERLAP": 0,
            "REST_GAP_LT_12H": 1,
            "DOUBLE_SHIFT_SAME_DAY": 2,
            "VERSION_PUBLISHED_HR_EDIT": 3,
        }
        warns = sorted(
            (d for d in diagnostics if d["level"] == "WARN"),
            key=lambda d: warn_priority.get(str(d["code"]), 5),
        )
        if blocks:
            level = "BLOCK"
            summary = " · ".join(str(d["title"]) for d in blocks[:2])
            detail = str(blocks[0].get("detail") or "")
            cls = "is-block"
            icon = "⛔"
        elif warns or is_cross:
            level = "WARN"
            parts = []
            if is_cross:
                parts.append(f"Khác CN ({home_bc}→{bc})")
            for d in warns[:2]:
                t = str(d["title"])
                if "khác chi nhánh" not in t.lower():
                    parts.append(t)
            summary = " · ".join(parts) if parts else "Có cảnh báo"
            detail = str(warns[0].get("detail") or "") if warns else ""
            cls = "is-warn"
            icon = "⚠"
        else:
            level = "OK"
            summary = f"Sẵn sàng · {bc or home_bc}"
            detail = ""
            cls = "is-ok"
            icon = "✓"
        title_attr = f' title="{html.escape(detail)}"' if detail else ""
        return HTMLResponse(
            content=(
                f'<div class="lich-inline-diag-bar {cls}" data-diag-level="{level}" '
                f'data-emp-label="{html.escape(emp_label)}"{title_attr}>'
                f'<strong>{icon} {html.escape(summary)}</strong>'
                f'</div>'
            )
        )

    @application.post("/api/lich/cell/add-direct", response_class=HTMLResponse)
    async def api_add_schedule_cell_direct(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
        engine: Engine = Depends(get_engine),
    ) -> Response:
        from urllib.parse import quote
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            vid = int(form.get("version_id", "0"))
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tham số thêm ca không hợp lệ.",
            ) from exc
        sc = form.get("shift_code", "").strip()
        bc = form.get("branch_code", "").strip().upper()
        emp_code = form.get("employee_code", "").strip().upper()
        suffix = form.get("cell_suffix", "").strip()
        allow_early = form.get("allow_early", "") == "1"
        allow_late = form.get("allow_late", "") == "1"
        extra_shift_flag = form.get("extra_shift_flag", "") == "1"
        sched_note = form.get("sched_note", "").strip()
        sc_esc = html.escape(sc)
        sc_url = quote(sc, safe="")
        ad_url = quote(adate.isoformat(), safe="")
        bc_url = quote(bc, safe="")
        add_btn_html = (
            f'<button type="button" class="lich-add-btn" '
            f'hx-get="/partials/lich/cell/add?version_id={vid}&amp;shift_code={sc_url}&amp;attendance_date={ad_url}&amp;branch_code={bc_url}" '
            f'hx-target="this" hx-swap="outerHTML" '
            f'title="Thêm nhân viên vào {sc_esc} ngày {adate.strftime("%d/%m")}">+</button>'
        )
        if not emp_code:
            return HTMLResponse(
                content=f'{add_btn_html}<div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-err">Vui lòng chọn một nhân viên trước khi thêm.</div>'
            )
        diagnostics = fetch_schedule_cell_diagnostics(
            engine,
            version_id=vid,
            shift_code=sc,
            attendance_date=adate,
            employee_code=emp_code,
            cell_suffix=suffix,
        )
        blocks = [d for d in diagnostics if d["level"] == "BLOCK"]
        if blocks:
            b_msg = html.escape(f"{blocks[0]['title']}: {blocks[0].get('detail') or ''}")
            return HTMLResponse(
                content=f'{add_btn_html}<div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-err">⛔ {b_msg}</div>'
            )
        add_flags = (
            {
                "allow_early": allow_early,
                "allow_late": allow_late,
                "extra_shift_flag": extra_shift_flag,
                "note": sched_note,
            }
            if (allow_early or allow_late or extra_shift_flag or sched_note)
            else None
        )
        try:
            res = add_schedule_cell(
                get_write_engine(),
                version_id=vid,
                shift_code=sc,
                attendance_date=adate,
                employee_code=emp_code,
                cell_suffix=suffix,
                actor_email=user.email,
                actor_role=user.role_code,
                flags=add_flags,
            )
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            return HTMLResponse(
                content=f'{add_btn_html}<div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-err">Không thể thêm ca: {html.escape(orig_msg)}</div>'
            )
        new_cell = fetch_schedule_cell(engine, int(res["assignmentId"]))
        warn_cnt = int(res.get("restWarnings") or 0)
        nick = str(res.get("employeeNickName") or res.get("displayName") or res.get("employeeCode"))
        suf_txt = f" {res['cellSuffix']}" if res.get("cellSuffix") else ""
        toast = f"✓ Đã thêm {nick}{suf_txt} ({res['employeeCode']}) vào {sc} ngày {adate.strftime('%d/%m')}"
        if warn_cnt > 0:
            toast += f" · ⚠ Cảnh báo nghỉ < 12h ({warn_cnt} cặp ngày)"
        chip_html = TEMPLATES.env.get_template("partials/schedule_cell.html").render(
            cell=new_cell,
            writes_enabled=True,
            toast_msg=toast,
            toast_kind="err" if warn_cnt > 0 else "ok",
        )
        return HTMLResponse(content=f"{chip_html}{add_btn_html}")

    @application.post("/api/lich/cell/add/preview", response_class=HTMLResponse)
    async def api_preview_add_schedule_cell(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
        engine: Engine = Depends(get_engine),
    ) -> Response:
        import time
        from urllib.parse import quote
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            vid = int(form.get("version_id", "0"))
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tham số thêm ca không hợp lệ.",
            ) from exc
        sc = form.get("shift_code", "").strip()
        bc = form.get("branch_code", "").strip().upper()
        emp_code = form.get("employee_code", "").strip().upper()
        suffix = form.get("cell_suffix", "").strip()
        allow_early = form.get("allow_early", "") == "1"
        allow_late = form.get("allow_late", "") == "1"
        extra_shift_flag = form.get("extra_shift_flag", "") == "1"
        sched_note = form.get("sched_note", "").strip()
        sc_url = quote(sc, safe="")
        ad_url = quote(adate.isoformat(), safe="")
        bc_url = quote(bc, safe="")
        add_btn_html = (
            f'<button type="button" class="lich-add-btn" '
            f'hx-get="/partials/lich/cell/add?version_id={vid}&amp;shift_code={sc_url}&amp;attendance_date={ad_url}&amp;branch_code={bc_url}" '
            f'hx-target="this" hx-swap="outerHTML">+</button>'
        )
        if not emp_code:
            return HTMLResponse(
                content=f'{add_btn_html}<div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-err">Vui lòng chọn một nhân viên trước khi xem lại.</div>'
            )
        matches = search_schedule_employee_aliases(
            engine,
            query=emp_code,
            selected_code=emp_code,
            branch_code=bc,
            attendance_date=adate,
            limit=5,
        )
        emp = next((m for m in matches if m["employeeCode"].upper() == emp_code), None)
        if not emp:
            return HTMLResponse(
                content=f'{add_btn_html}<div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-err">Không tìm thấy nhân viên hợp lệ {html.escape(emp_code)}.</div>'
            )
        shift_opts = fetch_shift_template_options(engine, branch_code=bc or None)
        shift_opt = next((o for o in shift_opts if o["shiftCode"].upper() == sc.upper()), None)
        shift_time = f"{shift_opt['startLocal']}–{shift_opt['endLocal']}" if shift_opt else ""
        home_bc = str(emp.get("branchCode") or "").upper()
        is_cross_branch = bool(bc and home_bc and home_bc not in ("?", "—") and home_bc != bc)
        diagnostics = fetch_schedule_cell_diagnostics(
            engine,
            version_id=vid,
            shift_code=sc,
            attendance_date=adate,
            employee_code=emp_code,
            cell_suffix=suffix,
        )
        has_block = any(d["level"] == "BLOCK" for d in diagnostics)
        has_warn = any(d["level"] == "WARN" for d in diagnostics) or is_cross_branch
        token = _make_add_confirm_token(
            settings=settings,
            actor_email=user.email,
            version_id=vid,
            shift_code=sc,
            attendance_date=adate.isoformat(),
            employee_code=emp_code,
            cell_suffix=suffix,
            exp_ts=int(time.time()) + 300,
        )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/schedule_cell_add_confirm.html",
            context={
                "request": request,
                "version_id": vid,
                "shift_code": sc,
                "shift_time": shift_time,
                "attendance_date": adate.isoformat(),
                "branch_code": bc,
                "emp": emp,
                "cell_suffix": suffix,
                "allow_early": allow_early,
                "allow_late": allow_late,
                "extra_shift_flag": extra_shift_flag,
                "sched_note": sched_note,
                "is_cross_branch": is_cross_branch,
                "diagnostics": diagnostics,
                "has_block": has_block,
                "has_warn": has_warn,
                "confirm_token": token,
                "writes_enabled": True,
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.post("/api/lich/cell/add", response_class=HTMLResponse)
    async def api_add_schedule_cell(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
        engine: Engine = Depends(get_engine),
    ) -> Response:
        from urllib.parse import quote
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            vid = int(form.get("version_id", "0"))
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tham số thêm ca không hợp lệ.",
            ) from exc
        sc = form.get("shift_code", "").strip()
        bc = form.get("branch_code", "").strip().upper()
        emp_code = form.get("employee_code", "").strip().upper()
        suffix = form.get("cell_suffix", "").strip()
        allow_early = form.get("allow_early", "") == "1"
        allow_late = form.get("allow_late", "") == "1"
        extra_shift_flag = form.get("extra_shift_flag", "") == "1"
        sched_note = form.get("sched_note", "").strip()
        confirm_token = form.get("confirm_token", "").strip()
        sc_esc = html.escape(sc)
        sc_url = quote(sc, safe="")
        ad_url = quote(adate.isoformat(), safe="")
        bc_url = quote(bc, safe="")
        add_btn_html = (
            f'<button type="button" class="lich-add-btn" '
            f'hx-get="/partials/lich/cell/add?version_id={vid}&amp;shift_code={sc_url}&amp;attendance_date={ad_url}&amp;branch_code={bc_url}" '
            f'hx-target="this" hx-swap="outerHTML" '
            f'title="Thêm nhân viên vào {sc_esc} ngày {adate.strftime("%d/%m")}">+</button>'
        )
        if not _verify_add_confirm_token(
            token=confirm_token,
            settings=settings,
            actor_email=user.email,
            version_id=vid,
            shift_code=sc,
            attendance_date=adate.isoformat(),
            employee_code=emp_code,
            cell_suffix=suffix,
        ):
            return HTMLResponse(
                content=(
                    f'{add_btn_html}'
                    f'<div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-err">'
                    f'Phiên xác nhận đã hết hạn hoặc không hợp lệ. Vui lòng bấm + để chọn và xác nhận lại.</div>'
                )
            )
        try:
            res = add_schedule_cell(
                get_write_engine(),
                version_id=vid,
                shift_code=sc,
                attendance_date=adate,
                employee_code=emp_code,
                cell_suffix=suffix,
                actor_email=user.email,
                actor_role=user.role_code,
            )
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            safe_msg = html.escape(orig_msg)
            return HTMLResponse(
                content=(
                    f'{add_btn_html}'
                    f'<div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-err">'
                    f'Không thể thêm ca: {safe_msg}</div>'
                )
            )
        if allow_early or allow_late or extra_shift_flag or sched_note:
            try:
                update_schedule_cell_flags(
                    get_write_engine(),
                    assignment_id=int(res["assignmentId"]),
                    allow_early=allow_early,
                    allow_late=allow_late,
                    extra_shift_flag=extra_shift_flag,
                    note=sched_note,
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
            except DBAPIError:
                pass
        new_cell = fetch_schedule_cell(engine, int(res["assignmentId"]))
        warn_cnt = int(res.get("restWarnings") or 0)
        nick = str(res.get("employeeNickName") or res.get("displayName") or res.get("employeeCode"))
        suf_txt = f" {res['cellSuffix']}" if res.get("cellSuffix") else ""
        toast = f"✓ Đã thêm {nick}{suf_txt} ({res['employeeCode']}) vào {sc} ngày {adate.strftime('%d/%m')}"
        if warn_cnt > 0:
            toast += f" · ⚠ Cảnh báo nghỉ < 12h ({warn_cnt} cặp ngày)"
        chip_html = TEMPLATES.env.get_template("partials/schedule_cell.html").render(
            cell=new_cell,
            writes_enabled=True,
            toast_msg=toast,
            toast_kind="err" if warn_cnt > 0 else "ok",
        )
        return HTMLResponse(content=f"{chip_html}{add_btn_html}")

    @application.get("/partials/lich/cell/{assignment_id}", response_class=HTMLResponse)
    def partial_schedule_cell(
        request: Request,
        assignment_id: int,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        cell = fetch_schedule_cell(engine, assignment_id)
        if not cell:
            return HTMLResponse(content='<span class="lich-empty">—</span>')
        settings = get_settings()
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/schedule_cell.html",
            context={
                "request": request,
                "cell": cell,
                "writes_enabled": _ui_writes_enabled(settings),
            },
        )

    @application.get("/partials/lich/cell/{assignment_id}/edit", response_class=HTMLResponse)
    def partial_schedule_cell_edit(
        request: Request,
        assignment_id: int,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        cell = fetch_schedule_cell(engine, assignment_id)
        if not cell:
            return HTMLResponse(content='<span class="lich-empty">—</span>')
        settings = get_settings()
        # Check daily lock state from vwScheduleDayLocks — never open editor on a locked day!
        if is_schedule_day_locked(
            engine,
            branch_code=str(cell["branchCode"]),
            attendance_date=cell["attendanceDate"],
        ):
            return TEMPLATES.TemplateResponse(
                request=request,
                name="partials/schedule_cell.html",
                context={
                    "request": request,
                    "cell": cell,
                    "is_locked": True,
                    "writes_enabled": False,
                    "toast_msg": f"🔒 Ngày {cell['attendanceDate'].strftime('%d/%m/%Y')} đã được HR khóa — không thể chỉnh sửa.",
                    "toast_kind": "err",
                },
            )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/schedule_cell_edit.html",
            context={
                "request": request,
                "cell": cell,
                "branch_code": str(cell.get("branchCode") or "").upper(),
                "employees": search_schedule_employee_aliases(
                    engine,
                    selected_code=str(cell.get("employeeCode") or ""),
                    branch_code=str(cell.get("branchCode") or ""),
                    attendance_date=cell.get("attendanceDate"),
                    limit=20,
                ),
                "writes_enabled": _ui_writes_enabled(settings) and user.role_code in ("FOUNDER", "HR", "OPS_PAYROLL"),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.post("/api/lich/cell", response_class=HTMLResponse)
    async def api_update_schedule_cell(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
        engine: Engine = Depends(get_engine),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            aid = int(form.get("assignment_id", "0"))
            exp_eid = int(form.get("expected_employee_id", "0"))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tham số ca không hợp lệ.",
            ) from exc
        action = form.get("action", "save").strip().lower()
        exp_suffix = form.get("expected_cell_suffix", "")
        new_code = "" if action == "clear" else form.get("new_employee_code", "").strip()
        new_suffix = form.get("cell_suffix", "")
        allow_early = form.get("allow_early", "") == "1"
        allow_late = form.get("allow_late", "") == "1"
        extra_shift_flag = form.get("extra_shift_flag", "") == "1"
        sched_note = form.get("sched_note", "").strip()
        # Safety guard: missing new_employee_code without explicit action=clear must NEVER delete!
        if action != "clear" and not new_code:
            old_cell = fetch_schedule_cell(engine, aid)
            if not old_cell:
                return HTMLResponse(content='<span class="lich-empty">—</span>')
            return TEMPLATES.TemplateResponse(
                request=request,
                name="partials/schedule_cell.html",
                context={
                    "request": request,
                    "cell": old_cell,
                    "writes_enabled": True,
                    "toast_msg": "Vui lòng chọn nhân viên hoặc bấm 'Bỏ ca' để xóa.",
                    "toast_kind": "err",
                },
            )
        upd_flags = (
            {
                "allow_early": allow_early,
                "allow_late": allow_late,
                "extra_shift_flag": extra_shift_flag,
                "note": sched_note,
            }
            if action != "clear"
            else None
        )
        try:
            res = update_schedule_cell(
                get_write_engine(),
                assignment_id=aid,
                expected_employee_id=exp_eid,
                expected_cell_suffix=exp_suffix,
                new_employee_code=new_code,
                new_cell_suffix=new_suffix,
                actor_email=user.email,
                actor_role=user.role_code,
                flags=upd_flags,
            )
        except DBAPIError as exc:
            # Return HTTP 200 with original cell + OOB error toast so HTMX 2 swaps cleanly!
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            old_cell = fetch_schedule_cell(engine, aid)
            if not old_cell:
                safe_msg = html.escape(orig_msg)
                return HTMLResponse(
                    content=f'<span class="lich-empty">—</span><div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-err">{safe_msg}</div>'
                )
            return TEMPLATES.TemplateResponse(
                request=request,
                name="partials/schedule_cell.html",
                context={
                    "request": request,
                    "cell": old_cell,
                    "writes_enabled": True,
                    "toast_msg": f"Không thể cập nhật: {orig_msg}",
                    "toast_kind": "err",
                },
            )
        if res["actionCode"] == "CLEAR":
            return HTMLResponse(
                content='<div id="lich-toast" hx-swap-oob="outerHTML" class="lich-toast lich-toast-ok">✓ Đã bỏ nhân viên khỏi ô ca (đã ghi audit).</div>'
            )
        updated_cell = fetch_schedule_cell(engine, aid)
        warn_cnt = int(res.get("restWarnings") or 0)
        nick = str(res.get("employeeNickName") or res.get("displayName") or res.get("employeeCode"))
        suf_txt = f" {res['cellSuffix']}" if res.get("cellSuffix") else ""
        if res["actionCode"] == "NOOP":
            toast = "Không có thay đổi nào."
        elif res["actionCode"] == "SUFFIX":
            toast = f"✓ Đã cập nhật ghi chú: {nick}{suf_txt}"
        else:
            toast = f"✓ Đã đổi sang {nick}{suf_txt} ({res['employeeCode']})"
        if warn_cnt > 0:
            toast += f" · ⚠ Cảnh báo nghỉ < 12h ({warn_cnt} cặp ngày)"
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/schedule_cell.html",
            context={
                "request": request,
                "cell": updated_cell,
                "writes_enabled": True,
                "toast_msg": toast,
                "toast_kind": "err" if warn_cnt > 0 else "ok",
            },
        )

    @application.post("/api/lich/cell/move")
    async def api_move_schedule_cell(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> JSONResponse:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            aid = int(form.get("assignment_id", "0"))
            tvid = int(form.get("target_version_id", "0"))
            tdt = datetime.date.fromisoformat(form.get("target_date", "").strip())
        except ValueError as exc:
            return JSONResponse(
                {"ok": False, "error": "Tham số kéo thả không hợp lệ."},
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        tsc = form.get("target_shift_code", "").strip()
        copy_mode = form.get("copy_mode", "0") == "1"
        if aid <= 0 or tvid <= 0 or not tsc:
            return JSONResponse(
                {"ok": False, "error": "Thiếu thông tin ca nguồn hoặc ô đích."},
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        try:
            res = move_schedule_cell(
                get_write_engine(),
                assignment_id=aid,
                target_version_id=tvid,
                target_shift_code=tsc,
                target_date=tdt,
                copy_mode=copy_mode,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            return JSONResponse(
                {
                    "ok": True,
                    "newAssignmentId": int(res["newAssignmentId"]),
                    "sourceVersionId": int(res["sourceVersionId"]),
                    "sourceShiftCode": str(res["sourceShiftCode"]),
                    "sourceDate": res["sourceDate"].isoformat(),
                    "targetVersionId": int(res["targetVersionId"]),
                    "targetShiftCode": str(res["targetShiftCode"]),
                    "targetDate": res["targetDate"].isoformat(),
                    "employeeCode": str(res["employeeCode"]),
                    "employeeNickName": str(res["employeeNickName"]),
                    "actionCode": str(res["actionCode"]),
                    "overlapCount": int(res["overlapCount"] or 0),
                }
            )
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            return JSONResponse(
                {"ok": False, "error": orig_msg},
                status_code=status.HTTP_409_CONFLICT,
            )

    @application.post("/api/lich/day-run-so-bo")
    async def api_run_so_bo_day(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày không hợp lệ.",
            ) from exc
        bc = form.get("branch_code", "CN1").strip().upper() or "CN1"
        if bc not in ("CN1", "CN2", "CN3", "CN4", "ALL"):
            bc = "CN1"
        grp = "BAN_HANG" if form.get("group", "KHO_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        week = form.get("week", "").strip()
        today_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).date()
        locked_months = {
            p["periodMonth"]
            for p in fetch_payroll_period_summary(get_engine())
            if p.get("periodStatus") == "LOCKED"
        }
        try:
            if adate >= today_vn:
                raise ValueError(f"Chỉ được chạy Sơ bộ cho ngày trước hôm nay (< {today_vn.strftime('%d/%m/%Y')}).")
            if adate.replace(day=1) in locked_months:
                raise ValueError("Kỳ lương tháng đã chốt khóa (LOCKED) — không thể chạy Sơ bộ.")
            req = request_mita_sync(
                get_write_engine(),
                actor_email=user.email,
                actor_role=user.role_code,
                reason=f"MANUAL_RUN_SO_BO:{bc}",
                scope_start=adate,
                scope_end=adate,
            )
            stat = fetch_day_so_bo_summary(
                get_engine(),
                attendance_date=adate,
                branch_code="" if bc == "ALL" else bc,
            )
            if stat["mitaRows"] == 0:
                msg = (
                    f"⚠ Cảnh báo: Ngày {adate.strftime('%d/%m/%Y')} ({bc}) chưa có dữ liệu chấm công MITA! "
                    f"(Đã gửi yêu cầu đồng bộ #{req['requestId']} · Sơ duyệt hiện có: {stat['totalRows']} dòng)."
                )
            else:
                msg = (
                    f"▶ Sơ bộ ngày {adate.strftime('%d/%m/%Y')} ({bc}) — yêu cầu #{req['requestId']} · "
                    f"Có MITA: {stat['mitaRows']} dòng · Tổng Sơ duyệt: {stat['totalRows']} dòng "
                    f"(Đạt: {stat['goodRows']} · Cần xử lý: {stat['attentionRows']})."
                )
        except (DBAPIError, ValueError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể chạy tính Sơ bộ: {orig_msg}"
        params = {"group": grp, "branch": bc if bc != "ALL" else "CN1", "msg": msg}
        if week:
            params["week"] = week
        return RedirectResponse(
            url=f"/lich?{urlencode(params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/lich/day-lock")
    async def api_toggle_day_lock(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày không hợp lệ.",
            ) from exc
        bc = form.get("branch_code", "CN1").strip().upper() or "CN1"
        grp = "BAN_HANG" if form.get("group", "KHO_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        week = form.get("week", "").strip()
        lock = form.get("lock", "1") == "1"
        confirmed = form.get("confirmed", "0") == "1"
        reason = form.get("reason", "").strip()
        lock_mode_req = form.get("lock_mode", "NORMAL").strip().upper()
        if not confirmed:
            params_check = {
                "group": grp,
                "branch": bc,
                "lock_check": adate.isoformat(),
                "lock_branch": bc,
                "lock_mode": "LOCK" if lock else "UNLOCK",
            }
            if week:
                params_check["week"] = week
            return RedirectResponse(
                url=f"/lich?{urlencode(params_check)}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        try:
            checks = check_schedule_day_lock_status(get_engine(), branch_codes=[bc], attendance_date=adate)
            chk = checks[0] if checks else {}
            if lock:
                if not chk.get("allGroupsApproved"):
                    raise ValueError("Lịch chưa được Operations duyệt (APPROVED) — chưa thể khóa ngày.")
                mita_cnt = int(chk.get("mitaPunchCount") or 0)
                act_code = "LOCK_ZERO_MITA" if mita_cnt == 0 else "LOCK"
                if act_code == "LOCK_ZERO_MITA" and not reason:
                    raise ValueError("Ngày chưa có dữ liệu MITA — vui lòng nhập lý do xác nhận ngày nghỉ.")
                toggle_schedule_day_lock(
                    get_write_engine(),
                    branch_code=bc,
                    attendance_date=adate,
                    lock=True,
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
                record_schedule_day_lock_audit(
                    get_write_engine(),
                    branch_code=bc,
                    attendance_date=adate,
                    action_code=act_code,
                    reason=reason or ("Đã xác nhận đủ điều kiện khóa" if lock_mode_req == "NORMAL" else ""),
                    mita_count=mita_cnt,
                    approved_count=int(chk.get("approvedDecisionCount") or 0),
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
                msg = f"🔒 Đã khóa chỉnh sửa ngày {adate.strftime('%d/%m/%Y')} ({bc})."
                if mita_cnt == 0:
                    msg += " (Ghi nhận xác nhận không có chấm công MITA)."
            else:
                if chk.get("isPayrollLocked"):
                    raise ValueError("Kỳ lương tháng đã chốt khóa (LOCKED) — không thể mở khóa ngày.")
                app_cnt = int(chk.get("approvedDecisionCount") or 0)
                if app_cnt > 0 and not reason:
                    raise ValueError(f"Đang có {app_cnt} dòng đã duyệt ở Sơ bộ — vui lòng nhập lý do mở khóa.")
                toggle_schedule_day_lock(
                    get_write_engine(),
                    branch_code=bc,
                    attendance_date=adate,
                    lock=False,
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
                record_schedule_day_lock_audit(
                    get_write_engine(),
                    branch_code=bc,
                    attendance_date=adate,
                    action_code="UNLOCK",
                    reason=reason,
                    mita_count=int(chk.get("mitaPunchCount") or 0),
                    approved_count=app_cnt,
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
                msg = ""
        except (DBAPIError, ValueError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật khóa ngày: {orig_msg}"
        params = {"group": grp, "branch": bc}
        if msg:
            params["msg"] = msg
        if week:
            params["week"] = week
        return RedirectResponse(
            url=f"/lich?{urlencode(params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/lich/day-lock-all")
    async def api_toggle_day_lock_all(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày không hợp lệ.",
            ) from exc
        grp = "BAN_HANG" if form.get("group", "BAN_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        week = form.get("week", "").strip()
        lock = form.get("lock", "1") == "1"
        raw_branches = [b.strip().upper() for b in form.get("branch_codes", "CN1,CN2,CN3,CN4").split(",") if b.strip()]
        b_list = raw_branches or ["CN1", "CN2", "CN3", "CN4"]
        confirmed = form.get("confirmed", "0") == "1"
        reason = form.get("reason", "").strip()
        if not confirmed:
            params_check = {
                "group": grp,
                "lock_check": adate.isoformat(),
                "lock_branch": "ALL",
                "lock_mode": "LOCK" if lock else "UNLOCK",
            }
            if week:
                params_check["week"] = week
            return RedirectResponse(
                url=f"/lich?{urlencode(params_check)}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        try:
            checks = check_schedule_day_lock_status(get_engine(), branch_codes=b_list, attendance_date=adate)
            if lock:
                if not all(c.get("allGroupsApproved") for c in checks):
                    raise ValueError("Chưa duyệt đủ cả Kho Hàng & Bán Hàng cho CN1–CN4 — chưa thể khóa ngày.")
                total_mita = sum(int(c.get("mitaPunchCount") or 0) for c in checks)
                act_code = "LOCK_ZERO_MITA" if total_mita == 0 else "LOCK"
                if act_code == "LOCK_ZERO_MITA" and not reason:
                    raise ValueError("Ngày chưa có dữ liệu MITA — vui lòng nhập lý do xác nhận ngày nghỉ.")
                res = toggle_schedule_day_lock_all(
                    get_write_engine(),
                    branch_codes=b_list,
                    attendance_date=adate,
                    lock=True,
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
                for c in checks:
                    record_schedule_day_lock_audit(
                        get_write_engine(),
                        branch_code=str(c["branchCode"]),
                        attendance_date=adate,
                        action_code=act_code,
                        reason=reason or "Đã xác nhận đủ điều kiện khóa",
                        mita_count=int(c.get("mitaPunchCount") or 0),
                        approved_count=int(c.get("approvedDecisionCount") or 0),
                        actor_email=user.email,
                        actor_role=user.role_code,
                    )
                msg = f"🔒 Đã khóa ngày {adate.strftime('%d/%m/%Y')} cho {len(res)} chi nhánh. Dữ liệu đã chuyển sang Sơ duyệt."
            else:
                if any(c.get("isPayrollLocked") for c in checks):
                    raise ValueError("Kỳ lương tháng đã chốt khóa (LOCKED) — không thể mở khóa ngày.")
                total_app = sum(int(c.get("approvedDecisionCount") or 0) for c in checks)
                if total_app > 0 and not reason:
                    raise ValueError(f"Đang có {total_app} dòng đã duyệt ở Sơ bộ — vui lòng nhập lý do mở khóa.")
                toggle_schedule_day_lock_all(
                    get_write_engine(),
                    branch_codes=b_list,
                    attendance_date=adate,
                    lock=False,
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
                for c in checks:
                    record_schedule_day_lock_audit(
                        get_write_engine(),
                        branch_code=str(c["branchCode"]),
                        attendance_date=adate,
                        action_code="UNLOCK",
                        reason=reason,
                        mita_count=int(c.get("mitaPunchCount") or 0),
                        approved_count=int(c.get("approvedDecisionCount") or 0),
                        actor_email=user.email,
                        actor_role=user.role_code,
                    )
                msg = ""
        except (DBAPIError, ValueError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật khóa ngày: {orig_msg}"
        params = {"group": grp}
        if msg:
            params["msg"] = msg
        if week:
            params["week"] = week
        return RedirectResponse(
            url=f"/lich?{urlencode(params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/schedule/clone-week-all")
    async def api_clone_schedule_week_all(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            raw_vids = form.get("source_version_ids", "").strip()
            vids = [int(x) for x in raw_vids.split(",") if x.strip()]
            raw_src_week = form.get("source_week", "").strip()
            target_monday = datetime.date.fromisoformat(form.get("target_period_start", "").strip())
            if not vids and raw_src_week:
                vids = fetch_week_version_ids(get_engine(), datetime.date.fromisoformat(raw_src_week))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tham số sao chép tuần không hợp lệ.",
            ) from exc
        grp = "BAN_HANG" if form.get("group", "BAN_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        branch_code = form.get("branch_code", "").strip().upper()
        scope_grp = form.get("schedule_group", grp).strip().upper()
        if scope_grp not in ("ALL", "KHO_HANG", "BAN_HANG"):
            scope_grp = grp
        res = clone_schedule_week_all(
            get_write_engine(),
            source_version_ids=vids,
            target_period_start=target_monday,
            copy_suffixes=False,
            schedule_group=scope_grp,
            actor_email=user.email,
            actor_role=user.role_code,
        )
        grp_label = "Kho Hàng" if scope_grp == "KHO_HANG" else ("Bán Hàng" if scope_grp == "BAN_HANG" else "Kho + Bán")
        msg = (
            f"✓ Đã sao chép {res['clonedCount']} ca {grp_label} ({res['branchesCloned']} CN) sang tuần {target_monday.isoformat()} "
            f"(bỏ qua {res['branchesSkipped']} CN đã có dữ liệu {grp_label})."
        )
        q_params: dict[str, str] = {"group": grp, "week": target_monday.isoformat(), "msg": msg}
        if branch_code:
            q_params["branch"] = branch_code
        return RedirectResponse(
            url=f"/lich?{urlencode(q_params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/schedule/clone-week")
    async def api_clone_schedule_week(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            src_vid = int(form.get("source_version_id", "0"))
            target_monday = datetime.date.fromisoformat(form.get("target_period_start", "").strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tham số sao chép tuần không hợp lệ.",
            ) from exc
        branch_code = form.get("branch_code", "CN1").strip().upper() or "CN1"
        grp = "BAN_HANG" if form.get("group", "KHO_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        copy_suffixes = form.get("copy_suffixes", "") == "1"
        try:
            res = clone_schedule_week(
                get_write_engine(),
                source_version_id=src_vid,
                target_period_start=target_monday,
                copy_suffixes=copy_suffixes,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = (
                f"✓ Đã sao chép {res['clonedCount']} ca (Kho + Bán) sang tuần {target_monday.isoformat()} "
                f"(bỏ qua: {res['skippedCount']}, cảnh báo nghỉ <12h: {res['restWarnings']})."
            )
            dest_week = target_monday.isoformat()
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể sao chép tuần: {orig_msg}"
            dest_week = form.get("source_week", target_monday.isoformat()).strip()
        return RedirectResponse(
            url=f"/lich?{urlencode({'group': grp, 'branch': branch_code, 'week': dest_week, 'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/duyet-cong/so-bo", response_class=HTMLResponse)
    def prelim_review_page(
        request: Request,
        tab: str = Query(default="all"),
        group: str = Query(default="ALL"),
        exc: str = Query(default=""),
        branch: str = Query(default=""),
        date_from: str = Query(default=""),
        date_to: str = Query(default=""),
        sort: str = Query(default=""),
        sort_dir: str = Query(default="", alias="dir"),
        q: str = Query(default=""),
        msg: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "APPROVER_BAN_HANG", "APPROVER_KHO_HANG", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        forced_group = team_scope_group(user)
        if forced_group:
            group = forced_group
        d0: datetime.date | None = None
        d1: datetime.date | None = None
        if date_from.strip():
            try:
                d0 = datetime.date.fromisoformat(date_from.strip())
            except ValueError:
                d0 = None
        if date_to.strip():
            try:
                d1 = datetime.date.fromisoformat(date_to.strip())
            except ValueError:
                d1 = None
        branches = [b.strip().upper() for b in request.query_params.getlist("branch") if b.strip()]
        raw_cols_param = request.query_params.getlist("cols")
        valid_col_keys = {c["key"] for c in PRELIM_COLUMNS}
        raw_cols_cookie = request.cookies.get("pmk_cols_prelim_review", "")
        raw_cols, should_persist_cols = _resolve_saved_columns(
            raw_cols_param, raw_cols_cookie, valid_col_keys
        )
        selected_columns = parse_prelim_columns(raw_cols)
        selected_col_keys = [c["key"] for c in selected_columns]
        if tab.strip().lower() == "good" and "passReason" not in selected_col_keys:
            pass_col = next((c for c in PRELIM_COLUMNS if c["key"] == "passReason"), None)
            if pass_col is not None:
                insert_at = next(
                    (i + 1 for i, c in enumerate(selected_columns) if c["key"] == "punchStatusFlag"),
                    len(selected_columns),
                )
                selected_columns.insert(insert_at, pass_col)
                selected_col_keys = [c["key"] for c in selected_columns]
        raw_cf: dict[str, list[str]] = {}
        for k in request.query_params.keys():
            if k.startswith("cf_"):
                vals = [v.strip() for v in request.query_params.getlist(k) if v.strip()]
                if vals:
                    raw_cf[k[3:]] = vals
        review = fetch_prelim_review(
            engine,
            tab=tab,
            group=group,
            exc=exc,
            branch_code=branches,
            date_from=d0,
            date_to=d1,
            query=q,
            sort_by=sort,
            sort_dir=sort_dir,
            col_filters=raw_cf,
            filter_col_keys=selected_col_keys,
            include_filter_options=False,
        )
        brd_ssot_pr = fetch_brd_ssot_config(engine) if "passReason" in selected_col_keys else {"auto_10h_codes": frozenset()}
        auto_10h_set = brd_ssot_pr["auto_10h_codes"]
        brd_ctx = (
            fetch_prelim_brd_context(engine, date_from=d0, date_to=d1)
            if "passReason" in selected_col_keys
            else {"contiguous_days": set(), "dedup_counts": {}}
        )
        contiguous_keys = brd_ctx["contiguous_days"]
        dedup_counts = brd_ctx["dedup_counts"]
        for _row in review["rows"]:
            _ad = _row.get("attendanceDate")
            if isinstance(_ad, datetime.date):
                _row["weekStartIso"] = (_ad - datetime.timedelta(days=_ad.weekday())).isoformat()
            else:
                _row["weekStartIso"] = ""
            _emp_code = str(_row.get("employeeCode") or "")
            _emp_dt = (_emp_code, str(_ad or ""))
            _sc_txt = str(_row.get("shiftCode") or "")
            _ds = str(_row.get("decisionStatus") or "").upper()
            _fl = str(_row.get("punchStatusFlag") or "")
            _sc_day = int(_row.get("shiftCountDay") or 1)
            _is_tx = "_TX_" in _sc_txt.upper()
            _reasons: list[str] = []
            if _emp_code.upper() in auto_10h_set:
                _reasons.append("AUTO_10H (600p)")
            elif _emp_dt in contiguous_keys and _fl == "Paired Punches":
                if _is_tx:
                    _reasons.append("BR-01.1 · Nối đuôi (TX miễn trừ −60p)")
                else:
                    _reasons.append("BR-01.1/01.2 · Nối đuôi (−60p, 2/2 lượt)")
            elif _sc_day >= 2 and _fl == "Paired Punches" and not _row.get("punch3") and not _row.get("punch4"):
                _reasons.append("BR-02 · Tách 2 ca (2/2 lượt/ca)")
            elif _fl == "4 Punches":
                _reasons.append("BR-00.1 · Đủ 4 lượt chấm")
            elif _fl == "Paired Punches":
                _reasons.append("BR-00.1 · Đủ 2 lượt chấm")
            elif _fl in ("OK", "Normal", "Valid"):
                _reasons.append(_fl)
            if _is_tx and _fl in ("Paired Punches", "4 Punches"):
                _pc_num = int(_row.get("punchCount") or 0)
                if _pc_num >= 4:
                    _reasons.append("TX-10H (sàn 600p)")
                else:
                    _reasons.append("TX-10H (thực tế)")
            if _emp_dt in dedup_counts and _fl in ("Paired Punches", "4 Punches"):
                _raw_c, _ded_c = dedup_counts[_emp_dt]
                _reasons.append(f"BR-00.2 · Gộp ≤15p ({_raw_c}→{_ded_c})")
            if _ds == "APPROVED":
                if _fl in ("Paired Punches", "4 Punches", "OK", "Normal", "Valid"):
                    _reasons.append("HR duyệt")
                else:
                    _reasons.append(f"HR duyệt ngoại lệ ({_fl})" if _fl else "HR duyệt")
            _row["passReason"] = ("✓ " + " + ".join(_reasons)) if _reasons else ""
        current_pr_url = f"{request.url.path}?{request.url.query}" if request.url.query else request.url.path
        is_default_cols = tuple(selected_col_keys) == DEFAULT_PRELIM_COL_KEYS
        cols_csv = "" if is_default_cols else ",".join(selected_col_keys)
        cf_pairs = [(f"cf_{k}", v) for k, vals in review["col_filters"].items() for v in vals]
        cf_qs = urlencode(cf_pairs)
        locked_days_list = fetch_attendance_day_locks(engine)
        locked_dates_set = {r["attendanceDate"] for r in locked_days_list if r["scheduleGroup"] == "ALL"}
        resp = TEMPLATES.TemplateResponse(
            request=request,
            name="prelim_review.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "prelim_review",
                "page_title": "Sơ duyệt Chấm công (Prelim Review)",
                "review": review,
                "all_columns": PRELIM_COLUMNS,
                "column_groups": prelim_columns_by_group(),
                "dropdown_filter_cols": PRELIM_DROPDOWN_FILTER_COLS,
                "selected_columns": selected_columns,
                "selected_col_keys": set(selected_col_keys),
                "cols_csv": cols_csv,
                "cf_qs": f"&{cf_qs}" if cf_qs else "",
                "current_pr_url": current_pr_url,
                "msg": msg,
                "locked_days": locked_days_list,
                "locked_dates": locked_dates_set,
                "writes_enabled": _ui_writes_enabled(settings),
                "csrf_token": make_csrf_token(user, settings),
            },
        )
        if should_persist_cols:
            resp.set_cookie(
                key="pmk_cols_prelim_review",
                value=",".join(selected_col_keys),
                max_age=365 * 24 * 3600,
                path="/duyet-cong/so-bo",
                samesite="lax",
                httponly=False,
                secure=bool(request.url.scheme == "https"),
            )
        return resp

    @application.get("/partials/duyet-cong/edit-modal", response_class=HTMLResponse)
    def prelim_edit_modal(
        request: Request,
        emp: str = Query(..., max_length=50),
        date: str = Query(..., max_length=10),
        shift: str = Query(..., max_length=50),
        return_to: str = Query(default="/duyet-cong/so-bo"),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "APPROVER_BAN_HANG", "APPROVER_KHO_HANG", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        try:
            att_date = datetime.date.fromisoformat(date.strip()[:10])
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Ngày không hợp lệ.") from exc
        emp_code = emp.strip().upper()
        shift_code = shift.strip()
        detail = fetch_punch_day_detail(engine, emp_code, att_date)
        if not detail["employee"]:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy nhân viên.")
        from app.drive_import import normalize_shift_code

        forced_group = team_scope_group(user)
        shift_norm = normalize_shift_code(shift_code)
        if forced_group and shift_norm == "UNSCHEDULED":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ca UNSCHEDULED chỉ HR / OPS_PAYROLL / FOUNDER được xem và xử lý.",
            )
        pr_res = fetch_prelim_review(
            engine,
            tab="all",
            group="ALL",
            date_from=att_date,
            date_to=att_date,
            query=emp_code,
            col_filters={"employeeCode": [emp_code]},
            include_filter_options=False,
            limit=200,
        )
        emp_day_rows = [
            r
            for r in pr_res["rows"]
            if str(r.get("employeeCode", "")).strip().upper() == emp_code
        ]
        if forced_group:
            all_sched_groups = fetch_employee_day_schedule_groups(
                engine, employee_code=emp_code, attendance_date=att_date
            )
            if (
                not emp_day_rows
                or all_sched_groups != {forced_group}
                or any(
                    str(r.get("scheduleGroup") or "").strip().upper() != forced_group
                    or normalize_shift_code(str(r.get("shiftCode", ""))) == "UNSCHEDULED"
                    for r in emp_day_rows
                )
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Bạn chỉ có quyền xem/duyệt chấm công thuộc đội {forced_group}.",
                )
        row_info = next(
            (r for r in emp_day_rows if normalize_shift_code(str(r.get("shiftCode", ""))) == shift_norm),
            None,
        )
        if forced_group and row_info is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Bạn chỉ có quyền xem/duyệt chấm công thuộc đội {forced_group}.",
            )
        if row_info is not None:
            shift_code = str(row_info.get("shiftCode") or shift_code)
        day_shifts: list[dict[str, Any]] = []
        seen_shift_codes: set[str] = set()
        for r in emp_day_rows:
            sc = str(r.get("shiftCode") or "").strip()
            sc_norm = normalize_shift_code(sc)
            if not sc_norm or sc_norm in seen_shift_codes:
                continue
            seen_shift_codes.add(sc_norm)
            exp_p = fetch_shift_expected_punches(engine, sc_norm, attendance_date=att_date)
            day_shifts.append(
                {
                    "shiftCode": sc,
                    "startLocal": r.get("startLocal"),
                    "endLocal": r.get("endLocal"),
                    "expectedPunches": exp_p if exp_p is not None else 2,
                }
            )
        day_shifts.sort(key=lambda s: str(s.get("startLocal") or ""))
        is_contiguous_day = (
            len(day_shifts) == 2
            and day_shifts[0].get("endLocal") is not None
            and day_shifts[1].get("startLocal") is not None
            and str(day_shifts[0]["endLocal"])[:5] == str(day_shifts[1]["startLocal"])[:5]
        )
        if is_contiguous_day:
            expected_punches = 2
        elif day_shifts:
            expected_punches = sum(int(s["expectedPunches"]) for s in day_shifts)
        else:
            expected_punches = fetch_shift_expected_punches(engine, shift_code, attendance_date=att_date)
        settings = get_settings()
        safe_ret = sanitize_return_to(return_to) if return_to else "/duyet-cong/so-bo"
        row_group = str((row_info or {}).get("scheduleGroup") or "").strip().upper()
        if row_group == "BAN_HANG":
            approver_team_label = "Đội Bán Hàng"
        elif row_group == "KHO_HANG":
            approver_team_label = "Đội Kho Hàng"
        else:
            approver_team_label = "OPS_PAYROLL / FOUNDER"
        can_approve_team = user.role_code in ("FOUNDER", "OPS_PAYROLL") or (
            user.role_code == "APPROVER_BAN_HANG" and row_group == "BAN_HANG"
        ) or (
            user.role_code == "APPROVER_KHO_HANG" and row_group == "KHO_HANG"
        )
        shift_options_by_dept: list[tuple[str, list[dict[str, Any]]]] = []
        if user.role_code in ("FOUNDER", "HR", "OPS_PAYROLL"):
            emp_branch = str(detail["employee"].get("branchCode") or "").strip().upper()
            raw_opts = fetch_shift_template_options(engine, branch_code=emp_branch or None)
            grp_labels = {"KHO_HANG": "Kho Hàng", "BAN_HANG": "Bán Hàng"}
            grouped: dict[str, list[dict[str, Any]]] = {}
            for opt in raw_opts:
                sg = grp_labels.get(str(opt.get("scheduleGroup") or "").upper(), str(opt.get("scheduleGroup") or "Khác"))
                dn = str(opt.get("deptName") or "").strip()
                label = f"{sg} — {dn}" if dn else sg
                grouped.setdefault(label, []).append(opt)
            shift_options_by_dept = sorted(grouped.items(), key=lambda kv: kv[0])
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/prelim_edit_modal.html",
            context={
                "request": request,
                "user": user,
                "emp": detail["employee"],
                "att_date": att_date,
                "shift_code": shift_code,
                "day_shifts": day_shifts,
                "punches": detail["punches"],
                "row_info": row_info,
                "expected_punches": expected_punches,
                "is_contiguous_day": is_contiguous_day,
                "approver_team_label": approver_team_label,
                "can_approve_team": can_approve_team,
                "shift_options_by_dept": shift_options_by_dept,
                "return_to": safe_ret,
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.post("/api/duyet-cong/edit-modal-add-shift")
    async def prelim_edit_modal_add_shift(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        emp_code = form.get("employee_code", "").strip().upper()
        branch_code = form.get("branch_code", "").strip().upper()
        shift_code = form.get("new_shift_code", "").strip()
        raw_date = form.get("attendance_date", "").strip()[:10]
        raw_ret = form.get("return_to", "").strip()
        safe_ret = sanitize_return_to(raw_ret) if raw_ret else "/duyet-cong/so-bo"
        if not emp_code or not branch_code or not shift_code:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Thiếu nhân viên, chi nhánh hoặc mã ca.",
            )
        try:
            att_date = datetime.date.fromisoformat(raw_date)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày chấm công không hợp lệ.",
            ) from exc
        try:
            from app.db import add_schedule_shift_synced

            add_res = add_schedule_shift_synced(
                get_write_engine(),
                get_engine(),
                branch_code=branch_code,
                attendance_date=att_date,
                shift_code=shift_code,
                employee_code=emp_code,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            if add_res.get("relocked"):
                msg = f"✓ Đã thêm ca {shift_code} cho {emp_code} ngày {att_date.strftime('%d/%m/%Y')} (đã đồng bộ /lich & khóa lại ngày)."
            else:
                msg = f"✓ Đã thêm ca {shift_code} cho {emp_code} ngày {att_date.strftime('%d/%m/%Y')} (đã đồng bộ /lich)."
        except (DBAPIError, ValueError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể thêm ca {shift_code}: {orig_msg}"
        base_url, sep, frag = safe_ret.partition("#")
        joiner = "&" if "?" in base_url else "?"
        target = f"{base_url}{joiner}{urlencode({'msg': msg})}" + (f"#{frag}" if frag else "")
        return RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)

    @application.post("/api/duyet-cong/edit-modal-undo")
    async def api_prelim_edit_modal_undo(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "APPROVER_BAN_HANG", "APPROVER_KHO_HANG", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        adj_key = form.get("adjustment_key", "").strip()
        raw_rev = form.get("expected_revision", "").strip()
        raw_ret = form.get("return_to", "").strip()
        if not adj_key or not raw_rev.isdigit():
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Thiếu thông tin điều chỉnh.")
        try:
            revoke_punch_adjustment(
                get_write_engine(),
                adjustment_key=adj_key,
                expected_revision=int(raw_rev),
                decision_note="HR hoàn tác từ Popup Sơ duyệt",
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = "✓ Đã hoàn tác yêu cầu chỉnh giờ chấm."
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể hoàn tác: {orig_msg}"
        safe_ret = sanitize_return_to(raw_ret) if raw_ret else ""
        if safe_ret and safe_ret.startswith("/duyet-cong/so-bo"):
            base_part, sep_h, frag = safe_ret.partition("#")
            joiner = "&" if "?" in base_part else "?"
            target_url = f"{base_part}{joiner}{urlencode({'msg': msg})}{('#' + frag) if sep_h else ''}"
        else:
            target_url = f"/duyet-cong/so-bo?{urlencode({'msg': msg})}"
        return RedirectResponse(url=target_url, status_code=status.HTTP_303_SEE_OTHER)

    @application.post("/api/duyet-cong/edit-modal-save")
    async def api_prelim_edit_modal_save(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "APPROVER_BAN_HANG", "APPROVER_KHO_HANG", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        body = (await request.body()).decode("utf-8", errors="ignore")
        parsed = parse_qs(body, keep_blank_values=True)
        settings = get_settings()
        csrf_tok = (parsed.get("csrf_token", [""])[0] or "").strip()
        verify_csrf(request, user, settings, form_token=csrf_tok)

        emp_code = (parsed.get("employee_code", [""])[0] or "").strip().upper()
        shift_code = (parsed.get("shift_code", [""])[0] or "").strip()
        raw_date = (parsed.get("attendance_date", [""])[0] or "").strip()[:10]
        raw_ret = (parsed.get("return_to", [""])[0] or "").strip()
        raw_rev = (parsed.get("expected_rev", [""])[0] or "").strip()
        try:
            att_date = datetime.date.fromisoformat(raw_date)
            if raw_rev:
                exp_rev = int(raw_rev)
                if exp_rev < 0:
                    raise ValueError("expected_rev must be >= 0")
            else:
                exp_rev = None
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Dữ liệu không hợp lệ.") from exc

        from app.drive_import import normalize_shift_code

        forced_group = team_scope_group(user)
        shift_norm = normalize_shift_code(shift_code)
        if forced_group and shift_norm == "UNSCHEDULED":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ca UNSCHEDULED chỉ HR / OPS_PAYROLL / FOUNDER được đề xuất và duyệt.",
            )
        ro_engine = get_engine()
        ro_check = fetch_prelim_review(
            ro_engine,
            tab="all",
            group="ALL",
            date_from=att_date,
            date_to=att_date,
            query=emp_code,
            col_filters={"employeeCode": [emp_code]},
            include_filter_options=False,
            limit=200,
        )
        emp_day_rows = [
            r
            for r in ro_check["rows"]
            if str(r.get("employeeCode", "")).strip().upper() == emp_code
        ]
        matched_row = next(
            (r for r in emp_day_rows if normalize_shift_code(str(r.get("shiftCode", ""))) == shift_norm),
            None,
        )
        if forced_group:
            all_sched_groups = fetch_employee_day_schedule_groups(
                ro_engine, employee_code=emp_code, attendance_date=att_date
            )
            if (
                not emp_day_rows
                or matched_row is None
                or all_sched_groups != {forced_group}
                or any(
                    str(r.get("scheduleGroup") or "").strip().upper() != forced_group
                    or normalize_shift_code(str(r.get("shiftCode", ""))) == "UNSCHEDULED"
                    for r in emp_day_rows
                )
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Bạn chỉ có quyền đề xuất/duyệt chấm công thuộc đội {forced_group}.",
                )
        if matched_row is not None:
            shift_code = str(matched_row.get("shiftCode") or shift_code)

        seen_ids = [s.strip() for s in parsed.get("seen_punch_id", []) if s.strip().isdigit()]
        seen_add_specs = [s.strip() for s in parsed.get("seen_add_adj", []) if s.strip()]
        if seen_ids or seen_add_specs:
            day_detail = fetch_punch_day_detail(ro_engine, emp_code, att_date)
            allowed_punch_ids = {
                int(p["punchId"])
                for p in day_detail.get("punches", [])
                if p.get("punchId") is not None
            }
            for pid_s in seen_ids:
                if int(pid_s) not in allowed_punch_ids:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Lượt chấm không thuộc nhân viên hoặc ngày đang mở.",
                    )
            allowed_adj_keys = {
                str(p.get("adjustmentKey") or "").strip()
                for p in day_detail.get("punches", [])
                if str(p.get("adjustmentKey") or "").strip()
                and str(p.get("pendingOrAppliedAction") or "").strip().upper() == "ADD"
            }
            for spec in seen_add_specs:
                adj_key_s, _, _rev_s = spec.partition("|")
                if adj_key_s and adj_key_s not in allowed_adj_keys:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Đề xuất thêm giờ không thuộc nhân viên hoặc ngày đang mở.",
                    )

        write_engine = get_write_engine()
        punch_reason = (parsed.get("punch_reason", [""])[0] or "").strip() or "HR chỉnh trong Sơ duyệt"
        keep_ids = {s.strip() for s in parsed.get("keep_punch_id", []) if s.strip().isdigit()}
        adj_count = 0
        errors: list[str] = []

        # 1. Suppress unchecked (excess/duplicate) punches & retime modified punches
        for pid_s in seen_ids:
            pid = int(pid_s)
            if pid_s not in keep_ids:
                try:
                    propose_punch_adjustment(
                        write_engine,
                        employee_code=emp_code,
                        attendance_date=att_date,
                        action_code="SUPPRESS",
                        target_punch_id=pid,
                        new_punch_date_iso=None,
                        reason_code="EXCESS_PUNCH",
                        evidence_ref="/duyet-cong/so-bo",
                        note=punch_reason,
                        actor_email=user.email,
                        actor_role=user.role_code,
                        idempotency_key=f"modal-sup-{pid}-{uuid.uuid4().hex[:8]}",
                    )
                    adj_count += 1
                except DBAPIError as exc:
                    errors.append(str(getattr(exc, "orig", exc)).splitlines()[0])
            else:
                orig_t = (parsed.get(f"orig_time_{pid_s}", [""])[0] or "").strip()[:5]
                new_t = (parsed.get(f"retime_{pid_s}", [""])[0] or "").strip()[:5]
                if new_t and new_t != orig_t:
                    try:
                        datetime.time.fromisoformat(new_t)
                        propose_punch_adjustment(
                            write_engine,
                            employee_code=emp_code,
                            attendance_date=att_date,
                            action_code="RETIME",
                            target_punch_id=pid,
                            new_punch_date_iso=f"{att_date.isoformat()}T{new_t}:00+07:00",
                            reason_code="RETIME_FIX",
                            evidence_ref="/duyet-cong/so-bo",
                            note=punch_reason,
                            actor_email=user.email,
                            actor_role=user.role_code,
                            idempotency_key=f"modal-ret-{pid}-{uuid.uuid4().hex[:8]}",
                        )
                        adj_count += 1
                    except (ValueError, DBAPIError) as exc:
                        errors.append(str(getattr(exc, "orig", exc)).splitlines()[0])

        # 1b. Revoke unchecked PROPOSED ADD virtual punches (immediate self-undo)
        revoked_count = 0
        keep_add_keys = {k.strip() for k in parsed.get("keep_add_adj_key", []) if k.strip()}
        for spec in parsed.get("seen_add_adj", []):
            adj_key_s, _, rev_s = spec.strip().partition("|")
            if adj_key_s and adj_key_s not in keep_add_keys and rev_s.isdigit():
                try:
                    revoke_punch_adjustment(
                        write_engine,
                        adjustment_key=adj_key_s,
                        expected_revision=int(rev_s),
                        decision_note="HR bỏ chọn đề xuất thêm giờ từ Popup Sơ duyệt",
                        actor_email=user.email,
                        actor_role=user.role_code,
                    )
                    revoked_count += 1
                except DBAPIError as exc:
                    errors.append(str(getattr(exc, "orig", exc)).splitlines()[0])

        # 2. Add missing punch if provided (strict 4-eyes: PROPOSED, awaiting 2nd approver of matching team)
        add_t = (parsed.get("add_punch_time", [""])[0] or "").strip()[:5]
        if add_t:
            try:
                datetime.time.fromisoformat(add_t)
                propose_punch_adjustment(
                    write_engine,
                    employee_code=emp_code,
                    attendance_date=att_date,
                    action_code="ADD",
                    target_punch_id=None,
                    new_punch_date_iso=f"{att_date.isoformat()}T{add_t}:00+07:00",
                    reason_code="MISSING_PUNCH",
                    evidence_ref="/duyet-cong/so-bo",
                    note=punch_reason,
                    actor_email=user.email,
                    actor_role=user.role_code,
                    idempotency_key=f"modal-add-{emp_code}-{att_date.isoformat()}-{uuid.uuid4().hex[:8]}",
                )
                adj_count += 1
            except (ValueError, DBAPIError) as exc:
                errors.append(str(getattr(exc, "orig", exc)).splitlines()[0])

        # 3. Save Sớm / Trễ / PS / Ghi chú as DRAFT only (explicit approval happens separately)
        allow_early = (parsed.get("allow_early", [""])[0] or "") == "1"
        allow_late = (parsed.get("allow_late", [""])[0] or "") == "1"
        extra_shift = (parsed.get("extra_shift", [""])[0] or "") == "1"
        note = (parsed.get("note", [""])[0] or "").strip()
        try:
            from app.db import record_attendance_decision_and_sync

            res, synced_lich = record_attendance_decision_and_sync(
                write_engine,
                employee_code=emp_code,
                attendance_date=att_date,
                shift_code=shift_code,
                expected_rev=exp_rev,
                allow_early=allow_early,
                allow_late=allow_late,
                extra_shift=extra_shift,
                note=note,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            parts: list[str] = [f"✓ Đã lưu nháp v{res['revision']} cho {emp_code}"]
            if synced_lich:
                parts.append("(đã đồng bộ /lich)")
            if adj_count:
                parts.append(f"+ {adj_count} đề xuất giờ chấm (chờ duyệt 4-mắt)")
            if revoked_count:
                parts.append(f"+ hoàn tác {revoked_count} đề xuất thêm giờ")
            msg = " ".join(parts) + "."
            if errors:
                msg += f" (Lưu ý: {errors[0]})"
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể lưu: {orig_msg}"

        safe_ret = sanitize_return_to(raw_ret) if raw_ret else ""
        if safe_ret and safe_ret.startswith("/duyet-cong/so-bo"):
            base_part, sep_h, frag = safe_ret.partition("#")
            joiner = "&" if "?" in base_part else "?"
            target_url = f"{base_part}{joiner}{urlencode({'msg': msg})}{('#' + frag) if sep_h else ''}"
        else:
            target_url = f"/duyet-cong/so-bo?{urlencode({'msg': msg})}"
        return RedirectResponse(url=target_url, status_code=status.HTTP_303_SEE_OTHER)

    @application.get("/partials/duyet-cong/filter-options")
    def partial_prelim_filter_options(
        request: Request,
        col: str = Query(default=""),
        tab: str = Query(default="attention"),
        group: str = Query(default="ALL"),
        exc: str = Query(default=""),
        date_from: str = Query(default=""),
        date_to: str = Query(default=""),
        q: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "APPROVER_BAN_HANG", "APPROVER_KHO_HANG", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        col_key = col.strip()
        valid_col_keys = {c["key"] for c in PRELIM_COLUMNS}
        if col_key not in valid_col_keys or col_key == "passReason":
            return HTMLResponse(content="", status_code=200)
        forced_group = team_scope_group(user)
        if forced_group:
            group = forced_group
        d0: datetime.date | None = None
        d1: datetime.date | None = None
        try:
            if date_from.strip():
                d0 = datetime.date.fromisoformat(date_from.strip())
            if date_to.strip():
                d1 = datetime.date.fromisoformat(date_to.strip())
        except ValueError:
            d0 = None
            d1 = None
        branches = [b.strip().upper() for b in request.query_params.getlist("branch") if b.strip()]
        selected_vals = {v for v in request.query_params.getlist("selected") if v}
        res = fetch_prelim_review(
            engine,
            tab=tab,
            group=group,
            exc=exc,
            branch_code=branches,
            date_from=d0,
            date_to=d1,
            query=q,
            filter_col_keys=[col_key],
            include_filter_options=True,
            limit=1,
        )
        opts = res.get("filter_options", {}).get(col_key, [])
        parts: list[str] = []
        for opt in opts:
            esc = html.escape(str(opt), quote=True)
            checked = " checked" if str(opt) in selected_vals else ""
            parts.append(
                f'<label class="pr-cf-opt" data-cf-text="{esc}">'
                f'<input type="checkbox" class="pr-cf-chk" name="cf_{html.escape(col_key, quote=True)}" '
                f'value="{esc}" form="pr-col-filter-form"{checked}>'
                f"<span>{esc}</span></label>"
            )
        return HTMLResponse(content="".join(parts))

    @application.get("/duyet-cong/so-bo/export.csv")
    def prelim_review_export_csv(
        request: Request,
        tab: str = Query(default="attention"),
        group: str = Query(default="ALL"),
        exc: str = Query(default=""),
        date_from: str = Query(default=""),
        date_to: str = Query(default=""),
        q: str = Query(default=""),
        user: PortalUser = Depends(require_permission("export:csv")),
        engine: Engine = Depends(get_engine),
    ) -> StreamingResponse:
        forced_group = team_scope_group(user)
        if forced_group:
            group = forced_group
        branches = [b.strip().upper() for b in request.query_params.getlist("branch") if b.strip()]
        csv_cf: dict[str, list[str]] = {}
        for k in request.query_params.keys():
            if k.startswith("cf_"):
                vals = [v.strip() for v in request.query_params.getlist(k) if v.strip()]
                if vals:
                    csv_cf[k[3:]] = vals
        d0: datetime.date | None = None
        d1: datetime.date | None = None
        try:
            if date_from.strip():
                d0 = datetime.date.fromisoformat(date_from.strip())
            if date_to.strip():
                d1 = datetime.date.fromisoformat(date_to.strip())
        except ValueError as exc_dt:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Khoảng ngày không hợp lệ khi xuất CSV.",
            ) from exc_dt
        review = fetch_prelim_review(
            engine,
            tab=tab,
            group=group,
            exc=exc,
            branch_code=branches,
            date_from=d0,
            date_to=d1,
            query=q,
            col_filters=csv_cf or None,
            limit=2000,
        )
        headers = [
            "attendanceDate", "employeeCode", "employeeNickName", "displayName",
            "branchCode", "scheduleGroup", "shiftCode", "punch1", "punch2", "punch3", "punch4",
            "totalWorkingMin", "dayMin", "nightMin", "otMin", "totalManDay",
            "punchStatusFlag", "decisionStatus", "note",
        ]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for r in review["rows"]:
            row_vals = []
            for h in headers:
                v = r.get(h)
                s = "" if v is None else str(v)
                if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
                    s = "'" + s
                row_vals.append(s)
            writer.writerow(row_vals)
        content = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return StreamingResponse(
            io.BytesIO(content),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="so-bo-cham-cong.csv"'},
        )

    @application.get("/duyet-cong/da-duyet", response_class=HTMLResponse)
    def reviewed_ledger_page(
        request: Request,
        q: str = Query(default=""),
        msg: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        statuses = [s.strip().upper() for s in request.query_params.getlist("status") if s.strip()]
        if not statuses:
            # Default /duyet-cong/da-duyet to APPROVED only — drafts saved via "Lưu" (PENDING)
            # stay on /duyet-cong/so-bo until HR explicitly clicks "Duyệt".
            statuses = ["APPROVED"]
        branches = [b.strip().upper() for b in request.query_params.getlist("branch") if b.strip()]
        rows = fetch_reviewed_ledger(
            engine,
            status_filter=statuses,
            branch_code=branches,
            query=q,
        )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="reviewed_ledger.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "reviewed_ledger",
                "page_title": "Sổ Đã duyệt (Reviewed Ledger)",
                "rows": rows,
                "status_filter": ",".join(statuses),
                "branch_code": ",".join(branches),
                "query": q.strip(),
                "msg": msg,
                "writes_enabled": _ui_writes_enabled(settings),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.post("/api/duyet-cong/record")
    async def api_record_attendance_decision(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
            exp_rev_raw = form.get("expected_rev", "").strip()
            if exp_rev_raw:
                exp_rev = int(exp_rev_raw)
                if exp_rev < 0:
                    raise ValueError("expected_rev must be >= 0")
            else:
                exp_rev = None
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Dữ liệu quyết định chấm công không hợp lệ.",
            ) from exc
        emp_code = form.get("employee_code", "").strip().upper()
        shift_code = form.get("shift_code", "").strip()
        allow_early = form.get("allow_early", "") == "1"
        allow_late = form.get("allow_late", "") == "1"
        extra_shift = form.get("extra_shift", "") == "1"
        note = form.get("note", "").strip()
        tab = form.get("tab", "attention").strip()
        grp = form.get("group", "ALL").strip().upper()
        raw_ret = form.get("return_to", "").strip()
        try:
            from app.db import record_attendance_decision_and_sync

            res, synced_lich = record_attendance_decision_and_sync(
                get_write_engine(),
                employee_code=emp_code,
                attendance_date=adate,
                shift_code=shift_code,
                expected_rev=exp_rev,
                allow_early=allow_early,
                allow_late=allow_late,
                extra_shift=extra_shift,
                note=note,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = f"✓ Đã lưu nháp v{res['revision']} cho {emp_code} ({adate.strftime('%d/%m')} · {shift_code})"
            if synced_lich:
                msg += " (đã đồng bộ /lich)."
            else:
                msg += "."
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể lưu quyết định: {orig_msg}"
        safe_ret = sanitize_return_to(raw_ret) if raw_ret else ""
        if safe_ret and safe_ret.startswith("/duyet-cong/so-bo"):
            base_part, sep_h, frag = safe_ret.partition("#")
            joiner = "&" if "?" in base_part else "?"
            target_url = f"{base_part}{joiner}{urlencode({'msg': msg})}{('#' + frag) if sep_h else ''}"
        else:
            target_url = f"/duyet-cong/so-bo?{urlencode({'tab': tab, 'group': grp, 'msg': msg})}"
        return RedirectResponse(
            url=target_url,
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/duyet-cong/quick-resolve")
    async def api_quick_resolve_prelim(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        emp_code = form.get("employee_code", "").strip().upper()
        shift_code = form.get("shift_code", "").strip()
        quick_code = form.get("quick_code", "").strip().upper()
        tab = form.get("tab", "attention").strip()
        grp = form.get("group", "ALL").strip().upper()
        exc = form.get("exc", "").strip().lower()
        cols_csv = form.get("cols", "").strip()
        try:
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
        except ValueError as exc_err:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ngày không hợp lệ.",
            ) from exc_err

        presets = {
            "CONFIRM_EXTRA": (False, False, True, "Xác nhận ca phát sinh hợp lệ"),
            "CONFIRM_UNSCHED": (False, False, True, "Xác nhận đi làm ngoài lịch hợp lệ"),
        }
        if quick_code not in presets:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Hành động xử lý nhanh không hợp lệ.",
            )
        raw_rev = form.get("expected_rev", "").strip()
        expected_rev: int | None = int(raw_rev) if raw_rev.isdigit() else None
        allow_early, allow_late, extra_flag, note_text = presets[quick_code]
        try:
            from app.db import record_attendance_decision_and_sync

            can_self_approve = (not extra_flag) or (user.role_code == "FOUNDER")
            _saved, synced_lich = record_attendance_decision_and_sync(
                get_write_engine(),
                employee_code=emp_code,
                attendance_date=adate,
                shift_code=shift_code,
                expected_rev=expected_rev,
                allow_early=allow_early,
                allow_late=allow_late,
                extra_shift=extra_flag,
                note=note_text,
                actor_email=user.email,
                actor_role=user.role_code,
                auto_approve=can_self_approve,
                preserve_note=True,
                preserve_flags=True,
            )
            if can_self_approve:
                msg = f"✓ Đã xử lý nhanh & duyệt {emp_code} ({adate.strftime('%d/%m')}): {note_text}" + (" (đã đồng bộ /lich)." if synced_lich else ".")
            else:
                msg = f"✓ Đã ghi nhận nháp Ca PS {emp_code} ({adate.strftime('%d/%m')}): {note_text} — chờ FOUNDER/người thứ 2 duyệt" + (" (đã đồng bộ /lich)." if synced_lich else ".")
        except DBAPIError as exc_err:
            orig_msg = str(getattr(exc_err, "orig", exc_err)).splitlines()[0]
            msg = f"Không thể xử lý nhanh: {orig_msg}"
        q_params: dict[str, str] = {"tab": tab, "group": grp, "msg": msg}
        if exc:
            q_params["exc"] = exc
        if cols_csv:
            q_params["cols"] = cols_csv
        return RedirectResponse(
            url=f"/duyet-cong/so-bo?{urlencode(q_params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/duyet-cong/quick-resolve-bulk")
    async def api_quick_resolve_prelim_bulk(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        quick_code = form.get("quick_code", "").strip().upper()
        presets = {
            "CONFIRM_EXTRA": (False, False, True, "Xác nhận ca phát sinh hợp lệ"),
            "CONFIRM_UNSCHED": (False, False, True, "Xác nhận đi làm ngoài lịch hợp lệ"),
        }
        if quick_code not in presets:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Hành động xử lý hàng loạt không hợp lệ.",
            )
        raw_items = form.get("items_json", "").strip()
        try:
            items = json.loads(raw_items) if raw_items else []
        except ValueError as exc_err:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Danh sách dòng chọn không hợp lệ.",
            ) from exc_err
        if not isinstance(items, list) or not items:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Vui lòng chọn ít nhất 1 dòng.",
            )
        if len(items) > 500:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tối đa 500 dòng mỗi lần duyệt hàng loạt.",
            )
        allow_early, allow_late, extra_flag, note_text = presets[quick_code]
        ok_cnt = 0
        err_cnt = 0
        first_err = ""
        for it in items:
            if not isinstance(it, dict):
                err_cnt += 1
                continue
            emp_code = str(it.get("employee_code") or "").strip().upper()
            shift_code = str(it.get("shift_code") or "").strip()
            raw_date = str(it.get("attendance_date") or "").strip()
            raw_rev = str(it.get("expected_rev") or "").strip()
            if not emp_code or not shift_code or not raw_date:
                err_cnt += 1
                continue
            try:
                adate = datetime.date.fromisoformat(raw_date)
                expected_rev: int | None = int(raw_rev) if raw_rev.isdigit() else None
                saved = record_attendance_decision(
                    get_write_engine(),
                    employee_code=emp_code,
                    attendance_date=adate,
                    shift_code=shift_code,
                    expected_rev=expected_rev,
                    allow_early=allow_early,
                    allow_late=allow_late,
                    extra_shift=extra_flag,
                    note=note_text,
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
                approve_attendance_decision(
                    get_write_engine(),
                    decision_id=int(saved["decisionId"]),
                    action="APPROVE",
                    actor_email=user.email,
                    actor_role=user.role_code,
                )
                ok_cnt += 1
            except (DBAPIError, ValueError) as exc_err:
                err_cnt += 1
                if not first_err:
                    first_err = str(getattr(exc_err, "orig", exc_err)).splitlines()[0]
        msg = f"✓ Đã xử lý & duyệt hàng loạt {ok_cnt}/{len(items)} dòng: {note_text}."
        if err_cnt:
            msg += f" (Bỏ qua {err_cnt} dòng lỗi: {first_err})"
        q_params: dict[str, str] = {
            "tab": form.get("tab", "attention").strip() or "attention",
            "group": form.get("group", "ALL").strip().upper() or "ALL",
            "msg": msg,
        }
        for key in ("branch", "date_from", "date_to", "exc", "cols"):
            val = form.get(key, "").strip()
            if val:
                q_params[key] = val
        return RedirectResponse(
            url=f"/duyet-cong/so-bo?{urlencode(q_params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/duyet-cong/approve-bulk")
    async def api_bulk_approve_attendance_decisions(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "APPROVER_BAN_HANG", "APPROVER_KHO_HANG", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        raw_body = (await request.body()).decode("utf-8", errors="replace")
        parsed_form = parse_qs(raw_body, keep_blank_values=True)
        def _fv(key: str, default: str = "") -> str:
            vals = parsed_form.get(key)
            return vals[0] if vals else default
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=_fv("csrf_token", ""))
        approve_all = _fv("approve_all_pending", "") == "1"
        approve_all_good = _fv("approve_all_good", "") == "1"
        tab = _fv("tab", "all").strip()
        if "group" in parsed_form and not _fv("group", "").strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Bộ lọc nhóm không hợp lệ khi duyệt hàng loạt.",
            )
        grp = _fv("group", "ALL").strip().upper()
        forced_group = team_scope_group(user)
        if forced_group:
            grp = forced_group
        branch_f = _fv("branch", "").strip()
        if approve_all_good:
            df_raw = _fv("date_from", "").strip()
            dt_raw = _fv("date_to", "").strip()
            q_raw = _fv("q", "").strip()
            good_branches = [b.strip().upper() for b in parsed_form.get("branch", []) if str(b).strip()]
            good_cf: dict[str, list[str]] = {}
            for k, vals in parsed_form.items():
                if k.startswith("cf_"):
                    clean_vals = [str(v).strip() for v in vals if str(v).strip()]
                    if clean_vals:
                        good_cf[k[3:]] = clean_vals
            try:
                d_from = datetime.date.fromisoformat(df_raw) if df_raw else None
                d_to = datetime.date.fromisoformat(dt_raw) if dt_raw else None
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Khoảng ngày không hợp lệ khi duyệt hàng loạt.",
                ) from exc
            good_data = fetch_prelim_review(
                get_engine(),
                tab="good",
                group=grp,
                branch_code=good_branches,
                date_from=d_from,
                date_to=d_to,
                query=q_raw,
                col_filters=good_cf or None,
                limit=5000,
            )
            created_ids: list[int] = []
            skipped_locked = 0
            skipped_unlocked = 0
            day_lock_cache: dict[tuple[str, datetime.date], bool] = {}
            from app.db import is_schedule_day_locked

            for grow in good_data["rows"]:
                # Day locks belong to the schedule's work branch, not the employee's home branch.
                g_bc = str(grow.get("workBranchCode") or grow.get("branchCode") or "").strip().upper()
                g_ad = grow.get("attendanceDate")
                if g_bc and isinstance(g_ad, datetime.date):
                    cache_key = (g_bc, g_ad)
                    if cache_key not in day_lock_cache:
                        day_lock_cache[cache_key] = is_schedule_day_locked(
                            get_engine(), branch_code=g_bc, attendance_date=g_ad
                        )
                    if not day_lock_cache[cache_key]:
                        skipped_unlocked += 1
                        continue
                else:
                    skipped_unlocked += 1
                    continue
                try:
                    did_cur = grow.get("decisionId")
                    if did_cur is not None and str(grow.get("decisionStatus")) in ("DRAFT", "PENDING"):
                        created_ids.append(int(did_cur))
                    else:
                        raw_rev = grow.get("revision")
                        exp_rev: int | None = int(raw_rev) if raw_rev is not None else None
                        saved = record_attendance_decision(
                            get_write_engine(),
                            employee_code=str(grow["employeeCode"]),
                            attendance_date=grow["attendanceDate"],
                            shift_code=str(grow["shiftCode"]),
                            expected_rev=exp_rev,
                            allow_early=bool(grow.get("allowEarly")),
                            allow_late=bool(grow.get("allowLate")),
                            extra_shift=False,
                            note="Duyệt nhanh danh sách Đạt chuẩn BRD",
                            actor_email=user.email,
                            actor_role=user.role_code,
                        )
                        created_ids.append(int(saved["decisionId"]))
                except DBAPIError:
                    skipped_locked += 1
            res = bulk_approve_attendance_decisions(
                get_write_engine(),
                decision_ids=created_ids,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            total_skip = int(res["skippedCount"]) + skipped_locked
            skip_parts: list[str] = []
            if total_skip:
                skip_parts.append(f"{total_skip} dòng đã khóa/trùng")
            if skipped_unlocked:
                skip_parts.append(f"{skipped_unlocked} dòng ngày chưa khóa lịch")
            msg = (
                f"✓ Đã duyệt nhanh {res['approvedCount']} dòng Đạt chuẩn BRD sang Đã duyệt"
                + (f" (bỏ qua {', '.join(skip_parts)})." if skip_parts else ".")
            )
            redir_q: dict[str, str] = {"tab": tab, "group": grp, "msg": msg}
            if q_raw:
                redir_q["q"] = q_raw
            if df_raw:
                redir_q["date_from"] = df_raw
            if dt_raw:
                redir_q["date_to"] = dt_raw
            redir_pairs = list(redir_q.items())
            for b_val in good_branches:
                redir_pairs.append(("branch", b_val))
            for cf_k, cf_vals in good_cf.items():
                for cf_v in cf_vals:
                    redir_pairs.append((f"cf_{cf_k}", cf_v))
            return RedirectResponse(
                url=f"/duyet-cong/so-bo?{urlencode(redir_pairs)}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        if approve_all:
            raw_branches = [b.strip().upper() for b in parsed_form.get("branch", []) if str(b).strip()]
            raw_df = (parsed_form.get("date_from", [""])[0] or "").strip()
            raw_dt = (parsed_form.get("date_to", [""])[0] or "").strip()
            exc_sc = (parsed_form.get("exc", [""])[0] or "").strip()
            q_sc = (parsed_form.get("q", [""])[0] or "").strip()
            pending_cf: dict[str, list[str]] = {}
            for k, vals in parsed_form.items():
                if k.startswith("cf_"):
                    clean_vals = [str(v).strip() for v in vals if str(v).strip()]
                    if not clean_vals or len(clean_vals) != len(vals):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Bộ lọc cột không hợp lệ khi duyệt hàng loạt.",
                        )
                    pending_cf[k[3:]] = clean_vals
            d_from_sc: datetime.date | None = None
            d_to_sc: datetime.date | None = None
            try:
                if raw_df:
                    d_from_sc = datetime.date.fromisoformat(raw_df)
                if raw_dt:
                    d_to_sc = datetime.date.fromisoformat(raw_dt)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Khoảng ngày không hợp lệ khi duyệt hàng loạt.",
                ) from exc
            try:
                ids = fetch_pending_decision_ids(
                    get_engine(),
                    tab=tab,
                    group=grp,
                    exc=exc_sc,
                    branch_code=raw_branches,
                    date_from=d_from_sc,
                    date_to=d_to_sc,
                    query=q_sc,
                    col_filters=pending_cf or None,
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Bộ lọc không hợp lệ khi duyệt hàng loạt.",
                ) from exc
        else:
            ids = []
            for raw in parsed_form.get("decision_ids", []):
                s = str(raw).strip()
                if s.isdigit():
                    ids.append(int(s))
        try:
            res = bulk_approve_attendance_decisions(
                get_write_engine(),
                decision_ids=ids,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = (
                f"✓ Đã duyệt hàng loạt {res['approvedCount']} bản ghi và chuyển sang tab Đã duyệt"
                + (f" (bỏ qua {res['skippedCount']})." if res["skippedCount"] else ".")
            )
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể duyệt hàng loạt: {orig_msg}"
        return RedirectResponse(
            url=f"/duyet-cong/so-bo?{urlencode({'tab': tab, 'group': grp, 'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/duyet-cong/approve")
    async def api_approve_attendance_decision(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "APPROVER_BAN_HANG", "APPROVER_KHO_HANG", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            did = int(form.get("decision_id", "0"))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="decision_id không hợp lệ.",
            ) from exc
        action = form.get("action", "APPROVE").strip().upper()
        raw_ret = form.get("return_to", "/duyet-cong/da-duyet").strip()
        safe_ret = raw_ret if raw_ret.startswith("/duyet-cong/") else "/duyet-cong/da-duyet"
        try:
            res = approve_attendance_decision(
                get_write_engine(),
                decision_id=did,
                action=action,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = f"✓ Đã cập nhật trạng thái quyết định #{res['decisionId']}: {res['decisionStatus']}."
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể duyệt/thu hồi: {orig_msg}"
        sep = "&" if "?" in safe_ret else "?"
        return RedirectResponse(
            url=f"{safe_ret}{sep}{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/admin/bao-mat", response_class=HTMLResponse)
    def admin_security_page(
        request: Request,
        msg: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        role_options = [
            "EMPLOYEE",
            "AUDITOR",
            "HR",
            "APPROVER_BAN_HANG",
            "APPROVER_KHO_HANG",
            "OPS_PAYROLL",
            "FOUNDER",
        ]
        return TEMPLATES.TemplateResponse(
            request=request,
            name="admin_security.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "admin_security",
                "page_title": "Bảo mật & Phân quyền",
                "users": fetch_portal_users_admin(engine),
                "role_permissions": fetch_role_permission_matrix(engine),
                "role_options": role_options,
                "msg": msg.strip(),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.post("/api/admin/bao-mat/role")
    async def api_admin_set_role(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        email = form.get("email", "").strip().lower()
        emp_code = form.get("employee_code", "").strip().upper()
        role_code = form.get("role_code", "").strip().upper()
        branch_scope = form.get("branch_scope", "").strip()
        is_active = form.get("is_active", "") == "1"
        try:
            res = admin_set_portal_user_role(
                get_write_engine(),
                email=email,
                employee_code=emp_code,
                role_code=role_code,
                branch_scope=branch_scope,
                is_active=is_active,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            st_lbl = "Hoạt động" if res["isActive"] else "Đã khóa"
            msg = f"✓ Đã cập nhật {res['email']} → {res['roleCode']} ({st_lbl})."
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật quyền: {orig_msg}"
        return RedirectResponse(
            url=f"/admin/bao-mat?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/lich/nguyen-tac", response_class=HTMLResponse)
    def schedule_rules_page(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        rules_data = fetch_schedule_rules_page(engine)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="schedule_rules.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "lich_rules",
                "page_title": "Bảng Nguyên tắc Lịch",
                "writes_enabled": _ui_writes_enabled(settings),
                **rules_data,
            },
        )

    @application.post("/api/schedule/approval")
    async def api_schedule_approval(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            vid = int(form.get("version_id", "0"))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="version_id không hợp lệ.",
            ) from exc
        action = form.get("action", "").strip().upper()
        reason = form.get("reason", "").strip()
        branch_code = form.get("branch_code", "CN1").strip().upper() or "CN1"
        raw_grp = form.get("group", "").strip().upper()
        if raw_grp not in ("KHO_HANG", "BAN_HANG"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Nhóm lịch không hợp lệ (chỉ chấp nhận KHO_HANG hoặc BAN_HANG).",
            )
        grp = raw_grp
        grp_label = "Bán Hàng" if grp == "BAN_HANG" else "Kho Hàng"
        week = form.get("week", "").strip()
        try:
            res = transition_schedule_approval(
                get_write_engine(),
                version_id=vid,
                schedule_group=grp,
                action=action,
                reason=reason,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = (
                f"✓ Đã cập nhật trạng thái duyệt {grp_label} {res['branchCode']} "
                f"tuần {res['periodStart']}: {res['groupApprovalStatus']} "
                f"(Lịch chung: {res['parentApprovalStatus']})."
            )
        except (DBAPIError, ValueError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật trạng thái duyệt: {orig_msg}"
        params = {"group": grp, "msg": msg}
        if grp == "KHO_HANG":
            params["branch"] = branch_code
        if week:
            params["week"] = week
        return RedirectResponse(
            url=f"/lich?{urlencode(params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/schedule/approval-batch")
    async def api_schedule_approval_batch(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        raw_grp = form.get("group", "BAN_HANG").strip().upper()
        if raw_grp not in ("KHO_HANG", "BAN_HANG"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Nhóm lịch không hợp lệ (chỉ chấp nhận KHO_HANG hoặc BAN_HANG).",
            )
        action = form.get("action", "").strip().upper()
        reason = form.get("reason", "").strip()
        week = form.get("week", "").strip()
        raw_ids = form.get("version_ids", "")
        try:
            vids = [int(x.strip()) for x in raw_ids.split(",") if x.strip()]
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="version_ids không hợp lệ.",
            ) from exc
        grp_label = "Bán Hàng" if raw_grp == "BAN_HANG" else "Kho Hàng"
        try:
            results = transition_schedule_group_batch(
                get_write_engine(),
                version_ids=vids,
                schedule_group=raw_grp,
                action=action,
                reason=reason,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            if results:
                b_list = ", ".join(str(r["branchCode"]) for r in results)
                msg = (
                    f"✓ Đã cập nhật {grp_label} ({b_list}) tuần {results[0]['periodStart']}: "
                    f"{results[0]['groupApprovalStatus']}."
                )
            else:
                msg = f"Không có chi nhánh nào phù hợp để thực hiện thao tác {action}."
        except (DBAPIError, ValueError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật hàng loạt {grp_label}: {orig_msg}"
        params = {"group": raw_grp, "msg": msg}
        if week:
            params["week"] = week
        return RedirectResponse(
            url=f"/lich?{urlencode(params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/partials/lich/substitutes", response_class=HTMLResponse)
    def partial_schedule_substitutes(
        request: Request,
        shift_code: str = Query(...),
        attendance_date: str = Query(...),
        branch_code: str = Query(default=""),
        picker_id: str = Query(default="picker"),
        field_name: str = Query(default="employee_code"),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        try:
            adate = datetime.date.fromisoformat(attendance_date.strip()[:10])
        except ValueError:
            return HTMLResponse(content='<div class="lich-picker-empty muted">Ngày không hợp lệ.</div>')
        safe_field = "new_employee_code" if field_name == "new_employee_code" else "employee_code"
        safe_picker_id = "".join(ch for ch in picker_id if ch.isalnum() or ch in ("-", "_"))[:64] or "picker"
        candidates = fetch_substitute_candidates(
            engine,
            shift_code=shift_code,
            attendance_date=adate,
            branch_code=branch_code,
            limit=6,
        )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/schedule_employee_results.html",
            context={
                "request": request,
                "picker_id": safe_picker_id,
                "field_name": safe_field,
                "employees": candidates,
                "branch_code": branch_code.strip().upper(),
                "is_substitute_mode": True,
                "writes_enabled": _ui_writes_enabled(settings),
            },
        )

    @application.post("/api/lich/shift-target")
    async def api_set_shift_target(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        grp = "BAN_HANG" if form.get("group", "KHO_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        branch_code = form.get("branch_code", "CN1").strip().upper() or "CN1"
        shift_code = form.get("shift_code", "").strip().upper()
        week = form.get("week", "").strip()
        raw_t = form.get("target_headcount", "").strip()
        try:
            target_val: int | None = None if raw_t == "" else int(raw_t)
            set_shift_target_headcount(
                get_write_engine(),
                branch_code=branch_code,
                shift_code=shift_code,
                target_headcount=target_val,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = (
                f"✓ Đã đặt định biên {shift_code} ({branch_code}): {target_val} người/ngày."
                if target_val is not None
                else f"✓ Đã xóa định biên ca {shift_code} ({branch_code})."
            )
        except (ValueError, DBAPIError) as exc:
            orig = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật định biên: {orig}"
        params = {"group": grp, "branch": branch_code, "msg": msg}
        if week:
            params["week"] = week
        return RedirectResponse(url=f"/lich?{urlencode(params)}", status_code=status.HTTP_303_SEE_OTHER)

    @application.get("/partials/lich/employee-week-card", response_class=HTMLResponse)
    def partial_employee_week_card(
        request: Request,
        employee_code: str = Query(...),
        week_start: str = Query(...),
        focus_date: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        try:
            ws = datetime.date.fromisoformat(week_start.strip()[:10])
        except ValueError:
            return HTMLResponse(content="")
        fd: datetime.date | None = None
        if focus_date.strip():
            try:
                fd = datetime.date.fromisoformat(focus_date.strip()[:10])
            except ValueError:
                fd = None
        ws_monday = ws - datetime.timedelta(days=ws.weekday())
        snap = fetch_employee_week_snapshot(
            engine,
            employee_code=employee_code,
            week_start=ws_monday,
            focus_date=fd or ws,
        )
        if not snap:
            return HTMLResponse(content="")
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/employee_week_card.html",
            context={"request": request, "s": snap},
        )

    @application.get("/partials/lich/drive-import/close", response_class=HTMLResponse)
    def partial_drive_import_close() -> HTMLResponse:
        return HTMLResponse(content="")

    @application.get("/partials/lich/drive-import/files", response_class=HTMLResponse)
    def partial_drive_import_files(
        request: Request,
        group: str = Query(default="KHO_HANG"),
        branch: str = Query(default="CN1"),
        week: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
    ) -> HTMLResponse:
        from app.drive_import import DEFAULT_DRIVE_FOLDER_ID, list_drive_excel_files
        settings = get_settings()
        err = ""
        files: list[dict[str, Any]] = []
        try:
            files = list_drive_excel_files(DEFAULT_DRIVE_FOLDER_ID)
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/drive_import_panel.html",
            context={
                "request": request,
                "files": files,
                "error": err,
                "folder_id": DEFAULT_DRIVE_FOLDER_ID,
                "group": group,
                "branch": branch,
                "week": week,
                "csrf_token": make_csrf_token(user, settings),
                "writes_enabled": _ui_writes_enabled(settings),
            },
        )

    @application.post("/api/lich/drive-import/preview", response_class=HTMLResponse)
    async def api_drive_import_preview(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        engine: Engine = Depends(get_engine),
    ) -> Response:
        from app.drive_import import (
            DEFAULT_DRIVE_FOLDER_ID,
            extract_drive_excel_rows,
            match_rows_against_aliases,
            normalize_shift_code,
        )
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        file_id = form.get("file_id", "").strip()
        import_style = form.get("import_style", "MERGE_EMPTY").strip().upper()
        if import_style not in ("MERGE_EMPTY", "UPSERT_DIFF", "REPLACE_DRAFT", "REPLACE_SCRATCH"):
            import_style = "MERGE_EMPTY"
        raw_week = form.get("target_week", "").strip()
        target_week: int | None = int(raw_week) if raw_week.isdigit() else None
        raw_year = form.get("target_year", "").strip()
        target_year: int | None = int(raw_year) if raw_year.isdigit() else None
        selected_tabs_raw = form.get("selected_tabs", "").strip()
        selected_tabs = [t.strip() for t in selected_tabs_raw.split(",") if t.strip()]
        if not file_id:
            return HTMLResponse(content='<div class="banner banner-warn">Vui lòng chọn một file .xlsx trên Google Drive.</div>')
        try:
            extracted = await asyncio.to_thread(
                _extract_drive_excel_rows_serialized,
                extract_drive_excel_rows,
                folder_id=DEFAULT_DRIVE_FOLDER_ID,
                file_id=file_id,
                target_week=target_week,
                target_year=target_year,
                selected_tabs=selected_tabs or None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("drive_import_preview failed err_type=%s", type(exc).__name__)
            return HTMLResponse(
                content='<div class="banner banner-warn">Không đọc được file Excel từ Drive. Vui lòng kiểm tra file/tab và thử lại.</div>'
            )
        aliases = fetch_all_employee_aliases(engine)
        matched, unresolved = match_rows_against_aliases(extracted.get("rows") or [], aliases)
        branches = sorted({str(r["branchCode"]) for r in matched + unresolved})
        return TEMPLATES.TemplateResponse(
            request=request,
            name="partials/drive_import_preview.html",
            context={
                "request": request,
                "file": extracted.get("file") or {},
                "sheet_names": extracted.get("sheetNames") or [],
                "selected_tabs": selected_tabs,
                "meta": extracted.get("meta") or [],
                "import_style": import_style,
                "target_week": target_week,
                "target_year": target_year,
                "matched": matched,
                "unresolved": unresolved,
                "branches": branches,
                "group": form.get("group", "KHO_HANG"),
                "branch": form.get("branch", "CN1"),
                "week": form.get("week", ""),
                "csrf_token": make_csrf_token(user, settings),
                "writes_enabled": _ui_writes_enabled(settings),
            },
        )

    @application.post("/api/lich/drive-import/apply")
    async def api_drive_import_apply(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
        engine: Engine = Depends(get_engine),
    ) -> Response:
        from app.drive_import import (
            DEFAULT_DRIVE_FOLDER_ID,
            extract_drive_excel_rows,
            match_rows_against_aliases,
            normalize_shift_code,
        )
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        file_id = form.get("file_id", "").strip()
        import_style = form.get("import_style", "MERGE_EMPTY").strip().upper()
        if import_style not in ("MERGE_EMPTY", "UPSERT_DIFF", "REPLACE_DRAFT", "REPLACE_SCRATCH"):
            import_style = "MERGE_EMPTY"
        raw_week = form.get("target_week", "").strip()
        target_week: int | None = int(raw_week) if raw_week.isdigit() else None
        raw_year = form.get("target_year", "").strip()
        target_year: int | None = int(raw_year) if raw_year.isdigit() else None
        selected_tabs_raw = form.get("selected_tabs", "").strip()
        selected_tabs = [t.strip() for t in selected_tabs_raw.split(",") if t.strip()]
        grp = "BAN_HANG" if form.get("group", "KHO_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        branch = form.get("branch", "CN1").strip().upper() or "CN1"
        week = form.get("week", "").strip()
        try:
            extracted = await asyncio.to_thread(
                _extract_drive_excel_rows_serialized,
                extract_drive_excel_rows,
                folder_id=DEFAULT_DRIVE_FOLDER_ID,
                file_id=file_id,
                target_week=target_week,
                target_year=target_year,
                selected_tabs=selected_tabs or None,
            )
            aliases = fetch_all_employee_aliases(engine)
            matched, unresolved = match_rows_against_aliases(extracted.get("rows") or [], aliases)
            write_eng = get_write_engine()
            fmeta = extracted.get("file") or {}
            fname = str(fmeta.get("name") or "drive.xlsx")
            result = commit_drive_excel_import_atomic(
                engine,
                write_eng,
                drive_file_id=file_id,
                drive_file_name=fname,
                drive_md5=str(fmeta.get("md5Checksum") or ""),
                import_style=import_style,
                target_week=target_week,
                target_year=target_year,
                matched=matched,
                unresolved=unresolved,
                actor_email=user.email,
                actor_role=user.role_code,
                normalize_shift_fn=normalize_shift_code,
            )
            deleted_scratch = result["deleted_scratch"]
            inserted = result["inserted"]
            skipped = result["skipped"]
            scratch_msg = f"đã xóa {deleted_scratch} ca cũ, " if import_style == "REPLACE_SCRATCH" else ""
            msg = (
                f"✓ Import {fname} ({import_style}): {scratch_msg}thêm {inserted} ca, bỏ qua {skipped}, "
                f"giữ lại {len(unresolved)} tên chưa gắn mã NV để HR xử lý."
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("drive_import_commit failed err_type=%s", type(exc).__name__)
            msg = "Không thể hoàn tất import Excel từ Drive. Vui lòng kiểm tra lịch hiện tại trước khi thử lại."
        params = {"group": grp, "branch": branch, "msg": msg}
        if week:
            params["week"] = week
        return RedirectResponse(url=f"/lich?{urlencode(params)}", status_code=status.HTTP_303_SEE_OTHER)

    @application.post("/api/lich/unresolved/resolve")
    async def api_resolve_unresolved_employee(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        grp = "BAN_HANG" if form.get("group", "KHO_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        branch = form.get("branch", "CN1").strip().upper() or "CN1"
        week = form.get("week", "").strip()
        try:
            uid = int(form.get("unresolved_id", "0"))
            emp_code = form.get("employee_code", "").strip().upper()
            save_alias = form.get("save_alias", "") == "1"
            res = resolve_unresolved_schedule_employee(
                get_write_engine(),
                unresolved_id=uid,
                employee_code=emp_code,
                save_alias=save_alias,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            extra_resolved = 0
            if save_alias:
                # Auto-resolve sibling PENDING rows with the same (branchCode, lookupKey) in 1 click!
                target_rows = fetch_unresolved_schedule_employees(get_engine(), limit=200)
                cur_row = next((x for x in target_rows if x["unresolvedId"] == uid), None)
                if cur_row is None:
                    raw_match = form.get("raw_name_key", "").strip().upper()
                    bc_match = form.get("row_branch_code", "").strip().upper()
                    if raw_match and bc_match:
                        for sib in target_rows:
                            if sib["branchCode"].upper() == bc_match and sib["lookupKey"].upper() == raw_match:
                                try:
                                    resolve_unresolved_schedule_employee(
                                        get_write_engine(),
                                        unresolved_id=int(sib["unresolvedId"]),
                                        employee_code=emp_code,
                                        save_alias=False,
                                        actor_email=user.email,
                                        actor_role=user.role_code,
                                    )
                                    extra_resolved += 1
                                except DBAPIError:
                                    pass
            alias_msg = " (đã lưu alias cho lần sau)" if res.get("aliasSaved") else ""
            bulk_msg = f" + tự gắn thêm {extra_resolved} dòng trùng tên" if extra_resolved > 0 else ""
            msg = f"✓ Đã gắn mã {res['employeeCode']} vào lịch{bulk_msg}{alias_msg}."
        except (ValueError, DBAPIError) as exc:
            orig = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể gắn mã NV: {orig}"
        params = {"group": grp, "branch": branch, "msg": msg}
        if week:
            params["week"] = week
        return RedirectResponse(url=f"/lich?{urlencode(params)}", status_code=status.HTTP_303_SEE_OTHER)

    @application.post("/api/lich/unresolved/dismiss")
    async def api_dismiss_unresolved_employee(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        grp = "BAN_HANG" if form.get("group", "KHO_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        branch = form.get("branch", "CN1").strip().upper() or "CN1"
        week = form.get("week", "").strip()
        try:
            uid = int(form.get("unresolved_id", "0"))
            dismiss_unresolved_schedule_employee(
                get_write_engine(),
                unresolved_id=uid,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = "✓ Đã bỏ qua bản ghi chưa gắn mã."
        except (ValueError, DBAPIError) as exc:
            msg = f"Không thể bỏ qua: {str(exc)}"
        params = {"group": grp, "branch": branch, "msg": msg}
        if week:
            params["week"] = week
        return RedirectResponse(url=f"/lich?{urlencode(params)}", status_code=status.HTTP_303_SEE_OTHER)

    @application.post("/api/schedule/generate-12w")
    async def api_generate_12w_from_anchor(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            anchor_monday = datetime.date.fromisoformat(form.get("anchor_monday", "2026-12-28").strip())
            target_start = datetime.date.fromisoformat(form.get("target_start", "2027-01-04").strip())
            weeks = max(1, min(int(form.get("weeks", "12")), 104))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tham số tạo lịch 12 tuần không hợp lệ.",
            ) from exc
        commit = form.get("commit", "0") == "1"
        grp = "BAN_HANG" if form.get("group", "KHO_HANG").strip().upper() == "BAN_HANG" else "KHO_HANG"
        branch_code = form.get("branch_code", "CN1").strip().upper() or "CN1"
        week = form.get("week", "").strip()
        try:
            rows = generate_weeks_from_anchor(
                get_write_engine(),
                anchor_monday=anchor_monday,
                target_start=target_start,
                weeks=weeks,
                branch_codes=("CN1", "CN2", "CN3", "CN4"),
                commit=commit,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            created_cnt = sum(1 for r in rows if r["actionStatus"] in ("CREATE", "CREATED"))
            skipped_cnt = sum(1 for r in rows if r["actionStatus"] == "SKIP")
            tet_cnt = sum(1 for r in rows if r.get("isTetWindow"))
            total_ins = sum(int(r.get("insertedRows") or 0) for r in rows)
            if commit:
                msg = (
                    f"✓ Đã tạo {created_cnt} tuần lịch (bỏ qua {skipped_cnt} tuần đã có/khóa, "
                    f"tổng {total_ins} ca mới). Lưu ý: {tet_cnt} bản ghi rơi vào dịp Tết 2027 (06/02)."
                )
            else:
                msg = (
                    f"🔎 Xem trước: sẽ tạo {created_cnt} tuần lịch (CN1–CN4), bỏ qua {skipped_cnt} tuần "
                    f"(đã có/khóa/chỉnh tay). Lưu ý: {tet_cnt} mục rơi vào Tết 2027 (06/02)."
                )
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể tạo lịch 12 tuần: {orig_msg}"
        params = {"group": grp, "branch": branch_code, "msg": msg}
        if week:
            params["week"] = week
        return RedirectResponse(
            url=f"/lich?{urlencode(params)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/schedule/generate")
    async def api_generate_schedule(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            anchor = datetime.date.fromisoformat(form.get("anchor_monday", "").strip())
            cstart = datetime.date.fromisoformat(form.get("cycle_start", "").strip())
            horizon = int(form.get("horizon_days", "84"))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tham số ngày hoặc số ngày không hợp lệ.",
            ) from exc
        try:
            res = generate_rotation_draft(
                get_write_engine(),
                pattern_code=form.get("pattern_code", ""),
                anchor_monday=anchor,
                cycle_start=cstart,
                horizon_days=horizon,
                actor_email=user.email,
                actor_role=user.role_code,
            )
        except DBAPIError as exc:
            raise _map_pg_error(exc) from exc
        msg = f"Đã tạo DRAFT #{res['versionId']} ({res['assignedCount']} ca, chu kỳ {res['cycleWeeks']} tuần)."
        return RedirectResponse(
            url=f"/lich?{urlencode({'version_id': res['versionId'], 'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, msg: str = Query(default=""), mode: str = Query(default="pin")) -> HTMLResponse:
        settings = get_settings()
        return TEMPLATES.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "request": request,
                "page_title": "Đăng nhập · PMK HR Portal",
                "msg": msg,
                "mode": "google" if mode == "google" else "pin",
                "auth_mode": settings.auth_mode,
            },
        )

    @application.post("/login/pin")
    async def login_pin_submit(request: Request) -> Response:
        settings = get_settings()
        form = await _read_form_dict(request)
        emp_code = form.get("employee_code", "").strip().upper()
        pin = form.get("pin", "").strip()
        if not emp_code or not pin:
            return RedirectResponse(
                url=f"/login?{urlencode({'mode': 'pin', 'msg': 'Vui lòng nhập Mã NV và mã PIN.'})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        write_eng = get_write_engine()
        acct = lookup_portal_login_by_code(write_eng, emp_code)
        if not acct:
            return RedirectResponse(
                url=f"/login?{urlencode({'mode': 'pin', 'msg': 'Mã NV chưa được cấp tài khoản hoặc đã khóa.'})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        locked_until = acct.get("pinLockedUntilDate")
        if locked_until and locked_until > datetime.datetime.now(datetime.timezone.utc):
            return RedirectResponse(
                url=f"/login?{urlencode({'mode': 'pin', 'msg': 'Tài khoản tạm khóa 15 phút do nhập sai PIN nhiều lần.'})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        if not verify_pin(pin, acct.get("pinHash")):
            record_portal_login_result(write_eng, int(acct["portalUserId"]), False, "PIN")
            return RedirectResponse(
                url=f"/login?{urlencode({'mode': 'pin', 'msg': 'Mã PIN không đúng.'})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        record_portal_login_result(write_eng, int(acct["portalUserId"]), True, "PIN")
        puser = PortalUser(
            email=str(acct["email"]),
            role_code=acct["roleCode"],
            auth_source="PIN",
            employee_code=str(acct["employeeCode"] or "").upper(),
        )
        target = "/my" if puser.role_code == "EMPLOYEE" else "/duyet-cong/so-bo"
        resp = RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=make_session_token(puser, settings),
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="lax",
            secure=bool(request.url.scheme == "https"),
            path="/",
        )
        return resp

    @application.post("/login/google")
    async def login_google_submit(request: Request) -> Response:
        settings = get_settings()
        if settings.auth_mode != "dev":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Trên môi trường production vui lòng đăng nhập qua Google IAP.",
            )
        form = await _read_form_dict(request)
        email = form.get("email", "").strip().lower()
        if not email or "@" not in email:
            return RedirectResponse(
                url=f"/login?{urlencode({'mode': 'google', 'msg': 'Vui lòng nhập email Google hợp lệ.'})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        write_eng = get_write_engine()
        acct = lookup_portal_login_by_email(write_eng, email)
        if not acct:
            return RedirectResponse(
                url=f"/login?{urlencode({'mode': 'google', 'msg': 'Email này chưa được liên kết trong danh sách tài khoản HR.'})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        record_portal_login_result(write_eng, int(acct["portalUserId"]), True, "GOOGLE")
        puser = PortalUser(
            email=str(acct["email"]),
            role_code=acct["roleCode"],
            auth_source="GOOGLE",
            employee_code=str(acct["employeeCode"] or "").upper(),
        )
        target = "/my" if puser.role_code == "EMPLOYEE" else "/duyet-cong/so-bo"
        resp = RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=make_session_token(puser, settings),
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="lax",
            secure=bool(request.url.scheme == "https"),
            path="/",
        )
        return resp

    @application.get("/logout")
    @application.post("/logout")
    def logout_route() -> Response:
        resp = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return resp

    @application.get("/my", response_class=HTMLResponse)
    def my_attendance_page(
        request: Request,
        month: str = Query(default=""),
        emp: str = Query(default=""),
        date_from: str = Query(default=""),
        date_to: str = Query(default=""),
        msg: str = Query(default=""),
        user: PortalUser = Depends(require_roles("EMPLOYEE", "FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        target_code = enforce_self_scope(user, emp)
        is_staff = user.role_code != "EMPLOYEE"
        if not target_code and not is_staff:
            target_code = user.employee_code.strip().upper()
        emp_options = fetch_my_employee_options(engine) if is_staff else []
        approved_options = [o for o in emp_options if o["approvedShifts"] > 0]

        all_months = month.strip().upper() == "ALL"
        pm: datetime.date | None = None
        if month.strip() and not all_months:
            try:
                pm = datetime.date.fromisoformat(f"{month.strip()[:7]}-01")
            except ValueError:
                pm = None
        df: datetime.date | None = None
        dt: datetime.date | None = None
        if date_from.strip():
            try:
                df = datetime.date.fromisoformat(date_from.strip()[:10])
            except ValueError:
                df = None
        if date_to.strip():
            try:
                dt = datetime.date.fromisoformat(date_to.strip()[:10])
            except ValueError:
                dt = None
        data = (
            fetch_my_attendance_daily(
                engine,
                employee_code=target_code,
                period_month=pm,
                all_months=all_months,
                date_from=df,
                date_to=dt,
            )
            if target_code
            else None
        )
        upcoming_shifts = (
            fetch_my_upcoming_shifts(engine, employee_code=target_code, days=14)
            if target_code
            else []
        )
        settings = get_settings()
        return TEMPLATES.TemplateResponse(
            request=request,
            name="my_attendance.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "my_attendance",
                "page_title": "Giờ làm của tôi (Đã duyệt)",
                "data": data,
                "upcoming_shifts": upcoming_shifts,
                "target_code": target_code,
                "is_staff": is_staff,
                "is_employee_role": user.role_code == "EMPLOYEE",
                "writes_enabled": settings.auth_mode == "iap" or settings.allow_local_dev_writes,
                "csrf_token": make_csrf_token(user, settings),
                "emp_options": emp_options,
                "approved_options": approved_options,
                "date_from_val": df.isoformat() if df else "",
                "date_to_val": dt.isoformat() if dt else "",
                "msg": msg,
            },
        )

    @application.post("/api/my/report-issue")
    async def api_my_report_issue(
        request: Request,
        user: PortalUser = Depends(require_roles("EMPLOYEE", "FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        emp_code = enforce_self_scope(user, form.get("employee_code", ""))
        if not emp_code:
            raise HTTPException(status_code=400, detail="Thiếu mã nhân viên.")
        raw_date = form.get("attendance_date", "").strip()[:10]
        raw_time = form.get("suggested_time", "").strip()[:5] or "08:00"
        note = form.get("note", "").strip()[:400]
        if not note:
            raise HTTPException(status_code=400, detail="Vui lòng nhập lý do báo sai sót.")
        try:
            att_date = datetime.date.fromisoformat(raw_date)
            datetime.time.fromisoformat(raw_time)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Ngày hoặc giờ không hợp lệ.") from exc
        new_punch_iso = f"{att_date.isoformat()}T{raw_time}:00+07:00"
        import secrets as _secrets
        idem_key = f"my-report-{emp_code}-{att_date.isoformat()}-{_secrets.token_hex(4)}"
        write_engine = get_write_engine()
        propose_punch_adjustment(
            write_engine,
            employee_code=emp_code,
            attendance_date=att_date,
            action_code="ADD",
            target_punch_id=None,
            new_punch_date_iso=new_punch_iso,
            reason_code="EMP_SELF_REPORT",
            evidence_ref="/my",
            note=note,
            actor_email=user.email,
            actor_role=user.role_code,
            idempotency_key=idem_key,
        )
        ok_msg = f"Đã gửi báo sai sót ngày {att_date.strftime('%d/%m/%Y')} tới HR xử lý."
        return RedirectResponse(
            url=f"/my?emp={quote(emp_code)}&msg={quote(ok_msg)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/portal-users/pin")
    async def api_set_portal_user_pin(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        emp_code = form.get("employee_code", "").strip().upper()
        raw_pin = form.get("pin", "").strip()
        email = form.get("email", "").strip().lower()
        role_code = form.get("role_code", "EMPLOYEE").strip().upper()
        if role_code == "FOUNDER" and user.role_code != "FOUNDER":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Chỉ FOUNDER mới được cấp vai trò FOUNDER.",
            )
        return_to = form.get("return_to", "").strip()
        safe_ret = return_to if return_to == "/aliases" else ""
        try:
            pin_hash_val = hash_pin(raw_pin) if raw_pin else ""
            res = set_portal_user_pin(
                get_write_engine(),
                employee_code=emp_code,
                pin_hash=pin_hash_val,
                email=email,
                role_code=role_code,
                actor_email=user.email,
                actor_role=user.role_code,
            )
        except (ValueError, DBAPIError) as exc:
            err_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            if safe_ret:
                return RedirectResponse(
                    url=f"{safe_ret}?{urlencode({'msg': f'Không thể cấp tài khoản {emp_code}: {err_msg}'})}",
                    status_code=status.HTTP_303_SEE_OTHER,
                )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=err_msg,
            ) from exc
        if safe_ret:
            note_parts = [f"✓ Đã cập nhật tài khoản {res['employeeCode']} ({res['roleCode']})"]
            if res.get("email"):
                note_parts.append(f"Email: {res['email']}")
            if raw_pin:
                note_parts.append("PIN đã mã hóa scrypt.")
            return RedirectResponse(
                url=f"{safe_ret}?{urlencode({'msg': ' · '.join(note_parts)})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        return JSONResponse({"ok": True, "user": res})

    @application.post("/api/duyet-cong/lock-day")
    async def api_toggle_attendance_day_lock(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        raw_date = form.get("attendance_date", "").strip()
        action = form.get("action", "LOCK").strip().upper()
        reason = form.get("reason", "").strip()
        tab = form.get("tab", "attention").strip()
        grp = form.get("group", "ALL").strip().upper()
        try:
            adate = datetime.date.fromisoformat(raw_date)
        except ValueError:
            return RedirectResponse(
                url=f"/duyet-cong/so-bo?{urlencode({'tab': tab, 'group': grp, 'msg': 'Ngày khóa không hợp lệ.'})}",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        is_locked = action != "UNLOCK"
        try:
            res = toggle_attendance_day_lock(
                get_write_engine(),
                attendance_date=adate,
                schedule_group="ALL",
                is_locked=is_locked,
                reason=reason,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            verb = "Đã KHÓA" if res["isLocked"] else "Đã MỞ KHÓA"
            msg = f"🔒 {verb} ngày chấm công {adate.strftime('%d/%m/%Y')} (rev {res['revision']}). Sync MITA sẽ không ghi đè ngày đã khóa."
        except DBAPIError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật khóa ngày: {orig_msg}"
        return RedirectResponse(
            url=f"/duyet-cong/so-bo?{urlencode({'tab': tab, 'group': grp, 'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.get("/chot-cong", response_class=HTMLResponse)
    def chot_cong_page(
        request: Request,
        msg: str = Query(default=""),
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR")),
        engine: Engine = Depends(get_engine),
    ) -> HTMLResponse:
        settings = get_settings()
        return TEMPLATES.TemplateResponse(
            request=request,
            name="chot_cong.html",
            context={
                "request": request,
                "user": user,
                "active_nav": "chot_cong",
                "page_title": "Chốt tháng (Final) & Điều chỉnh sau chốt",
                "periods": fetch_payroll_period_summary(engine),
                "corrections": fetch_payroll_corrections(engine),
                "msg": msg,
                "writes_enabled": _ui_writes_enabled(settings),
                "csrf_token": make_csrf_token(user, settings),
            },
        )

    @application.post("/api/chot-cong/period")
    async def api_close_payroll_period(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        raw_month = form.get("period_month", "").strip()
        action = form.get("action", "VERIFY").strip().upper()
        reason = form.get("reason", "").strip()
        try:
            pm = datetime.date.fromisoformat(f"{raw_month[:7]}-01")
            res = close_payroll_period(
                get_write_engine(),
                period_month=pm,
                action=action,
                reason=reason,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = f"✓ Kỳ {pm.strftime('%m/%Y')} → {res['periodStatus']} (v{res['lockVersion']})."
        except (ValueError, DBAPIError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể cập nhật kỳ lương: {orig_msg}"
        return RedirectResponse(
            url=f"/chot-cong?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/chot-cong/correction")
    async def api_request_payroll_correction(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "HR", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            pm = datetime.date.fromisoformat(f"{form.get('period_month', '')[:7]}-01")
            adate = datetime.date.fromisoformat(form.get("attendance_date", "").strip())
            raw_spm = form.get("settlement_period_month", "").strip()
            spm = datetime.date.fromisoformat(f"{raw_spm[:7]}-01") if raw_spm else None
            res = request_payroll_correction(
                get_write_engine(),
                period_month=pm,
                employee_code=form.get("employee_code", ""),
                attendance_date=adate,
                shift_code=form.get("shift_code", ""),
                delta_working_min=int(form.get("delta_working_min", "0") or 0),
                delta_ot_min=int(form.get("delta_ot_min", "0") or 0),
                delta_man_day=float(form.get("delta_man_day", "0") or 0),
                settlement_period_month=spm,
                reason=form.get("reason", ""),
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = f"✓ Đã gửi yêu cầu điều chỉnh #{res['correctionId']} (chờ người khác duyệt)."
        except (ValueError, DBAPIError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể gửi yêu cầu điều chỉnh: {orig_msg}"
        return RedirectResponse(
            url=f"/chot-cong?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @application.post("/api/chot-cong/correction/decide")
    async def api_decide_payroll_correction(
        request: Request,
        user: PortalUser = Depends(require_roles("FOUNDER", "OPS_PAYROLL")),
        _w: None = Depends(require_writes_enabled),
    ) -> Response:
        form = await _read_form_dict(request)
        settings = get_settings()
        verify_csrf(request, user, settings, form_token=form.get("csrf_token", ""))
        try:
            cid = int(form.get("correction_id", "0"))
            action = form.get("action", "APPROVE").strip().upper()
            res = decide_payroll_correction(
                get_write_engine(),
                correction_id=cid,
                action=action,
                actor_email=user.email,
                actor_role=user.role_code,
            )
            msg = f"✓ Yêu cầu #{res['correctionId']} → {res['status']}."
        except (ValueError, DBAPIError) as exc:
            orig_msg = str(getattr(exc, "orig", exc)).splitlines()[0]
            msg = f"Không thể duyệt yêu cầu: {orig_msg}"
        return RedirectResponse(
            url=f"/chot-cong?{urlencode({'msg': msg})}",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    return application


app = create_app()
