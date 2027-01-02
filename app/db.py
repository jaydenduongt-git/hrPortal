"""Read-only PostgreSQL access layer — queries hr.\"vw*\" views ONLY."""

from __future__ import annotations

import datetime
from decimal import Decimal
import json
import math
import unicodedata
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.engine import Engine

from app.config import get_settings

DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 200
ALL_BRANCHES: tuple[str, ...] = ("CN1", "CN2", "CN3", "CN4")
ALL_YEARS: tuple[int, ...] = (2025, 2026, 2027)
ALL_MONTHS: tuple[int, ...] = tuple(range(1, 13))

# Strict ORDER BY allowlists (zero raw SQL interpolation from request params).
WORKHOURS_SORT: dict[str, str] = {
    "date": '"attendanceDate"',
    "code": '"employeeCode"',
    "name": '"displayName"',
    "branch": '"branchCode"',
    "shift": '"shiftCode"',
    "work": '"totalWorkingMin"',
    "day": '"dayMin"',
    "night": '"nightMin"',
    "ot": '"otMin"',
    "cong": '"totalManDay"',
    "status": '"punchStatusFlag"',
}
SUMMARY_SORT: dict[str, str] = {
    "code": '"employeeCode"',
    "name": '"displayName"',
    "branch": '"branchCode"',
    "days": '"workdayCount"',
    "shifts": '"shiftCount"',
    "cong": '"totalManDay"',
    "work": '"totalWorkingMin"',
    "day": '"dayMin"',
    "night": '"nightMin"',
    "ot": '"otMin"',
    "exc": '"exceptionCount"',
}
RISK_SORT: dict[str, str] = {
    "date": '"attendanceDate"',
    "code": '"employeeCode"',
    "name": '"displayName"',
    "branch": '"branchCode"',
    "shift": '"shiftCode"',
    "work": '"totalWorkingMin"',
    "flag": '"punchStatusFlag"',
}
FRAUD_SORT: dict[str, str] = {
    "score": '"riskScore"',
    "tier": '"riskTier"',
    "rclass": '"riskClass"',
    "date": '"attendanceDate"',
    "code": '"employeeCode"',
    "name": '"displayName"',
    "branch": '"branchCode"',
    "punches": '"rawPunchCount"',
    "span": '"rawSpanMin"',
    "paid": '"paidMin"',
}
DIRECTORY_SORT: dict[str, str] = {
    "code": '"employeeCode"',
    "name": '"displayName"',
    "branch": '"branchCode"',
    "dept": '"deptName"',
    "title": '"title"',
}


def _resolve_order_by(
    sort_key: str,
    sort_dir: str,
    allowlist: dict[str, str],
    default_key: str,
    default_dir: str,
    tiebreaker: str,
) -> tuple[str, str, str]:
    """Return (resolved_key, resolved_dir, safe_sql_order_clause)."""
    key = sort_key.strip().lower()
    if key not in allowlist:
        key = default_key
        direction = default_dir.upper()
    else:
        direction = "ASC" if sort_dir.strip().lower() == "asc" else "DESC"
    if direction not in ("ASC", "DESC"):
        direction = "DESC"
    col_sql = allowlist[key]
    order_clause = f"{col_sql} {direction}, {tiebreaker}"
    return key, direction.lower(), order_clause


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    settings = get_settings()
    return create_engine(
        settings.database_url,
        pool_size=2,
        max_overflow=0,
        pool_pre_ping=True,
        future=True,
    )


def _normalize_pagination(page: int, page_size: int) -> tuple[int, int]:
    safe_size = max(1, min(int(page_size), MAX_PAGE_SIZE))
    safe_page = max(1, int(page))
    return safe_page, safe_size


def _build_page_result(
    rows: list[dict[str, Any]],
    total: int,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    safe_page = min(page, total_pages)
    if total == 0:
        start_idx = 0
        end_idx = 0
    else:
        start_idx = (safe_page - 1) * page_size + 1
        end_idx = min(safe_page * page_size, total)
    return {
        "rows": rows,
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "start_idx": start_idx,
        "end_idx": end_idx,
        "has_prev": safe_page > 1,
        "has_next": safe_page < total_pages,
    }


def _parse_iso_date(raw_date: str) -> datetime.date | None:
    cleaned = raw_date.strip()
    if not cleaned:
        return None
    try:
        return datetime.date.fromisoformat(cleaned)
    except ValueError:
        return None


def _clean_str_list(values: Sequence[str] | None, *, upper: bool = False, max_len: int = 50) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        v = str(raw).strip()[:max_len]
        if upper:
            v = v.upper()
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _clean_int_list(values: Sequence[int] | None, *, min_val: int, max_val: int) -> list[int]:
    if not values:
        return []
    out: list[int] = []
    seen: set[int] = set()
    for raw in values:
        iv = int(raw)
        if min_val <= iv <= max_val and iv not in seen:
            seen.add(iv)
            out.append(iv)
    return out


def fetch_cockpit(engine: Engine) -> dict[str, Any]:
    sql = text(
        """
        SELECT
            "branchCount",
            "activeEmployeeCount",
            "syntheticEmployeeCount",
            "rawMitaPunchCount",
            "syntheticPunchCount",
            "calculatedPayrollRows",
            "flaggedRiskCount",
            "openPeriodCount",
            "latestHeartbeatDate",
            "latestHeartbeatStatus",
            "snapshotDate"
        FROM hr."vwFounderCockpit"
        LIMIT 1
        """
    )
    with engine.connect() as conn:
        row = conn.execute(sql).mappings().first()
    return dict(row) if row else {}


def fetch_periods(engine: Engine, limit: int = 12) -> list[dict[str, Any]]:
    sql = text(
        """
        SELECT
            "periodMonth",
            "periodStatus",
            "lockVersion",
            "verifiedBy",
            "verifiedDate",
            "lockedBy",
            "lockedDate",
            "updatedDate"
        FROM hr."vwPayrollPeriodStatus"
        LIMIT :limit
        """
    )
    _, safe_limit = _normalize_pagination(1, limit)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql, {"limit": safe_limit}).mappings().all()]


def fetch_heartbeats(engine: Engine, limit: int = 10) -> list[dict[str, Any]]:
    sql = text(
        """
        SELECT
            "heartbeatId",
            "agentName",
            "watermarkDate",
            "pushedCount",
            "status",
            "reportedDate"
        FROM hr."vwAgentHeartbeat"
        LIMIT :limit
        """
    )
    _, safe_limit = _normalize_pagination(1, limit)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql, {"limit": safe_limit}).mappings().all()]


def _build_date_clauses(
    *,
    col: str,
    start_date: str,
    end_date: str,
    years: Sequence[int] | None,
    months: Sequence[int] | None,
    params: dict[str, Any],
) -> list[str]:
    clauses: list[str] = []
    parsed_start = _parse_iso_date(start_date)
    parsed_end = _parse_iso_date(end_date)
    if parsed_start is not None:
        clauses.append(f'{col} >= :start_date')
        params["start_date"] = parsed_start
    if parsed_end is not None:
        clauses.append(f'{col} <= :end_date')
        params["end_date"] = parsed_end

    clean_years = _clean_int_list(years, min_val=2020, max_val=2100)
    if clean_years:
        clauses.append(f'EXTRACT(YEAR FROM {col})::INTEGER = ANY(:years)')
        params["years"] = clean_years

    clean_months = _clean_int_list(months, min_val=1, max_val=12)
    if clean_months:
        clauses.append(f'EXTRACT(MONTH FROM {col})::INTEGER = ANY(:months)')
        params["months"] = clean_months

    return clauses


def fetch_daily_attendance_page(
    engine: Engine,
    branches: Sequence[str] | None = None,
    search: str = "",
    start_date: str = "",
    end_date: str = "",
    years: Sequence[int] | None = None,
    months: Sequence[int] | None = None,
    include_demo: bool = False,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort: str = "date",
    sort_dir: str = "desc",
    exact_employee_code: str = "",
) -> dict[str, Any]:
    safe_page, safe_size = _normalize_pagination(page, page_size)
    r_sort, r_dir, order_sql = _resolve_order_by(
        sort, sort_dir, WORKHOURS_SORT, "date", "desc", '"employeeCode" ASC, "shiftCode" ASC'
    )
    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    cleaned_search = search.strip()[:50]
    cleaned_exact = exact_employee_code.strip().upper()
    if len(cleaned_exact) > 50:
        raise ValueError("exact_employee_code exceeds maximum length of 50 characters.")

    clauses = ['(:include_demo = TRUE OR "employeeCode" NOT LIKE \'DEMO%\')']
    params: dict[str, Any] = {"include_demo": bool(include_demo)}
    if clean_branches:
        clauses.append('"branchCode" = ANY(:branches)')
        params["branches"] = clean_branches
    if cleaned_exact:
        clauses.append('"employeeCode" = :exact_employee_code')
        params["exact_employee_code"] = cleaned_exact
    elif cleaned_search:
        clauses.append('("employeeCode" ILIKE :pattern OR "displayName" ILIKE :pattern)')
        params["pattern"] = f"%{cleaned_search}%"
    clauses.extend(
        _build_date_clauses(
            col='"attendanceDate"',
            start_date=start_date,
            end_date=end_date,
            years=years,
            months=months,
            params=params,
        )
    )
    where_clause = "WHERE " + " AND ".join(clauses)

    count_sql = text(f'SELECT COUNT(*)::INTEGER FROM hr."vwDailyAttendance" {where_clause}')
    with engine.connect() as conn:
        total = int(conn.execute(count_sql, params).scalar_one() or 0)
        total_pages = max(1, math.ceil(total / safe_size)) if total > 0 else 1
        clamped_page = min(safe_page, total_pages)
        offset = (clamped_page - 1) * safe_size

        data_sql = text(
            f"""
            SELECT
                "attendanceDate",
                "employeeCode",
                "displayName",
                "branchCode",
                "shiftCode",
                "totalWorkingMin",
                "dayMin",
                "nightMin",
                "otMin",
                "totalManDay",
                "punchStatusFlag",
                "calculatedDate"
            FROM hr."vwDailyAttendance"
            {where_clause}
            ORDER BY {order_sql}
            LIMIT :limit OFFSET :offset
            """
        )
        rows = [
            dict(r)
            for r in conn.execute(
                data_sql,
                {**params, "limit": safe_size, "offset": offset},
            ).mappings().all()
        ]

    res = _build_page_result(rows, total, clamped_page, safe_size)
    res["sort"] = r_sort
    res["dir"] = r_dir
    return res


def fetch_risk_tier_counts(
    engine: Engine,
    include_demo: bool = False,
) -> dict[str, int]:
    sql = text(
        """
        SELECT "reviewTier", COUNT(*)::INTEGER AS "cnt"
        FROM hr."vwPunchReviewQueue"
        WHERE (:include_demo = TRUE OR "dataKind" <> 'DEMO')
        GROUP BY "reviewTier"
        """
    )
    out = {"ATTENTION": 0, "ESCALATION": 0, "GOOD": 0}
    with engine.connect() as conn:
        for r in conn.execute(sql, {"include_demo": bool(include_demo)}).mappings().all():
            out[str(r["reviewTier"])] = int(r["cnt"])
    return out


def fetch_risk_flag_counts(
    engine: Engine,
    include_demo: bool = False,
    tier: str = "ATTENTION",
) -> list[dict[str, Any]]:
    safe_tier = tier.strip().upper()
    if safe_tier not in {"ATTENTION", "ESCALATION", "GOOD"}:
        safe_tier = "ATTENTION"
    sql = text(
        """
        SELECT
            COALESCE("punchStatusFlag", 'NULL') AS "punchStatusFlag",
            COUNT(*)::INTEGER AS "flagCount"
        FROM hr."vwPunchReviewQueue"
        WHERE (:include_demo = TRUE OR "dataKind" <> 'DEMO')
          AND "reviewTier" = :tier
        GROUP BY COALESCE("punchStatusFlag", 'NULL')
        ORDER BY "flagCount" DESC, "punchStatusFlag" ASC
        """
    )
    with engine.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(sql, {"include_demo": bool(include_demo), "tier": safe_tier}).mappings().all()
        ]


def fetch_risk_queue_page(
    engine: Engine,
    branches: Sequence[str] | None = None,
    flags: Sequence[str] | None = None,
    search: str = "",
    start_date: str = "",
    end_date: str = "",
    years: Sequence[int] | None = None,
    months: Sequence[int] | None = None,
    include_demo: bool = False,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort: str = "date",
    sort_dir: str = "desc",
    tier: str = "ATTENTION",
) -> dict[str, Any]:
    safe_page, safe_size = _normalize_pagination(page, page_size)
    safe_tier = tier.strip().upper()
    if safe_tier not in {"ATTENTION", "ESCALATION", "GOOD"}:
        safe_tier = "ATTENTION"
    r_sort, r_dir, order_sql = _resolve_order_by(
        sort, sort_dir, RISK_SORT, "date", "desc", '"riskRowId" DESC'
    )
    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    clean_flags = _clean_str_list(flags, upper=False, max_len=50)
    cleaned_search = search.strip()[:50]

    clauses = ['(:include_demo = TRUE OR "dataKind" <> \'DEMO\')', '"reviewTier" = :tier']
    params: dict[str, Any] = {"include_demo": bool(include_demo), "tier": safe_tier}
    if clean_branches:
        clauses.append('"branchCode" = ANY(:branches)')
        params["branches"] = clean_branches
    if clean_flags:
        clauses.append('COALESCE("punchStatusFlag", \'NULL\') = ANY(:flags)')
        params["flags"] = clean_flags
    if cleaned_search:
        clauses.append('("employeeCode" ILIKE :pattern OR "displayName" ILIKE :pattern)')
        params["pattern"] = f"%{cleaned_search}%"
    clauses.extend(
        _build_date_clauses(
            col='"attendanceDate"',
            start_date=start_date,
            end_date=end_date,
            years=years,
            months=months,
            params=params,
        )
    )
    where_clause = "WHERE " + " AND ".join(clauses)

    count_sql = text(f'SELECT COUNT(*)::INTEGER FROM hr."vwPunchReviewQueue" {where_clause}')
    with engine.connect() as conn:
        total = int(conn.execute(count_sql, params).scalar_one() or 0)
        total_pages = max(1, math.ceil(total / safe_size)) if total > 0 else 1
        clamped_page = min(safe_page, total_pages)
        offset = (clamped_page - 1) * safe_size

        data_sql = text(
            f"""
            SELECT
                "riskRowId",
                "attendanceDate",
                "employeeCode",
                "displayName",
                "branchCode",
                "shiftCode",
                "totalWorkingMin",
                "punchStatusFlag",
                "dataKind",
                "reviewTier",
                "reviewReason",
                "hasPendingAdjustment",
                "isPeriodOpen",
                "calculatedDate"
            FROM hr."vwPunchReviewQueue"
            {where_clause}
            ORDER BY {order_sql}
            LIMIT :limit OFFSET :offset
            """
        )
        rows = [
            dict(r)
            for r in conn.execute(
                data_sql,
                {**params, "limit": safe_size, "offset": offset},
            ).mappings().all()
        ]

    res = _build_page_result(rows, total, clamped_page, safe_size)
    res["sort"] = r_sort
    res["dir"] = r_dir
    res["tier"] = safe_tier
    return res


def _parse_multi_filter(
    raw: str | list[str] | tuple[str, ...] | None,
    allowlist: frozenset[str] | None = None,
) -> list[str]:
    """Normalize single, CSV, or repeated query filter values with optional allowlist."""
    if raw is None:
        return []
    items = raw.split(",") if isinstance(raw, str) else [p for x in raw for p in str(x).split(",")]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        v = item.strip().upper()
        if not v or v in seen:
            continue
        if allowlist is not None and v not in allowlist:
            continue
        seen.add(v)
        out.append(v)
    return out


_VALID_APPROVER_GROUPS = frozenset({"BAN_HANG", "KHO_HANG"})


def _team_scope_clause(alias: str, schedule_group: str | None) -> tuple[str | None, str | None]:
    """Fail-closed SQL predicate restricting employee-days strictly to one approved scheduleGroup."""
    if schedule_group is None:
        return None, None
    grp = schedule_group.strip().upper()
    if grp not in _VALID_APPROVER_GROUPS:
        raise ValueError(f"Unsupported schedule_group scope: {schedule_group!r}")
    clause = (
        f'EXISTS (SELECT 1 FROM hr."vwPrelimReview" pr '
        f'WHERE pr."employeeCode" = {alias}."employeeCode" '
        f'AND pr."attendanceDate" = {alias}."attendanceDate" '
        f'AND pr."scheduleGroup" = :schedule_group) '
        f'AND NOT EXISTS (SELECT 1 FROM hr."vwPrelimReview" pr_other '
        f'WHERE pr_other."employeeCode" = {alias}."employeeCode" '
        f'AND pr_other."attendanceDate" = {alias}."attendanceDate" '
        f'AND (pr_other."scheduleGroup" IS DISTINCT FROM :schedule_group '
        f'OR hr."fnShiftKey"(pr_other."shiftCode"::text) = \'UNSCHEDULED\')) '
        f'AND NOT EXISTS (SELECT 1 FROM hr."vwScheduleMatrix" sm_other '
        f'WHERE UPPER(sm_other."employeeCode") = UPPER({alias}."employeeCode") '
        f'AND sm_other."attendanceDate" = {alias}."attendanceDate" '
        f'AND sm_other."scheduleGroup" IS DISTINCT FROM :schedule_group)'
    )
    return clause, grp


def fetch_adjustments(
    engine: Engine,
    status_filter: str | list[str] = "",
    founder_only: bool = False,
    employee_code: str = "",
    limit: int = 200,
    schedule_group: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    statuses = _parse_multi_filter(
        status_filter, frozenset({"PROPOSED", "APPROVED", "REJECTED", "REVOKED"})
    )
    if statuses:
        clauses.append('a."statusCode" = ANY(:status_filter)')
        params["status_filter"] = statuses
    if founder_only:
        clauses.append('a."requiresFounderApproval" = TRUE')
    if employee_code.strip():
        clauses.append('a."employeeCode" = :employee_code')
        params["employee_code"] = employee_code.strip().upper()
    scope_sql, scope_val = _team_scope_clause("a", schedule_group)
    if scope_sql and scope_val:
        clauses.append(scope_sql)
        params["schedule_group"] = scope_val
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    _, safe_limit = _normalize_pagination(1, limit)
    params["limit"] = safe_limit
    sql = text(
        f"""
        SELECT
            a."requestId",
            a."adjustmentKey",
            a."revision",
            a."attendanceDate",
            a."periodMonth",
            a."employeeCode",
            a."displayName",
            a."branchCode",
            a."requestType",
            a."targetPunchId",
            (a."rawPunchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "rawLocalDate",
            (a."newPunchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "newLocalDate",
            a."reasonCode",
            a."evidenceRef",
            a."note",
            a."statusCode",
            a."brdPass",
            a."brdViolationCodes",
            a."requiresFounderApproval",
            a."proposedBy",
            a."proposedRole",
            (a."requestedDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "requestedDate",
            a."decidedBy",
            a."decidedRole",
            (a."decidedDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "decidedDate",
            a."decisionNote"
        FROM hr."vwAdjustmentInbox" a
        {where_sql}
        ORDER BY
            CASE WHEN a."statusCode" = 'PROPOSED' THEN 0 ELSE 1 END ASC,
            a."requiresFounderApproval" DESC,
            a."requestedDate" DESC
        LIMIT :limit
        """
    )
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).mappings().all()]


def fetch_directory_page(
    engine: Engine,
    branches: Sequence[str] | None = None,
    search: str = "",
    include_demo: bool = False,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort: str = "code",
    sort_dir: str = "asc",
) -> dict[str, Any]:
    safe_page, safe_size = _normalize_pagination(page, page_size)
    r_sort, r_dir, order_sql = _resolve_order_by(
        sort, sort_dir, DIRECTORY_SORT, "code", "asc", '"employeeCode" ASC'
    )
    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    cleaned_search = search.strip()[:50]

    clauses = ['(:include_demo = TRUE OR "employeeCode" NOT LIKE \'DEMO%\')']
    params: dict[str, Any] = {"include_demo": bool(include_demo)}
    if clean_branches:
        clauses.append('"branchCode" = ANY(:branches)')
        params["branches"] = clean_branches
    if cleaned_search:
        clauses.append('("employeeCode" ILIKE :pattern OR "displayName" ILIKE :pattern)')
        params["pattern"] = f"%{cleaned_search}%"
    where_clause = "WHERE " + " AND ".join(clauses)

    count_sql = text(f'SELECT COUNT(*)::INTEGER FROM hr."vwEmployeeDirectory" {where_clause}')
    with engine.connect() as conn:
        total = int(conn.execute(count_sql, params).scalar_one() or 0)
        total_pages = max(1, math.ceil(total / safe_size)) if total > 0 else 1
        clamped_page = min(safe_page, total_pages)
        offset = (clamped_page - 1) * safe_size

        data_sql = text(
            f"""
            SELECT
                "employeeCode",
                "displayName",
                "nickName",
                "branchCode",
                "branchName",
                "deptName",
                "title",
                "hireDate",
                "isActive"
            FROM hr."vwEmployeeDirectory"
            {where_clause}
            ORDER BY {order_sql}
            LIMIT :limit OFFSET :offset
            """
        )
        rows = [
            dict(r)
            for r in conn.execute(
                data_sql,
                {**params, "limit": safe_size, "offset": offset},
            ).mappings().all()
        ]

    res = _build_page_result(rows, total, clamped_page, safe_size)
    res["sort"] = r_sort
    res["dir"] = r_dir
    return res


def fetch_branch_summary(engine: Engine) -> list[dict[str, Any]]:
    sql = text(
        """
        SELECT
            "branchCode",
            "branchName",
            "employeeCount",
            "shiftCount",
            "totalManDay",
            "workedHours",
            "dayHours",
            "nightHours",
            "otHours",
            "exceptionCount",
            "latestCalculatedDate"
        FROM hr."vwBranchSummary"
        ORDER BY "branchCode" ASC
        LIMIT 20
        """
    )
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql).mappings().all()]


def fetch_employee_summary_page(
    engine: Engine,
    branches: Sequence[str] | None = None,
    search: str = "",
    include_demo: bool = False,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort: str = "cong",
    sort_dir: str = "desc",
) -> dict[str, Any]:
    safe_page, safe_size = _normalize_pagination(page, page_size)
    r_sort, r_dir, order_sql = _resolve_order_by(
        sort, sort_dir, SUMMARY_SORT, "cong", "desc", '"employeeCode" ASC'
    )
    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    cleaned_search = search.strip()[:50]

    clauses = ['(:include_demo = TRUE OR "dataKind" <> \'DEMO\')']
    params: dict[str, Any] = {"include_demo": bool(include_demo)}
    if clean_branches:
        clauses.append('"branchCode" = ANY(:branches)')
        params["branches"] = clean_branches
    if cleaned_search:
        clauses.append('("employeeCode" ILIKE :pattern OR "displayName" ILIKE :pattern)')
        params["pattern"] = f"%{cleaned_search}%"
    where_clause = "WHERE " + " AND ".join(clauses)

    count_sql = text(f'SELECT COUNT(*)::INTEGER FROM hr."vwEmployeeSummary" {where_clause}')
    with engine.connect() as conn:
        total = int(conn.execute(count_sql, params).scalar_one() or 0)
        total_pages = max(1, math.ceil(total / safe_size)) if total > 0 else 1
        clamped_page = min(safe_page, total_pages)
        offset = (clamped_page - 1) * safe_size

        data_sql = text(
            f"""
            SELECT
                "employeeCode",
                "displayName",
                "branchCode",
                "deptName",
                "shiftCount",
                "workdayCount",
                "totalWorkingMin",
                "dayMin",
                "nightMin",
                "otMin",
                "totalManDay",
                "exceptionCount",
                "dataKind",
                "latestCalculatedDate"
            FROM hr."vwEmployeeSummary"
            {where_clause}
            ORDER BY {order_sql}
            LIMIT :limit OFFSET :offset
            """
        )
        rows = [
            dict(r)
            for r in conn.execute(
                data_sql,
                {**params, "limit": safe_size, "offset": offset},
            ).mappings().all()
        ]

    res = _build_page_result(rows, total, clamped_page, safe_size)
    res["sort"] = r_sort
    res["dir"] = r_dir
    return res


def fetch_fraud_tier_counts(engine: Engine) -> list[dict[str, Any]]:
    sql = text(
        """
        SELECT
            "riskTier",
            "riskClass",
            COUNT(*)::INTEGER AS "rowCount"
        FROM hr."vwFraudSignals"
        GROUP BY "riskTier", "riskClass"
        ORDER BY
            CASE "riskTier" WHEN 'HIGH' THEN 1 WHEN 'MED' THEN 2 WHEN 'LOW' THEN 3 ELSE 4 END,
            "rowCount" DESC
        """
    )
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql).mappings().all()]


def fetch_fraud_signals_page(
    engine: Engine,
    branches: Sequence[str] | None = None,
    tiers: Sequence[str] | None = None,
    rclasses: Sequence[str] | None = None,
    signals: Sequence[str] | None = None,
    search: str = "",
    start_date: str = "",
    end_date: str = "",
    years: Sequence[int] | None = None,
    months: Sequence[int] | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort: str = "score",
    sort_dir: str = "desc",
) -> dict[str, Any]:
    safe_page, safe_size = _normalize_pagination(page, page_size)
    r_sort, r_dir, order_sql = _resolve_order_by(
        sort, sort_dir, FRAUD_SORT, "score", "desc", '"attendanceDate" DESC, "signalRowId" DESC'
    )
    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    clean_tiers = _clean_str_list(tiers, upper=True, max_len=10)
    clean_classes = _clean_str_list(rclasses, upper=True, max_len=20)
    clean_signals = _clean_str_list(signals, upper=True, max_len=40)
    cleaned_search = search.strip()[:50]

    clauses: list[str] = ["1 = 1"]
    params: dict[str, Any] = {}
    if clean_branches:
        clauses.append('"branchCode" = ANY(:branches)')
        params["branches"] = clean_branches
    if clean_tiers:
        clauses.append('"riskTier" = ANY(:tiers)')
        params["tiers"] = clean_tiers
    if clean_classes:
        clauses.append('"riskClass" = ANY(:rclasses)')
        params["rclasses"] = clean_classes
    if clean_signals:
        sig_or = []
        for idx, sig in enumerate(clean_signals):
            pname = f"sig_{idx}"
            sig_or.append(f'"signalCodes" ILIKE :{pname}')
            params[pname] = f"%{sig}%"
        clauses.append("(" + " OR ".join(sig_or) + ")")
    if cleaned_search:
        clauses.append('("employeeCode" ILIKE :pattern OR "displayName" ILIKE :pattern)')
        params["pattern"] = f"%{cleaned_search}%"
    clauses.extend(
        _build_date_clauses(
            col='"attendanceDate"',
            start_date=start_date,
            end_date=end_date,
            years=years,
            months=months,
            params=params,
        )
    )
    where_clause = "WHERE " + " AND ".join(clauses)

    count_sql = text(f'SELECT COUNT(*)::INTEGER FROM hr."vwFraudSignals" {where_clause}')
    with engine.connect() as conn:
        total = int(conn.execute(count_sql, params).scalar_one() or 0)
        total_pages = max(1, math.ceil(total / safe_size)) if total > 0 else 1
        clamped_page = min(safe_page, total_pages)
        offset = (clamped_page - 1) * safe_size

        data_sql = text(
            f"""
            SELECT
                "signalRowId",
                "employeeCode",
                "displayName",
                "branchCode",
                "deptName",
                "attendanceDate",
                "shiftCode",
                "punchStatusFlag",
                "rawPunchCount",
                "rawSpanMin",
                "distinctDeviceCount",
                "paidMin",
                "paidOtMin",
                "estimatedBenefitMin",
                "riskScore",
                "riskTier",
                "riskClass",
                "signalCodes",
                "firstRawDate",
                "lastRawDate",
                "partialCoverage"
            FROM hr."vwFraudSignals"
            {where_clause}
            ORDER BY {order_sql}
            LIMIT :limit OFFSET :offset
            """
        )
        rows = [
            dict(r)
            for r in conn.execute(
                data_sql,
                {**params, "limit": safe_size, "offset": offset},
            ).mappings().all()
        ]

    res = _build_page_result(rows, total, clamped_page, safe_size)
    res["sort"] = r_sort
    res["dir"] = r_dir
    return res


def fetch_fraud_30d(engine: Engine, limit: int = 30) -> list[dict[str, Any]]:
    sql = text(
        """
        SELECT
            "employeeCode",
            "displayName",
            "branchCode",
            "asOfDate",
            "eligibleWorkdays30d",
            "flaggedDays30d",
            "flaggedDayPct30d",
            "highRows30d",
            "fraudReviewRows30d",
            "errorRows30d",
            "totalEstimatedBenefitMin30d",
            "maxRiskScore30d",
            "escalationTier30d"
        FROM hr."vwFraud30d"
        ORDER BY
            CASE "escalationTier30d" WHEN 'P1_ESCALATE' THEN 1 WHEN 'P2_PATTERN' THEN 2 ELSE 3 END,
            "maxRiskScore30d" DESC,
            "flaggedDays30d" DESC
        LIMIT :limit
        """
    )
    _, safe_limit = _normalize_pagination(1, limit)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql, {"limit": safe_limit}).mappings().all()]


def fold_vi(text_val: str) -> str:
    """Accent-insensitive Vietnamese fold (handles đ/Đ and NFC/NFD)."""
    normalized = unicodedata.normalize("NFD", text_val or "")
    stripped = "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d").replace("Đ", "D").lower().strip()


