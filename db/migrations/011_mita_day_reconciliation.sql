-- 011_mita_day_reconciliation.sql
-- Per-day MITACOSQL <-> PostgreSQL 18 reconciliation, gap flagging, and date-scoped sync requests.
-- Strictly READ-ONLY against MITACOSQL; zero PII staging tables.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Per-day reconciliation ledger (written by background syncDaemon only)
CREATE TABLE IF NOT EXISTS hr."coreMitaDayReconciliation" (
    "sourceTable"     VARCHAR(80) NOT NULL,
    "attendanceDate"  DATE NOT NULL,
    "mitaRowCount"    BIGINT NOT NULL DEFAULT 0,
    "pgRowCount"      BIGINT NOT NULL DEFAULT 0,
    "mitaMetric"      BIGINT NOT NULL DEFAULT 0,
    "pgMetric"        BIGINT NOT NULL DEFAULT 0,
    "mitaMaxId"       BIGINT,
    "pgMaxId"         BIGINT,
    "statusCode"      VARCHAR(20) NOT NULL
                      CHECK ("statusCode" IN (
                          'MATCHED', 'MISSING', 'PARTIAL', 'CHANGED',
                          'SOURCE_DELETED', 'NO_MITA_DATA', 'UNKNOWN'
                      )),
    "prevStatusCode"  VARCHAR(20),
    "prevChangedDate" TIMESTAMPTZ,
    "checkedDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    "lastSyncedDate"  TIMESTAMPTZ,
    PRIMARY KEY ("sourceTable", "attendanceDate")
);

CREATE INDEX IF NOT EXISTS "ixMitaDayReconStatus"
    ON hr."coreMitaDayReconciliation" ("statusCode", "attendanceDate" DESC);

-- 2. Extend coreMitaSyncRequest with optional target date scope
ALTER TABLE hr."coreMitaSyncRequest"
    ADD COLUMN IF NOT EXISTS "scopeStartDate" DATE,
    ADD COLUMN IF NOT EXISTS "scopeEndDate"   DATE;

-- 3. Read-only views for the HR Portal UI (app/db.py queries vw* only)
CREATE OR REPLACE VIEW hr."vwMitaDayGap" AS
SELECT
    r."sourceTable",
    r."attendanceDate",
    r."mitaRowCount",
    r."pgRowCount",
    r."mitaMetric",
    r."pgMetric",
    r."mitaMaxId",
    r."pgMaxId",
    r."statusCode",
    r."prevStatusCode",
    r."prevChangedDate",
    r."checkedDate",
    r."lastSyncedDate",
    COALESCE(p."periodStatus", 'OPEN')::VARCHAR(20) AS "periodStatus",
    (COALESCE(p."periodStatus", 'OPEN') IN ('LOCKED', 'VERIFIED')) AS "isProtectedPeriod",
    (r."statusCode" IN ('MISSING', 'PARTIAL', 'CHANGED')) AS "needsSync"
FROM hr."coreMitaDayReconciliation" r
LEFT JOIN hr."corePayrollPeriod" p
       ON p."periodMonth" = DATE_TRUNC('month', r."attendanceDate")::DATE
ORDER BY r."attendanceDate" DESC, r."sourceTable" ASC;

CREATE OR REPLACE VIEW hr."vwMitaDayGapSummary" AS
SELECT
    COUNT(DISTINCT "attendanceDate") FILTER (WHERE "needsSync")::INTEGER AS "unsyncedDayCount",
    COUNT(DISTINCT "attendanceDate") FILTER (WHERE "statusCode" = 'MISSING')::INTEGER AS "missingDayCount",
    COUNT(DISTINCT "attendanceDate") FILTER (WHERE "statusCode" = 'PARTIAL')::INTEGER AS "partialDayCount",
    COUNT(DISTINCT "attendanceDate") FILTER (WHERE "statusCode" = 'CHANGED')::INTEGER AS "changedDayCount",
    COUNT(DISTINCT "attendanceDate") FILTER (WHERE "statusCode" = 'SOURCE_DELETED')::INTEGER AS "sourceDeletedDayCount",
    COUNT(DISTINCT "attendanceDate") FILTER (WHERE "statusCode" = 'UNKNOWN')::INTEGER AS "unknownDayCount",
    COUNT(DISTINCT "attendanceDate") FILTER (WHERE "statusCode" = 'NO_MITA_DATA')::INTEGER AS "noMitaDataDayCount",
    COUNT(DISTINCT "attendanceDate") FILTER (WHERE "needsSync" AND "isProtectedPeriod")::INTEGER AS "protectedGapDayCount",
    MIN("attendanceDate") FILTER (WHERE "needsSync") AS "earliestGapDate",
    MAX("attendanceDate") FILTER (WHERE "needsSync") AS "latestGapDate",
    MAX("checkedDate") AS "lastReconciledDate",
    COUNT(*)::INTEGER AS "totalRowsChecked"
