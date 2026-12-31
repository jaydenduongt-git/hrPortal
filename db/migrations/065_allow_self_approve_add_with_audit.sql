-- 065_allow_self_approve_add_with_audit.sql
-- Phuong an C (with full immutable SCD2 audit trail):
--   - Allow self-approval ONLY for actionCode = 'ADD' (statusCode = 'APPROVED'),
--     and STRICTLY REQUIRE a non-empty decisionNote (fail-closed, zero silent default).
--   - Allow both punch:adjust:approve roles (FOUNDER, OPS_PAYROLL) and self-ADD
--     proposers with punch:adjust:propose (HR, FOUNDER) to apply their own ADD;
--     BRD violations (requiresFounderApproval = TRUE) still require FOUNDER.
--   - Keep strict 4-eyes (Maker != Checker) for SUPPRESS, RETIME, and REJECTED.
--   - Keep self-revoke (Hoàn tác) on PROPOSED adjustments (Migration 064).

BEGIN;

ALTER TABLE hr."corePunchAdjustment"
    DROP CONSTRAINT IF EXISTS "corePunchAdjustment_check1";

ALTER TABLE hr."corePunchAdjustment"
    ADD CONSTRAINT "corePunchAdjustment_check1"
    CHECK (
        "statusCode"::text = 'REVOKED'::text
        OR (
            "actionCode"::text = 'ADD'::text
            AND "statusCode"::text = 'APPROVED'::text
            AND NULLIF(BTRIM(COALESCE("decisionNote", '')), '') IS NOT NULL
        )
        OR "decidedBy" IS NULL
        OR lower(btrim("decidedBy"::text)) <> lower(btrim("proposedBy"::text))
    );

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
    v_is_self        BOOLEAN;
    v_can_approve    BOOLEAN;
    v_can_propose    BOOLEAN;
BEGIN
    IF p_decision NOT IN ('APPROVED', 'REJECTED') THEN
        RAISE EXCEPTION 'Invalid decision: % (must be APPROVED or REJECTED).', p_decision USING ERRCODE = '22023';
    END IF;

    -- Lock current SCD2 row FOR UPDATE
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

    v_is_self := (LOWER(BTRIM(p_actor_email)) = LOWER(BTRIM(v_cur."proposedBy")));
    v_note := NULLIF(BTRIM(COALESCE(p_decision_note, '')), '');

    SELECT EXISTS (
        SELECT 1 FROM hr."coreRolePermission"
        WHERE "roleCode" = p_actor_role
          AND "permissionCode" = 'punch:adjust:approve'
    ) INTO v_can_approve;

    SELECT EXISTS (
        SELECT 1 FROM hr."coreRolePermission"
        WHERE "roleCode" = p_actor_role
          AND "permissionCode" = 'punch:adjust:propose'
    ) INTO v_can_propose;

    -- RBAC + Maker-checker:
    --   - ADD + APPROVED by proposer requires punch:adjust:approve OR punch:adjust:propose,
    --     AND a mandatory non-empty decision_note (fail-closed).
    --   - Everything else requires punch:adjust:approve AND strict 4-eyes (Maker != Checker).
    IF v_is_self AND v_cur."actionCode" = 'ADD' AND p_decision = 'APPROVED' THEN
        IF NOT (v_can_approve OR v_can_propose) THEN
            RAISE EXCEPTION 'Role % lacks permission to self-apply ADD adjustment.', p_actor_role
                USING ERRCODE = '42501';
        END IF;
        IF v_note IS NULL THEN
            RAISE EXCEPTION 'Self-applied ADD adjustment requires a non-empty audit decisionNote.'
                USING ERRCODE = '22023';
        END IF;
    ELSE
        IF NOT v_can_approve THEN
            RAISE EXCEPTION 'Role % lacks permission punch:adjust:approve.', p_actor_role
                USING ERRCODE = '42501';
        END IF;
        IF v_is_self THEN
            RAISE EXCEPTION 'Self-approval is strictly forbidden (%).', p_actor_email
                USING ERRCODE = '42501';
        END IF;
    END IF;

    -- BRD escalation rule: violations still require FOUNDER approval
    IF p_decision = 'APPROVED' AND v_cur."requiresFounderApproval" THEN
        IF NOT EXISTS (
            SELECT 1 FROM hr."coreRolePermission"
            WHERE "roleCode" = p_actor_role
              AND "permissionCode" = 'punch:adjust:founderApprove'
        ) THEN
            RAISE EXCEPTION 'Adjustment % fails BRD (%) and requires FOUNDER approval.',
                p_adjustment_key, COALESCE(v_cur."brdViolationCodes", 'UNKNOWN')
                USING ERRCODE = '42501';
        END IF;
    END IF;

    -- Lock period FOR SHARE
    SELECT p."periodStatus" INTO v_period_status
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = v_cur."periodMonth"
    FOR SHARE;
    IF v_period_status NOT IN ('OPEN', 'REOPENED') THEN
        RAISE EXCEPTION 'Payroll period % is %; cannot decide adjustment.', v_cur."periodMonth", v_period_status
            USING ERRCODE = '55000';
    END IF;

    -- Close previous SCD2 row (strictly monotonic validToDate > validFromDate)
    v_now := GREATEST(clock_timestamp(), v_cur."validFromDate" + INTERVAL '1 microsecond');
    UPDATE hr."corePunchAdjustment" a
    SET "validToDate" = v_now
    WHERE a."adjustmentId" = v_cur."adjustmentId";

    -- Insert new current SCD2 row preserving full audit lineage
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
        BTRIM(p_actor_email), p_actor_role, v_now, v_note,
        v_now, NULL
    )
    RETURNING hr."corePunchAdjustment"."adjustmentId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_cur."adjustmentKey", v_new_rev, p_decision;
END $$;

ALTER FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;

COMMIT;
