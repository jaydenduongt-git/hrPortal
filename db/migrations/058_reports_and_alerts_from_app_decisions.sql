-- 058_reports_and_alerts_from_app_decisions.sql
-- Single Source of Truth (real-time PostgreSQL views, zero legacy corePayrollFinal dependency):
--   * Official reports (vwDailyAttendance, vwEmployeeSummary, vwBranchSummary,
--     vwPayrollPeriodSummary, vwFounderCockpit.calculatedPayrollRows)
--     read ONLY APPROVED rows from hr."coreAttendanceReviewDecision" enriched with hr."vwPrelimReview".
--   * Operational alerts (vwPunchReviewQueue, vwFraud30d, vwFounderCockpit.flaggedRiskCount)
--     read real-time from hr."vwPrelimReview" so HR sees unreviewed anomalies before approving.
-- Preserves 100% existing column names and types for all views.

CREATE OR REPLACE VIEW hr."vwDailyAttendance" AS
SELECT
    d."attendanceDate",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    d."shiftCode",
    COALESCE(pr."totalWorkingMin", 0)::INTEGER AS "totalWorkingMin",
    COALESCE(pr."dayMin", 0)::INTEGER AS "dayMin",
    COALESCE(pr."nightMin", 0)::INTEGER AS "nightMin",
    COALESCE(pr."otMin", 0)::INTEGER AS "otMin",
    COALESCE(pr."totalManDay", 0.00)::NUMERIC(10, 2) AS "totalManDay",
    COALESCE(pr."punchStatusFlag", 'OK'::character varying(50))::character varying(50) AS "punchStatusFlag",
    COALESCE(d."approvedDate", d."reviewedDate") AS "calculatedDate",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN t."startLocal"
        WHEN d."shiftCode"::text ~ '^PHAT_SINH_(AUTO_)?[0-9]{4}$'::text THEN to_timestamp(right(d."shiftCode"::text, 4), 'HH24MI'::text)::time without time zone
        ELSE NULL::time without time zone
    END AS "shiftStartLocal",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN t."startLocal" + make_interval(mins => t."durationMin")
        ELSE NULL::time without time zone
    END AS "shiftEndLocal",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN (EXTRACT(hour FROM t."startLocal")::integer * 60 + EXTRACT(minute FROM t."startLocal")::integer + t."durationMin") >= 1440
        ELSE false
    END AS "crossesMidnight",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN 'MASTER'::character varying(20)
        WHEN d."shiftCode"::text ~ '^PHAT_SINH_(AUTO_)?[0-9]{4}$'::text THEN 'INFERRED'::character varying(20)
        WHEN d."shiftCode"::text = 'AUTO_10H'::text THEN 'FIXED_10H'::character varying(20)
        ELSE 'UNKNOWN'::character varying(20)
    END AS "windowSource"
FROM hr."coreAttendanceReviewDecision" d
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = d."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN hr."vwPrelimReview" pr
    ON pr."employeeId" = d."employeeId"
   AND pr."attendanceDate" = d."attendanceDate"
   AND pr."shiftCode"::text = d."shiftCode"::text
LEFT JOIN LATERAL (
    SELECT st."shiftCode", st."startLocal", st."durationMin"
    FROM hr."coreShiftTemplate" st
    WHERE replace(upper(btrim(d."shiftCode"::text)), 'Đ'::text, 'D'::text)
        = replace(upper(btrim(st."shiftCode"::text)), 'Đ'::text, 'D'::text)
      AND st."effectiveStatus"::text = 'ACTIVE'::text
      AND st."effectivePeriod" @> d."attendanceDate"
    ORDER BY st."versionNo" DESC
    LIMIT 1
) t ON true
WHERE d."validToDate" IS NULL
  AND d.status::text = 'APPROVED'::text;

