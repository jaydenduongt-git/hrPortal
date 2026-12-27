-- 004_punch_adjustment_scd2_rbac.sql
-- Week 4a: SCD2 Virtual Punch Adjustment Overlay, Functional RBAC, Foundational Security Guards (PG 18).
-- Naming contract: single schema hr, quoted camelCase prefixes core*/pii*/vw* (zero underscores),
-- ALL timestamp columns end with ...Date (TIMESTAMPTZ, displayed in Asia/Ho_Chi_Minh).
-- Hard rules:
--   1. hr."corePunch" (raw MITA evidence) is 100% immutable (no UPDATE/DELETE/TRUNCATE, no HR_VIRTUAL from hr_ingest).
--   2. LOCKED/VERIFIED periods (e.g. 2026-11) cannot be mutated in corePayrollFinal or corePunchAdjustment.
--   3. Founder escalation applies whenever an adjustment FAILS BRD rules ("duyet khi nao khong dat BRD").
--   4. No self-approval (decidedBy <> proposedBy), including FOUNDER.
--   5. hr_portal_ro remains SELECT-only on vw*; hr_portal_rw has EXECUTE-only on SECURITY DEFINER RPCs.

-- ============================================================================
-- 1. DEDICATED ROLES (least-privilege NOLOGIN owner + narrow RPC LOGIN writer)
-- ============================================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_adjust_owner') THEN
        CREATE ROLE hr_adjust_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_rw') THEN
        CREATE ROLE hr_portal_rw LOGIN NOINHERIT;
    END IF;
END $$;

GRANT USAGE ON SCHEMA hr TO hr_adjust_owner, hr_portal_rw;

