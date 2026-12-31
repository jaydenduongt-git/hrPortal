-- 057_ensure_schedule_version.sql
-- Adds hr."fnEnsureScheduleVersion" so clicking '+' on any empty week
-- (2026, 2027, 2028, ...) automatically creates a clean 7-day DRAFT
-- coreSchedVersion for (branchCode, monday_of(attendanceDate)) and returns its versionId.

CREATE OR REPLACE FUNCTION hr."fnEnsureScheduleVersion"(
    p_branch_code     CHARACTER VARYING,
    p_attendance_date DATE,
    p_actor_email     CHARACTER VARYING,
    p_actor_role      CHARACTER VARYING
)
RETURNS BIGINT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role   VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email  VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_bc     VARCHAR(20) := UPPER(TRIM(COALESCE(p_branch_code, '')));
    v_bid    INTEGER;
    v_monday DATE;
    v_vid    BIGINT;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền tạo phiên bản lịch tuần.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;
    IF p_attendance_date IS NULL THEN
        RAISE EXCEPTION 'Ngày làm việc không hợp lệ.'
            USING ERRCODE = '22023';
    END IF;

    SELECT b."branchId" INTO v_bid
    FROM hr."coreBranch" b
    WHERE UPPER(b."branchCode") = v_bc
    LIMIT 1;
    IF v_bid IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy chi nhánh %.', v_bc
            USING ERRCODE = 'P0002';
    END IF;

    v_monday := p_attendance_date - (EXTRACT(ISODOW FROM p_attendance_date)::INTEGER - 1);

    PERFORM pg_advisory_xact_lock(hashtextextended('hr_ensure_sched_ver|' || v_bid::TEXT || '|' || v_monday::TEXT, 0));

    SELECT v."versionId" INTO v_vid
    FROM hr."coreSchedVersion" v
    WHERE v."branchId" = v_bid
      AND v."periodStart" = v_monday
    ORDER BY CASE WHEN v.status = 'PUBLISHED' THEN 0 ELSE 1 END, v."versionId" DESC
    LIMIT 1;

    IF v_vid IS NOT NULL THEN
        RETURN v_vid;
    END IF;

    INSERT INTO hr."coreSchedVersion" (
        "branchId", "periodStart", "horizonDays", status, "approvalStatus"
    ) VALUES (
        v_bid, v_monday, 7, 'DRAFT', 'DRAFT'
    )
    RETURNING "versionId" INTO v_vid;

    RETURN v_vid;
END $function$;

GRANT EXECUTE ON FUNCTION hr."fnEnsureScheduleVersion"(
    VARCHAR, DATE, VARCHAR, VARCHAR
) TO hr_portal_rw;