CREATE OR REPLACE VIEW hr."vwEmployeeSummary" AS
SELECT
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—'::character varying) AS "branchCode",
    COALESCE(e."deptName", '—'::text) AS "deptName",
    count(*)::integer AS "shiftCount",
    count(DISTINCT d."attendanceDate")::integer AS "workdayCount",
    COALESCE(sum(COALESCE(pr."totalWorkingMin", 0)), 0::bigint)::integer AS "totalWorkingMin",
    COALESCE(sum(COALESCE(pr."dayMin", 0)), 0::bigint)::integer AS "dayMin",
    COALESCE(sum(COALESCE(pr."nightMin", 0)), 0::bigint)::integer AS "nightMin",
    COALESCE(sum(COALESCE(pr."otMin", 0)), 0::bigint)::integer AS "otMin",
    round(COALESCE(sum(COALESCE(pr."totalManDay", 0.00)), 0::numeric), 2) AS "totalManDay",
    sum(
        CASE
            WHEN COALESCE(pr."punchStatusFlag", 'OK'::character varying)::text = ANY (ARRAY[
                'Excess Punches', 'No Punch', 'Missed Clock In', 'Missed Clock Out',
                'Missed Final Clock Out', 'Overlapping Shifts', '> 2 Shifts'
            ]::text[]) THEN 1
            ELSE 0
        END
    )::integer AS "exceptionCount",
    CASE
        WHEN e."employeeCode"::text ~~ 'DEMO%'::text THEN 'DEMO'::text
        ELSE 'PAYROLL'::text
    END AS "dataKind",
    max(COALESCE(d."approvedDate", d."reviewedDate")) AS "latestCalculatedDate"
FROM hr."coreAttendanceReviewDecision" d
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = d."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN hr."vwPrelimReview" pr
    ON pr."employeeId" = d."employeeId"
   AND pr."attendanceDate" = d."attendanceDate"
   AND pr."shiftCode"::text = d."shiftCode"::text
WHERE d."validToDate" IS NULL
  AND d.status::text = 'APPROVED'::text
GROUP BY
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—'::character varying),
    COALESCE(e."deptName", '—'::text),
    CASE WHEN e."employeeCode"::text ~~ 'DEMO%'::text THEN 'DEMO'::text ELSE 'PAYROLL'::text END;

CREATE OR REPLACE VIEW hr."vwBranchSummary" AS
SELECT
    COALESCE(b."branchCode", 'UNASSIGNED'::character varying) AS "branchCode",
    COALESCE(b."branchName", 'Chưa phân chi nhánh'::text) AS "branchName",
    count(DISTINCT d."employeeId")::integer AS "employeeCount",
    count(*)::integer AS "shiftCount",
    round(COALESCE(sum(COALESCE(pr."totalManDay", 0.00)), 0::numeric), 2) AS "totalManDay",
    round(COALESCE(sum(COALESCE(pr."totalWorkingMin", 0)), 0::bigint)::numeric / 60.0, 2) AS "workedHours",
    round(COALESCE(sum(COALESCE(pr."dayMin", 0)), 0::bigint)::numeric / 60.0, 2) AS "dayHours",
    round(COALESCE(sum(COALESCE(pr."nightMin", 0)), 0::bigint)::numeric / 60.0, 2) AS "nightHours",
    round(COALESCE(sum(COALESCE(pr."otMin", 0)), 0::bigint)::numeric / 60.0, 2) AS "otHours",
    sum(
        CASE
            WHEN COALESCE(pr."punchStatusFlag", 'OK'::character varying)::text = ANY (ARRAY[
                'Excess Punches', 'No Punch', 'Missed Clock In', 'Missed Clock Out',
                'Missed Final Clock Out', 'Overlapping Shifts', '> 2 Shifts'
            ]::text[]) THEN 1
            ELSE 0
        END
    )::integer AS "exceptionCount",
    max(COALESCE(d."approvedDate", d."reviewedDate")) AS "latestCalculatedDate"
FROM hr."coreAttendanceReviewDecision" d
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = d."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN hr."vwPrelimReview" pr
    ON pr."employeeId" = d."employeeId"
   AND pr."attendanceDate" = d."attendanceDate"
   AND pr."shiftCode"::text = d."shiftCode"::text
