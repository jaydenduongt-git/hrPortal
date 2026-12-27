-- 022_schedule_day_lock.sql
-- Daily schedule verification lock per (branchId, attendanceDate).
-- Allows HR / FOUNDER to lock each day after verifying shifts, blocking add/edit/clear
-- in fnAddScheduleCell, fnUpdateScheduleCell, and fnScheduleCellDiagnostics (DAY_LOCKED).
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Current lock state table (1 row per branch + day)
CREATE TABLE IF NOT EXISTS hr."coreScheduleDayLock" (
    "branchId"       INTEGER NOT NULL REFERENCES hr."coreBranch"("branchId"),
    "attendanceDate" DATE NOT NULL,
    "isLocked"       BOOLEAN NOT NULL DEFAULT TRUE,
    "lockedBy"       VARCHAR(120),
    "lockedDate"     TIMESTAMPTZ,
    "unlockedBy"     VARCHAR(120),
    "unlockedDate"   TIMESTAMPTZ,
    PRIMARY KEY ("branchId", "attendanceDate")
);

-- 2. Immutable audit log for every lock / unlock action
CREATE TABLE IF NOT EXISTS hr."coreScheduleDayLockAudit" (
    "auditId"        BIGSERIAL PRIMARY KEY,
    "branchId"       INTEGER NOT NULL REFERENCES hr."coreBranch"("branchId"),
    "attendanceDate" DATE NOT NULL,
    "actionCode"     VARCHAR(10) NOT NULL CHECK ("actionCode" IN ('LOCK', 'UNLOCK')),
    "actorEmail"     VARCHAR(120) NOT NULL,
    "actorRole"      VARCHAR(30) NOT NULL,
    "createdDate"    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

-- 3. Read-only view for /lich header & PNG export
CREATE OR REPLACE VIEW hr."vwScheduleDayLocks" AS
SELECT
    b."branchCode",
    dl."attendanceDate",
    dl."isLocked",
    dl."lockedBy",
    dl."lockedDate",
    dl."unlockedBy",
    dl."unlockedDate"
FROM hr."coreScheduleDayLock" dl
JOIN hr."coreBranch" b ON b."branchId" = dl."branchId"
ORDER BY dl."attendanceDate" ASC, b."branchCode" ASC;

-- 4. SECURITY DEFINER RPC: lock/unlock a single branch day (FOUNDER / HR only)
CREATE OR REPLACE FUNCTION hr."fnToggleScheduleDayLock"(
    p_branch_code     VARCHAR,
    p_attendance_date DATE,
    p_lock            BOOLEAN,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS TABLE (
    "branchCode"     VARCHAR,
    "attendanceDate" DATE,
    "isLocked"       BOOLEAN,
    "actionCode"     VARCHAR,
    "actorEmail"     VARCHAR,
    "actionDate"     TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30);
    v_email     VARCHAR(120);
    v_bc        VARCHAR(20);
    v_bid       INTEGER;
    v_period_st VARCHAR(20);
    v_now       TIMESTAMPTZ := clock_timestamp();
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

    v_bc := UPPER(BTRIM(COALESCE(p_branch_code, '')));
    SELECT b."branchId" INTO v_bid
    FROM hr."coreBranch" b
    WHERE UPPER(b."branchCode") = v_bc;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy chi nhánh %.', v_bc
            USING ERRCODE = 'P0002';
    END IF;

    -- Cannot unlock a day inside a LOCKED payroll period
    IF NOT p_lock THEN
        SELECT p."periodStatus" INTO v_period_st
        FROM hr."corePayrollPeriod" p
        WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE;
        IF v_period_st = 'LOCKED' THEN
            RAISE EXCEPTION 'Không thể mở khóa ngày thuộc kỳ lương đã khóa (LOCKED).'
                USING ERRCODE = '55000';
        END IF;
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
END $$;

-- 5. Helper function: check whether (branchId, attendanceDate) is currently locked
CREATE OR REPLACE FUNCTION hr."fnIsScheduleDayLocked"(
    p_branch_id       INTEGER,
    p_attendance_date DATE
)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
    SELECT COALESCE(
        (SELECT dl."isLocked"
         FROM hr."coreScheduleDayLock" dl
         WHERE dl."branchId" = p_branch_id
           AND dl."attendanceDate" = p_attendance_date),
        FALSE
    );
$$;

-- 6. Enforce day lock in fnUpdateScheduleCell (same 7-arg signature & grants!)
CREATE OR REPLACE FUNCTION hr."fnUpdateScheduleCell"(
    p_assignment_id        BIGINT,
    p_expected_employee_id BIGINT,
    p_expected_cell_suffix VARCHAR,
    p_new_employee_code    VARCHAR,
    p_new_cell_suffix      VARCHAR,
    p_actor_email          VARCHAR,
    p_actor_role           VARCHAR
)
RETURNS TABLE (
    "assignmentId"     BIGINT,
    "employeeId"       BIGINT,
    "employeeCode"     VARCHAR,
    "employeeNickName" TEXT,
    "displayName"      TEXT,
    "cellSuffix"       VARCHAR,
    "origin"           VARCHAR,
    "actionCode"       VARCHAR,
    "restWarnings"     INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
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
    IF v_ver."status" <> 'DRAFT' THEN
        RAISE EXCEPTION 'Chỉ được sửa bản DRAFT (bản hiện tại: %).', v_ver."status"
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
        IF v_overlap THEN
            RAISE EXCEPTION 'Trùng giờ ca: % đã có ca khác trùng khung giờ ngày % (có thể ở chi nhánh khác).',
                v_new_emp."employeeCode", v_cur."attendanceDate"
                USING ERRCODE = '23P01';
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
END $$;

-- 7. Enforce day lock in fnAddScheduleCell (same 7-arg signature & grants!)
CREATE OR REPLACE FUNCTION hr."fnAddScheduleCell"(
    p_version_id      BIGINT,
    p_shift_code      VARCHAR,
    p_attendance_date DATE,
    p_employee_code   VARCHAR,
    p_cell_suffix     VARCHAR,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS TABLE (
    "assignmentId"     BIGINT,
    "employeeId"       BIGINT,
    "employeeCode"     VARCHAR,
    "employeeNickName" TEXT,
    "displayName"      TEXT,
    "cellSuffix"       VARCHAR,
    "origin"           VARCHAR,
    "actionCode"       VARCHAR,
    "restWarnings"     INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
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
    IF v_ver."status" <> 'DRAFT' THEN
        RAISE EXCEPTION 'Chỉ được thêm ca vào bản DRAFT (bản hiện tại: %).', v_ver."status"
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
    IF v_overlap THEN
        RAISE EXCEPTION 'Trùng giờ ca: % đã có ca khác trùng khung giờ ngày % (có thể ở chi nhánh khác).',
            v_emp."employeeCode", p_attendance_date
            USING ERRCODE = '23P01';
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
END $$;

-- 8. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreScheduleDayLock", hr."coreBranch" TO hr_owner;
ALTER VIEW hr."vwScheduleDayLocks" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleDayLocks" TO hr_app;

GRANT SELECT, INSERT, UPDATE ON hr."coreScheduleDayLock" TO hr_adjust_owner;
GRANT SELECT, INSERT ON hr."coreScheduleDayLockAudit" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreScheduleDayLockAudit_auditId_seq" TO hr_adjust_owner;

ALTER FUNCTION hr."fnToggleScheduleDayLock"(VARCHAR, DATE, BOOLEAN, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnToggleScheduleDayLock"(VARCHAR, DATE, BOOLEAN, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnToggleScheduleDayLock"(VARCHAR, DATE, BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;

ALTER FUNCTION hr."fnIsScheduleDayLocked"(INTEGER, DATE) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnIsScheduleDayLocked"(INTEGER, DATE) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnIsScheduleDayLocked"(INTEGER, DATE) TO hr_portal_ro, hr_portal_rw;

ALTER FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;

ALTER FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
