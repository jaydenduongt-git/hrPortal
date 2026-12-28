-- 031_branch_kiot_mapping.sql
-- Adds "kiotBranchId" (KiotViet branch mapping) to hr."coreBranch" and updates
-- official branch names for CN1..CN4.
-- Safe to apply 2x idempotently (including on fresh CI DBs).

ALTER TABLE hr."coreBranch"
    ADD COLUMN IF NOT EXISTS "kiotBranchId" INTEGER;

CREATE UNIQUE INDEX IF NOT EXISTS "uxCoreBranchKiotBranchId"
    ON hr."coreBranch" ("kiotBranchId")
    WHERE "kiotBranchId" IS NOT NULL;

INSERT INTO hr."coreBranch" ("branchCode", "branchName", "kiotBranchId", "isActive")
VALUES
    ('CN1', 'BUI VAN BINH - TDM', 23340, TRUE),
    ('CN2', 'CN - BẾN CÁT (TC4)', 281740, TRUE),
    ('CN3', 'CN - TÂN UYÊN', 1282047, TRUE),
    ('CN4', 'CN - DĨ AN', 1282239, TRUE)
ON CONFLICT ("branchCode") DO UPDATE
SET "branchName"   = EXCLUDED."branchName",
    "kiotBranchId" = EXCLUDED."kiotBranchId",
    "isActive"     = TRUE;