WHERE d."validToDate" IS NULL
  AND d.status::text = 'APPROVED'::text
  AND e."employeeCode"::text !~~ 'DEMO%'::text
GROUP BY
    COALESCE(b."branchCode", 'UNASSIGNED'::character varying),
    COALESCE(b."branchName", 'Chưa phân chi nhánh'::text);

CREATE OR REPLACE VIEW hr."vwPayrollPeriodSummary" AS
WITH pay_months AS (
    SELECT
        date_trunc('month'::text, d."attendanceDate"::timestamp with time zone)::date AS "periodMonth",
        count(*)::integer AS "rowCount",
        count(DISTINCT d."employeeId")::integer AS "employeeCount",
        COALESCE(sum(COALESCE(pr."totalWorkingMin", 0)), 0::bigint) AS "totalWorkingMin",
        COALESCE(sum(COALESCE(pr."otMin", 0)), 0::bigint) AS "totalOtMin",
        COALESCE(sum(COALESCE(pr."totalManDay", 0.00)), 0.00)::numeric(12, 2) AS "totalManDay"
    FROM hr."coreAttendanceReviewDecision" d
    LEFT JOIN hr."vwPrelimReview" pr
        ON pr."employeeId" = d."employeeId"
       AND pr."attendanceDate" = d."attendanceDate"
       AND pr."shiftCode"::text = d."shiftCode"::text
    WHERE d."validToDate" IS NULL
      AND d.status::text = 'APPROVED'::text
    GROUP BY date_trunc('month'::text, d."attendanceDate"::timestamp with time zone)::date
), corr_counts AS (
    SELECT
        c."periodMonth",
        count(*) FILTER (WHERE c.status::text = 'REQUESTED'::text)::integer AS "pendingCorrections",
        count(*) FILTER (WHERE c.status::text = 'APPROVED'::text)::integer AS "approvedCorrections"
    FROM hr."corePayrollCorrection" c
    GROUP BY c."periodMonth"
), all_months AS (
    SELECT pay_months."periodMonth" FROM pay_months
    UNION
    SELECT "corePayrollPeriod"."periodMonth" FROM hr."corePayrollPeriod"
)
SELECT
    m."periodMonth",
    COALESCE(pp."periodStatus", 'OPEN'::character varying)::character varying(20) AS "periodStatus",
    COALESCE(pp."lockVersion", 0) AS "lockVersion",
    pp."finalChecksum",
    pp."verifiedBy",
    pp."verifiedDate",
    pp."lockedBy",
    pp."lockedDate",
    COALESCE(pm."rowCount", 0) AS "rowCount",
    COALESCE(pm."employeeCount", 0) AS "employeeCount",
    COALESCE(pm."totalWorkingMin", 0::bigint) AS "totalWorkingMin",
    COALESCE(pm."totalOtMin", 0::bigint) AS "totalOtMin",
    COALESCE(pm."totalManDay", 0.00)::numeric(12, 2) AS "totalManDay",
    COALESCE(cc."pendingCorrections", 0) AS "pendingCorrections",
    COALESCE(cc."approvedCorrections", 0) AS "approvedCorrections"
FROM all_months m
LEFT JOIN hr."corePayrollPeriod" pp ON pp."periodMonth" = m."periodMonth"
LEFT JOIN pay_months pm ON pm."periodMonth" = m."periodMonth"
LEFT JOIN corr_counts cc ON cc."periodMonth" = m."periodMonth"
ORDER BY m."periodMonth" DESC;

