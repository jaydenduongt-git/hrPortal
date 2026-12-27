-- 012_shift_effective_date_bitemporal.sql
-- True bitemporal shift templates on hr."coreShiftTemplate" (PostgreSQL 18):
--   * validPeriod (TSTZRANGE)   = SYSTEM recorded time (when sync learned about the change)
--   * effectivePeriod (DATERANGE) = BUSINESS effective date range (when the shift hours apply)
--   * effectiveStatus           = 'ACTIVE' | 'PENDING_EFFECTIVE_DATE' | 'SUPERSEDED'
-- Zero *Hist tables; zero deletes; safe to apply 2x idempotently.

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 1. Add business effective-date columns
ALTER TABLE hr."coreShiftTemplate"
    ADD COLUMN IF NOT EXISTS "effectivePeriod" DATERANGE,
    ADD COLUMN IF NOT EXISTS "effectiveStatus" VARCHAR(30) NOT NULL DEFAULT 'ACTIVE',
    ADD COLUMN IF NOT EXISTS "confirmedBy"     VARCHAR(120),
    ADD COLUMN IF NOT EXISTS "confirmedDate"   TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ckShiftTemplateEffectiveStatus'
    ) THEN
        ALTER TABLE hr."coreShiftTemplate"
            ADD CONSTRAINT "ckShiftTemplateEffectiveStatus"
            CHECK ("effectiveStatus" IN ('ACTIVE', 'PENDING_EFFECTIVE_DATE', 'SUPERSEDED'));
    END IF;
END $$;

-- 2. One-time idempotent backfill for pre-012 rows (guard disabled strictly inside DDL step)
ALTER TABLE hr."coreShiftTemplate" DISABLE TRIGGER "trShiftTemplateScd2Update";

UPDATE hr."coreShiftTemplate"
SET "effectiveFrom"   = DATE '2026-01-01',
    "effectiveTo"     = NULL,
    "effectivePeriod" = daterange(DATE '2026-01-01', NULL, '[)'),
    "effectiveStatus" = 'ACTIVE'
WHERE "effectivePeriod" IS NULL
  AND upper_inf("validPeriod")
  AND "effectiveStatus" = 'ACTIVE';

UPDATE hr."coreShiftTemplate"
SET "effectiveStatus" = 'SUPERSEDED',
    "effectivePeriod" = NULL
WHERE NOT upper_inf("validPeriod")
  AND "effectiveStatus" = 'ACTIVE';

ALTER TABLE hr."coreShiftTemplate" ENABLE TRIGGER "trShiftTemplateScd2Update";

-- 3. Enforce non-overlapping business effective dates per shiftCode for ACTIVE rows
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'exShiftTemplateEffectivePeriod'
    ) THEN
        ALTER TABLE hr."coreShiftTemplate"
            ADD CONSTRAINT "exShiftTemplateEffectivePeriod"
            EXCLUDE USING gist (
                "shiftCode" WITH =,
                "effectivePeriod" WITH &&
            )
            WHERE ("effectiveStatus" = 'ACTIVE' AND "effectivePeriod" IS NOT NULL);
    END IF;
END $$;

-- 4. Updated immutability trigger: keep business payload frozen, allow closing validPeriod
--    OR activating/closing business effective dates via fnConfirmShiftEffectiveDate.
CREATE OR REPLACE FUNCTION hr."fnGuardShiftTemplateScd2Update"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF (OLD."templateId", OLD."shiftCode", OLD."startLocal", OLD."durationMin",
        OLD."expectedPunches", OLD."isNightEligible", OLD."versionNo",
        OLD."rowHash", OLD."changeType", lower(OLD."validPeriod"), OLD."syncRunId")
       IS DISTINCT FROM
       (NEW."templateId", NEW."shiftCode", NEW."startLocal", NEW."durationMin",
        NEW."expectedPunches", NEW."isNightEligible", NEW."versionNo",
        NEW."rowHash", NEW."changeType", lower(NEW."validPeriod"), NEW."syncRunId") THEN
        RAISE EXCEPTION 'SCD2 immutable columns on coreShiftTemplate cannot be modified.'
            USING ERRCODE = '42501';
    END IF;

    -- Already system-closed rows cannot be reopened or mutated
    IF NOT upper_inf(OLD."validPeriod") AND upper_inf(NEW."validPeriod") THEN
        RAISE EXCEPTION 'Cannot reopen closed validPeriod on templateId=%.', OLD."templateId"
            USING ERRCODE = '42501';
    END IF;

    -- Require non-null effectivePeriod when ACTIVE
    IF NEW."effectiveStatus" = 'ACTIVE' AND NEW."effectivePeriod" IS NULL THEN
        RAISE EXCEPTION 'ACTIVE shift templateId=% must have non-null effectivePeriod.', NEW."templateId"
            USING ERRCODE = '22023';
    END IF;

    RETURN NEW;
