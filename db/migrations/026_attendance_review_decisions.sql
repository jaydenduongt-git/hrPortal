-- 026_attendance_review_decisions.sql
-- Moves HR's daily 'Prelim Review' (Sơ duyệt) and 'Reviewed' (Đã duyệt) directly into PostgreSQL 18.6.
-- Independent append-only SCD2 table hr."coreAttendanceReviewDecision" — zero writes to MITACOSQL,
-- zero overwrites of hr."coreShiftAssignment" or hr."corePayrollFinal".
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

-- 1. Append-only SCD2 decision history table
CREATE TABLE IF NOT EXISTS hr."coreAttendanceReviewDecision" (
    "decisionId"     BIGSERIAL PRIMARY KEY,
    "employeeId"     BIGINT NOT NULL,
    "attendanceDate" DATE NOT NULL,
    "shiftCode"      VARCHAR(50) NOT NULL,
    "revision"       INTEGER NOT NULL DEFAULT 1 CHECK ("revision" >= 1),
    "allowEarly"     BOOLEAN NOT NULL DEFAULT FALSE,
    "allowLate"      BOOLEAN NOT NULL DEFAULT FALSE,
    "extraShiftFlag" BOOLEAN NOT NULL DEFAULT FALSE,
    "extraStartLocal" TIME,
    "extraEndLocal"  TIME,
    "note"           TEXT,
    "status"         VARCHAR(20) NOT NULL DEFAULT 'PENDING'
                     CHECK ("status" IN ('PENDING', 'APPROVED', 'REVOKED')),
    "sourceCode"     VARCHAR(20) NOT NULL DEFAULT 'PORTAL'
                     CHECK ("sourceCode" IN ('PORTAL', 'SHEET_SEED')),
    "reviewedBy"     VARCHAR(120) NOT NULL,
    "reviewedRole"   VARCHAR(30) NOT NULL,
    "reviewedDate"   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    "approvedBy"     VARCHAR(120),
    "approvedRole"   VARCHAR(30),
    "approvedDate"   TIMESTAMPTZ,
    "validFromDate"  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    "validToDate"    TIMESTAMPTZ,
    CHECK (
        "extraStartLocal" IS NULL OR "extraEndLocal" IS NULL
        OR "extraStartLocal" <> "extraEndLocal"
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS "uxAttendanceReviewDecisionActive"
    ON hr."coreAttendanceReviewDecision" ("employeeId", "attendanceDate", "shiftCode")
    WHERE "validToDate" IS NULL;

CREATE INDEX IF NOT EXISTS "ixAttendanceReviewDecisionDate"
    ON hr."coreAttendanceReviewDecision" ("attendanceDate" DESC, "employeeId");

-- 2. Read-only view: active Reviewed ledger (replaces Google Sheets 'Reviewed' tab)
CREATE OR REPLACE VIEW hr."vwAttendanceDecisionCurrent" AS
SELECT
    d."decisionId",
    d."employeeId",
    e."employeeCode",
    e."displayName",
    hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
    COALESCE(b."branchCode", '—')::VARCHAR(20) AS "branchCode",
    d."attendanceDate",
    d."shiftCode",
    d."revision",
    d."allowEarly",
    d."allowLate",
    d."extraShiftFlag",
    d."extraStartLocal",
    d."extraEndLocal",
    d."note",
    d."status" AS "decisionStatus",
    d."sourceCode",
    d."reviewedBy",
    d."reviewedRole",
    d."reviewedDate",
    d."approvedBy",
    d."approvedRole",
    d."approvedDate",
    d."validFromDate"
FROM hr."coreAttendanceReviewDecision" d
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = d."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN LATERAL (
    SELECT al."aliasRaw"
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = d."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = TRUE
      AND al."effectivePeriod" @> d."attendanceDate"
    ORDER BY al."aliasId" DESC
    LIMIT 1
) pn ON TRUE
WHERE d."validToDate" IS NULL
ORDER BY d."attendanceDate" DESC, e."employeeCode" ASC, d."shiftCode" ASC;

-- 3. Read-only view: Prelim Review (Sơ duyệt — built strictly from PG data, zero MSSQL dependency)
CREATE OR REPLACE VIEW hr."vwPrelimReview" AS
WITH punch_agg AS (
    SELECT
        p."employeeCode",
        p."attendanceDate",
        (ARRAY_AGG(TO_CHAR(timezone('Asia/Ho_Chi_Minh', p."effectivePunchDate"), 'HH24:MI')
            ORDER BY p."effectivePunchDate"))[1] AS "punch1",
        (ARRAY_AGG(TO_CHAR(timezone('Asia/Ho_Chi_Minh', p."effectivePunchDate"), 'HH24:MI')
            ORDER BY p."effectivePunchDate"))[2] AS "punch2",
        (ARRAY_AGG(TO_CHAR(timezone('Asia/Ho_Chi_Minh', p."effectivePunchDate"), 'HH24:MI')
            ORDER BY p."effectivePunchDate"))[3] AS "punch3",
        (ARRAY_AGG(TO_CHAR(timezone('Asia/Ho_Chi_Minh', p."effectivePunchDate"), 'HH24:MI')
            ORDER BY p."effectivePunchDate"))[4] AS "punch4",
        COUNT(*)::INTEGER AS "punchCount"
    FROM hr."vwEffectivePunch" p
    WHERE NOT COALESCE(p."isSuppressed", FALSE)
    GROUP BY p."employeeCode", p."attendanceDate"
)
SELECT
    pf."payrollFinalId",
    pf."employeeId",
    e."employeeCode",
    e."displayName",
    hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
    COALESCE(b."branchCode", '—')::VARCHAR(20) AS "branchCode",
    pf."attendanceDate",
    pf."shiftCode",
    t."startLocal",
    CASE
        WHEN t."templateId" IS NOT NULL THEN (t."startLocal" + make_interval(mins => t."durationMin"))
        ELSE NULL
    END AS "endLocal",
    pa."punch1",
    pa."punch2",
    pa."punch3",
    pa."punch4",
    COALESCE(pa."punchCount", 0) AS "punchCount",
    pf."totalWorkingMin",
    pf."dayMin",
    pf."nightMin",
    pf."otMin",
    pf."totalManDay",
    pf."punchStatusFlag",
    pf."allowEarly" AS "srcAllowEarly",
    pf."allowLate" AS "srcAllowLate",
    pf."extraShiftFlag" AS "srcExtraShiftFlag",
    d."decisionId",
    COALESCE(d."revision", 0) AS "revision",
    COALESCE(d."status", 'UNREVIEWED')::VARCHAR(20) AS "decisionStatus",
    COALESCE(d."allowEarly", pf."allowEarly") AS "allowEarly",
    COALESCE(d."allowLate", pf."allowLate") AS "allowLate",
    COALESCE(d."extraShiftFlag", pf."extraShiftFlag") AS "extraShiftFlag",
    d."note",
    d."reviewedBy",
    d."approvedBy",
    (
        COALESCE(pf."punchStatusFlag", 'OK') NOT IN ('OK', 'Valid', 'Normal', 'Paired Punches', '4 Punches', '')
        OR COALESCE(pf."extraShiftFlag", FALSE)
        OR COALESCE(d."status", 'UNREVIEWED') = 'PENDING'
    ) AS "needsAttention"
FROM hr."corePayrollFinal" pf
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = pf."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN LATERAL (
    SELECT st."templateId", st."startLocal", st."durationMin"
    FROM hr."coreShiftTemplate" st
    WHERE hr."fnShiftKey"(st."shiftCode"::text) = hr."fnShiftKey"(pf."shiftCode"::text)
      AND st."effectiveStatus" = 'ACTIVE'
      AND upper_inf(st."validPeriod")
    ORDER BY st."versionNo" DESC
    LIMIT 1
) t ON TRUE
LEFT JOIN LATERAL (
    SELECT al."aliasRaw"
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = pf."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = TRUE
      AND al."effectivePeriod" @> pf."attendanceDate"
    ORDER BY al."aliasId" DESC
    LIMIT 1
) pn ON TRUE
LEFT JOIN punch_agg pa
    ON pa."employeeCode" = e."employeeCode"
   AND pa."attendanceDate" = pf."attendanceDate"
