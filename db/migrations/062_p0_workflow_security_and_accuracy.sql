-- 062_p0_workflow_security_and_accuracy.sql
-- Consolidated P0 fixes from 3-model consensus review (Gemini + Claude + Codex):
--   1. fnBulkApproveAttendanceDecisions accepts status IN ('DRAFT', 'PENDING').
--   2. fnRecordAttendanceDecision refuses to overwrite APPROVED rows (must Revoke first).
--   3. fnSetPortalUserPin enforces RBAC on both existing and target roleCode (HR -> EMPLOYEE only).
--   4. hr."fnNightOverlapMin" + vwPrelimReview eliminate 2x double-counting on multi-shift days,
--      compute real 22:00-06:00 nightMin, use shift durationMin for OT, cap man-day <= 1.00/day,
--      and drop the wasted ORDER BY inside the view.
-- Uses CREATE OR REPLACE VIEW only (preserves all existing GRANT SELECT permissions).

BEGIN;

CREATE OR REPLACE FUNCTION hr."fnNightOverlapMin"(p_start timestamptz, p_end timestamptz)
RETURNS integer
LANGUAGE plpgsql
IMMUTABLE
AS $fn$
DECLARE
    v_s_local timestamp;
    v_e_local timestamp;
    v_d       date;
    v_end_d   date;
    v_total   integer := 0;
    v_w1s     timestamp;
    v_w1e     timestamp;
    v_w2s     timestamp;
    v_w2e     timestamp;
BEGIN
    IF p_start IS NULL OR p_end IS NULL OR p_end <= p_start THEN
        RETURN 0;
    END IF;
    v_s_local := p_start AT TIME ZONE 'Asia/Ho_Chi_Minh';
    v_e_local := p_end AT TIME ZONE 'Asia/Ho_Chi_Minh';
    v_d := v_s_local::date;
    v_end_d := v_e_local::date;
    WHILE v_d <= v_end_d LOOP
        -- Window 1: 00:00..06:00
        v_w1s := v_d::timestamp;
        v_w1e := v_d::timestamp + INTERVAL '6 hours';
        IF v_e_local > v_w1s AND v_s_local < v_w1e THEN
            v_total := v_total + GREATEST(0, floor(EXTRACT(epoch FROM (LEAST(v_e_local, v_w1e) - GREATEST(v_s_local, v_w1s))) / 60.0)::integer);
        END IF;
        -- Window 2: 22:00..24:00
        v_w2s := v_d::timestamp + INTERVAL '22 hours';
        v_w2e := (v_d + 1)::timestamp;
        IF v_e_local > v_w2s AND v_s_local < v_w2e THEN
            v_total := v_total + GREATEST(0, floor(EXTRACT(epoch FROM (LEAST(v_e_local, v_w2e) - GREATEST(v_s_local, v_w2s))) / 60.0)::integer);
        END IF;
        v_d := v_d + 1;
    END LOOP;
    RETURN v_total;
END;
$fn$;

