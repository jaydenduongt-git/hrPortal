-- 074_fix_codex_p0_p1_security.sql
-- Fixes Codex Tier 3 review findings:
--   1. P0 4-eyes bypass: vwPrelimReview punch_dedup now ignores PROPOSED ADD virtual punches
--      (counts only real MITA punches or APPROVED ADD adjustments). Edit Popup still shows
--      PROPOSED ADD punches via vwEffectivePunch so HR can see/undo them.
--   2. P0 team isolation: fnDecidePunchAdjustment requires exact unambiguous single-team
--      (COUNT(DISTINCT scheduleGroup) = 1 AND shiftCode <> 'UNSCHEDULED') for APPROVER_*
--      roles; mixed-team and UNSCHEDULED rows require OPS_PAYROLL or FOUNDER.
--   3. P1 least-privilege: revoke write privileges on RBAC/BRD config tables from hr_adjust_owner.

BEGIN;

-- 1. Revoke unnecessary write privileges on governance/config tables from hr_adjust_owner
REVOKE INSERT, UPDATE, DELETE, TRUNCATE, TRIGGER, REFERENCES ON
    hr."coreRolePermission",
    hr."coreBrdRuleConfig",
    hr."coreBrdEmployeeOverride"
FROM hr_adjust_owner;
GRANT SELECT ON
    hr."coreRolePermission",
    hr."coreBrdRuleConfig",
    hr."coreBrdEmployeeOverride"
TO hr_adjust_owner;

