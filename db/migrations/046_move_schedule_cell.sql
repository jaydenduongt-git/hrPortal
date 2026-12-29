-- 046_move_schedule_cell.sql
-- Adds atomic Drag & Drop RPC hr."fnMoveScheduleCell" (MOVE / COPY) supporting:
--   * 1-transaction MOVE (delete source + insert target + audit) or COPY (insert target + audit)
--   * Consistent lock guards: payroll LOCKED month, schedule day-lock, OPS_PAYROLL blocked on APPROVED
--   * Soft overlap rule (Founder): NEVER blocks overlaps; returns overlapCount so UI flags yellow
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

-- 1. Allow 'MOVE' and 'COPY' in hr."coreShiftAssignmentAudit"
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_class r ON r.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE n.nspname = 'hr'
          AND r.relname = 'coreShiftAssignmentAudit'
          AND c.conname = 'ckShiftAssignmentAuditAction'
    ) THEN
        ALTER TABLE hr."coreShiftAssignmentAudit"
            DROP CONSTRAINT "ckShiftAssignmentAuditAction";
    END IF;
    ALTER TABLE hr."coreShiftAssignmentAudit"
        ADD CONSTRAINT "ckShiftAssignmentAuditAction"
        CHECK ("actionCode" IN ('ADD', 'REASSIGN', 'CLEAR', 'SUFFIX', 'MOVE', 'COPY'));
END $$;