CREATE OR REPLACE FUNCTION hr."fnRecordAttendanceDecision"(
    p_employee_code character varying,
    p_attendance_date date,
    p_shift_code character varying,
    p_expected_rev integer,
    p_allow_early boolean,
    p_allow_late boolean,
    p_extra_shift boolean,
    p_note text,
    p_actor_email character varying,
    p_actor_role character varying
)
RETURNS TABLE(
    "decisionId" bigint,
    "employeeCode" character varying,
    "attendanceDate" date,
    "shiftCode" character varying,
    revision integer,
    "decisionStatus" character varying,
    "allowEarly" boolean,
    "allowLate" boolean,
    "extraShiftFlag" boolean,
    note text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_code      VARCHAR(50) := UPPER(TRIM(COALESCE(p_employee_code, '')));
    v_shift     VARCHAR(50) := TRIM(COALESCE(p_shift_code, ''));
    v_note      TEXT := NULLIF(BTRIM(COALESCE(p_note, '')), '');
    v_eid       BIGINT;
    v_period_st VARCHAR(20);
    v_cur       RECORD;
    v_new_rev   INTEGER := 1;
    v_new_id    BIGINT;
    v_now       TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền ghi nhận quyết định duyệt công.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' OR v_code = '' OR v_shift = '' OR p_attendance_date IS NULL THEN
        RAISE EXCEPTION 'Thiếu thông tin nhân viên, ngày hoặc ca làm việc.' USING ERRCODE = '22023';
    END IF;

    SELECT e."employeeId" INTO v_eid
    FROM hr."vwEmployeeCurrent" e
    WHERE UPPER(e."employeeCode") = v_code
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên %.', v_code USING ERRCODE = 'P0002';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương của ngày % đã khóa (LOCKED).', p_attendance_date USING ERRCODE = '55000';
    END IF;

    SELECT d.* INTO v_cur
    FROM hr."coreAttendanceReviewDecision" d
    WHERE d."employeeId" = v_eid
      AND d."attendanceDate" = p_attendance_date
      AND d."shiftCode" = v_shift
      AND d."validToDate" IS NULL
    FOR UPDATE;

    IF FOUND THEN
        IF v_cur."status" = 'APPROVED' THEN
            RAISE EXCEPTION 'Bản ghi đã được duyệt (APPROVED). Vui lòng Thu hồi (Revoke) trước khi chỉnh sửa.' USING ERRCODE = '55000';
        END IF;
        IF p_expected_rev IS NOT NULL AND v_cur."revision" <> p_expected_rev THEN
            RAISE EXCEPTION 'Bản ghi đã bị người khác cập nhật (revision % ≠ %). Vui lòng tải lại.',
                v_cur."revision", p_expected_rev USING ERRCODE = '40001';
        END IF;
        v_new_rev := v_cur."revision" + 1;
        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."decisionId" = v_cur."decisionId";
    END IF;

    INSERT INTO hr."coreAttendanceReviewDecision" AS ins (
        "employeeId", "attendanceDate", "shiftCode", "revision",
        "allowEarly", "allowLate", "extraShiftFlag", "note",
        "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
        "validFromDate"
    ) VALUES (
        v_eid, p_attendance_date, v_shift, v_new_rev,
        COALESCE(p_allow_early, FALSE), COALESCE(p_allow_late, FALSE), COALESCE(p_extra_shift, FALSE), v_note,
        'DRAFT', 'PORTAL', v_email, v_role, v_now,
        v_now
    ) RETURNING ins."decisionId" INTO v_new_id;

    RETURN QUERY SELECT
        v_new_id, v_code, p_attendance_date, v_shift, v_new_rev, 'DRAFT'::VARCHAR,
        COALESCE(p_allow_early, FALSE), COALESCE(p_allow_late, FALSE), COALESCE(p_extra_shift, FALSE), v_note;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnBulkApproveAttendanceDecisions"(
    p_decision_ids bigint[],
    p_actor_email character varying,
    p_actor_role character varying
)
RETURNS TABLE("approvedCount" integer, "skippedCount" integer)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_did       BIGINT;
    v_cur       RECORD;
    v_period_st VARCHAR(20);
    v_ok        INTEGER := 0;
    v_skip      INTEGER := 0;
    v_now       TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền duyệt hàng loạt.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người duyệt.' USING ERRCODE = '22023';
    END IF;

    FOREACH v_did IN ARRAY COALESCE(p_decision_ids, ARRAY[]::BIGINT[]) LOOP
        SELECT d.* INTO v_cur
        FROM hr."coreAttendanceReviewDecision" d
        WHERE d."decisionId" = v_did
          AND d."validToDate" IS NULL
          AND d."status" IN ('DRAFT', 'PENDING')
        FOR UPDATE;
        IF NOT FOUND THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        SELECT p."periodStatus" INTO v_period_st
        FROM hr."corePayrollPeriod" p
        WHERE p."periodMonth" = DATE_TRUNC('month', v_cur."attendanceDate")::DATE
        FOR SHARE;
        IF v_period_st = 'LOCKED' THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        IF v_cur."extraShiftFlag" AND v_role <> 'FOUNDER' AND LOWER(v_cur."reviewedBy") = LOWER(v_email) THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."decisionId" = v_cur."decisionId";

        INSERT INTO hr."coreAttendanceReviewDecision" (
            "employeeId", "attendanceDate", "shiftCode", "revision",
            "allowEarly", "allowLate", "extraShiftFlag", "extraStartLocal", "extraEndLocal", "note",
            "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
            "approvedBy", "approvedRole", "approvedDate", "validFromDate"
        ) VALUES (
            v_cur."employeeId", v_cur."attendanceDate", v_cur."shiftCode", v_cur."revision" + 1,
            v_cur."allowEarly", v_cur."allowLate", v_cur."extraShiftFlag", v_cur."extraStartLocal", v_cur."extraEndLocal", v_cur."note",
            'APPROVED', v_cur."sourceCode", v_cur."reviewedBy", v_cur."reviewedRole", v_cur."reviewedDate",
            v_email, v_role, v_now, v_now
        );
        v_ok := v_ok + 1;
    END LOOP;

    RETURN QUERY SELECT v_ok, v_skip;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnSetPortalUserPin"(
    p_employee_code character varying,
    p_pin_hash text,
    p_email character varying,
    p_role_code character varying,
    p_actor_email character varying,
    p_actor_role character varying
)
RETURNS TABLE("portalUserId" bigint, "employeeCode" character varying, email character varying, "roleCode" character varying)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_actor_role VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_code       VARCHAR(50) := UPPER(BTRIM(COALESCE(p_employee_code, '')));
    v_role       VARCHAR(30) := UPPER(BTRIM(COALESCE(NULLIF(p_role_code, ''), 'EMPLOYEE')));
    v_email      VARCHAR(200);
    v_emp_id     BIGINT;
    v_cur_role   VARCHAR(30);
    v_uid        BIGINT;
    v_now        TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_actor_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Chỉ Founder hoặc HR mới được cấp/đặt lại PIN nhân viên.' USING ERRCODE = '42501';
    END IF;
    IF v_role NOT IN ('EMPLOYEE', 'AUDITOR', 'HR', 'OPS_PAYROLL', 'FOUNDER') THEN
        RAISE EXCEPTION 'Vai trò không hợp lệ: %', v_role USING ERRCODE = '22023';
    END IF;
    IF v_actor_role <> 'FOUNDER' AND v_role <> 'EMPLOYEE' THEN
        RAISE EXCEPTION 'Chỉ Founder mới được gán vai trò đặc quyền (%).', v_role USING ERRCODE = '42501';
    END IF;
    IF v_code = '' THEN
        RAISE EXCEPTION 'Thiếu mã nhân viên.' USING ERRCODE = '22023';
    END IF;
    SELECT e."employeeId" INTO v_emp_id
    FROM hr."coreEmployee" e
    WHERE UPPER(BTRIM(e."employeeCode")) = v_code
      AND upper_inf(e."validPeriod")
    LIMIT 1;
    IF v_emp_id IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên: %', v_code USING ERRCODE = '22023';
    END IF;
    v_email := LOWER(BTRIM(COALESCE(NULLIF(p_email, ''), v_code || '@local.pmk')));

    SELECT u."roleCode" INTO v_cur_role
    FROM hr."corePortalUser" u
    WHERE u."email" = v_email
    FOR UPDATE;
    IF FOUND AND v_actor_role <> 'FOUNDER' AND UPPER(COALESCE(v_cur_role, '')) <> 'EMPLOYEE' THEN
        RAISE EXCEPTION 'Chỉ Founder mới được chỉnh sửa tài khoản đặc quyền (%).', v_cur_role USING ERRCODE = '42501';
    END IF;

    INSERT INTO hr."corePortalUser" ("email", "employeeId", "roleCode", "pinHash", "isActive", "createdDate", "updatedDate")
    VALUES (v_email, v_emp_id, v_role, NULLIF(p_pin_hash, ''), TRUE, v_now, v_now)
    ON CONFLICT ("email") DO UPDATE
    SET "employeeId" = EXCLUDED."employeeId",
        "roleCode" = EXCLUDED."roleCode",
        "pinHash" = COALESCE(EXCLUDED."pinHash", hr."corePortalUser"."pinHash"),
        "pinFailedCount" = 0,
        "pinLockedUntilDate" = NULL,
        "isActive" = TRUE,
        "updatedDate" = v_now
    RETURNING hr."corePortalUser"."portalUserId" INTO v_uid;

    RETURN QUERY SELECT v_uid, v_code, v_email, v_role;