CREATE OR REPLACE VIEW hr."vwFraud30d" AS
WITH anchor AS (
    SELECT max(pr."attendanceDate") AS "asOfDate"
    FROM hr."vwPrelimReview" pr
    WHERE pr."employeeCode"::text !~~ 'DEMO%'::text
), eligible30 AS (
    SELECT
        pr."employeeCode",
        pr."displayName",
        COALESCE(pr."branchCode", '—'::character varying) AS "branchCode",
        count(DISTINCT pr."attendanceDate")::integer AS "eligibleWorkdays30d"
    FROM hr."vwPrelimReview" pr
    CROSS JOIN anchor a_1
    WHERE pr."employeeCode"::text !~~ 'DEMO%'::text
      AND a_1."asOfDate" IS NOT NULL
      AND pr."attendanceDate" >= (a_1."asOfDate" - 29)
      AND pr."attendanceDate" <= a_1."asOfDate"
    GROUP BY pr."employeeCode", pr."displayName", COALESCE(pr."branchCode", '—'::character varying)
), risk30 AS (
    SELECT
        f."employeeCode",
        count(DISTINCT f."attendanceDate")::integer AS "flaggedDays30d",
        count(*)::integer AS "flaggedRows30d",
        sum(CASE WHEN f."riskTier" = 'HIGH'::text THEN 1 ELSE 0 END)::integer AS "highRows30d",
        sum(CASE WHEN f."riskClass" = 'FRAUD_REVIEW'::text THEN 1 ELSE 0 END)::integer AS "fraudReviewRows30d",
        sum(CASE WHEN f."riskClass" = 'ERROR'::text THEN 1 ELSE 0 END)::integer AS "errorRows30d",
        sum(f."estimatedBenefitMin")::integer AS "totalEstimatedBenefitMin30d",
        max(f."riskScore") AS "maxRiskScore30d"
    FROM hr."vwFraudSignals" f
    CROSS JOIN anchor a_1
    WHERE a_1."asOfDate" IS NOT NULL
      AND f."attendanceDate" >= (a_1."asOfDate" - 29)
      AND f."attendanceDate" <= a_1."asOfDate"
    GROUP BY f."employeeCode"
)
SELECT
    el."employeeCode",
    el."displayName",
    el."branchCode",
    a."asOfDate",
    el."eligibleWorkdays30d",
    r."flaggedDays30d",
    round(100.0 * r."flaggedDays30d"::numeric / NULLIF(el."eligibleWorkdays30d", 0)::numeric, 1) AS "flaggedDayPct30d",
    r."highRows30d",
    r."fraudReviewRows30d",
    r."errorRows30d",
    r."totalEstimatedBenefitMin30d",
    r."maxRiskScore30d",
    CASE
        WHEN r."highRows30d" >= 2 AND r."fraudReviewRows30d" >= 2 THEN 'P1_ESCALATE'::text
        WHEN r."flaggedDays30d" >= 3 AND (1.0 * r."flaggedDays30d"::numeric / NULLIF(el."eligibleWorkdays30d", 0)::numeric) >= 0.20 THEN 'P2_PATTERN'::text
        ELSE 'P3_ISOLATED'::text
    END AS "escalationTier30d"
FROM eligible30 el
CROSS JOIN anchor a
JOIN risk30 r ON r."employeeCode"::text = el."employeeCode"::text;

