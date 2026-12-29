-- 043_hr_edit_overlap_flag_and_daylock_flow.sql
-- Implements Founder rules:
--   1. Overlapping shifts NEVER block scheduling; drop exCoreShiftNoOverlap and expose
--      hr."vwScheduleOverlapWarnings" so HR sees soft warning flags across CN1-CN4.
--   2. After Operations approves (APPROVED/PENDING_APPROVAL):
--        * OPS_PAYROLL (and non-HR roles) are strictly LOCKED from editing.
--        * HR & FOUNDER may still edit directly UNTIL HR locks the day (coreScheduleDayLock).
--        * Locked days remain immutable for everyone until explicitly unlocked.
--   3. Only HR-locked days (coreScheduleDayLock.isLocked = TRUE) flow from approved schedule
--      into hr."vwPrelimReview" (/duyet-cong/so-bo).
-- Safe to apply 2x idempotently.

-- 1. Drop hard overlap exclusion constraint (replaced by soft warning flag view)
ALTER TABLE hr."coreShiftAssignment"
    DROP CONSTRAINT IF EXISTS "exCoreShiftNoOverlap";

-- 2. Soft overlap warning view (detects overlaps across ALL branches CN1-CN4)
CREATE OR REPLACE VIEW hr."vwScheduleOverlapWarnings" AS
SELECT
    a."assignmentId",
    a."employeeId",
    a."attendanceDate",
    COUNT(other."assignmentId")::INTEGER AS "overlapCount",
    STRING_AGG(
        DISTINCT (ob."branchCode" || ' · ' || ot."shiftCode"),
        ', '
        ORDER BY (ob."branchCode" || ' · ' || ot."shiftCode")
    ) AS "overlapSummary"
FROM hr."coreShiftAssignment" a
JOIN hr."coreSchedVersion" av ON av."versionId" = a."versionId"
JOIN hr."coreShiftAssignment" other
  ON other."employeeId" = a."employeeId"
 AND other."assignmentId" <> a."assignmentId"
 AND other."period" && a."period"
JOIN hr."coreSchedVersion" ov ON ov."versionId" = other."versionId"
JOIN hr."coreBranch" ob ON ob."branchId" = COALESCE(other."workBranchId", ov."branchId")
JOIN hr."coreShiftTemplate" ot ON ot."templateId" = other."templateId"
WHERE av."status" IN ('DRAFT', 'PUBLISHED')
  AND ov."status" IN ('DRAFT', 'PUBLISHED')
GROUP BY a."assignmentId", a."employeeId", a."attendanceDate";

-- 3. Update group-approval trigger: block OPS_PAYROLL/others when APPROVED/PENDING_APPROVAL,
--    keep open for HR & FOUNDER until the specific day is locked in coreScheduleDayLock.
CREATE OR REPLACE FUNCTION hr."fnGuardApprovedGroupAssignment"()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_grp        VARCHAR(20);
    v_st         VARCHAR(20);
    v_actor_role VARCHAR(30) := UPPER(TRIM(COALESCE(current_setting('hr.actor_role', TRUE), '')));
    v_bid        INTEGER;
