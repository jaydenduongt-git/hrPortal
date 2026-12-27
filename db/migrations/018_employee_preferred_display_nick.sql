-- 018_employee_preferred_display_nick.sql
-- Option A: Single source of truth for employee nicknames using hr."coreEmployeeAlias".
-- Adds "isPreferredDisplay" BOOLEAN + partial GiST exclusion (at most 1 preferred global
-- display nickname per employee per day) so /lich displays the short employeeNickName
-- from 'Master - Danh Sách Nhân Viên VH' WITHOUT overwriting MITA's coreEmployee.nickName.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Add flag & temporal uniqueness constraints on hr."coreEmployeeAlias"
ALTER TABLE hr."coreEmployeeAlias"
    ADD COLUMN IF NOT EXISTS "isPreferredDisplay" BOOLEAN NOT NULL DEFAULT FALSE;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'hr."coreEmployeeAlias"'::regclass
          AND conname = 'ckEmployeeAliasPreferredGlobal'
    ) THEN
        ALTER TABLE hr."coreEmployeeAlias"
            ADD CONSTRAINT "ckEmployeeAliasPreferredGlobal"
            CHECK (NOT "isPreferredDisplay" OR "branchId" IS NULL);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'hr."coreEmployeeAlias"'::regclass
          AND conname = 'exEmployeeAliasPreferredDisplay'
    ) THEN
        ALTER TABLE hr."coreEmployeeAlias"
            ADD CONSTRAINT "exEmployeeAliasPreferredDisplay"
            EXCLUDE USING gist (
                "employeeId" WITH =,
                "effectivePeriod" WITH &&
            )
            WHERE ("isPreferredDisplay" = TRUE);
    END IF;
END $$;

-- 2. Backfill function: mark unambiguous SHEET_SEED global aliases as preferred display
--    (never overrides an existing HR choice; skips employees with >=2 distinct SHEET_SEED aliases).
CREATE OR REPLACE FUNCTION hr."fnSeedPreferredDisplayFromSheet"()
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_updated INTEGER := 0;
BEGIN
    WITH candidates AS (
        SELECT
            a."aliasId",
            a."employeeId",
            COUNT(*) OVER (PARTITION BY a."employeeId") AS sheet_cnt
        FROM hr."coreEmployeeAlias" a
        WHERE a."aliasSource" = 'SHEET_SEED'
          AND a."branchId" IS NULL
          AND upper_inf(a."effectivePeriod")
          AND NOT EXISTS (
              SELECT 1 FROM hr."coreEmployeeAlias" p
              WHERE p."employeeId" = a."employeeId"
                AND p."isPreferredDisplay" = TRUE
                AND upper_inf(p."effectivePeriod")
          )
    ),
    updated AS (
        UPDATE hr."coreEmployeeAlias" a
        SET "isPreferredDisplay" = TRUE
        FROM candidates c
        WHERE a."aliasId" = c."aliasId"
          AND c.sheet_cnt = 1
        RETURNING a."aliasId"
    )
    SELECT COUNT(*)::INTEGER INTO v_updated FROM updated;

    RETURN v_updated;
END $$;

-- Run once idempotently during migration (backfills the 59 SHEET_SEED rows already in PG)
SELECT hr."fnSeedPreferredDisplayFromSheet"();

