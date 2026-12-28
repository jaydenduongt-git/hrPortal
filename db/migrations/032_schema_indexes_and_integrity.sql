-- 032_schema_indexes_and_integrity.sql
-- Non-breaking structural & performance improvements across schema hr:
--   1. Hot-path B-tree indexes for vwPrelimReview, /lich, and reconciliation queries.
--   2. Positive-value CHECK constraint on hr."coreBranch"."kiotBranchId".
--   3. Safe to apply 2x idempotently (zero app or API breakage).

CREATE INDEX IF NOT EXISTS "idxCoreShiftAssignmentEmpDate"
    ON hr."coreShiftAssignment" ("employeeId", "attendanceDate");

CREATE INDEX IF NOT EXISTS "idxCoreShiftAssignmentVersionDate"
    ON hr."coreShiftAssignment" ("versionId", "attendanceDate");

CREATE INDEX IF NOT EXISTS "idxCoreShiftAssignmentTemplate"
    ON hr."coreShiftAssignment" ("templateId");

CREATE INDEX IF NOT EXISTS "idxCorePayrollFinalDateCurrent"
    ON hr."corePayrollFinal" ("attendanceDate")
    WHERE "isCurrent" = TRUE;

CREATE INDEX IF NOT EXISTS "idxCoreEmployeeAliasEmpPref"
    ON hr."coreEmployeeAlias" ("employeeId", "isPreferredDisplay")
    WHERE upper_inf("effectivePeriod");

CREATE INDEX IF NOT EXISTS "idxCoreSchedVersionPeriodStatus"
    ON hr."coreSchedVersion" ("periodStart", "status");

CREATE INDEX IF NOT EXISTS "idxCoreBranchShiftBranchGroup"
    ON hr."coreBranchShift" ("branchId", "scheduleGroup")
    WHERE upper_inf("validPeriod");

CREATE INDEX IF NOT EXISTS "idxCoreAttendanceReviewActive"
    ON hr."coreAttendanceReviewDecision" ("employeeId", "attendanceDate", "shiftCode")
    WHERE "validToDate" IS NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chkCoreBranchKiotBranchIdPos'
          AND connamespace = 'hr'::regnamespace
    ) THEN
        ALTER TABLE hr."coreBranch"
            ADD CONSTRAINT "chkCoreBranchKiotBranchIdPos"
            CHECK ("kiotBranchId" IS NULL OR "kiotBranchId" > 0);
    END IF;
END $$;
