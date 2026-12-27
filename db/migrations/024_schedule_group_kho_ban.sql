-- 024_schedule_group_kho_ban.sql
-- Split /lich into two operational schedule groups: KHO_HANG (warehouse) and BAN_HANG (sales/cashier).
-- Keeps ONE shared hr."coreSchedVersion" per (branchId, periodStart) so uxCoreSchedPublished and
-- coreScheduleDayLock remain consistent across both groups.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Add scheduleGroup classification column to hr."coreBranchShift"
ALTER TABLE hr."coreBranchShift"
    ADD COLUMN IF NOT EXISTS "scheduleGroup" VARCHAR(20) NOT NULL DEFAULT 'KHO_HANG';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_class r ON r.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE n.nspname = 'hr'
          AND r.relname = 'coreBranchShift'
          AND c.conname = 'chkCoreBranchShiftScheduleGroup'
    ) THEN
        ALTER TABLE hr."coreBranchShift"
            ADD CONSTRAINT "chkCoreBranchShiftScheduleGroup"
            CHECK ("scheduleGroup" IN ('KHO_HANG', 'BAN_HANG'));
    END IF;
END $$;

-- 2. Backfill canonical groups (XLDH / TN -> BAN_HANG, all others -> KHO_HANG)
UPDATE hr."coreBranchShift"
SET "scheduleGroup" = CASE
    WHEN hr."fnShiftKey"("shiftCode"::text) ~ '_(XLDH|TN)_' THEN 'BAN_HANG'
    ELSE 'KHO_HANG'
END
WHERE "scheduleGroup" IS DISTINCT FROM CASE
    WHEN hr."fnShiftKey"("shiftCode"::text) ~ '_(XLDH|TN)_' THEN 'BAN_HANG'
    ELSE 'KHO_HANG'
END;

-- 3. Append scheduleGroup to hr."vwBranchShiftOptions"
CREATE OR REPLACE VIEW hr."vwBranchShiftOptions" AS
SELECT
    bs."branchShiftId",
    bs."branchId",
    b."branchCode",
    t."templateId",
    bs."shiftCode",
    t."shiftCode" AS "templateShiftCode",
    bs."shiftKey",
    t."startLocal",
    t."startLocal" + make_interval(mins => t."durationMin") AS "endLocal",
    t."durationMin",
    bs."deptName",
    bs."positionCode",
    bs."shiftLabel",
    bs."meaningNote",
    bs."breakMin",
    bs."paidHours",
    t."ruleOwner",
    bs."scheduleGroup"
FROM hr."coreBranchShift" bs
JOIN hr."coreBranch" b ON b."branchId" = bs."branchId"
JOIN LATERAL (
    SELECT
        st."templateId",
        st."shiftCode",
        st."startLocal",
        st."durationMin",
        st."ruleOwner"
    FROM hr."coreShiftTemplate" st
    WHERE hr."fnShiftKey"(st."shiftCode"::text) = bs."shiftKey"
      AND st."effectiveStatus"::text = 'ACTIVE'::text
      AND st."effectivePeriod" IS NOT NULL
      AND upper_inf(st."validPeriod")
    ORDER BY st."versionNo" DESC
    LIMIT 1
) t ON true
WHERE upper_inf(bs."validPeriod")
ORDER BY b."branchCode", t."startLocal", bs."shiftCode";

-- 4. Append scheduleGroup to hr."vwScheduleMatrix"
CREATE OR REPLACE VIEW hr."vwScheduleMatrix" AS
SELECT
    a."assignmentId",
    a."versionId",
    v.status AS "versionStatus",
    v."periodStart",
    a."attendanceDate",
    b."branchCode",
    t."shiftCode",
    t."startLocal" AS "shiftStartLocal",
    t."startLocal" + make_interval(mins => t."durationMin") AS "shiftEndLocal",
    a."employeeId",
    e."employeeCode",
    e."displayName",
    a.origin,
    a."approvedBy",
    a."approvedDate",
    a."templateId",
    hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
    a."cellSuffix",
    a."cellSuffix" IS NOT NULL AS "hasCellSuffix",
    CASE
        WHEN a."cellSuffix" IS NOT NULL THEN (hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) || ' '::text) || a."cellSuffix"::text
        ELSE hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text)
    END AS "cellLabel",
    v."horizonDays",
    COALESCE(au."actionCode"::text = 'ADD'::text, false) AS "wasAdded",
    COALESCE(au."actionCode"::text = 'REASSIGN'::text, false) AS "wasReassigned",
    COALESCE(
        bs."scheduleGroup",
        CASE WHEN hr."fnShiftKey"(t."shiftCode"::text) ~ '_(XLDH|TN)_' THEN 'BAN_HANG' ELSE 'KHO_HANG' END
    )::VARCHAR(20) AS "scheduleGroup"
FROM hr."coreShiftAssignment" a
JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
JOIN hr."coreBranch" b ON b."branchId" = COALESCE(a."workBranchId", v."branchId")
JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN LATERAL (
    SELECT bs0."scheduleGroup"
    FROM hr."coreBranchShift" bs0
    WHERE bs0."branchId" = COALESCE(a."workBranchId", v."branchId")
      AND bs0."shiftKey" = hr."fnShiftKey"(t."shiftCode"::text)
      AND upper_inf(bs0."validPeriod")
    ORDER BY bs0."branchShiftId" DESC
    LIMIT 1
) bs ON true
LEFT JOIN LATERAL (
    SELECT al."aliasRaw"
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = a."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = true
      AND al."effectivePeriod" @> a."attendanceDate"
    ORDER BY al."aliasId" DESC
    LIMIT 1
) pn ON true
LEFT JOIN LATERAL (
    SELECT aud."actionCode"
    FROM hr."coreShiftAssignmentAudit" aud
    WHERE aud."assignmentId" = a."assignmentId"
      AND (aud."actionCode"::text = ANY (ARRAY['ADD'::character varying, 'REASSIGN'::character varying]::text[]))
    ORDER BY aud."auditId" DESC
    LIMIT 1
) au ON true
ORDER BY t."startLocal", t."shiftCode", a."attendanceDate", e."employeeCode";

-- 5. Safe read-only version lookup view so app/db.py resolves activeVersionId even when a group has 0 rows
CREATE OR REPLACE VIEW hr."vwScheduleVersions" AS
SELECT
    v."versionId",
    b."branchCode",
    v."periodStart",
    v."horizonDays",
    v.status AS "versionStatus",
    v."createdDate"
FROM hr."coreSchedVersion" v
JOIN hr."coreBranch" b ON b."branchId" = v."branchId"
ORDER BY v."periodStart" DESC, b."branchCode" ASC, v."versionId" DESC;

-- 6. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreBranchShift", hr."coreBranch", hr."coreShiftTemplate", hr."coreSchedVersion" TO hr_owner;
ALTER VIEW hr."vwBranchShiftOptions" OWNER TO hr_owner;
GRANT SELECT ON hr."vwBranchShiftOptions" TO hr_app;

ALTER VIEW hr."vwScheduleMatrix" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleMatrix" TO hr_app;

ALTER VIEW hr."vwScheduleVersions" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleVersions" TO hr_app;
