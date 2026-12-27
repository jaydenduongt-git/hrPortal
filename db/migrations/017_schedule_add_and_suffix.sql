-- 017_schedule_add_and_suffix.sql
-- Adds:
--   1. Display-only per-cell suffix ("cellSuffix" VARCHAR(20)) on hr."coreShiftAssignment"
--      (NEVER modifies employeeNickName/displayName/coreEmployeeAlias; ignored by payroll/attendance).
--   2. Helper functions: hr."fnNormalizeCellSuffix", hr."fnEmployeeNickName".
--   3. Audit trail extension: oldCellSuffix, newCellSuffix, actionCode IN ('ADD','REASSIGN','CLEAR','SUFFIX').
--   4. Views: extended hr."vwScheduleMatrix", new hr."vwShiftTemplateOptions", hr."vwScheduleEmployeeOptions".
--   5. RPCs: 7-arg hr."fnUpdateScheduleCell" (replaces 5-arg) and new hr."fnAddScheduleCell"
--      with cross-branch advisory lock + full tstzrange overlap check (fixes 016 periodStart scope).
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Pure helpers (immutable, NFC-safe, Vietnamese diacritics preserved)
CREATE OR REPLACE FUNCTION hr."fnNormalizeCellSuffix"(p_raw TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT NULLIF(
        BTRIM(
            regexp_replace(
                normalize(COALESCE(p_raw, ''), NFC),
                '\s+',
                ' ',
                'g'
            )
        ),
        ''
    );
$$;

CREATE OR REPLACE FUNCTION hr."fnEmployeeNickName"(
    p_nick    TEXT,
    p_display TEXT,
    p_code    TEXT
)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT COALESCE(
        NULLIF(BTRIM(p_nick), ''),
        NULLIF(BTRIM(p_display), ''),
        NULLIF(BTRIM(p_code), '')
    );
$$;

-- 2. Add nullable display-only cellSuffix (metadata-only DDL)
ALTER TABLE hr."coreShiftAssignment"
    ADD COLUMN IF NOT EXISTS "cellSuffix" VARCHAR(20);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'hr."coreShiftAssignment"'::regclass
          AND conname = 'ckShiftAssignmentCellSuffix'
    ) THEN
        ALTER TABLE hr."coreShiftAssignment"
            ADD CONSTRAINT "ckShiftAssignmentCellSuffix"
            CHECK (
                "cellSuffix" IS NULL
                OR (
                    "cellSuffix" = hr."fnNormalizeCellSuffix"("cellSuffix")
                    AND char_length("cellSuffix") BETWEEN 1 AND 20
                    AND "cellSuffix" !~ E'[\\x00-\\x1F\\x7F]'
                    AND "cellSuffix" !~ E'[\\u202A-\\u202E\\u2066-\\u2069]'
                )
            );
    END IF;
END $$;

-- 3. Extend immutable audit table with suffix columns & ADD/SUFFIX action codes
ALTER TABLE hr."coreShiftAssignmentAudit"
    ADD COLUMN IF NOT EXISTS "oldCellSuffix" VARCHAR(20),
    ADD COLUMN IF NOT EXISTS "newCellSuffix" VARCHAR(20);

DO $$
DECLARE
    v_con TEXT;
BEGIN
    FOR v_con IN
        SELECT c.conname
        FROM pg_constraint c
        WHERE c.conrelid = 'hr."coreShiftAssignmentAudit"'::regclass
          AND c.contype = 'c'
          AND pg_get_constraintdef(c.oid) ILIKE '%actionCode%'
          AND c.conname <> 'ckShiftAssignmentAuditAction'
    LOOP
        EXECUTE format('ALTER TABLE hr."coreShiftAssignmentAudit" DROP CONSTRAINT %I', v_con);
    END LOOP;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'hr."coreShiftAssignmentAudit"'::regclass
          AND conname = 'ckShiftAssignmentAuditAction'
    ) THEN
        ALTER TABLE hr."coreShiftAssignmentAudit"
            ADD CONSTRAINT "ckShiftAssignmentAuditAction"
            CHECK ("actionCode" IN ('ADD', 'REASSIGN', 'CLEAR', 'SUFFIX'));
    END IF;
END $$;

-- 4. Views (only append columns to vwScheduleMatrix so CREATE OR REPLACE is lossless)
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
    hr."fnEmployeeNickName"(e."nickName", e."displayName", e."employeeCode") AS "employeeNickName",
    a."cellSuffix",
    (a."cellSuffix" IS NOT NULL) AS "hasCellSuffix",
    CASE
        WHEN a."cellSuffix" IS NOT NULL
            THEN hr."fnEmployeeNickName"(e."nickName", e."displayName", e."employeeCode") || ' ' || a."cellSuffix"
        ELSE hr."fnEmployeeNickName"(e."nickName", e."displayName", e."employeeCode")
    END AS "cellLabel",
    v."horizonDays"
