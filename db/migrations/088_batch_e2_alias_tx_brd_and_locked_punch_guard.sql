-- Migration 088: Batch E2 (M3-06, M3-08, M3-09, M3-10)
-- 1. M3-06: Fix hr."fnResolveUnresolvedScheduleEmployee" — omit generated column "aliasKey"
--    from INSERT (428C9), change 'HR_MAP' -> 'IMPORT_LEARNED' (014:32), qualify u."unresolvedId",
--    and catch unique/exclusion conflicts so resolving the schedule never rolls back on shared names.
-- 2. M3-10: Add AFTER INSERT trigger on hr."corePunch" (safe with ON CONFLICT DO NOTHING replays)
--    with LOCK TABLE hr."corePayrollPeriod" IN SHARE MODE, blocking new punches in LOCKED months (55000).
--    (UPDATE/DELETE are already blocked by trCorePunchImmutableRow.)
-- 3. M3-08 + M3-09: Update hr."vwPrelimReview":
--    - UNSCHEDULED default scheduleGroup 'KHO_HANG' -> 'UNSCHEDULED'.
--    - BR-00.1: flag needsAttention/exceptionReview when non-AUTO computedWorkMin > 960.
--    - BR-01.2: exempt days where ANY shift matches %TX% from 60-min hard contiguous break deduction.
--    - TX-10H: apply 600-min floor for single-shift %TX% days with >= 4 raw punches (excl. AUTO_10H).
-- Preserves SECURITY DEFINER, hr_adjust_owner, pinned search_path, and least-privilege GRANTs.

BEGIN;

SET LOCAL lock_timeout = '5s';

