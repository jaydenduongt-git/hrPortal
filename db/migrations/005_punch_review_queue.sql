-- 005_punch_review_queue.sql
-- Week 4b: Canonical Fail-Closed Punch Review Queue (ATTENTION / ESCALATION / GOOD).
-- Single source of truth for /risk, cockpit flaggedRiskCount, exports, and fnProposePunchAdjustment.
-- Rule: ALLOWLIST 'GOOD' flags (Paired Punches, 4 Punches) — any NULL, blank, unknown, or future flag
-- lands automatically in 'ATTENTION'. Worst shift decides the employee-day tier (never duplicated).

CREATE OR REPLACE VIEW hr."vwPunchReviewQueue" AS
WITH DayWorst AS (
    SELECT
        p."employeeId",
        p."attendanceDate",
        BOOL_OR(
            p."punchStatusFlag" IS NULL
            OR BTRIM(p."punchStatusFlag") = ''
            OR p."punchStatusFlag" NOT IN ('Paired Punches', '4 Punches')
        ) AS "hasAttentionFlag",
        BOOL_OR(
            p."totalWorkingMin" <= 0 OR p."totalWorkingMin" > 960
        ) AS "hasAbnormalMinutes",
        SUM(p."totalWorkingMin")::INTEGER AS "dayTotalMin",
        SUM(p."dayMin")::INTEGER AS "dayDayMin",
        SUM(p."nightMin")::INTEGER AS "dayNightMin",
        SUM(p."otMin")::INTEGER AS "dayOtMin",
        MAX(p."totalWorkingMin")::INTEGER AS "dayMaxShiftMin"
    FROM hr."corePayrollFinal" p
    GROUP BY p."employeeId", p."attendanceDate"
),
DayRawPunches AS (
    SELECT
        e."employeeId",
        (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "attendanceDate",
        COUNT(*)::INTEGER AS "rawPunchCount"
    FROM hr."corePunch" c
    JOIN hr."coreEmployee" e ON e."deviceEmployeeCode" = c."deviceEmployeeCode"
    WHERE c."punchSource" = 'MITA'
    GROUP BY e."employeeId", (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE
),
DayFraud AS (
    -- Only MED/HIGH (riskScore >= 30) escalate otherwise BRD-passing shifts out of GOOD.
    -- All LOW signals (e.g. lone CO_PUNCH_PAIR score 20 from coworkers queuing) stay intact in /fraud & vwFraudSignals.
    -- Exclude pure FIXED10H_THIN for AUTO_10H drivers (PMK00018, PMK00062) per BRD; real fraud signals still escalate.
    SELECT DISTINCT
        f."employeeCode",
        f."attendanceDate"
    FROM hr."vwFraudSignals" f
    WHERE f."riskTier" IN ('MED', 'HIGH')
      AND NOT (
          f."employeeCode" IN ('PMK00018', 'PMK00062')
          AND f."signalCodes" IN ('FIXED10H_THIN', 'FIXED10H_THIN,BR002_EXCESS_OR_MISSING')
      )
),
DayAuto10h AS (
    -- BRD AUTO_10H rule (BRD_VA_HUONG_DAN_REVIEW_HR.md:44 & usp_RefreshAttendancePayroll.sql:195,943):
    -- PMK00018 & PMK00062 receive fixed 600m (480 day + 120 OT + 0 night) for every day with >= 1 raw MITA punch.
    SELECT
        e."employeeId",
        dw."attendanceDate"
    FROM DayWorst dw
    JOIN hr."coreEmployee" e ON e."employeeId" = dw."employeeId"
    JOIN DayRawPunches dr
      ON dr."employeeId" = dw."employeeId"
     AND dr."attendanceDate" = dw."attendanceDate"
    WHERE e."employeeCode" IN ('PMK00018', 'PMK00062')
      AND dr."rawPunchCount" >= 1
      AND dw."dayTotalMin" = 600
      AND dw."dayDayMin" = 480
      AND dw."dayOtMin" = 120
      AND dw."dayNightMin" = 0
      AND dw."dayMaxShiftMin" = 600
),
PendingAdj AS (
    SELECT DISTINCT
        a."employeeId",
        a."attendanceDate"
    FROM hr."corePunchAdjustment" a
    WHERE a."validToDate" IS NULL
      AND a."statusCode" = 'PROPOSED'
)
SELECT
    p."payrollFinalId" AS "riskRowId",
    p."attendanceDate",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    p."shiftCode",
    p."totalWorkingMin",
    p."punchStatusFlag",
    CASE
        WHEN e."employeeCode" LIKE 'DEMO%' THEN 'DEMO'
        ELSE 'PAYROLL'
    END AS "dataKind",
    CASE
        WHEN df."employeeCode" IS NOT NULL AND dw."hasAttentionFlag" AND a10."employeeId" IS NULL THEN 'ATTENTION'
        WHEN df."employeeCode" IS NOT NULL THEN 'ESCALATION'
        WHEN a10."employeeId" IS NOT NULL THEN 'GOOD'
        WHEN dw."hasAttentionFlag" THEN 'ATTENTION'
        WHEN dw."hasAbnormalMinutes" THEN 'ESCALATION'
        ELSE 'GOOD'
    END AS "reviewTier",
    CASE
        WHEN df."employeeCode" IS NOT NULL AND dw."hasAttentionFlag" AND a10."employeeId" IS NULL THEN COALESCE(NULLIF(BTRIM(p."punchStatusFlag"), ''), 'MIXED_DAY_EXCEPTION')::VARCHAR(50)
        WHEN df."employeeCode" IS NOT NULL THEN 'FRAUD_OR_POLICY_SIGNAL'
        WHEN a10."employeeId" IS NOT NULL THEN 'BRD_AUTO_10H'
        WHEN p."punchStatusFlag" IS NULL OR BTRIM(p."punchStatusFlag") = '' THEN 'MISSING_FLAG'
        WHEN p."punchStatusFlag" NOT IN ('Paired Punches', '4 Punches') THEN p."punchStatusFlag"
        WHEN dw."hasAttentionFlag" THEN 'MIXED_DAY_EXCEPTION'
        WHEN p."totalWorkingMin" <= 0 THEN 'ZERO_MINUTES'
        WHEN p."totalWorkingMin" > 960 THEN 'OVER_16H'
        ELSE 'CLEAN'
    END AS "reviewReason",
    (pa."employeeId" IS NOT NULL) AS "hasPendingAdjustment",
    (COALESCE(per."periodStatus", 'UNKNOWN') IN ('OPEN', 'REOPENED')) AS "isPeriodOpen",
    p."calculatedDate"
FROM hr."corePayrollFinal" p
JOIN hr."coreEmployee" e ON e."employeeId" = p."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
JOIN DayWorst dw
  ON dw."employeeId" = p."employeeId"
 AND dw."attendanceDate" = p."attendanceDate"
LEFT JOIN DayAuto10h a10
  ON a10."employeeId" = p."employeeId"
 AND a10."attendanceDate" = p."attendanceDate"
LEFT JOIN DayFraud df
  ON df."employeeCode" = e."employeeCode"
 AND df."attendanceDate" = p."attendanceDate"
LEFT JOIN PendingAdj pa
  ON pa."employeeId" = p."employeeId"
 AND pa."attendanceDate" = p."attendanceDate"
LEFT JOIN hr."corePayrollPeriod" per
  ON per."periodMonth" = DATE_TRUNC('month', p."attendanceDate")::DATE;

-- Replace vwRiskQueue to read ONLY ATTENTION rows from canonical vwPunchReviewQueue (drops 165 noisy 4-Punches rows).
CREATE OR REPLACE VIEW hr."vwRiskQueue" AS
SELECT
    "riskRowId",
    "attendanceDate",
    "employeeCode",
    "displayName",
    "branchCode",
    "shiftCode",
    "totalWorkingMin",
    "punchStatusFlag",
    "dataKind",
    "calculatedDate"
FROM hr."vwPunchReviewQueue"
WHERE "reviewTier" = 'ATTENTION';

-- Update cockpit flaggedRiskCount to match canonical ATTENTION queue (single source of truth).
CREATE OR REPLACE VIEW hr."vwFounderCockpit" AS
SELECT
    (SELECT COUNT(*)::INTEGER FROM hr."coreBranch" WHERE "isActive" = TRUE) AS "branchCount",
    (SELECT COUNT(*)::INTEGER FROM hr."coreEmployee" WHERE "isActive" = TRUE) AS "activeEmployeeCount",
    (SELECT COUNT(*)::INTEGER FROM hr."coreEmployee" WHERE "isActive" = TRUE AND "employeeCode" LIKE 'DEMO%') AS "syntheticEmployeeCount",
    (SELECT COUNT(*)::INTEGER FROM hr."corePunch" WHERE "punchSource" = 'MITA' AND "deviceEmployeeCode" NOT LIKE '900%') AS "rawMitaPunchCount",
    (SELECT COUNT(*)::INTEGER FROM hr."corePunch" WHERE "deviceEmployeeCode" LIKE '900%') AS "syntheticPunchCount",
    (SELECT COUNT(*)::INTEGER FROM hr."corePayrollFinal") AS "calculatedPayrollRows",
    (SELECT COUNT(*)::INTEGER FROM hr."vwPunchReviewQueue" WHERE "reviewTier" = 'ATTENTION') AS "flaggedRiskCount",
    (SELECT COUNT(*)::INTEGER FROM hr."corePayrollPeriod" WHERE "periodStatus" = 'OPEN') AS "openPeriodCount",
    (SELECT MAX("reportedDate") FROM hr."coreAgentHeartbeat") AS "latestHeartbeatDate",
    (SELECT "status" FROM hr."coreAgentHeartbeat" ORDER BY "reportedDate" DESC, "heartbeatId" DESC LIMIT 1) AS "latestHeartbeatStatus",
    NOW() AS "snapshotDate";

-- Upgrade fnProposePunchAdjustment: replace MAX("punchStatusFlag") with canonical reviewTier check!
--   * GOOD day WITHOUT evidenceRef -> reject (cannot silently alter a clean row).
--   * GOOD day WITH evidenceRef -> flag GOOD_ROW_DISPUTE & require FOUNDER approval.
--   * ESCALATION day -> flag ESCALATION_DAY & require FOUNDER approval.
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
    v_has_no_punch      BOOLEAN := FALSE;
    v_has_any_fraud_sig BOOLEAN := FALSE;
    v_has_med_high_sig  BOOLEAN := FALSE;
    v_day_tier          VARCHAR(20) := 'ATTENTION';
    v_delta_min      NUMERIC;
    v_close_gap      BOOLEAN := FALSE;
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

    SELECT e."employeeId", e."deviceEmployeeCode"
    INTO v_emp_id, v_dev_code
    FROM hr."coreEmployee" e
    WHERE e."employeeCode" = p_employee_code;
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

    PERFORM pg_advisory_xact_lock(hashtextextended(v_emp_id::TEXT || '|' || p_attendance_date::TEXT, 0));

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

    -- Keep FOUNDER review for SUPPRESS/RETIME on ANY fraud-signal day (incl. lone CO_PUNCH_PAIR) to prevent buddy-punch cover-up.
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
END $$;

-- Ownership & least-privilege grants
GRANT SELECT ON hr."vwPunchReviewQueue" TO hr_app;
ALTER VIEW hr."vwPunchReviewQueue" OWNER TO hr_owner;
ALTER VIEW hr."vwRiskQueue" OWNER TO hr_owner;
ALTER VIEW hr."vwFounderCockpit" OWNER TO hr_owner;
GRANT SELECT ON hr."vwPunchReviewQueue", hr."vwRiskQueue", hr."vwFounderCockpit" TO hr_app;
GRANT SELECT ON hr."vwPunchReviewQueue" TO hr_adjust_owner;
