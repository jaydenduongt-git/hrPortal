-- 037_monthly_finalization_and_corrections.sql
-- Adds monthly payroll finalization RPCs (VERIFY / LOCK / REOPEN) with SHA-256 checksum & audit trail,
-- plus post-close Correction Requests with delta tracking for next payroll period and DB maker-checker.
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

CREATE TABLE IF NOT EXISTS hr."corePayrollPeriodAudit" (
    "auditId"      BIGSERIAL PRIMARY KEY,
    "periodMonth"  DATE NOT NULL,
    "actionCode"   VARCHAR(20) NOT NULL CHECK ("actionCode" IN ('VERIFY', 'LOCK', 'REOPEN')),
    "fromStatus"   VARCHAR(20),
    "toStatus"     VARCHAR(20) NOT NULL,
    "lockVersion"  INTEGER NOT NULL,
    "checksum"     CHAR(64),
    "reason"       TEXT,
    "actorEmail"   VARCHAR(120) NOT NULL,
    "actorRole"    VARCHAR(30) NOT NULL,
    "actionDate"   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS hr."corePayrollCorrection" (
    "correctionId"          BIGSERIAL PRIMARY KEY,
    "periodMonth"           DATE NOT NULL CHECK (EXTRACT(DAY FROM "periodMonth") = 1),
    "employeeId"            BIGINT NOT NULL,
    "attendanceDate"        DATE NOT NULL,
    "shiftCode"             VARCHAR(50) NOT NULL,
    "deltaWorkingMin"       INTEGER NOT NULL DEFAULT 0,
    "deltaOtMin"            INTEGER NOT NULL DEFAULT 0,
    "deltaManDay"           NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    "settlementPeriodMonth" DATE CHECK ("settlementPeriodMonth" IS NULL OR EXTRACT(DAY FROM "settlementPeriodMonth") = 1),
    "reason"                TEXT NOT NULL CHECK (BTRIM("reason") <> ''),
    "status"                VARCHAR(20) NOT NULL DEFAULT 'REQUESTED'
                            CHECK ("status" IN ('REQUESTED', 'APPROVED', 'REJECTED', 'SETTLED')),
    "requestedBy"           VARCHAR(120) NOT NULL,
    "requestedRole"         VARCHAR(30) NOT NULL,
    "requestedDate"         TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    "decidedBy"             VARCHAR(120),
    "decidedRole"           VARCHAR(30),
    "decidedDate"           TIMESTAMPTZ,
    CHECK ("decidedBy" IS NULL OR LOWER(BTRIM("decidedBy")) <> LOWER(BTRIM("requestedBy")))
);

CREATE INDEX IF NOT EXISTS "ixPayrollCorrectionPeriod"
    ON hr."corePayrollCorrection" ("periodMonth" DESC, "status");

-- Read-only summary view for /chot-cong
CREATE OR REPLACE VIEW hr."vwPayrollPeriodSummary" AS
WITH pay_months AS (
    SELECT
        date_trunc('month', p."attendanceDate")::DATE AS "periodMonth",
        COUNT(*)::INTEGER AS "rowCount",
        COUNT(DISTINCT p."employeeId")::INTEGER AS "employeeCount",
        COALESCE(SUM(p."totalWorkingMin"), 0)::BIGINT AS "totalWorkingMin",
        COALESCE(SUM(p."otMin"), 0)::BIGINT AS "totalOtMin",
        COALESCE(SUM(p."totalManDay"), 0.00)::NUMERIC(12,2) AS "totalManDay"
    FROM hr."vwPayrollCurrent" p
    GROUP BY 1
),
corr_counts AS (
    SELECT
        c."periodMonth",
        COUNT(*) FILTER (WHERE c."status" = 'REQUESTED')::INTEGER AS "pendingCorrections",
        COUNT(*) FILTER (WHERE c."status" = 'APPROVED')::INTEGER AS "approvedCorrections"
    FROM hr."corePayrollCorrection" c
    GROUP BY 1
),
all_months AS (
    SELECT "periodMonth" FROM pay_months
    UNION
    SELECT "periodMonth" FROM hr."corePayrollPeriod"
)
SELECT
    m."periodMonth",
    COALESCE(pp."periodStatus", 'OPEN')::VARCHAR(20) AS "periodStatus",
    COALESCE(pp."lockVersion", 0) AS "lockVersion",
    pp."finalChecksum",
    pp."verifiedBy",
    pp."verifiedDate",
    pp."lockedBy",
    pp."lockedDate",
    COALESCE(pm."rowCount", 0) AS "rowCount",
    COALESCE(pm."employeeCount", 0) AS "employeeCount",
    COALESCE(pm."totalWorkingMin", 0)::BIGINT AS "totalWorkingMin",
    COALESCE(pm."totalOtMin", 0)::BIGINT AS "totalOtMin",
    COALESCE(pm."totalManDay", 0.00)::NUMERIC(12,2) AS "totalManDay",
    COALESCE(cc."pendingCorrections", 0) AS "pendingCorrections",
    COALESCE(cc."approvedCorrections", 0) AS "approvedCorrections"
FROM all_months m
LEFT JOIN hr."corePayrollPeriod" pp ON pp."periodMonth" = m."periodMonth"
LEFT JOIN pay_months pm ON pm."periodMonth" = m."periodMonth"
LEFT JOIN corr_counts cc ON cc."periodMonth" = m."periodMonth"
ORDER BY m."periodMonth" DESC;

CREATE OR REPLACE VIEW hr."vwPayrollCorrection" AS
SELECT
    c."correctionId",
    c."periodMonth",
    c."employeeId",
    e."employeeCode",
    e."displayName",
    c."attendanceDate",
    c."shiftCode",
    c."deltaWorkingMin",
    c."deltaOtMin",
    c."deltaManDay",
    c."settlementPeriodMonth",
    c."reason",
    c."status",
    c."requestedBy",
    c."requestedRole",
    c."requestedDate",
    c."decidedBy",
    c."decidedRole",
    c."decidedDate"
FROM hr."corePayrollCorrection" c
INNER JOIN hr."coreEmployee" e ON e."employeeId" = c."employeeId" AND upper_inf(e."validPeriod")
ORDER BY c."correctionId" DESC;

GRANT SELECT ON hr."vwPayrollPeriodSummary", hr."vwPayrollCorrection" TO hr_portal_ro, hr_portal_rw;

-- RPC 1: VERIFY / LOCK / REOPEN monthly payroll period
CREATE OR REPLACE FUNCTION hr."fnClosePayrollPeriod"(
    p_period_month DATE,
    p_action       VARCHAR,
    p_reason       TEXT,
    p_actor_email  VARCHAR,
    p_actor_role   VARCHAR
)
RETURNS TABLE (
    "periodMonth"   DATE,
    "periodStatus"  VARCHAR,
    "lockVersion"   INTEGER,
    "finalChecksum" CHAR(64)
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
#variable_conflict use_column
DECLARE
    v_month    DATE := date_trunc('month', p_period_month)::DATE;
    v_act      VARCHAR(20) := UPPER(BTRIM(COALESCE(p_action, '')));
    v_role     VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_email    VARCHAR(120) := BTRIM(COALESCE(p_actor_email, ''));
    v_reason   TEXT := NULLIF(BTRIM(COALESCE(p_reason, '')), '');
    v_prev     VARCHAR(20);
    v_next     VARCHAR(20);
    v_ver      INTEGER := 0;
    v_checksum CHAR(64);
    v_now      TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF v_act NOT IN ('VERIFY', 'LOCK', 'REOPEN') THEN
        RAISE EXCEPTION 'Hành động chốt tháng không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;
    IF v_act = 'VERIFY' AND v_role NOT IN ('FOUNDER', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Chỉ OPS_PAYROLL hoặc FOUNDER mới được xác nhận kỳ lương.' USING ERRCODE = '42501';
    END IF;
    IF v_act IN ('LOCK', 'REOPEN') AND v_role <> 'FOUNDER' THEN
        RAISE EXCEPTION 'Chỉ FOUNDER mới được khóa/mở khóa kỳ lương tháng.' USING ERRCODE = '42501';
    END IF;
    IF v_act = 'REOPEN' AND v_reason IS NULL THEN
        RAISE EXCEPTION 'Mở khóa kỳ lương bắt buộc phải có lý do.' USING ERRCODE = '22023';
    END IF;

    INSERT INTO hr."corePayrollPeriod" ("periodMonth", "periodStatus")
    VALUES (v_month, 'OPEN')
    ON CONFLICT ("periodMonth") DO NOTHING;

    SELECT pp."periodStatus", pp."lockVersion"
      INTO v_prev, v_ver
    FROM hr."corePayrollPeriod" pp
    WHERE pp."periodMonth" = v_month
    FOR UPDATE;

    IF v_act = 'VERIFY' THEN
        v_next := 'VERIFIED';
    ELSIF v_act = 'LOCK' THEN
        v_next := 'LOCKED';
        v_ver := v_ver + 1;
        SELECT encode(
            sha256(
                convert_to(
                    COALESCE(
                        string_agg(
                            p."employeeId"::text || '|' || p."attendanceDate"::text || '|' ||
                            p."shiftCode" || '|' || p."totalWorkingMin"::text || '|' || p."totalManDay"::text,
                            ';' ORDER BY p."employeeId", p."attendanceDate", p."shiftCode"
                        ),
                        'EMPTY'
                    ),
                    'UTF8'
                )
            ),
            'hex'
        )::CHAR(64)
          INTO v_checksum
        FROM hr."vwPayrollCurrent" p
        WHERE date_trunc('month', p."attendanceDate")::DATE = v_month;
    ELSE
        v_next := 'REOPENED';
        v_ver := v_ver + 1;
    END IF;

    UPDATE hr."corePayrollPeriod"
    SET "periodStatus" = v_next,
        "lockVersion" = v_ver,
        "finalChecksum" = COALESCE(v_checksum, hr."corePayrollPeriod"."finalChecksum"),
        "verifiedBy" = CASE WHEN v_act = 'VERIFY' THEN v_email ELSE "verifiedBy" END,
        "verifiedDate" = CASE WHEN v_act = 'VERIFY' THEN v_now ELSE "verifiedDate" END,
        "lockedBy" = CASE WHEN v_act = 'LOCK' THEN v_email ELSE "lockedBy" END,
        "lockedDate" = CASE WHEN v_act = 'LOCK' THEN v_now ELSE "lockedDate" END,
        "updatedDate" = v_now
    WHERE "periodMonth" = v_month;

    INSERT INTO hr."corePayrollPeriodAudit" (
        "periodMonth", "actionCode", "fromStatus", "toStatus", "lockVersion", "checksum", "reason", "actorEmail", "actorRole", "actionDate"
    )
    VALUES (
        v_month, v_act, v_prev, v_next, v_ver, v_checksum, v_reason, v_email, v_role, v_now
    );

    RETURN QUERY SELECT v_month, v_next, v_ver, v_checksum;
END;
$$;

-- RPC 2: Create a post-close Correction Request
CREATE OR REPLACE FUNCTION hr."fnRequestPayrollCorrection"(
    p_period_month            DATE,
    p_employee_code           VARCHAR,
    p_attendance_date         DATE,
    p_shift_code              VARCHAR,
    p_delta_working_min       INTEGER,
    p_delta_ot_min            INTEGER,
    p_delta_man_day           NUMERIC,
    p_settlement_period_month DATE,
    p_reason                  TEXT,
    p_actor_email             VARCHAR,
    p_actor_role              VARCHAR
)
RETURNS TABLE (
    "correctionId" BIGINT,
    "status"       VARCHAR
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
#variable_conflict use_column
DECLARE
    v_role   VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_email  VARCHAR(120) := BTRIM(COALESCE(p_actor_email, ''));
    v_code   VARCHAR(50) := UPPER(BTRIM(COALESCE(p_employee_code, '')));
    v_reason TEXT := BTRIM(COALESCE(p_reason, ''));
    v_emp_id BIGINT;
    v_cid    BIGINT;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Bạn không có quyền gửi yêu cầu điều chỉnh sau chốt tháng.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' OR v_reason = '' THEN
        RAISE EXCEPTION 'Thiếu người gửi hoặc lý do điều chỉnh.' USING ERRCODE = '22023';
    END IF;
    SELECT e."employeeId" INTO v_emp_id
    FROM hr."coreEmployee" e
    WHERE UPPER(BTRIM(e."employeeCode")) = v_code
      AND upper_inf(e."validPeriod")
    LIMIT 1;
    IF v_emp_id IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên: %', v_code USING ERRCODE = '22023';
    END IF;

    INSERT INTO hr."corePayrollCorrection" (
        "periodMonth", "employeeId", "attendanceDate", "shiftCode",
        "deltaWorkingMin", "deltaOtMin", "deltaManDay",
        "settlementPeriodMonth", "reason", "status",
        "requestedBy", "requestedRole"
    )
    VALUES (
        date_trunc('month', p_period_month)::DATE,
        v_emp_id,
        p_attendance_date,
        BTRIM(p_shift_code),
        COALESCE(p_delta_working_min, 0),
        COALESCE(p_delta_ot_min, 0),
        COALESCE(p_delta_man_day, 0.00),
        CASE WHEN p_settlement_period_month IS NULL THEN NULL ELSE date_trunc('month', p_settlement_period_month)::DATE END,
        v_reason,
        'REQUESTED',
        v_email,
        v_role
    )
    RETURNING hr."corePayrollCorrection"."correctionId" INTO v_cid;

    RETURN QUERY SELECT v_cid, 'REQUESTED'::VARCHAR;
END;
$$;

-- RPC 3: Decide a Correction Request (enforces maker-checker: decidedBy <> requestedBy)
CREATE OR REPLACE FUNCTION hr."fnDecidePayrollCorrection"(
    p_correction_id BIGINT,
    p_action        VARCHAR,
    p_actor_email   VARCHAR,
    p_actor_role    VARCHAR
)
RETURNS TABLE (
    "correctionId" BIGINT,
    "status"       VARCHAR
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
#variable_conflict use_column
DECLARE
    v_role  VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_email VARCHAR(120) := BTRIM(COALESCE(p_actor_email, ''));
    v_act   VARCHAR(20) := UPPER(BTRIM(COALESCE(p_action, '')));
    v_next  VARCHAR(20);
    v_req   VARCHAR(120);
BEGIN
    IF v_role NOT IN ('FOUNDER', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Chỉ OPS_PAYROLL hoặc FOUNDER mới được duyệt yêu cầu điều chỉnh.' USING ERRCODE = '42501';
    END IF;
    IF v_act NOT IN ('APPROVE', 'REJECT', 'SETTLE') THEN
        RAISE EXCEPTION 'Hành động không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;
    v_next := CASE v_act WHEN 'APPROVE' THEN 'APPROVED' WHEN 'REJECT' THEN 'REJECTED' ELSE 'SETTLED' END;

    SELECT c."requestedBy" INTO v_req
    FROM hr."corePayrollCorrection" c
    WHERE c."correctionId" = p_correction_id
    FOR UPDATE;
    IF v_req IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy yêu cầu điều chỉnh #%', p_correction_id USING ERRCODE = '22023';
    END IF;
    IF LOWER(BTRIM(v_req)) = LOWER(v_email) THEN
        RAISE EXCEPTION 'Người duyệt phải khác người tạo yêu cầu (maker-checker).' USING ERRCODE = '42501';
    END IF;

    UPDATE hr."corePayrollCorrection"
    SET "status" = v_next,
        "decidedBy" = v_email,
        "decidedRole" = v_role,
        "decidedDate" = clock_timestamp()
    WHERE "correctionId" = p_correction_id;

    RETURN QUERY SELECT p_correction_id, v_next;
END;
$$;

REVOKE ALL ON FUNCTION hr."fnClosePayrollPeriod"(DATE, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnRequestPayrollCorrection"(DATE, VARCHAR, DATE, VARCHAR, INTEGER, INTEGER, NUMERIC, DATE, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnDecidePayrollCorrection"(BIGINT, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION hr."fnClosePayrollPeriod"(DATE, VARCHAR, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnRequestPayrollCorrection"(DATE, VARCHAR, DATE, VARCHAR, INTEGER, INTEGER, NUMERIC, DATE, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnDecidePayrollCorrection"(BIGINT, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