BEGIN
    IF v_actor_role IN ('HR', 'FOUNDER') THEN
        IF TG_OP = 'DELETE' THEN
            SELECT COALESCE(OLD."workBranchId", v."branchId") INTO v_bid
            FROM hr."coreSchedVersion" v WHERE v."versionId" = OLD."versionId";
            IF v_bid IS NOT NULL AND hr."fnIsScheduleDayLocked"(v_bid, OLD."attendanceDate") THEN
                RAISE EXCEPTION 'Ngày % đã khóa (LOCKED). Mở khóa ngày trước khi chỉnh sửa.',
                    to_char(OLD."attendanceDate", 'DD/MM/YYYY')
                    USING ERRCODE = '55000';
            END IF;
            RETURN OLD;
        END IF;

        SELECT COALESCE(NEW."workBranchId", v."branchId") INTO v_bid
        FROM hr."coreSchedVersion" v WHERE v."versionId" = NEW."versionId";
        IF v_bid IS NOT NULL AND hr."fnIsScheduleDayLocked"(v_bid, NEW."attendanceDate") THEN
            RAISE EXCEPTION 'Ngày % đã khóa (LOCKED). Mở khóa ngày trước khi chỉnh sửa.',
                to_char(NEW."attendanceDate", 'DD/MM/YYYY')
                USING ERRCODE = '55000';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        SELECT bs."scheduleGroup" INTO v_grp
        FROM hr."coreSchedVersion" v
        JOIN hr."coreShiftTemplate" t ON t."templateId" = OLD."templateId"
        JOIN hr."coreBranchShift" bs
          ON bs."branchId" = v."branchId"
         AND bs."shiftCode" = t."shiftCode"
         AND upper_inf(bs."validPeriod")
        WHERE v."versionId" = OLD."versionId"
        LIMIT 1;

        IF v_grp IS NOT NULL THEN
            SELECT ga."approvalStatus" INTO v_st
            FROM hr."coreSchedGroupApproval" ga
            WHERE ga."versionId" = OLD."versionId"
              AND ga."scheduleGroup" = v_grp;
            IF v_st IN ('PENDING_APPROVAL', 'APPROVED') THEN
                RAISE EXCEPTION 'Lịch nhóm % đang ở trạng thái %. Chỉ HR hoặc FOUNDER mới được chỉnh sửa trước khi khóa ngày.', v_grp, v_st
                    USING ERRCODE = '55000';
            END IF;
        END IF;
    END IF;

    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        SELECT bs."scheduleGroup" INTO v_grp
        FROM hr."coreSchedVersion" v
        JOIN hr."coreShiftTemplate" t ON t."templateId" = NEW."templateId"
        JOIN hr."coreBranchShift" bs
          ON bs."branchId" = v."branchId"
         AND bs."shiftCode" = t."shiftCode"
         AND upper_inf(bs."validPeriod")
        WHERE v."versionId" = NEW."versionId"
        LIMIT 1;

        IF v_grp IS NOT NULL THEN
            SELECT ga."approvalStatus" INTO v_st
            FROM hr."coreSchedGroupApproval" ga
            WHERE ga."versionId" = NEW."versionId"
              AND ga."scheduleGroup" = v_grp;
            IF v_st IN ('PENDING_APPROVAL', 'APPROVED') THEN
                RAISE EXCEPTION 'Lịch nhóm % đang ở trạng thái %. Chỉ HR hoặc FOUNDER mới được thêm/cập nhật ca trước khi khóa ngày.', v_grp, v_st
                    USING ERRCODE = '55000';
            END IF;
        END IF;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END $$;

-- 4. Update cell write RPCs: HR/FOUNDER may edit PUBLISHED until day lock; overlaps warn instead of blocking
CREATE OR REPLACE FUNCTION hr."fnAddScheduleCell"(p_version_id bigint, p_shift_code character varying, p_attendance_date date, p_employee_code character varying, p_cell_suffix character varying, p_actor_email character varying, p_actor_role character varying)
 RETURNS TABLE("assignmentId" bigint, "employeeId" bigint, "employeeCode" character varying, "employeeNickName" text, "displayName" text, "cellSuffix" character varying, origin character varying, "actionCode" character varying, "restWarnings" integer)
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

    SELECT COUNT(*)::INTEGER INTO v_warnings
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

CREATE OR REPLACE FUNCTION hr."fnUpdateScheduleCell"(p_assignment_id bigint, p_expected_employee_id bigint, p_expected_cell_suffix character varying, p_new_employee_code character varying, p_new_cell_suffix character varying, p_actor_email character varying, p_actor_role character varying)
 RETURNS TABLE("assignmentId" bigint, "employeeId" bigint, "employeeCode" character varying, "employeeNickName" text, "displayName" text, "cellSuffix" character varying, origin character varying, "actionCode" character varying, "restWarnings" integer)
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

    SELECT COUNT(*)::INTEGER INTO v_warnings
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

