"""Read-only PostgreSQL access layer — queries hr.\"vw*\" views ONLY."""

from __future__ import annotations

import datetime
import math
import unicodedata
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

from sqlalchemy import create_engine, text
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
) -> dict[str, Any]:
    safe_page, safe_size = _normalize_pagination(page, page_size)
    r_sort, r_dir, order_sql = _resolve_order_by(
        sort, sort_dir, WORKHOURS_SORT, "date", "desc", '"employeeCode" ASC, "shiftCode" ASC'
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


def fetch_risk_flag_counts(
    engine: Engine,
    include_demo: bool = False,
) -> list[dict[str, Any]]:
    sql = text(
        """
        SELECT
            "punchStatusFlag",
            COUNT(*)::INTEGER AS "flagCount"
        FROM hr."vwRiskQueue"
        WHERE (:include_demo = TRUE OR "dataKind" <> 'DEMO')
        GROUP BY "punchStatusFlag"
        ORDER BY "flagCount" DESC, "punchStatusFlag" ASC
        """
    )
    with engine.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(sql, {"include_demo": bool(include_demo)}).mappings().all()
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
) -> dict[str, Any]:
    safe_page, safe_size = _normalize_pagination(page, page_size)
    r_sort, r_dir, order_sql = _resolve_order_by(
        sort, sort_dir, RISK_SORT, "date", "desc", '"riskRowId" DESC'
    )
    clean_branches = _clean_str_list(branches, upper=True, max_len=20)
    clean_flags = _clean_str_list(flags, upper=False, max_len=50)
    cleaned_search = search.strip()[:50]

    clauses = ['(:include_demo = TRUE OR "dataKind" <> \'DEMO\')']
    params: dict[str, Any] = {"include_demo": bool(include_demo)}
    if clean_branches:
        clauses.append('"branchCode" = ANY(:branches)')
        params["branches"] = clean_branches
    if clean_flags:
        clauses.append('"punchStatusFlag" = ANY(:flags)')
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

    count_sql = text(f'SELECT COUNT(*)::INTEGER FROM hr."vwRiskQueue" {where_clause}')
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
                "calculatedDate"
            FROM hr."vwRiskQueue"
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


def fetch_adjustments(engine: Engine, limit: int = 100) -> list[dict[str, Any]]:
    sql = text(
        """
        SELECT
            "requestId",
            "attendanceDate",
            "employeeCode",
            "requestType",
            "statusCode",
            "requestedDate"
        FROM hr."vwAdjustmentInbox"
        LIMIT :limit
        """
    )
    _, safe_limit = _normalize_pagination(1, limit)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql, {"limit": safe_limit}).mappings().all()]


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
        LIMIT 5000
        """
    )
    with engine.connect() as conn:
        raw_rows = [dict(r) for r in conn.execute(sql, params).mappings().all()]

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
                "totalManDay": 0.0,
            }
        entry = emp_map[code]
        w_min = int(r["totalWorkingMin"] or 0)
        entry["dailyHours"][day_num] = entry["dailyHours"].get(day_num, 0.0) + (w_min / 60.0)
        entry["totalMin"] += w_min
        entry["dayMin"] += int(r["dayMin"] or 0)
        entry["nightMin"] += int(r["nightMin"] or 0)
        entry["otMin"] += int(r["otMin"] or 0)
        entry["totalManDay"] += float(r["totalManDay"] or 0.0)

    # Group by branch (sorted) with branch subtotals + grand total
    groups_map: dict[str, list[dict[str, Any]]] = {}
    for entry in emp_map.values():
        entry["totalHours"] = entry["totalMin"] / 60.0
        entry["dayHours"] = entry["dayMin"] / 60.0
        entry["nightHours"] = entry["nightMin"] / 60.0
        entry["otHours"] = entry["otMin"] / 60.0
        groups_map.setdefault(entry["branchCode"], []).append(entry)

    branch_groups: list[dict[str, Any]] = []
    grand_total = {"employees": 0, "totalHours": 0.0, "dayHours": 0.0, "nightHours": 0.0, "otHours": 0.0, "totalManDay": 0.0}
    for bcode in sorted(groups_map.keys()):
        emps = sorted(groups_map[bcode], key=lambda x: x["employeeCode"])
        sub = {
            "totalHours": sum(e["totalHours"] for e in emps),
            "dayHours": sum(e["dayHours"] for e in emps),
            "nightHours": sum(e["nightHours"] for e in emps),
            "otHours": sum(e["otHours"] for e in emps),
            "totalManDay": sum(e["totalManDay"] for e in emps),
        }
        grand_total["employees"] += len(emps)
        for k in ("totalHours", "dayHours", "nightHours", "otHours", "totalManDay"):
            grand_total[k] += sub[k]
        branch_groups.append({"branchCode": bcode, "employees": emps, "subtotal": sub})

    return {
        "year": safe_year,
        "month": safe_month,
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
