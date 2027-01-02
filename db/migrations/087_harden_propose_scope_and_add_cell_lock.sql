-- Migration 087: Batch E1b hardening
-- 1. hr."fnAddScheduleCell": acquire exclusive hr_sched_day_lock advisory lock + corePayrollPeriod SHARE lock
--    before checking fnIsScheduleDayLocked (closing empty-day concurrent lock race with fnToggleScheduleDayLock),
--    using key format matching migration 086; enforce fnShiftKey-based approval guard for OPS_PAYROLL (CĐ/CD).
-- 2. hr."fnProposePunchAdjustment": add isCurrent filter, hr_sched_emp advisory lock, DB-side single-team &
--    non-UNSCHEDULED/DRAFT scope check (before idempotency replay), key-payload check on idempotency replay
--    (employeeId/attendanceDate/actionCode/targetPunchId/newPunchDate), and cross-day punch check (Asia/Ho_Chi_Minh).
-- Preserves SECURITY DEFINER, hr_adjust_owner, pinned search_path, and least-privilege GRANTs.

BEGIN;

SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE FUNCTION hr."fnAddScheduleCell"(
    p_version_id      bigint,
    p_shift_code      character varying,
    p_attendance_date date,
    p_employee_code   character varying,
    p_cell_suffix     character varying,
    p_actor_email     character varying,
    p_actor_role      character varying
)
RETURNS TABLE(
    "assignmentId"     bigint,
    "employeeId"       bigint,
    "employeeCode"     character varying,
    "employeeNickName" text,
    "displayName"      text,
    "cellSuffix"       character varying,
    origin             character varying,
    "actionCode"       character varying,
    "restWarnings"     integer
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

    LOCK TABLE hr."corePayrollPeriod" IN SHARE MODE;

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

    -- Synchronize with fnToggleScheduleDayLock and fnClearSchedule* (covers empty days too; matches 086 key format).
    PERFORM pg_advisory_xact_lock(
        hashtextextended('hr_sched_day_lock|' || v_ver."branchId"::TEXT || '|' || p_attendance_date::TEXT, 0)
    );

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

    -- Enforce fnShiftKey-based group approval guard (CĐ/CD equivalence) for OPS_PAYROLL.
    -- Fail closed if any group on the version is APPROVED/PENDING_APPROVAL and the shift
    -- is either in an approved/pending group OR has no active catalog mapping for the branch.
    IF v_role NOT IN ('HR', 'FOUNDER') AND EXISTS (
        SELECT 1
        FROM hr."coreSchedGroupApproval" ga
        WHERE ga."versionId" = p_version_id
          AND ga."approvalStatus" IN ('APPROVED', 'PENDING_APPROVAL')
    ) AND (
        EXISTS (
            SELECT 1
            FROM hr."coreBranchShift" bs
            JOIN hr."coreSchedGroupApproval" ga
              ON ga."versionId" = p_version_id
             AND ga."scheduleGroup" = bs."scheduleGroup"
             AND ga."approvalStatus" IN ('APPROVED', 'PENDING_APPROVAL')
            WHERE bs."branchId" = v_ver."branchId"
              AND bs."shiftKey" = v_shift_key
              AND upper_inf(bs."validPeriod")
        )
        OR NOT EXISTS (
            SELECT 1
            FROM hr."coreBranchShift" bs
            WHERE bs."branchId" = v_ver."branchId"
              AND bs."shiftKey" = v_shift_key
              AND upper_inf(bs."validPeriod")
        )
    ) THEN
        RAISE EXCEPTION 'Nhóm lịch đã duyệt hoặc đang chờ duyệt; chỉ HR hoặc FOUNDER được thêm ca.'
            USING ERRCODE = '42501';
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
    ORDER BY t."versionNo" DESC, t."templateId" DESC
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

ALTER FUNCTION hr."fnAddScheduleCell"(bigint, character varying, date, character varying, character varying, character varying, character varying)
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnAddScheduleCell"(bigint, character varying, date, character varying, character varying, character varying, character varying)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnAddScheduleCell"(bigint, character varying, date, character varying, character varying, character varying, character varying)
    TO hr_portal_rw;

GRANT SELECT ON TABLE hr."vwScheduleMatrix", hr."vwPrelimReview" TO hr_adjust_owner;
GRANT SELECT ON TABLE hr."vwShiftEffectiveHistory" TO hr_portal_rw;

CREATE OR REPLACE FUNCTION hr."fnProposePunchAdjustment"(
    p_employee_code   character varying,
    p_attendance_date date,
    p_action_code     character varying,
    p_target_punch_id bigint,
    p_new_punch_date  timestamp with time zone,
    p_reason_code     character varying,
    p_evidence_ref    text,
    p_note            text,
    p_actor_email     character varying,
    p_actor_role      character varying,
    p_idempotency_key character varying DEFAULT NULL::character varying,
    p_batch_id        uuid DEFAULT NULL::uuid
)
RETURNS TABLE(
    "adjustmentId"            bigint,
    "adjustmentKey"           uuid,
    revision                  integer,
    "statusCode"              character varying,
    "brdPass"                 boolean,
    "brdViolationCodes"       text,
    "requiresFounderApproval" boolean
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_emp_id            BIGINT;
    v_dev_code          VARCHAR(50);
    v_period_month      DATE;
    v_period_status     VARCHAR(20);
    v_raw_punch_date    TIMESTAMPTZ;
    v_raw_hash          CHAR(64);
    v_raw_dev_code      VARCHAR(50);
    v_existing          RECORD;
    v_violations        TEXT[] := ARRAY[]::TEXT[];
    v_brd_pass          BOOLEAN;
    v_req_founder       BOOLEAN;
    v_new_key           UUID;
    v_new_id            BIGINT;
    v_now               TIMESTAMPTZ := clock_timestamp();
    v_shift_codes       TEXT;
    v_raw_count         INTEGER;
    v_has_no_punch      BOOLEAN := FALSE;
    v_has_any_fraud_sig BOOLEAN := FALSE;
    v_has_med_high_sig  BOOLEAN := FALSE;
    v_day_tier          VARCHAR(20) := 'ATTENTION';
    v_delta_min         NUMERIC;
    v_close_gap         BOOLEAN := FALSE;
    v_role_norm         VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_forced_group      VARCHAR(30);
    v_sched_groups      TEXT[];
    v_pr_count          INTEGER := 0;
    v_pr_bad            INTEGER := 0;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM hr."coreRolePermission"
        WHERE "roleCode" = p_actor_role
          AND "permissionCode" = 'punch:adjust:propose'
    ) THEN
        RAISE EXCEPTION 'Role % lacks permission punch:adjust:propose.', p_actor_role
            USING ERRCODE = '42501';
    END IF;

    IF p_action_code NOT IN ('ADD', 'SUPPRESS', 'RETIME') THEN
        RAISE EXCEPTION 'Invalid actionCode: %', p_action_code USING ERRCODE = '22023';
    END IF;

    IF NULLIF(BTRIM(COALESCE(p_reason_code, '')), '') IS NULL THEN
        RAISE EXCEPTION 'reasonCode is required.' USING ERRCODE = '22023';
    END IF;

    IF NULLIF(BTRIM(COALESCE(p_actor_email, '')), '') IS NULL THEN
        RAISE EXCEPTION 'actor email is required.' USING ERRCODE = '22023';
    END IF;

    SELECT e."employeeId", e."deviceEmployeeCode"
    INTO v_emp_id, v_dev_code
    FROM hr."coreEmployee" e
    WHERE e."employeeCode" = p_employee_code
      AND e."isCurrent" = TRUE;
    IF v_emp_id IS NULL THEN
        RAISE EXCEPTION 'Employee not found: %', p_employee_code USING ERRCODE = '22023';
    END IF;

    v_period_month := DATE_TRUNC('month', p_attendance_date)::DATE;
    SELECT p."periodStatus" INTO v_period_status
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = v_period_month
    FOR SHARE;
    IF v_period_status IS NULL THEN
        RAISE EXCEPTION 'Payroll period % does not exist.', v_period_month USING ERRCODE = '55000';
    END IF;
    IF v_period_status NOT IN ('OPEN', 'REOPENED') THEN
        RAISE EXCEPTION 'Payroll period % is %; adjustments are blocked.', v_period_month, v_period_status
            USING ERRCODE = '55000';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended('hr_sched_emp|' || v_emp_id::TEXT, 0));
    PERFORM pg_advisory_xact_lock(hashtextextended(v_emp_id::TEXT || '|' || TO_CHAR(p_attendance_date, 'YYYY-MM-DD'), 0));

    -- Authoritative DB-side team scope re-check inside the write transaction (before idempotency replay).
    IF v_role_norm IN ('APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
        v_forced_group := CASE
            WHEN v_role_norm = 'APPROVER_BAN_HANG' THEN 'BAN_HANG'
            ELSE 'KHO_HANG'
        END;
        SELECT ARRAY_AGG(DISTINCT UPPER(TRIM(COALESCE(sm."scheduleGroup", '__NONE__'))))
          INTO v_sched_groups
        FROM hr."vwScheduleMatrix" sm
        WHERE sm."employeeCode" = p_employee_code
          AND sm."attendanceDate" = p_attendance_date;
        IF COALESCE(array_length(v_sched_groups, 1), 0) <> 1
           OR v_sched_groups[1] <> v_forced_group THEN
            RAISE EXCEPTION 'Role % chỉ được đề xuất chỉnh chấm công thuộc đội %.', p_actor_role, v_forced_group
                USING ERRCODE = '42501';
        END IF;
        SELECT
            COUNT(*)::INTEGER,
            COUNT(*) FILTER (
                WHERE UPPER(TRIM(COALESCE(pr."scheduleGroup", ''))) <> v_forced_group
                   OR UPPER(TRIM(COALESCE(pr."shiftCode", ''))) = 'UNSCHEDULED'
            )::INTEGER
          INTO v_pr_count, v_pr_bad
        FROM hr."vwPrelimReview" pr
        WHERE pr."employeeCode" = p_employee_code
          AND pr."attendanceDate" = p_attendance_date;
        IF v_pr_count = 0 OR v_pr_bad > 0 THEN
            RAISE EXCEPTION 'Role % chỉ được đề xuất chỉnh chấm công thuộc đội % (không bao gồm UNSCHEDULED/DRAFT).', p_actor_role, v_forced_group
                USING ERRCODE = '42501';
        END IF;
    END IF;

    IF p_idempotency_key IS NOT NULL THEN
        SELECT a."adjustmentId", a."adjustmentKey", a."revision", a."statusCode",
               a."brdPass", a."brdViolationCodes", a."requiresFounderApproval",
               a."employeeId", a."attendanceDate", a."actionCode", a."targetPunchId", a."newPunchDate",
               a."reasonCode", a."evidenceRef", a."note", a."batchId"
        INTO v_existing
        FROM hr."corePunchAdjustment" a
        WHERE a."proposedBy" = BTRIM(p_actor_email)
          AND a."idempotencyKey" = p_idempotency_key
          AND a."revision" = 1;
        IF FOUND THEN
            IF v_existing."employeeId" IS DISTINCT FROM v_emp_id
               OR v_existing."attendanceDate" IS DISTINCT FROM p_attendance_date
               OR v_existing."actionCode" IS DISTINCT FROM p_action_code
               OR v_existing."targetPunchId" IS DISTINCT FROM p_target_punch_id
               OR v_existing."newPunchDate" IS DISTINCT FROM p_new_punch_date
               OR v_existing."reasonCode" IS DISTINCT FROM BTRIM(p_reason_code)
               OR v_existing."evidenceRef" IS DISTINCT FROM NULLIF(BTRIM(COALESCE(p_evidence_ref, '')), '')
               OR v_existing."note" IS DISTINCT FROM NULLIF(BTRIM(COALESCE(p_note, '')), '')
               OR v_existing."batchId" IS DISTINCT FROM p_batch_id THEN
                RAISE EXCEPTION 'idempotencyKey % đã được dùng cho yêu cầu khác.', p_idempotency_key
                    USING ERRCODE = '22023';
            END IF;
            RETURN QUERY SELECT
                v_existing."adjustmentId", v_existing."adjustmentKey", v_existing."revision",
                v_existing."statusCode", v_existing."brdPass", v_existing."brdViolationCodes",
                v_existing."requiresFounderApproval";
            RETURN;
        END IF;
    END IF;

    -- Read canonical day tier directly from hr."vwPunchReviewQueue" (single source of truth; zero duplicated logic!)
    SELECT
        q."reviewTier",
        BOOL_OR(q."punchStatusFlag" = 'No Punch'),
        STRING_AGG(q."shiftCode", ',')
    INTO v_day_tier, v_has_no_punch, v_shift_codes
    FROM hr."vwPunchReviewQueue" q
    WHERE q."employeeCode" = p_employee_code
      AND q."attendanceDate" = p_attendance_date
    GROUP BY q."reviewTier"
    ORDER BY CASE q."reviewTier" WHEN 'ESCALATION' THEN 0 WHEN 'ATTENTION' THEN 1 ELSE 2 END
    LIMIT 1;

    IF v_day_tier IS NULL THEN
        v_day_tier := 'ATTENTION';
    END IF;

    SELECT
        COALESCE(BOOL_OR(f."riskClass" IN ('FRAUD_REVIEW', 'POLICY_REVIEW')), FALSE)
    INTO v_has_any_fraud_sig
    FROM hr."vwFraudSignals" f
    WHERE f."employeeCode" = p_employee_code
      AND f."attendanceDate" = p_attendance_date;

    -- Server-side GOOD-row guard (never rely on hiding the HTML button!)
    IF v_day_tier = 'GOOD' THEN
        IF NULLIF(BTRIM(COALESCE(p_evidence_ref, '')), '') IS NULL THEN
            RAISE EXCEPTION 'Cannot adjust GOOD (clean) attendance day without evidenceRef and FOUNDER override.'
                USING ERRCODE = '42501';
        END IF;
        v_violations := ARRAY_APPEND(v_violations, 'GOOD_ROW_DISPUTE');
    ELSIF v_day_tier = 'ESCALATION' THEN
        v_violations := ARRAY_APPEND(v_violations, 'ESCALATION_DAY');
    END IF;

    IF p_action_code IN ('SUPPRESS', 'RETIME') THEN
        IF p_target_punch_id IS NULL THEN
            RAISE EXCEPTION 'targetPunchId is required for %.', p_action_code USING ERRCODE = '22023';
        END IF;
        SELECT c."punchDate", c."punchHash", c."deviceEmployeeCode"
        INTO v_raw_punch_date, v_raw_hash, v_raw_dev_code
        FROM hr."corePunch" c
        WHERE c."punchId" = p_target_punch_id;
        IF v_raw_hash IS NULL THEN
            RAISE EXCEPTION 'Raw punch not found: %', p_target_punch_id USING ERRCODE = '22023';
        END IF;
        IF v_dev_code IS NULL OR v_raw_dev_code <> v_dev_code THEN
            RAISE EXCEPTION 'Raw punch % does not belong to employee %.', p_target_punch_id, p_employee_code
                USING ERRCODE = '42501';
        END IF;
        IF (v_raw_punch_date AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE <> p_attendance_date THEN
            RAISE EXCEPTION 'Raw punch % does not belong to attendance date %.', p_target_punch_id, p_attendance_date
                USING ERRCODE = '42501';
        END IF;
    END IF;

    IF p_action_code IN ('ADD', 'RETIME') THEN
        IF p_new_punch_date IS NULL THEN
            RAISE EXCEPTION 'newPunchDate is required for %.', p_action_code USING ERRCODE = '22023';
        END IF;
        IF p_new_punch_date > (v_now + INTERVAL '5 minutes') THEN
            v_violations := ARRAY_APPEND(v_violations, 'FUTURE_TIMESTAMP');
        END IF;
        IF p_new_punch_date < (p_attendance_date::TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh' - INTERVAL '12 hours')
           OR p_new_punch_date > (p_attendance_date::TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh' + INTERVAL '36 hours') THEN
            v_violations := ARRAY_APPEND(v_violations, 'OUT_OF_SHIFT_WINDOW');
        END IF;
    END IF;

    SELECT COUNT(*)::INTEGER INTO v_raw_count
    FROM hr."corePunch" c
    WHERE c."deviceEmployeeCode" = v_dev_code
      AND c."punchSource" = 'MITA'
      AND (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE = p_attendance_date;

    IF p_action_code = 'RETIME' THEN
        v_delta_min := ABS(EXTRACT(EPOCH FROM (p_new_punch_date - v_raw_punch_date)) / 60.0);
        IF v_delta_min > 60 THEN
            v_violations := ARRAY_APPEND(v_violations, 'DELTA_OVER_60M');
        END IF;
    END IF;

    IF p_action_code IN ('ADD', 'RETIME') THEN
        SELECT EXISTS (
            SELECT 1 FROM hr."corePunch" c
            WHERE c."deviceEmployeeCode" = v_dev_code
              AND c."punchId" <> COALESCE(p_target_punch_id, -1)
              AND ABS(EXTRACT(EPOCH FROM (c."punchDate" - p_new_punch_date))) < 900
        ) INTO v_close_gap;
        IF v_close_gap THEN
            v_violations := ARRAY_APPEND(v_violations, 'WITHIN_DEBOUNCE_900S');
        END IF;
    END IF;

    IF p_action_code = 'ADD' AND COALESCE(v_has_no_punch, FALSE)
       AND NULLIF(BTRIM(COALESCE(p_evidence_ref, '')), '') IS NULL THEN
        v_violations := ARRAY_APPEND(v_violations, 'MISSING_EVIDENCE_NO_PUNCH');
    END IF;

    IF COALESCE(v_shift_codes, '') ILIKE '%TX%'
       AND p_action_code = 'ADD'
       AND v_raw_count = 3 THEN
        v_violations := ARRAY_APPEND(v_violations, 'TX_FLOOR_600M_TRIGGER');
    END IF;

    IF p_action_code IN ('SUPPRESS', 'RETIME') AND v_has_any_fraud_sig THEN
        v_violations := ARRAY_APPEND(v_violations, 'FRAUD_SIGNAL_DAY');
    END IF;

    v_brd_pass := (CARDINALITY(v_violations) = 0);
    v_req_founder := NOT v_brd_pass;
    v_new_key := gen_random_uuid();

    INSERT INTO hr."corePunchAdjustment" (
        "adjustmentKey", "batchId", "revision", "idempotencyKey",
        "employeeId", "attendanceDate", "periodMonth",
        "actionCode", "targetPunchId", "rawPunchHashSnapshot", "newPunchDate",
        "reasonCode", "evidenceRef", "note",
        "statusCode", "brdPass", "brdViolationCodes", "requiresFounderApproval",
        "proposedBy", "proposedRole", "proposedDate",
        "validFromDate", "validToDate"
    ) VALUES (
        v_new_key, p_batch_id, 1, p_idempotency_key,
        v_emp_id, p_attendance_date, v_period_month,
        p_action_code, p_target_punch_id, v_raw_hash, p_new_punch_date,
        BTRIM(p_reason_code), NULLIF(BTRIM(COALESCE(p_evidence_ref, '')), ''), NULLIF(BTRIM(COALESCE(p_note, '')), ''),
        'PROPOSED', v_brd_pass, NULLIF(ARRAY_TO_STRING(v_violations, ','), ''), v_req_founder,
        BTRIM(p_actor_email), p_actor_role, v_now,
        v_now, NULL
    )
    RETURNING hr."corePunchAdjustment"."adjustmentId" INTO v_new_id;

    RETURN QUERY SELECT
        v_new_id, v_new_key, 1, 'PROPOSED'::VARCHAR(20),
        v_brd_pass, NULLIF(ARRAY_TO_STRING(v_violations, ','), ''), v_req_founder;
END $function$;

ALTER FUNCTION hr."fnProposePunchAdjustment"(character varying, date, character varying, bigint, timestamp with time zone, character varying, text, text, character varying, character varying, character varying, uuid)
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnProposePunchAdjustment"(character varying, date, character varying, bigint, timestamp with time zone, character varying, text, text, character varying, character varying, character varying, uuid)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnProposePunchAdjustment"(character varying, date, character varying, bigint, timestamp with time zone, character varying, text, text, character varying, character varying, character varying, uuid)
    TO hr_portal_rw;

COMMIT;
