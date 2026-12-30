-- 053_excel_replace_scratch.sql
-- Adds 'REPLACE_SCRATCH' import style support for "reinsert from scratch"
-- inside Import Excel on /lich:
--   1. Relaxes coreSchedExcelImportBatch importStyle check to include 'REPLACE_SCRATCH'.
--   2. Adds hr."fnClearScheduleVersionForScratch" to delete all unlocked assignments
--      of a (versionId, scheduleGroup) or full version, strictly respecting day locks
--      and LOCKED payroll periods (fail-closed).
--   3. Adds hr."fnClearPendingUnresolvedForVersion" to reset stale PENDING unresolved rows
--      for that version before inserting the fresh Excel import results.

ALTER TABLE hr."coreSchedExcelImportBatch"
    DROP CONSTRAINT IF EXISTS "coreSchedExcelImportBatch_importStyle_check";

ALTER TABLE hr."coreSchedExcelImportBatch"
    ADD CONSTRAINT "coreSchedExcelImportBatch_importStyle_check"
    CHECK ("importStyle" IN ('MERGE_EMPTY', 'UPSERT_DIFF', 'REPLACE_DRAFT', 'REPLACE_SCRATCH'));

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
    v_deleted INTEGER := 0;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền xóa và nạp lại lịch.', v_role USING ERRCODE = '42501';
    END IF;

    PERFORM set_config('hr.actor_role', v_role, TRUE);

    SELECT * INTO v_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_version_id
    FOR SHARE;
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    IF v_ver."status" = 'LOCKED' THEN
        RETURN 0;
    END IF;
    IF v_ver."status" <> 'DRAFT' AND v_role NOT IN ('HR', 'FOUNDER') THEN
        RETURN 0;
    END IF;

    -- Delete ONLY assignments on unlocked days and OPEN payroll months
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

CREATE OR REPLACE FUNCTION hr."fnClearPendingUnresolvedForVersion"(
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
    v_role  VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_cnt   INTEGER := 0;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền làm mới danh sách chưa gắn mã.', v_role USING ERRCODE = '42501';
    END IF;
    UPDATE hr."coreSchedUnresolvedEmployee"
    SET "status"       = 'DISMISSED',
        "resolvedBy"   = v_email,
        "resolvedDate" = clock_timestamp()
    WHERE "versionId" = p_version_id
      AND "status" = 'PENDING';
    GET DIAGNOSTICS v_cnt = ROW_COUNT;
    RETURN v_cnt;
END $function$;

GRANT EXECUTE ON FUNCTION hr."fnClearScheduleVersionForScratch"(BIGINT, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnClearPendingUnresolvedForVersion"(BIGINT, VARCHAR, VARCHAR) TO hr_portal_rw;
