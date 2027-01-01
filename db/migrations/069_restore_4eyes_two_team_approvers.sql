-- 069_restore_4eyes_two_team_approvers.sql
-- Restores strict 4-eyes (Maker != Checker) for ALL punch adjustments
-- (ADD, SUPPRESS, RETIME) on APPROVED / REJECTED, while keeping immediate
-- self-REVOKED (Hoàn tác) on own PROPOSED rows (Migration 064).
-- Splits approver authority into two teams natively inside hr."coreRolePermission":
--   - APPROVER_BAN_HANG (scopeCode = 'BAN_HANG')
--   - APPROVER_KHO_HANG (scopeCode = 'KHO_HANG')
-- Enforces team isolation inside BOTH fnDecidePunchAdjustment AND fnApproveAttendanceDecision.

BEGIN;

-- 1. Extend role & scope CHECK constraints cleanly
ALTER TABLE hr."corePortalUser"
    DROP CONSTRAINT IF EXISTS "corePortalUser_roleCode_check";
ALTER TABLE hr."corePortalUser"
    ADD CONSTRAINT "corePortalUser_roleCode_check"
    CHECK (
        "roleCode"::text = ANY (ARRAY[
            'EMPLOYEE'::character varying,
            'AUDITOR'::character varying,
            'HR'::character varying,
            'APPROVER_BAN_HANG'::character varying,
            'APPROVER_KHO_HANG'::character varying,
            'OPS_PAYROLL'::character varying,
            'FOUNDER'::character varying
        ]::text[])
    );

ALTER TABLE hr."coreRolePermission"
    DROP CONSTRAINT IF EXISTS "coreRolePermission_roleCode_check";
ALTER TABLE hr."coreRolePermission"
    ADD CONSTRAINT "coreRolePermission_roleCode_check"
    CHECK (
        "roleCode"::text = ANY (ARRAY[
            'EMPLOYEE'::character varying,
            'AUDITOR'::character varying,
            'HR'::character varying,
            'APPROVER_BAN_HANG'::character varying,
            'APPROVER_KHO_HANG'::character varying,
            'OPS_PAYROLL'::character varying,
            'FOUNDER'::character varying
        ]::text[])
    );

ALTER TABLE hr."coreRolePermission"
    DROP CONSTRAINT IF EXISTS "coreRolePermission_scopeCode_check";
ALTER TABLE hr."coreRolePermission"
    ADD CONSTRAINT "coreRolePermission_scopeCode_check"
    CHECK (
        "scopeCode"::text = ANY (ARRAY[
            'SELF'::character varying,
            'BRANCH'::character varying,
            'BAN_HANG'::character varying,
            'KHO_HANG'::character varying,
            'ALL'::character varying
        ]::text[])
    );

-- 2. Seed permissions for APPROVER_BAN_HANG and APPROVER_KHO_HANG (idempotent)
INSERT INTO hr."coreRolePermission" ("roleCode", "permissionCode", "scopeCode")
VALUES
    ('APPROVER_BAN_HANG', 'directory:read',       'ALL'),
    ('APPROVER_BAN_HANG', 'export:csv',           'BAN_HANG'),
    ('APPROVER_BAN_HANG', 'fraud:read',           'ALL'),
    ('APPROVER_BAN_HANG', 'punch:adjust:approve', 'BAN_HANG'),
    ('APPROVER_BAN_HANG', 'punch:adjust:history', 'BAN_HANG'),
    ('APPROVER_BAN_HANG', 'punch:adjust:propose', 'BAN_HANG'),
    ('APPROVER_BAN_HANG', 'punch:read',           'BAN_HANG'),
    ('APPROVER_BAN_HANG', 'workhours:read',       'ALL'),
    ('APPROVER_KHO_HANG', 'directory:read',       'ALL'),
    ('APPROVER_KHO_HANG', 'export:csv',           'KHO_HANG'),
    ('APPROVER_KHO_HANG', 'fraud:read',           'ALL'),
    ('APPROVER_KHO_HANG', 'punch:adjust:approve', 'KHO_HANG'),
    ('APPROVER_KHO_HANG', 'punch:adjust:history', 'KHO_HANG'),
    ('APPROVER_KHO_HANG', 'punch:adjust:propose', 'KHO_HANG'),
    ('APPROVER_KHO_HANG', 'punch:read',           'KHO_HANG'),
    ('APPROVER_KHO_HANG', 'workhours:read',       'ALL')
ON CONFLICT ("roleCode", "permissionCode") DO UPDATE
    SET "scopeCode" = EXCLUDED."scopeCode";

-- 3. Restore strict 4-eyes CHECK on corePunchAdjustment (remove Migration 065 self-ADD exception)
ALTER TABLE hr."corePunchAdjustment"
    DROP CONSTRAINT IF EXISTS "corePunchAdjustment_check1";
ALTER TABLE hr."corePunchAdjustment"
    ADD CONSTRAINT "corePunchAdjustment_check1"
    CHECK (
        "statusCode"::text = 'REVOKED'::text
        OR "decidedBy" IS NULL
        OR lower(btrim("decidedBy"::text)) <> lower(btrim("proposedBy"::text))
    );