END $$;

-- 5. SECURITY DEFINER RPC for HR/Founder to confirm business effective date of a pending shift change
CREATE OR REPLACE FUNCTION hr."fnConfirmShiftEffectiveDate"(
    p_template_id    INTEGER,
    p_effective_from DATE,
    p_actor_email    VARCHAR,
    p_actor_role     VARCHAR
)
RETURNS TABLE (
    "templateId"      INTEGER,
    "shiftCode"       VARCHAR,
    "effectiveFrom"   DATE,
    "effectiveStatus" VARCHAR,
    "closedTemplateId" INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role       VARCHAR(30);
    v_email      VARCHAR(120);
    v_target     RECORD;
    v_prev       RECORD;
    v_period_st  VARCHAR(20);
    v_now        TIMESTAMPTZ;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));

    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % is not permitted to confirm shift effective dates.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' OR p_effective_from IS NULL THEN
        RAISE EXCEPTION 'Actor email and effectiveFrom date are required.'
            USING ERRCODE = '22023';
    END IF;

    -- Fail closed if effective date falls in a LOCKED payroll period
    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_effective_from)::DATE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Cannot activate shift change inside LOCKED payroll period %.',
            DATE_TRUNC('month', p_effective_from)::DATE
            USING ERRCODE = '55000';
    END IF;

    SELECT * INTO v_target
    FROM hr."coreShiftTemplate" t
    WHERE t."templateId" = p_template_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Shift templateId=% not found.', p_template_id
            USING ERRCODE = 'P0002';
    END IF;
    IF v_target."effectiveStatus" <> 'PENDING_EFFECTIVE_DATE' THEN
        RAISE EXCEPTION 'Shift templateId=% is % (expected PENDING_EFFECTIVE_DATE).',
            p_template_id, v_target."effectiveStatus"
            USING ERRCODE = '55000';
    END IF;

    v_now := clock_timestamp();

    -- Close the currently ACTIVE version whose effectivePeriod covers p_effective_from
    SELECT * INTO v_prev
    FROM hr."coreShiftTemplate" t
    WHERE t."shiftCode" = v_target."shiftCode"
      AND t."effectiveStatus" = 'ACTIVE'
      AND t."effectivePeriod" @> p_effective_from
    FOR UPDATE;

    IF FOUND THEN
        IF p_effective_from <= lower(v_prev."effectivePeriod") THEN
            RAISE EXCEPTION 'effectiveFrom % must be strictly after existing version start %.',
                p_effective_from, lower(v_prev."effectivePeriod")
                USING ERRCODE = '22023';
        END IF;
        UPDATE hr."coreShiftTemplate" AS st
        SET "effectiveTo"     = p_effective_from,
            "effectivePeriod" = daterange(lower(v_prev."effectivePeriod"), p_effective_from, '[)')
        WHERE st."templateId" = v_prev."templateId";
    END IF;

    UPDATE hr."coreShiftTemplate" AS st
    SET "effectiveFrom"   = p_effective_from,
        "effectiveTo"     = NULL,
        "effectivePeriod" = daterange(p_effective_from, NULL, '[)'),
        "effectiveStatus" = 'ACTIVE',
        "confirmedBy"     = v_email,
        "confirmedDate"   = v_now
    WHERE st."templateId" = p_template_id;

    RETURN QUERY SELECT
        v_target."templateId",
        v_target."shiftCode",
        p_effective_from,
        'ACTIVE'::VARCHAR,
        CASE WHEN v_prev."templateId" IS NOT NULL THEN v_prev."templateId" ELSE NULL END;
END $$;

-- 6. Read-only view listing shift effective-date history & pending confirmations
--    Stores unbounded effectivePeriod internally; displays inclusive 9999-12-31 for BI/Excel/UI.
CREATE OR REPLACE VIEW hr."vwShiftEffectiveHistory" AS
SELECT
    "templateId",
    "shiftCode",
    "startLocal",
    "durationMin",
    "expectedPunches",
    "isNightEligible",
    "effectiveFrom",
    CASE
        WHEN "effectiveStatus" = 'ACTIVE' THEN COALESCE(upper("effectivePeriod") - 1, DATE '9999-12-31')
        ELSE "effectiveTo"
    END AS "effectiveTo",
    "effectivePeriod",
    "effectiveStatus",
    "versionNo",
    "changeType",
    "confirmedBy",
    "confirmedDate",
    lower("validPeriod") AS "recordedFromDate",
    upper("validPeriod") AS "recordedToDate"