def fetch_employee_autocomplete(
    engine: Engine,
    query: str = "",
    include_demo: bool = False,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Fast accent-insensitive employee suggestions from hr.\"vwEmployeeDirectory\"."""
    _, safe_limit = _normalize_pagination(1, min(limit, 20))
    needle = fold_vi(query[:50])
    sql = text(
        """
        SELECT
            "employeeCode",
            "displayName",
            COALESCE("branchCode", '—') AS "branchCode",
            "isActive"
        FROM hr."vwEmployeeDirectory"
        WHERE (:include_demo = TRUE OR "employeeCode" NOT LIKE 'DEMO%')
        ORDER BY "isActive" DESC, "employeeCode" ASC
        LIMIT 200
        """
    )
    with engine.connect() as conn:
        all_rows = [dict(r) for r in conn.execute(sql, {"include_demo": bool(include_demo)}).mappings().all()]

    if not needle:
        return all_rows[:safe_limit]

    matches: list[dict[str, Any]] = []
    for row in all_rows:
        hay_code = fold_vi(str(row["employeeCode"]))
        hay_name = fold_vi(str(row["displayName"]))
        hay_branch = fold_vi(str(row["branchCode"]))
        if needle in hay_code or needle in hay_name or needle in hay_branch:
            matches.append(row)
            if len(matches) >= safe_limit:
                break
    return matches


def fetch_tong_cong_matrix(
    engine: Engine,
    year: int = 2026,
    month: int = 12,
    branches: Sequence[str] | None = None,
    search: str = "",
    include_demo: bool = False,
) -> dict[str, Any]:
    """Build employee x day (1..days_in_month) matrix in HOURS (full float, displayed to 1 decimal)."""
    import calendar

    safe_year = max(2020, min(int(year), 2100))
    safe_month = max(1, min(int(month), 12))
    days_in_month = calendar.monthrange(safe_year, safe_month)[1]
    start_dt = datetime.date(safe_year, safe_month, 1)
    end_dt = datetime.date(safe_year, safe_month, days_in_month)

    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    cleaned_search = search.strip()[:50]

    clauses = [
        '(:include_demo = TRUE OR "employeeCode" NOT LIKE \'DEMO%\')',
        '"attendanceDate" >= :start_date',
        '"attendanceDate" <= :end_date',
    ]
    params: dict[str, Any] = {
        "include_demo": bool(include_demo),
        "start_date": start_dt,
        "end_date": end_dt,
    }
    if clean_branches:
        clauses.append('"branchCode" = ANY(:branches)')
        params["branches"] = clean_branches
    if cleaned_search:
        clauses.append('("employeeCode" ILIKE :pattern OR "displayName" ILIKE :pattern)')
        params["pattern"] = f"%{cleaned_search}%"

    sql = text(
        f"""
        SELECT
            "attendanceDate",
            "employeeCode",
            "displayName",
            COALESCE("branchCode", '—') AS "branchCode",
            "totalWorkingMin",
            "dayMin",
            "nightMin",
            "otMin",
            "totalManDay"
        FROM hr."vwDailyAttendance"
        WHERE {" AND ".join(clauses)}
        ORDER BY COALESCE("branchCode", 'ZZZ') ASC, "employeeCode" ASC, "attendanceDate" ASC
        LIMIT 5001
        """
    )
    with engine.connect() as conn:
        raw_rows = [dict(r) for r in conn.execute(sql, params).mappings().all()]
    truncated = len(raw_rows) > 5000
    if truncated:
        raw_rows = raw_rows[:5000]

    emp_map: dict[str, dict[str, Any]] = {}
    for r in raw_rows:
        code = str(r["employeeCode"])
        att_date = r["attendanceDate"]
        day_num = att_date.day if hasattr(att_date, "day") else int(str(att_date)[8:10])
        if code not in emp_map:
            emp_map[code] = {
                "employeeCode": code,
                "displayName": str(r["displayName"]),
                "branchCode": str(r["branchCode"]),
                "dailyHours": {},
                "totalMin": 0,
                "dayMin": 0,
                "nightMin": 0,
                "otMin": 0,
                "totalManDay": Decimal("0.00"),
            }
        entry = emp_map[code]
        w_min = int(r["totalWorkingMin"] or 0)
        entry["dailyHours"][day_num] = entry["dailyHours"].get(day_num, 0.0) + (w_min / 60.0)
        entry["totalMin"] += w_min
        entry["dayMin"] += int(r["dayMin"] or 0)
        entry["nightMin"] += int(r["nightMin"] or 0)
        entry["otMin"] += int(r["otMin"] or 0)
        entry["totalManDay"] += Decimal(str(r["totalManDay"] or "0"))

    # Group by branch (sorted) with branch subtotals + grand total
    groups_map: dict[str, list[dict[str, Any]]] = {}
    for entry in emp_map.values():
        entry["totalHours"] = entry["totalMin"] / 60.0
        entry["dayHours"] = entry["dayMin"] / 60.0
        entry["nightHours"] = entry["nightMin"] / 60.0
        entry["otHours"] = entry["otMin"] / 60.0
        groups_map.setdefault(entry["branchCode"], []).append(entry)

    branch_groups: list[dict[str, Any]] = []
    grand_total: dict[str, Any] = {
        "employees": 0,
        "totalHours": 0.0,
        "dayHours": 0.0,
        "nightHours": 0.0,
        "otHours": 0.0,
        "totalManDay": Decimal("0.00"),
    }
    for bcode in sorted(groups_map.keys()):
        emps = sorted(groups_map[bcode], key=lambda x: x["employeeCode"])
        sub: dict[str, Any] = {
            "totalHours": sum(e["totalHours"] for e in emps),
            "dayHours": sum(e["dayHours"] for e in emps),
            "nightHours": sum(e["nightHours"] for e in emps),
            "otHours": sum(e["otHours"] for e in emps),
            "totalManDay": sum((e["totalManDay"] for e in emps), Decimal("0.00")),
        }
        grand_total["employees"] += len(emps)
        for k in ("totalHours", "dayHours", "nightHours", "otHours", "totalManDay"):
            grand_total[k] += sub[k]
        branch_groups.append({"branchCode": bcode, "employees": emps, "subtotal": sub})

    return {
        "year": safe_year,
        "month": safe_month,
        "truncated": truncated,
        "days": list(range(1, days_in_month + 1)),
        "groups": branch_groups,
        "grandTotal": grand_total,
        "rowCount": len(raw_rows),
    }


def fetch_employee_detail_rollup(
    engine: Engine,
    branches: Sequence[str] | None = None,
    search: str = "",
    start_date: str = "",
    end_date: str = "",
    years: Sequence[int] | None = None,
    months: Sequence[int] | None = None,
    include_demo: bool = False,
) -> dict[str, Any]:
    """Collapsible per-employee rollup with nested daily shift rows (hours in float, 1-dec UI)."""
    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    cleaned_search = search.strip()[:50]

    clauses = ['(:include_demo = TRUE OR "employeeCode" NOT LIKE \'DEMO%\')']
    params: dict[str, Any] = {"include_demo": bool(include_demo)}
    if clean_branches:
        clauses.append('"branchCode" = ANY(:branches)')
        params["branches"] = clean_branches
    if cleaned_search:
        clauses.append('("employeeCode" ILIKE :pattern OR "displayName" ILIKE :pattern)')
        params["pattern"] = f"%{cleaned_search}%"
    clauses.extend(
        _build_date_clauses(
            col='"attendanceDate"',
            start_date=start_date,
            end_date=end_date,
            years=years,
            months=months,
            params=params,
        )
    )

    sql = text(
        f"""
        SELECT
            "attendanceDate",
            "employeeCode",
            "displayName",
            COALESCE("branchCode", '—') AS "branchCode",
            "shiftCode",
            "totalWorkingMin",
            "dayMin",
            "nightMin",
            "otMin",
            "totalManDay",
            "punchStatusFlag"
        FROM hr."vwDailyAttendance"
        WHERE {" AND ".join(clauses)}
        ORDER BY "employeeCode" ASC, "attendanceDate" DESC, "shiftCode" ASC
        LIMIT 5000
        """
    )
    with engine.connect() as conn:
        raw_rows = [dict(r) for r in conn.execute(sql, params).mappings().all()]

    emp_map: dict[str, dict[str, Any]] = {}
    for r in raw_rows:
        code = str(r["employeeCode"])
        if code not in emp_map:
            emp_map[code] = {
                "employeeCode": code,
                "displayName": str(r["displayName"]),
                "branchCode": str(r["branchCode"]),
                "shifts": [],
                "dates": set(),
                "totalMin": 0,
                "dayMin": 0,
                "nightMin": 0,
                "otMin": 0,
                "totalManDay": 0.0,
            }
        e = emp_map[code]
        w_min = int(r["totalWorkingMin"] or 0)
        d_min = int(r["dayMin"] or 0)
        n_min = int(r["nightMin"] or 0)
        o_min = int(r["otMin"] or 0)
        e["dates"].add(str(r["attendanceDate"]))
        e["totalMin"] += w_min
        e["dayMin"] += d_min
        e["nightMin"] += n_min
        e["otMin"] += o_min
        e["totalManDay"] += float(r["totalManDay"] or 0.0)
        e["shifts"].append(
            {
                "attendanceDate": r["attendanceDate"],
                "shiftCode": r["shiftCode"],
                "totalHours": w_min / 60.0,
                "dayHours": d_min / 60.0,
                "nightHours": n_min / 60.0,
                "otHours": o_min / 60.0,
                "totalManDay": float(r["totalManDay"] or 0.0),
                "punchStatusFlag": r["punchStatusFlag"],
            }
        )

    employees: list[dict[str, Any]] = []
    grand = {"employees": 0, "shifts": 0, "totalHours": 0.0, "dayHours": 0.0, "nightHours": 0.0, "otHours": 0.0, "totalManDay": 0.0}
    for code in sorted(emp_map.keys()):
        e = emp_map[code]
        e["workdayCount"] = len(e["dates"])
        e["shiftCount"] = len(e["shifts"])
        e["totalHours"] = e["totalMin"] / 60.0
        e["dayHours"] = e["dayMin"] / 60.0
        e["nightHours"] = e["nightMin"] / 60.0
        e["otHours"] = e["otMin"] / 60.0
        del e["dates"]
        employees.append(e)
        grand["employees"] += 1
        grand["shifts"] += e["shiftCount"]
        for k in ("totalHours", "dayHours", "nightHours", "otHours", "totalManDay"):
            grand[k] += e[k]

    return {"employees": employees, "grandTotal": grand}


MAX_OPEN_NODES = 20
MAX_TREE_CHILDREN = 50


def parse_open_paths(raw_open: str) -> list[str]:
    """Parse and cap comma-separated tree paths (max 20 nodes, max depth 3)."""
    if not raw_open:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for token in raw_open.split(","):
        cleaned = token.strip()
        if not cleaned or len(cleaned) > 80:
            continue
        parts = [p.strip() for p in cleaned.split("/") if p.strip()]
        if not (1 <= len(parts) <= 3):
            continue
        canonical = "/".join(parts)
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
        if len(out) >= MAX_OPEN_NODES:
            break
    return out


def fetch_explorer_tree(
    engine: Engine,
    *,
    open_paths: Sequence[str],
    branches: Sequence[str] | None = None,
    search: str = "",
    start_date: str = "",
    end_date: str = "",
    years: Sequence[int] | None = None,
    months: Sequence[int] | None = None,
    include_demo: bool = False,
    include_fraud: bool = False,
) -> dict[str, Any]:
    """Bounded <= 4 (+1 optional fraud) batched queries against hr.\"vw*\" — zero N+1."""
    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    cleaned_search = search.strip()[:50]

    base_clauses = ['(:include_demo = TRUE OR "employeeCode" NOT LIKE \'DEMO%\')']
    base_params: dict[str, Any] = {"include_demo": bool(include_demo)}
    if clean_branches:
        base_clauses.append('"branchCode" = ANY(:branches)')
        base_params["branches"] = clean_branches
    if cleaned_search:
        base_clauses.append('("employeeCode" ILIKE :pattern OR "displayName" ILIKE :pattern)')
        base_params["pattern"] = f"%{cleaned_search}%"
    base_clauses.extend(
        _build_date_clauses(
            col='"attendanceDate"',
            start_date=start_date,
            end_date=end_date,
            years=years,
            months=months,
            params=base_params,
        )
    )
    where_base = "WHERE " + " AND ".join(base_clauses)

    open_set = set(open_paths[:MAX_OPEN_NODES])
    open_branch_codes: list[str] = []
    open_emp_keys: list[tuple[str, str]] = []
    open_date_keys: list[tuple[str, str, str]] = []
    for path in open_set:
        parts = path.split("/")
        if len(parts) == 1:
            open_branch_codes.append(parts[0])
        elif len(parts) == 2:
            if parts[0] not in open_branch_codes:
                open_branch_codes.append(parts[0])
            open_emp_keys.append((parts[0], parts[1]))
        elif len(parts) == 3:
            if parts[0] not in open_branch_codes:
                open_branch_codes.append(parts[0])
            if (parts[0], parts[1]) not in open_emp_keys:
                open_emp_keys.append((parts[0], parts[1]))
            open_date_keys.append((parts[0], parts[1], parts[2]))

    with engine.connect() as conn:
        # Query 1: Level 0 — Branches
        q_branch = text(
            f"""
            SELECT
                COALESCE("branchCode", 'UNASSIGNED') AS "branchCode",
                COUNT(DISTINCT "employeeCode")::INTEGER AS "employeeCount",
                COUNT(*)::INTEGER AS "shiftCount",
                COALESCE(SUM("totalWorkingMin"), 0)::INTEGER AS "totalMin",
                COALESCE(SUM("dayMin"), 0)::INTEGER AS "dayMin",
                COALESCE(SUM("nightMin"), 0)::INTEGER AS "nightMin",
                COALESCE(SUM("otMin"), 0)::INTEGER AS "otMin",
                COALESCE(SUM("totalManDay"), 0.00) AS "totalManDay",
                SUM(CASE WHEN "punchStatusFlag" IN (
                    'Excess Punches','No Punch','Missed Clock In','Missed Clock Out',
                    'Missed Final Clock Out','Overlapping Shifts','> 2 Shifts'
                ) THEN 1 ELSE 0 END)::INTEGER AS "exceptionCount"
            FROM hr."vwDailyAttendance"
            {where_base}
            GROUP BY COALESCE("branchCode", 'UNASSIGNED')
            ORDER BY "branchCode" ASC
            LIMIT 20
            """
        )
        branch_rows = [dict(r) for r in conn.execute(q_branch, base_params).mappings().all()]

        # Query 2: Level 1 — Employees inside open branches (batched ANY)
        emp_by_branch: dict[str, list[dict[str, Any]]] = {}
        emp_more_by_branch: dict[str, bool] = {}
        if open_branch_codes:
            p2 = {**base_params, "open_branches": open_branch_codes}
            q_emp = text(
                f"""
                SELECT
                    COALESCE("branchCode", 'UNASSIGNED') AS "branchCode",
                    "employeeCode",
                    "displayName",
                    COUNT(DISTINCT "attendanceDate")::INTEGER AS "workdayCount",
                    COUNT(*)::INTEGER AS "shiftCount",
                    COALESCE(SUM("totalWorkingMin"), 0)::INTEGER AS "totalMin",
                    COALESCE(SUM("otMin"), 0)::INTEGER AS "otMin",
                    COALESCE(SUM("totalManDay"), 0.00) AS "totalManDay",
                    SUM(CASE WHEN "punchStatusFlag" IN (
                        'Excess Punches','No Punch','Missed Clock In','Missed Clock Out',
                        'Missed Final Clock Out','Overlapping Shifts','> 2 Shifts'
                    ) THEN 1 ELSE 0 END)::INTEGER AS "exceptionCount"
                FROM hr."vwDailyAttendance"
                {where_base}
                  AND COALESCE("branchCode", 'UNASSIGNED') = ANY(:open_branches)
                GROUP BY COALESCE("branchCode", 'UNASSIGNED'), "employeeCode", "displayName"
                ORDER BY "branchCode" ASC, "totalMin" DESC, "employeeCode" ASC
                """
            )
            for r in conn.execute(q_emp, p2).mappings().all():
                bc = str(r["branchCode"])
                bucket = emp_by_branch.setdefault(bc, [])
                if len(bucket) < MAX_TREE_CHILDREN:
                    bucket.append(dict(r))
                else:
                    emp_more_by_branch[bc] = True

        # Query 3: Level 2 — Dates inside open employees (batched ANY)
        dates_by_emp: dict[tuple[str, str], list[dict[str, Any]]] = {}
        dates_more_by_emp: dict[tuple[str, str], bool] = {}
        open_emp_codes = list({ec for _, ec in open_emp_keys})
        if open_emp_codes:
            p3 = {**base_params, "open_emps": open_emp_codes}
            q_date = text(
                f"""
                SELECT
                    COALESCE("branchCode", 'UNASSIGNED') AS "branchCode",
                    "employeeCode",
                    "attendanceDate",
                    COUNT(*)::INTEGER AS "shiftCount",
                    COALESCE(SUM("totalWorkingMin"), 0)::INTEGER AS "totalMin",
                    COALESCE(SUM("otMin"), 0)::INTEGER AS "otMin",
                    COALESCE(SUM("totalManDay"), 0.00) AS "totalManDay",
                    STRING_AGG(DISTINCT COALESCE("punchStatusFlag", '—'), ', ') AS "statusSummary"
                FROM hr."vwDailyAttendance"
                {where_base}
                  AND "employeeCode" = ANY(:open_emps)
                GROUP BY COALESCE("branchCode", 'UNASSIGNED'), "employeeCode", "attendanceDate"
                ORDER BY "attendanceDate" DESC
                """
            )
            open_emp_set = set(open_emp_keys)
            for r in conn.execute(q_date, p3).mappings().all():
                ek = (str(r["branchCode"]), str(r["employeeCode"]))
                if ek not in open_emp_set:
                    continue
                bucket = dates_by_emp.setdefault(ek, [])
                if len(bucket) < MAX_TREE_CHILDREN:
                    bucket.append(dict(r))
                else:
                    dates_more_by_emp[ek] = True

        # Query 4: Level 3 — Shifts inside open dates (batched ANY)
        shifts_by_key: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        open_date_emps = list({ec for _, ec, _ in open_date_keys})
        open_date_vals = []
        for _, _, ds in open_date_keys:
            pd = _parse_iso_date(ds)
            if pd is not None and pd not in open_date_vals:
                open_date_vals.append(pd)
        if open_date_emps and open_date_vals:
            p4 = {**base_params, "detail_emps": open_date_emps, "detail_dates": open_date_vals}
            q_shift = text(
                f"""
                SELECT
                    COALESCE("branchCode", 'UNASSIGNED') AS "branchCode",
                    "employeeCode",
                    "attendanceDate",
                    "shiftCode",
                    "totalWorkingMin",
                    "dayMin",
                    "nightMin",
                    "otMin",
                    "totalManDay",
                    "punchStatusFlag"
                FROM hr."vwDailyAttendance"
                {where_base}
                  AND "employeeCode" = ANY(:detail_emps)
                  AND "attendanceDate" = ANY(:detail_dates)
                ORDER BY "shiftCode" ASC
                LIMIT 200
                """
            )
            open_date_set = set(open_date_keys)
            for r in conn.execute(q_shift, p4).mappings().all():
                dk = (str(r["branchCode"]), str(r["employeeCode"]), str(r["attendanceDate"]))
                if dk in open_date_set:
                    shifts_by_key.setdefault(dk, []).append(dict(r))

        # Optional Query 5: Fraud signals ONLY for FOUNDER/HR inside open dates
        fraud_by_key: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        if include_fraud and open_date_emps and open_date_vals:
            q_fraud = text(
                """
                SELECT
                    "branchCode",
                    "employeeCode",
                    "attendanceDate",
                    "shiftCode",
                    "riskScore",
                    "riskTier",
                    "riskClass",
                    "signalCodes"
                FROM hr."vwFraudSignals"
                WHERE "employeeCode" = ANY(:detail_emps)
                  AND "attendanceDate" = ANY(:detail_dates)
                ORDER BY "riskScore" DESC
                LIMIT 100
                """
            )
            open_date_set = set(open_date_keys)
            for r in conn.execute(q_fraud, {"detail_emps": open_date_emps, "detail_dates": open_date_vals}).mappings().all():
                dk = (str(r["branchCode"]), str(r["employeeCode"]), str(r["attendanceDate"]))
                if dk in open_date_set:
                    fraud_by_key.setdefault(dk, []).append(dict(r))

    # Assemble clean nested tree structure with precomputed open/close paths
    branches_out: list[dict[str, Any]] = []
    grand = {"employees": 0, "shifts": 0, "totalMin": 0, "otMin": 0, "totalManDay": 0.0, "exceptions": 0}
    for br in branch_rows:
        bc = str(br["branchCode"])
        b_path = bc
        b_open = b_path in open_set
        emps_out: list[dict[str, Any]] = []
        if b_open:
            for er in emp_by_branch.get(bc, []):
                ec = str(er["employeeCode"])
                e_path = f"{bc}/{ec}"
                e_open = e_path in open_set
                dates_out: list[dict[str, Any]] = []
                if e_open:
                    for dr in dates_by_emp.get((bc, ec), []):
                        ds = str(dr["attendanceDate"])
                        d_path = f"{bc}/{ec}/{ds}"
                        d_open = d_path in open_set
                        dates_out.append(
                            {
                                "path": d_path,
                                "domId": "n-" + d_path.replace("/", "-"),
                                "attendanceDate": ds,
                                "shiftCount": int(dr["shiftCount"]),
                                "totalHours": int(dr["totalMin"]) / 60.0,
                                "otHours": int(dr["otMin"]) / 60.0,
                                "totalManDay": float(dr["totalManDay"]),
                                "statusSummary": dr["statusSummary"],
                                "isOpen": d_open,
                                "shifts": shifts_by_key.get((bc, ec, ds), []) if d_open else [],
                                "fraud": fraud_by_key.get((bc, ec, ds), []) if (d_open and include_fraud) else [],
                            }
                        )
                emps_out.append(
                    {
                        "path": e_path,
                        "domId": "n-" + e_path.replace("/", "-"),
                        "employeeCode": ec,
                        "displayName": str(er["displayName"]),
                        "workdayCount": int(er["workdayCount"]),
                        "shiftCount": int(er["shiftCount"]),
                        "totalHours": int(er["totalMin"]) / 60.0,
                        "otHours": int(er["otMin"]) / 60.0,
                        "totalManDay": float(er["totalManDay"]),
                        "exceptionCount": int(er["exceptionCount"]),
                        "isOpen": e_open,
                        "dates": dates_out,
                        "hasMoreDates": bool(dates_more_by_emp.get((bc, ec), False)),
                    }
                )
        branches_out.append(
            {
                "path": b_path,
                "domId": "n-" + b_path.replace("/", "-"),
                "branchCode": bc,
                "employeeCount": int(br["employeeCount"]),
                "shiftCount": int(br["shiftCount"]),
                "totalHours": int(br["totalMin"]) / 60.0,
                "otHours": int(br["otMin"]) / 60.0,
                "totalManDay": float(br["totalManDay"]),
                "exceptionCount": int(br["exceptionCount"]),
                "isOpen": b_open,
                "employees": emps_out,
                "hasMoreEmployees": bool(emp_more_by_branch.get(bc, False)),
            }
        )
        grand["employees"] += int(br["employeeCount"])
        grand["shifts"] += int(br["shiftCount"])
        grand["totalMin"] += int(br["totalMin"])
        grand["otMin"] += int(br["otMin"])
        grand["totalManDay"] += float(br["totalManDay"])
        grand["exceptions"] += int(br["exceptionCount"])

    grand["totalHours"] = grand["totalMin"] / 60.0
    grand["otHours"] = grand["otMin"] / 60.0
    return {"branches": branches_out, "grandTotal": grand, "openPaths": sorted(open_set)}


@lru_cache(maxsize=1)
def get_write_engine() -> Engine:
    """Separate least-privilege pool for hr_portal_rw (EXECUTE-only on SECURITY DEFINER RPCs)."""
    settings = get_settings()
    return create_engine(
        settings.database_write_url,
        pool_size=2,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )


def fetch_adjustment_history(
    engine: Engine,
    adjustment_key: str = "",
    employee_code: str = "",
    limit: int = 200,
    schedule_group: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if adjustment_key.strip():
        clauses.append('h."adjustmentKey" = CAST(:adjustment_key AS UUID)')
        params["adjustment_key"] = adjustment_key.strip()
    if employee_code.strip():
        clauses.append('h."employeeCode" = :employee_code')
        params["employee_code"] = employee_code.strip().upper()
    scope_sql, scope_val = _team_scope_clause("h", schedule_group)
    if scope_sql and scope_val:
        clauses.append(scope_sql)
        params["schedule_group"] = scope_val
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    _, safe_limit = _normalize_pagination(1, limit)
    params["limit"] = safe_limit
    sql = text(
        f"""
        SELECT
            h."adjustmentId",
            h."adjustmentKey",
            h."revision",
            h."attendanceDate",
            h."employeeCode",
            h."displayName",
            h."actionCode",
            h."targetPunchId",
            (h."newPunchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "newLocalDate",
            h."reasonCode",
            h."evidenceRef",
            h."statusCode",
            h."brdPass",
            h."brdViolationCodes",
            h."requiresFounderApproval",
            h."proposedBy",
            h."proposedRole",
            (h."proposedDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "proposedDate",
            h."decidedBy",
            h."decidedRole",
            (h."decidedDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "decidedDate",
            h."decisionNote",
            h."isCurrent"
        FROM hr."vwAdjustmentHistory" h
        {where_sql}
        ORDER BY h."validFromDate" DESC, h."adjustmentId" DESC
        LIMIT :limit
        """
    )
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).mappings().all()]


def fetch_punch_day_detail(
    engine: Engine,
    employee_code: str,
    attendance_date: datetime.date,
) -> dict[str, Any]:
    emp_code = employee_code.strip().upper()
    period_month = attendance_date.replace(day=1)

    emp_sql = text(
        """
        SELECT "employeeCode", "displayName", "branchCode", "deptName", "title"
        FROM hr."vwEmployeeDirectory"
        WHERE "employeeCode" = :emp_code
        LIMIT 1
        """
    )
    shifts_sql = text(
        """
        SELECT
            "shiftCode",
            "shiftStartLocal",
            "shiftEndLocal",
            "crossesMidnight",
            "windowSource",
            "totalWorkingMin",
            "dayMin",
            "nightMin",
            "otMin",
            "totalManDay",
            "punchStatusFlag"
        FROM hr."vwDailyAttendance"
        WHERE "employeeCode" = :emp_code
          AND "attendanceDate" = :att_date
        ORDER BY "shiftStartLocal" ASC NULLS LAST, "shiftCode" ASC
        """
    )
    punches_sql = text(
        """
        SELECT
            "punchId",
            "attendanceDate",
            ("rawPunchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "rawLocalDate",
            ("effectivePunchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "effectiveLocalDate",
            ("proposedPunchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh') AS "proposedLocalDate",
            "isSuppressed",
            "punchOrigin",
            "deviceName",
            "adjustmentId",
            "adjustmentKey",
            "revision",
            "pendingOrAppliedAction",
            "adjustmentStatus",
            "reasonCode",
            "evidenceRef",
            "brdPass",
            "brdViolationCodes",
            "requiresFounderApproval",
            "proposedBy",
            "decidedBy"
        FROM hr."vwEffectivePunch"
        WHERE "employeeCode" = :emp_code
          AND "attendanceDate" = :att_date
        ORDER BY COALESCE("rawPunchDate", "effectivePunchDate") ASC, COALESCE("punchId", 0) ASC
        """
    )
    period_sql = text(
        """
        SELECT "periodMonth", "periodStatus", "lockVersion"
        FROM hr."vwPayrollPeriodStatus"
        WHERE "periodMonth" = :period_month
        LIMIT 1
        """
    )
    fraud_sql = text(
        """
        SELECT "riskTier", "riskClass", "riskScore", "signalCodes"
        FROM hr."vwFraudSignals"
        WHERE "employeeCode" = :emp_code
          AND "attendanceDate" = :att_date
        ORDER BY "riskScore" DESC
        """
    )
    with engine.connect() as conn:
        emp = conn.execute(emp_sql, {"emp_code": emp_code}).mappings().first()
        shifts = [dict(r) for r in conn.execute(shifts_sql, {"emp_code": emp_code, "att_date": attendance_date}).mappings().all()]
        punches = [dict(r) for r in conn.execute(punches_sql, {"emp_code": emp_code, "att_date": attendance_date}).mappings().all()]
        period = conn.execute(period_sql, {"period_month": period_month}).mappings().first()
        fraud = [dict(r) for r in conn.execute(fraud_sql, {"emp_code": emp_code, "att_date": attendance_date}).mappings().all()]

    ssot = fetch_brd_ssot_config(engine)
    dedup_gap_sec = int(ssot["dedup_gap_sec"])
    prev_raw_dt: datetime.datetime | None = None
    for p in punches:
        raw_dt = p.get("rawLocalDate")
        if raw_dt is not None and prev_raw_dt is not None:
            gap_sec = (raw_dt - prev_raw_dt).total_seconds()
            gap_min = round(gap_sec / 60.0)
            p["gapMinFromPrev"] = gap_min
            p["isDoubleTap"] = 0 <= gap_sec <= dedup_gap_sec
        else:
            p["gapMinFromPrev"] = None
            p["isDoubleTap"] = False
        if raw_dt is not None:
            prev_raw_dt = raw_dt

    return {
        "employee": dict(emp) if emp else None,
        "attendanceDate": attendance_date,
        "shifts": shifts,
        "punches": punches,
        "period": dict(period) if period else {"periodMonth": period_month, "periodStatus": "UNKNOWN", "lockVersion": 0},
        "fraud": fraud,
    }