END;
$function$;

CREATE OR REPLACE VIEW hr."vwPrelimReview" AS
 WITH punch_agg AS (
         SELECT p."employeeCode",
            p."attendanceDate",
            (array_agg(to_char(timezone('Asia/Ho_Chi_Minh'::text, p."effectivePunchDate"), 'HH24:MI'::text) ORDER BY p."effectivePunchDate"))[1] AS punch1,
            (array_agg(to_char(timezone('Asia/Ho_Chi_Minh'::text, p."effectivePunchDate"), 'HH24:MI'::text) ORDER BY p."effectivePunchDate"))[2] AS punch2,
            (array_agg(to_char(timezone('Asia/Ho_Chi_Minh'::text, p."effectivePunchDate"), 'HH24:MI'::text) ORDER BY p."effectivePunchDate"))[3] AS punch3,
            (array_agg(to_char(timezone('Asia/Ho_Chi_Minh'::text, p."effectivePunchDate"), 'HH24:MI'::text) ORDER BY p."effectivePunchDate"))[4] AS punch4,
            min(p."effectivePunchDate") AS "firstPunchDate",
            max(p."effectivePunchDate") AS "lastPunchDate",
            count(*)::integer AS "punchCount",
            CASE
                WHEN count(*) = 4 THEN GREATEST(0, floor(
                    EXTRACT(epoch FROM (
                        ((array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[2]
                       - (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[1])
                      + ((array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[4]
                       - (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[3])
                    )) / 60.0
                ))::integer
                WHEN count(*) >= 2 THEN GREATEST(0, floor(
                    EXTRACT(epoch FROM (max(p."effectivePunchDate") - min(p."effectivePunchDate"))) / 60.0
                ))::integer
                ELSE 0
            END AS "computedWorkMin",
            CASE
                WHEN count(*) = 4 THEN (
                    hr."fnNightOverlapMin"(
                        (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[1],
                        (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[2]
                    )
                  + hr."fnNightOverlapMin"(
                        (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[3],
                        (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[4]
                    )
                )
                WHEN count(*) >= 2 THEN hr."fnNightOverlapMin"(min(p."effectivePunchDate"), max(p."effectivePunchDate"))
                ELSE 0
            END AS "computedNightMin"
           FROM hr."vwEffectivePunch" p
          WHERE NOT COALESCE(p."isSuppressed", false)
          GROUP BY p."employeeCode", p."attendanceDate"
        ), payroll_base AS (
         SELECT pf."payrollFinalId",
            pf."employeeId",
            e."employeeCode",
            e."displayName",
            hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
            COALESCE(b."branchCode", '—'::character varying)::character varying(20) AS "branchCode",
            pf."attendanceDate",
            pf."shiftCode",
            t."startLocal",
                CASE
                    WHEN t."templateId" IS NOT NULL THEN t."startLocal" + make_interval(mins => t."durationMin")
                    ELSE NULL::time without time zone
                END AS "endLocal",
            pa.punch1,
            pa.punch2,
            pa.punch3,
            pa.punch4,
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
            COALESCE(d.revision, 0) AS revision,
            COALESCE(d.status, 'UNREVIEWED'::character varying)::character varying(20) AS "decisionStatus",
            COALESCE(d."allowEarly", pf."allowEarly") AS "allowEarly",
            COALESCE(d."allowLate", pf."allowLate") AS "allowLate",
            COALESCE(d."extraShiftFlag", pf."extraShiftFlag") AS "extraShiftFlag",
            d.note,
            d."reviewedBy",
            d."approvedBy",
            COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AND ((COALESCE(pf."punchStatusFlag", 'OK'::character varying)::text <> ALL (ARRAY['OK'::character varying, 'Valid'::character varying, 'Normal'::character varying, 'Paired Punches'::character varying, '4 Punches'::character varying, ''::character varying]::text[])) OR COALESCE(pf."extraShiftFlag", false) OR COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'PENDING'::text) AS "needsAttention",
            COALESCE(bs."scheduleGroup",
                CASE
                    WHEN hr."fnShiftKey"(pf."shiftCode"::text) ~ '_(XLDH|TN)_'::text THEN 'BAN_HANG'::text
                    ELSE 'KHO_HANG'::text
                END::character varying)::character varying(20) AS "scheduleGroup",
            COALESCE(bs."deptName"::text, e."deptName") AS "deptName",
            COALESCE(wb."branchCode", b."branchCode") AS "workBranchCode",
                CASE
                    WHEN COALESCE(wb."branchCode", b."branchCode")::text <> b."branchCode"::text THEN 'Khác CN'::text
                    ELSE NULL::text
                END::character varying(30) AS "branchWarning",
            bs."positionCode",
                CASE
                    WHEN t."templateId" IS NOT NULL AND pa."firstPunchDate" IS NOT NULL THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM pa."firstPunchDate" - ((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text)) / 60.0))::integer
                    ELSE NULL::integer
                END AS "lateInMin",
                CASE
                    WHEN t."templateId" IS NOT NULL AND pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM ((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin") - pa."lastPunchDate") / 60.0))::integer
                    ELSE NULL::integer
                END AS "earlyOutMin",
                CASE
                    WHEN t."templateId" IS NOT NULL AND pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM pa."lastPunchDate" - (((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin"))) / 60.0))::integer
                    ELSE NULL::integer
                END AS "lateOutMin",
            e."deviceEmployeeCode",
            bs."shiftLabel"::character varying(60) AS "shiftLabel",
                CASE EXTRACT(isodow FROM pf."attendanceDate")::integer
                    WHEN 1 THEN 'T2'::text
                    WHEN 2 THEN 'T3'::text
                    WHEN 3 THEN 'T4'::text
                    WHEN 4 THEN 'T5'::text
                    WHEN 5 THEN 'T6'::text
                    WHEN 6 THEN 'T7'::text
                    ELSE 'CN'::text
                END::character varying(10) AS "weekDayLabel",
            count(*) OVER (PARTITION BY pf."employeeId", pf."attendanceDate")::integer AS "shiftCountDay",
                CASE
                    WHEN COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AND ((COALESCE(pf."punchStatusFlag", 'OK'::character varying)::text <> ALL (ARRAY['OK'::character varying, 'Valid'::character varying, 'Normal'::character varying, 'Paired Punches'::character varying, '4 Punches'::character varying, ''::character varying]::text[])) OR COALESCE(pf."extraShiftFlag", false) OR COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'PENDING'::text) THEN 1
                    ELSE 0
                END AS "exceptionReview",
                CASE
                    WHEN COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'APPROVED'::text THEN 'Approved'::text
                    WHEN wb."schedStatus"::text = 'PUBLISHED'::text THEN 'Approved'::text
                    ELSE 'Scheduled'::text
                END::character varying(30) AS "scheduleStatus"
           FROM hr."corePayrollFinal" pf
             JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = pf."employeeId"
             JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
             LEFT JOIN LATERAL ( SELECT bs0."scheduleGroup",
                    bs0."deptName",
                    bs0."positionCode",
                    bs0."shiftLabel"
                   FROM hr."coreBranchShift" bs0
                  WHERE bs0."branchId" = e."branchId" AND bs0."shiftKey" = hr."fnShiftKey"(pf."shiftCode"::text) AND upper_inf(bs0."validPeriod")
                  ORDER BY bs0."branchShiftId" DESC
                 LIMIT 1) bs ON true
             LEFT JOIN LATERAL ( SELECT b2."branchCode",
                    sv.status AS "schedStatus"
                   FROM hr."coreShiftAssignment" sa
                     JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
                     JOIN hr."coreShiftTemplate" st2 ON st2."templateId" = sa."templateId"
                     JOIN hr."coreBranch" b2 ON b2."branchId" = COALESCE(sa."workBranchId", sv."branchId")
                  WHERE sa."employeeId" = pf."employeeId" AND sa."attendanceDate" = pf."attendanceDate" AND (sv.status::text = ANY (ARRAY['DRAFT'::character varying, 'PUBLISHED'::character varying]::text[]))
                  ORDER BY (
                        CASE
                            WHEN hr."fnShiftKey"(st2."shiftCode"::text) = hr."fnShiftKey"(pf."shiftCode"::text) THEN 0
                            ELSE 1
                        END), (
                        CASE
                            WHEN sv.status::text = 'PUBLISHED'::text THEN 0
                            ELSE 1
                        END), sa."assignmentId" DESC
                 LIMIT 1) wb ON true
             LEFT JOIN LATERAL ( SELECT st."templateId",
                    st."startLocal",
                    st."durationMin"
                   FROM hr."coreShiftTemplate" st
                  WHERE hr."fnShiftKey"(st."shiftCode"::text) = hr."fnShiftKey"(pf."shiftCode"::text) AND st."effectiveStatus"::text = 'ACTIVE'::text AND upper_inf(st."validPeriod")
                  ORDER BY st."versionNo" DESC
                 LIMIT 1) t ON true
             LEFT JOIN LATERAL ( SELECT al."aliasRaw"
                   FROM hr."coreEmployeeAlias" al
                  WHERE al."employeeId" = pf."employeeId" AND al."branchId" IS NULL AND al."isPreferredDisplay" = true AND al."effectivePeriod" @> pf."attendanceDate"
                  ORDER BY al."aliasId" DESC
                 LIMIT 1) pn ON true
             LEFT JOIN punch_agg pa ON pa."employeeCode"::text = e."employeeCode"::text AND pa."attendanceDate" = pf."attendanceDate"
             LEFT JOIN hr."coreAttendanceReviewDecision" d ON d."employeeId" = pf."employeeId" AND d."attendanceDate" = pf."attendanceDate" AND d."shiftCode"::text = pf."shiftCode"::text AND d."validToDate" IS NULL
          WHERE pf."isCurrent" = true
        ), approved_schedule_base AS (
         SELECT NULL::bigint AS "payrollFinalId",
            sa."employeeId",
            e."employeeCode",
            e."displayName",
            hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
            COALESCE(b."branchCode", '—'::character varying)::character varying(20) AS "branchCode",
            sa."attendanceDate",
            t."shiftCode",
            t."startLocal",
            t."startLocal" + make_interval(mins => t."durationMin") AS "endLocal",
            pa.punch1,
            pa.punch2,
            pa.punch3,
            pa.punch4,
            COALESCE(pa."punchCount", 0) AS "punchCount",
            CASE WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal" ASC NULLS LAST, sa."assignmentId" ASC) = 1
                 THEN COALESCE(pa."computedWorkMin", 0)::integer
                 ELSE 0 END AS "totalWorkingMin",
            CASE WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal" ASC NULLS LAST, sa."assignmentId" ASC) = 1
                 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, COALESCE(t."durationMin", 480))))::integer
                 ELSE 0 END AS "dayMin",
            CASE WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal" ASC NULLS LAST, sa."assignmentId" ASC) = 1
                 THEN COALESCE(pa."computedNightMin", 0)::integer
                 ELSE 0 END AS "nightMin",
            CASE WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal" ASC NULLS LAST, sa."assignmentId" ASC) = 1
                 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, COALESCE(t."durationMin", 480)))::integer
                 ELSE 0 END AS "otMin",
            CASE WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal" ASC NULLS LAST, sa."assignmentId" ASC) = 1
                 THEN LEAST(1.00, round(COALESCE(pa."computedWorkMin", 0)::numeric / 480.0, 2))::numeric(10,2)
                 ELSE 0.00::numeric(10,2) END AS "totalManDay",
                CASE
                    WHEN COALESCE(pa."punchCount", 0) = 0 THEN 'Missing All Punches'::text
                    WHEN pa."punchCount" = 1 THEN 'Missing Punch'::text
                    WHEN pa."punchCount" = 2 THEN 'Paired Punches'::text
                    WHEN pa."punchCount" = 4 THEN '4 Punches'::text
                    ELSE 'Excess Punches'::text
                END::character varying(50) AS "punchStatusFlag",
            COALESCE(sa."allowEarly", false) AS "srcAllowEarly",
            COALESCE(sa."allowLate", false) AS "srcAllowLate",
            COALESCE(sa."extraShiftFlag", false) AS "srcExtraShiftFlag",
            d."decisionId",
            COALESCE(d.revision, 0) AS revision,
            COALESCE(d.status, 'UNREVIEWED'::character varying)::character varying(20) AS "decisionStatus",
            COALESCE(d."allowEarly", sa."allowEarly", false) AS "allowEarly",
            COALESCE(d."allowLate", sa."allowLate", false) AS "allowLate",
            COALESCE(d."extraShiftFlag", sa."extraShiftFlag", false) AS "extraShiftFlag",
            COALESCE(d.note, sa.note) AS note,
            d."reviewedBy",
            d."approvedBy",
            COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AND ((COALESCE(pa."punchCount", 0) <> ALL (ARRAY[2, 4])) OR COALESCE(sa."extraShiftFlag", false) OR COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'PENDING'::text) AS "needsAttention",
            COALESCE(bs."scheduleGroup", 'KHO_HANG'::character varying)::character varying(20) AS "scheduleGroup",
            COALESCE(bs."deptName"::text, e."deptName") AS "deptName",
            COALESCE(wb."branchCode", b."branchCode") AS "workBranchCode",
                CASE
                    WHEN COALESCE(wb."branchCode", b."branchCode")::text <> b."branchCode"::text THEN 'Khác CN'::text
                    ELSE NULL::text
                END::character varying(30) AS "branchWarning",
            bs."positionCode",
                CASE
                    WHEN pa."firstPunchDate" IS NOT NULL THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM pa."firstPunchDate" - ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text)) / 60.0))::integer
                    ELSE NULL::integer
                END AS "lateInMin",
                CASE
                    WHEN pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin") - pa."lastPunchDate") / 60.0))::integer
                    ELSE NULL::integer
                END AS "earlyOutMin",
                CASE
                    WHEN pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM pa."lastPunchDate" - (((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin"))) / 60.0))::integer
                    ELSE NULL::integer
                END AS "lateOutMin",
            e."deviceEmployeeCode",
            bs."shiftLabel"::character varying(60) AS "shiftLabel",
                CASE EXTRACT(isodow FROM sa."attendanceDate")::integer
                    WHEN 1 THEN 'T2'::text
                    WHEN 2 THEN 'T3'::text
                    WHEN 3 THEN 'T4'::text
                    WHEN 4 THEN 'T5'::text
                    WHEN 5 THEN 'T6'::text
                    WHEN 6 THEN 'T7'::text
                    ELSE 'CN'::text
                END::character varying(10) AS "weekDayLabel",
            count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer AS "shiftCountDay",
                CASE
                    WHEN COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AND ((COALESCE(pa."punchCount", 0) <> ALL (ARRAY[2, 4])) OR COALESCE(sa."extraShiftFlag", false) OR COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'PENDING'::text) THEN 1
                    ELSE 0
                END AS "exceptionReview",
            'Approved'::character varying(30) AS "scheduleStatus"
           FROM hr."coreShiftAssignment" sa
             JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
             JOIN hr."coreShiftTemplate" t ON t."templateId" = sa."templateId"
             JOIN hr."coreBranchShift" bs ON bs."branchId" = sv."branchId" AND bs."shiftCode"::text = t."shiftCode"::text AND upper_inf(bs."validPeriod")
             JOIN hr."coreSchedGroupApproval" ga ON ga."versionId" = sv."versionId" AND ga."scheduleGroup"::text = bs."scheduleGroup"::text AND ga."approvalStatus"::text = 'APPROVED'::text
             JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = sa."employeeId"
             JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
             LEFT JOIN hr."coreBranch" wb ON wb."branchId" = COALESCE(sa."workBranchId", sv."branchId")
             LEFT JOIN LATERAL ( SELECT al."aliasRaw"
                   FROM hr."coreEmployeeAlias" al
                  WHERE al."employeeId" = sa."employeeId" AND al."branchId" IS NULL AND al."isPreferredDisplay" = true AND al."effectivePeriod" @> sa."attendanceDate"
                  ORDER BY al."aliasId" DESC
                 LIMIT 1) pn ON true
             LEFT JOIN punch_agg pa ON pa."employeeCode"::text = e."employeeCode"::text AND pa."attendanceDate" = sa."attendanceDate"
             LEFT JOIN hr."coreAttendanceReviewDecision" d ON d."employeeId" = sa."employeeId" AND d."attendanceDate" = sa."attendanceDate" AND d."shiftCode"::text = t."shiftCode"::text AND d."validToDate" IS NULL
          WHERE sa."attendanceDate" < timezone('Asia/Ho_Chi_Minh'::text, now())::date AND (EXISTS ( SELECT 1
                   FROM hr."coreScheduleDayLock" dl
                  WHERE dl."branchId" = sv."branchId" AND dl."attendanceDate" = sa."attendanceDate" AND dl."isLocked" = true)) AND NOT (EXISTS ( SELECT 1
                   FROM hr."corePayrollFinal" pf2
                  WHERE pf2."employeeId" = sa."employeeId" AND pf2."attendanceDate" = sa."attendanceDate" AND hr."fnShiftKey"(pf2."shiftCode"::text) = hr."fnShiftKey"(t."shiftCode"::text) AND pf2."isCurrent" = true))
        ), unscheduled_punches AS (
         SELECT NULL::bigint AS "payrollFinalId",
            e."employeeId",
            e."employeeCode",
            e."displayName",
            hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
            COALESCE(b."branchCode", '—'::character varying)::character varying(20) AS "branchCode",
            pa."attendanceDate",
            'UNSCHEDULED'::character varying(50) AS "shiftCode",
            NULL::time without time zone AS "startLocal",
            NULL::time without time zone AS "endLocal",
            pa.punch1,
            pa.punch2,
            pa.punch3,
            pa.punch4,
            pa."punchCount",
            COALESCE(pa."computedWorkMin", 0)::integer AS "totalWorkingMin",
            GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 480))::integer AS "dayMin",
            COALESCE(pa."computedNightMin", 0)::integer AS "nightMin",
            GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 480)::integer AS "otMin",
            LEAST(1.00, round(COALESCE(pa."computedWorkMin", 0)::numeric / 480.0, 2))::numeric(10,2) AS "totalManDay",
            'No Name on Calendar'::character varying(50) AS "punchStatusFlag",
            false AS "srcAllowEarly",
            false AS "srcAllowLate",
            true AS "srcExtraShiftFlag",
            d."decisionId",
            COALESCE(d.revision, 0) AS revision,
            COALESCE(d.status, 'UNREVIEWED'::character varying)::character varying(20) AS "decisionStatus",
            COALESCE(d."allowEarly", false) AS "allowEarly",
            COALESCE(d."allowLate", false) AS "allowLate",
            COALESCE(d."extraShiftFlag", true) AS "extraShiftFlag",
            d.note,
            d."reviewedBy",
            d."approvedBy",
            COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AS "needsAttention",
            COALESCE(emp_grp."scheduleGroup", 'KHO_HANG'::text)::character varying(20) AS "scheduleGroup",
            e."deptName",
            b."branchCode" AS "workBranchCode",
            NULL::character varying(30) AS "branchWarning",
            NULL::character varying(40) AS "positionCode",
            NULL::integer AS "lateInMin",
            NULL::integer AS "earlyOutMin",
            NULL::integer AS "lateOutMin",
            e."deviceEmployeeCode",
            'Không có lịch'::character varying(60) AS "shiftLabel",
                CASE EXTRACT(isodow FROM pa."attendanceDate")::integer
                    WHEN 1 THEN 'T2'::text
                    WHEN 2 THEN 'T3'::text
                    WHEN 3 THEN 'T4'::text
                    WHEN 4 THEN 'T5'::text
                    WHEN 5 THEN 'T6'::text
                    WHEN 6 THEN 'T7'::text
                    ELSE 'CN'::text
                END::character varying(10) AS "weekDayLabel",
            0 AS "shiftCountDay",
                CASE
                    WHEN COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text THEN 1
                    ELSE 0
                END AS "exceptionReview",
            'Unscheduled'::character varying(30) AS "scheduleStatus"
           FROM punch_agg pa
             JOIN hr."vwEmployeeCurrent" e ON e."employeeCode"::text = pa."employeeCode"::text
             JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
             LEFT JOIN LATERAL ( SELECT
                        CASE
                            WHEN hr."fnShiftKey"(pf_last."shiftCode"::text) ~ '_(XLDH|TN)_'::text THEN 'BAN_HANG'::text
                            ELSE 'KHO_HANG'::text
                        END AS "scheduleGroup"
                   FROM hr."corePayrollFinal" pf_last
                  WHERE pf_last."employeeId" = e."employeeId" AND pf_last."isCurrent" = true
                  ORDER BY pf_last."attendanceDate" DESC
                 LIMIT 1) emp_grp ON true
             LEFT JOIN LATERAL ( SELECT al."aliasRaw"
                   FROM hr."coreEmployeeAlias" al
                  WHERE al."employeeId" = e."employeeId" AND al."branchId" IS NULL AND al."isPreferredDisplay" = true AND al."effectivePeriod" @> pa."attendanceDate"
                  ORDER BY al."aliasId" DESC
                 LIMIT 1) pn ON true
             LEFT JOIN hr."coreAttendanceReviewDecision" d ON d."employeeId" = e."employeeId" AND d."attendanceDate" = pa."attendanceDate" AND d."shiftCode"::text = 'UNSCHEDULED'::text AND d."validToDate" IS NULL
          WHERE NOT (EXISTS ( SELECT 1
                   FROM hr."corePayrollFinal" pf2
                  WHERE pf2."employeeId" = e."employeeId" AND pf2."attendanceDate" = pa."attendanceDate" AND pf2."isCurrent" = true)) AND NOT (EXISTS ( SELECT 1
                   FROM hr."coreShiftAssignment" sa
                     JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
                  WHERE sa."employeeId" = e."employeeId" AND sa."attendanceDate" = pa."attendanceDate" AND (sv.status::text = ANY (ARRAY['DRAFT'::character varying, 'PUBLISHED'::character varying]::text[]))))
        )
 SELECT payroll_base."payrollFinalId",
    payroll_base."employeeId",
    payroll_base."employeeCode",
    payroll_base."displayName",
    payroll_base."employeeNickName",
    payroll_base."branchCode",
    payroll_base."attendanceDate",
    payroll_base."shiftCode",
    payroll_base."startLocal",
    payroll_base."endLocal",
    payroll_base.punch1,
    payroll_base.punch2,
    payroll_base.punch3,
    payroll_base.punch4,
    payroll_base."punchCount",
    payroll_base."totalWorkingMin",
    payroll_base."dayMin",
    payroll_base."nightMin",
    payroll_base."otMin",
    payroll_base."totalManDay",
    payroll_base."punchStatusFlag",
    payroll_base."srcAllowEarly",
    payroll_base."srcAllowLate",
    payroll_base."srcExtraShiftFlag",
    payroll_base."decisionId",
    payroll_base.revision,
    payroll_base."decisionStatus",
    payroll_base."allowEarly",
    payroll_base."allowLate",
    payroll_base."extraShiftFlag",
    payroll_base.note,
    payroll_base."reviewedBy",
    payroll_base."approvedBy",
    payroll_base."needsAttention",
    payroll_base."scheduleGroup",
    payroll_base."deptName",
    payroll_base."workBranchCode",
    payroll_base."branchWarning",
    payroll_base."positionCode",
    payroll_base."lateInMin",
    payroll_base."earlyOutMin",
    payroll_base."lateOutMin",
    payroll_base."deviceEmployeeCode",
    payroll_base."shiftLabel",
    payroll_base."weekDayLabel",
    payroll_base."shiftCountDay",
    payroll_base."exceptionReview",
    payroll_base."scheduleStatus"
   FROM payroll_base
UNION ALL
 SELECT approved_schedule_base."payrollFinalId",
    approved_schedule_base."employeeId",
    approved_schedule_base."employeeCode",
    approved_schedule_base."displayName",
    approved_schedule_base."employeeNickName",
    approved_schedule_base."branchCode",
    approved_schedule_base."attendanceDate",
    approved_schedule_base."shiftCode",
    approved_schedule_base."startLocal",
    approved_schedule_base."endLocal",
    approved_schedule_base.punch1,
    approved_schedule_base.punch2,
    approved_schedule_base.punch3,
    approved_schedule_base.punch4,
    approved_schedule_base."punchCount",
    approved_schedule_base."totalWorkingMin",
    approved_schedule_base."dayMin",
    approved_schedule_base."nightMin",
    approved_schedule_base."otMin",
    approved_schedule_base."totalManDay",
    approved_schedule_base."punchStatusFlag",
    approved_schedule_base."srcAllowEarly",
    approved_schedule_base."srcAllowLate",
    approved_schedule_base."srcExtraShiftFlag",
    approved_schedule_base."decisionId",
    approved_schedule_base.revision,
    approved_schedule_base."decisionStatus",
    approved_schedule_base."allowEarly",
    approved_schedule_base."allowLate",
    approved_schedule_base."extraShiftFlag",
    approved_schedule_base.note,
    approved_schedule_base."reviewedBy",
    approved_schedule_base."approvedBy",
    approved_schedule_base."needsAttention",
    approved_schedule_base."scheduleGroup",
    approved_schedule_base."deptName",
    approved_schedule_base."workBranchCode",
    approved_schedule_base."branchWarning",
    approved_schedule_base."positionCode",
    approved_schedule_base."lateInMin",
    approved_schedule_base."earlyOutMin",
    approved_schedule_base."lateOutMin",
    approved_schedule_base."deviceEmployeeCode",
    approved_schedule_base."shiftLabel",
    approved_schedule_base."weekDayLabel",
    approved_schedule_base."shiftCountDay",
    approved_schedule_base."exceptionReview",
    approved_schedule_base."scheduleStatus"
   FROM approved_schedule_base
UNION ALL
 SELECT unscheduled_punches."payrollFinalId",
    unscheduled_punches."employeeId",
    unscheduled_punches."employeeCode",
    unscheduled_punches."displayName",
    unscheduled_punches."employeeNickName",
    unscheduled_punches."branchCode",
    unscheduled_punches."attendanceDate",
    unscheduled_punches."shiftCode",
    unscheduled_punches."startLocal",
    unscheduled_punches."endLocal",
    unscheduled_punches.punch1,
    unscheduled_punches.punch2,
    unscheduled_punches.punch3,
    unscheduled_punches.punch4,
    unscheduled_punches."punchCount",
    unscheduled_punches."totalWorkingMin",
    unscheduled_punches."dayMin",
    unscheduled_punches."nightMin",
    unscheduled_punches."otMin",
    unscheduled_punches."totalManDay",
    unscheduled_punches."punchStatusFlag",
    unscheduled_punches."srcAllowEarly",
    unscheduled_punches."srcAllowLate",
    unscheduled_punches."srcExtraShiftFlag",
    unscheduled_punches."decisionId",
    unscheduled_punches.revision,
    unscheduled_punches."decisionStatus",
    unscheduled_punches."allowEarly",
    unscheduled_punches."allowLate",
    unscheduled_punches."extraShiftFlag",
    unscheduled_punches.note,
    unscheduled_punches."reviewedBy",
    unscheduled_punches."approvedBy",
    unscheduled_punches."needsAttention",
    unscheduled_punches."scheduleGroup",
    unscheduled_punches."deptName",
    unscheduled_punches."workBranchCode",
    unscheduled_punches."branchWarning",
    unscheduled_punches."positionCode",
    unscheduled_punches."lateInMin",
    unscheduled_punches."earlyOutMin",
    unscheduled_punches."lateOutMin",
    unscheduled_punches."deviceEmployeeCode",
    unscheduled_punches."shiftLabel",
    unscheduled_punches."weekDayLabel",
    unscheduled_punches."shiftCountDay",
    unscheduled_punches."exceptionReview",
    unscheduled_punches."scheduleStatus"
   FROM unscheduled_punches;

COMMIT;