-- 2. Tighten team isolation in fnDecidePunchAdjustment
CREATE OR REPLACE FUNCTION hr."fnDecidePunchAdjustment"(
    p_adjustment_key    UUID,
    p_expected_revision INTEGER,
    p_decision          VARCHAR(20),
    p_decision_note     TEXT,
    p_actor_email       VARCHAR(200),
    p_actor_role        VARCHAR(30)
)
RETURNS TABLE (
    "adjustmentId"  BIGINT,
    "adjustmentKey" UUID,
    "revision"      INTEGER,
    "statusCode"    VARCHAR(20)
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_cur            hr."corePunchAdjustment"%ROWTYPE;
    v_period_status  VARCHAR(20);
    v_now            TIMESTAMPTZ := clock_timestamp();
    v_new_id         BIGINT;
    v_new_rev        INTEGER;
    v_note           TEXT;
    v_scope          VARCHAR(20);
    v_group_cnt      INTEGER;
    v_target_group   VARCHAR(20);
    v_has_unsched    BOOLEAN;
BEGIN
    IF p_decision NOT IN ('APPROVED', 'REJECTED') THEN
        RAISE EXCEPTION 'Invalid decision: % (must be APPROVED or REJECTED).', p_decision USING ERRCODE = '22023';
    END IF;

    SELECT rp."scopeCode" INTO v_scope
    FROM hr."coreRolePermission" rp
    WHERE rp."roleCode" = UPPER(BTRIM(COALESCE(p_actor_role, '')))
      AND rp."permissionCode" = 'punch:adjust:approve';

    IF v_scope IS NULL THEN
        RAISE EXCEPTION 'Role % lacks permission punch:adjust:approve.', p_actor_role USING ERRCODE = '42501';
    END IF;

    SELECT a.* INTO v_cur
    FROM hr."corePunchAdjustment" a
    WHERE a."adjustmentKey" = p_adjustment_key
      AND a."validToDate" IS NULL
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Adjustment not found: %', p_adjustment_key USING ERRCODE = '22023';
    END IF;

    IF v_cur."revision" <> p_expected_revision THEN
        RAISE EXCEPTION 'Stale revision for %: expected %, actual %.', p_adjustment_key, p_expected_revision, v_cur."revision"
            USING ERRCODE = '40001';
    END IF;

    IF v_cur."statusCode" <> 'PROPOSED' THEN
        RAISE EXCEPTION 'Adjustment % is already %.', p_adjustment_key, v_cur."statusCode"
            USING ERRCODE = '55000';
    END IF;

    -- Strict 4-eyes: NO self-approval (ADD, SUPPRESS, RETIME), including FOUNDER.
    IF LOWER(BTRIM(p_actor_email)) = LOWER(BTRIM(v_cur."proposedBy")) THEN
        RAISE EXCEPTION 'Self-approval is strictly forbidden (%).', p_actor_email
            USING ERRCODE = '42501';
    END IF;

    -- Strict unambiguous team-scoped approver check (BAN_HANG / KHO_HANG)
    IF v_scope IN ('BAN_HANG', 'KHO_HANG') THEN
        SELECT
            COUNT(DISTINCT v."scheduleGroup")::INTEGER,
            MIN(v."scheduleGroup"),
            BOOL_OR(v."shiftCode"::text = 'UNSCHEDULED')
        INTO v_group_cnt, v_target_group, v_has_unsched
        FROM hr."vwPrelimReview" v
        WHERE v."employeeId" = v_cur."employeeId"
          AND v."attendanceDate" = v_cur."attendanceDate";

        IF COALESCE(v_group_cnt, 0) <> 1 OR COALESCE(v_has_unsched, FALSE) OR v_target_group IS DISTINCT FROM v_scope THEN
            RAISE EXCEPTION 'Role % can only approve unambiguous % shifts (cnt=%, group=%, unsched=%).',
                p_actor_role, v_scope, COALESCE(v_group_cnt, 0), COALESCE(v_target_group, 'UNKNOWN'), COALESCE(v_has_unsched, FALSE)
                USING ERRCODE = '42501';
        END IF;
    END IF;

    -- BRD escalation rule: violations require FOUNDER approval
    IF p_decision = 'APPROVED' AND v_cur."requiresFounderApproval" THEN
        IF NOT EXISTS (
            SELECT 1 FROM hr."coreRolePermission"
            WHERE "roleCode" = UPPER(BTRIM(COALESCE(p_actor_role, '')))
              AND "permissionCode" = 'punch:adjust:founderApprove'
        ) THEN
            RAISE EXCEPTION 'Adjustment % fails BRD (%) and requires FOUNDER approval.',
                p_adjustment_key, COALESCE(v_cur."brdViolationCodes", 'UNKNOWN')
                USING ERRCODE = '42501';
        END IF;
    END IF;

    SELECT p."periodStatus" INTO v_period_status
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = v_cur."periodMonth"
    FOR SHARE;
    IF v_period_status NOT IN ('OPEN', 'REOPENED') THEN
        RAISE EXCEPTION 'Payroll period % is %; cannot decide adjustment.', v_cur."periodMonth", v_period_status
            USING ERRCODE = '55000';
    END IF;

    v_note := NULLIF(BTRIM(COALESCE(p_decision_note, '')), '');
    v_now := GREATEST(clock_timestamp(), v_cur."validFromDate" + INTERVAL '1 microsecond');
    UPDATE hr."corePunchAdjustment" a
    SET "validToDate" = v_now
    WHERE a."adjustmentId" = v_cur."adjustmentId";

    v_new_rev := v_cur."revision" + 1;
    INSERT INTO hr."corePunchAdjustment" (
        "adjustmentKey", "batchId", "revision", "idempotencyKey",
        "employeeId", "attendanceDate", "periodMonth",
        "actionCode", "targetPunchId", "rawPunchHashSnapshot", "newPunchDate",
        "reasonCode", "evidenceRef", "note",
        "statusCode", "brdPass", "brdViolationCodes", "requiresFounderApproval",
        "proposedBy", "proposedRole", "proposedDate",
        "decidedBy", "decidedRole", "decidedDate", "decisionNote",
        "validFromDate", "validToDate"
    ) VALUES (
        v_cur."adjustmentKey", v_cur."batchId", v_new_rev, NULL,
        v_cur."employeeId", v_cur."attendanceDate", v_cur."periodMonth",
        v_cur."actionCode", v_cur."targetPunchId", v_cur."rawPunchHashSnapshot", v_cur."newPunchDate",
        v_cur."reasonCode", v_cur."evidenceRef", v_cur."note",
        p_decision, v_cur."brdPass", v_cur."brdViolationCodes", v_cur."requiresFounderApproval",
        v_cur."proposedBy", v_cur."proposedRole", v_cur."proposedDate",
        BTRIM(p_actor_email), UPPER(BTRIM(p_actor_role)), v_now, v_note,
        v_now, NULL
    )
    RETURNING hr."corePunchAdjustment"."adjustmentId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_cur."adjustmentKey", v_new_rev, p_decision;
END $$;

ALTER FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;

-- 3. Apply canonical vwPrelimReview (ignores PROPOSED ADD virtual punches)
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
        ), punch_agg AS (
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
                    WHEN count(*) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[2] - (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[1] + ((array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[4] - (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[3])) / 60.0))::integer
                    WHEN count(*) >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM max(p."effectivePunchDate") - min(p."effectivePunchDate")) / 60.0))::integer
                    ELSE 0
                END AS "computedWorkMin",
                CASE
                    WHEN count(*) = 4 THEN hr."fnNightOverlapMin"((array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[1], (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[2]) + hr."fnNightOverlapMin"((array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[3], (array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate"))[4])
                    WHEN count(*) >= 2 THEN hr."fnNightOverlapMin"(min(p."effectivePunchDate"), max(p."effectivePunchDate"))
                    ELSE 0
                END AS "computedNightMin",
            array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate") AS "punchTsArr"
           FROM punch_dedup p
          WHERE p."prevPunchDate" IS NULL OR EXTRACT(epoch FROM p."effectivePunchDate" - p."prevPunchDate") > 900::numeric
          GROUP BY p."employeeCode", p."attendanceDate"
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
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60)
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN COALESCE(pa."computedWorkMin", 0)
                    ELSE 0
                END AS "totalWorkingMin",
                CASE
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
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer)))
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, COALESCE(t."durationMin", 480))))
                    ELSE 0
                END AS "dayMin",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN hr."fnNightOverlapMin"(pa."punchTsArr"[1], pa."punchTsArr"[2])
                        ELSE hr."fnNightOverlapMin"(pa."punchTsArr"[3], pa."punchTsArr"[4])
                    END
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN COALESCE(pa."computedNightMin", 0)
                    ELSE 0
                END AS "nightMin",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0, GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer - GREATEST(480, COALESCE(t."durationMin", 480)))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer))
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, COALESCE(t."durationMin", 480)))
                    ELSE 0
                END AS "otMin",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN LEAST(1.00, round(GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0)) / 480.0, 2))::numeric(10,2)
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(1.00, round(GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60)::numeric / 480.0, 2))::numeric(10,2)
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
            COALESCE(pa."computedWorkMin", 0) AS "totalWorkingMin",
            GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 480)) AS "dayMin",
            COALESCE(pa."computedNightMin", 0) AS "nightMin",
            GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 480) AS "otMin",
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
             LEFT JOIN LATERAL ( SELECT NULL::text AS "scheduleGroup" ) emp_grp ON true
             LEFT JOIN LATERAL ( SELECT al."aliasRaw"
                   FROM hr."coreEmployeeAlias" al
                  WHERE al."employeeId" = e."employeeId" AND al."branchId" IS NULL AND al."isPreferredDisplay" = true AND al."effectivePeriod" @> pa."attendanceDate"
                  ORDER BY al."aliasId" DESC
                 LIMIT 1) pn ON true
             LEFT JOIN hr."coreAttendanceReviewDecision" d ON d."employeeId" = e."employeeId" AND d."attendanceDate" = pa."attendanceDate" AND d."shiftCode"::text = 'UNSCHEDULED'::text AND d."validToDate" IS NULL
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