-- 5. Update vwPrelimReview: approved schedule rows flow into Sơ duyệt ONLY when HR locks the day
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
        MIN(p."effectivePunchDate") AS "firstPunchDate",
        MAX(p."effectivePunchDate") AS "lastPunchDate",
        COUNT(*)::INTEGER AS "punchCount"
    FROM hr."vwEffectivePunch" p
    WHERE NOT COALESCE(p."isSuppressed", FALSE)
    GROUP BY p."employeeCode", p."attendanceDate"
),
payroll_base AS (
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
            COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED'
            AND (
                COALESCE(pf."punchStatusFlag", 'OK') NOT IN ('OK', 'Valid', 'Normal', 'Paired Punches', '4 Punches', '')
                OR COALESCE(pf."extraShiftFlag", FALSE)
                OR COALESCE(d."status", 'UNREVIEWED') = 'PENDING'
            )
        ) AS "needsAttention",
        COALESCE(
            bs."scheduleGroup",
            CASE WHEN hr."fnShiftKey"(pf."shiftCode"::text) ~ '_(XLDH|TN)_' THEN 'BAN_HANG' ELSE 'KHO_HANG' END
        )::VARCHAR(20) AS "scheduleGroup",
        COALESCE(bs."deptName"::text, e."deptName") AS "deptName",
        COALESCE(wb."branchCode", b."branchCode")::VARCHAR(20) AS "workBranchCode",
        CASE
            WHEN COALESCE(wb."branchCode", b."branchCode") <> b."branchCode" THEN 'Khác CN'
            ELSE NULL
        END::VARCHAR(30) AS "branchWarning",
        bs."positionCode"::VARCHAR(40) AS "positionCode",
        CASE
            WHEN t."templateId" IS NOT NULL AND pa."firstPunchDate" IS NOT NULL THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        pa."firstPunchDate" - ((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh')
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "lateInMin",
        CASE
            WHEN t."templateId" IS NOT NULL AND pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        (((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh') + make_interval(mins => t."durationMin"))
                        - pa."lastPunchDate"
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "earlyOutMin",
        CASE
            WHEN t."templateId" IS NOT NULL AND pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        pa."lastPunchDate"
                        - (((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh') + make_interval(mins => t."durationMin"))
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "lateOutMin",
        e."deviceEmployeeCode"::VARCHAR(50) AS "deviceEmployeeCode",
        bs."shiftLabel"::VARCHAR(60) AS "shiftLabel",
        CASE EXTRACT(ISODOW FROM pf."attendanceDate")::INTEGER
            WHEN 1 THEN 'T2'
            WHEN 2 THEN 'T3'
            WHEN 3 THEN 'T4'
            WHEN 4 THEN 'T5'
            WHEN 5 THEN 'T6'
            WHEN 6 THEN 'T7'
            ELSE 'CN'
        END::VARCHAR(10) AS "weekDayLabel",
        COUNT(*) OVER (PARTITION BY pf."employeeId", pf."attendanceDate")::INTEGER AS "shiftCountDay",
        CASE
            WHEN COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED'
                 AND (
                     COALESCE(pf."punchStatusFlag", 'OK') NOT IN ('OK', 'Valid', 'Normal', 'Paired Punches', '4 Punches', '')
                     OR COALESCE(pf."extraShiftFlag", FALSE)
                     OR COALESCE(d."status", 'UNREVIEWED') = 'PENDING'
                 )
            THEN 1
            ELSE 0
        END::INTEGER AS "exceptionReview",
        CASE
            WHEN COALESCE(d."status", 'UNREVIEWED') = 'APPROVED' THEN 'Approved'
            WHEN wb."schedStatus" = 'PUBLISHED' THEN 'Approved'
            ELSE 'Scheduled'
        END::VARCHAR(30) AS "scheduleStatus"
    FROM hr."corePayrollFinal" pf
    JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = pf."employeeId"
    JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    LEFT JOIN LATERAL (
        SELECT bs0."scheduleGroup", bs0."deptName", bs0."positionCode", bs0."shiftLabel"
        FROM hr."coreBranchShift" bs0
        WHERE bs0."branchId" = e."branchId"
          AND bs0."shiftKey" = hr."fnShiftKey"(pf."shiftCode"::text)
          AND upper_inf(bs0."validPeriod")
        ORDER BY bs0."branchShiftId" DESC
        LIMIT 1
    ) bs ON TRUE
    LEFT JOIN LATERAL (
        SELECT b2."branchCode", sv."status" AS "schedStatus"
        FROM hr."coreShiftAssignment" sa
        JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
        JOIN hr."coreShiftTemplate" st2 ON st2."templateId" = sa."templateId"
        JOIN hr."coreBranch" b2 ON b2."branchId" = COALESCE(sa."workBranchId", sv."branchId")
        WHERE sa."employeeId" = pf."employeeId"
          AND sa."attendanceDate" = pf."attendanceDate"
          AND sv."status" IN ('DRAFT', 'PUBLISHED')
        ORDER BY
            CASE WHEN hr."fnShiftKey"(st2."shiftCode"::text) = hr."fnShiftKey"(pf."shiftCode"::text) THEN 0 ELSE 1 END,
            CASE WHEN sv."status" = 'PUBLISHED' THEN 0 ELSE 1 END,
            sa."assignmentId" DESC
        LIMIT 1
    ) wb ON TRUE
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
),
approved_schedule_base AS (
    SELECT
        NULL::BIGINT AS "payrollFinalId",
        sa."employeeId",
        e."employeeCode",
        e."displayName",
        hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
        COALESCE(b."branchCode", '—')::VARCHAR(20) AS "branchCode",
        sa."attendanceDate",
        t."shiftCode"::VARCHAR(50) AS "shiftCode",
        t."startLocal",
        (t."startLocal" + make_interval(mins => t."durationMin")) AS "endLocal",
        pa."punch1",
        pa."punch2",
        pa."punch3",
        pa."punch4",
        COALESCE(pa."punchCount", 0) AS "punchCount",
        0::INTEGER AS "totalWorkingMin",
        0::INTEGER AS "dayMin",
        0::INTEGER AS "nightMin",
        0::INTEGER AS "otMin",
        0.00::NUMERIC(10,2) AS "totalManDay",
        CASE
            WHEN COALESCE(pa."punchCount", 0) = 0 THEN 'Missing All Punches'
            WHEN pa."punchCount" = 1 THEN 'Missing Punch'
            WHEN pa."punchCount" = 2 THEN 'Paired Punches'
            WHEN pa."punchCount" = 4 THEN '4 Punches'
            ELSE 'Excess Punches'
        END::VARCHAR(50) AS "punchStatusFlag",
        COALESCE(sa."allowEarly", FALSE) AS "srcAllowEarly",
        COALESCE(sa."allowLate", FALSE) AS "srcAllowLate",
        COALESCE(sa."extraShiftFlag", FALSE) AS "srcExtraShiftFlag",
        d."decisionId",
        COALESCE(d."revision", 0) AS "revision",
        COALESCE(d."status", 'UNREVIEWED')::VARCHAR(20) AS "decisionStatus",
        COALESCE(d."allowEarly", sa."allowEarly", FALSE) AS "allowEarly",
        COALESCE(d."allowLate", sa."allowLate", FALSE) AS "allowLate",
        COALESCE(d."extraShiftFlag", sa."extraShiftFlag", FALSE) AS "extraShiftFlag",
        d."note",
        d."reviewedBy",
        d."approvedBy",
        (
            COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED'
            AND (
                COALESCE(pa."punchCount", 0) NOT IN (2, 4)
                OR COALESCE(sa."extraShiftFlag", FALSE)
                OR COALESCE(d."status", 'UNREVIEWED') = 'PENDING'
            )
        ) AS "needsAttention",
        COALESCE(bs."scheduleGroup", 'KHO_HANG')::VARCHAR(20) AS "scheduleGroup",
        COALESCE(bs."deptName"::text, e."deptName") AS "deptName",
        COALESCE(wb."branchCode", b."branchCode")::VARCHAR(20) AS "workBranchCode",
        CASE
            WHEN COALESCE(wb."branchCode", b."branchCode") <> b."branchCode" THEN 'Khác CN'
            ELSE NULL
        END::VARCHAR(30) AS "branchWarning",
        bs."positionCode"::VARCHAR(40) AS "positionCode",
        CASE
            WHEN pa."firstPunchDate" IS NOT NULL THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        pa."firstPunchDate" - ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh')
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "lateInMin",
        CASE
            WHEN pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        (((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh') + make_interval(mins => t."durationMin"))
                        - pa."lastPunchDate"
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "earlyOutMin",
        CASE
            WHEN pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        pa."lastPunchDate"
                        - (((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh') + make_interval(mins => t."durationMin"))
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "lateOutMin",
        e."deviceEmployeeCode"::VARCHAR(50) AS "deviceEmployeeCode",
        bs."shiftLabel"::VARCHAR(60) AS "shiftLabel",
        CASE EXTRACT(ISODOW FROM sa."attendanceDate")::INTEGER
            WHEN 1 THEN 'T2'
            WHEN 2 THEN 'T3'
            WHEN 3 THEN 'T4'
            WHEN 4 THEN 'T5'
            WHEN 5 THEN 'T6'
            WHEN 6 THEN 'T7'
            ELSE 'CN'
        END::VARCHAR(10) AS "weekDayLabel",
        COUNT(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::INTEGER AS "shiftCountDay",
        CASE
            WHEN COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED'
                 AND (
                     COALESCE(pa."punchCount", 0) NOT IN (2, 4)
                     OR COALESCE(sa."extraShiftFlag", FALSE)
                     OR COALESCE(d."status", 'UNREVIEWED') = 'PENDING'
                 )
            THEN 1
            ELSE 0
        END::INTEGER AS "exceptionReview",
        'Approved'::VARCHAR(30) AS "scheduleStatus"
    FROM hr."coreShiftAssignment" sa
    JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
    JOIN hr."coreShiftTemplate" t ON t."templateId" = sa."templateId"
    JOIN hr."coreBranchShift" bs
      ON bs."branchId" = sv."branchId"
     AND bs."shiftCode" = t."shiftCode"
     AND upper_inf(bs."validPeriod")
    JOIN hr."coreSchedGroupApproval" ga
      ON ga."versionId" = sv."versionId"
     AND ga."scheduleGroup" = bs."scheduleGroup"
     AND ga."approvalStatus" = 'APPROVED'
    JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = sa."employeeId"
    JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    LEFT JOIN hr."coreBranch" wb ON wb."branchId" = COALESCE(sa."workBranchId", sv."branchId")
    LEFT JOIN LATERAL (
        SELECT al."aliasRaw"
        FROM hr."coreEmployeeAlias" al
        WHERE al."employeeId" = sa."employeeId"
          AND al."branchId" IS NULL
          AND al."isPreferredDisplay" = TRUE
          AND al."effectivePeriod" @> sa."attendanceDate"
        ORDER BY al."aliasId" DESC
        LIMIT 1
    ) pn ON TRUE
    LEFT JOIN punch_agg pa
        ON pa."employeeCode" = e."employeeCode"
       AND pa."attendanceDate" = sa."attendanceDate"
    LEFT JOIN hr."coreAttendanceReviewDecision" d
        ON d."employeeId" = sa."employeeId"
       AND d."attendanceDate" = sa."attendanceDate"
       AND d."shiftCode" = t."shiftCode"
       AND d."validToDate" IS NULL
    WHERE sa."attendanceDate" < (timezone('Asia/Ho_Chi_Minh', now()))::DATE
      AND EXISTS (
          SELECT 1 FROM hr."coreScheduleDayLock" dl
          WHERE dl."branchId" = sv."branchId"
            AND dl."attendanceDate" = sa."attendanceDate"
            AND dl."isLocked" = TRUE
      )
      AND NOT EXISTS (
          SELECT 1 FROM hr."corePayrollFinal" pf2
          WHERE pf2."employeeId" = sa."employeeId"
            AND pf2."attendanceDate" = sa."attendanceDate"
            AND hr."fnShiftKey"(pf2."shiftCode"::text) = hr."fnShiftKey"(t."shiftCode"::text)
            AND pf2."isCurrent" = TRUE
      )
),
unscheduled_punches AS (
    SELECT
        NULL::BIGINT AS "payrollFinalId",
        e."employeeId",
        e."employeeCode",
        e."displayName",
        hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
        COALESCE(b."branchCode", '—')::VARCHAR(20) AS "branchCode",
        pa."attendanceDate",
        'UNSCHEDULED'::VARCHAR(50) AS "shiftCode",
        NULL::TIME AS "startLocal",
        NULL::TIME AS "endLocal",
        pa."punch1",
        pa."punch2",
        pa."punch3",
        pa."punch4",
        pa."punchCount",
        0 AS "totalWorkingMin",
        0 AS "dayMin",
        0 AS "nightMin",
        0 AS "otMin",
        0.00::NUMERIC(10,2) AS "totalManDay",
        'No Name on Calendar'::VARCHAR(50) AS "punchStatusFlag",
        FALSE AS "srcAllowEarly",
        FALSE AS "srcAllowLate",
        TRUE AS "srcExtraShiftFlag",
        d."decisionId",
        COALESCE(d."revision", 0) AS "revision",
        COALESCE(d."status", 'UNREVIEWED')::VARCHAR(20) AS "decisionStatus",
        COALESCE(d."allowEarly", FALSE) AS "allowEarly",
        COALESCE(d."allowLate", FALSE) AS "allowLate",
        COALESCE(d."extraShiftFlag", TRUE) AS "extraShiftFlag",
        d."note",
        d."reviewedBy",
        d."approvedBy",
        (COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED') AS "needsAttention",
        COALESCE(
            emp_grp."scheduleGroup",
            'KHO_HANG'
        )::VARCHAR(20) AS "scheduleGroup",
        e."deptName" AS "deptName",
        b."branchCode"::VARCHAR(20) AS "workBranchCode",
        NULL::VARCHAR(30) AS "branchWarning",
        NULL::VARCHAR(40) AS "positionCode",
        NULL::INTEGER AS "lateInMin",
        NULL::INTEGER AS "earlyOutMin",
        NULL::INTEGER AS "lateOutMin",
        e."deviceEmployeeCode"::VARCHAR(50) AS "deviceEmployeeCode",
        'Không có lịch'::VARCHAR(60) AS "shiftLabel",
        CASE EXTRACT(ISODOW FROM pa."attendanceDate")::INTEGER
            WHEN 1 THEN 'T2'
            WHEN 2 THEN 'T3'
            WHEN 3 THEN 'T4'
            WHEN 4 THEN 'T5'
            WHEN 5 THEN 'T6'
            WHEN 6 THEN 'T7'
            ELSE 'CN'
        END::VARCHAR(10) AS "weekDayLabel",
        0::INTEGER AS "shiftCountDay",
        CASE WHEN COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED' THEN 1 ELSE 0 END::INTEGER AS "exceptionReview",
        'Unscheduled'::VARCHAR(30) AS "scheduleStatus"
    FROM punch_agg pa
    JOIN hr."vwEmployeeCurrent" e ON e."employeeCode" = pa."employeeCode"
    JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    LEFT JOIN LATERAL (
        SELECT
            CASE WHEN hr."fnShiftKey"(pf_last."shiftCode"::text) ~ '_(XLDH|TN)_' THEN 'BAN_HANG' ELSE 'KHO_HANG' END AS "scheduleGroup"
        FROM hr."corePayrollFinal" pf_last
        WHERE pf_last."employeeId" = e."employeeId"
          AND pf_last."isCurrent" = TRUE
        ORDER BY pf_last."attendanceDate" DESC
        LIMIT 1
    ) emp_grp ON TRUE
    LEFT JOIN LATERAL (
        SELECT al."aliasRaw"
        FROM hr."coreEmployeeAlias" al
        WHERE al."employeeId" = e."employeeId"
          AND al."branchId" IS NULL
          AND al."isPreferredDisplay" = TRUE
          AND al."effectivePeriod" @> pa."attendanceDate"
        ORDER BY al."aliasId" DESC
        LIMIT 1
    ) pn ON TRUE
    LEFT JOIN hr."coreAttendanceReviewDecision" d
        ON d."employeeId" = e."employeeId"
       AND d."attendanceDate" = pa."attendanceDate"
       AND d."shiftCode" = 'UNSCHEDULED'
       AND d."validToDate" IS NULL
    WHERE NOT EXISTS (
        SELECT 1 FROM hr."corePayrollFinal" pf2
        WHERE pf2."employeeId" = e."employeeId"
          AND pf2."attendanceDate" = pa."attendanceDate"
          AND pf2."isCurrent" = TRUE
    )
    AND NOT EXISTS (
        SELECT 1 FROM hr."coreShiftAssignment" sa
        JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
        WHERE sa."employeeId" = e."employeeId"
          AND sa."attendanceDate" = pa."attendanceDate"
          AND sv.status IN ('DRAFT', 'PUBLISHED')
    )
)
SELECT * FROM payroll_base
UNION ALL
SELECT * FROM approved_schedule_base
UNION ALL
SELECT * FROM unscheduled_punches
ORDER BY "branchCode" ASC, "attendanceDate" DESC, "employeeNickName" ASC, "shiftCode" ASC;

-- 6. Least-privilege RBAC grants
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_owner') THEN
        GRANT SELECT ON hr."coreScheduleDayLock" TO hr_owner;
        GRANT SELECT ON hr."vwScheduleOverlapWarnings" TO hr_owner;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_ro') THEN
        GRANT SELECT ON hr."vwScheduleOverlapWarnings" TO hr_portal_ro;
        GRANT SELECT ON hr."vwPrelimReview" TO hr_portal_ro;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_rw') THEN
        GRANT SELECT ON hr."vwScheduleOverlapWarnings" TO hr_portal_rw;
        GRANT SELECT ON hr."vwPrelimReview" TO hr_portal_rw;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_app') THEN
        GRANT SELECT ON hr."vwScheduleOverlapWarnings" TO hr_app;
        GRANT SELECT ON hr."vwPrelimReview" TO hr_app;
    END IF;
END $$;
