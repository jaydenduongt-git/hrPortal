-- 045_day_lock_audit_and_verify.sql
-- Adds pre-lock verification & immutable lock/unlock audit trail:
--   1. hr."coreScheduleDayLockAudit" (records LOCK / LOCK_ZERO_MITA / UNLOCK with reason & counts)
--   2. hr."fnCheckScheduleDayLockStatus" (read-only check: date validity, Ops approval, MITA punch count, approved Sơ bộ count)
--   3. hr."fnRecordScheduleDayLockAudit" (SECURITY DEFINER writer for audit rows)
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

CREATE TABLE IF NOT EXISTS hr."coreScheduleDayLockAudit" (
    "auditId"               BIGSERIAL PRIMARY KEY,
    "branchId"              INTEGER NOT NULL REFERENCES hr."coreBranch"("branchId"),
    "attendanceDate"        DATE NOT NULL,
    "actionCode"            VARCHAR(30) NOT NULL CHECK ("actionCode" IN ('LOCK', 'LOCK_ZERO_MITA', 'UNLOCK')),
    "reason"                TEXT,
    "mitaPunchCount"        INTEGER NOT NULL DEFAULT 0,
    "approvedDecisionCount" INTEGER NOT NULL DEFAULT 0,
    "actorEmail"            VARCHAR(120) NOT NULL,
    "actorRole"             VARCHAR(30) NOT NULL,
    "createdDate"           TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS "idxCoreScheduleDayLockAuditBranchDate"
    ON hr."coreScheduleDayLockAudit" ("branchId", "attendanceDate", "createdDate" DESC);

CREATE OR REPLACE FUNCTION hr."fnCheckScheduleDayLockStatus"(
    p_branch_code     VARCHAR,
    p_attendance_date DATE
)
RETURNS TABLE (
    "branchCode"            VARCHAR,
    "attendanceDate"        DATE,
    "isLocked"              BOOLEAN,
    "isPayrollLocked"       BOOLEAN,
    "isFutureOrToday"       BOOLEAN,
    "khoApprovalStatus"     VARCHAR,
    "banApprovalStatus"     VARCHAR,
    "allGroupsApproved"     BOOLEAN,
    "mitaPunchCount"        INTEGER,
    "approvedDecisionCount" INTEGER,
    "hasMitaData"           BOOLEAN
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_bc       VARCHAR(20) := UPPER(TRIM(COALESCE(p_branch_code, '')));
    v_bid      INTEGER;
    v_today    DATE := (timezone('Asia/Ho_Chi_Minh', now()))::DATE;
    v_monday   DATE := p_attendance_date - (EXTRACT(ISODOW FROM p_attendance_date)::INTEGER - 1);
    v_locked   BOOLEAN := FALSE;
    v_plocked  BOOLEAN := FALSE;
    v_kho_st   VARCHAR(20) := 'MISSING';
    v_ban_st   VARCHAR(20) := 'MISSING';
    v_punches  INTEGER := 0;
    v_approved INTEGER := 0;
    v_vid      BIGINT;
BEGIN
    SELECT b."branchId" INTO v_bid
    FROM hr."coreBranch" b
    WHERE UPPER(b."branchCode") = v_bc
    LIMIT 1;
    IF v_bid IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy chi nhánh: %', v_bc USING ERRCODE = 'P0002';
    END IF;

    SELECT COALESCE(dl."isLocked", FALSE) INTO v_locked
    FROM hr."coreScheduleDayLock" dl
    WHERE dl."branchId" = v_bid AND dl."attendanceDate" = p_attendance_date;

    SELECT COALESCE(p."periodStatus" = 'LOCKED', FALSE) INTO v_plocked
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE;

    SELECT v."versionId" INTO v_vid
    FROM hr."coreSchedVersion" v
    WHERE v."branchId" = v_bid AND v."periodStart" = v_monday
    ORDER BY v."versionId" DESC
    LIMIT 1;

    IF v_vid IS NOT NULL THEN
        SELECT COALESCE(ga."approvalStatus", 'DRAFT') INTO v_kho_st
        FROM hr."coreSchedGroupApproval" ga
        WHERE ga."versionId" = v_vid AND ga."scheduleGroup" = 'KHO_HANG';

        SELECT COALESCE(ga."approvalStatus", 'DRAFT') INTO v_ban_st
        FROM hr."coreSchedGroupApproval" ga
        WHERE ga."versionId" = v_vid AND ga."scheduleGroup" = 'BAN_HANG';
    END IF;

    SELECT COUNT(*)::INTEGER INTO v_punches
    FROM hr."corePunch" cp
    WHERE cp."punchSource" = 'MITA'
      AND (cp."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE = p_attendance_date
      AND (
          cp."deviceName" ILIKE ('%' || v_bc || '%')
          OR EXISTS (
              SELECT 1 FROM hr."coreEmployee" e
              WHERE e."deviceEmployeeCode" = cp."deviceEmployeeCode"
                AND e."branchId" = v_bid
                AND e."isCurrent" = TRUE
          )
      );

    SELECT COUNT(*)::INTEGER INTO v_approved
    FROM hr."coreAttendanceReviewDecision" d
    JOIN hr."coreEmployee" e
      ON e."employeeId" = d."employeeId" AND e."isCurrent" = TRUE
    WHERE e."branchId" = v_bid
      AND d."attendanceDate" = p_attendance_date
      AND d."validToDate" IS NULL
      AND d."status" = 'APPROVED';

    RETURN QUERY SELECT
        v_bc,
        p_attendance_date,
        COALESCE(v_locked, FALSE),
        COALESCE(v_plocked, FALSE),
        (p_attendance_date >= v_today),
        COALESCE(v_kho_st, 'DRAFT')::VARCHAR,
        COALESCE(v_ban_st, 'DRAFT')::VARCHAR,
        (COALESCE(v_kho_st, '') = 'APPROVED' AND COALESCE(v_ban_st, '') = 'APPROVED'),
        COALESCE(v_punches, 0),
        COALESCE(v_approved, 0),
        (COALESCE(v_punches, 0) > 0);
END $$;

CREATE OR REPLACE FUNCTION hr."fnRecordScheduleDayLockAudit"(
    p_branch_code     VARCHAR,
    p_attendance_date DATE,
    p_action_code     VARCHAR,
    p_reason          TEXT,
    p_mita_count      INTEGER,
    p_approved_count  INTEGER,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS BIGINT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_bc   VARCHAR(20) := UPPER(TRIM(COALESCE(p_branch_code, '')));
    v_act  VARCHAR(30) := UPPER(TRIM(COALESCE(p_action_code, '')));
    v_bid  INTEGER;
    v_aid  BIGINT;
BEGIN
    IF v_act NOT IN ('LOCK', 'LOCK_ZERO_MITA', 'UNLOCK') THEN
        RAISE EXCEPTION 'actionCode không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;
    SELECT b."branchId" INTO v_bid
    FROM hr."coreBranch" b WHERE UPPER(b."branchCode") = v_bc LIMIT 1;
    IF v_bid IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy chi nhánh: %', v_bc USING ERRCODE = 'P0002';
    END IF;

    INSERT INTO hr."coreScheduleDayLockAudit" (
        "branchId", "attendanceDate", "actionCode", "reason",
        "mitaPunchCount", "approvedDecisionCount", "actorEmail", "actorRole"
    ) VALUES (
        v_bid, p_attendance_date, v_act, NULLIF(BTRIM(COALESCE(p_reason, '')), ''),
        GREATEST(0, COALESCE(p_mita_count, 0)),
        GREATEST(0, COALESCE(p_approved_count, 0)),
        TRIM(COALESCE(p_actor_email, '')),
        UPPER(TRIM(COALESCE(p_actor_role, '')))
    )
    RETURNING "auditId" INTO v_aid;
    RETURN v_aid;
END $$;

REVOKE ALL ON TABLE hr."coreScheduleDayLockAudit" FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnCheckScheduleDayLockStatus"(VARCHAR, DATE) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnRecordScheduleDayLockAudit"(VARCHAR, DATE, VARCHAR, TEXT, INTEGER, INTEGER, VARCHAR, VARCHAR) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_ro') THEN
        REVOKE ALL ON TABLE hr."coreScheduleDayLockAudit" FROM hr_portal_ro;
        GRANT EXECUTE ON FUNCTION hr."fnCheckScheduleDayLockStatus"(VARCHAR, DATE) TO hr_portal_ro;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_rw') THEN
        GRANT EXECUTE ON FUNCTION hr."fnCheckScheduleDayLockStatus"(VARCHAR, DATE) TO hr_portal_rw;
        GRANT EXECUTE ON FUNCTION hr."fnRecordScheduleDayLockAudit"(VARCHAR, DATE, VARCHAR, TEXT, INTEGER, INTEGER, VARCHAR, VARCHAR) TO hr_portal_rw;
    END IF;
END $$;
