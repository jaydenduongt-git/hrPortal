-- 061_attendance_decision_draft_status.sql
-- Ensure the "Lưu" button on /duyet-cong/so-bo ONLY saves draft flags/notes
-- (status = 'DRAFT') without queueing the row into "Chờ: N" / "✓ Duyệt hết (N)".
-- "PENDING" is reserved for rows explicitly submitted for approval.

BEGIN;

ALTER TABLE hr."coreAttendanceReviewDecision"
    DROP CONSTRAINT IF EXISTS "coreAttendanceReviewDecision_status_check";

ALTER TABLE hr."coreAttendanceReviewDecision"
    ADD CONSTRAINT "coreAttendanceReviewDecision_status_check"
    CHECK (status::text = ANY (ARRAY['DRAFT', 'PENDING', 'APPROVED', 'REVOKED']::text[]));

CREATE OR REPLACE FUNCTION hr."fnRecordAttendanceDecision"(
    p_employee_code character varying,
    p_attendance_date date,
    p_shift_code character varying,
    p_expected_rev integer,
    p_allow_early boolean,
    p_allow_late boolean,
    p_extra_shift boolean,
    p_note text,
    p_actor_email character varying,
    p_actor_role character varying
)
RETURNS TABLE(
    "decisionId" bigint,
    "employeeCode" character varying,
    "attendanceDate" date,
    "shiftCode" character varying,
    revision integer,
    "decisionStatus" character varying,
    "allowEarly" boolean,
    "allowLate" boolean,
    "extraShiftFlag" boolean,
    note text
)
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
        'DRAFT', 'PORTAL', v_email, v_role, v_now,
        v_now
    ) RETURNING ins."decisionId" INTO v_new_id;

    RETURN QUERY SELECT
        v_new_id, v_code, p_attendance_date, v_shift, v_new_rev, 'DRAFT'::VARCHAR,
        COALESCE(p_allow_early, FALSE), COALESCE(p_allow_late, FALSE), COALESCE(p_extra_shift, FALSE), v_note;
END $function$;

COMMIT;