-- 4. Update fnDecidePunchAdjustment: strict 4-eyes + team scope check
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
    v_target_group   VARCHAR(20);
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

    -- Team-scoped approver check (BAN_HANG / KHO_HANG)
    IF v_scope IN ('BAN_HANG', 'KHO_HANG') THEN
        SELECT v."scheduleGroup" INTO v_target_group
        FROM hr."vwPrelimReview" v
        WHERE v."employeeId" = v_cur."employeeId"
          AND v."attendanceDate" = v_cur."attendanceDate"
        ORDER BY CASE WHEN v."scheduleGroup" = v_scope THEN 0 ELSE 1 END
        LIMIT 1;

        IF v_target_group IS DISTINCT FROM v_scope THEN
            RAISE EXCEPTION 'Role % can only approve % records (got %).',
                p_actor_role, v_scope, COALESCE(v_target_group, 'UNKNOWN')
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

-- 5. Update fnApproveAttendanceDecision: include team approver roles & team scope check
CREATE OR REPLACE FUNCTION hr."fnApproveAttendanceDecision"(
    p_decision_id  BIGINT,
    p_action       VARCHAR,
    p_actor_email  VARCHAR,
    p_actor_role   VARCHAR
)
RETURNS TABLE (
    "decisionId"     BIGINT,
    "decisionStatus" VARCHAR,
    "approvedBy"     VARCHAR,
    "approvedDate"   TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role         VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email        VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_act          VARCHAR(20) := UPPER(TRIM(COALESCE(p_action, '')));
    v_cur          RECORD;
    v_period_st    VARCHAR(20);
    v_new_st       VARCHAR(20);
    v_new_id       BIGINT;
    v_now          TIMESTAMPTZ := clock_timestamp();
    v_target_group VARCHAR(20);
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL', 'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
        RAISE EXCEPTION 'Không có quyền duyệt quyết định chấm công.' USING ERRCODE = '42501';
    END IF;
    IF v_act NOT IN ('APPROVE', 'REVOKE') THEN
        RAISE EXCEPTION 'Hành động không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;

    SELECT d.* INTO v_cur
    FROM hr."coreAttendanceReviewDecision" d
    WHERE d."decisionId" = p_decision_id
      AND d."validToDate" IS NULL
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy quyết định đang hiệu lực id=%', p_decision_id USING ERRCODE = 'P0002';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', v_cur."attendanceDate")::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương của ngày % đã khóa (LOCKED).', v_cur."attendanceDate" USING ERRCODE = '55000';
    END IF;

    IF v_role IN ('APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
        SELECT v."scheduleGroup" INTO v_target_group
        FROM hr."vwPrelimReview" v
        WHERE v."employeeId" = v_cur."employeeId"
          AND v."attendanceDate" = v_cur."attendanceDate"
          AND v."shiftCode" = v_cur."shiftCode"
        LIMIT 1;
        IF v_target_group IS DISTINCT FROM REPLACE(v_role, 'APPROVER_', '') THEN
            RAISE EXCEPTION 'Đội duyệt % chỉ được thao tác nhóm % (gặp %).',
                v_role, REPLACE(v_role, 'APPROVER_', ''), COALESCE(v_target_group, 'UNKNOWN')
                USING ERRCODE = '42501';
        END IF;
    END IF;

    IF v_act = 'APPROVE' THEN
        IF v_cur."extraShiftFlag" AND v_role <> 'FOUNDER' AND LOWER(v_cur."reviewedBy") = LOWER(v_email) THEN
            RAISE EXCEPTION 'Ca Phát Sinh yêu cầu người thứ 2 duyệt (khác người ghi nhận, trừ FOUNDER).'
                USING ERRCODE = '42501';
        END IF;
        v_new_st := 'APPROVED';
    ELSE
        v_new_st := 'REVOKED';
    END IF;

    UPDATE hr."coreAttendanceReviewDecision" d
    SET "validToDate" = v_now
    WHERE d."decisionId" = v_cur."decisionId";

    INSERT INTO hr."coreAttendanceReviewDecision" AS ins (
        "employeeId", "attendanceDate", "shiftCode", "revision",
        "allowEarly", "allowLate", "extraShiftFlag", "extraStartLocal", "extraEndLocal", "note",
        "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
        "approvedBy", "approvedRole", "approvedDate", "validFromDate"
    ) VALUES (
        v_cur."employeeId", v_cur."attendanceDate", v_cur."shiftCode", v_cur."revision" + 1,
        v_cur."allowEarly", v_cur."allowLate", v_cur."extraShiftFlag", v_cur."extraStartLocal", v_cur."extraEndLocal", v_cur."note",
        v_new_st, v_cur."sourceCode", v_cur."reviewedBy", v_cur."reviewedRole", v_cur."reviewedDate",
        v_email, v_role, v_now, v_now
    ) RETURNING ins."decisionId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_new_st, v_email, v_now;
END $$;

ALTER FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;

-- 6. Grant SELECT on views needed by hr_adjust_owner for team checks
GRANT SELECT ON hr."vwPrelimReview" TO hr_adjust_owner;
GRANT SELECT ON hr."coreRolePermission" TO hr_adjust_owner;

COMMIT;