def propose_punch_adjustment(
    write_engine: Engine,
    *,
    employee_code: str,
    attendance_date: datetime.date,
    action_code: str,
    target_punch_id: int | None,
    new_punch_date_iso: str | None,
    reason_code: str,
    evidence_ref: str,
    note: str,
    actor_email: str,
    actor_role: str,
    idempotency_key: str,
    batch_id: str | None = None,
) -> dict[str, Any]:
    sql = text(
        """
        SELECT * FROM hr."fnProposePunchAdjustment"(
            CAST(:employee_code AS VARCHAR),
            CAST(:attendance_date AS DATE),
            CAST(:action_code AS VARCHAR),
            CAST(:target_punch_id AS BIGINT),
            CAST(:new_punch_date AS TIMESTAMPTZ),
            CAST(:reason_code AS VARCHAR),
            CAST(:evidence_ref AS TEXT),
            CAST(:note AS TEXT),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR),
            CAST(:idempotency_key AS VARCHAR),
            CAST(:batch_id AS UUID)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "employee_code": employee_code.strip().upper(),
                "attendance_date": attendance_date,
                "action_code": action_code.strip().upper(),
                "target_punch_id": target_punch_id,
                "new_punch_date": new_punch_date_iso,
                "reason_code": reason_code.strip(),
                "evidence_ref": evidence_ref.strip(),
                "note": note.strip(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
                "idempotency_key": idempotency_key.strip() or None,
                "batch_id": batch_id,
            },
        ).mappings().one()
        return dict(row)


def decide_punch_adjustment(
    write_engine: Engine,
    *,
    adjustment_key: str,
    expected_revision: int,
    decision: str,
    decision_note: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    sql = text(
        """
        SELECT * FROM hr."fnDecidePunchAdjustment"(
            CAST(:adjustment_key AS UUID),
            CAST(:expected_revision AS INTEGER),
            CAST(:decision AS VARCHAR),
            CAST(:decision_note AS TEXT),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "adjustment_key": adjustment_key.strip(),
                "expected_revision": expected_revision,
                "decision": decision.strip().upper(),
                "decision_note": decision_note.strip(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def revoke_punch_adjustment(
    write_engine: Engine,
    *,
    adjustment_key: str,
    expected_revision: int,
    decision_note: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    sql = text(
        """
        SELECT * FROM hr."fnRevokePunchAdjustment"(
            CAST(:adjustment_key AS UUID),
            CAST(:expected_revision AS INTEGER),
            CAST(:decision_note AS TEXT),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "adjustment_key": adjustment_key.strip(),
                "expected_revision": expected_revision,
                "decision_note": decision_note.strip(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def fetch_dq_scorecard(engine: Engine) -> dict[str, Any]:
    """Read-only PostgreSQL DQ scorecard computed strictly from hr.\"vw*\" views."""
    parity_sql = text(
        """
        WITH b AS (
            SELECT COALESCE(SUM("workedHours") * 60, 0)::BIGINT AS total_min,
                   COALESCE(SUM("shiftCount"), 0)::BIGINT AS row_cnt
            FROM hr."vwBranchSummary"
        ),
        e AS (
            SELECT COALESCE(SUM("totalWorkingMin"), 0)::BIGINT AS total_min,
                   COALESCE(SUM("shiftCount"), 0)::BIGINT AS row_cnt
            FROM hr."vwEmployeeSummary"
            WHERE "employeeCode" NOT LIKE 'DEMO%'
        ),
        d AS (
            SELECT COALESCE(SUM("totalWorkingMin"), 0)::BIGINT AS total_min,
                   COALESCE(SUM("totalManDay"), 0)::NUMERIC(14, 2) AS total_md,
                   COUNT(*)::BIGINT AS row_cnt
            FROM hr."vwDailyAttendance"
            WHERE "employeeCode" NOT LIKE 'DEMO%'
        ),
        f AS (
            SELECT COUNT(*)::BIGINT AS row_cnt,
                   COALESCE(BOOL_OR("partialCoverage"), FALSE) AS has_partial
            FROM hr."vwFraudSignals"
        ),
        p AS (
            SELECT COUNT(*) FILTER (WHERE "periodStatus" = 'LOCKED')::BIGINT AS locked_cnt
            FROM hr."vwPayrollPeriodStatus"
        ),
        c AS (
            SELECT COALESCE("rawMitaPunchCount", 0)::BIGINT AS raw_mita_cnt
            FROM hr."vwFounderCockpit"
            LIMIT 1
        )
        SELECT
            b.total_min AS "branchTotalMin",
            b.row_cnt AS "branchRows",
            e.total_min AS "empTotalMin",
            e.row_cnt AS "empRows",
            d.total_min AS "dailyTotalMin",
            d.total_md AS "dailyManDay",
            d.row_cnt AS "dailyRows",
            f.row_cnt AS "fraudRowCount",
            (NOT f.has_partial) AS "fraudFullCoverage",
            p.locked_cnt AS "lockedPeriodCount",
            COALESCE(c.raw_mita_cnt, 0) AS "rawMitaCount"
        FROM b, e, d, f, p
        LEFT JOIN c ON TRUE
        """
    )
    with engine.connect() as conn:
        row = dict(conn.execute(parity_sql).mappings().one())

    branch_min = int(row["branchTotalMin"] or 0)
    emp_min = int(row["empTotalMin"] or 0)
    daily_min = int(row["dailyTotalMin"] or 0)
    daily_rows = int(row["dailyRows"] or 0)
    minutes_parity = (branch_min == emp_min == daily_min)
    rows_parity = (int(row["branchRows"] or 0) == int(row["empRows"] or 0) == daily_rows)
    fraud_full = bool(row["fraudFullCoverage"])
    fraud_rows = int(row["fraudRowCount"] or 0)

    checks = [
        {
            "label": "Khớp tổng phút (vwBranchSummary == vwEmployeeSummary == vwDailyAttendance)",
            "passed": minutes_parity,
            "actual": f"{branch_min} / {emp_min} / {daily_min}",
            "expected": "Bằng nhau tuyệt đối (0m lệch)",
        },
        {
            "label": "Khớp số dòng ca làm (non-DEMO)",
            "passed": rows_parity,
            "actual": f"{row['branchRows']} / {row['empRows']} / {daily_rows}",
            "expected": "Bằng nhau tuyệt đối (0 fan-out)",
        },
        {
            "label": "Độ phủ tín hiệu gian lận (11/11 signal, partialCoverage = FALSE)",
            "passed": fraud_full,
            "actual": f"{'11/11' if fraud_full else 'PARTIAL'} ({fraud_rows} dòng)",
            "expected": "partialCoverage = FALSE",
        },
        {
            "label": "Kỳ công đã khóa (LOCKED)",
            "passed": int(row["lockedPeriodCount"] or 0) >= 1,
            "actual": str(row["lockedPeriodCount"]),
            "expected": ">= 1 kỳ LOCKED",
        },
        {
            "label": "Dữ liệu chấm công thô MITA đã nạp",
            "passed": int(row["rawMitaCount"] or 0) > 0,
            "actual": str(row["rawMitaCount"]),
            "expected": "> 0 bản ghi",
        },
    ]
    return {
        **row,
        "dailyHours": f"{daily_min / 60.0:,.1f}",
        "minutesParityPass": minutes_parity,
        "rowsParityPass": rows_parity,
        "overallPass": all(c["passed"] for c in checks),
        "checks": checks,
        "syncRuns": [],
    }


def fetch_target_week_approval_gate(
    engine: Engine,
    today: datetime.date | None = None,
) -> dict[str, Any]:
    """Check whether ALL 8 (branch x scheduleGroup) pairs of yesterday's week are APPROVED."""
    required_branches = ("CN1", "CN2", "CN3", "CN4")
    required_groups = ("KHO_HANG", "BAN_HANG")
    ref = today or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).date()
    yesterday = ref - datetime.timedelta(days=1)
    monday = yesterday - datetime.timedelta(days=yesterday.weekday())
    week_num = monday.isocalendar()[1]
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT ON ("branchCode", "scheduleGroup")
                    "branchCode", "scheduleGroup", "approvalStatus"
                FROM hr."vwScheduleGroupApprovals"
                WHERE "periodStart" = :ps
                ORDER BY "branchCode" ASC, "scheduleGroup" ASC, "versionId" DESC
                """
            ),
            {"ps": monday},
        ).mappings().all()
    status_map = {
        (str(r["branchCode"]).strip().upper(), str(r["scheduleGroup"]).strip().upper()): str(
            r["approvalStatus"] or ""
        )
        .strip()
        .upper()
        for r in rows
    }
    kho_approved = [bc for bc in required_branches if status_map.get((bc, "KHO_HANG")) == "APPROVED"]
    kho_pending = [bc for bc in required_branches if bc not in kho_approved]
    ban_approved = [bc for bc in required_branches if status_map.get((bc, "BAN_HANG")) == "APPROVED"]
    ban_pending = [bc for bc in required_branches if bc not in ban_approved]
    approved_count = len(kho_approved) + len(ban_approved)
    required_count = len(required_branches) * len(required_groups)
    first_pending_group = "KHO_HANG" if kho_pending else ("BAN_HANG" if ban_pending else "KHO_HANG")
    first_pending_branch = kho_pending[0] if kho_pending else (ban_pending[0] if ban_pending else "CN1")
    return {
        "targetWeekStart": monday,
        "targetWeekNum": week_num,
        "khoApprovedCount": len(kho_approved),
        "khoPendingBranches": kho_pending,
        "banApprovedCount": len(ban_approved),
        "banPendingBranches": ban_pending,
        "approvedBranches": kho_approved,
        "pendingBranches": [f"Kho:{b}" for b in kho_pending] + [f"Bán:{b}" for b in ban_pending],
        "approvedCount": approved_count,
        "requiredCount": required_count,
        "branchRequiredCount": len(required_branches),
        "firstPendingGroup": first_pending_group,
        "firstPendingBranch": first_pending_branch,
        "allApproved": approved_count == required_count,
    }


def fetch_mita_sync_status(engine: Engine) -> dict[str, Any]:
    """Read-only topbar freshness & unsynced day count from hr.\"vw*\" views."""
    sql = text(
        """
        SELECT
            s.*,
            COALESCE(g."unsyncedDayCount", 0) AS "unsyncedDayCount",
            COALESCE(g."noMitaDataDayCount", 0) AS "noMitaDataDayCount",
            COALESCE(g."sourceDeletedDayCount", 0) AS "sourceDeletedDayCount"
        FROM hr."vwMitaSyncStatus" s
        LEFT JOIN hr."vwMitaDayGapSummary" g ON TRUE
        LIMIT 1
        """
    )
    with engine.connect() as conn:
        row = conn.execute(sql).mappings().first()
        last_pg_date = conn.execute(
            text(
                """
                SELECT (timezone('Asia/Ho_Chi_Minh', "finishedDate")::date - 1)
                FROM hr."vwMitaSyncRuns"
                WHERE "statusCode" = 'OK'
                  AND "finishedDate" IS NOT NULL
                ORDER BY "finishedDate" DESC
                LIMIT 1
                """
            )
        ).scalar()
    week_gate = fetch_target_week_approval_gate(engine)
    if not row:
        return {
            "freshnessTier": "RED",
            "ageMinutes": None,
            "isSyncActive": False,
            "lastAgentStatus": None,
            "fingerprintCount": 0,
            "unsyncedDayCount": 0,
            "noMitaDataDayCount": 0,
            "sourceDeletedDayCount": 0,
            "lastPgDate": last_pg_date,
            "weekGate": week_gate,
        }
    out = dict(row)
    out["lastPgDate"] = last_pg_date
    out["weekGate"] = week_gate
    return out


def fetch_mita_sync_panel(engine: Engine) -> dict[str, Any]:
    """Read-only full sync dashboard data strictly from hr.\"vw*\" views."""
    status_sql = text('SELECT * FROM hr."vwMitaSyncStatus" LIMIT 1')
    runs_sql = text('SELECT * FROM hr."vwMitaSyncRuns"')
    reqs_sql = text('SELECT * FROM hr."vwMitaSyncRequests"')
    fps_sql = text('SELECT * FROM hr."vwMitaSourceFingerprints"')
    gap_summary_sql = text('SELECT * FROM hr."vwMitaDayGapSummary" LIMIT 1')
    day_gaps_sql = text(
        """
        SELECT * FROM hr."vwMitaDayGap"
        WHERE "statusCode" <> 'MATCHED'
        ORDER BY "needsSync" DESC, "attendanceDate" DESC, "sourceTable" ASC
        LIMIT 60
        """
    )
    with engine.connect() as conn:
        status_row = conn.execute(status_sql).mappings().first()
        runs = [dict(r) for r in conn.execute(runs_sql).mappings().all()]
        requests = [dict(r) for r in conn.execute(reqs_sql).mappings().all()]
        fingerprints = [dict(r) for r in conn.execute(fps_sql).mappings().all()]
        gap_summary_row = conn.execute(gap_summary_sql).mappings().first()
        day_gaps = [dict(r) for r in conn.execute(day_gaps_sql).mappings().all()]
    status_dict = (
        dict(status_row)
        if status_row
        else {
            "freshnessTier": "RED",
            "ageMinutes": None,
            "isSyncActive": False,
            "lastAgentStatus": None,
            "fingerprintCount": 0,
        }
    )
    gap_summary = (
        dict(gap_summary_row)
        if gap_summary_row
        else {
            "unsyncedDayCount": 0,
            "missingDayCount": 0,
            "partialDayCount": 0,
            "changedDayCount": 0,
            "sourceDeletedDayCount": 0,
            "unknownDayCount": 0,
            "noMitaDataDayCount": 0,
            "protectedGapDayCount": 0,
            "earliestGapDate": None,
            "latestGapDate": None,
            "lastReconciledDate": None,
            "totalRowsChecked": 0,
        }
    )
    return {
        "status": status_dict,
        "gapSummary": gap_summary,
        "dayGaps": day_gaps,
        "runs": runs,
        "requests": requests,
        "fingerprints": fingerprints,
    }


def request_mita_sync(
    write_engine: Engine,
    *,
    actor_email: str,
    actor_role: str,
    reason: str = "MANUAL_UI",
    scope_start: datetime.date | None = None,
    scope_end: datetime.date | None = None,
) -> dict[str, Any]:
    """Queue a background LAN sync via SECURITY DEFINER RPC hr.\"fnRequestMitaSync\"."""
    sql = text(
        """
        SELECT * FROM hr."fnRequestMitaSync"(
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR),
            CAST(:reason AS TEXT),
            CAST(:scope_start AS DATE),
            CAST(:scope_end AS DATE)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
                "reason": reason.strip() or "MANUAL_UI",
                "scope_start": scope_start,
                "scope_end": scope_end,
            },
        ).mappings().one()
        return dict(row)


def fetch_alias_dashboard(engine: Engine) -> dict[str, Any]:
    """Read-only alias lookup & review queue strictly from hr.\"vw*\" views."""
    queue_sql = text('SELECT * FROM hr."vwAliasReviewQueue" LIMIT 100')
    aliases_sql = text('SELECT * FROM hr."vwEmployeeAliases" LIMIT 2000')
    with engine.connect() as conn:
        queue = [dict(r) for r in conn.execute(queue_sql).mappings().all()]
        aliases = [dict(r) for r in conn.execute(aliases_sql).mappings().all()]
    open_count = sum(1 for q in queue if q.get("statusCode") == "OPEN")
    grouped_map: dict[str, list[dict[str, Any]]] = {}
    for row in aliases:
        code = str(row.get("employeeCode") or "")
        grouped_map.setdefault(code, []).append(row)

    def _alias_rank(r: dict[str, Any]) -> tuple[int, int, int, str]:
        is_act = 0 if r.get("isActiveToday") else 1
        is_pref = 0 if (r.get("isActiveToday") and r.get("isPreferredDisplay")) else 1
        src = str(r.get("aliasSource") or "")
        src_rank = 0 if src == "MANUAL" else (1 if src == "SHEET_SEED" else 2)
        return (is_act, is_pref, src_rank, str(r.get("aliasRaw") or ""))

    employees: list[dict[str, Any]] = []
    for code in sorted(grouped_map.keys()):
        rows = sorted(grouped_map[code], key=_alias_rank)
        primary = rows[0]
        secondary = rows[1:]
        sources = {str(r.get("aliasSource") or "") for r in rows}
        employees.append(
            {
                "employeeCode": code,
                "displayName": primary.get("displayName") or "",
                "deptName": primary.get("deptName") or "",
                "branchCode": primary.get("branchCode") or primary.get("employeeBranchCode") or "",
                "employeeBranchCode": primary.get("employeeBranchCode") or "",
                "primary": primary,
                "secondary": secondary,
                "aliasCount": len(rows),
                "hasPreferred": any(bool(r.get("isPreferredDisplay")) and bool(r.get("isActiveToday")) for r in rows),
                "hasActive": any(bool(r.get("isActiveToday")) for r in rows),
                "hasRetired": any(not bool(r.get("isActiveToday")) for r in rows),
                "hasMita": "MITA_NICK" in sources,
                "sources": sorted(sources),
            }
        )
    return {"queue": queue, "aliases": aliases, "employees": employees, "openCount": open_count}


def learn_employee_alias(
    write_engine: Engine,
    *,
    employee_code: str,
    alias_raw: str,
    branch_id: int | None,
    effective_from: datetime.date,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Save an explicit employee alias & resolve matching queue rows via hr.\"fnLearnEmployeeAlias\"."""
    sql = text(
        """
        SELECT * FROM hr."fnLearnEmployeeAlias"(
            CAST(:employee_code AS VARCHAR),
            CAST(:alias_raw AS VARCHAR),
            CAST(:branch_id AS INTEGER),
            CAST(:effective_from AS DATE),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "employee_code": employee_code.strip().upper(),
                "alias_raw": alias_raw.strip(),
                "branch_id": branch_id,
                "effective_from": effective_from,
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def set_preferred_display_alias(
    write_engine: Engine,
    *,
    alias_id: int,
    effective_from: datetime.date,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Mark a global alias as ★ preferred display nickname for /lich via hr.\"fnSetPreferredDisplayAlias\"."""
    sql = text(
        """
        SELECT * FROM hr."fnSetPreferredDisplayAlias"(
            CAST(:alias_id AS BIGINT),
            CAST(:effective_from AS DATE),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "alias_id": int(alias_id),
                "effective_from": effective_from,
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def update_employee_alias(
    write_engine: Engine,
    *,
    alias_id: int,
    new_alias_raw: str,
    branch_code: str,
    effective_from: datetime.date | None,
    effective_to: datetime.date | None,
    is_preferred: bool,
    actor_email: str,
    actor_role: str,
    dept_name: str | None = None,
) -> dict[str, Any]:
    """SCD2-safe alias edit via hr.\"fnUpdateEmployeeAlias\"."""
    sql = text(
        """
        SELECT * FROM hr."fnUpdateEmployeeAlias"(
            CAST(:alias_id AS BIGINT),
            CAST(:new_alias_raw AS VARCHAR),
            CAST(:branch_code AS VARCHAR),
            CAST(:effective_from AS DATE),
            CAST(:effective_to AS DATE),
            CAST(:is_preferred AS BOOLEAN),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR),
            CAST(:dept_name AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "alias_id": int(alias_id),
                "new_alias_raw": new_alias_raw.strip(),
                "branch_code": branch_code.strip().upper(),
                "effective_from": effective_from,
                "effective_to": effective_to,
                "is_preferred": bool(is_preferred),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
                "dept_name": dept_name.strip() if dept_name is not None else None,
            },
        ).mappings().one()
        return dict(row)


def retire_employee_alias(
    write_engine: Engine,
    *,
    alias_id: int,
    end_date: datetime.date | None,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Close effectivePeriod on an alias (no hard DELETE) via hr.\"fnRetireEmployeeAlias\"."""
    sql = text(
        """
        SELECT * FROM hr."fnRetireEmployeeAlias"(
            CAST(:alias_id AS BIGINT),
            CAST(:end_date AS DATE),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "alias_id": int(alias_id),
                "end_date": end_date,
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def resolve_alias_queue(
    write_engine: Engine,
    *,
    queue_id: int,
    employee_code: str,
    effective_from: datetime.date | None,
    is_preferred: bool,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Resolve an OPEN queue row by assigning an employeeCode via hr.\"fnResolveAliasQueue\"."""
    sql = text(
        """
        SELECT * FROM hr."fnResolveAliasQueue"(
            CAST(:queue_id AS BIGINT),
            CAST(:employee_code AS VARCHAR),
            CAST(:effective_from AS DATE),
            CAST(:is_preferred AS BOOLEAN),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "queue_id": int(queue_id),
                "employee_code": employee_code.strip().upper(),
                "effective_from": effective_from,
                "is_preferred": bool(is_preferred),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def _resolve_default_week(
    weeks: Sequence[datetime.date],
    week_start: datetime.date | None = None,
    *,
    today: datetime.date | None = None,
) -> datetime.date:
    """Resolve active calendar week: explicit valid week -> current VN ISO week -> latest <= current."""
    ref = today or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).date()
    current_monday = ref - datetime.timedelta(days=ref.weekday())
    if week_start is not None:
        return week_start - datetime.timedelta(days=week_start.weekday())
    if current_monday in weeks:
        return current_monday
    past_or_current = [w for w in weeks if w <= current_monday]
    if past_or_current:
        return max(past_or_current)
    return min(weeks) if weeks else current_monday


def _fetch_overlap_warnings(
    engine: Engine,
    assignment_ids: Sequence[int],
) -> dict[int, dict[str, Any]]:
    """Read-only soft overlap flags across CN1-CN4 from hr.\"vwScheduleOverlapWarnings\"."""
    clean_ids = sorted({int(x) for x in assignment_ids if int(x) > 0})
    if not clean_ids:
        return {}
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT "assignmentId", "overlapCount", "overlapSummary"
                FROM hr."vwScheduleOverlapWarnings"
                WHERE "assignmentId" = ANY(:aids)
                """
            ),
            {"aids": clean_ids},
        ).mappings().all()
    return {
        int(r["assignmentId"]): {
            "overlapCount": int(r["overlapCount"] or 0),
            "overlapSummary": str(r["overlapSummary"] or ""),
        }
        for r in rows
    }


def fetch_schedule_matrix_unified(
    engine: Engine,
    *,
    week_start: datetime.date | None = None,
    schedule_group: str = "BAN_HANG",
    added_shifts: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Unified multi-branch weekly matrix (all CN1..CN4 in one grid) for Bán Hàng.

    - Each CN section keeps its OWN versionId, versionStatus, dayLocks, and shift list.
    - Cells are keyed by (branchCode, shiftCode, attendanceDate) — zero cross-CN collision.
    - Rows within each CN sort strictly ascending by 'Ca / Khung giờ': (startLocal, endLocal, natural(shiftCode)).
    """
    active_group = "BAN_HANG" if str(schedule_group or "").strip().upper() == "BAN_HANG" else "KHO_HANG"
    active_group_label = "Bán Hàng" if active_group == "BAN_HANG" else "Kho Hàng"
    branch_order = ["CN1", "CN2", "CN3", "CN4"]

    with engine.connect() as conn:
        db_branches = [
            str(r[0])
            for r in conn.execute(
                text('SELECT DISTINCT "branchCode" FROM hr."vwScheduleVersions" ORDER BY 1')
            ).fetchall()
        ]
        branches = [b for b in branch_order if b in db_branches] + [
            b for b in db_branches if b not in branch_order
        ]
        if not branches:
            branches = list(branch_order)

        weeks = [
            r[0]
            for r in conn.execute(
                text('SELECT DISTINCT "periodStart" FROM hr."vwScheduleVersions" ORDER BY 1 DESC')
            ).fetchall()
        ]
        active_week = _resolve_default_week(weeks, week_start)
        days = [active_week + datetime.timedelta(days=i) for i in range(7)]

        ver_rows = conn.execute(
            text(
                """
                SELECT DISTINCT ON ("branchCode")
                    "branchCode", "versionId", "versionStatus", "approvalStatus",
                    "submittedBy", "approvedBy", "rejectionReason"
                FROM hr."vwScheduleGroupApprovals"
                WHERE "periodStart" = :ws
                  AND "scheduleGroup" = :sg
                ORDER BY "branchCode" ASC, "versionId" DESC
                """
            ),
            {"ws": active_week, "sg": active_group},
        ).mappings().all()
        ver_by_branch: dict[str, dict[str, Any]] = {
            str(r["branchCode"]): {
                "versionId": int(r["versionId"]),
                "versionStatus": str(r["versionStatus"]),
                "approvalStatus": str(r["approvalStatus"] or "DRAFT"),
                "submittedBy": str(r["submittedBy"]) if r["submittedBy"] else None,
                "approvedBy": str(r["approvedBy"]) if r["approvedBy"] else None,
                "rejectionReason": str(r["rejectionReason"]) if r["rejectionReason"] else None,
            }
            for r in ver_rows
        }

        version_ids = [v["versionId"] for v in ver_by_branch.values()]
        rows: list[dict[str, Any]] = []
        if version_ids:
            rows = [
                dict(r)
                for r in conn.execute(
                    text(
                        """
                        SELECT * FROM hr."vwScheduleMatrix"
                        WHERE "versionId" = ANY(:vids)
                          AND "scheduleGroup" = :sg
                        ORDER BY "branchCode" ASC, "shiftStartLocal" ASC, "shiftEndLocal" ASC, "shiftCode" ASC, "attendanceDate" ASC, "employeeCode" ASC
                        """
                    ),
                    {"vids": version_ids, "sg": active_group},
                ).mappings().all()
            ]

        lock_rows = conn.execute(
            text(
                """
                SELECT "branchCode", "attendanceDate", "isLocked", "lockedBy", "lockedDate"
                FROM hr."vwScheduleDayLocks"
                WHERE "attendanceDate" BETWEEN :d0 AND :d1
                """
            ),
            {"d0": days[0], "d1": days[-1]},
        ).mappings().all()

        week_counts_rows = conn.execute(
            text(
                """
                SELECT "periodStart", COUNT(*)::INTEGER AS cnt
                FROM hr."vwScheduleMatrix"
                WHERE "scheduleGroup" = :sg
                GROUP BY "periodStart"
                ORDER BY "periodStart" ASC
                """
            ),
            {"sg": active_group},
        ).mappings().all()

    locks_by_branch: dict[str, dict[datetime.date, dict[str, Any]]] = {b: {} for b in branches}
    for lr in lock_rows:
        if lr["isLocked"]:
            bc = str(lr["branchCode"])
            locks_by_branch.setdefault(bc, {})[lr["attendanceDate"]] = dict(lr)

    cells: dict[tuple[str, str, datetime.date], list[dict[str, Any]]] = {}
    shifts_by_branch: dict[str, list[dict[str, Any]]] = {b: [] for b in branches}
    seen_by_branch: dict[str, set[str]] = {b: set() for b in branches}

    for r in rows:
        bc = str(r["branchCode"])
        sc = str(r["shiftCode"])
        if bc not in seen_by_branch:
            seen_by_branch[bc] = set()
            shifts_by_branch[bc] = []
        if sc not in seen_by_branch[bc]:
            seen_by_branch[bc].add(sc)
            shifts_by_branch[bc].append(
                {
                    "branchCode": bc,
                    "shiftCode": sc,
                    "startLocal": str(r["shiftStartLocal"])[:5],
                    "endLocal": str(r["shiftEndLocal"])[:5],
                    "isAddedRow": False,
                }
            )
        cells.setdefault((bc, sc, r["attendanceDate"]), []).append(r)

    # Gather all BAN_HANG catalog shifts across CN1..CN4 for '+ Thêm ca' (missing shifts only)
    all_options: list[dict[str, Any]] = []
    option_by_code: dict[str, dict[str, Any]] = {}
    for bc in branches:
        for opt in fetch_shift_template_options(engine, branch_code=bc, schedule_group=active_group):
            all_options.append(opt)
            option_by_code[opt["shiftCode"].upper()] = opt

    # Honor valid ?add=<shiftCode> by inserting the shift into its own CN section
    valid_added: list[str] = []
    valid_added_upper: set[str] = set()
    for raw_sc in added_shifts or ():
        key_sc = str(raw_sc).strip().upper()
        if not key_sc or key_sc not in option_by_code:
            continue
        opt = option_by_code[key_sc]
        opt_bc = str(opt["branchCode"])
        opt_sc = str(opt["shiftCode"])
        if opt_sc not in valid_added:
            valid_added.append(opt_sc)
            valid_added_upper.add(opt_sc.upper())
        seen_by_branch.setdefault(opt_bc, set())
        shifts_by_branch.setdefault(opt_bc, [])
        if opt_sc not in seen_by_branch[opt_bc]:
            seen_by_branch[opt_bc].add(opt_sc)
            shifts_by_branch[opt_bc].append(
                {
                    "branchCode": opt_bc,
                    "shiftCode": opt_sc,
                    "startLocal": opt["startLocal"],
                    "endLocal": opt["endLocal"],
                    "isAddedRow": True,
                }
            )

    shown_keys_by_branch = {
        bc: {"".join(fold_vi(s["shiftCode"]).split()) for s in shifts_by_branch.get(bc, [])}
        for bc in branches
    }
    available_shift_options = [
        opt
        for opt in all_options
        if "".join(fold_vi(opt["shiftCode"]).split()) not in shown_keys_by_branch.get(str(opt["branchCode"]), set())
    ]

    sections: list[dict[str, Any]] = []
    for bc in branches:
        ver = ver_by_branch.get(bc)
        sec_shifts = sorted(shifts_by_branch.get(bc, []), key=_shift_sort_key)
        if not sec_shifts:
            bc_defaults = [opt for opt in all_options if str(opt.get("branchCode")) == bc]
            seen_def: set[str] = set()
            for opt in bc_defaults:
                opt_sc = str(opt["shiftCode"])
                if opt_sc not in seen_def:
                    seen_def.add(opt_sc)
                    sec_shifts.append(
                        {
                            "branchCode": bc,
                            "shiftCode": opt_sc,
                            "startLocal": opt["startLocal"],
                            "endLocal": opt["endLocal"],
                            "isAddedRow": False,
                        }
                    )
            sec_shifts.sort(key=_shift_sort_key)
        for s in sec_shifts:
            if s["shiftCode"].upper() in valid_added_upper:
                s["isAddedRow"] = True
        sections.append(
            {
                "branchCode": bc,
                "branchLabel": _BRANCH_LABELS.get(bc, bc),
                "versionId": ver["versionId"] if ver else None,
                "versionStatus": ver["versionStatus"] if ver else None,
                "approvalStatus": ver["approvalStatus"] if ver else "DRAFT",
                "submittedBy": ver["submittedBy"] if ver else None,
                "approvedBy": ver["approvedBy"] if ver else None,
                "rejectionReason": ver["rejectionReason"] if ver else None,
                "shifts": sec_shifts,
                "dayLocks": locks_by_branch.get(bc, {}),
            }
        )

    approval_items = [
        {
            "branchCode": sec["branchCode"],
            "versionId": sec["versionId"],
            "approvalStatus": sec["approvalStatus"],
        }
        for sec in sections
        if sec["versionId"] is not None
    ]
    submit_vids = [it["versionId"] for it in approval_items if it["approvalStatus"] in ("DRAFT", "REJECTED")]
    approve_vids = [it["versionId"] for it in approval_items if it["approvalStatus"] == "PENDING_APPROVAL"]
    reopen_vids = [it["versionId"] for it in approval_items if it["approvalStatus"] == "APPROVED"]
    group_approval_summary = {
        "items": approval_items,
        "totalCount": len(approval_items),
        "approvedCount": len(reopen_vids),
        "pendingCount": len(approve_vids),
        "draftOrRejectedCount": len(submit_vids),
        "submitVersionIds": submit_vids,
        "approveVersionIds": approve_vids,
        "reopenVersionIds": reopen_vids,
    }

    lock_counts_by_day: dict[datetime.date, int] = {
        d: sum(1 for sec in sections if d in sec["dayLocks"]) for d in days
    }

    created_weeks: dict[datetime.date, dict[str, Any]] = {
        r["periodStart"]: {"status": "DRAFT", "count": int(r["cnt"])}
        for r in week_counts_rows
    }
    cal_max_yr = max(2026, datetime.date.today().year + 2)
    cal_years_set = set(range(2026, cal_max_yr + 1)) | {active_week.isocalendar()[0]}
    for ws in created_weeks:
        cal_years_set.add(ws.isocalendar()[0])
    cal_years_set = {y for y in cal_years_set if y >= 2026}
    calendar_years: list[dict[str, Any]] = []
    for yr in sorted(cal_years_set):
        last_iso_week = datetime.date(yr, 12, 28).isocalendar()[1]
        wk_items: list[dict[str, Any]] = []
        for wk in range(1, last_iso_week + 1):
            mon = datetime.date.fromisocalendar(yr, wk, 1)
            sun = mon + datetime.timedelta(days=6)
            info = created_weeks.get(mon)
            wk_items.append(
                {
                    "weekNum": wk,
                    "monday": mon,
                    "sunday": sun,
                    "hasSchedule": info is not None,
                    "shiftCount": int(info["count"]) if info else 0,
                    "status": info["status"] if info else None,
                    "isActive": mon == active_week,
                }
            )
        calendar_years.append({"year": yr, "weeks": wk_items})

    iso_yr, active_week_num, _ = active_week.isocalendar()
    prev_wk = active_week - datetime.timedelta(days=7)
    next_wk = active_week + datetime.timedelta(days=7)

    return {
        "isUnified": True,
        "branches": branches,
        "weeks": weeks or [active_week],
        "activeGroup": active_group,
        "activeGroupLabel": active_group_label,
        "activeBranch": "ALL",
        "activeWeek": active_week,
        "activeWeekNum": active_week_num,
        "activeIsoYear": iso_yr,
        "prevWeek": prev_wk,
        "nextWeek": next_wk,
        "prevWeekNum": prev_wk.isocalendar()[1],
        "nextWeekNum": next_wk.isocalendar()[1],
        "calendarYears": calendar_years,
        "createdWeekCount": len(created_weeks),
        "activeVersionId": None,
        "activeVersionStatus": "DRAFT",
        "days": days,
        "dayLocks": {},
        "lockCountsByDay": lock_counts_by_day,
        "sections": sections,
        "groupApprovalSummary": group_approval_summary,
        "overlapWarnings": _fetch_overlap_warnings(engine, [int(r["assignmentId"]) for r in rows]),
        "shifts": [s for sec in sections for s in sec["shifts"]],
        "cells": cells,
        "totalShifts": len(rows),
        "shiftOptions": available_shift_options,
        "addedShifts": valid_added,
    }


def fetch_schedule_dashboard(engine: Engine, version_id: int | None = None) -> dict[str, Any]:
    """Read-only schedule grid, staffing gaps, and 12-week fairness strictly from hr.\"vw*\" views."""
    where_v = 'WHERE "versionId" = :vid' if version_id is not None else ""
    params: dict[str, Any] = {"vid": version_id} if version_id is not None else {}
    sched_sql = text(f'SELECT * FROM hr."vwScheduleResolved" {where_v} LIMIT 250')
    gap_sql = text(f'SELECT * FROM hr."vwStaffingGap" {where_v} ORDER BY "deficitCount" DESC, "attendanceDate" ASC LIMIT 100')
    fair_sql = text(f'SELECT * FROM hr."vwFairness12w" {where_v} LIMIT 100')
    with engine.connect() as conn:
        assignments = [dict(r) for r in conn.execute(sched_sql, params).mappings().all()]
        gaps = [dict(r) for r in conn.execute(gap_sql, params).mappings().all()]
        fairness = [dict(r) for r in conn.execute(fair_sql, params).mappings().all()]
    return {
        "assignments": assignments,
        "gaps": gaps,
        "fairness": fairness,
        "deficitDays": sum(1 for g in gaps if int(g.get("deficitCount") or 0) > 0),
    }


def fetch_shift_template_options(
    engine: Engine,
    branch_code: str | None = None,
    schedule_group: str | None = None,
) -> list[dict[str, Any]]:
    """Branch-scoped shift options from hr.\"vwBranchShiftOptions\" (strict CN-only when populated)."""
    bc = (branch_code or "").strip().upper()
    sg = (schedule_group or "").strip().upper()
    if sg not in ("KHO_HANG", "BAN_HANG"):
        sg = ""
    with engine.connect() as conn:
        if bc:
            if sg:
                rows = conn.execute(
                    text(
                        """
                        SELECT "templateId", "shiftCode", "startLocal", "endLocal",
                               "durationMin", "ruleOwner", "deptName", "positionCode",
                               "shiftLabel", "meaningNote", "branchCode", "scheduleGroup"
                        FROM hr."vwBranchShiftOptions"
                        WHERE "branchCode" = :bc
                          AND "scheduleGroup" = :sg
                        ORDER BY "startLocal" ASC, "shiftCode" ASC
                        """
                    ),
                    {"bc": bc, "sg": sg},
                ).mappings().all()
            else:
                rows = conn.execute(
                    text(
                        """
                        SELECT "templateId", "shiftCode", "startLocal", "endLocal",
                               "durationMin", "ruleOwner", "deptName", "positionCode",
                               "shiftLabel", "meaningNote", "branchCode", "scheduleGroup"
                        FROM hr."vwBranchShiftOptions"
                        WHERE "branchCode" = :bc
                        ORDER BY "startLocal" ASC, "shiftCode" ASC
                        """
                    ),
                    {"bc": bc},
                ).mappings().all()
            if rows:
                return [
                    {
                        "templateId": r["templateId"],
                        "shiftCode": str(r["shiftCode"]),
                        "startLocal": str(r["startLocal"])[:5],
                        "endLocal": str(r["endLocal"])[:5],
                        "durationMin": int(r["durationMin"]),
                        "ruleOwner": str(r["ruleOwner"]),
                        "deptName": r.get("deptName"),
                        "positionCode": r.get("positionCode"),
                        "shiftLabel": r.get("shiftLabel"),
                        "meaningNote": r.get("meaningNote"),
                        "branchCode": str(r["branchCode"]),
                        "scheduleGroup": str(r.get("scheduleGroup") or "KHO_HANG"),
                    }
                    for r in rows
                ]
            # If the branch catalog already has rows for OTHER branches, fail closed (empty list, never cross-CN!)
            total_cat = int(conn.execute(text('SELECT COUNT(*) FROM hr."vwBranchShiftOptions"')).scalar_one())
            if total_cat > 0:
                return []

        # Fallback only when coreBranchShift is completely empty (e.g. blank synthetic test DB)
        rows = conn.execute(
            text(
                """
                SELECT "templateId", "shiftCode", "startLocal", "endLocal", "durationMin", "ruleOwner"
                FROM hr."vwShiftTemplateOptions"
                ORDER BY "startLocal" ASC, "shiftCode" ASC
                """
            )
        ).mappings().all()
    return [
        {
            "templateId": r["templateId"],
            "shiftCode": str(r["shiftCode"]),
            "startLocal": str(r["startLocal"])[:5],
            "endLocal": str(r["endLocal"])[:5],
            "durationMin": int(r["durationMin"]),
            "ruleOwner": str(r["ruleOwner"]),
            "meaningNote": None,
            "branchCode": bc or None,
        }
        for r in rows
    ]


import re as _re

_NAT_NUM_RE = _re.compile(r"(\d+)")
_BRANCH_LABELS = {
    "CN1": "CN1 · BVB",
    "CN2": "CN2 · TC4",
    "CN3": "CN3 · TU",
    "CN4": "CN4 · DĨ AN",
}


def _natural_key(val: str) -> tuple[Any, ...]:
    """Natural ascending sort key so Ca2 sorts before Ca10."""
    parts = _NAT_NUM_RE.split(val.upper())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def _shift_sort_key(shift: dict[str, Any]) -> tuple[str, str, tuple[Any, ...]]:
    """Strict ascending 'Ca / Khung giờ' sort: startLocal ASC, endLocal ASC, shiftCode ASC."""
    return (
        str(shift.get("startLocal") or ""),
        str(shift.get("endLocal") or ""),
        _natural_key(str(shift.get("shiftCode") or "")),
    )


def fetch_rotation_pattern_options(engine: Engine) -> list[dict[str, Any]]:
    """Read-only list of seeded Nguyên Tắc rotation patterns for /lich generator dropdown."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT
                    "patternCode",
                    "branchCode",
                    "deptCode",
                    "groupSize",
                    "cycleWeeks",
                    "effectiveFrom",
                    "ruleCount"
                FROM hr."vwRotationPatternOptions"
                ORDER BY "branchCode" ASC, "patternCode" ASC
                """
            )
        ).mappings().all()
    return [dict(r) for r in rows]


def fetch_schedule_matrix(
    engine: Engine,
    *,
    branch_code: str = "CN1",
    week_start: datetime.date | None = None,
    added_shifts: Sequence[str] | None = None,
    schedule_group: str = "KHO_HANG",
) -> dict[str, Any]:
    """Read-only Excel-like weekly matrix from hr.\"vwScheduleMatrix\" (zero LIMIT truncation)."""
    active_group = "BAN_HANG" if str(schedule_group or "").strip().upper() == "BAN_HANG" else "KHO_HANG"
    active_group_label = "Bán Hàng" if active_group == "BAN_HANG" else "Kho Hàng"
    with engine.connect() as conn:
        branches = [
            str(r[0])
            for r in conn.execute(
                text('SELECT DISTINCT "branchCode" FROM hr."vwScheduleVersions" ORDER BY 1')
            ).fetchall()
        ]
        weeks = [
            r[0]
            for r in conn.execute(
                text('SELECT DISTINCT "periodStart" FROM hr."vwScheduleVersions" ORDER BY 1 DESC')
            ).fetchall()
        ]
        active_branch = branch_code if branch_code in branches else (branches[0] if branches else "CN1")
        active_week = _resolve_default_week(weeks, week_start)

        ver_row = conn.execute(
            text(
                """
                SELECT "versionId", "versionStatus", "approvalStatus",
                       "submittedBy", "approvedBy", "rejectionReason"
                FROM hr."vwScheduleGroupApprovals"
                WHERE "branchCode" = :bc
                  AND "periodStart" = :ws
                  AND "scheduleGroup" = :sg
                ORDER BY "versionId" DESC
                LIMIT 1
                """
            ),
            {"bc": active_branch, "ws": active_week, "sg": active_group},
        ).mappings().first()

        rows = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT * FROM hr."vwScheduleMatrix"
                    WHERE "branchCode" = :bc
                      AND "periodStart" = :ws
                      AND "scheduleGroup" = :sg
                    ORDER BY "shiftStartLocal" ASC, "shiftCode" ASC, "attendanceDate" ASC, "employeeCode" ASC
                    """
                ),
                {"bc": active_branch, "ws": active_week, "sg": active_group},
            ).mappings().all()
        ]

    # Load CN-only, group-scoped shift options AFTER active_branch is resolved
    shift_options = fetch_shift_template_options(
        engine,
        branch_code=active_branch,
        schedule_group=active_group,
    )
    option_by_code = {s["shiftCode"].upper(): s for s in shift_options}

    days = [active_week + datetime.timedelta(days=i) for i in range(7)]
    shift_order: list[dict[str, Any]] = []
    shift_seen: set[str] = set()
    cells: dict[tuple[str, datetime.date], list[dict[str, Any]]] = {}
    active_version_id: int | None = int(ver_row["versionId"]) if ver_row else None
    active_version_status: str = str(ver_row["versionStatus"]) if ver_row else "DRAFT"
    active_approval_status: str = str(ver_row["approvalStatus"]) if ver_row else "DRAFT"
    active_submitted_by: str | None = str(ver_row["submittedBy"]) if (ver_row and ver_row["submittedBy"]) else None
    active_approved_by: str | None = str(ver_row["approvedBy"]) if (ver_row and ver_row["approvedBy"]) else None
    active_rejection_reason: str | None = str(ver_row["rejectionReason"]) if (ver_row and ver_row["rejectionReason"]) else None
    for r in rows:
        if active_version_id is None:
            active_version_id = int(r["versionId"])
            active_version_status = str(r["versionStatus"])
        sc = str(r["shiftCode"])
        if sc not in shift_seen:
            shift_seen.add(sc)
            shift_order.append(
                {
                    "shiftCode": sc,
                    "startLocal": str(r["shiftStartLocal"])[:5],
                    "endLocal": str(r["shiftEndLocal"])[:5],
                }
            )
        key = (sc, r["attendanceDate"])
        cells.setdefault(key, []).append(r)

    # Mark every valid ?add=<shiftCode> code as isAddedRow (even when it already has saved assignments)
    valid_added: list[str] = []
    valid_added_upper: set[str] = set()
    for raw_sc in added_shifts or ():
        key_sc = str(raw_sc).strip().upper()
        if not key_sc or key_sc not in option_by_code:
            continue
        opt = option_by_code[key_sc]
        if opt["shiftCode"] not in valid_added:
            valid_added.append(opt["shiftCode"])
            valid_added_upper.add(opt["shiftCode"].upper())
        if opt["shiftCode"] not in shift_seen:
            shift_seen.add(opt["shiftCode"])
            shift_order.append(
                {
                    "shiftCode": opt["shiftCode"],
                    "startLocal": opt["startLocal"],
                    "endLocal": opt["endLocal"],
                    "isAddedRow": True,
                }
            )

    for s in shift_order:
        if s["shiftCode"].upper() in valid_added_upper:
            s["isAddedRow"] = True

    # When viewing an empty future/uncreated week, populate default branch shift rows so the blank grid + '+' renders cleanly.
    if not shift_order and shift_options:
        for opt in shift_options:
            if opt["shiftCode"] not in shift_seen:
                shift_seen.add(opt["shiftCode"])
                shift_order.append(
                    {
                        "shiftCode": opt["shiftCode"],
                        "startLocal": opt["startLocal"],
                        "endLocal": opt["endLocal"],
                        "isAddedRow": False,
                    }
                )

    shift_order.sort(key=_shift_sort_key)
    shown_keys = {"".join(fold_vi(s["shiftCode"]).split()) for s in shift_order}
    available_shift_options = [
        opt for opt in shift_options if "".join(fold_vi(opt["shiftCode"]).split()) not in shown_keys
    ]

    # Read daily verification lock state strictly from hr."vwScheduleDayLocks"
    with engine.connect() as conn:
        lock_rows = conn.execute(
            text(
                """
                SELECT "attendanceDate", "isLocked", "lockedBy", "lockedDate"
                FROM hr."vwScheduleDayLocks"
                WHERE "branchCode" = :bc
                  AND "attendanceDate" BETWEEN :d0 AND :d1
                """
            ),
            {"bc": active_branch, "d0": days[0], "d1": days[-1]},
        ).mappings().all()
        week_counts_rows = conn.execute(
            text(
                """
                SELECT "periodStart", "versionStatus", COUNT(*)::INTEGER AS cnt
                FROM hr."vwScheduleMatrix"
                WHERE "branchCode" = :bc
                  AND "scheduleGroup" = :sg
                GROUP BY "periodStart", "versionStatus"
                ORDER BY "periodStart" ASC
                """
            ),
            {"bc": active_branch, "sg": active_group},
        ).mappings().all()
    day_locks: dict[datetime.date, dict[str, Any]] = {
        r["attendanceDate"]: dict(r) for r in lock_rows if r["isLocked"]
    }
    created_weeks: dict[datetime.date, dict[str, Any]] = {
        r["periodStart"]: {"status": str(r["versionStatus"]), "count": int(r["cnt"])}
        for r in week_counts_rows
    }

    # Build all-years ISO week calendar (2025..2028 + any year with data in PG)
    cal_max_yr = max(2026, datetime.date.today().year + 2)
    cal_years_set = set(range(2026, cal_max_yr + 1)) | {active_week.isocalendar()[0]}
    for ws in created_weeks:
        cal_years_set.add(ws.isocalendar()[0])
    cal_years_set = {y for y in cal_years_set if y >= 2026}
    calendar_years: list[dict[str, Any]] = []
    for yr in sorted(cal_years_set):
        # ISO week count for yr (52 or 53)
        last_iso_week = datetime.date(yr, 12, 28).isocalendar()[1]
        wk_items: list[dict[str, Any]] = []
        for wk in range(1, last_iso_week + 1):
            mon = datetime.date.fromisocalendar(yr, wk, 1)
            sun = mon + datetime.timedelta(days=6)
            info = created_weeks.get(mon)
            wk_items.append(
                {
                    "weekNum": wk,
                    "monday": mon,
                    "sunday": sun,
                    "hasSchedule": info is not None,
                    "shiftCount": int(info["count"]) if info else 0,
                    "status": info["status"] if info else None,
                    "isActive": mon == active_week,
                }
            )
        calendar_years.append({"year": yr, "weeks": wk_items})

    iso_yr, active_week_num, _ = active_week.isocalendar()
    prev_wk = active_week - datetime.timedelta(days=7)
    next_wk = active_week + datetime.timedelta(days=7)

    return {
        "isUnified": False,
        "branches": branches or ["CN1", "CN2", "CN3", "CN4"],
        "weeks": weeks or [active_week],
        "activeGroup": active_group,
        "activeGroupLabel": active_group_label,
        "activeBranch": active_branch,
        "activeWeek": active_week,
        "activeWeekNum": active_week_num,
        "activeIsoYear": iso_yr,
        "prevWeek": prev_wk,
        "nextWeek": next_wk,
        "prevWeekNum": prev_wk.isocalendar()[1],
        "nextWeekNum": next_wk.isocalendar()[1],
        "calendarYears": calendar_years,
        "createdWeekCount": len(created_weeks),
        "activeVersionId": active_version_id,
        "activeVersionStatus": active_version_status,
        "activeApprovalStatus": active_approval_status,
        "activeSubmittedBy": active_submitted_by,
        "activeApprovedBy": active_approved_by,
        "activeRejectionReason": active_rejection_reason,
        "days": days,
        "dayLocks": day_locks,
        "overlapWarnings": _fetch_overlap_warnings(engine, [int(r["assignmentId"]) for r in rows]),
        "shifts": shift_order,
        "cells": cells,
        "totalShifts": len(rows),
        "shiftOptions": available_shift_options,
        "addedShifts": valid_added,
    }


def fetch_schedule_cell(engine: Engine, assignment_id: int) -> dict[str, Any] | None:
    with engine.connect() as conn:
        row = conn.execute(
            text('SELECT * FROM hr."vwScheduleMatrix" WHERE "assignmentId" = :aid LIMIT 1'),
            {"aid": int(assignment_id)},
        ).mappings().first()
    return dict(row) if row else None


def fetch_employee_options(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT "employeeId", "employeeCode", "displayName", "employeeNickName", "branchCode", "nickNameCount"
                FROM hr."vwScheduleEmployeeOptions"
                ORDER BY "employeeNickName" ASC, "employeeCode" ASC
                """
            )
        ).mappings().all()
    return [dict(r) for r in rows]


def search_schedule_employee_aliases(
    engine: Engine,
    *,
    query: str = "",
    selected_code: str = "",
    branch_code: str = "",
    attendance_date: datetime.date | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Accent-insensitive employee picker backed by vwScheduleEmployeeOptions + vwEmployeeAliases.

    Starts from active non-DEMO employees (home branchCode), LEFT JOINs currently effective
    aliases, deduplicates to 1 row per employeeId (best-matching alias label), and pins any
    currently selected employee at the top so HTMX searches never drop selection.
    """
    safe_limit = max(1, min(int(limit), 20))
    needle = " ".join(fold_vi(query[:50]).split())
    sel_upper = (selected_code or "").strip().upper()
    branch_upper = (branch_code or "").strip().upper()
    as_of = attendance_date or datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=7))
    ).date()

    with engine.connect() as conn:
        emp_rows = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT "employeeId", "employeeCode", "displayName", "employeeNickName", "branchCode", "nickNameCount"
                    FROM hr."vwScheduleEmployeeOptions"
                    ORDER BY "employeeNickName" ASC, "employeeCode" ASC
                    """
                )
            ).mappings().all()
        ]
        alias_rows = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT "employeeId", "aliasRaw", "branchCode", "isPreferredDisplay"
                    FROM hr."vwEmployeeAliases"
                    WHERE "effectiveFrom" <= :as_of
                      AND "effectiveTo" >= :as_of
                    """
                ),
                {"as_of": as_of},
            ).mappings().all()
        ]

    aliases_by_emp: dict[int, list[dict[str, Any]]] = {}
    for al in alias_rows:
        ab = str(al.get("branchCode") or "").strip().upper()
        if ab and branch_upper and ab != branch_upper:
            continue
        aliases_by_emp.setdefault(int(al["employeeId"]), []).append(al)

    ranked: list[tuple[tuple[int, int, int, str, str], dict[str, Any]]] = []
    for emp in emp_rows:
        eid = int(emp["employeeId"])
        code = str(emp["employeeCode"])
        code_upper = code.upper()
        home_branch = str(emp.get("branchCode") or "")
        display_name = str(emp.get("displayName") or "")
        base_nick = str(emp.get("employeeNickName") or display_name or code)
        emp_aliases = aliases_by_emp.get(eid, [])
        is_sel = code_upper == sel_upper and bool(sel_upper)
        branch_rank = 0 if (branch_upper and home_branch.upper() == branch_upper) else 1

        # Pick best alias label (prefer ★ preferred alias when no query, or best-matching alias on search)
        best_label = base_nick
        best_pref = any(bool(a.get("isPreferredDisplay")) for a in emp_aliases)
        match_tier: int | None = None

        if not needle:
            pref_alias = next((a for a in emp_aliases if a.get("isPreferredDisplay")), None)
            if pref_alias:
                best_label = str(pref_alias["aliasRaw"])
            match_tier = 5
        else:
            code_f = fold_vi(code)
            disp_f = " ".join(fold_vi(display_name).split())
            nick_f = " ".join(fold_vi(base_nick).split())

            def _score_text(txt_f: str, is_pref: bool) -> int | None:
                if txt_f == needle:
                    return 1
                if txt_f.startswith(needle):
                    return 2 if is_pref else 3
                if any(w.startswith(needle) for w in txt_f.split(" ")):
                    return 4
                if needle in txt_f:
                    return 5
                return None

            if code_f == needle:
                match_tier = 0
            elif code_f.startswith(needle):
                match_tier = 2
            elif needle in code_f:
                match_tier = 5

            candidates: list[tuple[int, int, str, bool]] = []
            for a in emp_aliases:
                araw = str(a["aliasRaw"])
                apref = bool(a.get("isPreferredDisplay"))
                st = _score_text(" ".join(fold_vi(araw).split()), apref)
                if st is not None:
                    candidates.append((st, 0 if apref else 1, araw, apref))

            if candidates:
                candidates.sort(key=lambda c: (c[0], c[1], c[2]))
                best_c = candidates[0]
                if match_tier is None or best_c[0] < match_tier:
                    match_tier = best_c[0]
                    best_label = best_c[2]
                    best_pref = best_c[3]

            for txt_f in (nick_f, disp_f):
                st = _score_text(txt_f, False)
                if st is not None and (match_tier is None or st < match_tier):
                    match_tier = st

        if (not needle and is_sel) or match_tier is not None:
            item = {
                "employeeId": eid,
                "employeeCode": code,
                "displayName": display_name,
                "employeeNickName": base_nick,
                "aliasRaw": best_label,
                "isPreferredDisplay": best_pref,
                "branchCode": home_branch or "?",
                "nickNameCount": int(emp.get("nickNameCount") or 1),
                "isSelected": is_sel and (not needle or match_tier is not None),
            }
            sort_key = (
                0 if is_sel else 1,
                match_tier if match_tier is not None else 9,
                branch_rank,
                fold_vi(best_label),
                code_upper,
            )
            ranked.append((sort_key, item))

    ranked.sort(key=lambda pair: pair[0])
    return [item for _, item in ranked[:safe_limit]]


_UPDATE_CELL_FLAGS_SQL = text(
    """
    SELECT hr."fnUpdateScheduleCellFlags"(
        CAST(:aid AS BIGINT),
        CAST(:ae AS BOOLEAN),
        CAST(:al AS BOOLEAN),
        CAST(:ex AS BOOLEAN),
        CAST(:note AS TEXT),
        CAST(:email AS VARCHAR),
        CAST(:role AS VARCHAR)
    )
    """
)


def update_schedule_cell(
    write_engine: Engine,
    *,
    assignment_id: int,
    expected_employee_id: int,
    expected_cell_suffix: str | None,
    new_employee_code: str,
    new_cell_suffix: str | None,
    actor_email: str,
    actor_role: str,
    flags: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically reassign, update suffix, or clear a DRAFT schedule cell (and optional flags in the same tx)."""
    sql = text(
        """
        SELECT * FROM hr."fnUpdateScheduleCell"(
            CAST(:assignment_id AS BIGINT),
            CAST(:expected_employee_id AS BIGINT),
            CAST(:expected_cell_suffix AS VARCHAR),
            CAST(:new_employee_code AS VARCHAR),
            CAST(:new_cell_suffix AS VARCHAR),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "assignment_id": int(assignment_id),
                "expected_employee_id": int(expected_employee_id),
                "expected_cell_suffix": expected_cell_suffix if expected_cell_suffix is not None else "",
                "new_employee_code": new_employee_code.strip(),
                "new_cell_suffix": new_cell_suffix if new_cell_suffix is not None else "",
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        result = dict(row)
        if flags is not None and result.get("actionCode") != "CLEAR":
            conn.execute(
                _UPDATE_CELL_FLAGS_SQL,
                {
                    "aid": int(assignment_id),
                    "ae": bool(flags.get("allow_early")),
                    "al": bool(flags.get("allow_late")),
                    "ex": bool(flags.get("extra_shift_flag")),
                    "note": str(flags.get("note") or ""),
                    "email": actor_email.strip(),
                    "role": actor_role.strip().upper(),
                },
            )
        return result


def fetch_schedule_cell_diagnostics(
    engine: Engine,
    *,
    version_id: int,
    shift_code: str,
    attendance_date: datetime.date,
    employee_code: str,
    cell_suffix: str = "",
) -> list[dict[str, Any]]:
    """Run authoritative PG diagnostics (BLOCK / WARN / HINT) for a proposed schedule cell."""
    sql = text(
        """
        SELECT "level", "code", "title", "detail", "fixHint"
        FROM hr."fnScheduleCellDiagnostics"(
            CAST(:version_id AS BIGINT),
            CAST(:shift_code AS VARCHAR),
            CAST(:attendance_date AS DATE),
            CAST(:employee_code AS VARCHAR),
            CAST(:cell_suffix AS VARCHAR)
        )
        """
    )
    with engine.connect() as conn:
        rows = conn.execute(
            sql,
            {
                "version_id": int(version_id),
                "shift_code": shift_code.strip(),
                "attendance_date": attendance_date,
                "employee_code": employee_code.strip().upper(),
                "cell_suffix": cell_suffix.strip(),
            },
        ).mappings().all()
    order = {"BLOCK": 0, "WARN": 1, "HINT": 2}
    result = [dict(r) for r in rows]
    result.sort(key=lambda d: (order.get(str(d["level"]), 9), str(d["code"])))
    return result


def update_schedule_cell_flags(
    write_engine: Engine,
    *,
    assignment_id: int,
    allow_early: bool,
    allow_late: bool,
    extra_shift_flag: bool,
    note: str = "",
    actor_email: str,
    actor_role: str,
) -> None:
    """Update allowEarly, allowLate, extraShiftFlag, and note via hr.\"fnUpdateScheduleCellFlags\"."""
    with write_engine.begin() as conn:
        conn.execute(
            text(
                """
                SELECT hr."fnUpdateScheduleCellFlags"(
                    CAST(:aid AS BIGINT),
                    CAST(:ae AS BOOLEAN),
                    CAST(:al AS BOOLEAN),
                    CAST(:ex AS BOOLEAN),
                    CAST(:note AS TEXT),
                    CAST(:email AS VARCHAR),
                    CAST(:role AS VARCHAR)
                )
                """
            ),
            {
                "aid": int(assignment_id),
                "ae": bool(allow_early),
                "al": bool(allow_late),
                "ex": bool(extra_shift_flag),
                "note": note.strip(),
                "email": actor_email.strip(),
                "role": actor_role.strip().upper(),
            },
        )


def move_schedule_cell(
    write_engine: Engine,
    *,
    assignment_id: int,
    target_version_id: int,
    target_shift_code: str,
    target_date: datetime.date,
    copy_mode: bool = False,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Atomically MOVE or COPY a schedule assignment via hr.\"fnMoveScheduleCell\"."""
    with write_engine.begin() as conn:
        row = conn.execute(
            text(
                """
                SELECT * FROM hr."fnMoveScheduleCell"(
                    CAST(:aid AS BIGINT),
                    CAST(:tvid AS BIGINT),
                    CAST(:tsc AS VARCHAR),
                    CAST(:tdt AS DATE),
                    CAST(:copy_mode AS BOOLEAN),
                    CAST(:actor_email AS VARCHAR),
                    CAST(:actor_role AS VARCHAR)
                )
                """
            ),
            {
                "aid": int(assignment_id),
                "tvid": int(target_version_id),
                "tsc": target_shift_code.strip(),
                "tdt": target_date,
                "copy_mode": bool(copy_mode),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def add_schedule_cell(
    write_engine: Engine,
    *,
    version_id: int,
    shift_code: str,
    attendance_date: datetime.date,
    employee_code: str,
    cell_suffix: str | None,
    actor_email: str,
    actor_role: str,
    flags: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically add an employee assignment into a DRAFT schedule cell (and optional flags in the same tx)."""
    sql = text(
        """
        SELECT * FROM hr."fnAddScheduleCell"(
            CAST(:version_id AS BIGINT),
            CAST(:shift_code AS VARCHAR),
            CAST(:attendance_date AS DATE),
            CAST(:employee_code AS VARCHAR),
            CAST(:cell_suffix AS VARCHAR),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "version_id": int(version_id),
                "shift_code": shift_code.strip().upper(),
                "attendance_date": attendance_date,
                "employee_code": employee_code.strip(),
                "cell_suffix": cell_suffix if cell_suffix is not None else "",
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        result = dict(row)
        if flags is not None and any(
            (flags.get("allow_early"), flags.get("allow_late"), flags.get("extra_shift_flag"), flags.get("note"))
        ):
            conn.execute(
                _UPDATE_CELL_FLAGS_SQL,
                {
                    "aid": int(result["assignmentId"]),
                    "ae": bool(flags.get("allow_early")),
                    "al": bool(flags.get("allow_late")),
                    "ex": bool(flags.get("extra_shift_flag")),
                    "note": str(flags.get("note") or ""),
                    "email": actor_email.strip(),
                    "role": actor_role.strip().upper(),
                },
            )
        return result


def add_schedule_shift_synced(
    write_engine: Engine,
    read_engine: Engine,  # noqa: ARG001 - kept for signature parity; all reads occur inside write tx
    *,
    branch_code: str,
    attendance_date: datetime.date,
    shift_code: str,
    employee_code: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Atomically add a shift into coreShiftAssignment (2-way synced with /lich & vwPrelimReview).

    Checks payroll period and day-lock state strictly inside ONE write transaction
    (no TOCTOU across connections). Fails closed if the period or day is LOCKED.
    """
    bc = branch_code.strip().upper()
    role = actor_role.strip().upper()
    email = actor_email.strip()
    sc = shift_code.strip().upper()
    emp = employee_code.strip().upper()

    ensure_sql = text(
        """
        SELECT hr."fnEnsureScheduleVersion"(
            CAST(:bc AS VARCHAR),
            CAST(:adate AS DATE),
            CAST(:email AS VARCHAR),
            CAST(:role AS VARCHAR)
        )
        """
    )
    lock_check_sql = text(
        """
        SELECT COALESCE(bool_or("isLocked"), FALSE)
        FROM hr."vwScheduleDayLocks"
        WHERE UPPER("branchCode") = :bc
          AND "attendanceDate" = :adate
        """
    )
    period_check_sql = text(
        """
        SELECT "periodStatus"
        FROM hr."vwPayrollPeriodStatus"
        WHERE "periodMonth" = DATE_TRUNC('month', CAST(:adate AS DATE))::DATE
        LIMIT 1
        """
    )
    add_sql = text(
        """
        SELECT * FROM hr."fnAddScheduleCell"(
            CAST(:version_id AS BIGINT),
            CAST(:shift_code AS VARCHAR),
            CAST(:attendance_date AS DATE),
            CAST(:employee_code AS VARCHAR),
            CAST(:cell_suffix AS VARCHAR),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )

    with write_engine.begin() as conn:
        period_status = conn.execute(period_check_sql, {"adate": attendance_date}).scalar_one_or_none()
        if str(period_status or "").upper() == "LOCKED":
            raise ValueError(f"Tháng lương {attendance_date.strftime('%m/%Y')} đã khóa cứng (LOCKED).")
        vid = int(
            conn.execute(
                ensure_sql,
                {"bc": bc, "adate": attendance_date, "email": email, "role": role},
            ).scalar_one()
        )
        was_locked = bool(
            conn.execute(
                lock_check_sql,
                {"bc": bc, "adate": attendance_date},
            ).scalar_one()
        )
        if was_locked:
            raise ValueError(
                f"Ngày {attendance_date.strftime('%d/%m/%Y')} ({bc}) đã khóa. "
                "Vui lòng mở khóa ngày trên /lich trước khi thêm ca."
            )
        row = conn.execute(
            add_sql,
            {
                "version_id": vid,
                "shift_code": sc,
                "attendance_date": attendance_date,
                "employee_code": emp,
                "cell_suffix": "",
                "actor_email": email,
                "actor_role": role,
            },
        ).mappings().one()
        out = dict(row)
        out["versionId"] = vid
        out["relocked"] = False
        return out


def _sync_schedule_cell_flags_in_conn(
    conn: Any,
    *,
    employee_code: str,
    attendance_date: datetime.date,
    shift_code: str,
    allow_early: bool,
    allow_late: bool,
    extra_shift_flag: bool,
    note: str,
    actor_email: str,
    actor_role: str,
    preserve_note: bool = False,
    preserve_flags: bool = False,
) -> bool:
    """Sync Sớm/Trễ/PS/note from prelim review back to /lich inside caller's write tx."""
    role = actor_role.strip().upper()
    if role not in ("HR", "FOUNDER"):
        return False
    email = actor_email.strip()
    emp = employee_code.strip().upper()
    sc = shift_code.strip()
    if not sc or sc.upper() == "UNSCHEDULED":
        return False

    period_check_sql = text(
        """
        SELECT "periodStatus"
        FROM hr."vwPayrollPeriodStatus"
        WHERE "periodMonth" = DATE_TRUNC('month', CAST(:adate AS DATE))::DATE
        LIMIT 1
        """
    )
    match_sql = text(
        """
        SELECT m."assignmentId",
               m."branchCode",
               COALESCE(m."note", '') AS "existingNote",
               COALESCE(m."allowEarly", FALSE) AS "existingAllowEarly",
               COALESCE(m."allowLate", FALSE) AS "existingAllowLate",
               COALESCE(m."extraShiftFlag", FALSE) AS "existingExtraShift",
               EXISTS (
                   SELECT 1 FROM hr."vwScheduleDayLocks" dl
                   WHERE UPPER(dl."branchCode") = UPPER(m."branchCode")
                     AND dl."attendanceDate" = m."attendanceDate"
                     AND dl."isLocked" = TRUE
               ) AS "isLocked"
        FROM hr."vwScheduleMatrix" m
        WHERE UPPER(m."employeeCode") = :emp
          AND m."attendanceDate" = :adate
          AND m."versionStatus" = 'PUBLISHED'
          AND hr."fnShiftKey"(m."shiftCode"::text) = hr."fnShiftKey"(:sc)
        ORDER BY m."versionId" DESC, m."assignmentId" DESC
        LIMIT 1
        """
    )
    period_status = conn.execute(period_check_sql, {"adate": attendance_date}).scalar_one_or_none()
    if str(period_status or "").upper() == "LOCKED":
        return False
    match = conn.execute(
        match_sql,
        {"emp": emp, "adate": attendance_date, "sc": sc},
    ).mappings().first()
    if not match:
        return False
    aid = int(match["assignmentId"])
    bc = str(match["branchCode"] or "").strip().upper()
    was_locked = bool(match["isLocked"])
    if was_locked:
        # Never silently unlock/relock a locked day; require explicit unlock on /lich first.
        return False
    # Never wipe an existing /lich note with a blank prelim note.
    keep_note = preserve_note or not str(note or "").strip()
    effective_note = str(match.get("existingNote") or "") if keep_note else note
    effective_early = (bool(allow_early) or bool(match.get("existingAllowEarly"))) if preserve_flags else bool(allow_early)
    effective_late = (bool(allow_late) or bool(match.get("existingAllowLate"))) if preserve_flags else bool(allow_late)
    effective_extra = (bool(extra_shift_flag) or bool(match.get("existingExtraShift"))) if preserve_flags else bool(extra_shift_flag)
    conn.execute(
        _UPDATE_CELL_FLAGS_SQL,
        {
            "aid": aid,
            "ae": effective_early,
            "al": effective_late,
            "ex": effective_extra,
            "note": effective_note,
            "email": email,
            "role": role,
        },
    )
    return True


def sync_schedule_cell_flags_from_review(
    write_engine: Engine,
    read_engine: Engine,  # noqa: ARG001 - kept for signature parity; all reads occur inside write tx
    *,
    employee_code: str,
    attendance_date: datetime.date,
    shift_code: str,
    allow_early: bool,
    allow_late: bool,
    extra_shift_flag: bool,
    note: str,
    actor_email: str,
    actor_role: str,
    preserve_note: bool = False,
) -> bool:
    """Sync Sớm/Trễ/PS/note from prelim review modal back to /lich in ONE atomic write tx."""
    role = actor_role.strip().upper()
    if role not in ("HR", "FOUNDER"):
        return False
    with write_engine.begin() as conn:
        return _sync_schedule_cell_flags_in_conn(
            conn,
            employee_code=employee_code,
            attendance_date=attendance_date,
            shift_code=shift_code,
            allow_early=allow_early,
            allow_late=allow_late,
            extra_shift_flag=extra_shift_flag,
            note=note,
            actor_email=actor_email,
            actor_role=actor_role,
            preserve_note=preserve_note,
        )


def record_attendance_decision_and_sync(
    write_engine: Engine,
    *,
    employee_code: str,
    attendance_date: datetime.date,
    shift_code: str,
    expected_rev: int | None,
    allow_early: bool,
    allow_late: bool,
    extra_shift: bool,
    note: str,
    actor_email: str,
    actor_role: str,
    auto_approve: bool = False,
    preserve_note: bool = False,
    preserve_flags: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Record (and optionally approve) a prelim decision and sync /lich flags in ONE tx."""
    record_sql = text(
        """
        SELECT * FROM hr."fnRecordAttendanceDecision"(
            CAST(:employee_code AS VARCHAR),
            CAST(:attendance_date AS DATE),
            CAST(:shift_code AS VARCHAR),
            CAST(:expected_rev AS INTEGER),
            CAST(:allow_early AS BOOLEAN),
            CAST(:allow_late AS BOOLEAN),
            CAST(:extra_shift AS BOOLEAN),
            CAST(:note AS TEXT),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    approve_sql = text(
        """
        SELECT * FROM hr."fnApproveAttendanceDecision"(
            CAST(:decision_id AS BIGINT),
            CAST(:action AS VARCHAR),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            record_sql,
            {
                "employee_code": employee_code.strip().upper(),
                "attendance_date": attendance_date,
                "shift_code": shift_code.strip(),
                "expected_rev": expected_rev,
                "allow_early": bool(allow_early),
                "allow_late": bool(allow_late),
                "extra_shift": bool(extra_shift),
                "note": note.strip(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        saved = dict(row)
        if auto_approve:
            conn.execute(
                approve_sql,
                {
                    "decision_id": int(saved["decisionId"]),
                    "action": "APPROVE",
                    "actor_email": actor_email.strip(),
                    "actor_role": actor_role.strip().upper(),
                },
            )
        # Wrap /lich flag sync in a SAVEPOINT so a locked schedule version/day
        # never rolls back a valid prelim review decision save.
        synced = False
        try:
            with conn.begin_nested():
                synced = _sync_schedule_cell_flags_in_conn(
                    conn,
                    employee_code=employee_code,
                    attendance_date=attendance_date,
                    shift_code=shift_code,
                    allow_early=allow_early,
                    allow_late=allow_late,
                    extra_shift_flag=extra_shift,
                    note=note,
                    actor_email=actor_email,
                    actor_role=actor_role,
                    preserve_note=preserve_note,
                    preserve_flags=preserve_flags,
                )
        except DBAPIError:
            synced = False
        return saved, synced


def is_schedule_day_locked(
    engine: Engine,
    *,
    branch_code: str,
    attendance_date: datetime.date,
) -> bool:
    """Read-only check whether (branch_code, attendance_date) is currently HR-locked."""
    with engine.connect() as conn:
        return bool(
            conn.execute(
                text(
                    'SELECT "isLocked" FROM hr."vwScheduleDayLocks" '
                    'WHERE "branchCode" = :bc AND "attendanceDate" = :ad LIMIT 1'
                ),
                {"bc": branch_code.strip().upper(), "ad": attendance_date},
            ).scalar()
            or False
        )


def check_schedule_day_lock_status(
    engine: Engine,
    *,
    branch_codes: Sequence[str],
    attendance_date: datetime.date,
) -> list[dict[str, Any]]:
    """Read-only pre-lock verification via hr.\"fnCheckScheduleDayLockStatus\"."""
    clean_bcs = [str(b).strip().upper() for b in branch_codes if str(b).strip()]
    if not clean_bcs:
        return []
    out: list[dict[str, Any]] = []
    with engine.connect() as conn:
        for bc in clean_bcs:
            row = conn.execute(
                text(
                    'SELECT * FROM hr."fnCheckScheduleDayLockStatus"(CAST(:bc AS VARCHAR), CAST(:ad AS DATE))'
                ),
                {"bc": bc, "ad": attendance_date},
            ).mappings().first()
            if row:
                out.append(dict(row))
    return out


def record_schedule_day_lock_audit(
    write_engine: Engine,
    *,
    branch_code: str,
    attendance_date: datetime.date,
    action_code: str,
    reason: str = "",
    mita_count: int = 0,
    approved_count: int = 0,
    actor_email: str,
    actor_role: str,
) -> int:
    """Append immutable day-lock/unlock audit row via hr.\"fnRecordScheduleDayLockAudit\"."""
    with write_engine.begin() as conn:
        aid = conn.execute(
            text(
                """
                SELECT hr."fnRecordScheduleDayLockAudit"(
                    CAST(:bc AS VARCHAR),
                    CAST(:ad AS DATE),
                    CAST(:act AS VARCHAR),
                    CAST(:reason AS TEXT),
                    CAST(:mc AS INTEGER),
                    CAST(:ac AS INTEGER),
                    CAST(:email AS VARCHAR),
                    CAST(:role AS VARCHAR)
                )
                """
            ),
            {
                "bc": branch_code.strip().upper(),
                "ad": attendance_date,
                "act": action_code.strip().upper(),
                "reason": reason.strip(),
                "mc": int(mita_count),
                "ac": int(approved_count),
                "email": actor_email.strip(),
                "role": actor_role.strip().upper(),
            },
        ).scalar_one()
        return int(aid)


def toggle_schedule_day_lock(
    write_engine: Engine,
    *,
    branch_code: str,
    attendance_date: datetime.date,
    lock: bool,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Lock or unlock a single branch day after HR verification via hr.\"fnToggleScheduleDayLock\"."""
    sql = text(
        """
        SELECT * FROM hr."fnToggleScheduleDayLock"(
            CAST(:branch_code AS VARCHAR),
            CAST(:attendance_date AS DATE),
            CAST(:lock AS BOOLEAN),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "branch_code": branch_code.strip().upper(),
                "attendance_date": attendance_date,
                "lock": bool(lock),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def clone_schedule_week(
    write_engine: Engine,
    *,
    source_version_id: int,
    target_period_start: datetime.date,
    copy_suffixes: bool = False,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Clone 1 week of a DRAFT/PUBLISHED schedule into target Monday as new DRAFT via hr.\"fnCloneScheduleWeek\"."""
    sql = text(
        """
        SELECT * FROM hr."fnCloneScheduleWeek"(
            CAST(:source_version_id AS BIGINT),
            CAST(:target_period_start AS DATE),
            CAST(:copy_suffixes AS BOOLEAN),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "source_version_id": int(source_version_id),
                "target_period_start": target_period_start,
                "copy_suffixes": bool(copy_suffixes),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def toggle_schedule_day_lock_all(
    write_engine: Engine,
    *,
    branch_codes: Sequence[str],
    attendance_date: datetime.date,
    lock: bool,
    actor_email: str,
    actor_role: str,
) -> list[dict[str, Any]]:
    """Lock or unlock a single day across all branches atomically via hr.\"fnToggleScheduleDayLock\"."""
    sql = text(
        """
        SELECT * FROM hr."fnToggleScheduleDayLock"(
            CAST(:branch_code AS VARCHAR),
            CAST(:attendance_date AS DATE),
            CAST(:lock AS BOOLEAN),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    results: list[dict[str, Any]] = []
    with write_engine.begin() as conn:
        for bc in branch_codes:
            row = conn.execute(
                sql,
                {
                    "branch_code": str(bc).strip().upper(),
                    "attendance_date": attendance_date,
                    "lock": bool(lock),
                    "actor_email": actor_email.strip(),
                    "actor_role": actor_role.strip().upper(),
                },
            ).mappings().one()
            results.append(dict(row))
    return results


def fetch_week_version_ids(engine: Engine, period_start: datetime.date) -> list[int]:
    """Return latest versionId per branch (CN1..CN4) for a given Monday from hr.\"vwScheduleVersions\"."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT ON ("branchCode") "versionId"
                FROM hr."vwScheduleVersions"
                WHERE "periodStart" = :ps
                ORDER BY "branchCode" ASC, "versionId" DESC
                """
            ),
            {"ps": period_start},
        ).fetchall()
    return [int(r[0]) for r in rows]


def clone_schedule_week_all(
    write_engine: Engine,
    *,
    source_version_ids: Sequence[int],
    target_period_start: datetime.date,
    copy_suffixes: bool = False,
    schedule_group: str = "ALL",
    actor_email: str,
    actor_role: str,
) -> dict[str, int]:
    """Clone all provided branch versions for 1 week (scoped to schedule_group); skips already-populated branches."""
    sql = text(
        """
        SELECT * FROM hr."fnCloneScheduleWeek"(
            CAST(:source_version_id AS BIGINT),
            CAST(:target_period_start AS DATE),
            CAST(:copy_suffixes AS BOOLEAN),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR),
            CAST(:schedule_group AS VARCHAR)
        )
        """
    )
    grp = schedule_group.strip().upper() or "ALL"
    cloned = skipped = warnings = branches_ok = branches_skipped = 0
    for vid in source_version_ids:
        try:
            with write_engine.begin() as conn:
                row = conn.execute(
                    sql,
                    {
                        "source_version_id": int(vid),
                        "target_period_start": target_period_start,
                        "copy_suffixes": bool(copy_suffixes),
                        "actor_email": actor_email.strip(),
                        "actor_role": actor_role.strip().upper(),
                        "schedule_group": grp,
                    },
                ).mappings().one()
            cloned += int(row["clonedCount"])
            skipped += int(row["skippedCount"])
            warnings += int(row["restWarnings"])
            branches_ok += 1
        except Exception:
            branches_skipped += 1
    return {
        "clonedCount": cloned,
        "skippedCount": skipped,
        "restWarnings": warnings,
        "branchesCloned": branches_ok,
        "branchesSkipped": branches_skipped,
    }


def fetch_schedule_rules_page(engine: Engine) -> dict[str, Any]:
    """Read-only data for /lich/nguyen-tac strictly from vw* views."""
    with engine.connect() as conn:
        versions = [
            dict(r)
            for r in conn.execute(
                text('SELECT * FROM hr."vwScheduleVersions" ORDER BY "periodStart" DESC, "branchCode" ASC')
            ).mappings().all()
        ]
        staffing_rules = [
            dict(r)
            for r in conn.execute(
                text('SELECT * FROM hr."vwStaffingRules" ORDER BY "branchCode" ASC, "deptCode" ASC')
            ).mappings().all()
        ]
        rotation_patterns = [
            dict(r)
            for r in conn.execute(
                text('SELECT * FROM hr."vwRotationPatternOptions" ORDER BY "branchCode" ASC, "patternCode" ASC')
            ).mappings().all()
        ]
        rotation_modes = [
            dict(r)
            for r in conn.execute(
                text(
                    'SELECT * FROM hr."vwBranchShiftRotationModes" '
                    'ORDER BY "branchCode" ASC, "scheduleGroup" ASC, "startLocal" ASC, "shiftCode" ASC'
                )
            ).mappings().all()
        ]
    return {
        "versions": versions,
        "staffing_rules": staffing_rules,
        "rotation_patterns": rotation_patterns,
        "rotation_modes": rotation_modes,
    }


def transition_schedule_approval(
    write_engine: Engine,
    *,
    version_id: int,
    schedule_group: str = "KHO_HANG",
    action: str,
    reason: str = "",
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Transition weekly group approval status via hr.\"fnTransitionScheduleGroupApproval\"."""
    sg = str(schedule_group or "").strip().upper()
    if sg not in ("KHO_HANG", "BAN_HANG"):
        raise ValueError(f"Nhóm lịch không hợp lệ: {schedule_group}")
    sql = text(
        """
        SELECT * FROM hr."fnTransitionScheduleGroupApproval"(
            CAST(:version_id AS BIGINT),
            CAST(:schedule_group AS VARCHAR),
            CAST(:action AS VARCHAR),
            CAST(:reason AS TEXT),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "version_id": int(version_id),
                "schedule_group": sg,
                "action": action.strip().upper(),
                "reason": reason.strip(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def transition_schedule_group_batch(
    write_engine: Engine,
    *,
    version_ids: Sequence[int],
    schedule_group: str,
    action: str,
    reason: str = "",
    actor_email: str,
    actor_role: str,
) -> list[dict[str, Any]]:
    """Atomically transition multiple branches for ONE scheduleGroup via hr.\"fnTransitionScheduleGroupBatch\"."""
    sg = str(schedule_group or "").strip().upper()
    if sg not in ("KHO_HANG", "BAN_HANG"):
        raise ValueError(f"Nhóm lịch không hợp lệ: {schedule_group}")
    clean_ids = sorted({int(v) for v in version_ids if int(v) > 0})
    if not clean_ids:
        return []
    sql = text(
        """
        SELECT * FROM hr."fnTransitionScheduleGroupBatch"(
            CAST(:version_ids AS BIGINT[]),
            CAST(:schedule_group AS VARCHAR),
            CAST(:action AS VARCHAR),
            CAST(:reason AS TEXT),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        rows = conn.execute(
            sql,
            {
                "version_ids": clean_ids,
                "schedule_group": sg,
                "action": action.strip().upper(),
                "reason": reason.strip(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().all()
        return [dict(r) for r in rows]


def fetch_mita_unmapped_employees(engine: Engine) -> list[dict[str, Any]]:
    """Read active MITA employees missing preferred schedule alias via hr.\"vwMitaUnmappedEmployees\"."""
    sql = text(
        """
        SELECT "issueType", "employeeCode", "deviceEmployeeCode", "displayName",
               "branchCode", "deptName", "punchCount30d", "lastPunchDate", "aliasCount"
        FROM hr."vwMitaUnmappedEmployees"
        ORDER BY "lastPunchDate" DESC NULLS LAST, "punchCount30d" DESC, "employeeCode" ASC
        """
    )
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql).mappings().all()]


def upsert_employee_preferred_alias(
    write_engine: Engine,
    *,
    employee_code: str,
    display_name: str,
    alias_raw: str,
    branch_code: str,
    dept_name: str,
    device_code: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Create new employee OR enrich existing MITA employee + set preferred alias."""
    sql = text(
        """
        SELECT * FROM hr."fnUpsertEmployeePreferredAlias"(
            CAST(:code AS VARCHAR), CAST(:name AS TEXT), CAST(:alias AS TEXT),
            CAST(:bc AS VARCHAR), CAST(:dept AS TEXT), CAST(:dev AS VARCHAR),
            CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return dict(conn.execute(sql, {
            "code": employee_code.strip().upper(),
            "name": display_name.strip(),
            "alias": alias_raw.strip(),
            "bc": branch_code.strip().upper(),
            "dept": dept_name.strip(),
            "dev": device_code.strip(),
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).mappings().one())


def create_employee_with_alias(
    write_engine: Engine,
    *,
    employee_code: str,
    display_name: str,
    alias_raw: str,
    branch_code: str,
    dept_name: str,
    device_code: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Atomically create a new employee + preferred schedule alias via hr.\"fnCreateEmployeeWithAlias\"."""
    sql = text(
        """
        SELECT * FROM hr."fnCreateEmployeeWithAlias"(
            CAST(:code AS VARCHAR), CAST(:name AS TEXT), CAST(:alias AS TEXT),
            CAST(:bc AS VARCHAR), CAST(:dept AS TEXT), CAST(:dev AS VARCHAR),
            CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return dict(conn.execute(sql, {
            "code": employee_code.strip().upper(),
            "name": display_name.strip(),
            "alias": alias_raw.strip(),
            "bc": branch_code.strip().upper(),
            "dept": dept_name.strip(),
            "dev": device_code.strip(),
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).mappings().one())


def fetch_shift_expected_punches(
    engine: Engine, shift_code: str, *, attendance_date: datetime.date | None = None
) -> int | None:
    """Read expectedPunches for a shift from hr.\"vwShiftEffectiveHistory\"."""
    sc = (shift_code or "").strip()
    if not sc:
        return None
    with engine.connect() as conn:
        val = conn.execute(
            text(
                """
                SELECT "expectedPunches"
                FROM hr."vwShiftEffectiveHistory"
                WHERE hr."fnShiftKey"("shiftCode"::text) = hr."fnShiftKey"(:sc)
                  AND "effectiveStatus" = 'ACTIVE'
                  AND "effectivePeriod" IS NOT NULL
                  AND (CAST(:ad AS DATE) IS NULL OR "effectivePeriod" @> CAST(:ad AS DATE))
                ORDER BY "versionNo" DESC, "templateId" DESC
                LIMIT 1
                """
            ),
            {"sc": sc, "ad": attendance_date},
        ).scalar_one_or_none()
    return int(val) if val is not None else None


def fetch_shift_target_headcounts(engine: Engine) -> dict[tuple[str, str], int]:
    """Read configured targetHeadcount per (BRANCH_CODE, SHIFT_CODE_UPPER) via hr.\"vwShiftTargetHeadcounts\"."""
    sql = text(
        """
        SELECT UPPER("branchCode") AS bc, UPPER("shiftCode") AS sc, "targetHeadcount"
        FROM hr."vwShiftTargetHeadcounts"
        WHERE "targetHeadcount" IS NOT NULL
        """
    )
    with engine.connect() as conn:
        return {
            (str(r[0]), str(r[1])): int(r[2])
            for r in conn.execute(sql).all()
            if r[2] is not None
        }


def set_shift_target_headcount(
    write_engine: Engine,
    *,
    branch_code: str,
    shift_code: str,
    target_headcount: int | None,
    actor_email: str,
    actor_role: str,
) -> int | None:
    sql = text(
        """
        SELECT hr."fnSetShiftTargetHeadcount"(
            CAST(:bc AS VARCHAR), CAST(:sc AS VARCHAR),
            CAST(:th AS INTEGER), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        val = conn.execute(sql, {
            "bc": branch_code.strip().upper(),
            "sc": shift_code.strip().upper(),
            "th": target_headcount,
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).scalar()
        return int(val) if val is not None else None


def fetch_substitute_candidates(
    engine: Engine,
    *,
    shift_code: str,
    attendance_date: datetime.date,
    branch_code: str,
    limit: int = 6,
) -> list[dict[str, Any]]:
    """Rank best-fit substitute employees (non-overlapping, same CN, free day, low weekly hours)."""
    bc = branch_code.strip().upper()
    sc = shift_code.strip().upper()
    week_start = attendance_date - datetime.timedelta(days=attendance_date.weekday())
    week_end = week_start + datetime.timedelta(days=6)

    def _to_min(val: Any) -> int | None:
        if val is None:
            return None
        if isinstance(val, datetime.time):
            return val.hour * 60 + val.minute
        parts = str(val).strip().split(":")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]) * 60 + int(parts[1])
        return None

    sql_shift = text(
        """
        SELECT "startLocal", "endLocal", "scheduleGroup"
        FROM hr."vwShiftTargetHeadcounts"
        WHERE UPPER("branchCode") = :bc AND UPPER("shiftCode") = :sc
        LIMIT 1
        """
    )
    sql_emps = text(
        """
        SELECT DISTINCT ON (UPPER("employeeCode"))
            UPPER("employeeCode") AS "employeeCode",
            "displayName",
            "aliasRaw",
            COALESCE(NULLIF(UPPER("employeeBranchCode"), ''), NULLIF(UPPER("branchCode"), ''), '?') AS "branchCode",
            "isPreferredDisplay"
        FROM hr."vwEmployeeAliases"
        WHERE "isActiveToday" = TRUE
          AND UPPER("employeeCode") <> '99999'
        ORDER BY UPPER("employeeCode"), "isPreferredDisplay" DESC, "aliasId" DESC
        """
    )
    sql_week = text(
        """
        SELECT UPPER("employeeCode") AS "employeeCode", "attendanceDate",
               "shiftStartLocal", "shiftEndLocal", UPPER("shiftCode") AS "shiftCode"
        FROM hr."vwScheduleMatrix"
        WHERE "attendanceDate" BETWEEN CAST(:w_start AS DATE) AND CAST(:w_end AS DATE)
        """
    )
    with engine.connect() as conn:
        t_row = conn.execute(sql_shift, {"bc": bc, "sc": sc}).mappings().first()
        emps = [dict(r) for r in conn.execute(sql_emps).mappings().all()]
        week_rows = [dict(r) for r in conn.execute(sql_week, {"w_start": week_start, "w_end": week_end}).mappings().all()]

    target_s = _to_min(t_row["startLocal"]) if t_row else None
    target_e = _to_min(t_row["endLocal"]) if t_row else None
    if target_s is not None and target_e is not None and target_e <= target_s:
        target_e += 1440

    by_emp_min: dict[str, int] = {}
    by_emp_day_cnt: dict[str, int] = {}
    conflict_emps: set[str] = set()
    for r in week_rows:
        ec = str(r["employeeCode"])
        s_m = _to_min(r.get("shiftStartLocal"))
        e_m = _to_min(r.get("shiftEndLocal"))
        if s_m is not None and e_m is not None:
            if e_m <= s_m:
                e_m += 1440
            by_emp_min[ec] = by_emp_min.get(ec, 0) + (e_m - s_m)
        if r["attendanceDate"] == attendance_date:
            by_emp_day_cnt[ec] = by_emp_day_cnt.get(ec, 0) + 1
            if str(r.get("shiftCode") or "") == sc:
                conflict_emps.add(ec)
            elif target_s is not None and target_e is not None and s_m is not None and e_m is not None:
                if s_m < target_e and target_s < e_m:
                    conflict_emps.add(ec)

    ranked: list[tuple[int, float, dict[str, Any]]] = []
    for e in emps:
        ec = str(e["employeeCode"])
        if ec in conflict_emps:
            continue
        wk_hours = round(by_emp_min.get(ec, 0) / 60.0, 1)
        day_cnt = by_emp_day_cnt.get(ec, 0)
        same_cn = (bc != "" and str(e["branchCode"]).upper() == bc)
        score = 0
        reasons: list[str] = []
        if same_cn:
            score += 40
            reasons.append("Cùng CN")
        if day_cnt == 0:
            score += 35
            reasons.append("Rảnh cả ngày")
        else:
            score += 5
            reasons.append(f"Đã có {day_cnt} ca")
        if wk_hours <= 40.0:
            score += 25
        elif wk_hours <= 48.0:
            score += 10
        else:
            score -= 20
        reasons.append(f"{wk_hours:g}h/tuần")
        ranked.append((score, wk_hours, {
            "employeeCode": ec,
            "aliasRaw": str(e["aliasRaw"] or e["displayName"] or ec),
            "displayName": str(e["displayName"] or ec),
            "branchCode": str(e["branchCode"] or "?"),
            "isPreferredDisplay": bool(e.get("isPreferredDisplay")),
            "isSelected": False,
            "subScore": score,
            "subReasons": " · ".join(reasons),
            "weekHours": wk_hours,
        }))
    ranked.sort(key=lambda t: (-t[0], t[1], t[2]["aliasRaw"]))
    return [t[2] for t in ranked[:max(1, min(limit, 12))]]


def fetch_employee_week_snapshot(
    engine: Engine,
    *,
    employee_code: str,
    week_start: datetime.date,
    focus_date: datetime.date | None = None,
) -> dict[str, Any] | None:
    """Return full 7-day schedule + focus date + latest unlocked month summary + MITA punches."""
    code = employee_code.strip().upper()
    week_end = week_start + datetime.timedelta(days=6)
    fd = focus_date if (focus_date and week_start <= focus_date <= week_end) else week_start
    sql_sched = text(
        """
        SELECT
            m."assignmentId", m."attendanceDate", m."branchCode", m."shiftCode",
            m."shiftStartLocal", m."shiftEndLocal", m."employeeCode",
            m."displayName", m."employeeNickName", m."cellSuffix",
            m."scheduleGroup", m."allowEarly", m."allowLate", m."extraShiftFlag", m."note",
            COALESCE(ov."overlapCount", 0) AS "overlapCount",
            ov."overlapSummary"
        FROM hr."vwScheduleMatrix" m
        LEFT JOIN hr."vwScheduleOverlapWarnings" ov ON ov."assignmentId" = m."assignmentId"
        WHERE UPPER(m."employeeCode") = :code
          AND m."attendanceDate" BETWEEN CAST(:d_from AS DATE) AND CAST(:d_to AS DATE)
        ORDER BY m."attendanceDate" ASC, m."shiftStartLocal" ASC, m."shiftCode" ASC
        """
    )
    sql_punch = text(
        """
        SELECT "attendanceDate", "shiftCode", "punch1", "punch2", "totalWorkingMin", "lateInMin", "punchStatusFlag"
        FROM hr."vwPrelimReview"
        WHERE UPPER("employeeCode") = :code
          AND "attendanceDate" BETWEEN CAST(:d_from AS DATE) AND CAST(:d_to AS DATE)
        ORDER BY "attendanceDate" ASC, "shiftCode" ASC
        """
    )
    sql_month_punch = text(
        """
        SELECT "attendanceDate", "shiftCode", "punch1", "punch2", "totalWorkingMin", "lateInMin", "punchStatusFlag"
        FROM hr."vwPrelimReview"
        WHERE UPPER("employeeCode") = :code
          AND "attendanceDate" BETWEEN CAST(:m_from AS DATE) AND CAST(:m_to AS DATE)
        ORDER BY "attendanceDate" ASC, "shiftCode" ASC
        """
    )
    sql_locks = text(
        """
        SELECT "branchCode", "attendanceDate", "isLocked"
        FROM hr."vwScheduleDayLocks"
        WHERE "attendanceDate" BETWEEN CAST(:d_from AS DATE) AND CAST(:d_to AS DATE)
        """
    )
    sql_open_month = text(
        """
        SELECT "periodMonth", "periodStatus"
        FROM hr."vwPayrollPeriodStatus"
        WHERE "periodStatus" <> 'LOCKED'
        ORDER BY "periodMonth" DESC
        LIMIT 1
        """
    )
    sql_month = text(
        """
        SELECT "attendanceDate", "branchCode", "shiftStartLocal", "shiftEndLocal"
        FROM hr."vwScheduleMatrix"
        WHERE UPPER("employeeCode") = :code
          AND "attendanceDate" BETWEEN CAST(:m_from AS DATE) AND CAST(:m_to AS DATE)
        ORDER BY "attendanceDate" ASC
        """
    )
    with engine.connect() as conn:
        sched_rows = [dict(r) for r in conn.execute(sql_sched, {"code": code, "d_from": week_start, "d_to": week_end}).mappings().all()]
        punch_rows = [dict(r) for r in conn.execute(sql_punch, {"code": code, "d_from": week_start, "d_to": week_end}).mappings().all()]
        lock_rows = [dict(r) for r in conn.execute(sql_locks, {"d_from": week_start, "d_to": week_end}).mappings().all()]
        open_p = conn.execute(sql_open_month).mappings().first()
        if open_p and open_p.get("periodMonth"):
            m_start = open_p["periodMonth"]
            m_status = str(open_p.get("periodStatus") or "OPEN")
        else:
            m_start = fd.replace(day=1)
            m_status = "OPEN"
        next_m = (m_start.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        m_end = next_m - datetime.timedelta(days=1)
        month_rows = [dict(r) for r in conn.execute(sql_month, {"code": code, "m_from": m_start, "m_to": m_end}).mappings().all()]
        month_punch_rows = [dict(r) for r in conn.execute(sql_month_punch, {"code": code, "m_from": m_start, "m_to": m_end}).mappings().all()]
    if not sched_rows and not punch_rows:
        return None

    def _to_min(val: Any) -> int | None:
        if val is None:
            return None
        if isinstance(val, datetime.time):
            return val.hour * 60 + val.minute
        s = str(val).strip()
        parts = s.split(":")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]) * 60 + int(parts[1])
        return None

    def _fmt_hhmm(val: Any) -> str:
        if val is None:
            return ""
        if isinstance(val, datetime.time):
            return val.strftime("%H:%M")
        return str(val)[:5]

    day_labels = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]
    by_day: dict[datetime.date, list[dict[str, Any]]] = {}
    punch_by_day: dict[datetime.date, list[dict[str, Any]]] = {}
    branches: set[str] = set()
    groups: set[str] = set()
    warnings: list[str] = []
    notes: list[str] = []
    total_min = 0

    for r in sched_rows:
        d = r["attendanceDate"]
        by_day.setdefault(d, []).append(r)
        if r.get("branchCode"):
            branches.add(str(r["branchCode"]))
        if r.get("scheduleGroup"):
            _g_lbl = {
                "KHO_HANG": "Kho Hàng",
                "BAN_HANG": "Bán Hàng",
                "UNSCHEDULED": "Chưa xếp lịch",
            }.get(str(r["scheduleGroup"]).strip().upper(), str(r["scheduleGroup"]))
            groups.add(_g_lbl)
        s_m = _to_min(r.get("shiftStartLocal"))
        e_m = _to_min(r.get("shiftEndLocal"))
        if s_m is not None and e_m is not None:
            dur = e_m - s_m
            if dur <= 0:
                dur += 1440
            total_min += dur
        if int(r.get("overlapCount") or 0) > 0 and r.get("overlapSummary"):
            dlbl = day_labels[d.weekday()]
            msg_w = f"{dlbl} ({d.strftime('%d/%m')}): Trùng {r['overlapSummary']}"
            if msg_w not in warnings:
                warnings.append(msg_w)
        if r.get("note"):
            dlbl = day_labels[d.weekday()]
            notes.append(f"{dlbl}: {r['note']}")

    for p in punch_rows:
        punch_by_day.setdefault(p["attendanceDate"], []).append(p)

    def _punch_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
        tot_min = 0
        days_seen: set[datetime.date] = set()
        t5 = t15 = t30 = t45 = 0
        for pr in rows:
            days_seen.add(pr["attendanceDate"])
            raw_wmin = pr.get("totalWorkingMin")
            if raw_wmin is not None:
                wmin = int(raw_wmin)
            else:
                wmin = 0
                pm1 = _to_min(pr.get("punch1"))
                pm2 = _to_min(pr.get("punch2"))
                if pm1 is not None and pm2 is not None:
                    span = pm2 - pm1
                    if span < 0:
                        span += 1440
                    wmin = span
            if wmin > 0:
                tot_min += wmin
            late = int(pr.get("lateInMin") or 0)
            if late >= 45:
                t45 += 1
            elif late > 30:
                t30 += 1
            elif late > 15:
                t15 += 1
            elif late >= 5:
                t5 += 1
        return {
            "count": len(rows),
            "days": len(days_seen),
            "hours": round(tot_min / 60.0, 1),
            "late": {
                "t5": t5,
                "t15": t15,
                "t30": t30,
                "t45": t45,
                "total": t5 + t15 + t30 + t45,
            },
        }

    def _late_tag(late_val: int) -> str:
        if late_val >= 45:
            return f"Trễ {late_val}p (≥45p)"
        if late_val > 30:
            return f"Trễ {late_val}p (>30p)"
        if late_val > 15:
            return f"Trễ {late_val}p (>15p)"
        if late_val >= 5:
            return f"Trễ {late_val}p (5–15p)"
        return ""

    week_actual = _punch_metrics(punch_rows)
    month_actual = _punch_metrics(month_punch_rows)

    lock_map: dict[tuple[str, datetime.date], bool] = {
        (str(lr.get("branchCode") or "").upper(), lr["attendanceDate"]): bool(lr.get("isLocked"))
        for lr in lock_rows
    }
    days_out: list[dict[str, Any]] = []
    off_labels: list[str] = []
    for i in range(7):
        d = week_start + datetime.timedelta(days=i)
        items = by_day.get(d, [])
        punches = punch_by_day.get(d, [])
        has_warn = any(int(x.get("overlapCount") or 0) > 0 for x in items)
        has_early = any(bool(x.get("allowEarly")) for x in items)
        has_late = any(bool(x.get("allowLate")) for x in items)
        has_ps = any(bool(x.get("extraShiftFlag")) for x in items)
        has_note = any(bool(x.get("note")) for x in items)
        if not items:
            off_labels.append(day_labels[i])
            short_txt = "OFF"
        elif len(items) == 1:
            sc = str(items[0].get("shiftCode") or "")
            short_txt = sc.split("_")[-1] if "_" in sc else sc
        else:
            short_txt = f"{len(items)} ca"
        tip_lines = [
            f"• {str(x['branchCode'])} · {str(x['shiftCode'])} ({_fmt_hhmm(x.get('shiftStartLocal'))}–{_fmt_hhmm(x.get('shiftEndLocal'))})"
            for x in items
        ]
        punch_summary = ""
        punch_status_badge = ""
        punch_late_class = ""
        if punches:
            p0 = punches[0]
            p_flag = str(p0.get("punchStatusFlag") or "")
            p1 = str(p0.get("punch1") or "")[:5]
            p2 = str(p0.get("punch2") or "")[:5]
            punch_summary = f"{p1}–{p2} ({p_flag})" if (p1 or p2) else p_flag
            max_late = max(int(px.get("lateInMin") or 0) for px in punches)
            if max_late >= 45:
                punch_status_badge = f"Trễ {max_late}p (≥45p)"
                punch_late_class = "is-l45"
            elif max_late > 30:
                punch_status_badge = f"Trễ {max_late}p (>30p)"
                punch_late_class = "is-l30"
            elif max_late > 15:
                punch_status_badge = f"Trễ {max_late}p (>15p)"
                punch_late_class = "is-l15"
            elif max_late >= 5:
                punch_status_badge = f"Trễ {max_late}p (5–15p)"
                punch_late_class = "is-l5"
            else:
                punch_status_badge = "✓ Đúng giờ"
                punch_late_class = "is-ok"
        day_min = 0
        for x in items:
            ds_m = _to_min(x.get("shiftStartLocal"))
            de_m = _to_min(x.get("shiftEndLocal"))
            if ds_m is not None and de_m is not None:
                ddur = de_m - ds_m
                if ddur <= 0:
                    ddur += 1440
                day_min += ddur
        day_branches = sorted({str(x.get("branchCode") or "") for x in items if x.get("branchCode")})
        day_is_locked = bool(day_branches) and all(lock_map.get((bc.upper(), d), False) for bc in day_branches)
        days_out.append({
            "label": day_labels[i],
            "dateStr": d.strftime("%d/%m"),
            "dateIso": d.isoformat(),
            "fullDateLabel": f"{day_labels[i]} {d.strftime('%d/%m/%Y')}",
            "shortTxt": short_txt,
            "dayHours": round(day_min / 60.0, 1) if day_is_locked else None,
            "isLocked": day_is_locked,
            "hasActual": len(punches) > 0,
            "punchStatusBadge": punch_status_badge,
            "punchLateClass": punch_late_class,
            "isOff": len(items) == 0,
            "isFocus": d == fd,
            "isMulti": len(items) > 1,
            "hasWarn": has_warn,
            "hasEarly": has_early,
            "hasLate": has_late,
            "hasPs": has_ps,
            "hasNote": has_note,
            "branchCodes": sorted({str(x.get("branchCode") or "") for x in items}),
            "detail": "\n".join(tip_lines),
            "punchSummary": punch_summary,
        })

    focus_items = by_day.get(fd, [])
    focus_min = 0
    for x in focus_items:
        fs_m = _to_min(x.get("shiftStartLocal"))
        fe_m = _to_min(x.get("shiftEndLocal"))
        if fs_m is not None and fe_m is not None:
            fdur = fe_m - fs_m
            if fdur <= 0:
                fdur += 1440
            focus_min += fdur
    focus_shifts = [
        f"{str(x['shiftCode'])} ({_fmt_hhmm(x.get('shiftStartLocal'))}–{_fmt_hhmm(x.get('shiftEndLocal'))})"
        for x in focus_items
    ]
    month_min = 0
    month_days: set[datetime.date] = set()
    month_branches: set[str] = set()
    for mr in month_rows:
        month_days.add(mr["attendanceDate"])
        if mr.get("branchCode"):
            month_branches.add(str(mr["branchCode"]))
        ms_m = _to_min(mr.get("shiftStartLocal"))
        me_m = _to_min(mr.get("shiftEndLocal"))
        if ms_m is not None and me_m is not None:
            mdur = me_m - ms_m
            if mdur <= 0:
                mdur += 1440
            month_min += mdur

    focus_branches = sorted({str(x.get("branchCode") or "") for x in focus_items if x.get("branchCode")})
    focus_is_locked = bool(focus_branches) and all(lock_map.get((bc.upper(), fd), False) for bc in focus_branches)
    focus_day_entry = next((x for x in days_out if x.get("isFocus")), None)
    focus_actual_txt = str(focus_day_entry.get("punchSummary") or "") if focus_day_entry else ""
    focus_status_badge = str(focus_day_entry.get("punchStatusBadge") or "") if focus_day_entry else ""
    focus_late_class = str(focus_day_entry.get("punchLateClass") or "") if focus_day_entry else ""
    first = sched_rows[0] if sched_rows else punch_rows[0]
    total_hours = round(total_min / 60.0, 1)
    return {
        "employeeCode": code,
        "displayName": str(first.get("displayName") or code),
        "nickName": str(first.get("employeeNickName") or first.get("displayName") or code),
        "focusDateLabel": f"{day_labels[fd.weekday()]} {fd.strftime('%d/%m/%Y')}",
        "focusDateIso": fd.isoformat(),
        "weekStartIso": week_start.isoformat(),
        "weekEndIso": week_end.isoformat(),
        "focusIsLocked": focus_is_locked,
        "focusHours": round(focus_min / 60.0, 1) if focus_is_locked else None,
        "focusActual": focus_actual_txt,
        "focusStatusBadge": focus_status_badge,
        "focusLateClass": focus_late_class,
        "focusShifts": focus_shifts,
        "weekStartStr": week_start.strftime("%d/%m"),
        "weekEndStr": week_end.strftime("%d/%m/%Y"),
        "totalShifts": len(sched_rows),
        "totalHours": total_hours,
        "isOverHours": total_hours > 48.0,
        "workDays": 7 - len(off_labels),
        "offDays": off_labels,
        "branches": sorted(branches),
        "isMultiBranch": len(branches) > 1,
        "groups": sorted(groups),
        "weekActual": week_actual,
        "month": {
            "label": f"Tháng {m_start.month:02d}/{m_start.year}",
            "status": m_status,
            "totalShifts": len(month_rows),
            "workDays": len(month_days),
            "totalHours": round(month_min / 60.0, 1),
            "branches": sorted(month_branches),
            "actual": month_actual,
        },
        "days": days_out,
        "warnings": warnings[:4],
        "notes": notes[:3],
        "punches": [
            {"label": d["label"], "dateStr": d["dateStr"], "summary": d["punchSummary"]}
            for d in days_out
            if d["punchSummary"]
        ][:4],
    }


def fetch_unresolved_schedule_employees(
    engine: Engine,
    *,
    branch_code: str | None = None,
    schedule_group: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Read PENDING unresolved Excel schedule names via hr.\"vwSchedUnresolvedEmployees\"."""
    clauses: list[str] = []
    params: dict[str, Any] = {"lim": max(1, min(int(limit), 200))}
    if branch_code:
        clauses.append('UPPER(u."branchCode") = :bc')
        params["bc"] = branch_code.strip().upper()
    if schedule_group:
        clauses.append("COALESCE(st.\"scheduleGroup\", 'KHO_HANG') = :grp")
        params["grp"] = schedule_group.strip().upper()
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = text(
        f"""
        SELECT u."unresolvedId", u."batchId", u."versionId", u."branchCode", u."shiftCode",
               u."attendanceDate", u."sourceFile", u."sourceTab", u."rawName", u."lookupKey", u."createdDate"
        FROM hr."vwSchedUnresolvedEmployees" u
        LEFT JOIN hr."vwShiftTargetHeadcounts" st
          ON UPPER(st."branchCode") = UPPER(u."branchCode")
         AND REPLACE(UPPER(st."shiftCode"), 'Đ', 'D') = REPLACE(UPPER(u."shiftCode"), 'Đ', 'D')
        {where_sql}
        ORDER BY u."attendanceDate" ASC, u."branchCode" ASC, u."shiftCode" ASC, u."rawName" ASC
        LIMIT :lim
        """
    )
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).mappings().all()]


def fetch_all_employee_aliases(engine: Engine) -> list[dict[str, Any]]:
    """Load active alias mappings from hr.\"vwEmployeeAliases\" for Excel import matching."""
    sql = text(
        """
        SELECT "employeeCode", "displayName", "aliasRaw", "aliasKey", "branchCode", "employeeBranchCode"
        FROM hr."vwEmployeeAliases"
        WHERE "isActiveToday" = TRUE
        """
    )
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql).mappings().all()]


def fetch_existing_schedule_slots(engine: Engine, *, lookback_days: int = 90) -> set[tuple[int, str, str]]:
    """Return existing (versionId, NORM_SHIFT_CODE, YYYY-MM-DD) slots from hr.\"vwScheduleMatrix\"."""
    sql = text(
        """
        SELECT DISTINCT "versionId", UPPER("shiftCode") AS sc, "attendanceDate"
        FROM hr."vwScheduleMatrix"
        WHERE "attendanceDate" >= CURRENT_DATE - CAST(:days AS INTEGER)
        """
    )
    with engine.connect() as conn:
        return {
            (int(r[0]), str(r[1]).replace("Đ", "D").replace("đ", "d").upper(), r[2].isoformat())
            for r in conn.execute(sql, {"days": max(7, min(int(lookback_days), 365))}).all()
        }


def fetch_existing_schedule_emp_keys(
    engine: Engine,
    *,
    lookback_days: int = 90,
) -> set[tuple[int, str, str, str]]:
    """Return existing (versionId, NORM_SHIFT_CODE, YYYY-MM-DD, EMP_CODE_UPPER) keys to block duplicates."""
    sql = text(
        """
        SELECT DISTINCT "versionId", UPPER("shiftCode") AS sc, "attendanceDate", UPPER("employeeCode") AS ec
        FROM hr."vwScheduleMatrix"
        WHERE "attendanceDate" >= CURRENT_DATE - CAST(:days AS INTEGER)
          AND "employeeCode" IS NOT NULL
        """
    )
    with engine.connect() as conn:
        return {
            (int(r[0]), str(r[1]).replace("Đ", "D").replace("đ", "d").upper(), r[2].isoformat(), str(r[3]).upper())
            for r in conn.execute(sql, {"days": max(7, min(int(lookback_days), 365))}).all()
        }


def ensure_schedule_version(
    write_engine: Engine,
    *,
    branch_code: str,
    attendance_date: datetime.date,
    actor_email: str,
    actor_role: str,
) -> int:
    """Return existing or create new 7-day DRAFT coreSchedVersion via hr.\"fnEnsureScheduleVersion\"."""
    sql = text(
        """
        SELECT hr."fnEnsureScheduleVersion"(
            CAST(:bc AS VARCHAR),
            CAST(:adate AS DATE),
            CAST(:email AS VARCHAR),
            CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return int(
            conn.execute(
                sql,
                {
                    "bc": branch_code.strip().upper(),
                    "adate": attendance_date,
                    "email": actor_email.strip(),
                    "role": actor_role.strip().upper(),
                },
            ).scalar_one()
        )


def fetch_schedule_version_id_for_date(
    engine: Engine,
    *,
    branch_code: str,
    attendance_date: datetime.date,
) -> int | None:
    """Resolve the active DRAFT/PUBLISHED versionId covering branch + date via hr.\"vwScheduleGroupApprovals\"."""
    monday = attendance_date - datetime.timedelta(days=attendance_date.weekday())
    sql = text(
        """
        SELECT "versionId"
        FROM hr."vwScheduleGroupApprovals"
        WHERE UPPER("branchCode") = UPPER(:bc)
          AND "periodStart" = CAST(:monday AS DATE)
          AND "versionStatus" IN ('DRAFT', 'PUBLISHED')
        ORDER BY "versionId" DESC
        LIMIT 1
        """
    )
    with engine.connect() as conn:
        row = conn.execute(sql, {"bc": branch_code.strip().upper(), "monday": monday}).scalar()
        return int(row) if row is not None else None


def record_excel_import_batch(
    write_engine: Engine,
    *,
    drive_file_id: str,
    drive_file_name: str,
    drive_md5: str | None,
    import_style: str,
    target_week: int | None,
    target_year: int | None,
    matched_count: int,
    inserted_count: int,
    unresolved_count: int,
    skipped_count: int,
    actor_email: str,
    actor_role: str,
) -> int:
    sql = text(
        """
        SELECT hr."fnRecordExcelImportBatch"(
            CAST(:fid AS VARCHAR), CAST(:fname AS TEXT), CAST(:md5 AS VARCHAR),
            CAST(:style AS VARCHAR), CAST(:wk AS INTEGER), CAST(:yr AS INTEGER),
            CAST(:mc AS INTEGER), CAST(:ic AS INTEGER), CAST(:uc AS INTEGER), CAST(:sc AS INTEGER),
            CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return int(conn.execute(sql, {
            "fid": drive_file_id,
            "fname": drive_file_name,
            "md5": drive_md5 or "",
            "style": import_style.strip().upper(),
            "wk": target_week,
            "yr": target_year,
            "mc": matched_count,
            "ic": inserted_count,
            "uc": unresolved_count,
            "sc": skipped_count,
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).scalar_one())


def upsert_unresolved_schedule_employee(
    write_engine: Engine,
    *,
    batch_id: int | None,
    version_id: int | None,
    branch_code: str,
    shift_code: str,
    attendance_date: datetime.date,
    source_file: str,
    source_tab: str,
    raw_name: str,
    lookup_key: str,
    actor_email: str,
    actor_role: str,
) -> int:
    sql = text(
        """
        SELECT hr."fnUpsertUnresolvedScheduleEmployee"(
            CAST(:bid AS BIGINT), CAST(:vid AS BIGINT), CAST(:bc AS VARCHAR),
            CAST(:sc AS VARCHAR), CAST(:ad AS DATE), CAST(:sf AS TEXT), CAST(:st AS TEXT),
            CAST(:rn AS TEXT), CAST(:lk AS TEXT), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return int(conn.execute(sql, {
            "bid": batch_id,
            "vid": version_id,
            "bc": branch_code.strip().upper(),
            "sc": shift_code.strip().upper(),
            "ad": attendance_date,
            "sf": source_file,
            "st": source_tab,
            "rn": raw_name,
            "lk": lookup_key,
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).scalar_one())


def clear_schedule_version_for_scratch(
    write_engine: Engine,
    *,
    version_id: int,
    actor_email: str,
    actor_role: str,
) -> int:
    sql = text(
        """
        SELECT hr."fnClearScheduleVersionForScratch"(
            CAST(:vid AS BIGINT), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return int(conn.execute(sql, {
            "vid": int(version_id),
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).scalar_one())


def clear_pending_unresolved_for_version(
    write_engine: Engine,
    *,
    version_id: int,
    actor_email: str,
    actor_role: str,
) -> int:
    sql = text(
        """
        SELECT hr."fnClearPendingUnresolvedForVersion"(
            CAST(:vid AS BIGINT), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return int(conn.execute(sql, {
            "vid": int(version_id),
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).scalar_one())


def commit_drive_excel_import_atomic(
    read_engine: Engine,
    write_engine: Engine,
    *,
    drive_file_id: str,
    drive_file_name: str,
    drive_md5: str | None,
    import_style: str,
    target_week: int | None,
    target_year: int | None,
    matched: Sequence[dict[str, Any]],
    unresolved: Sequence[dict[str, Any]],
    actor_email: str,
    actor_role: str,
    normalize_shift_fn: Any,
) -> dict[str, int]:
    """Execute Drive Excel schedule import atomically inside a single DB transaction.

    Prevents REPLACE_SCRATCH / REPLACE_DRAFT from leaving schedules wiped if a later
    insert or batch audit step fails. Individual duplicate-cell DBAPI errors are
    isolated via SAVEPOINTs so the outer transaction stays intact.
    """
    style = import_style.strip().upper()
    actor_e = actor_email.strip()
    actor_r = actor_role.strip().upper()

    # Pre-resolve version IDs outside the write transaction (read-only lookup).
    vid_cache: dict[tuple[str, datetime.date], int | None] = {}

    def _vid_for(branch_code: str, adate: datetime.date) -> int | None:
        key = (branch_code.strip().upper(), adate)
        if key not in vid_cache:
            vid_cache[key] = fetch_schedule_version_id_for_date(
                read_engine, branch_code=key[0], attendance_date=adate
            )
        return vid_cache[key]

    cleared_versions: set[int] = set()
    deleted_scratch = 0
    inserted = 0
    skipped = 0

    with write_engine.begin() as conn:
        # Serialize concurrent imports on every touched versionId across ALL import styles.
        all_touched_vids: set[int] = set()
        for r in matched:
            vid = _vid_for(r["branchCode"], datetime.date.fromisoformat(r["attendanceDate"]))
            if vid is not None:
                all_touched_vids.add(int(vid))
        for vid in sorted(all_touched_vids):
            conn.execute(
                text(
                    'SELECT hr."fnLockScheduleVersionForImport"('
                    'CAST(:vid AS BIGINT), CAST(:role AS VARCHAR))'
                ),
                {"vid": int(vid), "role": actor_r},
            )

        # Read existing slots/keys AFTER acquiring advisory locks on the SAME write tx
        # scoped to all touched versionIds (zero 90-day blind spot, zero replica lag).
        if all_touched_vids:
            touched_rows = conn.execute(
                text(
                    """
                    SELECT DISTINCT "versionId", "shiftCode", "attendanceDate", "employeeCode"
                    FROM hr."vwScheduleMatrix"
                    WHERE "versionId" = ANY(:vids)
                    """
                ),
                {"vids": sorted(all_touched_vids)},
            ).all()
            existing_slots = (
                {
                    (int(r[0]), normalize_shift_fn(str(r[1])), r[2].isoformat())
                    for r in touched_rows
                }
                if style == "MERGE_EMPTY"
                else set()
            )
            existing_emp_keys = {
                (int(r[0]), normalize_shift_fn(str(r[1])), r[2].isoformat(), str(r[3]).strip().upper())
                for r in touched_rows
                if r[3] is not None
            }
        else:
            existing_slots = set()
            existing_emp_keys = set()

        if style == "REPLACE_SCRATCH":
            # Only clear versions that have at least one matched row; never wipe a version
            # whose incoming rows are solely unresolved names. Approval guard is enforced
            # atomically inside fnClearScheduleVersionForScratch under FOR UPDATE (Migration 086).
            for vid in sorted(all_touched_vids):
                if vid not in cleared_versions:
                    vid_deleted = int(
                        conn.execute(
                            text(
                                'SELECT hr."fnClearScheduleVersionForScratch"('
                                'CAST(:vid AS BIGINT), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR))'
                            ),
                            {"vid": int(vid), "email": actor_e, "role": actor_r},
                        ).scalar_one()
                    )
                    deleted_scratch += vid_deleted
                    cleared_versions.add(vid)
                    # Note: unlocked rows were removed in DB, but locked-day/LOCKED-period rows
                    # survived — reload surviving keys from vwScheduleMatrix on the same tx.
                    existing_emp_keys = {k for k in existing_emp_keys if k[0] != vid}
                    surviving = conn.execute(
                        text(
                            """
                            SELECT "versionId", "shiftCode", "attendanceDate", "employeeCode"
                            FROM hr."vwScheduleMatrix"
                            WHERE "versionId" = :vid
                            """
                        ),
                        {"vid": int(vid)},
                    ).all()
                    for sv_vid, sv_sc, sv_ad, sv_ec in surviving:
                        existing_emp_keys.add(
                            (int(sv_vid), normalize_shift_fn(str(sv_sc)), str(sv_ad), str(sv_ec).strip().upper())
                        )
                    # Guard against wiping unlocked rows when every incoming row for this
                    # version collides with a surviving locked shift (which would commit inserted=0).
                    # Only raise if rows were actually deleted so re-importing a fully-locked version stays idempotent.
                    vid_matched = [
                        (int(vid), normalize_shift_fn(r["shiftCode"]), r["attendanceDate"], str(r["employeeCode"]).strip().upper())
                        for r in matched
                        if _vid_for(r["branchCode"], datetime.date.fromisoformat(r["attendanceDate"])) == vid
                    ]
                    all_vid_locked_dup = bool(vid_matched) and all(k in existing_emp_keys for k in vid_matched)
                    if vid_deleted > 0 and all_vid_locked_dup:
                        raise ValueError(
                            f"Không thể REPLACE_SCRATCH bản lịch #{vid}: toàn bộ {len(vid_matched)} dòng hợp lệ đều trùng với ca đã khóa."
                        )
                    # Only clear PENDING unresolved names if this version actually deleted or will insert rows.
                    if vid_deleted > 0 or not all_vid_locked_dup:
                        conn.execute(
                            text(
                                'SELECT hr."fnClearPendingUnresolvedForVersion"('
                                'CAST(:vid AS BIGINT), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR))'
                            ),
                            {"vid": int(vid), "email": actor_e, "role": actor_r},
                        )

        # M3-02: Group REPLACE_DRAFT rows per slot so clear + all inserts share ONE savepoint.
        # Non-REPLACE_DRAFT styles keep row-level savepoints for partial skip semantics.
        if style == "REPLACE_DRAFT":
            slot_batches: dict[tuple[int, str, datetime.date], list[tuple[dict[str, Any], datetime.date, str, str]]] = {}
            for r in matched:
                adate = datetime.date.fromisoformat(r["attendanceDate"])
                vid = _vid_for(r["branchCode"], adate)
                if vid is None:
                    skipped += 1
                    continue
                shift_norm = normalize_shift_fn(r["shiftCode"])
                emp_norm = str(r["employeeCode"]).strip().upper()
                slot_batches.setdefault((int(vid), shift_norm, adate), []).append((r, adate, shift_norm, emp_norm))

            for slot_key, items in sorted(slot_batches.items()):
                vid_i, shift_norm, adate = slot_key
                deduped_items: list[tuple[dict[str, Any], datetime.date, str, str]] = []
                seen_in_slot: set[str] = set()
                for item in items:
                    emp_norm = item[3]
                    if emp_norm in seen_in_slot:
                        skipped += 1
                        continue
                    seen_in_slot.add(emp_norm)
                    deduped_items.append(item)
                try:
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                'SELECT hr."fnClearScheduleSlotForReplace"('
                                'CAST(:vid AS BIGINT), CAST(:sc AS VARCHAR), CAST(:ad AS DATE), '
                                'CAST(:email AS VARCHAR), CAST(:role AS VARCHAR))'
                            ),
                            {
                                "vid": vid_i,
                                "sc": shift_norm,
                                "ad": adate,
                                "email": actor_e,
                                "role": actor_r,
                            },
                        )
                        surviving_slot = conn.execute(
                            text(
                                """
                                SELECT "shiftCode", "employeeCode"
                                FROM hr."vwScheduleMatrix"
                                WHERE "versionId" = :vid
                                  AND "attendanceDate" = :ad
                                """
                            ),
                            {"vid": vid_i, "ad": adate},
                        ).all()
                        surviving_emps = {
                            str(sv_ec).strip().upper()
                            for sv_sc, sv_ec in surviving_slot
                            if normalize_shift_fn(str(sv_sc)) == shift_norm
                        }
                        slot_inserted = 0
                        slot_skipped = 0
                        for _r, _ad, _sn, emp_norm in deduped_items:
                            if emp_norm in surviving_emps:
                                slot_skipped += 1
                                continue
                            conn.execute(
                                text(
                                    'SELECT * FROM hr."fnAddScheduleCell"('
                                    'CAST(:version_id AS BIGINT), CAST(:shift_code AS VARCHAR), '
                                    'CAST(:attendance_date AS DATE), CAST(:employee_code AS VARCHAR), '
                                    'CAST(:cell_suffix AS VARCHAR), CAST(:actor_email AS VARCHAR), '
                                    'CAST(:actor_role AS VARCHAR))'
                                ),
                                {
                                    "version_id": vid_i,
                                    "shift_code": shift_norm,
                                    "attendance_date": adate,
                                    "employee_code": emp_norm,
                                    "cell_suffix": "",
                                    "actor_email": actor_e,
                                    "actor_role": actor_r,
                                },
                            )
                            slot_inserted += 1
                    existing_emp_keys = {k for k in existing_emp_keys if k[:3] != (vid_i, shift_norm, adate.isoformat())}
                    for _r, _ad, _sn, emp_norm in deduped_items:
                        existing_emp_keys.add((vid_i, shift_norm, adate.isoformat(), emp_norm))
                    inserted += slot_inserted
                    skipped += slot_skipped
                except DBAPIError as exc:
                    sqlstate = getattr(exc.orig, "pgcode", None)
                    if sqlstate in {"22023", "23505", "23514", "55000", "P0002"}:
                        skipped += len(deduped_items)
                    else:
                        raise
            matched_for_loop: list[dict[str, Any]] = []
        else:
            matched_for_loop = matched

        for r in matched_for_loop:
            adate = datetime.date.fromisoformat(r["attendanceDate"])
            vid = _vid_for(r["branchCode"], adate)
            if vid is None:
                skipped += 1
                continue
            shift_norm = normalize_shift_fn(r["shiftCode"])
            emp_norm = str(r["employeeCode"]).strip().upper()
            slot_key = (vid, shift_norm, r["attendanceDate"])
            emp_key = (vid, shift_norm, r["attendanceDate"], emp_norm)
            if style == "MERGE_EMPTY" and slot_key in existing_slots:
                skipped += 1
                continue
            if emp_key in existing_emp_keys:
                skipped += 1
                continue
            try:
                with conn.begin_nested():
                    conn.execute(
                        text(
                            'SELECT * FROM hr."fnAddScheduleCell"('
                            'CAST(:version_id AS BIGINT), CAST(:shift_code AS VARCHAR), '
                            'CAST(:attendance_date AS DATE), CAST(:employee_code AS VARCHAR), '
                            'CAST(:cell_suffix AS VARCHAR), CAST(:actor_email AS VARCHAR), '
                            'CAST(:actor_role AS VARCHAR))'
                        ),
                        {
                            "version_id": int(vid),
                            "shift_code": shift_norm,
                            "attendance_date": adate,
                            "employee_code": emp_norm,
                            "cell_suffix": "",
                            "actor_email": actor_e,
                            "actor_role": actor_r,
                        },
                    )
                existing_emp_keys.add(emp_key)
                inserted += 1
            except DBAPIError as exc:
                sqlstate = getattr(exc.orig, "pgcode", None)
                # REPLACE_SCRATCH already wiped prior draft rows in this transaction;
                # never swallow cell failures into skipped (must roll back atomically).
                if style != "REPLACE_SCRATCH" and sqlstate in {"22023", "23505", "23514", "55000", "P0002"}:
                    skipped += 1
                else:
                    raise

        batch_id = int(
            conn.execute(
                text(
                    'SELECT hr."fnRecordExcelImportBatch"('
                    'CAST(:fid AS VARCHAR), CAST(:fname AS TEXT), CAST(:md5 AS VARCHAR), '
                    'CAST(:style AS VARCHAR), CAST(:wk AS INTEGER), CAST(:yr AS INTEGER), '
                    'CAST(:mc AS INTEGER), CAST(:ic AS INTEGER), CAST(:uc AS INTEGER), '
                    'CAST(:sc AS INTEGER), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR))'
                ),
                {
                    "fid": drive_file_id,
                    "fname": drive_file_name,
                    "md5": drive_md5 or "",
                    "style": style,
                    "wk": target_week,
                    "yr": target_year,
                    "mc": len(matched),
                    "ic": inserted,
                    "uc": len(unresolved),
                    "sc": skipped,
                    "email": actor_e,
                    "role": actor_r,
                },
            ).scalar_one()
        )

        from app.drive_import import normalize_shift_code

        for u in unresolved:
            adate = datetime.date.fromisoformat(u["attendanceDate"])
            vid = _vid_for(u["branchCode"], adate)
            conn.execute(
                text(
                    'SELECT hr."fnUpsertUnresolvedScheduleEmployee"('
                    'CAST(:bid AS BIGINT), CAST(:vid AS BIGINT), CAST(:bc AS VARCHAR), '
                    'CAST(:sc AS VARCHAR), CAST(:ad AS DATE), CAST(:sf AS TEXT), CAST(:st AS TEXT), '
                    'CAST(:rn AS TEXT), CAST(:lk AS TEXT), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR))'
                ),
                {
                    "bid": batch_id,
                    "vid": vid,
                    "bc": u["branchCode"].strip().upper(),
                    "sc": normalize_shift_code(u["shiftCode"]),
                    "ad": adate,
                    "sf": u["sourceFile"],
                    "st": u["sourceTab"],
                    "rn": u["rawName"],
                    "lk": u["lookupKey"],
                    "email": actor_e,
                    "role": actor_r,
                },
            )

    return {
        "batch_id": batch_id,
        "deleted_scratch": deleted_scratch,
        "inserted": inserted,
        "skipped": skipped,
    }


def clear_schedule_slot_for_replace(
    write_engine: Engine,
    *,
    version_id: int,
    shift_code: str,
    attendance_date: datetime.date,
    actor_email: str,
    actor_role: str,
) -> int:
    sql = text(
        """
        SELECT hr."fnClearScheduleSlotForReplace"(
            CAST(:vid AS BIGINT), CAST(:sc AS VARCHAR), CAST(:ad AS DATE),
            CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return int(conn.execute(sql, {
            "vid": int(version_id),
            "sc": shift_code.strip().upper(),
            "ad": attendance_date,
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).scalar_one())


def resolve_unresolved_schedule_employee(
    write_engine: Engine,
    *,
    unresolved_id: int,
    employee_code: str,
    save_alias: bool,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    sql = text(
        """
        SELECT * FROM hr."fnResolveUnresolvedScheduleEmployee"(
            CAST(:uid AS BIGINT), CAST(:code AS VARCHAR), CAST(:sa AS BOOLEAN),
            CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        return dict(conn.execute(sql, {
            "uid": int(unresolved_id),
            "code": employee_code.strip().upper(),
            "sa": bool(save_alias),
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        }).mappings().one())


def dismiss_unresolved_schedule_employee(
    write_engine: Engine,
    *,
    unresolved_id: int,
    actor_email: str,
    actor_role: str,
) -> None:
    sql = text(
        """
        SELECT hr."fnDismissUnresolvedScheduleEmployee"(
            CAST(:uid AS BIGINT), CAST(:email AS VARCHAR), CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        conn.execute(sql, {
            "uid": int(unresolved_id),
            "email": actor_email.strip(),
            "role": actor_role.strip().upper(),
        })


def generate_weeks_from_anchor(
    write_engine: Engine,
    *,
    anchor_monday: datetime.date,
    target_start: datetime.date,
    weeks: int = 12,
    branch_codes: Sequence[str] = ("CN1", "CN2", "CN3", "CN4"),
    commit: bool = False,
    actor_email: str,
    actor_role: str,
) -> list[dict[str, Any]]:
    """Preview (commit=False) or generate (commit=True) 1..104 weekly DRAFTs (up to 2 years) from the anchor week."""
    sql = text(
        """
        SELECT * FROM hr."fnGenerateWeeksFromAnchor"(
            CAST(:anchor_monday AS DATE),
            CAST(:target_start AS DATE),
            CAST(:weeks AS INTEGER),
            CAST(:branch_codes AS VARCHAR[]),
            CAST(:commit AS BOOLEAN),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        rows = conn.execute(
            sql,
            {
                "anchor_monday": anchor_monday,
                "target_start": target_start,
                "weeks": int(weeks),
                "branch_codes": [str(b).strip().upper() for b in branch_codes],
                "commit": bool(commit),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().all()
        return [dict(r) for r in rows]


PRELIM_COLUMN_GROUPS: tuple[dict[str, str], ...] = (
    {"id": "emp", "title": "Nhân sự & Chi nhánh"},
    {"id": "shift", "title": "Ca & Lịch làm việc"},
    {"id": "punch", "title": "Chấm công & Trễ / Sớm"},
    {"id": "hours", "title": "Công & Giờ làm"},
    {"id": "status", "title": "Trạng thái & Ngoại lệ"},
)

PRELIM_COLUMNS: tuple[dict[str, Any], ...] = (
    {"key": "employeeCode", "label": "Mã Nhân Viên", "default": True, "group": "emp"},
    {"key": "displayName", "label": "Tên Nhân Viên", "default": True, "group": "emp"},
    {"key": "employeeNickName", "label": "Tên Thường Gọi", "default": True, "group": "emp"},
    {"key": "attendanceDate", "label": "Ngày Làm Việc", "default": True, "group": "shift"},
    {"key": "branchCode", "label": "Chi Nhánh Mặc Định", "default": True, "group": "emp"},
    {"key": "deptName", "label": "Phòng Ban", "default": False, "group": "emp"},
    {"key": "workBranchCode", "label": "Chi Nhánh làm việc", "default": False, "group": "emp"},
    {"key": "branchWarning", "label": "Cảnh Báo Chi Nhánh", "default": False, "group": "emp"},
    {"key": "shiftCode", "label": "Ca Làm Việc", "default": True, "group": "shift"},
    {"key": "positionCode", "label": "Vị Trí Làm Việc", "default": False, "group": "shift"},
    {"key": "startLocal", "label": "Giờ Bắt Đầu Vào", "default": False, "group": "shift"},
    {"key": "endLocal", "label": "Giờ Kết Thúc Ca", "default": False, "group": "shift"},
    {"key": "punch1", "label": "Chấm Lần 1", "default": True, "group": "punch"},
    {"key": "punch2", "label": "Chấm Lần 2", "default": True, "group": "punch"},
    {"key": "punch3", "label": "Chấm Lần 3", "default": True, "group": "punch"},
    {"key": "punch4", "label": "Chấm Lần 4", "default": True, "group": "punch"},
    {"key": "lateInMin", "label": "Số Phút Vào Trễ", "default": False, "group": "punch"},
    {"key": "earlyOutMin", "label": "Số Phút Ra Sớm", "default": False, "group": "punch"},
    {"key": "lateOutMin", "label": "Số Phút Ra Trễ", "default": False, "group": "punch"},
    {"key": "punchStatusFlag", "label": "Trạng Thái Chấm Công", "default": True, "group": "status"},
    {"key": "passReason", "label": "Lý Do Đạt Chuẩn", "default": False, "group": "status"},
    {"key": "deviceEmployeeCode", "label": "deviceEmployeeCode", "default": False, "group": "emp"},
    {"key": "shiftLabel", "label": "Tên Ca Làm Việc", "default": False, "group": "shift"},
    {"key": "weekDayLabel", "label": "Thứ", "default": False, "group": "shift"},
    {"key": "shiftCountDay", "label": "Số Ca Làm Việc", "default": False, "group": "shift"},
    {"key": "totalWorkingMin", "label": "Tổng Phút Làm", "default": True, "group": "hours"},
    {"key": "nightMin", "label": "Tổng Phút Ca Đêm", "default": False, "group": "hours"},
    {"key": "dayMin", "label": "Tổng Phút Ca Ngày", "default": False, "group": "hours"},
    {"key": "otMin", "label": "Tổng Phút OT", "default": False, "group": "hours"},
    {"key": "totalManDay", "label": "Công", "default": False, "group": "hours"},
    {"key": "exceptionReview", "label": "Exception Review", "default": False, "group": "status"},
    {"key": "scheduleStatus", "label": "Trạng Thái Lịch Làm Việc", "default": False, "group": "status"},
    {"key": "extraShiftFlag", "label": "Ca Phát Sinh", "default": False, "group": "status"},
)
_PRELIM_COL_KEYS: frozenset[str] = frozenset(c["key"] for c in PRELIM_COLUMNS)
DEFAULT_PRELIM_COL_KEYS: tuple[str, ...] = tuple(c["key"] for c in PRELIM_COLUMNS if c["default"])


def prelim_columns_by_group() -> list[dict[str, Any]]:
    """Return PRELIM_COLUMNS organized into ordered UI groups for the column picker."""
    return [
        {
            "id": g["id"],
            "title": g["title"],
            "columns": [c for c in PRELIM_COLUMNS if c["group"] == g["id"]],
        }
        for g in PRELIM_COLUMN_GROUPS
    ]


def parse_prelim_columns(raw_values: list[str] | str | None) -> list[dict[str, Any]]:
    """Return validated PRELIM_COLUMNS entries in canonical sheet order."""
    tokens: set[str] = set()
    if isinstance(raw_values, str):
        parts = raw_values.split(",")
    elif raw_values:
        parts = [p for item in raw_values for p in str(item).split(",")]
    else:
        parts = []
    for part in parts:
        k = part.strip()
        if k in _PRELIM_COL_KEYS:
            tokens.add(k)
    if not tokens:
        tokens = set(DEFAULT_PRELIM_COL_KEYS)
    return [c for c in PRELIM_COLUMNS if c["key"] in tokens]


PRELIM_DROPDOWN_FILTER_COLS: frozenset[str] = frozenset(
    {
        "branchCode",
        "workBranchCode",
        "deptName",
        "positionCode",
        "branchWarning",
        "punchStatusFlag",
        "weekDayLabel",
        "scheduleStatus",
        "extraShiftFlag",
        "exceptionReview",
        "shiftLabel",
    }
)


def fetch_day_so_bo_summary(
    engine: Engine,
    *,
    attendance_date: datetime.date,
    branch_code: str = "",
) -> dict[str, int]:
    """Return live MITA punch & sơ duyệt row counts for a single day (and optional branch)."""
    bc = branch_code.strip().upper()
    if bc in ("CN1", "CN2", "CN3", "CN4"):
        sql = text(
            """
            SELECT
                COUNT(*)::INTEGER AS total_rows,
                SUM(CASE WHEN "punch1" IS NOT NULL THEN 1 ELSE 0 END)::INTEGER AS mita_rows,
                SUM(CASE WHEN "needsAttention" THEN 1 ELSE 0 END)::INTEGER AS attention_rows,
                SUM(CASE WHEN NOT "needsAttention" THEN 1 ELSE 0 END)::INTEGER AS good_rows
            FROM hr."vwPrelimReview"
            WHERE "attendanceDate" = :adate
              AND ("branchCode" = :bc OR "workBranchCode" = :bc)
            """
        )
        params: dict[str, Any] = {"adate": attendance_date, "bc": bc}
    else:
        sql = text(
            """
            SELECT
                COUNT(*)::INTEGER AS total_rows,
                SUM(CASE WHEN "punch1" IS NOT NULL THEN 1 ELSE 0 END)::INTEGER AS mita_rows,
                SUM(CASE WHEN "needsAttention" THEN 1 ELSE 0 END)::INTEGER AS attention_rows,
                SUM(CASE WHEN NOT "needsAttention" THEN 1 ELSE 0 END)::INTEGER AS good_rows
            FROM hr."vwPrelimReview"
            WHERE "attendanceDate" = :adate
            """
        )
        params = {"adate": attendance_date}
    with engine.connect() as conn:
        row = conn.execute(sql, params).mappings().one()
    return {
        "totalRows": int(row.get("total_rows") or 0),
        "mitaRows": int(row.get("mita_rows") or 0),
        "attentionRows": int(row.get("attention_rows") or 0),
        "goodRows": int(row.get("good_rows") or 0),
    }


def fetch_mita_punch_days(
    engine: Engine,
    *,
    date_from: datetime.date,
    date_to: datetime.date,
    branch_code: str = "",
) -> set[datetime.date]:
    """Return distinct attendance dates in [date_from, date_to] that have MITA punch data."""
    bc = branch_code.strip().upper()
    if bc in ("CN1", "CN2", "CN3", "CN4"):
        sql = text(
            """
            SELECT DISTINCT "attendanceDate"
            FROM hr."vwPrelimReview"
            WHERE "attendanceDate" >= :d0
              AND "attendanceDate" <= :d1
              AND "punch1" IS NOT NULL
              AND ("branchCode" = :bc OR "workBranchCode" = :bc)
            """
        )
        params: dict[str, Any] = {"d0": date_from, "d1": date_to, "bc": bc}
    else:
        sql = text(
            """
            SELECT DISTINCT "attendanceDate"
            FROM hr."vwPrelimReview"
            WHERE "attendanceDate" >= :d0
              AND "attendanceDate" <= :d1
              AND "punch1" IS NOT NULL
            """
        )
        params = {"d0": date_from, "d1": date_to}
    with engine.connect() as conn:
        rows = conn.execute(sql, params).scalars().all()
    return {x for x in rows if isinstance(x, datetime.date)}


def fetch_employee_day_schedule_groups(
    engine: Engine,
    *,
    employee_code: str,
    attendance_date: datetime.date,
) -> set[str]:
    """Return ALL scheduleGroup codes for an employee-day in vwScheduleMatrix (fail-closed)."""
    ec = employee_code.strip().upper()
    if not ec:
        return set()
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT COALESCE(NULLIF(UPPER(TRIM("scheduleGroup")), ''), '__NONE__')
                FROM hr."vwScheduleMatrix"
                WHERE "employeeCode" = :ec
                  AND "attendanceDate" = :ad
                """
            ),
            {"ec": ec, "ad": attendance_date},
        ).all()
    return {str(r[0]) for r in rows if r and str(r[0])}


def fetch_prelim_review(
    engine: Engine,
    *,
    tab: str = "attention",
    group: str = "ALL",
    exc: str = "",
    branch_code: str | list[str] = "",
    date_from: datetime.date | None = None,
    date_to: datetime.date | None = None,
    query: str = "",
    sort_by: str = "",
    sort_dir: str = "",
    col_filters: dict[str, list[str] | str] | None = None,
    filter_col_keys: list[str] | tuple[str, ...] | None = None,
    include_filter_options: bool = True,
    limit: int = 200,
) -> dict[str, Any]:
    """Read-only Prelim Review queue from hr.\"vwPrelimReview\".

    Defaults to the whole current OPEN payroll month (hr.\"vwPayrollPeriodStatus\")
    when date_from/date_to are omitted.
    Default order: Bộ Phận (scheduleGroup) ASC, Chi Nhánh ASC, Date DESC, Name ASC.
    Supports allowlisted column sort and Excel-style multi-select distinct column filters.
    """
    safe_tab = tab if tab in ("good", "attention", "all") else "all"
    safe_group = group.strip().upper()
    if safe_group not in ("KHO_HANG", "BAN_HANG"):
        safe_group = "ALL"
    safe_exc = exc.strip().lower()
    if safe_exc not in ("missing", "excess", "unscheduled", "extra"):
        safe_exc = ""
    branches = _parse_multi_filter(branch_code, frozenset({"CN1", "CN2", "CN3", "CN4"}))
    bc = ",".join(branches)
    q_norm = query.strip()
    safe_limit = max(1, min(int(limit), 10000))
    safe_sort = sort_by.strip() if sort_by and sort_by.strip() in _PRELIM_COL_KEYS and sort_by.strip() != "passReason" else ""
    safe_dir = "desc" if sort_dir.strip().lower() == "desc" else "asc"
    active_cf: dict[str, list[str]] = {}

    if date_from is None and date_to is None:
        with engine.connect() as conn_m:
            open_row = conn_m.execute(
                text(
                    """
                    SELECT "periodMonth"
                    FROM hr."vwPayrollPeriodStatus"
                    WHERE "periodStatus" = 'OPEN'
                    ORDER BY "periodMonth" DESC
                    LIMIT 1
                    """
                )
            ).scalar_one_or_none()
            if open_row is None:
                open_row = conn_m.execute(
                    text('SELECT DATE_TRUNC(\'month\', MAX("attendanceDate"))::DATE FROM hr."vwPrelimReview"')
                ).scalar_one_or_none()
        if isinstance(open_row, datetime.date):
            date_from = open_row.replace(day=1)
            next_m = (date_from.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
            date_to = next_m - datetime.timedelta(days=1)

    base_clauses = ["1=1"]
    base_params: dict[str, Any] = {}
    if safe_tab == "attention":
        base_clauses.append('"needsAttention" = TRUE')
        if safe_exc == "missing":
            base_clauses.append('"punchStatusFlag" IN (\'Missing Punch\', \'Missing All Punches\')')
        elif safe_exc == "excess":
            base_clauses.append('"punchStatusFlag" = \'Excess Punches\'')
        elif safe_exc == "unscheduled":
            base_clauses.append('"punchStatusFlag" = \'No Name on Calendar\'')
        elif safe_exc == "extra":
            base_clauses.append('COALESCE("extraShiftFlag", FALSE) = TRUE')
    elif safe_tab == "good":
        base_clauses.append(
            '"punchStatusFlag" IN (\'Paired Punches\', \'4 Punches\') '
            'AND NOT COALESCE("extraShiftFlag", FALSE) '
            'AND NOT COALESCE("needsAttention", FALSE) '
            'AND COALESCE("decisionStatus", \'UNREVIEWED\') <> \'APPROVED\''
        )
    if safe_group in ("KHO_HANG", "BAN_HANG"):
        base_clauses.append('"scheduleGroup" = :sg')
        base_params["sg"] = safe_group
    if branches:
        base_clauses.append('"branchCode" = ANY(:bc)')
        base_params["bc"] = branches
    if date_from:
        base_clauses.append('"attendanceDate" >= :d0')
        base_params["d0"] = date_from
    if date_to:
        base_clauses.append('"attendanceDate" <= :d1')
        base_params["d1"] = date_to
    if q_norm:
        base_clauses.append(
            '(UPPER("employeeCode") LIKE :q OR UPPER("displayName") LIKE :q '
            'OR UPPER(COALESCE("employeeNickName", \'\')) LIKE :q OR UPPER("shiftCode") LIKE :q '
            'OR UPPER(COALESCE("punchStatusFlag", \'\')) LIKE :q)'
        )
        base_params["q"] = f"%{q_norm.upper()}%"

    clauses = list(base_clauses)
    params: dict[str, Any] = dict(base_params)
    params["lim"] = safe_limit

    if col_filters:
        for idx, (col_key, raw_vals) in enumerate(col_filters.items()):
            if col_key not in _PRELIM_COL_KEYS or col_key == "passReason":
                continue
            vals_list = [raw_vals] if isinstance(raw_vals, str) else list(raw_vals or [])
            cleaned = [str(v).strip() for v in vals_list if str(v).strip()]
            if not cleaned:
                continue
            active_cf[col_key] = cleaned
            want_empty = "__EMPTY__" in cleaned
            non_empty = [v for v in cleaned if v != "__EMPTY__"]
            or_parts: list[str] = []
            if want_empty:
                or_parts.append(f'("{col_key}" IS NULL OR CAST("{col_key}" AS TEXT) = \'\')')
            if non_empty:
                pname = f"cf_{idx}"
                or_parts.append(f'CAST("{col_key}" AS TEXT) = ANY(:{pname})')
                params[pname] = non_empty
            if or_parts:
                clauses.append("(" + " OR ".join(or_parts) + ")")

    if safe_sort:
        dir_sql = "DESC" if safe_dir == "desc" else "ASC"
        order_sql = (
            f'"{safe_sort}" {dir_sql} NULLS LAST, '
            '"scheduleGroup" ASC NULLS LAST, "branchCode" ASC NULLS LAST, "attendanceDate" DESC, '
            'LOWER(COALESCE("employeeNickName", "displayName", "employeeCode")) ASC, "shiftCode" ASC'
        )
    else:
        order_sql = (
            '"scheduleGroup" ASC NULLS LAST, "branchCode" ASC NULLS LAST, "attendanceDate" DESC, '
            'LOWER(COALESCE("employeeNickName", "displayName", "employeeCode")) ASC, "shiftCode" ASC'
        )

    base_where_sql = " AND ".join(base_clauses)
    where_sql = " AND ".join(clauses)
    counts_clauses = ["1=1"]
    counts_params: dict[str, Any] = {"sg_c": safe_group}
    if date_from:
        counts_clauses.append('"attendanceDate" >= :cd0')
        counts_params["cd0"] = date_from
    if date_to:
        counts_clauses.append('"attendanceDate" <= :cd1')
        counts_params["cd1"] = date_to
    counts_where_sql = " AND ".join(counts_clauses)
    merged_params: dict[str, Any] = {**counts_params, **base_params, **params}
    opt_keys = (
        [k for k in (filter_col_keys or DEFAULT_PRELIM_COL_KEYS) if k in _PRELIM_COL_KEYS and k != "passReason"]
        if include_filter_options
        else []
    )
    filter_options: dict[str, list[str]] = {}

    opt_cte_sql = ""
    opt_select_sql = "NULL::JSON"
    opt_join_sql = ""
    if opt_keys:
        opt_exprs = ", ".join(
            f"'{k}', COALESCE((SELECT ARRAY_AGG(v ORDER BY v) FROM ("
            f"SELECT DISTINCT TRIM(CAST(\"{k}\" AS TEXT)) AS v "
            f"FROM month_rows WHERE {base_where_sql} AND \"{k}\" IS NOT NULL AND TRIM(CAST(\"{k}\" AS TEXT)) <> '' "
            f"ORDER BY v LIMIT 200) s_{idx}), ARRAY[]::TEXT[])"
            for idx, k in enumerate(opt_keys)
        )
        opt_cte_sql = f", opts_agg AS (SELECT json_build_object({opt_exprs}) AS __filter_opts_json)"
        opt_select_sql = "o.__filter_opts_json"
        opt_join_sql = "CROSS JOIN opts_agg o"

    single_pass_sql = text(
        f"""
        WITH month_rows AS MATERIALIZED (
            SELECT * FROM hr."vwPrelimReview"
            WHERE {counts_where_sql}
        ),
        counts_agg AS (
            SELECT json_build_object(
                'total', COUNT(*)::INTEGER,
                'attention', SUM(CASE WHEN "needsAttention" THEN 1 ELSE 0 END)::INTEGER,
                'good', SUM(CASE WHEN NOT "needsAttention" THEN 1 ELSE 0 END)::INTEGER,
                'brd_good', SUM(CASE WHEN NOT "needsAttention" AND "punchStatusFlag" IN ('Paired Punches', '4 Punches') AND NOT COALESCE("extraShiftFlag", FALSE) AND COALESCE("decisionStatus", 'UNREVIEWED') <> 'APPROVED' THEN 1 ELSE 0 END)::INTEGER,
                'kho_good', SUM(CASE WHEN NOT "needsAttention" AND "punchStatusFlag" IN ('Paired Punches', '4 Punches') AND NOT COALESCE("extraShiftFlag", FALSE) AND COALESCE("decisionStatus", 'UNREVIEWED') <> 'APPROVED' AND "scheduleGroup" = 'KHO_HANG' THEN 1 ELSE 0 END)::INTEGER,
                'ban_good', SUM(CASE WHEN NOT "needsAttention" AND "punchStatusFlag" IN ('Paired Punches', '4 Punches') AND NOT COALESCE("extraShiftFlag", FALSE) AND COALESCE("decisionStatus", 'UNREVIEWED') <> 'APPROVED' AND "scheduleGroup" = 'BAN_HANG' THEN 1 ELSE 0 END)::INTEGER,
                'kho_attn', SUM(CASE WHEN "needsAttention" AND "scheduleGroup" = 'KHO_HANG' THEN 1 ELSE 0 END)::INTEGER,
                'ban_attn', SUM(CASE WHEN "needsAttention" AND "scheduleGroup" = 'BAN_HANG' THEN 1 ELSE 0 END)::INTEGER,
                'exc_missing', SUM(CASE WHEN "needsAttention" AND "punchStatusFlag" IN ('Missing Punch', 'Missing All Punches') AND (:sg_c = 'ALL' OR "scheduleGroup" = :sg_c) THEN 1 ELSE 0 END)::INTEGER,
                'exc_excess', SUM(CASE WHEN "needsAttention" AND "punchStatusFlag" = 'Excess Punches' AND (:sg_c = 'ALL' OR "scheduleGroup" = :sg_c) THEN 1 ELSE 0 END)::INTEGER,
                'exc_unscheduled', SUM(CASE WHEN "needsAttention" AND "punchStatusFlag" = 'No Name on Calendar' AND (:sg_c = 'ALL' OR "scheduleGroup" = :sg_c) THEN 1 ELSE 0 END)::INTEGER,
                'exc_extra', SUM(CASE WHEN "needsAttention" AND COALESCE("extraShiftFlag", FALSE) = TRUE AND (:sg_c = 'ALL' OR "scheduleGroup" = :sg_c) THEN 1 ELSE 0 END)::INTEGER,
                'kho_total', SUM(CASE WHEN "scheduleGroup" = 'KHO_HANG' THEN 1 ELSE 0 END)::INTEGER,
                'ban_total', SUM(CASE WHEN "scheduleGroup" = 'BAN_HANG' THEN 1 ELSE 0 END)::INTEGER,
                'pending', SUM(CASE WHEN "decisionStatus" IN ('DRAFT', 'PENDING') THEN 1 ELSE 0 END)::INTEGER,
                'approved', SUM(CASE WHEN "decisionStatus" = 'APPROVED' THEN 1 ELSE 0 END)::INTEGER
            ) AS __counts_json
            FROM month_rows
        ),
        filtered_rows AS (
            SELECT TRUE AS __has_row, ROW_NUMBER() OVER (ORDER BY {order_sql}) AS __rn, *
            FROM month_rows
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT :lim
        ){opt_cte_sql}
        SELECT
            CASE WHEN f.__rn = 1 OR f.__rn IS NULL THEN c.__counts_json END AS __counts_json,
            CASE WHEN f.__rn = 1 OR f.__rn IS NULL THEN {opt_select_sql} END AS __filter_opts_json,
            f.*
        FROM counts_agg c
        {opt_join_sql}
        LEFT JOIN filtered_rows f ON TRUE
        ORDER BY f.__rn NULLS FIRST
        """
    )

    with engine.connect() as conn:
        raw_rows = conn.execute(single_pass_sql, merged_params).mappings().all()

    first = raw_rows[0] if raw_rows else {}
    raw_counts = first.get("__counts_json") or {}
    if isinstance(raw_counts, str):
        raw_counts = json.loads(raw_counts)
    raw_opts = first.get("__filter_opts_json")
    if opt_keys and raw_opts:
        parsed_opts = json.loads(raw_opts) if isinstance(raw_opts, str) else raw_opts
        for k in opt_keys:
            filter_options[k] = list(parsed_opts.get(k) or [])

    rows: list[dict[str, Any]] = []
    for r in raw_rows:
        if not r.get("__has_row"):
            continue
        item = dict(r)
        item.pop("__counts_json", None)
        item.pop("__filter_opts_json", None)
        item.pop("__has_row", None)
        item.pop("__rn", None)
        rows.append(item)

    counts_dict = {k: int(v or 0) for k, v in raw_counts.items()}
    total_cnt = counts_dict.get("total", 0)
    ready_cnt = counts_dict.get("brd_good", 0) + counts_dict.get("approved", 0)
    counts_dict["readiness_pct"] = int(round((ready_cnt / total_cnt) * 100)) if total_cnt > 0 else 100
    return {
        "rows": rows,
        "counts": counts_dict,
        "tab": safe_tab,
        "group": safe_group,
        "exc": safe_exc,
        "branch_code": bc,
        "date_from": date_from,
        "date_to": date_to,
        "query": q_norm,
        "sort_by": safe_sort,
        "sort_dir": safe_dir if safe_sort else "",
        "col_filters": active_cf,
        "filter_options": filter_options,
        "lazy_filters": not include_filter_options,
    }


def fetch_portal_users_admin(engine: Engine) -> list[dict[str, Any]]:
    """Read-only list of portal users for FOUNDER security screen (never exposes pinHash)."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT
                    "portalUserId", email, "employeeId", "employeeCode", "displayName",
                    "branchCode", "roleCode", "branchScope", "isActive",
                    "lastLoginDate", "loginMethod", "hasPin", "pinFailedCount",
                    "pinLockedUntilDate", "createdDate", "updatedDate"
                FROM hr."vwPortalUsersAdmin"
                ORDER BY "isActive" DESC, "roleCode" ASC, email ASC
                """
            )
        ).mappings().all()
        return [dict(r) for r in rows]


def fetch_portal_user_status(engine: Engine, email: str) -> dict[str, Any] | None:
    """Look up current active status and roleCode for a portal user via vwPortalUsersAdmin."""
    clean = (email or "").strip().lower()
    if not clean:
        return None
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT email, "roleCode", "employeeCode", "isActive"
                FROM hr."vwPortalUsersAdmin"
                WHERE lower(email) = :email
                LIMIT 1
                """
            ),
            {"email": clean},
        ).mappings().first()
        return dict(row) if row is not None else None


def fetch_role_permission_matrix(engine: Engine) -> list[dict[str, Any]]:
    """Read-only RBAC matrix directly from PostgreSQL hr.\"coreRolePermission\"."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT "roleCode", "permissionCode", "scopeCode"
                FROM hr."vwRolePermission"
                ORDER BY "roleCode" ASC, "permissionCode" ASC
                """
            )
        ).mappings().all()
        return [dict(r) for r in rows]


def admin_set_portal_user_role(
    write_engine: Engine,
    *,
    email: str,
    employee_code: str,
    role_code: str,
    branch_scope: str,
    is_active: bool,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Upsert portal user role via FOUNDER-only SECURITY DEFINER fn."""
    with write_engine.begin() as conn:
        row = conn.execute(
            text(
                """
                SELECT * FROM hr."fnAdminSetPortalUserRole"(
                    CAST(:email AS VARCHAR),
                    CAST(:employee_code AS VARCHAR),
                    CAST(:role_code AS VARCHAR),
                    CAST(:branch_scope AS VARCHAR),
                    CAST(:is_active AS BOOLEAN),
                    CAST(:actor_email AS VARCHAR),
                    CAST(:actor_role AS VARCHAR)
                )
                """
            ),
            {
                "email": email.strip().lower(),
                "employee_code": employee_code.strip().upper(),
                "role_code": role_code.strip().upper(),
                "branch_scope": branch_scope.strip(),
                "is_active": bool(is_active),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def fetch_brd_ssot_config(engine: Engine) -> dict[str, Any]:
    """Read BRD rule parameters and employee overrides from PostgreSQL SSOT views."""
    rules: dict[str, int] = {}
    auto_10h_codes: set[str] = set()
    with engine.connect() as conn:
        for r in conn.execute(
            text('SELECT "ruleCode", "valueInt" FROM hr."vwBrdRuleConfigCurrent"')
        ).mappings():
            rules[str(r["ruleCode"])] = int(r["valueInt"])
        for r in conn.execute(
            text('SELECT "employeeCode", "ruleCode" FROM hr."vwBrdEmployeeOverrideCurrent"')
        ).mappings():
            if str(r["ruleCode"]) == "AUTO_10H":
                auto_10h_codes.add(str(r["employeeCode"]).strip().upper())
    return {
        "dedup_gap_sec": rules.get("DEDUP_GAP_SEC", 900),
        "contiguous_break_min": rules.get("CONTIGUOUS_BREAK_MIN", 60),
        "driver_floor_min": rules.get("DRIVER_FLOOR_MIN", 600),
        "auto_10h_min": rules.get("AUTO_10H_MIN", 600),
        "auto_10h_codes": frozenset(auto_10h_codes),
    }


def fetch_prelim_brd_context(
    engine: Engine,
    *,
    date_from: datetime.date | None = None,
    date_to: datetime.date | None = None,
) -> dict[str, Any]:
    """Read-only BRD context from vwPrelimReview & vwEffectivePunch for passReason details.

    Returns:
      - contiguous_days: set of (employeeCode, iso_date) with 2 back-to-back shifts (BR-01.1)
      - dedup_counts: dict[(employeeCode, iso_date)] -> (raw_count, dedup_count) where raw > dedup (BR-00.2)
    """
    clauses = ["1=1"]
    params: dict[str, Any] = {}
    if date_from:
        clauses.append('"attendanceDate" >= :d0')
        params["d0"] = date_from
    if date_to:
        clauses.append('"attendanceDate" <= :d1')
        params["d1"] = date_to
    where_sql = " AND ".join(clauses)
    contiguous_days: set[tuple[str, str]] = set()
    dedup_counts: dict[tuple[str, str], tuple[int, int]] = {}
    with engine.connect() as conn:
        for r in conn.execute(
            text(
                f"""
                WITH s AS (
                    SELECT
                        "employeeCode",
                        "attendanceDate",
                        "startLocal",
                        "endLocal",
                        COUNT(*) OVER (PARTITION BY "employeeCode", "attendanceDate") AS cnt,
                        LEAD("startLocal") OVER (PARTITION BY "employeeCode", "attendanceDate" ORDER BY "startLocal", "shiftCode") AS next_start
                    FROM hr."vwPrelimReview"
                    WHERE {where_sql}
                )
                SELECT DISTINCT "employeeCode", "attendanceDate"
                FROM s
                WHERE cnt = 2 AND "endLocal" IS NOT NULL AND next_start IS NOT NULL AND "endLocal" = next_start
                """
            ),
            params,
        ).mappings():
            contiguous_days.add((str(r["employeeCode"]), str(r["attendanceDate"])))
        for r in conn.execute(
            text(
                f"""
                WITH p AS (
                    SELECT
                        "employeeCode",
                        "attendanceDate",
                        "effectivePunchDate",
                        LAG("effectivePunchDate") OVER (
                            PARTITION BY "employeeCode", "attendanceDate"
                            ORDER BY "effectivePunchDate"
                        ) AS prev_ts
                    FROM hr."vwEffectivePunch"
                    WHERE NOT COALESCE("isSuppressed", FALSE)
                      AND {where_sql}
                )
                SELECT
                    "employeeCode",
                    "attendanceDate",
                    COUNT(*)::INTEGER AS raw_cnt,
                    COUNT(*) FILTER (
                        WHERE prev_ts IS NULL OR EXTRACT(EPOCH FROM ("effectivePunchDate" - prev_ts)) > 900
                    )::INTEGER AS dedup_cnt
                FROM p
                GROUP BY "employeeCode", "attendanceDate"
                HAVING COUNT(*) > COUNT(*) FILTER (
                    WHERE prev_ts IS NULL OR EXTRACT(EPOCH FROM ("effectivePunchDate" - prev_ts)) > 900
                )
                """
            ),
            params,
        ).mappings():
            dedup_counts[(str(r["employeeCode"]), str(r["attendanceDate"]))] = (
                int(r["raw_cnt"]),
                int(r["dedup_cnt"]),
            )
    return {"contiguous_days": contiguous_days, "dedup_counts": dedup_counts}


def fetch_reviewed_ledger(
    engine: Engine,
    *,
    status_filter: str | list[str] = "",
    branch_code: str | list[str] = "",
    query: str = "",
    limit: int = 300,
) -> list[dict[str, Any]]:
    """Read-only Reviewed ledger from hr.\"vwAttendanceDecisionCurrent\"."""
    statuses = _parse_multi_filter(status_filter, frozenset({"PENDING", "APPROVED", "REVOKED"}))
    branches = _parse_multi_filter(branch_code, frozenset({"CN1", "CN2", "CN3", "CN4"}))
    q_norm = query.strip()
    safe_limit = max(1, min(int(limit), 1000))

    clauses = ["1=1"]
    params: dict[str, Any] = {"lim": safe_limit}
    if statuses:
        clauses.append('"decisionStatus" = ANY(:st)')
        params["st"] = statuses
    if branches:
        clauses.append('"branchCode" = ANY(:bc)')
        params["bc"] = branches
    if q_norm:
        clauses.append(
            '(UPPER("employeeCode") LIKE :q OR UPPER("displayName") LIKE :q '
            'OR UPPER(COALESCE("employeeNickName", \'\')) LIKE :q OR UPPER("shiftCode") LIKE :q)'
        )
        params["q"] = f"%{q_norm.upper()}%"

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                f"""
                SELECT * FROM hr."vwAttendanceDecisionCurrent"
                WHERE {' AND '.join(clauses)}
                ORDER BY "attendanceDate" DESC, "employeeCode" ASC, "shiftCode" ASC
                LIMIT :lim
                """
            ),
            params,
        ).mappings().all()
    return [dict(r) for r in rows]


def record_attendance_decision(
    write_engine: Engine,
    *,
    employee_code: str,
    attendance_date: datetime.date,
    shift_code: str,
    expected_rev: int | None,
    allow_early: bool,
    allow_late: bool,
    extra_shift: bool,
    note: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Record or update an SCD2 attendance review decision via hr.\"fnRecordAttendanceDecision\"."""
    sql = text(
        """
        SELECT * FROM hr."fnRecordAttendanceDecision"(
            CAST(:employee_code AS VARCHAR),
            CAST(:attendance_date AS DATE),
            CAST(:shift_code AS VARCHAR),
            CAST(:expected_rev AS INTEGER),
            CAST(:allow_early AS BOOLEAN),
            CAST(:allow_late AS BOOLEAN),
            CAST(:extra_shift AS BOOLEAN),
            CAST(:note AS TEXT),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "employee_code": employee_code.strip().upper(),
                "attendance_date": attendance_date,
                "shift_code": shift_code.strip(),
                "expected_rev": expected_rev,
                "allow_early": bool(allow_early),
                "allow_late": bool(allow_late),
                "extra_shift": bool(extra_shift),
                "note": note.strip(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def approve_attendance_decision(
    write_engine: Engine,
    *,
    decision_id: int,
    action: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Approve or revoke an active SCD2 decision via hr.\"fnApproveAttendanceDecision\"."""
    sql = text(
        """
        SELECT * FROM hr."fnApproveAttendanceDecision"(
            CAST(:decision_id AS BIGINT),
            CAST(:action AS VARCHAR),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "decision_id": int(decision_id),
                "action": action.strip().upper(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def bulk_approve_attendance_decisions(
    write_engine: Engine,
    *,
    decision_ids: Sequence[int],
    actor_email: str,
    actor_role: str,
) -> dict[str, int]:
    """Mass-approve PENDING SCD2 decisions via hr.\"fnBulkApproveAttendanceDecisions\"."""
    clean_ids = [int(x) for x in decision_ids if int(x) > 0]
    if not clean_ids:
        return {"approvedCount": 0, "skippedCount": 0}
    sql = text(
        """
        SELECT * FROM hr."fnBulkApproveAttendanceDecisions"(
            CAST(:decision_ids AS BIGINT[]),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "decision_ids": clean_ids,
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return {"approvedCount": int(row["approvedCount"]), "skippedCount": int(row["skippedCount"])}


def fetch_pending_decision_ids(
    engine: Engine,
    *,
    tab: str = "all",
    group: str = "ALL",
    exc: str = "",
    branch_code: str | list[str] = "",
    date_from: datetime.date | None = None,
    date_to: datetime.date | None = None,
    query: str = "",
    col_filters: dict[str, list[str] | str] | None = None,
) -> list[int]:
    """Return DRAFT/PENDING decisionIds scoped strictly to the active /duyet-cong/so-bo filters (no LIMIT)."""
    if tab not in ("good", "attention", "all"):
        raise ValueError(f"Invalid tab filter: {tab!r}")
    safe_tab = tab
    safe_group = group.strip().upper()
    if safe_group not in ("ALL", "KHO_HANG", "BAN_HANG"):
        raise ValueError(f"Invalid group filter: {group!r}")
    safe_exc = exc.strip().lower()
    if safe_exc not in ("", "missing", "excess", "unscheduled", "extra"):
        raise ValueError(f"Invalid exc filter: {exc!r}")
    if safe_exc and safe_tab != "attention":
        raise ValueError(f"exc filter {safe_exc!r} requires tab='attention', got {safe_tab!r}")
    allowed_branches = frozenset({"CN1", "CN2", "CN3", "CN4"})
    raw_branch_items = [branch_code] if isinstance(branch_code, str) else list(branch_code or [])
    branches: list[str] = []
    for item in raw_branch_items:
        item_s = str(item)
        if not item_s.strip():
            raise ValueError(f"Invalid empty branch filter: {item!r}")
        for tok in item_s.split(","):
            bt = tok.strip().upper()
            if not bt:
                raise ValueError(f"Invalid empty branch token in {item!r}")
            if bt == "ALL":
                continue
            if bt not in allowed_branches:
                raise ValueError(f"Invalid branch filter: {bt!r}")
            if bt not in branches:
                branches.append(bt)
    q_norm = query.strip()

    if date_from is None and date_to is None:
        with engine.connect() as conn_m:
            open_row = conn_m.execute(
                text(
                    """
                    SELECT "periodMonth"
                    FROM hr."vwPayrollPeriodStatus"
                    WHERE "periodStatus" = 'OPEN'
                    ORDER BY "periodMonth" DESC
                    LIMIT 1
                    """
                )
            ).scalar_one_or_none()
            if open_row is None:
                open_row = conn_m.execute(
                    text('SELECT DATE_TRUNC(\'month\', MAX("attendanceDate"))::DATE FROM hr."vwPrelimReview"')
                ).scalar_one_or_none()
        if isinstance(open_row, datetime.date):
            date_from = open_row.replace(day=1)
            next_m = (date_from.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
            date_to = next_m - datetime.timedelta(days=1)

    clauses = ['"decisionId" IS NOT NULL', '"decisionStatus" IN (\'DRAFT\', \'PENDING\')']
    params: dict[str, Any] = {}
    if safe_tab == "attention":
        clauses.append('"needsAttention" = TRUE')
        if safe_exc == "missing":
            clauses.append('"punchStatusFlag" IN (\'Missing Punch\', \'Missing All Punches\')')
        elif safe_exc == "excess":
            clauses.append('"punchStatusFlag" = \'Excess Punches\'')
        elif safe_exc == "unscheduled":
            clauses.append('"punchStatusFlag" = \'No Name on Calendar\'')
        elif safe_exc == "extra":
            clauses.append('COALESCE("extraShiftFlag", FALSE) = TRUE')
    elif safe_tab == "good":
        clauses.append(
            '"punchStatusFlag" IN (\'Paired Punches\', \'4 Punches\') '
            'AND NOT COALESCE("extraShiftFlag", FALSE) '
            'AND NOT COALESCE("needsAttention", FALSE) '
            'AND COALESCE("decisionStatus", \'UNREVIEWED\') <> \'APPROVED\''
        )
    if safe_group in ("KHO_HANG", "BAN_HANG"):
        clauses.append('"scheduleGroup" = :sg')
        params["sg"] = safe_group
    if branches:
        clauses.append('"branchCode" = ANY(:bc)')
        params["bc"] = branches
    if date_from:
        clauses.append('"attendanceDate" >= :d0')
        params["d0"] = date_from
    if date_to:
        clauses.append('"attendanceDate" <= :d1')
        params["d1"] = date_to
    if q_norm:
        clauses.append(
            '(UPPER("employeeCode") LIKE :q OR UPPER("displayName") LIKE :q '
            'OR UPPER(COALESCE("employeeNickName", \'\')) LIKE :q OR UPPER("shiftCode") LIKE :q '
            'OR UPPER(COALESCE("punchStatusFlag", \'\')) LIKE :q)'
        )
        params["q"] = f"%{q_norm.upper()}%"
    if col_filters:
        for idx, (col_key, raw_vals) in enumerate(col_filters.items()):
            if col_key not in _PRELIM_COL_KEYS or col_key == "passReason":
                raise ValueError(f"Invalid column filter key: {col_key!r}")
            vals_list = [raw_vals] if isinstance(raw_vals, str) else list(raw_vals or [])
            cleaned = [str(v).strip() for v in vals_list if str(v).strip()]
            if not cleaned:
                continue
            want_empty = "__EMPTY__" in cleaned
            non_empty = [v for v in cleaned if v != "__EMPTY__"]
            or_parts: list[str] = []
            if want_empty:
                or_parts.append(f'("{col_key}" IS NULL OR CAST("{col_key}" AS TEXT) = \'\')')
            if non_empty:
                pname = f"cf_{idx}"
                or_parts.append(f'CAST("{col_key}" AS TEXT) = ANY(:{pname})')
                params[pname] = non_empty
            if or_parts:
                clauses.append("(" + " OR ".join(or_parts) + ")")
    where_sql = " AND ".join(clauses)
    with engine.connect() as conn:
        rows = conn.execute(
            text(f'SELECT "decisionId" FROM hr."vwPrelimReview" WHERE {where_sql}'),
            params,
        ).fetchall()
    return [int(r[0]) for r in rows]


def generate_rotation_draft(
    write_engine: Engine,
    *,
    pattern_code: str,
    anchor_monday: datetime.date,
    cycle_start: datetime.date,
    horizon_days: int,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Generate a deterministic DRAFT schedule via hr.\"fnGenerateRotationDraft\"."""
    sql = text(
        """
        SELECT * FROM hr."fnGenerateRotationDraft"(
            CAST(:pattern_code AS VARCHAR),
            CAST(:anchor_monday AS DATE),
            CAST(:cycle_start AS DATE),
            CAST(:horizon_days AS INTEGER),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "pattern_code": pattern_code.strip(),
                "anchor_monday": anchor_monday,
                "cycle_start": cycle_start,
                "horizon_days": int(horizon_days),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
        return dict(row)


def lookup_portal_login_by_email(write_engine: Engine, email: str) -> dict[str, Any] | None:
    """Lookup active portal user by email via hr.\"fnLookupPortalLoginByEmail\"."""
    sql = text('SELECT * FROM hr."fnLookupPortalLoginByEmail"(CAST(:email AS VARCHAR))')
    with write_engine.connect() as conn:
        row = conn.execute(sql, {"email": email.strip().lower()}).mappings().first()
    return dict(row) if row else None


def lookup_portal_login_by_code(write_engine: Engine, employee_code: str) -> dict[str, Any] | None:
    """Lookup active portal user by employee code via hr.\"fnLookupPortalLoginByCode\"."""
    sql = text('SELECT * FROM hr."fnLookupPortalLoginByCode"(CAST(:code AS VARCHAR))')
    with write_engine.connect() as conn:
        row = conn.execute(sql, {"code": employee_code.strip().upper()}).mappings().first()
    return dict(row) if row else None


def record_portal_login_result(
    write_engine: Engine,
    portal_user_id: int,
    success: bool,
    method: str,
) -> None:
    """Record login attempt result via hr.\"fnRecordPortalLoginResult\"."""
    sql = text(
        """
        SELECT hr."fnRecordPortalLoginResult"(
            CAST(:uid AS BIGINT),
            CAST(:ok AS BOOLEAN),
            CAST(:method AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        conn.execute(sql, {"uid": int(portal_user_id), "ok": bool(success), "method": method.strip().upper()})


def set_portal_user_pin(
    write_engine: Engine,
    *,
    employee_code: str,
    pin_hash: str,
    email: str,
    role_code: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Provision or reset a portal user's PIN/email via hr.\"fnSetPortalUserPin\"."""
    sql = text(
        """
        SELECT * FROM hr."fnSetPortalUserPin"(
            CAST(:emp_code AS VARCHAR),
            CAST(:pin_hash AS TEXT),
            CAST(:email AS VARCHAR),
            CAST(:role_code AS VARCHAR),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "emp_code": employee_code.strip().upper(),
                "pin_hash": pin_hash,
                "email": email.strip().lower(),
                "role_code": role_code.strip().upper(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
    return dict(row)


def fetch_my_upcoming_shifts(
    engine: Engine,
    *,
    employee_code: str,
    days: int = 14,
) -> list[dict[str, Any]]:
    """Fetch upcoming scheduled shifts for self-service /my from hr.\"vwScheduleMatrix\"."""
    code = employee_code.strip().upper()
    today_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).date()
    end_dt = today_vn + datetime.timedelta(days=max(1, min(31, int(days))))
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT
                    "attendanceDate",
                    "branchCode",
                    "shiftCode",
                    "shiftStartLocal",
                    "shiftEndLocal",
                    "versionStatus",
                    "scheduleGroup"
                FROM hr."vwScheduleMatrix"
                WHERE "employeeCode" = :code
                  AND "attendanceDate" >= :start_dt
                  AND "attendanceDate" <= :end_dt
                  AND "versionStatus" IN ('PUBLISHED', 'DRAFT')
                ORDER BY "attendanceDate" ASC, "shiftStartLocal" ASC NULLS LAST
                LIMIT 28
                """
            ),
            {"code": code, "start_dt": today_vn, "end_dt": end_dt},
        ).mappings().all()
    return [dict(r) for r in rows]


def fetch_my_employee_options(engine: Engine) -> list[dict[str, Any]]:
    """Return active employees + approved shift counts for smart search on /my (vw* only)."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                WITH appr AS (
                    SELECT
                        "employeeCode",
                        COUNT(*)::INTEGER AS "approvedShifts",
                        COALESCE(SUM("totalWorkingMin"), 0)::INTEGER AS "totalWorkingMin",
                        COALESCE(SUM("otMin"), 0)::INTEGER AS "totalOtMin",
                        COALESCE(SUM("totalManDay"), 0.00)::NUMERIC(10, 2) AS "totalManDay",
                        COALESCE(SUM(GREATEST(COALESCE("lateInMin", 0), 0)), 0)::INTEGER AS "totalLateMin",
                        COALESCE(SUM(GREATEST(COALESCE("earlyOutMin", 0), 0)), 0)::INTEGER AS "totalEarlyMin",
                        MAX("attendanceDate") AS "latestApprovedWorkDate",
                        MAX(COALESCE("approvedDate", "reviewedDate")) AS "latestApprovedDate"
                    FROM hr."vwMyAttendanceDaily"
                    GROUP BY "employeeCode"
                )
                SELECT
                    e."employeeCode",
                    e."displayName",
                    COALESCE(e."nickName", e."displayName") AS "employeeNickName",
                    COALESCE(e."branchCode", '—') AS "branchCode",
                    COALESCE(e."deptName", '—') AS "deptName",
                    COALESCE(a."approvedShifts", 0)::INTEGER AS "approvedShifts",
                    COALESCE(a."totalWorkingMin", 0)::INTEGER AS "totalWorkingMin",
                    COALESCE(a."totalOtMin", 0)::INTEGER AS "totalOtMin",
                    COALESCE(a."totalManDay", 0.00)::NUMERIC(10, 2) AS "totalManDay",
                    COALESCE(a."totalLateMin", 0)::INTEGER AS "totalLateMin",
                    COALESCE(a."totalEarlyMin", 0)::INTEGER AS "totalEarlyMin",
                    a."latestApprovedWorkDate",
                    a."latestApprovedDate"
                FROM hr."vwEmployeeDirectory" e
                LEFT JOIN appr a ON a."employeeCode" = e."employeeCode"
                WHERE e."isActive" = TRUE
                  AND e."employeeCode" NOT LIKE 'DEMO%'
                ORDER BY
                    CASE WHEN COALESCE(a."approvedShifts", 0) > 0 THEN 0 ELSE 1 END,
                    COALESCE(a."approvedShifts", 0) DESC,
                    COALESCE(e."branchCode", 'ZZZ') ASC,
                    e."displayName" ASC
                """
            )
        ).mappings().all()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["totalManDay"] = float(d.get("totalManDay") or 0.0)
        if d.get("latestApprovedWorkDate"):
            d["latestApprovedWorkDate"] = d["latestApprovedWorkDate"].isoformat()
        if d.get("latestApprovedDate"):
            d["latestApprovedDate"] = d["latestApprovedDate"].strftime("%d/%m/%Y %H:%M")
        out.append(d)
    return out


def fetch_my_attendance_daily(
    engine: Engine,
    *,
    employee_code: str,
    period_month: datetime.date | None = None,
    all_months: bool = False,
    date_from: datetime.date | None = None,
    date_to: datetime.date | None = None,
) -> dict[str, Any]:
    """Fetch final APPROVED daily attendance rows & KPIs from hr.\"vwMyAttendanceDaily\"."""
    code = employee_code.strip().upper()
    with engine.connect() as conn:
        months = [
            r[0]
            for r in conn.execute(
                text(
                    """
                    SELECT DISTINCT "periodMonth"
                    FROM hr."vwMyAttendanceDaily"
                    WHERE "employeeCode" = :code
                    ORDER BY "periodMonth" DESC
                    LIMIT 36
                    """
                ),
                {"code": code},
            ).fetchall()
        ]
        if all_months or date_from or date_to:
            chosen_month: datetime.date | None = None
        else:
            chosen_month = period_month if (period_month and (not months or period_month in months)) else (
                months[0] if months else None
            )

        clauses = ['"employeeCode" = :code']
        params: dict[str, Any] = {"code": code}
        if chosen_month is not None:
            clauses.append('"periodMonth" = :pm')
            params["pm"] = chosen_month
        if date_from is not None:
            clauses.append('"attendanceDate" >= :df')
            params["df"] = date_from
        if date_to is not None:
            clauses.append('"attendanceDate" <= :dt')
            params["dt"] = date_to

        where_sql = " AND ".join(clauses)
        rows = [
            dict(r)
            for r in conn.execute(
                text(
                    f"""
                    SELECT *
                    FROM hr."vwMyAttendanceDaily"
                    WHERE {where_sql}
                    ORDER BY "attendanceDate" DESC, "startLocal" ASC NULLS LAST
                    """
                ),
                params,
            ).mappings().all()
        ]

        dir_row = conn.execute(
            text(
                """
                SELECT "employeeCode", "displayName",
                       COALESCE("nickName", "displayName") AS "employeeNickName",
                       COALESCE("branchCode", '—') AS "branchCode",
                       COALESCE("deptName", '—') AS "deptName"
                FROM hr."vwEmployeeDirectory"
                WHERE "employeeCode" = :code
                LIMIT 1
                """
            ),
            {"code": code},
        ).mappings().first()

    total_min = sum(int(r.get("totalWorkingMin") or 0) for r in rows)
    day_min = sum(int(r.get("dayMin") or 0) for r in rows)
    night_min = sum(int(r.get("nightMin") or 0) for r in rows)
    ot_min = sum(int(r.get("otMin") or 0) for r in rows)
    late_min = sum(int(r.get("lateInMin") or 0) for r in rows)
    early_min = sum(int(r.get("earlyOutMin") or 0) for r in rows)
    late_cnt = sum(1 for r in rows if int(r.get("lateInMin") or 0) > 0)
    early_cnt = sum(1 for r in rows if int(r.get("earlyOutMin") or 0) > 0)
    on_time_cnt = sum(
        1 for r in rows if int(r.get("lateInMin") or 0) <= 0 and int(r.get("earlyOutMin") or 0) <= 0
    )
    total_md = sum(float(r.get("totalManDay") or 0.0) for r in rows)
    approved_dates = [r.get("approvedDate") or r.get("reviewedDate") for r in rows if r.get("approvedDate") or r.get("reviewedDate")]
    latest_approved = max(approved_dates) if approved_dates else None

    if rows:
        emp_info = {
            "employeeCode": code,
            "displayName": rows[0]["displayName"],
            "employeeNickName": rows[0]["employeeNickName"],
            "branchCode": rows[0]["branchCode"],
            "deptName": rows[0]["deptName"],
        }
    elif dir_row:
        emp_info = dict(dir_row)
    else:
        emp_info = {
            "employeeCode": code,
            "displayName": code,
            "employeeNickName": code,
            "branchCode": "—",
            "deptName": "—",
        }
    return {
        "employee": emp_info,
        "period_month": chosen_month,
        "all_months": chosen_month is None,
        "date_from": date_from,
        "date_to": date_to,
        "months": months,
        "rows": rows,
        "kpis": {
            "total_manday": round(total_md, 2),
            "shifts_count": len(rows),
            "total_hours": round(total_min / 60.0, 1),
            "day_hours": round(day_min / 60.0, 1),
            "night_hours": round(night_min / 60.0, 1),
            "ot_hours": round(ot_min / 60.0, 1),
            "ot_min": ot_min,
            "late_early_min": late_min + early_min,
            "late_count": late_cnt,
            "early_count": early_cnt,
            "on_time_pct": round((on_time_cnt * 100.0) / len(rows), 1) if rows else 0.0,
            "days_count": len({r["attendanceDate"] for r in rows}),
            "latest_approved": latest_approved,
        },
    }


def fetch_attendance_day_locks(engine: Engine) -> list[dict[str, Any]]:
    """Return attendance day lock rows from hr.\"vwAttendanceDayLock\"."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT "attendanceDate", "scheduleGroup", "isLocked", "lockedBy", "lockedRole", "lockedDate", "reason", "revision"
                FROM hr."vwAttendanceDayLock"
                WHERE "isLocked" = TRUE
                ORDER BY "attendanceDate" DESC, "scheduleGroup"
                LIMIT 90
                """
            )
        ).mappings().all()
    return [dict(r) for r in rows]


def toggle_attendance_day_lock(
    write_engine: Engine,
    *,
    attendance_date: datetime.date,
    schedule_group: str = "ALL",
    is_locked: bool,
    reason: str = "",
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Lock or unlock an attendance day via hr.\"fnToggleAttendanceDayLock\" (HR/FOUNDER only)."""
    sql = text(
        """
        SELECT * FROM hr."fnToggleAttendanceDayLock"(
            CAST(:adate AS DATE),
            CAST(:grp AS VARCHAR),
            CAST(:locked AS BOOLEAN),
            CAST(:reason AS TEXT),
            CAST(:actor_email AS VARCHAR),
            CAST(:actor_role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "adate": attendance_date,
                "grp": schedule_group.strip().upper() or "ALL",
                "locked": bool(is_locked),
                "reason": reason.strip(),
                "actor_email": actor_email.strip(),
                "actor_role": actor_role.strip().upper(),
            },
        ).mappings().one()
    return dict(row)


def fetch_payroll_period_summary(engine: Engine) -> list[dict[str, Any]]:
    """Return monthly payroll close summaries from hr.\"vwPayrollPeriodSummary\"."""
    with engine.connect() as conn:
        rows = conn.execute(
            text('SELECT * FROM hr."vwPayrollPeriodSummary" ORDER BY "periodMonth" DESC LIMIT 24')
        ).mappings().all()
    return [dict(r) for r in rows]


def fetch_payroll_corrections(engine: Engine) -> list[dict[str, Any]]:
    """Return post-close correction requests from hr.\"vwPayrollCorrection\"."""
    with engine.connect() as conn:
        rows = conn.execute(
            text('SELECT * FROM hr."vwPayrollCorrection" ORDER BY "correctionId" DESC LIMIT 200')
        ).mappings().all()
    return [dict(r) for r in rows]


def close_payroll_period(
    write_engine: Engine,
    *,
    period_month: datetime.date,
    action: str,
    reason: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Verify, lock, or reopen a payroll month via hr.\"fnClosePayrollPeriod\"."""
    sql = text(
        """
        SELECT * FROM hr."fnClosePayrollPeriod"(
            CAST(:pm AS DATE),
            CAST(:act AS VARCHAR),
            CAST(:reason AS TEXT),
            CAST(:email AS VARCHAR),
            CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "pm": period_month.replace(day=1),
                "act": action.strip().upper(),
                "reason": reason.strip(),
                "email": actor_email.strip(),
                "role": actor_role.strip().upper(),
            },
        ).mappings().one()
    return dict(row)


def request_payroll_correction(
    write_engine: Engine,
    *,
    period_month: datetime.date,
    employee_code: str,
    attendance_date: datetime.date,
    shift_code: str,
    delta_working_min: int,
    delta_ot_min: int,
    delta_man_day: float,
    settlement_period_month: datetime.date | None,
    reason: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Submit a post-close correction request via hr.\"fnRequestPayrollCorrection\"."""
    sql = text(
        """
        SELECT * FROM hr."fnRequestPayrollCorrection"(
            CAST(:pm AS DATE),
            CAST(:code AS VARCHAR),
            CAST(:adate AS DATE),
            CAST(:scode AS VARCHAR),
            CAST(:dwork AS INTEGER),
            CAST(:dot AS INTEGER),
            CAST(:dmd AS NUMERIC),
            CAST(:spm AS DATE),
            CAST(:reason AS TEXT),
            CAST(:email AS VARCHAR),
            CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "pm": period_month.replace(day=1),
                "code": employee_code.strip().upper(),
                "adate": attendance_date,
                "scode": shift_code.strip(),
                "dwork": int(delta_working_min),
                "dot": int(delta_ot_min),
                "dmd": delta_man_day,
                "spm": settlement_period_month.replace(day=1) if settlement_period_month else None,
                "reason": reason.strip(),
                "email": actor_email.strip(),
                "role": actor_role.strip().upper(),
            },
        ).mappings().one()
    return dict(row)


def decide_payroll_correction(
    write_engine: Engine,
    *,
    correction_id: int,
    action: str,
    actor_email: str,
    actor_role: str,
) -> dict[str, Any]:
    """Approve/reject/settle a correction request via hr.\"fnDecidePayrollCorrection\"."""
    sql = text(
        """
        SELECT * FROM hr."fnDecidePayrollCorrection"(
            CAST(:cid AS BIGINT),
            CAST(:act AS VARCHAR),
            CAST(:email AS VARCHAR),
            CAST(:role AS VARCHAR)
        )
        """
    )
    with write_engine.begin() as conn:
        row = conn.execute(
            sql,
            {
                "cid": int(correction_id),
                "act": action.strip().upper(),
                "email": actor_email.strip(),
                "role": actor_role.strip().upper(),
            },
        ).mappings().one()
    return dict(row)
