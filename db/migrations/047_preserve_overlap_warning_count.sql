-- Migration 047: Preserve cross-branch overlap warning count in fnAddScheduleCell & fnUpdateScheduleCell
-- Root cause: Migration 043 incremented v_warnings when v_overlap was TRUE, then immediately
-- overwritten v_warnings with `SELECT COUNT(*)::INTEGER INTO v_warnings FROM fnCheckScheduleRestGap(...)`.
-- When an employee had a cross-branch overlap without a rest-gap warning, restWarnings returned 0.
-- Fix: add the rest-gap count to v_warnings instead of overwriting it.
-- Rollback: re-apply the fnAddScheduleCell and fnUpdateScheduleCell definitions from Migration 043.

BEGIN;

SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE FUNCTION hr."fnAddScheduleCell"(
    p_version_id bigint,
    p_shift_code character varying,
    p_attendance_date date,
    p_employee_code character varying,
    p_cell_suffix character varying,
    p_actor_email character varying,
    p_actor_role character varying
)
 RETURNS TABLE(
    "assignmentId" bigint,
    "employeeId" bigint,
    "employeeCode" character varying,
    "employeeNickName" text,
    "displayName" text,
    "cellSuffix" character varying,
    origin character varying,
    "actionCode" character varying,
    "restWarnings" integer
 )
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_role         VARCHAR(30);
    v_email        VARCHAR(120);
    v_ver          RECORD;
    v_ver_branch   VARCHAR(20);
    v_period_st    VARCHAR(20);
    v_shift_key    TEXT;
    v_cat_branch   INTEGER;
    v_cat_has_rows BOOLEAN;
    v_tpl          RECORD;
    v_emp          RECORD;
    v_pref_nick    TEXT;
    v_emp_code     VARCHAR(50);
    v_suffix       TEXT;
    v_nick         TEXT;
    v_start_ts     TIMESTAMPTZ;
    v_end_ts       TIMESTAMPTZ;
    v_period       TSTZRANGE;
    v_overlap      BOOLEAN;
    v_new_aid      BIGINT;
    v_warnings     INTEGER := 0;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền thêm ca lịch.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_version_id
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy bản lịch #%.', p_version_id
            USING ERRCODE = 'P0002';
    END IF;
    PERFORM set_config('hr.actor_role', v_role, TRUE);
    IF v_ver."status" = 'LOCKED' THEN
        RAISE EXCEPTION 'Bản lịch đã khóa cứng (LOCKED).'
            USING ERRCODE = '55000';
    END IF;
    IF v_ver."status" <> 'DRAFT' AND v_role NOT IN ('HR', 'FOUNDER') THEN
        RAISE EXCEPTION 'Lịch đã duyệt — chỉ HR hoặc FOUNDER mới được chỉnh sửa trước khi khóa ngày.'
            USING ERRCODE = '55000';
    END IF;

    IF hr."fnIsScheduleDayLocked"(v_ver."branchId", p_attendance_date) THEN
        RAISE EXCEPTION 'Ngày % đã được HR khóa (LOCKED). Mở khóa ngày trước khi thêm ca.',
            to_char(p_attendance_date, 'DD/MM/YYYY')
            USING ERRCODE = '55000';
    END IF;

    SELECT b."branchCode" INTO v_ver_branch
    FROM hr."coreBranch" b
    WHERE b."branchId" = v_ver."branchId";

    IF p_attendance_date < v_ver."periodStart"
       OR p_attendance_date >= (v_ver."periodStart" + v_ver."horizonDays") THEN
        RAISE EXCEPTION 'Ngày % nằm ngoài phạm vi bản lịch (% → %).',
            p_attendance_date, v_ver."periodStart", (v_ver."periodStart" + v_ver."horizonDays" - 1)
            USING ERRCODE = '22023';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Không thể thêm ca vào kỳ lương đã khóa (LOCKED).'
            USING ERRCODE = '55000';
    END IF;

    v_shift_key := hr."fnShiftKey"(p_shift_code);
    IF v_shift_key = '' THEN
        RAISE EXCEPTION 'Vui lòng chọn ca / khung giờ.'
            USING ERRCODE = '22023';
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM hr."coreBranchShift" bs
        WHERE bs."branchId" = v_ver."branchId"
          AND upper_inf(bs."validPeriod")
    ) INTO v_cat_has_rows;

    IF v_cat_has_rows THEN
        SELECT bs."branchId" INTO v_cat_branch
        FROM hr."coreBranchShift" bs
        WHERE bs."shiftKey" = v_shift_key
          AND upper_inf(bs."validPeriod")
        LIMIT 1;
        IF NOT FOUND OR v_cat_branch <> v_ver."branchId" THEN
            RAISE EXCEPTION 'Ca % không thuộc chi nhánh %.', BTRIM(p_shift_code), COALESCE(v_ver_branch, v_ver."branchId"::TEXT)
                USING ERRCODE = '23514';
        END IF;
    END IF;

    SELECT t."templateId", t."shiftCode", t."startLocal", t."durationMin"
      INTO v_tpl
    FROM hr."coreShiftTemplate" t
    WHERE hr."fnShiftKey"(t."shiftCode") = v_shift_key
      AND t."effectiveStatus" = 'ACTIVE'
      AND t."effectivePeriod" IS NOT NULL
      AND t."effectivePeriod" @> p_attendance_date
    ORDER BY t."versionNo" DESC
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy ca % còn hiệu lực ngày %.', BTRIM(p_shift_code), p_attendance_date
            USING ERRCODE = 'P0002';
    END IF;

    v_emp_code := UPPER(BTRIM(COALESCE(p_employee_code, '')));
    IF v_emp_code = '' THEN
        RAISE EXCEPTION 'Vui lòng chọn nhân viên.'
            USING ERRCODE = '22023';
    END IF;
    SELECT e."employeeId", e."employeeCode", e."displayName", e."nickName", e."isActive"
      INTO v_emp
    FROM hr."coreEmployee" e
    WHERE e."isCurrent" = TRUE AND UPPER(e."employeeCode") = v_emp_code
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên %.', v_emp_code
            USING ERRCODE = 'P0002';
    END IF;
    IF COALESCE(v_emp."isActive", TRUE) = FALSE THEN
        RAISE EXCEPTION 'Nhân viên % hiện không còn hoạt động.', v_emp."employeeCode"
            USING ERRCODE = '55000';
    END IF;

    v_suffix := hr."fnNormalizeCellSuffix"(p_cell_suffix);
    IF v_suffix IS NOT NULL THEN
        IF char_length(v_suffix) > 20 THEN
            RAISE EXCEPTION 'Ghi chú cuối tên tối đa 20 ký tự.'
                USING ERRCODE = '22001';
        END IF;
        IF v_suffix ~ E'[\\x00-\\x1F\\x7F]'
           OR v_suffix ~ E'[\\u202A-\\u202E\\u2066-\\u2069]' THEN
            RAISE EXCEPTION 'Ghi chú chứa ký tự điều khiển không hợp lệ.'
                USING ERRCODE = '22023';
        END IF;
    END IF;

    SELECT al."aliasRaw" INTO v_pref_nick
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = v_emp."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = TRUE
      AND al."effectivePeriod" @> p_attendance_date
    ORDER BY al."aliasId" DESC
    LIMIT 1;

    v_nick := hr."fnEmployeeNickName"(COALESCE(v_pref_nick, v_emp."nickName"), v_emp."displayName", v_emp."employeeCode");
    IF v_suffix IS NOT NULL AND v_nick IS NOT NULL THEN
        IF hr."fnAliasKey"(v_suffix) = hr."fnAliasKey"(v_nick)
           OR hr."fnAliasKey"(v_suffix) LIKE hr."fnAliasKey"(v_nick) || ' %' THEN
            RAISE EXCEPTION 'Không cần lặp lại tên nhân viên trong ghi chú (chỉ nhập phần thêm, ví dụ: TC).'
                USING ERRCODE = '22023';
        END IF;
    END IF;

    v_start_ts := ((p_attendance_date + v_tpl."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh');
    v_end_ts   := v_start_ts + MAKE_INTERVAL(mins => v_tpl."durationMin");
    v_period   := tstzrange(v_start_ts, v_end_ts, '[)');

    PERFORM pg_advisory_xact_lock(hashtextextended('hr_sched_emp|' || v_emp."employeeId"::TEXT, 0));

    SELECT EXISTS (
        SELECT 1
        FROM hr."coreShiftAssignment" other
        JOIN hr."coreSchedVersion" ov ON ov."versionId" = other."versionId"
        WHERE other."employeeId" = v_emp."employeeId"
          AND ov."status" IN ('DRAFT', 'PUBLISHED')
          AND other."period" && v_period
    ) INTO v_overlap;
    -- Soft warning only (Founder rule): NEVER block scheduling overlaps; flag HR in UI instead.
    IF v_overlap THEN
        v_warnings := v_warnings + 1;
    END IF;

    INSERT INTO hr."coreShiftAssignment" (
        "versionId", "employeeId", "templateId", "attendanceDate",
        "period", "origin", "workBranchId", "cellSuffix",
        "approvedBy", "approvedDate"
    ) VALUES (
        v_ver."versionId", v_emp."employeeId", v_tpl."templateId", p_attendance_date,
        v_period, 'OVERRIDE', v_ver."branchId", v_suffix,
        v_email, clock_timestamp()
    )
    RETURNING hr."coreShiftAssignment"."assignmentId" INTO v_new_aid;

    INSERT INTO hr."coreShiftAssignmentAudit" (
        "assignmentId", "versionId", "attendanceDate", "shiftCode",
        "oldEmployeeId", "newEmployeeId", "oldCellSuffix", "newCellSuffix",
        "actionCode", "actorEmail", "actorRole"
    ) VALUES (
        v_new_aid, v_ver."versionId", p_attendance_date, v_tpl."shiftCode",
        NULL, v_emp."employeeId", NULL, v_suffix,
        'ADD', v_email, v_role
    );

    -- Preserve overlap warning count and add rest-gap warnings
    SELECT v_warnings + COUNT(*)::INTEGER INTO v_warnings
    FROM hr."fnCheckScheduleRestGap"(v_ver."versionId") rg
    WHERE rg."employeeId" = v_emp."employeeId";

    RETURN QUERY SELECT
        v_new_aid,
        v_emp."employeeId",
        v_emp."employeeCode"::VARCHAR,
        v_nick::TEXT,
        v_emp."displayName"::TEXT,
        v_suffix::VARCHAR,
        'OVERRIDE'::VARCHAR,
        'ADD'::VARCHAR,
        v_warnings;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnUpdateScheduleCell"(
    p_assignment_id bigint,
    p_expected_employee_id bigint,
    p_expected_cell_suffix character varying,
    p_new_employee_code character varying,
    p_new_cell_suffix character varying,
    p_actor_email character varying,
    p_actor_role character varying
)
 RETURNS TABLE(
    "assignmentId" bigint,
    "employeeId" bigint,
    "employeeCode" character varying,
    "employeeNickName" text,
    "displayName" text,
    "cellSuffix" character varying,
    origin character varying,
    "actionCode" character varying,
    "restWarnings" integer
 )
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_role        VARCHAR(30);
    v_email       VARCHAR(120);
    v_cur         RECORD;
    v_ver         RECORD;
    v_shift       VARCHAR(50);
    v_period_st   VARCHAR(20);
    v_eff_bid     INTEGER;
    v_new_emp     RECORD;
    v_pref_nick   TEXT;
    v_overlap     BOOLEAN;
    v_warnings    INTEGER := 0;
    v_new_code    VARCHAR(50);
    v_exp_suffix  TEXT;
    v_new_suffix  TEXT;
    v_new_nick    TEXT;
    v_emp_changed BOOLEAN;
    v_suf_changed BOOLEAN;
    v_action      VARCHAR(20);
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

    v_exp_suffix := hr."fnNormalizeCellSuffix"(p_expected_cell_suffix);
    IF v_cur."employeeId" <> p_expected_employee_id
       OR v_cur."cellSuffix" IS DISTINCT FROM v_exp_suffix THEN
        RAISE EXCEPTION 'Ca đã được người khác cập nhật trước đó. Vui lòng tải lại trang.'
            USING ERRCODE = '40001';
    END IF;

    SELECT * INTO v_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = v_cur."versionId"
    FOR SHARE;
    PERFORM set_config('hr.actor_role', v_role, TRUE);
    IF v_ver."status" = 'LOCKED' THEN
        RAISE EXCEPTION 'Bản lịch đã khóa cứng (LOCKED).'
            USING ERRCODE = '55000';
    END IF;
    IF v_ver."status" <> 'DRAFT' AND v_role NOT IN ('HR', 'FOUNDER') THEN
        RAISE EXCEPTION 'Lịch đã duyệt — chỉ HR hoặc FOUNDER mới được chỉnh sửa trước khi khóa ngày.'
            USING ERRCODE = '55000';
    END IF;

    v_eff_bid := COALESCE(v_cur."workBranchId", v_ver."branchId");
    IF hr."fnIsScheduleDayLocked"(v_eff_bid, v_cur."attendanceDate") THEN
        RAISE EXCEPTION 'Ngày % đã được HR khóa (LOCKED). Mở khóa ngày trước khi chỉnh sửa.',
            to_char(v_cur."attendanceDate", 'DD/MM/YYYY')
            USING ERRCODE = '55000';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', v_cur."attendanceDate")::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Không thể sửa lịch thuộc kỳ lương đã khóa (LOCKED).'
            USING ERRCODE = '55000';
    END IF;

    SELECT t."shiftCode" INTO v_shift
    FROM hr."coreShiftTemplate" t
    WHERE t."templateId" = v_cur."templateId";

    v_new_code := NULLIF(UPPER(BTRIM(COALESCE(p_new_employee_code, ''))), '');

    IF v_new_code IS NULL THEN
        INSERT INTO hr."coreShiftAssignmentAudit" (
            "assignmentId", "versionId", "attendanceDate", "shiftCode",
            "oldEmployeeId", "newEmployeeId", "oldCellSuffix", "newCellSuffix",
            "actionCode", "actorEmail", "actorRole"
        ) VALUES (
            v_cur."assignmentId", v_cur."versionId", v_cur."attendanceDate", v_shift,
            v_cur."employeeId", NULL, v_cur."cellSuffix", NULL,
            'CLEAR', v_email, v_role
        );
        DELETE FROM hr."coreShiftAssignment" AS d WHERE d."assignmentId" = v_cur."assignmentId";
        RETURN QUERY SELECT
            v_cur."assignmentId", NULL::BIGINT, NULL::VARCHAR, NULL::TEXT, NULL::TEXT,
            NULL::VARCHAR, 'CLEARED'::VARCHAR, 'CLEAR'::VARCHAR, 0;
        RETURN;
    END IF;

    v_new_suffix := hr."fnNormalizeCellSuffix"(p_new_cell_suffix);
    IF v_new_suffix IS NOT NULL THEN
        IF char_length(v_new_suffix) > 20 THEN
            RAISE EXCEPTION 'Ghi chú cuối tên tối đa 20 ký tự.'
                USING ERRCODE = '22001';
        END IF;
        IF v_new_suffix ~ E'[\\x00-\\x1F\\x7F]'
           OR v_new_suffix ~ E'[\\u202A-\\u202E\\u2066-\\u2069]' THEN
            RAISE EXCEPTION 'Ghi chú chứa ký tự điều khiển không hợp lệ.'
                USING ERRCODE = '22023';
        END IF;
    END IF;

    SELECT e."employeeId", e."employeeCode", e."displayName", e."nickName", e."isActive"
      INTO v_new_emp
    FROM hr."coreEmployee" e
    WHERE e."isCurrent" = TRUE AND UPPER(e."employeeCode") = v_new_code
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên %.', v_new_code
            USING ERRCODE = 'P0002';
    END IF;
    IF COALESCE(v_new_emp."isActive", TRUE) = FALSE THEN
        RAISE EXCEPTION 'Nhân viên % hiện không còn hoạt động.', v_new_emp."employeeCode"
            USING ERRCODE = '55000';
    END IF;

    SELECT al."aliasRaw" INTO v_pref_nick
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = v_new_emp."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = TRUE
      AND al."effectivePeriod" @> v_cur."attendanceDate"
    ORDER BY al."aliasId" DESC
    LIMIT 1;

    v_new_nick := hr."fnEmployeeNickName"(COALESCE(v_pref_nick, v_new_emp."nickName"), v_new_emp."displayName", v_new_emp."employeeCode");

    IF v_new_suffix IS NOT NULL AND v_new_nick IS NOT NULL THEN
        IF hr."fnAliasKey"(v_new_suffix) = hr."fnAliasKey"(v_new_nick)
           OR hr."fnAliasKey"(v_new_suffix) LIKE hr."fnAliasKey"(v_new_nick) || ' %' THEN
            RAISE EXCEPTION 'Không cần lặp lại tên nhân viên trong ghi chú (chỉ nhập phần thêm, ví dụ: TC).'
                USING ERRCODE = '22023';
        END IF;
    END IF;

    v_emp_changed := (v_new_emp."employeeId" <> v_cur."employeeId");
    v_suf_changed := (v_cur."cellSuffix" IS DISTINCT FROM v_new_suffix);

    IF NOT v_emp_changed AND NOT v_suf_changed THEN
        RETURN QUERY SELECT
            v_cur."assignmentId",
            v_new_emp."employeeId",
            v_new_emp."employeeCode"::VARCHAR,
            v_new_nick::TEXT,
            v_new_emp."displayName"::TEXT,
            v_cur."cellSuffix"::VARCHAR,
            v_cur."origin"::VARCHAR,
            'NOOP'::VARCHAR,
            0;
        RETURN;
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended('hr_sched_emp|' || v_new_emp."employeeId"::TEXT, 0));

    IF v_emp_changed THEN
        SELECT EXISTS (
            SELECT 1
            FROM hr."coreShiftAssignment" other
            JOIN hr."coreSchedVersion" ov ON ov."versionId" = other."versionId"
            WHERE other."assignmentId" <> v_cur."assignmentId"
              AND other."employeeId" = v_new_emp."employeeId"
              AND ov."status" IN ('DRAFT', 'PUBLISHED')
              AND other."period" && v_cur."period"
        ) INTO v_overlap;
        -- Soft warning only (Founder rule): NEVER block scheduling overlaps; flag HR in UI instead.
        IF v_overlap THEN
            v_warnings := v_warnings + 1;
        END IF;
    END IF;

    v_action := CASE WHEN v_emp_changed THEN 'REASSIGN' ELSE 'SUFFIX' END;

    UPDATE hr."coreShiftAssignment" AS a
    SET "employeeId"   = v_new_emp."employeeId",
        "cellSuffix"   = v_new_suffix,
        "origin"       = 'OVERRIDE',
        "approvedBy"   = v_email,
        "approvedDate" = clock_timestamp()
    WHERE a."assignmentId" = v_cur."assignmentId";

    INSERT INTO hr."coreShiftAssignmentAudit" (
        "assignmentId", "versionId", "attendanceDate", "shiftCode",
        "oldEmployeeId", "newEmployeeId", "oldCellSuffix", "newCellSuffix",
        "actionCode", "actorEmail", "actorRole"
    ) VALUES (
        v_cur."assignmentId", v_cur."versionId", v_cur."attendanceDate", v_shift,
        v_cur."employeeId", v_new_emp."employeeId", v_cur."cellSuffix", v_new_suffix,
        v_action, v_email, v_role
    );

    -- Preserve overlap warning count and add rest-gap warnings
    SELECT v_warnings + COUNT(*)::INTEGER INTO v_warnings
    FROM hr."fnCheckScheduleRestGap"(v_cur."versionId") rg
    WHERE rg."employeeId" = v_new_emp."employeeId";

    RETURN QUERY SELECT
        v_cur."assignmentId",
        v_new_emp."employeeId",
        v_new_emp."employeeCode"::VARCHAR,
        v_new_nick::TEXT,
        v_new_emp."displayName"::TEXT,
        v_new_suffix::VARCHAR,
        'OVERRIDE'::VARCHAR,
        v_action::VARCHAR,
        v_warnings;
END $function$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_adjust_owner') THEN
        ALTER FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
        ALTER FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
    END IF;
    REVOKE ALL ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
    REVOKE ALL ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_rw') THEN
        GRANT EXECUTE ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
        GRANT EXECUTE ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
    END IF;
END $$;

COMMIT;