-- M3-06: Fix fnResolveUnresolvedScheduleEmployee
CREATE OR REPLACE FUNCTION hr."fnResolveUnresolvedScheduleEmployee"(
    p_unresolved_id bigint,
    p_employee_code character varying,
    p_save_alias    boolean,
    p_actor_email   character varying,
    p_actor_role    character varying
)
RETURNS TABLE(
    "unresolvedId" bigint,
    "assignmentId" bigint,
    "employeeCode" character varying,
    "aliasSaved"   boolean
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_role       VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email      VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_code       VARCHAR(50) := UPPER(TRIM(COALESCE(p_employee_code, '')));
    v_u          RECORD;
    v_emp        RECORD;
    v_vid        BIGINT;
    v_aid        BIGINT;
    v_alias_done BOOLEAN := FALSE;
    v_monday     DATE;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền gắn mã NV.', v_role USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_u
    FROM hr."coreSchedUnresolvedEmployee" u
    WHERE u."unresolvedId" = p_unresolved_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy bản ghi chưa gắn mã #%.', p_unresolved_id USING ERRCODE = 'P0002';
    END IF;
    IF v_u."status" <> 'PENDING' THEN
        RAISE EXCEPTION 'Bản ghi #% đã được xử lý (%).', p_unresolved_id, v_u."status" USING ERRCODE = '55000';
    END IF;

    SELECT e."employeeId", e."employeeCode", e."displayName" INTO v_emp
    FROM hr."coreEmployee" e
    WHERE e."isCurrent" = TRUE AND UPPER(e."employeeCode") = v_code
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên %.', v_code USING ERRCODE = 'P0002';
    END IF;

    v_vid := v_u."versionId";
    IF v_vid IS NULL THEN
        v_monday := date_trunc('week', v_u."attendanceDate")::DATE;
        SELECT v."versionId" INTO v_vid
        FROM hr."coreSchedVersion" v
        WHERE v."branchId" = v_u."branchId"
          AND v."periodStart" = v_monday
          AND v."status" IN ('DRAFT', 'PUBLISHED')
        ORDER BY v."versionId" DESC
        LIMIT 1;
    END IF;
    IF v_vid IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy bản lịch phù hợp cho ngày %.', to_char(v_u."attendanceDate", 'DD/MM/YYYY')
            USING ERRCODE = 'P0002';
    END IF;

    SELECT r."assignmentId" INTO v_aid
    FROM hr."fnAddScheduleCell"(
        v_vid,
        v_u."shiftCode",
        v_u."attendanceDate",
        v_emp."employeeCode",
        ''::VARCHAR,
        v_email,
        v_role
    ) r;

    IF COALESCE(p_save_alias, FALSE) THEN
        IF NOT EXISTS (
            SELECT 1 FROM hr."coreEmployeeAlias" al
            WHERE al."aliasKey" = hr."fnAliasKey"(v_u."rawName")
              AND al."branchId" IS NULL
              AND al."effectivePeriod" @> v_u."attendanceDate"
        ) THEN
            BEGIN
                INSERT INTO hr."coreEmployeeAlias" (
                    "employeeId", "branchId", "aliasRaw",
                    "effectivePeriod", "aliasSource", "confirmedBy", "confirmedDate",
                    "isPreferredDisplay", "fullNameVi"
                ) VALUES (
                    v_emp."employeeId", NULL, v_u."rawName",
                    daterange(v_u."attendanceDate", NULL, '[)'), 'IMPORT_LEARNED',
                    v_email, clock_timestamp(), FALSE, v_emp."displayName"
                );
                v_alias_done := TRUE;
            EXCEPTION WHEN unique_violation OR exclusion_violation OR string_data_right_truncation THEN
                v_alias_done := FALSE;
            END;
        END IF;
    END IF;

    UPDATE hr."coreSchedUnresolvedEmployee" AS u
    SET "status"             = 'RESOLVED',
        "resolvedEmployeeId" = v_emp."employeeId",
        "resolvedBy"         = v_email,
        "resolvedDate"       = clock_timestamp(),
        "saveAlias"          = v_alias_done
    WHERE u."unresolvedId" = p_unresolved_id;

    RETURN QUERY SELECT p_unresolved_id, v_aid, v_emp."employeeCode"::VARCHAR, v_alias_done;
END $function$;

GRANT SELECT, INSERT ON TABLE hr."coreEmployeeAlias" TO hr_adjust_owner;
ALTER FUNCTION hr."fnResolveUnresolvedScheduleEmployee"(bigint, character varying, boolean, character varying, character varying)
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnResolveUnresolvedScheduleEmployee"(bigint, character varying, boolean, character varying, character varying)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnResolveUnresolvedScheduleEmployee"(bigint, character varying, boolean, character varying, character varying)
    TO hr_portal_rw;

-- M3-10: AFTER INSERT trigger (safe with ON CONFLICT DO NOTHING duplicate punch replays)
CREATE OR REPLACE FUNCTION hr."fnGuardCorePunchLockedPeriod"()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_month  DATE;
    v_status VARCHAR(20);
BEGIN
    v_month := DATE_TRUNC('month', (NEW."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE)::DATE;
    LOCK TABLE hr."corePayrollPeriod" IN SHARE MODE;
    SELECT p."periodStatus" INTO v_status
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = v_month;
    IF v_status = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương tháng % đã khóa (LOCKED). Không thể chèn lượt chấm công mới.',
            TO_CHAR(v_month, 'MM/YYYY')
            USING ERRCODE = '55000';
    END IF;
    RETURN NEW;
END $function$;

ALTER FUNCTION hr."fnGuardCorePunchLockedPeriod"()
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnGuardCorePunchLockedPeriod"()
    FROM PUBLIC;

DROP TRIGGER IF EXISTS "trCorePunchBlockLockedPeriod" ON hr."corePunch";
CREATE TRIGGER "trCorePunchBlockLockedPeriod"
    AFTER INSERT ON hr."corePunch"
    FOR EACH ROW
    EXECUTE FUNCTION hr."fnGuardCorePunchLockedPeriod"();

-- M3-08 + M3-09: Update hr."vwPrelimReview"
-- Canonical view definition: hr."vwPrelimReview" (Single Source of Truth)
-- Legacy retired corePayrollFinal branch removed in Migration 072.
-- Uses CREATE OR REPLACE VIEW only (preserves all 7 dependent views and GRANTs).

CREATE OR REPLACE VIEW hr."vwPrelimReview" AS
 WITH punch_dedup AS (
         SELECT p."employeeCode",
            p."attendanceDate",
            p."effectivePunchDate",
            lag(p."effectivePunchDate") OVER (PARTITION BY p."employeeCode", p."attendanceDate" ORDER BY p."effectivePunchDate") AS "prevPunchDate"
           FROM hr."vwEffectivePunch" p
          WHERE NOT COALESCE(p."isSuppressed", false)
            AND (p."punchId" IS NOT NULL OR p."adjustmentStatus"::text = 'APPROVED'::text)
        ), punch_grouped AS (
         SELECT p."employeeCode",
            p."attendanceDate",
            array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate") AS "punchTsArr",
            array_agg(to_char(timezone('Asia/Ho_Chi_Minh'::text, p."effectivePunchDate"), 'HH24:MI'::text) ORDER BY p."effectivePunchDate") AS "punchTxtArr",
            count(*)::integer AS "punchCount"
           FROM punch_dedup p
          WHERE p."prevPunchDate" IS NULL OR EXTRACT(epoch FROM p."effectivePunchDate" - p."prevPunchDate") > 900::numeric
          GROUP BY p."employeeCode", p."attendanceDate"
        ), punch_agg AS (
         SELECT p."employeeCode",
            p."attendanceDate",
            p."punchTxtArr"[1] AS punch1,
            p."punchTxtArr"[2] AS punch2,
            p."punchTxtArr"[3] AS punch3,
            p."punchTxtArr"[4] AS punch4,
            p."punchTsArr"[1] AS "firstPunchDate",
            p."punchTsArr"[p."punchCount"] AS "lastPunchDate",
            p."punchCount",
                CASE
                    WHEN p."punchCount" = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM (p."punchTsArr"[2] - p."punchTsArr"[1]) + (p."punchTsArr"[4] - p."punchTsArr"[3])) / 60.0))::integer
                    WHEN p."punchCount" >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM p."punchTsArr"[p."punchCount"] - p."punchTsArr"[1]) / 60.0))::integer
                    ELSE 0
                END AS "computedWorkMin",
                CASE
                    WHEN p."punchCount" = 4 THEN hr."fnNightOverlapMin"(p."punchTsArr"[1], p."punchTsArr"[2]) + hr."fnNightOverlapMin"(p."punchTsArr"[3], p."punchTsArr"[4])
                    WHEN p."punchCount" >= 2 THEN hr."fnNightOverlapMin"(p."punchTsArr"[1], p."punchTsArr"[p."punchCount"])
                    ELSE 0
                END AS "computedNightMin",
            p."punchTsArr"
           FROM punch_grouped p
        ), pref_alias AS (
         SELECT al."employeeId",
            al."effectivePeriod",
            al."aliasRaw"
           FROM hr."coreEmployeeAlias" al
          WHERE al."branchId" IS NULL AND al."isPreferredDisplay" = true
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
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa.punch1
                        ELSE pa.punch3
                    END
                    ELSE pa.punch1
                END AS punch1,
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa.punch2
                        ELSE pa.punch4
                    END
                    ELSE pa.punch2
                END AS punch2,
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN NULL::text
                    ELSE pa.punch3
                END AS punch3,
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN NULL::text
                    ELSE pa.punch4
                END AS punch4,
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN 2
                    ELSE COALESCE(pa."punchCount", 0)
                END AS "punchCount",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN ov."overrideMinutes"
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND NOT bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60)
                    WHEN ov."overrideMinutes" IS NULL AND count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 1 AND t."shiftCode"::text ILIKE '%TX%' AND COALESCE(pa."punchCount", 0) >= 4 THEN GREATEST(600, COALESCE(pa."computedWorkMin", 0))
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN COALESCE(pa."computedWorkMin", 0)
                    ELSE 0
                END AS "totalWorkingMin",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(ov."overrideMinutes", 480)
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0, GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer -
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN hr."fnNightOverlapMin"(pa."punchTsArr"[1], pa."punchTsArr"[2])
                        ELSE hr."fnNightOverlapMin"(pa."punchTsArr"[3], pa."punchTsArr"[4])
                    END - GREATEST(0, GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer - GREATEST(480, COALESCE(t."durationMin", 480))))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND NOT bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer)))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer)))
                    WHEN ov."overrideMinutes" IS NULL AND count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 1 AND t."shiftCode"::text ILIKE '%TX%' AND COALESCE(pa."punchCount", 0) >= 4 THEN GREATEST(0, GREATEST(600, COALESCE(pa."computedWorkMin", 0)) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, GREATEST(600, COALESCE(pa."computedWorkMin", 0)) - 480))
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, COALESCE(t."durationMin", 480))))
                    ELSE 0
                END AS "dayMin",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN hr."fnNightOverlapMin"(pa."punchTsArr"[1], pa."punchTsArr"[2])
                        ELSE hr."fnNightOverlapMin"(pa."punchTsArr"[3], pa."punchTsArr"[4])
                    END
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN COALESCE(pa."computedNightMin", 0)
                    ELSE 0
                END AS "nightMin",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, ov."overrideMinutes" - 480)
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0, GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer - GREATEST(480, COALESCE(t."durationMin", 480)))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND NOT bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer))
                    WHEN ov."overrideMinutes" IS NULL AND count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 1 AND t."shiftCode"::text ILIKE '%TX%' AND COALESCE(pa."punchCount", 0) >= 4 THEN GREATEST(0, GREATEST(600, COALESCE(pa."computedWorkMin", 0)) - 480)
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, COALESCE(t."durationMin", 480)))
                    ELSE 0
                END AS "otMin",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(1.00, round(ov."overrideMinutes"::numeric / 480.0, 2))::numeric(10,2)
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0.00::numeric(10,2)
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN LEAST(1.00, round(GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0)) / 480.0, 2))::numeric(10,2)
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND NOT bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(1.00, round(GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60)::numeric / 480.0, 2))::numeric(10,2)
                    WHEN ov."overrideMinutes" IS NULL AND count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 1 AND t."shiftCode"::text ILIKE '%TX%' AND COALESCE(pa."punchCount", 0) >= 4 THEN LEAST(1.00, round(GREATEST(600, COALESCE(pa."computedWorkMin", 0))::numeric / 480.0, 2))::numeric(10,2)
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(1.00, round(COALESCE(pa."computedWorkMin", 0)::numeric / 480.0, 2))::numeric(10,2)
                    ELSE 0.00::numeric(10,2)
                END AS "totalManDay",
                CASE
                    WHEN COALESCE(pa."punchCount", 0) = 0 THEN 'Missing All Punches'::text
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN 'Paired Punches'::text
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 THEN 'Paired Punches'::text
                    WHEN COALESCE(pa."punchCount", 0) < GREATEST(2::bigint, sum(COALESCE(t."expectedPunches", 2)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate"))::integer THEN 'Missing Punch'::text
                    WHEN COALESCE(pa."punchCount", 0) = GREATEST(2::bigint, sum(COALESCE(t."expectedPunches", 2)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate"))::integer AND COALESCE(pa."punchCount", 0) = 4 THEN '4 Punches'::text
                    WHEN COALESCE(pa."punchCount", 0) = GREATEST(2::bigint, sum(COALESCE(t."expectedPunches", 2)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate"))::integer THEN 'Paired Punches'::text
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
            COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AND ((COALESCE(pa."punchCount", 0) <> ALL (ARRAY[2, 4])) OR COALESCE(d."extraShiftFlag", sa."extraShiftFlag", false) OR COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'PENDING'::text OR (ov."overrideMinutes" IS NULL AND COALESCE(pa."computedWorkMin", 0) > 960)) AS "needsAttention",
            COALESCE(bs."scheduleGroup", 'KHO_HANG'::character varying)::character varying(20) AS "scheduleGroup",
            COALESCE(bs."deptName"::text, e."deptName") AS "deptName",
            COALESCE(wb."branchCode", b."branchCode") AS "workBranchCode",
                CASE
                    WHEN COALESCE(wb."branchCode", b."branchCode")::text <> b."branchCode"::text THEN 'Khác CN'::text
                    ELSE NULL::text
                END::character varying(30) AS "branchWarning",
            bs."positionCode",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[3]
                    END - ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text)) / 60.0))::integer
                    WHEN pa."firstPunchDate" IS NOT NULL THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM pa."firstPunchDate" - ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text)) / 60.0))::integer
                    ELSE NULL::integer
                END AS "lateInMin",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin") -
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2]
                        ELSE pa."punchTsArr"[4]
                    END) / 60.0))::integer
                    WHEN pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin") - pa."lastPunchDate") / 60.0))::integer
                    ELSE NULL::integer
                END AS "earlyOutMin",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2]
                        ELSE pa."punchTsArr"[4]
                    END - (((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin"))) / 60.0))::integer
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
                    WHEN COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AND ((COALESCE(pa."punchCount", 0) <> ALL (ARRAY[2, 4])) OR COALESCE(d."extraShiftFlag", sa."extraShiftFlag", false) OR COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'PENDING'::text OR (ov."overrideMinutes" IS NULL AND COALESCE(pa."computedWorkMin", 0) > 960)) THEN 1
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
             LEFT JOIN pref_alias pn ON pn."employeeId" = sa."employeeId" AND pn."effectivePeriod" @> sa."attendanceDate"
             LEFT JOIN punch_agg pa ON pa."employeeCode"::text = e."employeeCode"::text AND pa."attendanceDate" = sa."attendanceDate"
             LEFT JOIN hr."coreAttendanceReviewDecision" d ON d."employeeId" = sa."employeeId" AND d."attendanceDate" = sa."attendanceDate" AND d."shiftCode"::text = t."shiftCode"::text AND d."validToDate" IS NULL
             LEFT JOIN LATERAL ( SELECT o."overrideMinutes"
                   FROM hr."coreBrdEmployeeOverride" o
                  WHERE o."employeeCode"::text = e."employeeCode"::text AND o."ruleCode"::text = 'AUTO_10H'::text AND o."effectiveFrom" <= sa."attendanceDate" AND (o."effectiveTo" IS NULL OR o."effectiveTo" >= sa."attendanceDate")
                  ORDER BY o."effectiveFrom" DESC, o."overrideId" DESC
                 LIMIT 1) ov ON true
          WHERE sa."attendanceDate" < timezone('Asia/Ho_Chi_Minh'::text, now())::date AND (EXISTS ( SELECT 1
                   FROM hr."coreScheduleDayLock" dl
                  WHERE dl."branchId" = sv."branchId" AND dl."attendanceDate" = sa."attendanceDate" AND dl."isLocked" = true))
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
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN ov."overrideMinutes"
                ELSE COALESCE(pa."computedWorkMin", 0)
            END AS "totalWorkingMin",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN LEAST(ov."overrideMinutes", 480)
                ELSE GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 480))
            END AS "dayMin",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                ELSE COALESCE(pa."computedNightMin", 0)
            END AS "nightMin",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN GREATEST(0, ov."overrideMinutes" - 480)
                ELSE GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 480)
            END AS "otMin",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN LEAST(1.00, round(ov."overrideMinutes"::numeric / 480.0, 2))::numeric(10,2)
                ELSE LEAST(1.00, round(COALESCE(pa."computedWorkMin", 0)::numeric / 480.0, 2))::numeric(10,2)
            END AS "totalManDay",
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
            COALESCE(emp_grp."scheduleGroup", 'UNSCHEDULED'::text)::character varying(20) AS "scheduleGroup",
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
             LEFT JOIN LATERAL ( SELECT NULL::text AS "scheduleGroup" ) emp_grp ON true
             LEFT JOIN pref_alias pn ON pn."employeeId" = e."employeeId" AND pn."effectivePeriod" @> pa."attendanceDate"
             LEFT JOIN hr."coreAttendanceReviewDecision" d ON d."employeeId" = e."employeeId" AND d."attendanceDate" = pa."attendanceDate" AND d."shiftCode"::text = 'UNSCHEDULED'::text AND d."validToDate" IS NULL
             LEFT JOIN LATERAL ( SELECT o."overrideMinutes"
                   FROM hr."coreBrdEmployeeOverride" o
                  WHERE o."employeeCode"::text = e."employeeCode"::text AND o."ruleCode"::text = 'AUTO_10H'::text AND o."effectiveFrom" <= pa."attendanceDate" AND (o."effectiveTo" IS NULL OR o."effectiveTo" >= pa."attendanceDate")
                  ORDER BY o."effectiveFrom" DESC, o."overrideId" DESC
                 LIMIT 1) ov ON true
          WHERE NOT (EXISTS ( SELECT 1
                   FROM hr."coreShiftAssignment" sa
                     JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
                  WHERE sa."employeeId" = e."employeeId" AND sa."attendanceDate" = pa."attendanceDate" AND (sv.status::text = ANY (ARRAY['DRAFT'::character varying::text, 'PUBLISHED'::character varying::text]))))
        )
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
   FROM unscheduled_punches
;

GRANT SELECT ON hr."vwPrelimReview" TO hr_app, hr_portal_ro, hr_portal_rw;

COMMIT;
