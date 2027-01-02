-- Migration 086: Fix fnClearScheduleSlotForReplace to match ALL SCD2 template versions
-- using hr."fnShiftKey"(shiftCode) (consistent with fnAddScheduleCell), preventing stale
-- templateId rows from surviving REPLACE_DRAFT and causing duplicates.
-- Preserves SECURITY DEFINER, hr_adjust_owner, pinned search_path, and least-privilege GRANTs.

BEGIN;

CREATE OR REPLACE FUNCTION hr."fnLockScheduleVersionForImport"(
    p_version_id BIGINT,
    p_actor_role VARCHAR
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền khóa phiên bản lịch để nhập.', v_role USING ERRCODE = '42501';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('drive-import-ver:' || p_version_id::TEXT, 0));
    PERFORM 1
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_version_id
    FOR UPDATE;
END $function$;

ALTER FUNCTION hr."fnLockScheduleVersionForImport"(BIGINT, VARCHAR)
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnLockScheduleVersionForImport"(BIGINT, VARCHAR)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnLockScheduleVersionForImport"(BIGINT, VARCHAR)
    TO hr_portal_rw;

CREATE OR REPLACE FUNCTION hr."fnClearScheduleSlotForReplace"(
    p_version_id      BIGINT,
    p_shift_code      VARCHAR,
    p_attendance_date DATE,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_ver       RECORD;
    v_period_st VARCHAR(20);
    v_shift_key TEXT;
    v_lock_bid  INTEGER;
    v_deleted   INTEGER := 0;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền thay thế lịch.', v_role USING ERRCODE = '42501';
    END IF;

    PERFORM set_config('hr.actor_role', v_role, TRUE);
    LOCK TABLE hr."corePayrollPeriod" IN SHARE MODE;

    SELECT * INTO v_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_version_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    IF v_ver."status" = 'LOCKED' THEN
        RETURN 0;
    END IF;
    IF v_ver."status" <> 'DRAFT' AND v_role NOT IN ('HR', 'FOUNDER') THEN
        RAISE EXCEPTION 'Phiên bản không ở trạng thái DRAFT; chỉ HR hoặc FOUNDER được thay thế toàn bộ.' USING ERRCODE = '42501';
    END IF;

    v_shift_key := hr."fnShiftKey"(TRIM(COALESCE(p_shift_code, '')));
    IF v_shift_key = '' THEN
        RETURN 0;
    END IF;

    -- Synchronize with fnToggleScheduleDayLock in deterministic ascending branchId order.
    FOR v_lock_bid IN
        SELECT DISTINCT bid
        FROM (
            SELECT v_ver."branchId" AS bid
            UNION ALL
            SELECT COALESCE(a."workBranchId", v_ver."branchId") AS bid
            FROM hr."coreShiftAssignment" a
            JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
            WHERE a."versionId" = p_version_id
              AND a."attendanceDate" = p_attendance_date
              AND hr."fnShiftKey"(t."shiftCode"::text) = v_shift_key
        ) s
        ORDER BY bid
    LOOP
        PERFORM pg_advisory_xact_lock(
            hashtextextended('hr_sched_day_lock|' || v_lock_bid::TEXT || '|' || p_attendance_date::TEXT, 0)
        );
    END LOOP;

    IF hr."fnIsScheduleDayLocked"(v_ver."branchId", p_attendance_date) THEN
        RETURN 0;
    END IF;
    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE;
    IF v_period_st = 'LOCKED' THEN
        RETURN 0;
    END IF;

    IF v_role NOT IN ('HR', 'FOUNDER') AND EXISTS (
        SELECT 1
        FROM hr."coreBranchShift" bs
        JOIN hr."coreSchedGroupApproval" ga
          ON ga."versionId" = p_version_id
         AND ga."scheduleGroup" = bs."scheduleGroup"
         AND ga."approvalStatus" IN ('APPROVED', 'PENDING_APPROVAL')
        WHERE bs."branchId" = v_ver."branchId"
          AND bs."shiftKey" = v_shift_key
          AND upper_inf(bs."validPeriod")
    ) THEN
        RAISE EXCEPTION 'Nhóm lịch đã duyệt hoặc đang chờ duyệt; chỉ HR hoặc FOUNDER được thay thế.' USING ERRCODE = '42501';
    END IF;

    DELETE FROM hr."coreShiftAssignment" a
    USING hr."coreShiftTemplate" t
    WHERE a."versionId" = p_version_id
      AND a."templateId" = t."templateId"
      AND a."attendanceDate" = p_attendance_date
      AND hr."fnShiftKey"(t."shiftCode"::text) = v_shift_key
      AND NOT hr."fnIsScheduleDayLocked"(COALESCE(a."workBranchId", v_ver."branchId"), a."attendanceDate");
    GET DIAGNOSTICS v_deleted = ROW_COUNT;
    RETURN v_deleted;
END $function$;

GRANT SELECT ON TABLE hr."coreBranchShift", hr."coreSchedGroupApproval", hr."coreSchedVersion", hr."corePayrollPeriod", hr."coreShiftTemplate" TO hr_adjust_owner;
GRANT SELECT, DELETE ON TABLE hr."coreShiftAssignment" TO hr_adjust_owner;
ALTER FUNCTION hr."fnClearScheduleSlotForReplace"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR)
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnClearScheduleSlotForReplace"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnClearScheduleSlotForReplace"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR)
    TO hr_portal_rw;