FROM hr."coreShiftTemplate"
ORDER BY "shiftCode" ASC, "versionNo" DESC;

-- 7. Update vwDailyAttendance to resolve shift hours by BUSINESS effectivePeriod @> attendanceDate
CREATE OR REPLACE VIEW hr."vwDailyAttendance" AS
SELECT
    p."attendanceDate",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    p."shiftCode",
    p."totalWorkingMin",
    p."dayMin",
    p."nightMin",
    p."otMin",
    p."totalManDay",
    p."punchStatusFlag",
    p."calculatedDate",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN t."startLocal"
        WHEN p."shiftCode" ~ '^PHAT_SINH_(AUTO_)?[0-9]{4}$'
            THEN TO_TIMESTAMP(RIGHT(p."shiftCode", 4), 'HH24MI')::TIME
        ELSE NULL::TIME
    END AS "shiftStartLocal",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN (t."startLocal" + MAKE_INTERVAL(mins => t."durationMin"))::TIME
        ELSE NULL::TIME
    END AS "shiftEndLocal",
    CASE
        WHEN t."shiftCode" IS NOT NULL
            THEN (EXTRACT(HOUR FROM t."startLocal")::INTEGER * 60 + EXTRACT(MINUTE FROM t."startLocal")::INTEGER + t."durationMin") >= 1440
        ELSE FALSE
    END AS "crossesMidnight",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN 'MASTER'::VARCHAR(20)
        WHEN p."shiftCode" ~ '^PHAT_SINH_(AUTO_)?[0-9]{4}$' THEN 'INFERRED'::VARCHAR(20)
        WHEN p."shiftCode" = 'AUTO_10H' THEN 'FIXED_10H'::VARCHAR(20)
        ELSE 'UNKNOWN'::VARCHAR(20)
    END AS "windowSource"
FROM hr."vwPayrollCurrent" p
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = p."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN LATERAL (
    SELECT st."shiftCode", st."startLocal", st."durationMin"
    FROM hr."coreShiftTemplate" st
    WHERE REPLACE(UPPER(BTRIM(p."shiftCode")), 'Đ', 'D')
        = REPLACE(UPPER(BTRIM(st."shiftCode")), 'Đ', 'D')
      AND st."effectiveStatus" = 'ACTIVE'
      AND st."effectivePeriod" @> p."attendanceDate"
    ORDER BY st."versionNo" DESC
    LIMIT 1
) t ON TRUE;

-- 8. Update vwFraudSignals to also use BUSINESS effectivePeriod @> attendanceDate (fail-closed)
DO $$
DECLARE
    v_def TEXT;
    v_new CONSTANT TEXT := 't."effectiveStatus" = ''ACTIVE'' AND t."effectivePeriod" @> p."attendanceDate"';
BEGIN
    SELECT pg_get_viewdef('hr."vwFraudSignals"'::regclass, true) INTO v_def;
    IF POSITION('effectivePeriod' IN v_def) = 0 THEN
        v_def := regexp_replace(
            v_def,
            't\."validPeriod"\s*@>\s*\(\(p\."attendanceDate"[^)]*\)\s*AT TIME ZONE ''Asia/Ho_Chi_Minh''(?:::text)?\)',
            v_new
        );
        IF POSITION('effectivePeriod' IN v_def) = 0 THEN
            RAISE EXCEPTION 'Failed to rewrite vwFraudSignals shift join to effectivePeriod.';
        END IF;
        EXECUTE 'CREATE OR REPLACE VIEW hr."vwFraudSignals" AS ' || v_def;
    END IF;
END $$;

-- 9. Grants & ownership
GRANT SELECT ON hr."coreShiftTemplate" TO hr_owner;
ALTER VIEW hr."vwShiftEffectiveHistory" OWNER TO hr_owner;
GRANT SELECT ON hr."vwShiftEffectiveHistory" TO hr_app;

GRANT SELECT, UPDATE ON hr."coreShiftTemplate" TO hr_adjust_owner;
GRANT SELECT ON hr."corePayrollPeriod" TO hr_adjust_owner;
ALTER FUNCTION hr."fnConfirmShiftEffectiveDate"(INTEGER, DATE, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnConfirmShiftEffectiveDate"(INTEGER, DATE, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnConfirmShiftEffectiveDate"(INTEGER, DATE, VARCHAR, VARCHAR) TO hr_portal_rw;