LEFT JOIN hr."coreAttendanceReviewDecision" d
    ON d."employeeId" = pf."employeeId"
   AND d."attendanceDate" = pf."attendanceDate"
   AND d."shiftCode" = pf."shiftCode"
   AND d."validToDate" IS NULL
WHERE pf."isCurrent" = TRUE
ORDER BY pf."attendanceDate" DESC, e."employeeCode" ASC, pf."shiftCode" ASC;

-- 4. SECURITY DEFINER RPC: Record / update an SCD2 attendance review decision
CREATE OR REPLACE FUNCTION hr."fnRecordAttendanceDecision"(
    p_employee_code    VARCHAR,
    p_attendance_date  DATE,
    p_shift_code       VARCHAR,
    p_expected_rev     INTEGER,
    p_allow_early      BOOLEAN,
    p_allow_late       BOOLEAN,
    p_extra_shift      BOOLEAN,
    p_note             TEXT,
    p_actor_email      VARCHAR,
    p_actor_role       VARCHAR
)
RETURNS TABLE (
    "decisionId"     BIGINT,
    "employeeCode"   VARCHAR,
    "attendanceDate" DATE,
    "shiftCode"      VARCHAR,
    "revision"       INTEGER,
    "decisionStatus" VARCHAR,
    "allowEarly"     BOOLEAN,
    "allowLate"      BOOLEAN,
    "extraShiftFlag" BOOLEAN,
    "note"           TEXT
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_code      VARCHAR(50) := UPPER(TRIM(COALESCE(p_employee_code, '')));
    v_shift     VARCHAR(50) := TRIM(COALESCE(p_shift_code, ''));
    v_note      TEXT := NULLIF(BTRIM(COALESCE(p_note, '')), '');
    v_eid       BIGINT;
    v_period_st VARCHAR(20);
    v_cur       RECORD;
    v_new_rev   INTEGER := 1;
    v_new_id    BIGINT;
    v_now       TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền ghi nhận quyết định duyệt công.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' OR v_code = '' OR v_shift = '' OR p_attendance_date IS NULL THEN
        RAISE EXCEPTION 'Thiếu thông tin nhân viên, ngày hoặc ca làm việc.' USING ERRCODE = '22023';
    END IF;

    SELECT e."employeeId" INTO v_eid
    FROM hr."vwEmployeeCurrent" e
    WHERE UPPER(e."employeeCode") = v_code
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên %.', v_code USING ERRCODE = 'P0002';
    END IF;

    -- Lock payroll period check (OPEN or REOPENED only)
    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương của ngày % đã khóa (LOCKED).', p_attendance_date USING ERRCODE = '55000';
    END IF;

    SELECT d.* INTO v_cur
    FROM hr."coreAttendanceReviewDecision" d
    WHERE d."employeeId" = v_eid
      AND d."attendanceDate" = p_attendance_date
      AND d."shiftCode" = v_shift
      AND d."validToDate" IS NULL
    FOR UPDATE;

    IF FOUND THEN
        IF p_expected_rev IS NOT NULL AND v_cur."revision" <> p_expected_rev THEN
            RAISE EXCEPTION 'Bản ghi đã bị người khác cập nhật (revision % ≠ %). Vui lòng tải lại.',
                v_cur."revision", p_expected_rev USING ERRCODE = '40001';
        END IF;
        v_new_rev := v_cur."revision" + 1;
        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."decisionId" = v_cur."decisionId";
    END IF;

    INSERT INTO hr."coreAttendanceReviewDecision" AS ins (
        "employeeId", "attendanceDate", "shiftCode", "revision",
        "allowEarly", "allowLate", "extraShiftFlag", "note",
        "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
        "validFromDate"
    ) VALUES (
        v_eid, p_attendance_date, v_shift, v_new_rev,
        COALESCE(p_allow_early, FALSE), COALESCE(p_allow_late, FALSE), COALESCE(p_extra_shift, FALSE), v_note,
        'PENDING', 'PORTAL', v_email, v_role, v_now,
        v_now
    ) RETURNING ins."decisionId" INTO v_new_id;

    RETURN QUERY SELECT
        v_new_id, v_code, p_attendance_date, v_shift, v_new_rev, 'PENDING'::VARCHAR,
        COALESCE(p_allow_early, FALSE), COALESCE(p_allow_late, FALSE), COALESCE(p_extra_shift, FALSE), v_note;
END $$;

-- 5. SECURITY DEFINER RPC: Approve or revoke an active decision (maker-checker on extraShiftFlag)
CREATE OR REPLACE FUNCTION hr."fnApproveAttendanceDecision"(
    p_decision_id  BIGINT,
    p_action       VARCHAR,
    p_actor_email  VARCHAR,
    p_actor_role   VARCHAR
)
RETURNS TABLE (
    "decisionId"     BIGINT,
    "decisionStatus" VARCHAR,
    "approvedBy"     VARCHAR,
    "approvedDate"   TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_act       VARCHAR(20) := UPPER(TRIM(COALESCE(p_action, '')));
    v_cur       RECORD;
    v_period_st VARCHAR(20);
    v_new_st    VARCHAR(20);
    v_new_id    BIGINT;
    v_now       TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền duyệt quyết định chấm công.' USING ERRCODE = '42501';
    END IF;
    IF v_act NOT IN ('APPROVE', 'REVOKE') THEN
        RAISE EXCEPTION 'Hành động không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;

    SELECT d.* INTO v_cur
    FROM hr."coreAttendanceReviewDecision" d
    WHERE d."decisionId" = p_decision_id
      AND d."validToDate" IS NULL
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy quyết định đang hiệu lực id=%', p_decision_id USING ERRCODE = 'P0002';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', v_cur."attendanceDate")::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương của ngày % đã khóa (LOCKED).', v_cur."attendanceDate" USING ERRCODE = '55000';
    END IF;

    IF v_act = 'APPROVE' THEN
        -- Maker-checker: Ca Phát Sinh (paid extra shift) requires 2nd person for non-FOUNDER roles
        IF v_cur."extraShiftFlag" AND v_role <> 'FOUNDER' AND LOWER(v_cur."reviewedBy") = LOWER(v_email) THEN
            RAISE EXCEPTION 'Ca Phát Sinh yêu cầu người thứ 2 duyệt (khác người ghi nhận, trừ FOUNDER).'
                USING ERRCODE = '42501';
        END IF;
        v_new_st := 'APPROVED';
    ELSE
        v_new_st := 'REVOKED';
    END IF;

    UPDATE hr."coreAttendanceReviewDecision" d
    SET "validToDate" = v_now
    WHERE d."decisionId" = v_cur."decisionId";

    INSERT INTO hr."coreAttendanceReviewDecision" AS ins (
        "employeeId", "attendanceDate", "shiftCode", "revision",
        "allowEarly", "allowLate", "extraShiftFlag", "extraStartLocal", "extraEndLocal", "note",
        "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
        "approvedBy", "approvedRole", "approvedDate", "validFromDate"
    ) VALUES (
        v_cur."employeeId", v_cur."attendanceDate", v_cur."shiftCode", v_cur."revision" + 1,
        v_cur."allowEarly", v_cur."allowLate", v_cur."extraShiftFlag", v_cur."extraStartLocal", v_cur."extraEndLocal", v_cur."note",
        v_new_st, v_cur."sourceCode", v_cur."reviewedBy", v_cur."reviewedRole", v_cur."reviewedDate",
        v_email, v_role, v_now, v_now
    ) RETURNING ins."decisionId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_new_st, v_email, v_now;
END $$;

-- 6. Least-privilege RBAC grants
GRANT SELECT ON hr."coreAttendanceReviewDecision", hr."corePayrollFinal",
                hr."coreShiftTemplate", hr."coreBranch", hr."coreEmployeeAlias" TO hr_owner;

ALTER VIEW hr."vwAttendanceDecisionCurrent" OWNER TO hr_owner;
GRANT SELECT ON hr."vwAttendanceDecisionCurrent" TO hr_app;

ALTER VIEW hr."vwPrelimReview" OWNER TO hr_owner;
GRANT SELECT ON hr."vwPrelimReview" TO hr_app;

GRANT SELECT, INSERT, UPDATE ON hr."coreAttendanceReviewDecision" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreAttendanceReviewDecision_decisionId_seq" TO hr_adjust_owner;
GRANT SELECT ON hr."vwEmployeeCurrent", hr."corePayrollPeriod" TO hr_adjust_owner;

ALTER FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;

ALTER FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
