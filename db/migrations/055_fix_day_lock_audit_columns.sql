-- 055_fix_day_lock_audit_columns.sql
-- Fixes hr."coreScheduleDayLockAudit" schema drift against hr."fnRecordScheduleDayLockAudit":
--   1. Widens "actionCode" from VARCHAR(10) to VARCHAR(30) so 'LOCK_ZERO_MITA' fits.
--   2. Relaxes check constraint to allow ('LOCK', 'LOCK_ZERO_MITA', 'UNLOCK').
--   3. Adds missing nullable/defaulted columns: "reason", "mitaPunchCount", "approvedDecisionCount".

ALTER TABLE hr."coreScheduleDayLockAudit"
    ALTER COLUMN "actionCode" TYPE VARCHAR(30);

ALTER TABLE hr."coreScheduleDayLockAudit"
    DROP CONSTRAINT IF EXISTS "coreScheduleDayLockAudit_actionCode_check";

ALTER TABLE hr."coreScheduleDayLockAudit"
    ADD CONSTRAINT "coreScheduleDayLockAudit_actionCode_check"
    CHECK ("actionCode" IN ('LOCK', 'LOCK_ZERO_MITA', 'UNLOCK'));

ALTER TABLE hr."coreScheduleDayLockAudit"
    ADD COLUMN IF NOT EXISTS "reason" TEXT;

ALTER TABLE hr."coreScheduleDayLockAudit"
    ADD COLUMN IF NOT EXISTS "mitaPunchCount" INTEGER NOT NULL DEFAULT 0;

ALTER TABLE hr."coreScheduleDayLockAudit"
    ADD COLUMN IF NOT EXISTS "approvedDecisionCount" INTEGER NOT NULL DEFAULT 0;
