-- 008_full_fraud_signals.sql
-- P2: Complete ALL 11/11 Fraud & Integrity Signals on PostgreSQL 18.6 (partialCoverage = FALSE).
-- Preserves 100% raw MITA evidence (zero mutation of hr."corePunch").
-- Adds the 5 previously unavailable signals:
--   6. MANUAL_OVERRIDE (+25): employee-day has an APPROVED virtual punch adjustment in corePunchAdjustment
--   7. ZERO_PAY_TRAP   (+30): rawPunchCount >= 2 AND paidMin = 0 AND flag <> 'No Punch' (not AUTO_10H)
--   8. LUNCH_BRIDGE    (+20): 2-shift day with rawPunchCount = 2 AND paidMin >= 660 AND rawSpanMin >= 660
--   9. OUT_CAP_PRESSURE(+15): raw lastRawDate exceeds scheduled shiftEnd by > 60 min (AS-OF shift template)
--  10. EARLY_SPIKE     (+15): raw firstRawDate precedes scheduled shiftStart by >= 45 min (AS-OF shift template)
-- Keeps existing 6 signals intact: TX_PUNCH_PADDING, DEBOUNCE_EDGE, DEVICE_VELOCITY, CO_PUNCH_PAIR, FIXED10H_THIN, BR002_EXCESS_OR_MISSING.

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
        BOOL_OR("prevPunchDate" IS NOT NULL AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 901 AND 1080) AS "hasDebounceEdge",
        BOOL_OR("prevPunchDate" IS NOT NULL AND "deviceName" IS NOT NULL AND "prevDeviceName" IS NOT NULL AND "deviceName" <> "prevDeviceName" AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 0 AND 300) AS "hasDeviceVelocity",
        BOOL_OR("prevPunchDate" IS NOT NULL AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 120 AND 1800) AS "hasShortExtraGap",
        BOOL_OR("isCoPunchPair") AS "hasCoPunchPair"
    FROM PunchOrdered
    GROUP BY "deviceEmployeeCode", "localDate"
),
ApprovedOverrides AS (
    SELECT DISTINCT "employeeId", "attendanceDate"
    FROM hr."corePunchAdjustment"
    WHERE "validToDate" IS NULL
      AND "statusCode" = 'APPROVED'
),
ShiftCounts AS (
    SELECT
        "employeeId",
        "attendanceDate",
        COUNT(*)::INTEGER AS "shiftCount",
        SUM("totalWorkingMin")::INTEGER AS "dayPaidMin"
    FROM hr."vwPayrollCurrent"
    GROUP BY "employeeId", "attendanceDate"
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
             AND e."deviceEmployeeCode" IS NOT NULL
             AND (COALESCE(r."rawPunchCount", 0) <= 1 OR COALESCE(r."rawSpanMin", 0) < 240)
            THEN 1 ELSE 0
        END AS "sigFixed10hThin",
        CASE
            WHEN p."punchStatusFlag" IN (
                'Excess Punches', 'Missed Clock In', 'Missed Clock Out',
                'Missed Final Clock Out', 'Overlapping Shifts', '> 2 Shifts'
            )
              OR (e."deviceEmployeeCode" IS NOT NULL AND COALESCE(r."rawPunchCount", 0) = 0 AND COALESCE(p."totalWorkingMin", 0) > 0)
            THEN 1 ELSE 0
        END AS "sigPunchError",
        -- New 5 signals (P2)
        CASE WHEN ao."employeeId" IS NOT NULL THEN 1 ELSE 0 END AS "sigManualOverride",
        CASE
            WHEN e."employeeCode" NOT IN ('PMK00018', 'PMK00062')
             AND COALESCE(r."rawPunchCount", 0) >= 2
             AND COALESCE(sc."dayPaidMin", 0) = 0
             AND COALESCE(p."punchStatusFlag", '') <> 'No Punch'
             AND p."payrollFinalId" IS NOT NULL
            THEN 1 ELSE 0
        END AS "sigZeroPayTrap",
        CASE
            WHEN COALESCE(sc."shiftCount", 0) = 2
             AND COALESCE(r."rawPunchCount", 0) = 2
             AND COALESCE(sc."dayPaidMin", 0) >= 660
             AND COALESCE(r."rawSpanMin", 0) >= 660
            THEN 1 ELSE 0
        END AS "sigLunchBridge",
        CASE
            WHEN st."startLocal" IS NOT NULL
             AND r."lastRawDate" IS NOT NULL
             AND r."lastRawDate" > (
                 ((p."attendanceDate"::TIMESTAMP + st."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh')
                 + MAKE_INTERVAL(mins => st."durationMin" + 60)
             )
            THEN 1 ELSE 0
        END AS "sigOutCapPressure",
        CASE
            WHEN st."startLocal" IS NOT NULL
             AND r."firstRawDate" IS NOT NULL
             AND r."firstRawDate" <= (
                 ((p."attendanceDate"::TIMESTAMP + st."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh')
                 - INTERVAL '45 minutes'
             )
            THEN 1 ELSE 0
        END AS "sigEarlySpike",
        r."firstRawDate",
        r."lastRawDate"
    FROM EmpDayRaw r
    JOIN hr."vwEmployeeCurrent" e ON e."deviceEmployeeCode" = r."deviceEmployeeCode"
    LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    FULL OUTER JOIN hr."vwPayrollCurrent" p
      ON p."employeeId" = e."employeeId"
     AND p."attendanceDate" = r."localDate"
    LEFT JOIN ShiftCounts sc
      ON sc."employeeId" = COALESCE(p."employeeId", e."employeeId")
     AND sc."attendanceDate" = COALESCE(p."attendanceDate", r."localDate")
    LEFT JOIN ApprovedOverrides ao
      ON ao."employeeId" = COALESCE(p."employeeId", e."employeeId")
     AND ao."attendanceDate" = COALESCE(p."attendanceDate", r."localDate")
    LEFT JOIN LATERAL (
        SELECT t."startLocal", t."durationMin"
        FROM hr."coreShiftTemplate" t
        WHERE p."shiftCode" IS NOT NULL
          AND REPLACE(UPPER(BTRIM(p."shiftCode")), 'Đ', 'D')
            = REPLACE(UPPER(BTRIM(t."shiftCode")), 'Đ', 'D')
          AND t."validPeriod" @> (p."attendanceDate"::TIMESTAMP + TIME '12:00:00') AT TIME ZONE 'Asia/Ho_Chi_Minh'
        ORDER BY t."versionNo" DESC
        LIMIT 1
    ) st ON TRUE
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
            + bs."sigManualOverride" * 25
            + bs."sigZeroPayTrap" * 30
            + bs."sigLunchBridge" * 20
            + bs."sigOutCapPressure" * 15
            + bs."sigEarlySpike" * 15
        )::INTEGER AS "riskScore",
        ARRAY_TO_STRING(
            ARRAY_REMOVE(ARRAY[
                CASE WHEN bs."sigTxPunchPadding" = 1 THEN 'TX_PUNCH_PADDING' END,
                CASE WHEN bs."sigDebounceEdge" = 1 THEN 'DEBOUNCE_EDGE' END,
                CASE WHEN bs."sigDeviceVelocity" = 1 THEN 'DEVICE_VELOCITY' END,
                CASE WHEN bs."sigCoPunchPair" = 1 THEN 'CO_PUNCH_PAIR' END,
                CASE WHEN bs."sigFixed10hThin" = 1 THEN 'FIXED10H_THIN' END,
                CASE WHEN bs."sigPunchError" = 1 THEN 'BR002_EXCESS_OR_MISSING' END,
                CASE WHEN bs."sigManualOverride" = 1 THEN 'MANUAL_OVERRIDE' END,
                CASE WHEN bs."sigZeroPayTrap" = 1 THEN 'ZERO_PAY_TRAP' END,
                CASE WHEN bs."sigLunchBridge" = 1 THEN 'LUNCH_BRIDGE' END,
                CASE WHEN bs."sigOutCapPressure" = 1 THEN 'OUT_CAP_PRESSURE' END,
                CASE WHEN bs."sigEarlySpike" = 1 THEN 'EARLY_SPIKE' END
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
        WHEN (s."sigTxPunchPadding" + s."sigDebounceEdge" + s."sigDeviceVelocity" + s."sigCoPunchPair" + s."sigManualOverride" + s."sigLunchBridge") > 0
            THEN 'FRAUD_REVIEW'
        WHEN (s."sigFixed10hThin" + s."sigOutCapPressure" + s."sigEarlySpike") > 0
            THEN 'POLICY_REVIEW'
        WHEN (s."sigPunchError" + s."sigZeroPayTrap") > 0
            THEN 'ERROR'
        ELSE 'CLEAN'
    END AS "riskClass",
    s."signalCodes",
    s."firstRawDate",
    s."lastRawDate",
    FALSE AS "partialCoverage"
FROM Scored s
WHERE s."riskScore" > 0;

ALTER VIEW hr."vwFraudSignals" OWNER TO hr_owner;
GRANT SELECT ON hr."vwFraudSignals" TO hr_app;
