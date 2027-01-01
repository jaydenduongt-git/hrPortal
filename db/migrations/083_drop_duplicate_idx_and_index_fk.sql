-- Migration 083: Audit Fix B6 — drop exact duplicate index and index coreShiftAssignment.workBranchId FK.
-- Safe & idempotent:
--   * hr."idxCoreAttendanceReviewActive" is an exact non-unique duplicate of
--     hr."uxAttendanceReviewDecisionActive" on ("employeeId", "attendanceDate", "shiftCode")
--     WHERE ("validToDate" IS NULL).
--   * hr."coreShiftAssignment" (largest active schedule table) lacked an index on FK "workBranchId".

BEGIN;

DROP INDEX IF EXISTS hr."idxCoreAttendanceReviewActive";

CREATE INDEX IF NOT EXISTS "idxCoreShiftAssignmentWorkBranch"
    ON hr."coreShiftAssignment" ("workBranchId");

COMMIT;
