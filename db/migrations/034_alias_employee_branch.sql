-- 034_alias_employee_branch.sql
-- Appends "employeeBranchCode" (employee's home branch CN1..CN4 from hr."coreEmployee"."branchId")
-- to hr."vwEmployeeAliases" so /aliases displays each employee's actual branch instead of "Toàn CT".
-- Preserves all existing column names, types, and order. Safe to apply 2x idempotently.

CREATE OR REPLACE VIEW hr."vwEmployeeAliases" AS
SELECT
    a."aliasId",
    a."employeeId",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    a."aliasRaw",
    a."aliasKey",
    lower(a."effectivePeriod") AS "effectiveFrom",
    COALESCE(upper(a."effectivePeriod") - 1, DATE '9999-12-31') AS "effectiveTo",
    a."aliasSource",
    a."confirmedBy",
    a."confirmedDate",
    a."isPreferredDisplay",
    COALESCE(NULLIF(BTRIM(a."deptName"), ''), e."deptName") AS "deptName",
    (a."effectivePeriod" @> CURRENT_DATE) AS "isActiveToday",
    eb."branchCode" AS "employeeBranchCode"
FROM hr."coreEmployeeAlias" a
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = a."branchId"
LEFT JOIN hr."coreBranch" eb ON eb."branchId" = e."branchId"
ORDER BY e."employeeCode" ASC, a."isPreferredDisplay" DESC, a."aliasRaw" ASC;

ALTER VIEW hr."vwEmployeeAliases" OWNER TO hr_owner;
GRANT SELECT ON hr."vwEmployeeAliases" TO hr_app;