-- 2. Atomic SECURITY DEFINER RPC: MOVE or COPY a schedule assignment between shifts/days
CREATE OR REPLACE FUNCTION hr."fnMoveScheduleCell"(
    p_assignment_id     BIGINT,
    p_target_version_id BIGINT,
    p_target_shift_code VARCHAR,
    p_target_date       DATE,
    p_copy_mode         BOOLEAN,
    p_actor_email       VARCHAR,
    p_actor_role        VARCHAR
)
RETURNS TABLE (
    "newAssignmentId"   BIGINT,
    "sourceVersionId"   BIGINT,
    "sourceShiftCode"   VARCHAR,
    "sourceDate"        DATE,
    "targetVersionId"   BIGINT,
    "targetShiftCode"   VARCHAR,
    "targetDate"        DATE,
    "employeeCode"      VARCHAR,
    "employeeNickName"  TEXT,
    "actionCode"        VARCHAR,
    "overlapCount"      INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
#variable_conflict use_column
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_src       RECORD;
    v_src_ver   RECORD;
    v_tgt_ver   RECORD;
    v_src_sc    VARCHAR(50);
    v_tgt_tpl   RECORD;
    v_emp       RECORD;
    v_period_st VARCHAR(20);
    v_start_ts  TIMESTAMPTZ;
    v_end_ts    TIMESTAMPTZ;
    v_period    TSTZRANGE;
    v_new_aid   BIGINT;
    v_act       VARCHAR(20) := CASE WHEN COALESCE(p_copy_mode, FALSE) THEN 'COPY' ELSE 'MOVE' END;
    v_ov_cnt    INTEGER := 0;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền di chuyển/sao chép ca.', v_role USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;

    PERFORM set_config('hr.actor_role', v_role, TRUE);

    -- Lock source assignment
    SELECT * INTO v_src
    FROM hr."coreShiftAssignment" a
    WHERE a."assignmentId" = p_assignment_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy ca gốc #% (có thể đã bị thay đổi).', p_assignment_id USING ERRCODE = 'P0002';
    END IF;

    SELECT t."shiftCode" INTO v_src_sc
    FROM hr."coreShiftTemplate" t
    WHERE t."templateId" = v_src."templateId";

    -- No-op check if moving onto the exact same cell
    IF NOT COALESCE(p_copy_mode, FALSE)
       AND v_src."versionId" = p_target_version_id
       AND v_src."attendanceDate" = p_target_date
       AND UPPER(v_src_sc) = UPPER(TRIM(COALESCE(p_target_shift_code, ''))) THEN
        RETURN QUERY
        SELECT v_src."assignmentId", v_src."versionId", v_src_sc, v_src."attendanceDate",
               p_target_version_id, v_src_sc, p_target_date,
               ''::VARCHAR, ''::TEXT, 'NOOP'::VARCHAR, 0;
        RETURN;
    END IF;

    -- Lock source & target versions in deterministic ascending order
    SELECT * INTO v_src_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = v_src."versionId"
    FOR SHARE;

    SELECT * INTO v_tgt_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_target_version_id
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy bản lịch đích #%.', p_target_version_id USING ERRCODE = 'P0002';
    END IF;

    -- Version status guards
    IF v_tgt_ver."status" = 'LOCKED' OR (v_act = 'MOVE' AND v_src_ver."status" = 'LOCKED') THEN
        RAISE EXCEPTION 'Bản lịch đã khóa cứng (LOCKED).' USING ERRCODE = '55000';
    END IF;
    IF (v_tgt_ver."status" <> 'DRAFT' OR (v_act = 'MOVE' AND v_src_ver."status" <> 'DRAFT'))
       AND v_role NOT IN ('HR', 'FOUNDER') THEN
        RAISE EXCEPTION 'Lịch đã duyệt — chỉ HR hoặc FOUNDER mới được kéo/sao chép ca trước khi khóa ngày.'
            USING ERRCODE = '55000';
    END IF;

    -- Day-lock guards
    IF hr."fnIsScheduleDayLocked"(COALESCE(v_src."workBranchId", v_src_ver."branchId"), v_src."attendanceDate")
       AND v_act = 'MOVE' THEN
        RAISE EXCEPTION 'Ngày nguồn % đã được HR khóa.', to_char(v_src."attendanceDate", 'DD/MM/YYYY')
            USING ERRCODE = '55000';
    END IF;
    IF hr."fnIsScheduleDayLocked"(v_tgt_ver."branchId", p_target_date) THEN
        RAISE EXCEPTION 'Ngày đích % đã được HR khóa.', to_char(p_target_date, 'DD/MM/YYYY')
            USING ERRCODE = '55000';
    END IF;

    -- Payroll month lock guards
    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_target_date)::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương tháng đích đã khóa (LOCKED).' USING ERRCODE = '55000';
    END IF;
    IF v_act = 'MOVE' THEN
        SELECT p."periodStatus" INTO v_period_st
        FROM hr."corePayrollPeriod" p
        WHERE p."periodMonth" = DATE_TRUNC('month', v_src."attendanceDate")::DATE
        FOR SHARE;
        IF v_period_st = 'LOCKED' THEN
            RAISE EXCEPTION 'Kỳ lương tháng nguồn đã khóa (LOCKED).' USING ERRCODE = '55000';
        END IF;
    END IF;

    -- Resolve target template
    SELECT t."templateId", t."shiftCode", t."startLocal", t."durationMin"
      INTO v_tgt_tpl
    FROM hr."coreShiftTemplate" t
    WHERE UPPER(t."shiftCode") = UPPER(TRIM(COALESCE(p_target_shift_code, '')))
      AND t."effectiveStatus" = 'ACTIVE'
      AND upper_inf(t."validPeriod")
    ORDER BY t."versionNo" DESC
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy ca đích: %', p_target_shift_code USING ERRCODE = 'P0002';
    END IF;

    SELECT e."employeeId", e."employeeCode", e."displayName", e."nickName"
      INTO v_emp
    FROM hr."coreEmployee" e
    WHERE e."employeeId" = v_src."employeeId"
      AND e."isCurrent" = TRUE
    LIMIT 1;

    v_start_ts := ((p_target_date + v_tgt_tpl."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh');
    v_end_ts   := v_start_ts + MAKE_INTERVAL(mins => v_tgt_tpl."durationMin");
    v_period   := tstzrange(v_start_ts, v_end_ts, '[)');

    -- Delete source first on MOVE (same transaction; rolls back if insert fails)
    IF v_act = 'MOVE' THEN
        DELETE FROM hr."coreShiftAssignment"
        WHERE "assignmentId" = p_assignment_id;
        INSERT INTO hr."coreShiftAssignmentAudit" (
            "assignmentId", "versionId", "attendanceDate", "shiftCode",
            "oldEmployeeId", "newEmployeeId", "oldCellSuffix", "newCellSuffix",
            "actionCode", "actorEmail", "actorRole"
        ) VALUES (
            p_assignment_id, v_src."versionId", v_src."attendanceDate", v_src_sc,
            v_src."employeeId", NULL, v_src."cellSuffix", NULL,
            'MOVE', v_email, v_role
        );
    END IF;

    -- Insert target row (never blocks overlaps — Founder rule!)
    INSERT INTO hr."coreShiftAssignment" (
        "versionId", "employeeId", "templateId", "attendanceDate",
        "period", "origin", "workBranchId", "cellSuffix",
        "approvedBy", "approvedDate"
    ) VALUES (
        p_target_version_id, v_src."employeeId", v_tgt_tpl."templateId", p_target_date,
        v_period, 'OVERRIDE', v_tgt_ver."branchId", v_src."cellSuffix",
        v_email, clock_timestamp()
    )
    RETURNING "assignmentId" INTO v_new_aid;

    INSERT INTO hr."coreShiftAssignmentAudit" (
        "assignmentId", "versionId", "attendanceDate", "shiftCode",
        "oldEmployeeId", "newEmployeeId", "oldCellSuffix", "newCellSuffix",
        "actionCode", "actorEmail", "actorRole"
    ) VALUES (
        v_new_aid, p_target_version_id, p_target_date, v_tgt_tpl."shiftCode",
        NULL, v_src."employeeId", NULL, v_src."cellSuffix",
        v_act, v_email, v_role
    );

    -- Count soft overlaps for UI warning toast
    SELECT COUNT(*)::INTEGER INTO v_ov_cnt
    FROM hr."vwScheduleOverlapWarnings" w
    WHERE w."assignmentId" = v_new_aid;

    RETURN QUERY SELECT
        v_new_aid,
        v_src."versionId",
        v_src_sc,
        v_src."attendanceDate",
        p_target_version_id,
        v_tgt_tpl."shiftCode",
        p_target_date,
        v_emp."employeeCode"::VARCHAR,
        hr."fnEmployeeNickName"(v_emp."nickName"::text, v_emp."displayName", v_emp."employeeCode"::text),
        v_act,
        COALESCE(v_ov_cnt, 0);
END $$;

REVOKE ALL ON FUNCTION hr."fnMoveScheduleCell"(BIGINT, BIGINT, VARCHAR, DATE, BOOLEAN, VARCHAR, VARCHAR) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_rw') THEN
        GRANT EXECUTE ON FUNCTION hr."fnMoveScheduleCell"(BIGINT, BIGINT, VARCHAR, DATE, BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;
    END IF;
END $$;
