-- 023_rotation_pattern_options.sql
-- Read-only safe view listing seeded Nguyên Tắc rotation patterns for the /lich generator dropdown.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

CREATE OR REPLACE VIEW hr."vwRotationPatternOptions" AS
SELECT
    p."patternCode",
    b."branchCode",
    p."deptCode",
    MAX(p."groupSize")::INTEGER AS "groupSize",
    MAX(p."cycleWeeks")::INTEGER AS "cycleWeeks",
    MIN(lower(p."effectivePeriod")) AS "effectiveFrom",
    COUNT(DISTINCT (p."cycleWeek", p."isoDow", p."slotNo"))::INTEGER AS "ruleCount"
FROM hr."coreRotationPattern" p
JOIN hr."coreBranch" b ON b."branchId" = p."branchId"
WHERE p."effectivePeriod" @> (timezone('Asia/Ho_Chi_Minh', now()))::DATE
   OR upper_inf(p."effectivePeriod")
GROUP BY p."patternCode", b."branchCode", p."deptCode"
ORDER BY b."branchCode" ASC, p."patternCode" ASC;

GRANT SELECT ON hr."coreRotationPattern", hr."coreBranch" TO hr_owner;
ALTER VIEW hr."vwRotationPatternOptions" OWNER TO hr_owner;
GRANT SELECT ON hr."vwRotationPatternOptions" TO hr_app;