CREATE OR REPLACE VIEW hr."vwPunchReviewQueue" AS
WITH dayfraud AS (
    SELECT DISTINCT f."employeeCode", f."attendanceDate"
    FROM hr."vwFraudSignals" f
    WHERE f."riskTier" = ANY (ARRAY['MED'::text, 'HIGH'::text])
), pendingadj AS (
    SELECT DISTINCT a."employeeId", a."attendanceDate"
    FROM hr."corePunchAdjustment" a
    WHERE a."validToDate" IS NULL AND a."statusCode"::text = 'PROPOSED'::text
)
SELECT
    row_number() OVER (ORDER BY pr."attendanceDate" DESC, pr."employeeCode", pr."shiftCode")::bigint AS "riskRowId",
    pr."attendanceDate",
    pr."employeeCode",
    pr."displayName",
    pr."branchCode",
    pr."shiftCode",
    COALESCE(pr."totalWorkingMin", 0)::integer AS "totalWorkingMin",
    COALESCE(pr."punchStatusFlag", 'OK'::character varying(50))::character varying(50) AS "punchStatusFlag",
    CASE
        WHEN pr."employeeCode"::text ~~ 'DEMO%'::text THEN 'DEMO'::text
        ELSE 'PAYROLL'::text
    END AS "dataKind",
    CASE
        WHEN df."employeeCode" IS NOT NULL AND pr."needsAttention" THEN 'ATTENTION'::text
        WHEN df."employeeCode" IS NOT NULL THEN 'ESCALATION'::text
        WHEN pr."needsAttention" THEN 'ATTENTION'::text
        ELSE 'GOOD'::text
    END AS "reviewTier",
    CASE
        WHEN df."employeeCode" IS NOT NULL AND pr."needsAttention" THEN COALESCE(NULLIF(btrim(pr."punchStatusFlag"::text), ''::text), 'MIXED_DAY_EXCEPTION'::text)::character varying(50)
        WHEN df."employeeCode" IS NOT NULL THEN 'FRAUD_OR_POLICY_SIGNAL'::character varying
        WHEN pr."needsAttention" THEN COALESCE(NULLIF(btrim(pr."punchStatusFlag"::text), ''::text), 'NEEDS_REVIEW'::text)::character varying(50)
        ELSE 'CLEAN'::character varying
    END AS "reviewReason",
    pa."employeeId" IS NOT NULL AS "hasPendingAdjustment",
    COALESCE(per."periodStatus", 'UNKNOWN'::character varying)::text = ANY (ARRAY['OPEN'::character varying, 'REOPENED'::character varying]::text[]) AS "isPeriodOpen",
    now() AS "calculatedDate"
FROM hr."vwPrelimReview" pr
LEFT JOIN dayfraud df ON df."employeeCode"::text = pr."employeeCode"::text AND df."attendanceDate" = pr."attendanceDate"
LEFT JOIN pendingadj pa ON pa."employeeId" = pr."employeeId" AND pa."attendanceDate" = pr."attendanceDate"
LEFT JOIN hr."corePayrollPeriod" per ON per."periodMonth" = date_trunc('month'::text, pr."attendanceDate"::timestamp with time zone)::date
WHERE COALESCE(pr."decisionStatus", 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text;

CREATE OR REPLACE VIEW hr."vwFounderCockpit" AS
SELECT
    (SELECT count(*)::integer FROM hr."coreBranch" WHERE "isActive" = true) AS "branchCount",
    (SELECT count(*)::integer FROM hr."vwEmployeeCurrent" WHERE "isActive" = true) AS "activeEmployeeCount",
    (SELECT count(*)::integer FROM hr."vwEmployeeCurrent" WHERE "isActive" = true AND "employeeCode"::text ~~ 'DEMO%'::text) AS "syntheticEmployeeCount",
    (SELECT count(*)::integer FROM hr."corePunch" WHERE "punchSource"::text = 'MITA'::text AND "deviceEmployeeCode"::text !~~ '900%'::text) AS "rawMitaPunchCount",
    (SELECT count(*)::integer FROM hr."corePunch" WHERE "deviceEmployeeCode"::text ~~ '900%'::text) AS "syntheticPunchCount",
    (SELECT count(*)::integer FROM hr."coreAttendanceReviewDecision" WHERE "validToDate" IS NULL AND status::text = 'APPROVED'::text) AS "calculatedPayrollRows",
    (SELECT count(*)::integer FROM hr."vwPunchReviewQueue" WHERE "reviewTier" = 'ATTENTION'::text) AS "flaggedRiskCount",
    (SELECT count(*)::integer FROM hr."corePayrollPeriod" WHERE "periodStatus"::text = 'OPEN'::text) AS "openPeriodCount",
    (SELECT max("reportedDate") FROM hr."coreAgentHeartbeat") AS "latestHeartbeatDate",
    (SELECT status FROM hr."coreAgentHeartbeat" ORDER BY "reportedDate" DESC, "heartbeatId" DESC LIMIT 1) AS "latestHeartbeatStatus",
    now() AS "snapshotDate";