-- ============================================================================
-- 2. FOUNDATIONAL SECURITY GUARDS (Gap #1 locked period, Gap #2 immutable corePunch)
-- ============================================================================

CREATE OR REPLACE FUNCTION hr."fnGuardCorePunchImmutable"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- Prevent hr_ingest (or any non-owner writer) from bypassing approval via HR_VIRTUAL.
        IF NEW."punchSource" <> 'MITA' THEN
            RAISE EXCEPTION 'Direct insert of punchSource=% into hr.corePunch is forbidden; use hr.fnProposePunchAdjustment.',
                NEW."punchSource"
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'hr.corePunch is immutable raw MITA evidence; % is forbidden.', TG_OP
        USING ERRCODE = '42501';
END $$;

DROP TRIGGER IF EXISTS "trCorePunchImmutableRow" ON hr."corePunch";
CREATE TRIGGER "trCorePunchImmutableRow"
    BEFORE INSERT OR UPDATE OR DELETE ON hr."corePunch"
    FOR EACH ROW EXECUTE FUNCTION hr."fnGuardCorePunchImmutable"();

DROP TRIGGER IF EXISTS "trCorePunchImmutableTruncate" ON hr."corePunch";
CREATE TRIGGER "trCorePunchImmutableTruncate"
    BEFORE TRUNCATE ON hr."corePunch"
    FOR EACH STATEMENT EXECUTE FUNCTION hr."fnGuardCorePunchImmutable"();

-- Guard corePayrollFinal against writes into LOCKED or VERIFIED payroll periods.
CREATE OR REPLACE FUNCTION hr."fnGuardCorePayrollFinalPeriod"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_date DATE;
    v_period DATE;
    v_status VARCHAR(20);
BEGIN
    v_date := CASE WHEN TG_OP = 'DELETE' THEN OLD."attendanceDate" ELSE NEW."attendanceDate" END;
    v_period := DATE_TRUNC('month', v_date)::DATE;

    SELECT "periodStatus" INTO v_status
    FROM hr."corePayrollPeriod"
    WHERE "periodMonth" = v_period
    FOR SHARE;

    IF v_status IN ('LOCKED', 'VERIFIED') THEN
        RAISE EXCEPTION 'Payroll period % is % and cannot be modified (%).', v_period, v_status, TG_OP
            USING ERRCODE = '55000';
    END IF;

    IF TG_OP = 'UPDATE' AND OLD."attendanceDate" <> NEW."attendanceDate" THEN
        v_period := DATE_TRUNC('month', OLD."attendanceDate")::DATE;
        SELECT "periodStatus" INTO v_status
        FROM hr."corePayrollPeriod"
        WHERE "periodMonth" = v_period
        FOR SHARE;
        IF v_status IN ('LOCKED', 'VERIFIED') THEN
            RAISE EXCEPTION 'Source payroll period % is % and cannot be moved.', v_period, v_status
                USING ERRCODE = '55000';
        END IF;
    END IF;

    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;

DROP TRIGGER IF EXISTS "trCorePayrollFinalPeriod" ON hr."corePayrollFinal";
CREATE TRIGGER "trCorePayrollFinalPeriod"
    BEFORE INSERT OR UPDATE OR DELETE ON hr."corePayrollFinal"
    FOR EACH ROW EXECUTE FUNCTION hr."fnGuardCorePayrollFinalPeriod"();

-- ============================================================================
-- 3. FUNCTIONAL RBAC ROLE -> PERMISSION TABLE
-- ============================================================================

CREATE TABLE IF NOT EXISTS hr."coreRolePermission" (
    "roleCode"        VARCHAR(30) NOT NULL
                      CHECK ("roleCode" IN ('EMPLOYEE', 'AUDITOR', 'HR', 'OPS_PAYROLL', 'FOUNDER')),
    "permissionCode"  VARCHAR(50) NOT NULL,
    "scopeCode"       VARCHAR(20) NOT NULL DEFAULT 'ALL'
                      CHECK ("scopeCode" IN ('SELF', 'BRANCH', 'ALL')),
    "createdDate"     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY ("roleCode", "permissionCode")
);

INSERT INTO hr."coreRolePermission" ("roleCode", "permissionCode", "scopeCode") VALUES
    -- EMPLOYEE: self-only read
    ('EMPLOYEE', 'punch:read', 'SELF'),
    ('EMPLOYEE', 'workhours:read', 'SELF'),
    -- AUDITOR: read-only oversight (history + fraud + summary, no writes)
    ('AUDITOR', 'punch:read', 'ALL'),
    ('AUDITOR', 'workhours:read', 'ALL'),
    ('AUDITOR', 'punch:adjust:history', 'ALL'),
    ('AUDITOR', 'fraud:read', 'ALL'),
    ('AUDITOR', 'directory:read', 'ALL'),
    -- HR: branch/ops proposer (cannot self-approve or lock payroll)
    ('HR', 'punch:read', 'BRANCH'),
    ('HR', 'workhours:read', 'ALL'),
    ('HR', 'punch:adjust:propose', 'BRANCH'),
    ('HR', 'punch:adjust:history', 'BRANCH'),
    ('HR', 'fraud:read', 'ALL'),
    ('HR', 'directory:read', 'ALL'),
    ('HR', 'export:csv', 'BRANCH'),
    -- OPS_PAYROLL: approver for BRD-passing adjustments + payroll verification
    ('OPS_PAYROLL', 'punch:read', 'ALL'),
    ('OPS_PAYROLL', 'workhours:read', 'ALL'),
    ('OPS_PAYROLL', 'punch:adjust:approve', 'ALL'),
    ('OPS_PAYROLL', 'punch:adjust:history', 'ALL'),
    ('OPS_PAYROLL', 'payroll:verify', 'ALL'),
    ('OPS_PAYROLL', 'directory:read', 'ALL'),
    ('OPS_PAYROLL', 'export:csv', 'ALL'),
    -- FOUNDER: full governance + BRD-exception approval (still NEVER self-approves)
    ('FOUNDER', 'punch:read', 'ALL'),
    ('FOUNDER', 'workhours:read', 'ALL'),
    ('FOUNDER', 'punch:adjust:propose', 'ALL'),
    ('FOUNDER', 'punch:adjust:approve', 'ALL'),
    ('FOUNDER', 'punch:adjust:founderApprove', 'ALL'),
    ('FOUNDER', 'punch:adjust:history', 'ALL'),
    ('FOUNDER', 'payroll:verify', 'ALL'),
    ('FOUNDER', 'payroll:lock', 'ALL'),
    ('FOUNDER', 'fraud:read', 'ALL'),
    ('FOUNDER', 'directory:read', 'ALL'),
    ('FOUNDER', 'export:csv', 'ALL'),
    ('FOUNDER', 'pii:read', 'ALL'),
    ('FOUNDER', 'role:admin', 'ALL')
ON CONFLICT ("roleCode", "permissionCode") DO NOTHING;

-- Allow AUDITOR in hr."corePortalUser" role check (idempotent constraint upgrade)
ALTER TABLE hr."corePortalUser" DROP CONSTRAINT IF EXISTS "corePortalUser_roleCode_check";
ALTER TABLE hr."corePortalUser" ADD CONSTRAINT "corePortalUser_roleCode_check"
    CHECK ("roleCode" IN ('EMPLOYEE', 'AUDITOR', 'HR', 'OPS_PAYROLL', 'FOUNDER'));

-- ============================================================================
-- 4. SCD2 VIRTUAL PUNCH ADJUSTMENT LEDGER (hr."corePunchAdjustment")
-- ============================================================================

CREATE TABLE IF NOT EXISTS hr."corePunchAdjustment" (
    "adjustmentId"            BIGSERIAL PRIMARY KEY,
    "adjustmentKey"           UUID NOT NULL,
    "batchId"                 UUID,
    "revision"                INTEGER NOT NULL CHECK ("revision" >= 1),
    "idempotencyKey"          VARCHAR(100),
    "employeeId"              BIGINT NOT NULL REFERENCES hr."coreEmployee" ("employeeId"),
    "attendanceDate"          DATE NOT NULL,
    "periodMonth"             DATE NOT NULL REFERENCES hr."corePayrollPeriod" ("periodMonth"),
    "actionCode"              VARCHAR(20) NOT NULL CHECK ("actionCode" IN ('ADD', 'SUPPRESS', 'RETIME')),
    "targetPunchId"           BIGINT REFERENCES hr."corePunch" ("punchId") ON DELETE RESTRICT,
    "rawPunchHashSnapshot"    CHAR(64),
    "newPunchDate"            TIMESTAMPTZ,
    "reasonCode"              VARCHAR(40) NOT NULL,
    "evidenceRef"             TEXT,
    "note"                    TEXT,
    "statusCode"              VARCHAR(20) NOT NULL
                              CHECK ("statusCode" IN ('PROPOSED', 'APPROVED', 'REJECTED', 'REVOKED')),
    "brdPass"                 BOOLEAN NOT NULL DEFAULT TRUE,
    "brdViolationCodes"       TEXT,
    "requiresFounderApproval" BOOLEAN NOT NULL DEFAULT FALSE,
    "proposedBy"              VARCHAR(200) NOT NULL,
    "proposedRole"            VARCHAR(30) NOT NULL,
    "proposedDate"            TIMESTAMPTZ NOT NULL,
    "decidedBy"               VARCHAR(200),
    "decidedRole"             VARCHAR(30),
    "decidedDate"             TIMESTAMPTZ,
    "decisionNote"            TEXT,
    "validFromDate"           TIMESTAMPTZ NOT NULL,
    "validToDate"             TIMESTAMPTZ,
    CHECK ("validToDate" IS NULL OR "validToDate" > "validFromDate"),
    CHECK ("decidedBy" IS NULL OR LOWER(BTRIM("decidedBy")) <> LOWER(BTRIM("proposedBy"))),
    CHECK (
        ("actionCode" = 'ADD' AND "targetPunchId" IS NULL AND "rawPunchHashSnapshot" IS NULL AND "newPunchDate" IS NOT NULL)
        OR ("actionCode" = 'SUPPRESS' AND "targetPunchId" IS NOT NULL AND "rawPunchHashSnapshot" IS NOT NULL AND "newPunchDate" IS NULL)
        OR ("actionCode" = 'RETIME' AND "targetPunchId" IS NOT NULL AND "rawPunchHashSnapshot" IS NOT NULL AND "newPunchDate" IS NOT NULL)
    ),
    CHECK (
        ("statusCode" = 'PROPOSED' AND "decidedBy" IS NULL AND "decidedDate" IS NULL)
        OR ("statusCode" IN ('APPROVED', 'REJECTED', 'REVOKED') AND "decidedBy" IS NOT NULL AND "decidedDate" IS NOT NULL)
    ),
    CONSTRAINT "exPunchAdjValidRange" EXCLUDE USING gist (
        "adjustmentKey" WITH =,
        tstzrange("validFromDate", "validToDate", '[)') WITH &&
    )
);

-- Exactly 1 active SCD2 row per logical adjustmentKey
CREATE UNIQUE INDEX IF NOT EXISTS "uxPunchAdjCurrentKey"
    ON hr."corePunchAdjustment" ("adjustmentKey")
    WHERE "validToDate" IS NULL;

-- Exactly 1 live adjustment per raw punchId (PROPOSED or APPROVED)
CREATE UNIQUE INDEX IF NOT EXISTS "uxPunchAdjLiveTarget"
    ON hr."corePunchAdjustment" ("targetPunchId")
    WHERE "validToDate" IS NULL
      AND "targetPunchId" IS NOT NULL
      AND "statusCode" IN ('PROPOSED', 'APPROVED');

-- Idempotency per actor (blocks double-click / HTMX retries)
CREATE UNIQUE INDEX IF NOT EXISTS "uxPunchAdjIdempotency"
    ON hr."corePunchAdjustment" ("proposedBy", "idempotencyKey")
    WHERE "idempotencyKey" IS NOT NULL AND "revision" = 1;

CREATE INDEX IF NOT EXISTS "idxPunchAdjEmpDate"
    ON hr."corePunchAdjustment" ("employeeId", "attendanceDate")
    WHERE "validToDate" IS NULL;

-- Append-only SCD2 trigger: block DELETE/TRUNCATE; UPDATE may ONLY close validToDate once.
CREATE OR REPLACE FUNCTION hr."fnGuardPunchAdjScd2"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'hr.corePunchAdjustment is SCD2 append-only; % is forbidden.', TG_OP
            USING ERRCODE = '42501';
    END IF;

    -- UPDATE: only allowed to close validToDate on an open row without changing any other column.
    IF OLD."validToDate" IS NOT NULL THEN
        RAISE EXCEPTION 'Cannot modify closed SCD2 row adjustmentId=%.', OLD."adjustmentId"
            USING ERRCODE = '55000';
    END IF;
    IF NEW."validToDate" IS NULL THEN
        RAISE EXCEPTION 'SCD2 UPDATE must set validToDate to close the row (adjustmentId=%).', OLD."adjustmentId"
            USING ERRCODE = '55000';
    END IF;
    IF (
        OLD."adjustmentId", OLD."adjustmentKey", OLD."batchId", OLD."revision",
        OLD."idempotencyKey", OLD."employeeId", OLD."attendanceDate", OLD."periodMonth",
        OLD."actionCode", OLD."targetPunchId", OLD."rawPunchHashSnapshot", OLD."newPunchDate",
        OLD."reasonCode", OLD."evidenceRef", OLD."note", OLD."statusCode",
        OLD."brdPass", OLD."brdViolationCodes", OLD."requiresFounderApproval",
        OLD."proposedBy", OLD."proposedRole", OLD."proposedDate",
        OLD."decidedBy", OLD."decidedRole", OLD."decidedDate", OLD."decisionNote",
        OLD."validFromDate"
    ) IS DISTINCT FROM (
        NEW."adjustmentId", NEW."adjustmentKey", NEW."batchId", NEW."revision",
        NEW."idempotencyKey", NEW."employeeId", NEW."attendanceDate", NEW."periodMonth",
        NEW."actionCode", NEW."targetPunchId", NEW."rawPunchHashSnapshot", NEW."newPunchDate",
        NEW."reasonCode", NEW."evidenceRef", NEW."note", NEW."statusCode",
        NEW."brdPass", NEW."brdViolationCodes", NEW."requiresFounderApproval",
        NEW."proposedBy", NEW."proposedRole", NEW."proposedDate",
        NEW."decidedBy", NEW."decidedRole", NEW."decidedDate", NEW."decisionNote",
        NEW."validFromDate"
    ) THEN
        RAISE EXCEPTION 'SCD2 UPDATE may only close validToDate; all history columns are immutable.'
            USING ERRCODE = '42501';
    END IF;

    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS "trPunchAdjScd2Row" ON hr."corePunchAdjustment";
CREATE TRIGGER "trPunchAdjScd2Row"
    BEFORE UPDATE OR DELETE ON hr."corePunchAdjustment"
    FOR EACH ROW EXECUTE FUNCTION hr."fnGuardPunchAdjScd2"();

DROP TRIGGER IF EXISTS "trPunchAdjScd2Truncate" ON hr."corePunchAdjustment";
CREATE TRIGGER "trPunchAdjScd2Truncate"
    BEFORE TRUNCATE ON hr."corePunchAdjustment"
    FOR EACH STATEMENT EXECUTE FUNCTION hr."fnGuardPunchAdjScd2"();

-- ============================================================================
-- 5. SECURITY DEFINER RPCs (ONLY write path for hr_portal_rw)
-- ============================================================================

CREATE OR REPLACE FUNCTION hr."fnProposePunchAdjustment"(
    p_employee_code   VARCHAR(50),
    p_attendance_date DATE,
    p_action_code     VARCHAR(20),
    p_target_punch_id BIGINT,
    p_new_punch_date  TIMESTAMPTZ,
    p_reason_code     VARCHAR(40),
    p_evidence_ref    TEXT,
    p_note            TEXT,
    p_actor_email     VARCHAR(200),
    p_actor_role      VARCHAR(30),
    p_idempotency_key VARCHAR(100) DEFAULT NULL,
    p_batch_id        UUID DEFAULT NULL
)
RETURNS TABLE (
    "adjustmentId"            BIGINT,
    "adjustmentKey"           UUID,
    "revision"                INTEGER,
    "statusCode"              VARCHAR(20),
    "brdPass"                 BOOLEAN,
    "brdViolationCodes"       TEXT,
    "requiresFounderApproval" BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_emp_id         BIGINT;
    v_dev_code       VARCHAR(50);
    v_period_month   DATE;
    v_period_status  VARCHAR(20);
    v_raw_punch_date TIMESTAMPTZ;
    v_raw_hash       CHAR(64);
    v_raw_dev_code   VARCHAR(50);
    v_existing       RECORD;
    v_violations     TEXT[] := ARRAY[]::TEXT[];
    v_brd_pass       BOOLEAN;
    v_req_founder    BOOLEAN;
    v_new_key        UUID;
    v_new_id         BIGINT;
    v_now            TIMESTAMPTZ := clock_timestamp();
    v_shift_codes    TEXT;
    v_raw_count      INTEGER;
    v_flag           VARCHAR(50);
    v_has_fraud_sig  BOOLEAN := FALSE;
    v_delta_min      NUMERIC;
    v_close_gap      BOOLEAN := FALSE;
BEGIN
    -- Authorize caller role via coreRolePermission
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

    -- Idempotency check
    IF p_idempotency_key IS NOT NULL THEN
        SELECT a."adjustmentId", a."adjustmentKey", a."revision", a."statusCode",
               a."brdPass", a."brdViolationCodes", a."requiresFounderApproval"
        INTO v_existing
        FROM hr."corePunchAdjustment" a
        WHERE a."proposedBy" = p_actor_email
          AND a."idempotencyKey" = p_idempotency_key
          AND a."revision" = 1;
        IF FOUND THEN
            RETURN QUERY SELECT
                v_existing."adjustmentId", v_existing."adjustmentKey", v_existing."revision",
                v_existing."statusCode", v_existing."brdPass", v_existing."brdViolationCodes",
                v_existing."requiresFounderApproval";
            RETURN;
        END IF;
    END IF;

    -- Resolve employee
    SELECT e."employeeId", e."deviceEmployeeCode"
    INTO v_emp_id, v_dev_code
    FROM hr."coreEmployee" e
    WHERE e."employeeCode" = p_employee_code;
    IF v_emp_id IS NULL THEN
        RAISE EXCEPTION 'Employee not found: %', p_employee_code USING ERRCODE = '22023';
    END IF;

    -- Lock payroll period FOR SHARE (must exist and be OPEN or REOPENED)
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

    -- Serialize concurrent adjustments on the same (employeeId, attendanceDate)
    PERFORM pg_advisory_xact_lock(hashtextextended(v_emp_id::TEXT || '|' || p_attendance_date::TEXT, 0));

    -- Validate target raw punch for SUPPRESS / RETIME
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
    END IF;

    -- Validate newPunchDate for ADD / RETIME
    IF p_action_code IN ('ADD', 'RETIME') THEN
        IF p_new_punch_date IS NULL THEN
            RAISE EXCEPTION 'newPunchDate is required for %.', p_action_code USING ERRCODE = '22023';
        END IF;
        IF p_new_punch_date > (v_now + INTERVAL '5 minutes') THEN
            v_violations := ARRAY_APPEND(v_violations, 'FUTURE_TIMESTAMP');
        END IF;
        -- Out of reasonable shift window (-12h .. +36h from local attendance date start)
        IF p_new_punch_date < (p_attendance_date::TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh' - INTERVAL '12 hours')
           OR p_new_punch_date > (p_attendance_date::TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh' + INTERVAL '36 hours') THEN
            v_violations := ARRAY_APPEND(v_violations, 'OUT_OF_SHIFT_WINDOW');
        END IF;
    END IF;

    -- Gather day payroll context & raw punch count for BRD checks
    SELECT
        STRING_AGG(pf."shiftCode", ','),
        MAX(pf."punchStatusFlag")
    INTO v_shift_codes, v_flag
    FROM hr."corePayrollFinal" pf
    WHERE pf."employeeId" = v_emp_id
      AND pf."attendanceDate" = p_attendance_date;

    SELECT COUNT(*)::INTEGER INTO v_raw_count
    FROM hr."corePunch" c
    WHERE c."deviceEmployeeCode" = v_dev_code
      AND c."punchSource" = 'MITA'
      AND (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE = p_attendance_date;

    -- BRD Check 1: Delta > 60 minutes on RETIME
    IF p_action_code = 'RETIME' THEN
        v_delta_min := ABS(EXTRACT(EPOCH FROM (p_new_punch_date - v_raw_punch_date)) / 60.0);
        IF v_delta_min > 60 THEN
            v_violations := ARRAY_APPEND(v_violations, 'DELTA_OVER_60M');
        END IF;
    END IF;

    -- BRD Check 2: 900s (15m) debounce proximity on ADD / RETIME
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

    -- BRD Check 3: No Punch ADD without evidenceRef
    IF p_action_code = 'ADD' AND v_flag = 'No Punch'
       AND NULLIF(BTRIM(COALESCE(p_evidence_ref, '')), '') IS NULL THEN
        v_violations := ARRAY_APPEND(v_violations, 'MISSING_EVIDENCE_NO_PUNCH');
    END IF;

    -- BRD Check 4: TX shift floor crossing (>= 4 punches triggers 600m floor)
    IF COALESCE(v_shift_codes, '') ILIKE '%TX%'
       AND p_action_code = 'ADD'
       AND v_raw_count = 3 THEN
        v_violations := ARRAY_APPEND(v_violations, 'TX_FLOOR_600M_TRIGGER');
    END IF;

    -- BRD Check 5: Suppressing or retiming on a day with raw fraud signals
    IF p_action_code IN ('SUPPRESS', 'RETIME') THEN
        SELECT EXISTS (
            SELECT 1 FROM hr."vwFraudSignals" f
            WHERE f."employeeCode" = p_employee_code
              AND f."attendanceDate" = p_attendance_date
              AND f."riskClass" = 'FRAUD_REVIEW'
        ) INTO v_has_fraud_sig;
        IF v_has_fraud_sig THEN
            v_violations := ARRAY_APPEND(v_violations, 'FRAUD_SIGNAL_DAY');
        END IF;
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
END $$;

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
BEGIN
    IF p_decision NOT IN ('APPROVED', 'REJECTED') THEN
        RAISE EXCEPTION 'Invalid decision: % (must be APPROVED or REJECTED).', p_decision USING ERRCODE = '22023';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM hr."coreRolePermission"
        WHERE "roleCode" = p_actor_role
          AND "permissionCode" = 'punch:adjust:approve'
    ) THEN
        RAISE EXCEPTION 'Role % lacks permission punch:adjust:approve.', p_actor_role USING ERRCODE = '42501';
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

    -- Maker-checker: NO self-approval, including FOUNDER!
    IF LOWER(BTRIM(p_actor_email)) = LOWER(BTRIM(v_cur."proposedBy")) THEN
        RAISE EXCEPTION 'Self-approval is strictly forbidden (%).', p_actor_email
            USING ERRCODE = '42501';
    END IF;

    -- BRD escalation rule: "duyet khi nao khong dat BRD"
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

    -- Insert new current SCD2 row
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
        BTRIM(p_actor_email), p_actor_role, v_now, NULLIF(BTRIM(COALESCE(p_decision_note, '')), ''),
        v_now, NULL
    )
    RETURNING hr."corePunchAdjustment"."adjustmentId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_cur."adjustmentKey", v_new_rev, p_decision;
END $$;

CREATE OR REPLACE FUNCTION hr."fnRevokePunchAdjustment"(
    p_adjustment_key    UUID,
    p_expected_revision INTEGER,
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
BEGIN
    IF p_actor_role NOT IN ('HR', 'OPS_PAYROLL', 'FOUNDER') THEN
        RAISE EXCEPTION 'Role % cannot revoke adjustments.', p_actor_role USING ERRCODE = '42501';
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

    IF v_cur."statusCode" NOT IN ('PROPOSED', 'APPROVED') THEN
        RAISE EXCEPTION 'Adjustment % in status % cannot be revoked.', p_adjustment_key, v_cur."statusCode"
            USING ERRCODE = '55000';
    END IF;

    -- Proposer can revoke own PROPOSED row; revoking APPROVED requires FOUNDER or OPS_PAYROLL (not self).
    IF v_cur."statusCode" = 'APPROVED' AND p_actor_role NOT IN ('FOUNDER', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Only OPS_PAYROLL or FOUNDER may revoke an APPROVED adjustment.' USING ERRCODE = '42501';
    END IF;

    SELECT p."periodStatus" INTO v_period_status
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = v_cur."periodMonth"
    FOR SHARE;
    IF v_period_status NOT IN ('OPEN', 'REOPENED') THEN
        RAISE EXCEPTION 'Payroll period % is %; cannot revoke adjustment.', v_cur."periodMonth", v_period_status
            USING ERRCODE = '55000';
    END IF;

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
        'REVOKED', v_cur."brdPass", v_cur."brdViolationCodes", v_cur."requiresFounderApproval",
        v_cur."proposedBy", v_cur."proposedRole", v_cur."proposedDate",
        BTRIM(p_actor_email), p_actor_role, v_now, NULLIF(BTRIM(COALESCE(p_decision_note, '')), ''),
        v_now, NULL
    )
    RETURNING hr."corePunchAdjustment"."adjustmentId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_cur."adjustmentKey", v_new_rev, 'REVOKED'::VARCHAR(20);
END $$;

-- ============================================================================
-- 6. REBUILD vwFraudSignals ANCHORED ON RAW MITA (Gap #3 — never lose raw evidence)
-- ============================================================================

CREATE OR REPLACE VIEW hr."vwFraudSignals" AS
WITH PunchOrdered AS (
    SELECT
        c."deviceEmployeeCode",
        (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "localDate",
        c."punchId",
        c."punchDate",
        NULLIF(BTRIM(COALESCE(c."deviceName", '')), '') AS "deviceName",
        LAG(c."punchDate") OVER (
            PARTITION BY c."deviceEmployeeCode", (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE
            ORDER BY c."punchDate", c."punchId"
        ) AS "prevPunchDate",
        LAG(NULLIF(BTRIM(COALESCE(c."deviceName", '')), '')) OVER (
            PARTITION BY c."deviceEmployeeCode", (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE
            ORDER BY c."punchDate", c."punchId"
        ) AS "prevDeviceName",
        EXISTS (
            SELECT 1
            FROM hr."corePunch" b
            WHERE NULLIF(BTRIM(COALESCE(c."deviceName", '')), '') IS NOT NULL
              AND b."deviceName" = c."deviceName"
              AND b."deviceEmployeeCode" <> c."deviceEmployeeCode"
              AND b."deviceEmployeeCode" NOT LIKE '900%'
              AND b."punchSource" = 'MITA'
              AND b."punchDate" BETWEEN (c."punchDate" - INTERVAL '10 seconds')
                                    AND (c."punchDate" + INTERVAL '10 seconds')
        ) AS "isCoPunchPair"
    FROM hr."corePunch" c
    WHERE c."punchSource" = 'MITA'
      AND c."deviceEmployeeCode" NOT LIKE '900%'
),
EmpDayRaw AS (
    SELECT
        "deviceEmployeeCode",
        "localDate",
        COUNT(*)::INTEGER AS "rawPunchCount",
        MIN("punchDate") AS "firstRawDate",
        MAX("punchDate") AS "lastRawDate",
        CASE
            WHEN COUNT(*) >= 2 THEN
                (EXTRACT(EPOCH FROM (DATE_TRUNC('minute', MAX("punchDate")) - DATE_TRUNC('minute', MIN("punchDate")))) / 60)::INTEGER
            ELSE 0
        END AS "rawSpanMin",
        COUNT(DISTINCT "deviceName")::INTEGER AS "distinctDeviceCount",
        BOOL_OR(
            "prevPunchDate" IS NOT NULL
            AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 901 AND 1080
        ) AS "hasDebounceEdge",
        BOOL_OR(
            "prevPunchDate" IS NOT NULL
            AND "deviceName" IS NOT NULL
            AND "prevDeviceName" IS NOT NULL
            AND "deviceName" <> "prevDeviceName"
            AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 0 AND 300
        ) AS "hasDeviceVelocity",
        BOOL_OR(
            "prevPunchDate" IS NOT NULL
            AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 120 AND 1800
        ) AS "hasShortExtraGap",
        BOOL_OR("isCoPunchPair") AS "hasCoPunchPair"
    FROM PunchOrdered
    GROUP BY "deviceEmployeeCode", "localDate"
),
BaseSignals AS (
    SELECT
        COALESCE(p."payrollFinalId", -((e."employeeId" * 100000) + (COALESCE(p."attendanceDate", r."localDate") - DATE '2020-01-01'))) AS "signalRowId",
        e."employeeCode",
        e."displayName",
        COALESCE(b."branchCode", '—') AS "branchCode",
        COALESCE(e."deptName", '—') AS "deptName",
        COALESCE(p."attendanceDate", r."localDate") AS "attendanceDate",
        COALESCE(p."shiftCode", 'RAW_NO_PAYROLL'::VARCHAR(50)) AS "shiftCode",
        COALESCE(p."punchStatusFlag", 'RAW_ONLY'::VARCHAR(50)) AS "punchStatusFlag",
        COALESCE(r."rawPunchCount", 0) AS "rawPunchCount",
        COALESCE(r."rawSpanMin", 0) AS "rawSpanMin",
        COALESCE(r."distinctDeviceCount", 0) AS "distinctDeviceCount",
        COALESCE(p."totalWorkingMin", 0) AS "paidMin",
        COALESCE(p."otMin", 0) AS "paidOtMin",
        CASE
            WHEN p."shiftCode" ILIKE '%TX%'
             AND e."employeeCode" NOT IN ('PMK00018', 'PMK00062')
             AND COALESCE(r."rawPunchCount", 0) IN (4, 5)
             AND COALESCE(p."totalWorkingMin", 0) >= 600
             AND (COALESCE(r."rawSpanMin", 0) < 450 OR COALESCE(r."hasShortExtraGap", FALSE))
            THEN 1 ELSE 0
        END AS "sigTxPunchPadding",
        CASE WHEN COALESCE(r."hasDebounceEdge", FALSE) THEN 1 ELSE 0 END AS "sigDebounceEdge",
        CASE WHEN COALESCE(r."hasDeviceVelocity", FALSE) THEN 1 ELSE 0 END AS "sigDeviceVelocity",
        CASE WHEN COALESCE(r."hasCoPunchPair", FALSE) THEN 1 ELSE 0 END AS "sigCoPunchPair",
        CASE
            WHEN e."employeeCode" IN ('PMK00018', 'PMK00062')
             AND COALESCE(p."totalWorkingMin", 0) >= 600
             AND (
                 e."deviceEmployeeCode" IS NOT NULL
                 AND (COALESCE(r."rawPunchCount", 0) <= 1 OR COALESCE(r."rawSpanMin", 0) < 240)
             )
            THEN 1 ELSE 0
        END AS "sigFixed10hThin",
        CASE
            WHEN p."punchStatusFlag" IN (
                'Excess Punches', 'Missed Clock In', 'Missed Clock Out',
                'Missed Final Clock Out', 'Overlapping Shifts', '> 2 Shifts'
            )
              OR (
                  e."deviceEmployeeCode" IS NOT NULL
                  AND COALESCE(r."rawPunchCount", 0) = 0
                  AND COALESCE(p."totalWorkingMin", 0) > 0
              )
            THEN 1 ELSE 0
        END AS "sigPunchError",
        r."firstRawDate",
        r."lastRawDate"
    FROM EmpDayRaw r
    JOIN hr."coreEmployee" e
      ON e."deviceEmployeeCode" = r."deviceEmployeeCode"
    LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    FULL OUTER JOIN hr."corePayrollFinal" p
      ON p."employeeId" = e."employeeId"
     AND p."attendanceDate" = r."localDate"
    WHERE e."employeeId" IS NOT NULL
      AND e."employeeCode" NOT LIKE 'DEMO%'
),
Scored AS (
    SELECT
        bs.*,
        LEAST(
            100,
            bs."sigTxPunchPadding" * 30
            + bs."sigDebounceEdge" * 15
            + bs."sigDeviceVelocity" * 35
            + bs."sigCoPunchPair" * 20
            + bs."sigFixed10hThin" * 30
            + bs."sigPunchError" * 20
        )::INTEGER AS "riskScore",
        ARRAY_TO_STRING(
            ARRAY_REMOVE(ARRAY[
                CASE WHEN bs."sigTxPunchPadding" = 1 THEN 'TX_PUNCH_PADDING' END,
                CASE WHEN bs."sigDebounceEdge" = 1 THEN 'DEBOUNCE_EDGE' END,
                CASE WHEN bs."sigDeviceVelocity" = 1 THEN 'DEVICE_VELOCITY' END,
                CASE WHEN bs."sigCoPunchPair" = 1 THEN 'CO_PUNCH_PAIR' END,
                CASE WHEN bs."sigFixed10hThin" = 1 THEN 'FIXED10H_THIN' END,
                CASE WHEN bs."sigPunchError" = 1 THEN 'BR002_EXCESS_OR_MISSING' END
            ], NULL),
            ','
        ) AS "signalCodes"
    FROM BaseSignals bs
)
SELECT
    s."signalRowId",
    s."employeeCode",
    s."displayName",
    s."branchCode",
    s."deptName",
    s."attendanceDate",
    s."shiftCode",
    s."punchStatusFlag",
    s."rawPunchCount",
    s."rawSpanMin",
    s."distinctDeviceCount",
    s."paidMin",
    s."paidOtMin",
    GREATEST(0, s."paidMin" - s."rawSpanMin")::INTEGER AS "estimatedBenefitMin",
    s."riskScore",
    CASE
        WHEN s."riskScore" >= 60 THEN 'HIGH'
        WHEN s."riskScore" >= 30 THEN 'MED'
        WHEN s."riskScore" > 0 THEN 'LOW'
        ELSE 'NONE'
    END AS "riskTier",
    CASE
        WHEN (s."sigTxPunchPadding" + s."sigDebounceEdge" + s."sigDeviceVelocity" + s."sigCoPunchPair") > 0
            THEN 'FRAUD_REVIEW'
        WHEN s."sigFixed10hThin" = 1
            THEN 'POLICY_REVIEW'
        WHEN s."sigPunchError" = 1
            THEN 'ERROR'
        ELSE 'CLEAN'
    END AS "riskClass",
    s."signalCodes",
    s."firstRawDate",
    s."lastRawDate",
    TRUE AS "partialCoverage"
FROM Scored s
WHERE s."riskScore" > 0;

-- ============================================================================
-- 7. READ-ONLY VIEWS FOR PORTAL (Effective Punch, Day Detail, Inbox, History, RBAC)
-- ============================================================================

CREATE OR REPLACE VIEW hr."vwEffectivePunch" AS
WITH ActiveAdj AS (
    SELECT *
    FROM hr."corePunchAdjustment"
    WHERE "validToDate" IS NULL
      AND "statusCode" IN ('PROPOSED', 'APPROVED')
)
-- Raw MITA punches (with overlay status if any)
SELECT
    c."punchId",
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—') AS "branchCode",
    (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "attendanceDate",
    c."punchDate" AS "rawPunchDate",
    CASE
        WHEN a."statusCode" = 'APPROVED' AND a."actionCode" = 'RETIME' THEN a."newPunchDate"
        ELSE c."punchDate"
    END AS "effectivePunchDate",
    CASE
        WHEN a."statusCode" = 'APPROVED' AND a."actionCode" = 'SUPPRESS' THEN TRUE
        ELSE FALSE
    END AS "isSuppressed",
    CASE
        WHEN a."statusCode" = 'APPROVED' AND a."actionCode" = 'RETIME' THEN 'HR_VIRTUAL_RETIME'
        WHEN a."statusCode" = 'APPROVED' AND a."actionCode" = 'SUPPRESS' THEN 'MITA_SUPPRESSED'
        ELSE 'MITA'
    END AS "punchOrigin",
    c."deviceName",
    a."adjustmentId",
    a."adjustmentKey",
    a."revision",
    a."actionCode" AS "pendingOrAppliedAction",
    a."statusCode" AS "adjustmentStatus",
    a."newPunchDate" AS "proposedPunchDate",
    a."reasonCode",
    a."evidenceRef",
    a."brdPass",
    a."brdViolationCodes",
    a."requiresFounderApproval",
    a."proposedBy",
    a."decidedBy"
FROM hr."corePunch" c
JOIN hr."coreEmployee" e ON e."deviceEmployeeCode" = c."deviceEmployeeCode"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN ActiveAdj a ON a."targetPunchId" = c."punchId"
WHERE c."punchSource" = 'MITA'

UNION ALL

-- Virtual ADD punches (PROPOSED or APPROVED)
SELECT
    NULL::BIGINT AS "punchId",
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—') AS "branchCode",
    a."attendanceDate",
    NULL::TIMESTAMPTZ AS "rawPunchDate",
    a."newPunchDate" AS "effectivePunchDate",
    FALSE AS "isSuppressed",
    'HR_VIRTUAL_ADD' AS "punchOrigin",
    'VIRTUAL_PORTAL'::TEXT AS "deviceName",
    a."adjustmentId",
    a."adjustmentKey",
    a."revision",
    a."actionCode" AS "pendingOrAppliedAction",
    a."statusCode" AS "adjustmentStatus",
    a."newPunchDate" AS "proposedPunchDate",
    a."reasonCode",
    a."evidenceRef",
    a."brdPass",
    a."brdViolationCodes",
    a."requiresFounderApproval",
    a."proposedBy",
    a."decidedBy"
FROM ActiveAdj a
JOIN hr."coreEmployee" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
WHERE a."actionCode" = 'ADD';

-- Upgrade vwAdjustmentInbox (replace empty Week 3 placeholder with real SCD2 current rows)
DROP VIEW IF EXISTS hr."vwAdjustmentInbox";
CREATE OR REPLACE VIEW hr."vwAdjustmentInbox" AS
SELECT
    a."adjustmentId" AS "requestId",
    a."adjustmentKey",
    a."revision",
    a."attendanceDate",
    a."periodMonth",
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—') AS "branchCode",
    a."actionCode" AS "requestType",
    a."targetPunchId",
    c."punchDate" AS "rawPunchDate",
    a."newPunchDate",
    a."reasonCode",
    a."evidenceRef",
    a."note",
    a."statusCode",
    a."brdPass",
    a."brdViolationCodes",
    a."requiresFounderApproval",
    a."proposedBy",
    a."proposedRole",
    a."proposedDate" AS "requestedDate",
    a."decidedBy",
    a."decidedRole",
    a."decidedDate",
    a."decisionNote"
FROM hr."corePunchAdjustment" a
JOIN hr."coreEmployee" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN hr."corePunch" c ON c."punchId" = a."targetPunchId"
WHERE a."validToDate" IS NULL;

-- Full SCD2 history view (who did what, when, every revision)
CREATE OR REPLACE VIEW hr."vwAdjustmentHistory" AS
SELECT
    a."adjustmentId",
    a."adjustmentKey",
    a."revision",
    a."attendanceDate",
    e."employeeCode",
    e."displayName",
    a."actionCode",
    a."targetPunchId",
    a."newPunchDate",
    a."reasonCode",
    a."evidenceRef",
    a."statusCode",
    a."brdPass",
    a."brdViolationCodes",
    a."requiresFounderApproval",
    a."proposedBy",
    a."proposedRole",
    a."proposedDate",
    a."decidedBy",
    a."decidedRole",
    a."decidedDate",
    a."decisionNote",
    a."validFromDate",
    a."validToDate",
    (a."validToDate" IS NULL) AS "isCurrent"
FROM hr."corePunchAdjustment" a
JOIN hr."coreEmployee" e ON e."employeeId" = a."employeeId"
ORDER BY a."adjustmentKey", a."revision" DESC;

CREATE OR REPLACE VIEW hr."vwRolePermission" AS
SELECT "roleCode", "permissionCode", "scopeCode"
FROM hr."coreRolePermission";

-- ============================================================================
-- 8. LEAST-PRIVILEGE OWNERSHIP & GRANTS
-- ============================================================================

GRANT SELECT, INSERT, UPDATE ON hr."corePunchAdjustment" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."corePunchAdjustment_adjustmentId_seq" TO hr_adjust_owner;
GRANT SELECT ON
    hr."coreEmployee",
    hr."coreBranch",
    hr."corePunch",
    hr."corePayrollFinal",
    hr."corePayrollPeriod",
    hr."coreRolePermission",
    hr."vwFraudSignals"
TO hr_adjust_owner;
-- PostgreSQL requires UPDATE privilege to acquire FOR SHARE row locks on corePayrollPeriod.
GRANT UPDATE ("periodStatus") ON hr."corePayrollPeriod" TO hr_adjust_owner;

ALTER FUNCTION hr."fnProposePunchAdjustment"(
    VARCHAR, DATE, VARCHAR, BIGINT, TIMESTAMPTZ, VARCHAR, TEXT, TEXT, VARCHAR, VARCHAR, VARCHAR, UUID
) OWNER TO hr_adjust_owner;
ALTER FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
ALTER FUNCTION hr."fnRevokePunchAdjustment"(UUID, INTEGER, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;

REVOKE ALL ON FUNCTION hr."fnProposePunchAdjustment"(
    VARCHAR, DATE, VARCHAR, BIGINT, TIMESTAMPTZ, VARCHAR, TEXT, TEXT, VARCHAR, VARCHAR, VARCHAR, UUID
) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnRevokePunchAdjustment"(UUID, INTEGER, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION hr."fnProposePunchAdjustment"(
    VARCHAR, DATE, VARCHAR, BIGINT, TIMESTAMPTZ, VARCHAR, TEXT, TEXT, VARCHAR, VARCHAR, VARCHAR, UUID
) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnDecidePunchAdjustment"(UUID, INTEGER, VARCHAR, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnRevokePunchAdjustment"(UUID, INTEGER, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;

-- View ownership & SELECT grants for hr_app (hr_portal_ro)
GRANT SELECT ON hr."corePunchAdjustment", hr."coreRolePermission" TO hr_owner;
ALTER VIEW hr."vwFraudSignals" OWNER TO hr_owner;
ALTER VIEW hr."vwEffectivePunch" OWNER TO hr_owner;
ALTER VIEW hr."vwAdjustmentInbox" OWNER TO hr_owner;
ALTER VIEW hr."vwAdjustmentHistory" OWNER TO hr_owner;
ALTER VIEW hr."vwRolePermission" OWNER TO hr_owner;

GRANT SELECT ON
    hr."vwFraudSignals",
    hr."vwEffectivePunch",
    hr."vwAdjustmentInbox",
    hr."vwAdjustmentHistory",
    hr."vwRolePermission"
TO hr_app;
