-- 071_brd_config_ssot.sql
-- Single Source of Truth (SSOT) for BRD rule parameters & employee overrides:
--   1. hr."coreBrdRuleConfig": versioned rule thresholds (DEDUP_GAP_SEC=900,
--      CONTIGUOUS_BREAK_MIN=60, DRIVER_FLOOR_MIN=600, AUTO_10H_MIN=600).
--   2. hr."coreBrdEmployeeOverride": effective-dated overrides replacing hardcoded
--      ('PMK00018', 'PMK00062') in Python/templates.
--   3. Read-only views: hr."vwBrdRuleConfigCurrent", hr."vwBrdEmployeeOverrideCurrent"
--      with explicit GRANT SELECT TO hr_app, hr_portal_ro, hr_portal_rw.

BEGIN;

CREATE TABLE IF NOT EXISTS hr."coreBrdRuleConfig" (
    "configId"      BIGSERIAL PRIMARY KEY,
    "ruleCode"      VARCHAR(50) NOT NULL,
    "valueInt"      INTEGER NOT NULL,
    "unitCode"      VARCHAR(20) NOT NULL DEFAULT 'MINUTE',
    "description"   TEXT NOT NULL,
    "effectiveFrom" DATE NOT NULL DEFAULT DATE '2026-01-01',
    "effectiveTo"   DATE,
    "updatedBy"     VARCHAR(200) NOT NULL DEFAULT 'system',
    "updatedDate"   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE ("ruleCode", "effectiveFrom")
);

CREATE TABLE IF NOT EXISTS hr."coreBrdEmployeeOverride" (
    "overrideId"      BIGSERIAL PRIMARY KEY,
    "employeeCode"    VARCHAR(30) NOT NULL,
    "ruleCode"        VARCHAR(50) NOT NULL,
    "overrideMinutes" INTEGER NOT NULL CHECK ("overrideMinutes" >= 0 AND "overrideMinutes" <= 1440),
    "note"            TEXT,
    "effectiveFrom"   DATE NOT NULL DEFAULT DATE '2026-01-01',
    "effectiveTo"     DATE,
    "updatedBy"       VARCHAR(200) NOT NULL DEFAULT 'system',
    "updatedDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE ("employeeCode", "ruleCode", "effectiveFrom")
);

INSERT INTO hr."coreBrdRuleConfig" ("ruleCode", "valueInt", "unitCode", "description")
VALUES
    ('DEDUP_GAP_SEC',        900, 'SECOND', 'BR-00.2: Deduplicate consecutive punches with gap <= 900s (15m).'),
    ('CONTIGUOUS_BREAK_MIN',  60, 'MINUTE', 'BR-01.2: Hard break deduction for 2 contiguous shifts (gap = 0).'),
    ('DRIVER_FLOOR_MIN',     600, 'MINUTE', 'TX-10H: Minimum daily floor for TX drivers with >= 4 raw punches.'),
    ('AUTO_10H_MIN',         600, 'MINUTE', 'AUTO_10H: Fixed minutes for special driver override accounts.')
ON CONFLICT ("ruleCode", "effectiveFrom") DO NOTHING;

INSERT INTO hr."coreBrdEmployeeOverride" ("employeeCode", "ruleCode", "overrideMinutes", "note")
VALUES
    ('PMK00018', 'AUTO_10H', 600, 'Tài xế đặc thù cố định 10h (migrate từ hardcode sang SSOT)'),
    ('PMK00062', 'AUTO_10H', 600, 'Tài xế đặc thù cố định 10h (migrate từ hardcode sang SSOT)')
ON CONFLICT ("employeeCode", "ruleCode", "effectiveFrom") DO NOTHING;

CREATE OR REPLACE VIEW hr."vwBrdRuleConfigCurrent" AS
SELECT DISTINCT ON (c."ruleCode")
    c."ruleCode",
    c."valueInt",
    c."unitCode",
    c."description",
    c."effectiveFrom",
    c."effectiveTo",
    c."updatedDate"
FROM hr."coreBrdRuleConfig" c
WHERE c."effectiveFrom" <= timezone('Asia/Ho_Chi_Minh', now())::date
  AND (c."effectiveTo" IS NULL OR c."effectiveTo" >= timezone('Asia/Ho_Chi_Minh', now())::date)
ORDER BY c."ruleCode", c."effectiveFrom" DESC, c."configId" DESC;

CREATE OR REPLACE VIEW hr."vwBrdEmployeeOverrideCurrent" AS
SELECT DISTINCT ON (o."employeeCode", o."ruleCode")
    o."employeeCode",
    o."ruleCode",
    o."overrideMinutes",
    o."note",
    o."effectiveFrom",
    o."effectiveTo",
    o."updatedDate"
FROM hr."coreBrdEmployeeOverride" o
WHERE o."effectiveFrom" <= timezone('Asia/Ho_Chi_Minh', now())::date
  AND (o."effectiveTo" IS NULL OR o."effectiveTo" >= timezone('Asia/Ho_Chi_Minh', now())::date)
ORDER BY o."employeeCode", o."ruleCode", o."effectiveFrom" DESC, o."overrideId" DESC;

GRANT SELECT ON hr."coreBrdRuleConfig", hr."coreBrdEmployeeOverride" TO hr_owner, hr_adjust_owner;
GRANT SELECT ON hr."vwBrdRuleConfigCurrent", hr."vwBrdEmployeeOverrideCurrent" TO hr_app, hr_portal_ro, hr_portal_rw;

COMMIT;