-- Also lock FOR UPDATE and guard APPROVED/PENDING_APPROVAL groups atomically in fnClearScheduleVersionForScratch.
CREATE OR REPLACE FUNCTION hr."fnClearScheduleVersionForScratch"(
    p_version_id  BIGINT,
    p_actor_email VARCHAR,
    p_actor_role  VARCHAR
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role    VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_ver     RECORD;
    v_lk_row  RECORD;
    v_deleted INTEGER := 0;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền xóa và nạp lại lịch.', v_role USING ERRCODE = '42501';
    END IF;

    PERFORM set_config('hr.actor_role', v_role, TRUE);
    LOCK TABLE hr."corePayrollPeriod" IN SHARE MODE;

    SELECT * INTO v_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_version_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    IF v_ver."status" = 'LOCKED' THEN
        RETURN 0;
    END IF;
    IF v_ver."status" <> 'DRAFT' AND v_role NOT IN ('HR', 'FOUNDER') THEN
        RAISE EXCEPTION 'Phiên bản không ở trạng thái DRAFT; chỉ HR hoặc FOUNDER được thay thế toàn bộ.' USING ERRCODE = '42501';
    END IF;
    IF v_role NOT IN ('HR', 'FOUNDER') AND EXISTS (
        SELECT 1
        FROM hr."coreSchedGroupApproval" ga
        WHERE ga."versionId" = p_version_id
          AND ga."approvalStatus" IN ('APPROVED', 'PENDING_APPROVAL')
    ) THEN
        RAISE EXCEPTION 'Phiên bản có nhóm lịch đã duyệt hoặc đang chờ duyệt; chỉ HR hoặc FOUNDER được thay thế toàn bộ.' USING ERRCODE = '42501';
    END IF;

    IF v_ver."periodStart" IS NULL OR COALESCE(v_ver."horizonDays", 7) > 7 OR EXISTS (
        SELECT 1
        FROM hr."coreShiftAssignment" a
        WHERE a."versionId" = p_version_id
          AND (
              a."attendanceDate" < v_ver."periodStart"
              OR a."attendanceDate" >= v_ver."periodStart" + 7
          )
    ) THEN
        RAISE EXCEPTION 'Không thể REPLACE_SCRATCH trên phiên bản nhiều tuần hoặc lệch periodStart (horizonDays=%).', COALESCE(v_ver."horizonDays", 0) USING ERRCODE = '22023';
    END IF;

    -- Synchronize with fnToggleScheduleDayLock in deterministic ascending (branchId, attendanceDate) order.
    FOR v_lk_row IN
        SELECT DISTINCT
            COALESCE(a."workBranchId", v_ver."branchId") AS bid,
            a."attendanceDate" AS adate
        FROM hr."coreShiftAssignment" a
        WHERE a."versionId" = p_version_id
        ORDER BY bid, adate
    LOOP
        PERFORM pg_advisory_xact_lock(
            hashtextextended('hr_sched_day_lock|' || v_lk_row.bid::TEXT || '|' || v_lk_row.adate::TEXT, 0)
        );
    END LOOP;

    DELETE FROM hr."coreShiftAssignment" a
    WHERE a."versionId" = p_version_id
      AND NOT hr."fnIsScheduleDayLocked"(COALESCE(a."workBranchId", v_ver."branchId"), a."attendanceDate")
      AND NOT EXISTS (
          SELECT 1 FROM hr."corePayrollPeriod" p
          WHERE p."periodMonth" = DATE_TRUNC('month', a."attendanceDate")::DATE
            AND p."periodStatus" = 'LOCKED'
      );
    GET DIAGNOSTICS v_deleted = ROW_COUNT;

    RETURN v_deleted;
END $function$;

ALTER FUNCTION hr."fnClearScheduleVersionForScratch"(BIGINT, VARCHAR, VARCHAR)
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnClearScheduleVersionForScratch"(BIGINT, VARCHAR, VARCHAR)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnClearScheduleVersionForScratch"(BIGINT, VARCHAR, VARCHAR)
    TO hr_portal_rw;

-- Synchronize fnToggleScheduleDayLock with fnClearScheduleSlotForReplace & fnClearScheduleVersionForScratch.
CREATE OR REPLACE FUNCTION hr."fnToggleScheduleDayLock"(
    p_branch_code     character varying,
    p_attendance_date date,
    p_lock            boolean,
    p_actor_email     character varying,
    p_actor_role      character varying
)
RETURNS TABLE(
    "branchCode"     character varying,
    "attendanceDate" date,
    "isLocked"       boolean,
    "actionCode"     character varying,
    "actorEmail"     character varying,
    "actionDate"     timestamp with time zone
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role      VARCHAR(30);
    v_email     VARCHAR(120);
    v_bc        VARCHAR(20);
    v_bid       INTEGER;
    v_period_st VARCHAR(20);
    v_now       TIMESTAMPTZ := clock_timestamp();
    v_today_vn  DATE := (clock_timestamp() AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE;
    v_action    VARCHAR(10);
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Chỉ FOUNDER (Admin) hoặc HR mới có quyền khóa/mở khóa ngày.'
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;
    IF p_attendance_date IS NULL OR p_attendance_date >= v_today_vn THEN
        RAISE EXCEPTION 'Chỉ được khóa/mở khóa các ngày trước hôm nay (< %).', v_today_vn
            USING ERRCODE = '22023';
    END IF;

    v_bc := UPPER(BTRIM(COALESCE(p_branch_code, '')));
    SELECT b."branchId" INTO v_bid
    FROM hr."coreBranch" b
    WHERE UPPER(b."branchCode") = v_bc;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy chi nhánh %.', v_bc
            USING ERRCODE = 'P0002';
    END IF;

    LOCK TABLE hr."corePayrollPeriod" IN SHARE MODE;
    PERFORM pg_advisory_xact_lock(
        hashtextextended('hr_sched_day_lock|' || v_bid::TEXT || '|' || p_attendance_date::TEXT, 0)
    );

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương tháng % đã chốt khóa (LOCKED). Không thể thay đổi khóa ngày.',
            TO_CHAR(DATE_TRUNC('month', p_attendance_date)::DATE, 'MM/YYYY')
            USING ERRCODE = '55000';
    END IF;

    v_action := CASE WHEN p_lock THEN 'LOCK' ELSE 'UNLOCK' END;

    INSERT INTO hr."coreScheduleDayLock" (
        "branchId", "attendanceDate", "isLocked",
        "lockedBy", "lockedDate", "unlockedBy", "unlockedDate"
    ) VALUES (
        v_bid, p_attendance_date, p_lock,
        CASE WHEN p_lock THEN v_email ELSE NULL END,
        CASE WHEN p_lock THEN v_now ELSE NULL END,
        CASE WHEN NOT p_lock THEN v_email ELSE NULL END,
        CASE WHEN NOT p_lock THEN v_now ELSE NULL END
    )
    ON CONFLICT ON CONSTRAINT "coreScheduleDayLock_pkey" DO UPDATE SET
        "isLocked"     = p_lock,
        "lockedBy"     = CASE WHEN p_lock THEN v_email ELSE hr."coreScheduleDayLock"."lockedBy" END,
        "lockedDate"   = CASE WHEN p_lock THEN v_now ELSE hr."coreScheduleDayLock"."lockedDate" END,
        "unlockedBy"   = CASE WHEN NOT p_lock THEN v_email ELSE hr."coreScheduleDayLock"."unlockedBy" END,
        "unlockedDate" = CASE WHEN NOT p_lock THEN v_now ELSE hr."coreScheduleDayLock"."unlockedDate" END;

    INSERT INTO hr."coreScheduleDayLockAudit" (
        "branchId", "attendanceDate", "actionCode", "actorEmail", "actorRole"
    ) VALUES (
        v_bid, p_attendance_date, v_action, v_email, v_role
    );

    RETURN QUERY SELECT v_bc, p_attendance_date, p_lock, v_action, v_email, v_now;
END $function$;

ALTER FUNCTION hr."fnToggleScheduleDayLock"(character varying, date, boolean, character varying, character varying)
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnToggleScheduleDayLock"(character varying, date, boolean, character varying, character varying)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnToggleScheduleDayLock"(character varying, date, boolean, character varying, character varying)
    TO hr_portal_rw;

COMMIT;