FROM hr."coreShiftAssignment" a
JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
JOIN hr."coreBranch" b ON b."branchId" = COALESCE(a."workBranchId", v."branchId")
JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
ORDER BY t."startLocal" ASC, t."shiftCode" ASC, a."attendanceDate" ASC, e."employeeCode" ASC;

CREATE OR REPLACE VIEW hr."vwShiftTemplateOptions" AS
SELECT
    t."templateId",
    t."shiftCode",
    t."startLocal",
    (t."startLocal" + MAKE_INTERVAL(mins => t."durationMin"))::TIME AS "endLocal",
    t."durationMin",
    t."effectivePeriod",
    t."ruleOwner"
FROM hr."coreShiftTemplate" t
WHERE t."effectiveStatus" = 'ACTIVE'
  AND t."effectivePeriod" IS NOT NULL
  AND upper_inf(t."validPeriod")
ORDER BY t."startLocal" ASC, t."shiftCode" ASC;

CREATE OR REPLACE VIEW hr."vwScheduleEmployeeOptions" AS
WITH base AS (
    SELECT
        e."employeeId",
        e."employeeCode",
        e."displayName",
        e."nickName",
        hr."fnEmployeeNickName"(e."nickName", e."displayName", e."employeeCode") AS "employeeNickName",
        e."branchCode",
        e."isActive"
    FROM hr."vwEmployeeDirectory" e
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

-- 5. Replace 5-arg fnUpdateScheduleCell with 7-arg optimistic employee+suffix RPC
DROP FUNCTION IF EXISTS hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR);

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

    -- Case A: clear/remove employee from this DRAFT cell (preserves oldCellSuffix in audit)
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

    -- Validate & normalize suffix (reject control chars, bidi overrides, >20 chars)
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

    -- Resolve active current employee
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

    v_new_nick := hr."fnEmployeeNickName"(v_new_emp."nickName", v_new_emp."displayName", v_new_emp."employeeCode");

    -- Block repeating employee nickname inside suffix (e.g. "A Châu" + "A Châu TC")
    IF v_new_suffix IS NOT NULL AND v_new_nick IS NOT NULL THEN
        IF hr."fnAliasKey"(v_new_suffix) = hr."fnAliasKey"(v_new_nick)
           OR hr."fnAliasKey"(v_new_suffix) LIKE hr."fnAliasKey"(v_new_nick) || ' %' THEN
            RAISE EXCEPTION 'Không cần lặp lại tên nhân viên trong ghi chú (chỉ nhập phần thêm, ví dụ: TC).'
                USING ERRCODE = '22023';
        END IF;
    END IF;

    v_emp_changed := (v_new_emp."employeeId" <> v_cur."employeeId");
    v_suf_changed := (v_cur."cellSuffix" IS DISTINCT FROM v_new_suffix);

    -- No-op guard (no audit row written when nothing changed)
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

    -- Serialize cross-branch edits for this employee
    PERFORM pg_advisory_xact_lock(hashtextextended('hr_sched_emp|' || v_new_emp."employeeId"::TEXT, 0));

    -- Cross-branch overlap check across ALL DRAFT/PUBLISHED versions on actual time range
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

-- 6. New SECURITY DEFINER RPC to add a new employee assignment to a DRAFT cell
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

    v_nick := hr."fnEmployeeNickName"(v_emp."nickName", v_emp."displayName", v_emp."employeeCode");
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

    -- Same advisory lock key as fnUpdateScheduleCell
    PERFORM pg_advisory_xact_lock(hashtextextended('hr_sched_emp|' || v_emp."employeeId"::TEXT, 0));

    -- Cross-branch overlap check across ALL DRAFT/PUBLISHED versions on actual time range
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

-- 7. Ownership & least-privilege RBAC grants
ALTER VIEW hr."vwScheduleMatrix" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleMatrix" TO hr_app;

GRANT SELECT ON hr."coreShiftTemplate" TO hr_owner;
ALTER VIEW hr."vwShiftTemplateOptions" OWNER TO hr_owner;
GRANT SELECT ON hr."vwShiftTemplateOptions" TO hr_app;

ALTER VIEW hr."vwScheduleEmployeeOptions" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleEmployeeOptions" TO hr_app;

ALTER FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnUpdateScheduleCell"(BIGINT, BIGINT, VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;

ALTER FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
