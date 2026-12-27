-- 016_schedule_cell_edit.sql
-- Interactive Excel-like schedule cell editing with optimistic concurrency,
-- cross-branch overlap advisory lock, audit log, and REST gap warning.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Immutable audit trail for interactive DRAFT schedule edits
CREATE TABLE IF NOT EXISTS hr."coreShiftAssignmentAudit" (
    "auditId"        BIGSERIAL PRIMARY KEY,
    "assignmentId"   BIGINT NOT NULL,
    "versionId"      BIGINT NOT NULL,
    "attendanceDate" DATE NOT NULL,
    "shiftCode"      VARCHAR(50) NOT NULL,
    "oldEmployeeId"  BIGINT,
    "newEmployeeId"  BIGINT,
    "actionCode"     VARCHAR(20) NOT NULL CHECK ("actionCode" IN ('REASSIGN', 'CLEAR')),
    "actorEmail"     VARCHAR(120) NOT NULL,
    "actorRole"      VARCHAR(30) NOT NULL,
    "createdDate"    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

-- 2. Read-only view for interactive matrix grid (no LIMIT truncation — filtered by branch + periodStart)
CREATE OR REPLACE VIEW hr."vwScheduleMatrix" AS
SELECT
    a."assignmentId",
    a."versionId",
    v."status" AS "versionStatus",
    v."periodStart",
    a."attendanceDate",
    b."branchCode",
    t."shiftCode",
    t."startLocal" AS "shiftStartLocal",
    (t."startLocal" + MAKE_INTERVAL(mins => t."durationMin"))::TIME AS "shiftEndLocal",
    a."employeeId",
    e."employeeCode",
    e."displayName",
    a."origin",
    a."approvedBy",
    a."approvedDate"
FROM hr."coreShiftAssignment" a
JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
JOIN hr."coreBranch" b ON b."branchId" = COALESCE(a."workBranchId", v."branchId")
JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
ORDER BY t."startLocal" ASC, t."shiftCode" ASC, a."attendanceDate" ASC, e."employeeCode" ASC;

-- 3. SECURITY DEFINER RPC for atomic inline cell reassignment (cross-branch safe!)
CREATE OR REPLACE FUNCTION hr."fnUpdateScheduleCell"(
    p_assignment_id        BIGINT,
    p_expected_employee_id BIGINT,
    p_new_employee_code    VARCHAR,
    p_actor_email          VARCHAR,
    p_actor_role           VARCHAR
)
RETURNS TABLE (
    "assignmentId"    BIGINT,
    "employeeId"      BIGINT,
    "employeeCode"    VARCHAR,
    "displayName"     TEXT,
    "origin"          VARCHAR,
    "actionCode"      VARCHAR,
    "restWarnings"    INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30);
    v_email     VARCHAR(120);
    v_cur       RECORD;
    v_ver       RECORD;
    v_shift     VARCHAR(50);
    v_period_st VARCHAR(20);
    v_new_emp   RECORD;
    v_overlap   BOOLEAN;
    v_warnings  INTEGER := 0;
    v_new_code  VARCHAR(50);
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền chỉnh sửa lịch.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;

    SELECT a.* INTO v_cur
    FROM hr."coreShiftAssignment" a
    WHERE a."assignmentId" = p_assignment_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy ca #% (có thể đã bị xóa).', p_assignment_id
            USING ERRCODE = 'P0002';
    END IF;

    IF v_cur."employeeId" <> p_expected_employee_id THEN
        RAISE EXCEPTION 'Ca đã được người khác cập nhật trước đó. Vui lòng tải lại trang.'
            USING ERRCODE = '40001';
    END IF;

    SELECT * INTO v_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = v_cur."versionId";
    IF v_ver."status" <> 'DRAFT' THEN
        RAISE EXCEPTION 'Chỉ được sửa bản DRAFT (bản hiện tại: %).', v_ver."status"
            USING ERRCODE = '55000';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', v_cur."attendanceDate")::DATE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Không thể sửa lịch thuộc kỳ lương đã khóa (LOCKED).'
            USING ERRCODE = '55000';
    END IF;

    SELECT t."shiftCode" INTO v_shift
    FROM hr."coreShiftTemplate" t
    WHERE t."templateId" = v_cur."templateId";

    v_new_code := NULLIF(UPPER(BTRIM(COALESCE(p_new_employee_code, ''))), '');

    -- Case A: clear/remove employee from this DRAFT cell (logged in audit table!)
    IF v_new_code IS NULL THEN
        INSERT INTO hr."coreShiftAssignmentAudit" (
            "assignmentId", "versionId", "attendanceDate", "shiftCode",
            "oldEmployeeId", "newEmployeeId", "actionCode", "actorEmail", "actorRole"
        ) VALUES (
            v_cur."assignmentId", v_cur."versionId", v_cur."attendanceDate", v_shift,
            v_cur."employeeId", NULL, 'CLEAR', v_email, v_role
        );
        DELETE FROM hr."coreShiftAssignment" AS d WHERE d."assignmentId" = v_cur."assignmentId";
        RETURN QUERY SELECT
            v_cur."assignmentId", NULL::BIGINT, NULL::VARCHAR, NULL::TEXT,
            'CLEARED'::VARCHAR, 'CLEAR'::VARCHAR, 0;
        RETURN;
    END IF;

    -- Case B: reassign to another employee
    SELECT e."employeeId", e."employeeCode", e."displayName"
      INTO v_new_emp
    FROM hr."coreEmployee" e
    WHERE e."isCurrent" = TRUE AND UPPER(e."employeeCode") = v_new_code
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên %.', v_new_code
            USING ERRCODE = 'P0002';
    END IF;

    -- Serialize cross-branch edits for this employee
    PERFORM pg_advisory_xact_lock(hashtextextended('hr_sched_emp|' || v_new_emp."employeeId"::TEXT, 0));

    -- Cross-branch overlap check across ALL active/draft versions of the same week
    SELECT EXISTS (
        SELECT 1
        FROM hr."coreShiftAssignment" other
        JOIN hr."coreSchedVersion" ov ON ov."versionId" = other."versionId"
        WHERE other."assignmentId" <> v_cur."assignmentId"
          AND other."employeeId" = v_new_emp."employeeId"
          AND ov."periodStart" = v_ver."periodStart"
          AND ov."status" IN ('DRAFT', 'PUBLISHED')
          AND other."period" && v_cur."period"
    ) INTO v_overlap;
    IF v_overlap THEN
        RAISE EXCEPTION 'Trùng giờ ca: % đã có ca khác trùng khung giờ ngày % (có thể ở chi nhánh khác).',
            v_new_emp."employeeCode", v_cur."attendanceDate"
            USING ERRCODE = '23P01';
    END IF;

    UPDATE hr."coreShiftAssignment" AS a
    SET "employeeId"   = v_new_emp."employeeId",
        "origin"       = 'OVERRIDE',
        "approvedBy"   = v_email,
        "approvedDate" = clock_timestamp()
    WHERE a."assignmentId" = v_cur."assignmentId";

    INSERT INTO hr."coreShiftAssignmentAudit" (
        "assignmentId", "versionId", "attendanceDate", "shiftCode",
        "oldEmployeeId", "newEmployeeId", "actionCode", "actorEmail", "actorRole"
    ) VALUES (
        v_cur."assignmentId", v_cur."versionId", v_cur."attendanceDate", v_shift,
        v_cur."employeeId", v_new_emp."employeeId", 'REASSIGN', v_email, v_role
    );

    SELECT COUNT(*)::INTEGER INTO v_warnings
    FROM hr."fnCheckScheduleRestGap"(v_cur."versionId") rg
    WHERE rg."employeeId" = v_new_emp."employeeId";

    RETURN QUERY SELECT
        v_cur."assignmentId",
        v_new_emp."employeeId",
        v_new_emp."employeeCode"::VARCHAR,
        v_new_emp."displayName"::TEXT,
        'OVERRIDE'::VARCHAR,
        'REASSIGN'::VARCHAR,
        v_warnings;
END $$;

-- 4. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreShiftAssignment", hr."coreSchedVersion", hr."coreBranch", hr."coreShiftTemplate" TO hr_owner;
ALTER VIEW hr."vwScheduleMatrix" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleMatrix" TO hr_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON hr."coreShiftAssignment" TO hr_adjust_owner;
GRANT SELECT, INSERT ON hr."coreShiftAssignmentAudit" TO hr_adjust_owner;
GRANT SELECT ON hr."coreSchedVersion", hr."coreShiftTemplate", hr."corePayrollPeriod", hr."coreEmployee" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreShiftAssignmentAudit_auditId_seq" TO hr_adjust_owner;

ALTER FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
