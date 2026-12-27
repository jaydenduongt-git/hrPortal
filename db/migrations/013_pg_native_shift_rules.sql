-- 013_pg_native_shift_rules.sql
-- Slice 2A: PostgreSQL owns shift punch rules (expectedPunches) natively on hr."coreShiftTemplate".
-- Retires runtime dependency on legacy MITACOSQL dbo.tbl_ShiftPunchRules.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Track rule ownership so MITA sync can NEVER overwrite PG-owned rules
ALTER TABLE hr."coreShiftTemplate"
    ADD COLUMN IF NOT EXISTS "ruleOwner" VARCHAR(20) NOT NULL DEFAULT 'MITA_SEED';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ckShiftTemplateRuleOwner'
    ) THEN
        ALTER TABLE hr."coreShiftTemplate"
            ADD CONSTRAINT "ckShiftTemplateRuleOwner"
            CHECK ("ruleOwner" IN ('MITA_SEED', 'PG_NATIVE'));
    END IF;
END $$;

-- 2. Seed missing Dec 2026 shift templates as PG_NATIVE (zero deletes, idempotent)
INSERT INTO hr."coreShiftTemplate" (
    "shiftCode", "startLocal", "durationMin", "expectedPunches", "isNightEligible",
    "effectiveFrom", "effectiveTo", "effectivePeriod", "effectiveStatus", "isCurrent",
    "versionNo", "rowHash", "changeType", "validPeriod", "ruleOwner",
    "confirmedBy", "confirmedDate"
)
SELECT
    v.shift_code,
    v.start_local,
    v.duration_min,
    v.expected_punches,
    v.is_night,
    DATE '2026-01-01',
    NULL,
    daterange(DATE '2026-01-01', NULL, '[)'),
    'ACTIVE',
    TRUE,
    1,
    ENCODE(
        DIGEST(
            CONCAT_WS('|', v.shift_code, v.start_local::TEXT, v.duration_min::TEXT, v.expected_punches::TEXT, v.is_night::TEXT),
            'sha256'
        ),
        'hex'
    ),
    'BASELINE',
    tstzrange(TIMESTAMPTZ '2026-01-01 00:00:00+07', NULL, '[)'),
    'PG_NATIVE',
    'migration-013@pmk',
    clock_timestamp()
FROM (VALUES
    ('AUTO_10H',            TIME '08:00:00', 600, 2, FALSE),
    ('PHAT_SINH_1300',      TIME '13:00:00', 240, 4, FALSE),
    ('PHAT_SINH_AUTO_1400', TIME '14:00:00', 180, 2, FALSE),
    ('PHAT_SINH_AUTO_1800', TIME '18:00:00',  90, 2, FALSE),
    ('PHAT_SINH_AUTO_1859', TIME '18:59:00', 183, 2, FALSE),
    ('PHAT_SINH_AUTO_1900', TIME '19:00:00', 180, 2, FALSE),
    ('PHAT_SINH_AUTO_2000', TIME '20:00:00', 121, 2, FALSE)
) AS v(shift_code, start_local, duration_min, expected_punches, is_night)
WHERE NOT EXISTS (
    SELECT 1 FROM hr."coreShiftTemplate" t
    WHERE t."shiftCode" = v.shift_code
);