-- 3. SECURITY DEFINER RPC: FOUNDER/HR picks the ★ preferred display nickname for /lich
CREATE OR REPLACE FUNCTION hr."fnSetPreferredDisplayAlias"(
    p_alias_id       BIGINT,
    p_effective_from DATE,
    p_actor_email    VARCHAR,
    p_actor_role     VARCHAR
)
RETURNS TABLE (
    "aliasId"            BIGINT,
    "employeeId"         BIGINT,
    "aliasRaw"           VARCHAR,
    "isPreferredDisplay" BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role   VARCHAR(30);
    v_email  VARCHAR(120);
    v_target RECORD;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % không có quyền chọn tên hiển thị ưu tiên.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_target
    FROM hr."coreEmployeeAlias" a
    WHERE a."aliasId" = p_alias_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy alias #%.', p_alias_id
            USING ERRCODE = 'P0002';
    END IF;
    IF v_target."branchId" IS NOT NULL THEN
        RAISE EXCEPTION 'Chỉ alias toàn công ty (branchId NULL) mới được chọn làm tên hiển thị ưu tiên.'
            USING ERRCODE = '22023';
    END IF;
    IF NOT upper_inf(v_target."effectivePeriod") THEN
        RAISE EXCEPTION 'Không thể chọn alias đã hết hiệu lực.'
            USING ERRCODE = '55000';
    END IF;

    -- Serialize preferred-display flips for this employee
    PERFORM pg_advisory_xact_lock(hashtextextended('hr_alias_pref|' || v_target."employeeId"::TEXT, 0));

    -- Clear any overlapping preferred display alias for this employee first
    UPDATE hr."coreEmployeeAlias" a
    SET "isPreferredDisplay" = FALSE
    WHERE a."employeeId" = v_target."employeeId"
      AND a."aliasId" <> v_target."aliasId"
      AND a."isPreferredDisplay" = TRUE
      AND a."effectivePeriod" && v_target."effectivePeriod";

    UPDATE hr."coreEmployeeAlias" a
    SET "isPreferredDisplay" = TRUE,
        "confirmedBy"        = v_email,
        "confirmedDate"      = clock_timestamp()
    WHERE a."aliasId" = v_target."aliasId";

    RETURN QUERY SELECT
        v_target."aliasId",
        v_target."employeeId",
        v_target."aliasRaw"::VARCHAR,
        TRUE;
END $$;

-- 4. Update views (append columns only where needed; inline LATERAL avoids fan-out & respects hr_owner RBAC)
CREATE OR REPLACE VIEW hr."vwEmployeeAliases" AS
SELECT
    a."aliasId",
    a."employeeId",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    a."aliasRaw",
    a."aliasKey",
    lower(a."effectivePeriod") AS "effectiveFrom",
    COALESCE(upper(a."effectivePeriod") - 1, DATE '9999-12-31') AS "effectiveTo",
    a."aliasSource",
    a."confirmedBy",
    a."confirmedDate",
    a."isPreferredDisplay"
FROM hr."coreEmployeeAlias" a
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = a."branchId"
ORDER BY e."employeeCode" ASC, a."isPreferredDisplay" DESC, a."aliasRaw" ASC;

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
    a."approvedDate",
    a."templateId",
    hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"), e."displayName", e."employeeCode") AS "employeeNickName",
    a."cellSuffix",
    (a."cellSuffix" IS NOT NULL) AS "hasCellSuffix",
    CASE
        WHEN a."cellSuffix" IS NOT NULL
            THEN hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"), e."displayName", e."employeeCode") || ' ' || a."cellSuffix"
        ELSE hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"), e."displayName", e."employeeCode")
    END AS "cellLabel",
    v."horizonDays"
FROM hr."coreShiftAssignment" a
JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
JOIN hr."coreBranch" b ON b."branchId" = COALESCE(a."workBranchId", v."branchId")
JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN LATERAL (
    SELECT al."aliasRaw"
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = a."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = TRUE
      AND al."effectivePeriod" @> a."attendanceDate"
    ORDER BY al."aliasId" DESC
    LIMIT 1
) pn ON TRUE
ORDER BY t."startLocal" ASC, t."shiftCode" ASC, a."attendanceDate" ASC, e."employeeCode" ASC;

CREATE OR REPLACE VIEW hr."vwScheduleEmployeeOptions" AS
WITH base AS (
    SELECT
        e."employeeId",
        e."employeeCode",
        e."displayName",
        e."nickName",
        hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"), e."displayName", e."employeeCode") AS "employeeNickName",
        e."branchCode",
        e."isActive"
    FROM hr."vwEmployeeDirectory" e
    LEFT JOIN LATERAL (
        SELECT al."aliasRaw"
        FROM hr."coreEmployeeAlias" al
        WHERE al."employeeId" = e."employeeId"
          AND al."branchId" IS NULL
          AND al."isPreferredDisplay" = TRUE
          AND al."effectivePeriod" @> (timezone('Asia/Ho_Chi_Minh', now()))::DATE
        ORDER BY al."aliasId" DESC
        LIMIT 1
    ) pn ON TRUE
    WHERE e."isActive" = TRUE
      AND e."employeeCode" NOT LIKE 'DEMO%'
)
SELECT
    b."employeeId",
    b."employeeCode",
    b."displayName",
    b."employeeNickName",
    b."branchCode",
    COUNT(*) OVER (PARTITION BY hr."fnAliasKey"(b."employeeNickName"))::INTEGER AS "nickNameCount"
FROM base b
ORDER BY b."employeeNickName" ASC, b."employeeCode" ASC;

-- 5. Update fnUpdateScheduleCell & fnAddScheduleCell (same 7-arg signatures & grants!)
--    so returned employeeNickName and self-repeat check use preferred display nickname.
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
    v_role       VARCHAR(30);
    v_email      VARCHAR(120);
    v_ver        RECORD;
    v_period_st  VARCHAR(20);
    v_tpl        RECORD;
    v_emp        RECORD;
    v_pref_nick  TEXT;
    v_shift_code VARCHAR(50);
    v_emp_code   VARCHAR(50);
    v_suffix     TEXT;
    v_nick       TEXT;
    v_start_ts   TIMESTAMPTZ;
    v_end_ts     TIMESTAMPTZ;
    v_period     TSTZRANGE;
    v_overlap    BOOLEAN;
    v_new_aid    BIGINT;
    v_warnings   INTEGER := 0;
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

    v_shift_code := UPPER(BTRIM(COALESCE(p_shift_code, '')));
    SELECT t."templateId", t."shiftCode", t."startLocal", t."durationMin"
      INTO v_tpl
    FROM hr."coreShiftTemplate" t
    WHERE UPPER(t."shiftCode") = v_shift_code
      AND t."effectiveStatus" = 'ACTIVE'
      AND t."effectivePeriod" IS NOT NULL
      AND t."effectivePeriod" @> p_attendance_date
    ORDER BY t."versionNo" DESC
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy ca % còn hiệu lực ngày %.', v_shift_code, p_attendance_date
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

-- 6. Ownership & least-privilege RBAC grants
ALTER FUNCTION hr."fnSeedPreferredDisplayFromSheet"() OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnSeedPreferredDisplayFromSheet"() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnSeedPreferredDisplayFromSheet"() TO hr_portal_rw;

ALTER FUNCTION hr."fnSetPreferredDisplayAlias"(BIGINT, DATE, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnSetPreferredDisplayAlias"(BIGINT, DATE, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnSetPreferredDisplayAlias"(BIGINT, DATE, VARCHAR, VARCHAR) TO hr_portal_rw;

GRANT SELECT ON hr."coreEmployeeAlias" TO hr_owner;
ALTER VIEW hr."vwEmployeeAliases" OWNER TO hr_owner;
ALTER VIEW hr."vwScheduleMatrix" OWNER TO hr_owner;
ALTER VIEW hr."vwScheduleEmployeeOptions" OWNER TO hr_owner;
GRANT SELECT ON hr."vwEmployeeAliases", hr."vwScheduleMatrix", hr."vwScheduleEmployeeOptions" TO hr_app;

ALTER FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;

ALTER FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
