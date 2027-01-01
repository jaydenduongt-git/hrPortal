-- 075_enable_approver_teams_in_all_review_fns.sql
-- Enables APPROVER_BAN_HANG and APPROVER_KHO_HANG inside:
--   1. hr."fnBulkApproveAttendanceDecisions" (skips out-of-team / UNSCHEDULED rows)
--   2. hr."fnRecordAttendanceDecision" (rejects out-of-team / UNSCHEDULED rows with 42501)
--   3. hr."fnRevokePunchAdjustment" (allows self-revoke of PROPOSED; APPROVED still FOUNDER/OPS_PAYROLL)
-- Preserves hr_adjust_owner ownership, 0 PUBLIC EXEC, and pinned search_path.

BEGIN;

CREATE OR REPLACE FUNCTION hr."fnBulkApproveAttendanceDecisions"(p_decision_ids bigint[], p_actor_email character varying, p_actor_role character varying)
 RETURNS TABLE("approvedCount" integer, "skippedCount" integer)
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_did       BIGINT;
    v_cur       RECORD;
    v_period_st VARCHAR(20);
    v_ok        INTEGER := 0;
    v_skip      INTEGER := 0;
    v_now       TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền duyệt hàng loạt.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người duyệt.' USING ERRCODE = '22023';
    END IF;

    FOREACH v_did IN ARRAY COALESCE(p_decision_ids, ARRAY[]::BIGINT[]) LOOP
        SELECT d.* INTO v_cur
        FROM hr."coreAttendanceReviewDecision" d
        WHERE d."decisionId" = v_did
          AND d."validToDate" IS NULL
          AND d."status" IN ('DRAFT', 'PENDING')
        FOR UPDATE;
        IF NOT FOUND THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        SELECT p."periodStatus" INTO v_period_st
        FROM hr."corePayrollPeriod" p
        WHERE p."periodMonth" = DATE_TRUNC('month', v_cur."attendanceDate")::DATE
        FOR SHARE;
        IF v_period_st = 'LOCKED' THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        IF v_role IN ('APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
            IF NOT EXISTS (
                SELECT 1 FROM hr."vwPrelimReview" v
                WHERE v."employeeId" = v_cur."employeeId"
                  AND v."attendanceDate" = v_cur."attendanceDate"
                  AND v."shiftCode" = v_cur."shiftCode"
                  AND v."scheduleGroup" = REPLACE(v_role, 'APPROVER_', '')
                  AND v."shiftCode"::text <> 'UNSCHEDULED'
            ) THEN
                v_skip := v_skip + 1;
                CONTINUE;
            END IF;
        END IF;
        IF v_cur."extraShiftFlag" AND v_role <> 'FOUNDER' AND LOWER(v_cur."reviewedBy") = LOWER(v_email) THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."decisionId" = v_cur."decisionId";

        INSERT INTO hr."coreAttendanceReviewDecision" (
            "employeeId", "attendanceDate", "shiftCode", "revision",
            "allowEarly", "allowLate", "extraShiftFlag", "extraStartLocal", "extraEndLocal", "note",
            "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
            "approvedBy", "approvedRole", "approvedDate", "validFromDate"
        ) VALUES (
            v_cur."employeeId", v_cur."attendanceDate", v_cur."shiftCode", v_cur."revision" + 1,
            v_cur."allowEarly", v_cur."allowLate", v_cur."extraShiftFlag", v_cur."extraStartLocal", v_cur."extraEndLocal", v_cur."note",
            'APPROVED', v_cur."sourceCode", v_cur."reviewedBy", v_cur."reviewedRole", v_cur."reviewedDate",
            v_email, v_role, v_now, v_now
        );
        v_ok := v_ok + 1;
    END LOOP;

    RETURN QUERY SELECT v_ok, v_skip;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnRecordAttendanceDecision"(p_employee_code character varying, p_attendance_date date, p_shift_code character varying, p_expected_rev integer, p_allow_early boolean, p_allow_late boolean, p_extra_shift boolean, p_note text, p_actor_email character varying, p_actor_role character varying)
 RETURNS TABLE("decisionId" bigint, "employeeCode" character varying, "attendanceDate" date, "shiftCode" character varying, revision integer, "decisionStatus" character varying, "allowEarly" boolean, "allowLate" boolean, "extraShiftFlag" boolean, note text)
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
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
    IF v_role NOT IN ('FOUNDER', 'HR', 'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG', 'OPS_PAYROLL') THEN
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

    IF v_role IN ('APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
        IF NOT EXISTS (
            SELECT 1 FROM hr."vwPrelimReview" v
            WHERE v."employeeId" = v_eid
              AND v."attendanceDate" = p_attendance_date
              AND v."shiftCode" = v_shift
              AND v."scheduleGroup" = REPLACE(v_role, 'APPROVER_', '')
              AND v."shiftCode"::text <> 'UNSCHEDULED'
        ) THEN
            RAISE EXCEPTION 'Đội duyệt % chỉ được ghi nhận ca thuộc nhóm %.',
                v_role, REPLACE(v_role, 'APPROVER_', '')
                USING ERRCODE = '42501';
        END IF;
    END IF;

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
        IF v_cur."status" = 'APPROVED' THEN
            RAISE EXCEPTION 'Bản ghi đã được duyệt (APPROVED). Vui lòng Thu hồi (Revoke) trước khi chỉnh sửa.' USING ERRCODE = '55000';
        END IF;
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
        'DRAFT', 'PORTAL', v_email, v_role, v_now,
        v_now
    ) RETURNING ins."decisionId" INTO v_new_id;

    RETURN QUERY SELECT
        v_new_id, v_code, p_attendance_date, v_shift, v_new_rev, 'DRAFT'::VARCHAR,
        COALESCE(p_allow_early, FALSE), COALESCE(p_allow_late, FALSE), COALESCE(p_extra_shift, FALSE), v_note;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnRevokePunchAdjustment"(p_adjustment_key uuid, p_expected_revision integer, p_decision_note text, p_actor_email character varying, p_actor_role character varying)
 RETURNS TABLE("adjustmentId" bigint, "adjustmentKey" uuid, revision integer, "statusCode" character varying)
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_cur            hr."corePunchAdjustment"%ROWTYPE;
    v_period_status  VARCHAR(20);
    v_now            TIMESTAMPTZ := clock_timestamp();
    v_new_id         BIGINT;
    v_new_rev        INTEGER;
    v_role           VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_email          VARCHAR(200) := LOWER(BTRIM(COALESCE(p_actor_email, '')));
BEGIN
    IF v_role NOT IN ('HR', 'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG', 'OPS_PAYROLL', 'FOUNDER') THEN
        RAISE EXCEPTION 'Role % cannot revoke adjustments.', v_role USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Missing actor email.' USING ERRCODE = '22023';
    END IF;

    SELECT a.* INTO v_cur
    FROM hr."corePunchAdjustment" a
    WHERE a."adjustmentKey" = p_adjustment_key
      AND a."validToDate" IS NULL
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Adjustment not found: %', p_adjustment_key USING ERRCODE = '22023';
    END IF;

    IF v_cur."revision" <> p_expected_revision THEN
        RAISE EXCEPTION 'Stale revision for %: expected %, actual %.', p_adjustment_key, p_expected_revision, v_cur."revision"
            USING ERRCODE = '40001';
    END IF;

    IF v_cur."statusCode" NOT IN ('PROPOSED', 'APPROVED') THEN
        RAISE EXCEPTION 'Adjustment % in status % cannot be revoked.', p_adjustment_key, v_cur."statusCode"
            USING ERRCODE = '55000';
    END IF;

    -- Proposer can revoke own PROPOSED row; revoking APPROVED requires FOUNDER or OPS_PAYROLL (not self).
    -- Only proposer may self-revoke PROPOSED (unless FOUNDER/OPS_PAYROLL); APPROVED requires FOUNDER/OPS_PAYROLL.
    IF v_cur."statusCode" = 'PROPOSED'
       AND v_role IN ('HR', 'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG')
       AND v_email <> LOWER(BTRIM(v_cur."proposedBy")) THEN
        RAISE EXCEPTION 'Only the proposer (or OPS_PAYROLL/FOUNDER) may revoke a PROPOSED adjustment.' USING ERRCODE = '42501';
    END IF;
    IF v_cur."statusCode" = 'APPROVED' AND v_role NOT IN ('FOUNDER', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Only OPS_PAYROLL or FOUNDER may revoke an APPROVED adjustment.' USING ERRCODE = '42501';
    END IF;

    SELECT p."periodStatus" INTO v_period_status
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = v_cur."periodMonth"
    FOR SHARE;
    IF v_period_status NOT IN ('OPEN', 'REOPENED') THEN
        RAISE EXCEPTION 'Payroll period % is %; cannot revoke adjustment.', v_cur."periodMonth", v_period_status
            USING ERRCODE = '55000';
    END IF;

    UPDATE hr."corePunchAdjustment" a
    SET "validToDate" = v_now
    WHERE a."adjustmentId" = v_cur."adjustmentId";

    v_new_rev := v_cur."revision" + 1;
    INSERT INTO hr."corePunchAdjustment" (
        "adjustmentKey", "batchId", "revision", "idempotencyKey",
        "employeeId", "attendanceDate", "periodMonth",
        "actionCode", "targetPunchId", "rawPunchHashSnapshot", "newPunchDate",
        "reasonCode", "evidenceRef", "note",
        "statusCode", "brdPass", "brdViolationCodes", "requiresFounderApproval",
        "proposedBy", "proposedRole", "proposedDate",
        "decidedBy", "decidedRole", "decidedDate", "decisionNote",
        "validFromDate", "validToDate"
    ) VALUES (
        v_cur."adjustmentKey", v_cur."batchId", v_new_rev, NULL,
        v_cur."employeeId", v_cur."attendanceDate", v_cur."periodMonth",
        v_cur."actionCode", v_cur."targetPunchId", v_cur."rawPunchHashSnapshot", v_cur."newPunchDate",
        v_cur."reasonCode", v_cur."evidenceRef", v_cur."note",
        'REVOKED', v_cur."brdPass", v_cur."brdViolationCodes", v_cur."requiresFounderApproval",
        v_cur."proposedBy", v_cur."proposedRole", v_cur."proposedDate",
        BTRIM(p_actor_email), p_actor_role, v_now, NULLIF(BTRIM(COALESCE(p_decision_note, '')), ''),
        v_now, NULL
    )
    RETURNING hr."corePunchAdjustment"."adjustmentId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_cur."adjustmentKey", v_new_rev, 'REVOKED'::VARCHAR(20);
END $function$;

ALTER FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) TO hr_portal_rw;
ALTER FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) SET search_path = pg_catalog, hr, pg_temp;

ALTER FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
ALTER FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) SET search_path = pg_catalog, hr, pg_temp;

ALTER FUNCTION hr."fnRevokePunchAdjustment"(UUID, INTEGER, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnRevokePunchAdjustment"(UUID, INTEGER, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnRevokePunchAdjustment"(UUID, INTEGER, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
ALTER FUNCTION hr."fnRevokePunchAdjustment"(UUID, INTEGER, TEXT, VARCHAR, VARCHAR) SET search_path = pg_catalog, hr, pg_temp;

COMMIT;