-- 3. SECURITY DEFINER RPC to edit expectedPunches natively in PG with bitemporal SCD2 history
CREATE OR REPLACE FUNCTION hr."fnUpdateShiftPunchRule"(
    p_shift_code       VARCHAR,
    p_expected_punches INTEGER,
    p_effective_from   DATE,
    p_actor_email      VARCHAR,
    p_actor_role       VARCHAR
)
RETURNS TABLE (
    "templateId"      INTEGER,
    "shiftCode"       VARCHAR,
    "expectedPunches" INTEGER,
    "effectiveFrom"   DATE,
    "ruleOwner"       VARCHAR,
    "versionNo"       INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30);
    v_email     VARCHAR(120);
    v_code      VARCHAR(50);
    v_cur       RECORD;
    v_period_st VARCHAR(20);
    v_now       TIMESTAMPTZ;
    v_new_ver   INTEGER;
    v_new_hash  CHAR(64);
    v_new_id    INTEGER;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    v_code := TRIM(COALESCE(p_shift_code, ''));

    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % is not permitted to update shift punch rules.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' OR v_code = '' OR p_effective_from IS NULL THEN
        RAISE EXCEPTION 'shiftCode, effectiveFrom, and actorEmail are required.'
            USING ERRCODE = '22023';
    END IF;
    IF p_expected_punches NOT IN (2, 4) THEN
        RAISE EXCEPTION 'expectedPunches must be 2 or 4 (got %).', p_expected_punches
            USING ERRCODE = '22023';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_effective_from)::DATE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Cannot change shift punch rule inside LOCKED payroll period %.',
            DATE_TRUNC('month', p_effective_from)::DATE
            USING ERRCODE = '55000';
    END IF;

    SELECT * INTO v_cur
    FROM hr."coreShiftTemplate" t
    WHERE t."shiftCode" = v_code
      AND upper_inf(t."validPeriod")
      AND t."effectiveStatus" = 'ACTIVE'
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Active shiftCode=% not found in coreShiftTemplate.', v_code
            USING ERRCODE = 'P0002';
    END IF;
    IF p_effective_from <= lower(v_cur."effectivePeriod") THEN
        RAISE EXCEPTION 'effectiveFrom % must be strictly after current start %.',
            p_effective_from, lower(v_cur."effectivePeriod")
            USING ERRCODE = '22023';
    END IF;

    v_now := clock_timestamp();
    v_new_ver := v_cur."versionNo" + 1;
    v_new_hash := ENCODE(
        pg_catalog.sha256(
            pg_catalog.convert_to(
                CONCAT_WS('|', v_cur."shiftCode", v_cur."startLocal"::TEXT, v_cur."durationMin"::TEXT, p_expected_punches::TEXT, v_cur."isNightEligible"::TEXT),
                'UTF8'
            )
        ),
        'hex'
    );

    -- Close previous version's system validPeriod AND business effectivePeriod
    UPDATE hr."coreShiftTemplate" AS st
    SET "validPeriod"     = tstzrange(lower(st."validPeriod"), GREATEST(v_now, lower(st."validPeriod") + INTERVAL '1 microsecond'), '[)'),
        "effectiveTo"     = p_effective_from,
        "effectivePeriod" = daterange(lower(st."effectivePeriod"), p_effective_from, '[)'),
        "isCurrent"       = FALSE
    WHERE st."templateId" = v_cur."templateId";

    INSERT INTO hr."coreShiftTemplate" (
        "shiftCode", "startLocal", "durationMin", "expectedPunches", "isNightEligible",
        "effectiveFrom", "effectiveTo", "effectivePeriod", "effectiveStatus", "isCurrent",
        "versionNo", "rowHash", "changeType", "validPeriod", "ruleOwner",
        "confirmedBy", "confirmedDate"
    )
    VALUES (
        v_cur."shiftCode", v_cur."startLocal", v_cur."durationMin", p_expected_punches, v_cur."isNightEligible",
        p_effective_from, NULL, daterange(p_effective_from, NULL, '[)'), 'ACTIVE', TRUE,
        v_new_ver, v_new_hash, 'UPDATE',
        tstzrange(GREATEST(v_now, lower(v_cur."validPeriod") + INTERVAL '1 microsecond'), NULL, '[)'),
        'PG_NATIVE', v_email, v_now
    )
    RETURNING hr."coreShiftTemplate"."templateId" INTO v_new_id;

    RETURN QUERY SELECT
        v_new_id,
        v_cur."shiftCode",
        p_expected_punches,
        p_effective_from,
        'PG_NATIVE'::VARCHAR,
        v_new_ver;
END $$;

-- 4. Update vwShiftEffectiveHistory to expose ruleOwner (displays 9999-12-31 for open ACTIVE rows)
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
    upper("validPeriod") AS "recordedToDate",
    "ruleOwner"
FROM hr."coreShiftTemplate"
ORDER BY "shiftCode" ASC, "versionNo" DESC;

-- 5. Ownership & least-privilege grants
ALTER VIEW hr."vwShiftEffectiveHistory" OWNER TO hr_owner;
GRANT SELECT ON hr."vwShiftEffectiveHistory" TO hr_app;

GRANT SELECT, INSERT, UPDATE ON hr."coreShiftTemplate" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreShiftTemplate_templateId_seq" TO hr_adjust_owner;
ALTER FUNCTION hr."fnUpdateShiftPunchRule"(VARCHAR, INTEGER, DATE, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnUpdateShiftPunchRule"(VARCHAR, INTEGER, DATE, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnUpdateShiftPunchRule"(VARCHAR, INTEGER, DATE, VARCHAR, VARCHAR) TO hr_portal_rw;