FROM hr."vwMitaDayGap";

-- 4. Upgrade fnRequestMitaSync to accept optional date scope (drop old 3-arg overload)
DROP FUNCTION IF EXISTS hr."fnRequestMitaSync"(VARCHAR, VARCHAR, TEXT);

CREATE OR REPLACE FUNCTION hr."fnRequestMitaSync"(
    p_actor_email VARCHAR,
    p_actor_role  VARCHAR,
    p_reason      TEXT DEFAULT 'MANUAL_UI',
    p_scope_start DATE DEFAULT NULL,
    p_scope_end   DATE DEFAULT NULL
)
RETURNS TABLE (
    "requestId"     BIGINT,
    "statusCode"    VARCHAR,
    "coalesced"     BOOLEAN,
    "requestedDate" TIMESTAMPTZ,
    "message"       TEXT
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30);
    v_email     VARCHAR(120);
    v_existing  RECORD;
    v_new_id    BIGINT;
    v_now       TIMESTAMPTZ;
    v_scope_msg TEXT := '';
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));

    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % is not permitted to request MITA sync.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Actor email is required to request MITA sync.'
            USING ERRCODE = '22023';
    END IF;
    IF (p_scope_start IS NULL) <> (p_scope_end IS NULL) THEN
        RAISE EXCEPTION 'Both scopeStartDate and scopeEndDate must be provided together.'
            USING ERRCODE = '22023';
    END IF;
    IF p_scope_start IS NOT NULL AND p_scope_end < p_scope_start THEN
        RAISE EXCEPTION 'scopeEndDate must be >= scopeStartDate.'
            USING ERRCODE = '22023';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended('hr_request_mita_sync', 0));
    v_now := clock_timestamp();

    SELECT r."requestId", r."statusCode", r."requestedDate"
      INTO v_existing
    FROM hr."coreMitaSyncRequest" r
    WHERE r."statusCode" IN ('PENDING', 'CLAIMED')
       OR (
           r."statusCode" IN ('OK', 'FAILED')
           AND r."requestedDate" >= v_now - INTERVAL '5 minutes'
       )
    ORDER BY r."requestedDate" DESC, r."requestId" DESC
    LIMIT 1;

    IF FOUND THEN
        RETURN QUERY SELECT
            v_existing."requestId",
            'COALESCED'::VARCHAR,
            TRUE,
            v_existing."requestedDate",
            ('Đã có yêu cầu đồng bộ #' || v_existing."requestId"::TEXT
             || ' (' || v_existing."statusCode" || '). Giới hạn 1 lần / 5 phút.')::TEXT;
        RETURN;
    END IF;

    INSERT INTO hr."coreMitaSyncRequest" (
        "requestedBy", "requestedRole", "reason", "statusCode",
        "scopeStartDate", "scopeEndDate", "requestedDate"
    )
    VALUES (
        v_email, v_role, NULLIF(TRIM(COALESCE(p_reason, '')), ''), 'PENDING',
        p_scope_start, p_scope_end, v_now
    )
    RETURNING hr."coreMitaSyncRequest"."requestId" INTO v_new_id;

    PERFORM pg_notify('mitaSync', v_new_id::TEXT);

    IF p_scope_start IS NOT NULL THEN
        v_scope_msg := ' (' || p_scope_start::TEXT || ' → ' || p_scope_end::TEXT || ')';
    END IF;

    RETURN QUERY SELECT
        v_new_id,
        'PENDING'::VARCHAR,
        FALSE,
        v_now,
        ('Đã gửi yêu cầu đồng bộ #' || v_new_id::TEXT || v_scope_msg || ' tới dịch vụ nền LAN.')::TEXT;
END $$;

-- 5. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreMitaDayReconciliation" TO hr_owner;
GRANT SELECT ON hr."corePayrollPeriod" TO hr_owner;

ALTER VIEW hr."vwMitaDayGap" OWNER TO hr_owner;
ALTER VIEW hr."vwMitaDayGapSummary" OWNER TO hr_owner;

GRANT SELECT ON hr."vwMitaDayGap" TO hr_app;
GRANT SELECT ON hr."vwMitaDayGapSummary" TO hr_app;

GRANT SELECT, INSERT, UPDATE ON hr."coreMitaDayReconciliation" TO hr_ingest;

ALTER FUNCTION hr."fnRequestMitaSync"(VARCHAR, VARCHAR, TEXT, DATE, DATE) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnRequestMitaSync"(VARCHAR, VARCHAR, TEXT, DATE, DATE) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnRequestMitaSync"(VARCHAR, VARCHAR, TEXT, DATE, DATE) TO hr_portal_rw;
