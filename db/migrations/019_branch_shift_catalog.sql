-- 019_branch_shift_catalog.sql
-- Branch-scoped shift catalog from 'Ca Lam Viec' (60 shifts: CN1=23, CN2=15, CN3=6, CN4=16).
-- Enforces CN-only shift selection in /lich dropdown AND rejects cross-CN shifts in fnAddScheduleCell.
-- Uses immutable fnShiftKey (handles Đ/đ -> D/d so CN1_DP_CĐ / CN1_TLVH_CĐ match coreShiftTemplate 60/60).
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Immutable shift key normalizer (Vietnamese Đ/đ -> D/d, strip combining marks, uppercase)
CREATE OR REPLACE FUNCTION hr."fnShiftKey"(p_raw TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT UPPER(
        BTRIM(
            regexp_replace(
                regexp_replace(
                    normalize(
                        translate(COALESCE(p_raw, ''), 'ĐÐđð', 'DDdd'),
                        NFD
                    ),
                    E'[\\u0300-\\u036f]',
                    '',
                    'g'
                ),
                '\s+',
                '',
                'g'
            )
        )
    );
$$;

-- 2. Branch-scoped shift catalog table (SCD2 temporal uniqueness: 1 CN per shiftKey)
CREATE TABLE IF NOT EXISTS hr."coreBranchShift" (
    "branchShiftId"   BIGSERIAL PRIMARY KEY,
    "branchId"        INTEGER NOT NULL REFERENCES hr."coreBranch"("branchId"),
    "shiftCode"       VARCHAR(60) NOT NULL,
    "shiftKey"        TEXT GENERATED ALWAYS AS (hr."fnShiftKey"("shiftCode")) STORED,
    "deptName"        VARCHAR(60),
    "positionCode"    VARCHAR(40),
    "shiftLabel"      VARCHAR(40),
    "meaningNote"     TEXT,
    "startLocal"      TIME,
    "endLocal"        TIME,
    "expectedPunches" INTEGER,
    "breakMin"        NUMERIC(6,2),
    "paidHours"       NUMERIC(6,2),
    "rowHash"         CHAR(64) NOT NULL,
    "validPeriod"     TSTZRANGE NOT NULL DEFAULT tstzrange(now(), NULL, '[)'),
    "createdDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT "uxBranchShiftTemporal"
        UNIQUE ("shiftKey", "validPeriod" WITHOUT OVERLAPS)
);

-- 3. Read-only branch-scoped shift options view (joins active coreShiftTemplate via fnShiftKey)
CREATE OR REPLACE VIEW hr."vwBranchShiftOptions" AS
SELECT
    bs."branchShiftId",
    bs."branchId",
    b."branchCode",
    t."templateId",
    bs."shiftCode",
    t."shiftCode" AS "templateShiftCode",
    bs."shiftKey",
    t."startLocal",
    (t."startLocal" + MAKE_INTERVAL(mins => t."durationMin"))::TIME AS "endLocal",
    t."durationMin",
    bs."deptName",
    bs."positionCode",
    bs."shiftLabel",
    bs."meaningNote",
    bs."breakMin",
    bs."paidHours",
    t."ruleOwner"
FROM hr."coreBranchShift" bs
JOIN hr."coreBranch" b ON b."branchId" = bs."branchId"
JOIN LATERAL (
    SELECT st.*
    FROM hr."coreShiftTemplate" st
    WHERE hr."fnShiftKey"(st."shiftCode") = bs."shiftKey"
      AND st."effectiveStatus" = 'ACTIVE'
      AND st."effectivePeriod" IS NOT NULL
      AND upper_inf(st."validPeriod")
    ORDER BY st."versionNo" DESC
    LIMIT 1
) t ON TRUE
WHERE upper_inf(bs."validPeriod")
ORDER BY b."branchCode" ASC, t."startLocal" ASC, bs."shiftCode" ASC;

-- 4. Upgrade fnAddScheduleCell (same 7-arg signature & grants!) with:
--    - fnShiftKey matching (supports CĐ / CD seamlessly)
--    - Strict CN-only guard when coreBranchShift is populated (rejects cross-CN with 23514)
--    - Preferred display nickname (from Migration 018)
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

    -- Enforce CN-only shift catalog whenever catalog rows exist for the version's branch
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

-- 5. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreBranchShift" TO hr_owner;
ALTER VIEW hr."vwBranchShiftOptions" OWNER TO hr_owner;
GRANT SELECT ON hr."vwBranchShiftOptions" TO hr_app;

GRANT SELECT ON hr."coreBranchShift", hr."coreBranch" TO hr_adjust_owner;
ALTER FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnAddScheduleCell"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
