-- 039_employee_fullname_vi_and_views.sql
-- Adds "fullNameVi" TEXT to hr."coreEmployeeAlias" and resolves both displayName
-- (= Sheet employeeName with Vietnamese accents) and nickName (= Sheet employeeNickName)
-- in ONE single source of truth: hr."vwEmployeeCurrent".
-- Keeps hr."coreEmployee" MITA SCD2 sync untouched so "Update from MITA" NEVER overwrites
-- Vietnamese names or nicknames.
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

ALTER TABLE hr."coreEmployeeAlias"
    ADD COLUMN IF NOT EXISTS "fullNameVi" TEXT;

CREATE OR REPLACE VIEW hr."vwEmployeeCurrent" AS
SELECT
    e."employeeId",
    e."employeeCode",
    e."deviceEmployeeCode",
    COALESCE(NULLIF(BTRIM(pref."fullNameVi"), ''), e."displayName")::text AS "displayName",
    COALESCE(NULLIF(BTRIM(pref."aliasRaw"), ''), e."nickName")::text AS "nickName",
    e."branchId",
    e."deptName",
    e."title",
    e."hireDate",
    e."isActive",
    e."createdDate",
    e."updatedDate",
    e."employeeVersionId",
    e."versionNo",
    e."rowHash",
    e."changeType",
    e."validPeriod",
    e."isCurrent",
    e."syncRunId"
FROM hr."coreEmployee" e
LEFT JOIN LATERAL (
    SELECT al."fullNameVi", al."aliasRaw"
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = e."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = TRUE
      AND al."effectivePeriod" @> CURRENT_DATE
    ORDER BY al."aliasId" DESC
    LIMIT 1
) pref ON TRUE
WHERE e."isCurrent" = TRUE;
