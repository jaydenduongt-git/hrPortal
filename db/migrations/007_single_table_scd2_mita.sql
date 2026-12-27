-- 007_single_table_scd2_mita.sql
-- Option A: Pure Single-Table SCD Type 2 for ALL mutable MITA-sourced tables (PostgreSQL 18.6).
-- Zero *Hist tables! Single schema hr, quoted camelCase prefixes (core*/pii*/vw*), ...Date timestamps.
-- Uses PostgreSQL 18 native SQL:2011 temporal UNIQUE (..., "validPeriod" WITHOUT OVERLAPS).
-- Tables upgraded in place to single-table SCD2:
--   1. hr."coreShiftTemplate"  (from MITACOSQL dbo.CaLamViecNew)
--   2. hr."coreEmployee"       (from MITACOSQL dbo.NHANVIEN)
--   3. hr."corePayrollFinal"   (from MITACOSQL dbo.tbl_AttendancePayrollFinal)
-- hr."corePunch" (raw MITA CheckInOut) stays 100% immutable append-only.
-- hr."corePunchAdjustment" stays SCD2 append-only (migration 004).
-- Manifest table: hr."coreMitaSyncRun" tracks every sync run.

-- ============================================================================
-- 1. SYNC RUN MANIFEST TABLE (hr."coreMitaSyncRun")
-- ============================================================================
CREATE TABLE IF NOT EXISTS hr."coreMitaSyncRun" (
    "syncRunId"       BIGSERIAL PRIMARY KEY,
    "sourceTable"     VARCHAR(80) NOT NULL,
    "scopeStartDate"  DATE,
    "scopeEndDate"    DATE,
    "sourceRowCount"  INTEGER NOT NULL DEFAULT 0,
    "insertedCount"   INTEGER NOT NULL DEFAULT 0,
    "updatedCount"    INTEGER NOT NULL DEFAULT 0,
    "missingCount"    INTEGER NOT NULL DEFAULT 0,
    "sourceChecksum"  CHAR(64),
    "statusCode"      VARCHAR(20) NOT NULL CHECK ("statusCode" IN ('RUNNING', 'OK', 'FAILED')),
    "errorMessage"    TEXT,
    "startedDate"     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    "finishedDate"    TIMESTAMPTZ
);

-- ============================================================================
-- 2. SINGLE-TABLE SCD2: hr."coreShiftTemplate" (dbo.CaLamViecNew)
-- ============================================================================
ALTER TABLE hr."coreShiftTemplate"
    ADD COLUMN IF NOT EXISTS "versionNo"   INTEGER NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS "rowHash"     CHAR(64),
    ADD COLUMN IF NOT EXISTS "changeType"  VARCHAR(20) NOT NULL DEFAULT 'BASELINE'
        CHECK ("changeType" IN ('BASELINE', 'INSERT', 'UPDATE', 'MISSING_IN_SOURCE', 'RESTORED')),
    ADD COLUMN IF NOT EXISTS "validPeriod" TSTZRANGE NOT NULL DEFAULT tstzrange(NOW(), NULL, '[)'),
    ADD COLUMN IF NOT EXISTS "syncRunId"   BIGINT REFERENCES hr."coreMitaSyncRun" ("syncRunId");

-- Backfill baseline rowHash deterministically and set effective baseline before Dec 2026
UPDATE hr."coreShiftTemplate"
SET "rowHash" = ENCODE(
        DIGEST(
            CONCAT_WS('|', "shiftCode", "startLocal"::TEXT, "durationMin"::TEXT, "expectedPunches"::TEXT, "isNightEligible"::TEXT),
            'sha256'
        ),
        'hex'
    ),
    "validPeriod" = tstzrange(TIMESTAMPTZ '2026-01-01 00:00:00+07', NULL, '[)')
WHERE "rowHash" IS NULL;

-- Drop old single-column UNIQUE("shiftCode") and old manual isCurrent if upgrading
ALTER TABLE hr."coreShiftTemplate" DROP CONSTRAINT IF EXISTS "coreShiftTemplate_shiftCode_key";
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'uxShiftTemplateTemporal'
    ) THEN
        ALTER TABLE hr."coreShiftTemplate"
            ADD CONSTRAINT "uxShiftTemplateTemporal" UNIQUE ("shiftCode", "validPeriod" WITHOUT OVERLAPS);
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS "uxShiftTemplateCurrent"
    ON hr."coreShiftTemplate" ("shiftCode")
    WHERE upper_inf("validPeriod");

-- ============================================================================
-- 3. SINGLE-TABLE SCD2: hr."corePayrollFinal" (dbo.tbl_AttendancePayrollFinal)
-- ============================================================================
ALTER TABLE hr."corePayrollFinal"
    ADD COLUMN IF NOT EXISTS "versionNo"   INTEGER NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS "rowHash"     CHAR(64),
    ADD COLUMN IF NOT EXISTS "changeType"  VARCHAR(20) NOT NULL DEFAULT 'BASELINE'
        CHECK ("changeType" IN ('BASELINE', 'INSERT', 'UPDATE', 'MISSING_IN_SOURCE', 'RESTORED')),
    ADD COLUMN IF NOT EXISTS "validPeriod" TSTZRANGE NOT NULL DEFAULT tstzrange(NOW(), NULL, '[)'),
    ADD COLUMN IF NOT EXISTS "isCurrent"   BOOLEAN GENERATED ALWAYS AS (upper_inf("validPeriod")) STORED,
    ADD COLUMN IF NOT EXISTS "syncRunId"   BIGINT REFERENCES hr."coreMitaSyncRun" ("syncRunId");

UPDATE hr."corePayrollFinal"
SET "rowHash" = ENCODE(
        DIGEST(
            CONCAT_WS('|',
                "employeeId"::TEXT, "attendanceDate"::TEXT, "shiftCode",
                "totalWorkingMin"::TEXT, "dayMin"::TEXT, "nightMin"::TEXT, "otMin"::TEXT,
                "totalManDay"::TEXT, COALESCE("punchStatusFlag", '')
            ),
            'sha256'
        ),
        'hex'
    )
WHERE "rowHash" IS NULL;

ALTER TABLE hr."corePayrollFinal"
    DROP CONSTRAINT IF EXISTS "corePayrollFinal_employeeId_attendanceDate_shiftCode_key";
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'uxPayrollFinalTemporal'
    ) THEN
        ALTER TABLE hr."corePayrollFinal"
            ADD CONSTRAINT "uxPayrollFinalTemporal"
            UNIQUE ("employeeId", "attendanceDate", "shiftCode", "validPeriod" WITHOUT OVERLAPS);
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS "uxPayrollFinalCurrent"
    ON hr."corePayrollFinal" ("employeeId", "attendanceDate", "shiftCode")
    WHERE "isCurrent" = TRUE;

-- ============================================================================
-- 4. SINGLE-TABLE SCD2: hr."coreEmployee" (dbo.NHANVIEN)
--    Durable "employeeId" stays constant across versions; "employeeVersionId" is the new PK.
-- ============================================================================
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'hr' AND table_name = 'coreEmployee' AND column_name = 'employeeVersionId'
    ) THEN
        -- Drop the 6 FKs pointing to old single-row employeeId PK
        ALTER TABLE hr."coreEmployeeCert"    DROP CONSTRAINT IF EXISTS "coreEmployeeCert_employeeId_fkey";
        ALTER TABLE hr."corePortalUser"      DROP CONSTRAINT IF EXISTS "corePortalUser_employeeId_fkey";
        ALTER TABLE hr."coreShiftAssignment" DROP CONSTRAINT IF EXISTS "coreShiftAssignment_employeeId_fkey";
        ALTER TABLE hr."corePayrollFinal"    DROP CONSTRAINT IF EXISTS "corePayrollFinal_employeeId_fkey";
        ALTER TABLE hr."piiEmployee"         DROP CONSTRAINT IF EXISTS "piiEmployee_employeeId_fkey";
        ALTER TABLE hr."corePunchAdjustment" DROP CONSTRAINT IF EXISTS "corePunchAdjustment_employeeId_fkey";

        ALTER TABLE hr."coreEmployee" DROP CONSTRAINT IF EXISTS "coreEmployee_pkey";
        ALTER TABLE hr."coreEmployee" DROP CONSTRAINT IF EXISTS "coreEmployee_employeeCode_key";
        ALTER TABLE hr."coreEmployee" DROP CONSTRAINT IF EXISTS "coreEmployee_deviceEmployeeCode_key";

        ALTER TABLE hr."coreEmployee"
            ADD COLUMN "employeeVersionId" BIGSERIAL PRIMARY KEY,
            ADD COLUMN "versionNo"         INTEGER NOT NULL DEFAULT 1,
            ADD COLUMN "rowHash"           CHAR(64),
            ADD COLUMN "changeType"        VARCHAR(20) NOT NULL DEFAULT 'BASELINE'
                CHECK ("changeType" IN ('BASELINE', 'INSERT', 'UPDATE', 'MISSING_IN_SOURCE', 'RESTORED')),
            ADD COLUMN "validPeriod"       TSTZRANGE NOT NULL DEFAULT tstzrange(NOW(), NULL, '[)'),
            ADD COLUMN "isCurrent"         BOOLEAN GENERATED ALWAYS AS (upper_inf("validPeriod")) STORED,
            ADD COLUMN "syncRunId"         BIGINT REFERENCES hr."coreMitaSyncRun" ("syncRunId");
    END IF;
END $$;

UPDATE hr."coreEmployee"
SET "rowHash" = ENCODE(
        DIGEST(
            CONCAT_WS('|',
                "employeeCode",
                COALESCE("deviceEmployeeCode", ''),
                "displayName",
                COALESCE("nickName", ''),
                COALESCE("branchId"::TEXT, ''),
                COALESCE("deptName", ''),
                COALESCE("title", ''),
                COALESCE("hireDate"::TEXT, ''),
                "isActive"::TEXT
            ),
            'sha256'
        ),
        'hex'
    )
WHERE "rowHash" IS NULL;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uxEmployeeIdTemporal') THEN
        ALTER TABLE hr."coreEmployee"
            ADD CONSTRAINT "uxEmployeeIdTemporal" UNIQUE ("employeeId", "validPeriod" WITHOUT OVERLAPS);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uxEmployeeCodeTemporal') THEN
        ALTER TABLE hr."coreEmployee"
            ADD CONSTRAINT "uxEmployeeCodeTemporal" UNIQUE ("employeeCode", "validPeriod" WITHOUT OVERLAPS);
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS "uxEmployeeCurrentId"
    ON hr."coreEmployee" ("employeeId")
    WHERE "isCurrent" = TRUE;
CREATE UNIQUE INDEX IF NOT EXISTS "uxEmployeeCurrentCode"
    ON hr."coreEmployee" ("employeeCode")
    WHERE "isCurrent" = TRUE;
CREATE UNIQUE INDEX IF NOT EXISTS "uxEmployeeCurrentDevice"
    ON hr."coreEmployee" ("deviceEmployeeCode")
    WHERE "isCurrent" = TRUE AND "deviceEmployeeCode" IS NOT NULL;

-- Referential integrity trigger guarding durable employeeId on all 6 child tables
CREATE OR REPLACE FUNCTION hr."fnCheckEmployeeExists"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW."employeeId" IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM hr."coreEmployee" e
        WHERE e."employeeId" = NEW."employeeId"
    ) THEN
        RAISE EXCEPTION 'Referenced durable employeeId=% does not exist in hr.coreEmployee.', NEW."employeeId"
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS "trEmpRefCert" ON hr."coreEmployeeCert";
CREATE TRIGGER "trEmpRefCert" BEFORE INSERT OR UPDATE OF "employeeId" ON hr."coreEmployeeCert"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

DROP TRIGGER IF EXISTS "trEmpRefPortalUser" ON hr."corePortalUser";
CREATE TRIGGER "trEmpRefPortalUser" BEFORE INSERT OR UPDATE OF "employeeId" ON hr."corePortalUser"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

DROP TRIGGER IF EXISTS "trEmpRefShiftAssign" ON hr."coreShiftAssignment";
CREATE TRIGGER "trEmpRefShiftAssign" BEFORE INSERT OR UPDATE OF "employeeId" ON hr."coreShiftAssignment"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

DROP TRIGGER IF EXISTS "trEmpRefPayroll" ON hr."corePayrollFinal";
CREATE TRIGGER "trEmpRefPayroll" BEFORE INSERT OR UPDATE OF "employeeId" ON hr."corePayrollFinal"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

DROP TRIGGER IF EXISTS "trEmpRefPii" ON hr."piiEmployee";
CREATE TRIGGER "trEmpRefPii" BEFORE INSERT OR UPDATE OF "employeeId" ON hr."piiEmployee"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

DROP TRIGGER IF EXISTS "trEmpRefPunchAdj" ON hr."corePunchAdjustment";
CREATE TRIGGER "trEmpRefPunchAdj" BEFORE INSERT OR UPDATE OF "employeeId" ON hr."corePunchAdjustment"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

-- ============================================================================
-- 5. APPEND-ONLY SCD2 DELETE/TRUNCATE GUARDS (never lose MITA history!)
-- ============================================================================
CREATE OR REPLACE FUNCTION hr."fnBlockMitaScd2Delete"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is SCD2 history-tracked; % is forbidden.', TG_TABLE_NAME, TG_OP
        USING ERRCODE = '42501';
END $$;

DROP TRIGGER IF EXISTS "trShiftTemplateNoDelete" ON hr."coreShiftTemplate";
CREATE TRIGGER "trShiftTemplateNoDelete" BEFORE DELETE OR TRUNCATE ON hr."coreShiftTemplate"
    FOR EACH STATEMENT EXECUTE FUNCTION hr."fnBlockMitaScd2Delete"();

DROP TRIGGER IF EXISTS "trEmployeeNoDelete" ON hr."coreEmployee";
CREATE TRIGGER "trEmployeeNoDelete" BEFORE DELETE OR TRUNCATE ON hr."coreEmployee"
    FOR EACH STATEMENT EXECUTE FUNCTION hr."fnBlockMitaScd2Delete"();

DROP TRIGGER IF EXISTS "trPayrollFinalNoDelete" ON hr."corePayrollFinal";
CREATE TRIGGER "trPayrollFinalNoDelete" BEFORE DELETE OR TRUNCATE ON hr."corePayrollFinal"
    FOR EACH STATEMENT EXECUTE FUNCTION hr."fnBlockMitaScd2Delete"();

-- Append-only SCD2 UPDATE triggers: closed rows are 100% frozen; open rows may ONLY close validPeriod.
CREATE OR REPLACE FUNCTION hr."fnGuardShiftTemplateScd2Update"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NOT upper_inf(OLD."validPeriod") THEN
        RAISE EXCEPTION 'Cannot UPDATE closed SCD2 row templateId=%.', OLD."templateId" USING ERRCODE = '42501';
    END IF;
    IF upper_inf(NEW."validPeriod") THEN
        RAISE EXCEPTION 'SCD2 UPDATE on coreShiftTemplate must close validPeriod upper bound.' USING ERRCODE = '42501';
    END IF;
    IF (OLD."templateId", OLD."shiftCode", OLD."startLocal", OLD."durationMin", OLD."expectedPunches", OLD."isNightEligible", OLD."versionNo", OLD."rowHash", OLD."changeType", lower(OLD."validPeriod"), OLD."syncRunId")
       IS DISTINCT FROM
       (NEW."templateId", NEW."shiftCode", NEW."startLocal", NEW."durationMin", NEW."expectedPunches", NEW."isNightEligible", NEW."versionNo", NEW."rowHash", NEW."changeType", lower(NEW."validPeriod"), NEW."syncRunId") THEN
        RAISE EXCEPTION 'SCD2 history columns on coreShiftTemplate are immutable.' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION hr."fnGuardEmployeeScd2Update"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NOT upper_inf(OLD."validPeriod") THEN
        RAISE EXCEPTION 'Cannot UPDATE closed SCD2 row employeeVersionId=%.', OLD."employeeVersionId" USING ERRCODE = '42501';
    END IF;
    IF upper_inf(NEW."validPeriod") THEN
        RAISE EXCEPTION 'SCD2 UPDATE on coreEmployee must close validPeriod upper bound.' USING ERRCODE = '42501';
    END IF;
    IF (OLD."employeeVersionId", OLD."employeeId", OLD."employeeCode", OLD."deviceEmployeeCode", OLD."displayName", OLD."nickName", OLD."branchId", OLD."deptName", OLD."title", OLD."hireDate", OLD."isActive", OLD."versionNo", OLD."rowHash", OLD."changeType", lower(OLD."validPeriod"), OLD."syncRunId")
       IS DISTINCT FROM
       (NEW."employeeVersionId", NEW."employeeId", NEW."employeeCode", NEW."deviceEmployeeCode", NEW."displayName", NEW."nickName", NEW."branchId", NEW."deptName", NEW."title", NEW."hireDate", NEW."isActive", NEW."versionNo", NEW."rowHash", NEW."changeType", lower(NEW."validPeriod"), NEW."syncRunId") THEN
        RAISE EXCEPTION 'SCD2 history columns on coreEmployee are immutable.' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION hr."fnGuardPayrollFinalScd2Update"()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NOT upper_inf(OLD."validPeriod") THEN
        RAISE EXCEPTION 'Cannot UPDATE closed SCD2 row payrollFinalId=%.', OLD."payrollFinalId" USING ERRCODE = '42501';
    END IF;
    IF upper_inf(NEW."validPeriod") THEN
        RAISE EXCEPTION 'SCD2 UPDATE on corePayrollFinal must close validPeriod upper bound.' USING ERRCODE = '42501';
    END IF;
    IF (OLD."payrollFinalId", OLD."employeeId", OLD."attendanceDate", OLD."shiftCode", OLD."totalWorkingMin", OLD."dayMin", OLD."nightMin", OLD."otMin", OLD."totalManDay", OLD."punchStatusFlag", OLD."versionNo", OLD."rowHash", OLD."changeType", lower(OLD."validPeriod"), OLD."syncRunId")
       IS DISTINCT FROM
       (NEW."payrollFinalId", NEW."employeeId", NEW."attendanceDate", NEW."shiftCode", NEW."totalWorkingMin", NEW."dayMin", NEW."nightMin", NEW."otMin", NEW."totalManDay", NEW."punchStatusFlag", NEW."versionNo", NEW."rowHash", NEW."changeType", lower(NEW."validPeriod"), NEW."syncRunId") THEN
        RAISE EXCEPTION 'SCD2 history columns on corePayrollFinal are immutable.' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS "trShiftTemplateScd2Update" ON hr."coreShiftTemplate";
CREATE TRIGGER "trShiftTemplateScd2Update" BEFORE UPDATE ON hr."coreShiftTemplate"
    FOR EACH ROW EXECUTE FUNCTION hr."fnGuardShiftTemplateScd2Update"();

DROP TRIGGER IF EXISTS "trEmployeeScd2Update" ON hr."coreEmployee";
CREATE TRIGGER "trEmployeeScd2Update" BEFORE UPDATE ON hr."coreEmployee"
    FOR EACH ROW EXECUTE FUNCTION hr."fnGuardEmployeeScd2Update"();

DROP TRIGGER IF EXISTS "trPayrollFinalScd2Update" ON hr."corePayrollFinal";
CREATE TRIGGER "trPayrollFinalScd2Update" BEFORE UPDATE ON hr."corePayrollFinal"
    FOR EACH ROW EXECUTE FUNCTION hr."fnGuardPayrollFinalScd2Update"();

-- ============================================================================
-- 6. CANONICAL CURRENT-STATE & UNIFIED CHANGE-LOG VIEWS (anti fan-out!)
-- ============================================================================
CREATE OR REPLACE VIEW hr."vwEmployeeCurrent" AS
SELECT * FROM hr."coreEmployee" WHERE "isCurrent" = TRUE;

CREATE OR REPLACE VIEW hr."vwShiftTemplateCurrent" AS
SELECT * FROM hr."coreShiftTemplate" WHERE upper_inf("validPeriod");

CREATE OR REPLACE VIEW hr."vwPayrollCurrent" AS
SELECT * FROM hr."corePayrollFinal" WHERE "isCurrent" = TRUE;

CREATE OR REPLACE VIEW hr."vwMitaChangeLog" AS
SELECT
    'SHIFT_TEMPLATE'::VARCHAR(30) AS "sourceEntity",
    "shiftCode" AS "businessKey",
    "versionNo",
    "changeType",
    lower("validPeriod") AS "effectiveFromDate",
    upper("validPeriod") AS "effectiveToDate",
    upper_inf("validPeriod") AS "isCurrent",
    "rowHash",
    "syncRunId"
FROM hr."coreShiftTemplate"
UNION ALL
SELECT
    'EMPLOYEE'::VARCHAR(30),
    "employeeCode",
    "versionNo",
    "changeType",
    lower("validPeriod"),
    upper("validPeriod"),
    "isCurrent",
    "rowHash",
    "syncRunId"
FROM hr."coreEmployee"
UNION ALL
SELECT
    'PAYROLL_FINAL'::VARCHAR(30),
    "employeeId"::TEXT || '|' || "attendanceDate"::TEXT || '|' || "shiftCode",
    "versionNo",
    "changeType",
    lower("validPeriod"),
    upper("validPeriod"),
    "isCurrent",
    "rowHash",
    "syncRunId"
FROM hr."corePayrollFinal";

-- ============================================================================
-- 7. REBUILD ALL REPORTING VIEWS THROUGH CURRENT / AS-OF (ZERO FAN-OUT!)
-- ============================================================================
CREATE OR REPLACE VIEW hr."vwEmployeeDirectory" AS
SELECT
    e."employeeId",
    e."employeeCode",
    e."displayName",
    e."nickName",
    b."branchCode",
    b."branchName",
    e."deptName",
    e."title",
    e."hireDate",
    e."isActive"
FROM hr."vwEmployeeCurrent" e
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId";

-- AS-OF shift template join on attendanceDate so changing a shift today NEVER alters past months!
CREATE OR REPLACE VIEW hr."vwDailyAttendance" AS
SELECT
    p."attendanceDate",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    p."shiftCode",
    p."totalWorkingMin",
    p."dayMin",
    p."nightMin",
    p."otMin",
    p."totalManDay",
    p."punchStatusFlag",
    p."calculatedDate",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN t."startLocal"
        WHEN p."shiftCode" ~ '^PHAT_SINH_(AUTO_)?[0-9]{4}$'
            THEN TO_TIMESTAMP(RIGHT(p."shiftCode", 4), 'HH24MI')::TIME
        ELSE NULL::TIME
    END AS "shiftStartLocal",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN (t."startLocal" + MAKE_INTERVAL(mins => t."durationMin"))::TIME
        ELSE NULL::TIME
    END AS "shiftEndLocal",
    CASE
        WHEN t."shiftCode" IS NOT NULL
            THEN (EXTRACT(HOUR FROM t."startLocal")::INTEGER * 60 + EXTRACT(MINUTE FROM t."startLocal")::INTEGER + t."durationMin") >= 1440
        ELSE FALSE
    END AS "crossesMidnight",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN 'MASTER'::VARCHAR(20)
        WHEN p."shiftCode" ~ '^PHAT_SINH_(AUTO_)?[0-9]{4}$' THEN 'INFERRED'::VARCHAR(20)
        WHEN p."shiftCode" = 'AUTO_10H' THEN 'FIXED_10H'::VARCHAR(20)
        ELSE 'UNKNOWN'::VARCHAR(20)
    END AS "windowSource"
FROM hr."vwPayrollCurrent" p
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = p."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN LATERAL (
    SELECT st."shiftCode", st."startLocal", st."durationMin"
    FROM hr."coreShiftTemplate" st
    WHERE REPLACE(UPPER(BTRIM(p."shiftCode")), 'Đ', 'D')
        = REPLACE(UPPER(BTRIM(st."shiftCode")), 'Đ', 'D')
      AND st."validPeriod" @> (p."attendanceDate"::TIMESTAMP + TIME '12:00:00') AT TIME ZONE 'Asia/Ho_Chi_Minh'
    ORDER BY st."versionNo" DESC
    LIMIT 1
) t ON TRUE;

CREATE OR REPLACE VIEW hr."vwBranchSummary" AS
SELECT
    COALESCE(b."branchCode", 'UNASSIGNED') AS "branchCode",
    COALESCE(b."branchName", 'Chưa phân chi nhánh') AS "branchName",
    COUNT(DISTINCT p."employeeId")::INTEGER AS "employeeCount",
    COUNT(*)::INTEGER AS "shiftCount",
    ROUND(COALESCE(SUM(p."totalManDay"), 0), 2) AS "totalManDay",
    ROUND(COALESCE(SUM(p."totalWorkingMin"), 0) / 60.0, 2) AS "workedHours",
    ROUND(COALESCE(SUM(p."dayMin"), 0) / 60.0, 2) AS "dayHours",
    ROUND(COALESCE(SUM(p."nightMin"), 0) / 60.0, 2) AS "nightHours",
    ROUND(COALESCE(SUM(p."otMin"), 0) / 60.0, 2) AS "otHours",
    SUM(
        CASE
            WHEN p."punchStatusFlag" IN (
                'Excess Punches', 'No Punch', 'Missed Clock In',
                'Missed Clock Out', 'Missed Final Clock Out',
                'Overlapping Shifts', '> 2 Shifts'
            ) THEN 1 ELSE 0
        END
    )::INTEGER AS "exceptionCount",
    MAX(p."calculatedDate") AS "latestCalculatedDate"
FROM hr."vwPayrollCurrent" p
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = p."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
WHERE e."employeeCode" NOT LIKE 'DEMO%'
GROUP BY COALESCE(b."branchCode", 'UNASSIGNED'), COALESCE(b."branchName", 'Chưa phân chi nhánh');

CREATE OR REPLACE VIEW hr."vwEmployeeSummary" AS
SELECT
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—') AS "branchCode",
    COALESCE(e."deptName", '—') AS "deptName",
    COUNT(*)::INTEGER AS "shiftCount",
    COUNT(DISTINCT p."attendanceDate")::INTEGER AS "workdayCount",
    COALESCE(SUM(p."totalWorkingMin"), 0)::INTEGER AS "totalWorkingMin",
    COALESCE(SUM(p."dayMin"), 0)::INTEGER AS "dayMin",
    COALESCE(SUM(p."nightMin"), 0)::INTEGER AS "nightMin",
    COALESCE(SUM(p."otMin"), 0)::INTEGER AS "otMin",
    ROUND(COALESCE(SUM(p."totalManDay"), 0), 2) AS "totalManDay",
    SUM(
        CASE
            WHEN p."punchStatusFlag" IN (
                'Excess Punches', 'No Punch', 'Missed Clock In',
                'Missed Clock Out', 'Missed Final Clock Out',
                'Overlapping Shifts', '> 2 Shifts'
            ) THEN 1 ELSE 0
        END
    )::INTEGER AS "exceptionCount",
    CASE WHEN e."employeeCode" LIKE 'DEMO%' THEN 'DEMO' ELSE 'PAYROLL' END AS "dataKind",
    MAX(p."calculatedDate") AS "latestCalculatedDate"
FROM hr."vwPayrollCurrent" p
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = p."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
GROUP BY
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—'),
    COALESCE(e."deptName", '—'),
    CASE WHEN e."employeeCode" LIKE 'DEMO%' THEN 'DEMO' ELSE 'PAYROLL' END;

CREATE OR REPLACE VIEW hr."vwEffectivePunch" AS
WITH ActiveAdj AS (
    SELECT *
    FROM hr."corePunchAdjustment"
    WHERE "validToDate" IS NULL
      AND "statusCode" IN ('PROPOSED', 'APPROVED')
)
SELECT
    c."punchId",
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—') AS "branchCode",
    (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "attendanceDate",
    c."punchDate" AS "rawPunchDate",
    CASE
        WHEN a."statusCode" = 'APPROVED' AND a."actionCode" = 'RETIME' THEN a."newPunchDate"
        ELSE c."punchDate"
    END AS "effectivePunchDate",
    CASE
        WHEN a."statusCode" = 'APPROVED' AND a."actionCode" = 'SUPPRESS' THEN TRUE
        ELSE FALSE
    END AS "isSuppressed",
    CASE
        WHEN a."statusCode" = 'APPROVED' AND a."actionCode" = 'RETIME' THEN 'HR_VIRTUAL_RETIME'
        WHEN a."statusCode" = 'APPROVED' AND a."actionCode" = 'SUPPRESS' THEN 'MITA_SUPPRESSED'
        ELSE 'MITA'
    END AS "punchOrigin",
    c."deviceName",
    a."adjustmentId",
    a."adjustmentKey",
    a."revision",
    a."actionCode" AS "pendingOrAppliedAction",
    a."statusCode" AS "adjustmentStatus",
    a."newPunchDate" AS "proposedPunchDate",
    a."reasonCode",
    a."evidenceRef",
    a."brdPass",
    a."brdViolationCodes",
    a."requiresFounderApproval",
    a."proposedBy",
    a."decidedBy"
FROM hr."corePunch" c
JOIN hr."vwEmployeeCurrent" e ON e."deviceEmployeeCode" = c."deviceEmployeeCode"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN ActiveAdj a ON a."targetPunchId" = c."punchId"
WHERE c."punchSource" = 'MITA'
UNION ALL
SELECT
    NULL::BIGINT,
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—'),
    a."attendanceDate",
    NULL::TIMESTAMPTZ,
    a."newPunchDate",
    FALSE,
    'HR_VIRTUAL_ADD',
    'VIRTUAL_PORTAL'::TEXT,
    a."adjustmentId",
    a."adjustmentKey",
    a."revision",
    a."actionCode",
    a."statusCode",
    a."newPunchDate",
    a."reasonCode",
    a."evidenceRef",
    a."brdPass",
    a."brdViolationCodes",
    a."requiresFounderApproval",
    a."proposedBy",
    a."decidedBy"
FROM ActiveAdj a
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
WHERE a."actionCode" = 'ADD';

CREATE OR REPLACE VIEW hr."vwAdjustmentInbox" AS
SELECT
    a."adjustmentId" AS "requestId",
    a."adjustmentKey",
    a."revision",
    a."attendanceDate",
    a."periodMonth",
    e."employeeCode",
    e."displayName",
    COALESCE(b."branchCode", '—') AS "branchCode",
    a."actionCode" AS "requestType",
    a."targetPunchId",
    c."punchDate" AS "rawPunchDate",
    a."newPunchDate",
    a."reasonCode",
    a."evidenceRef",
    a."note",
    a."statusCode",
    a."brdPass",
    a."brdViolationCodes",
    a."requiresFounderApproval",
    a."proposedBy",
    a."proposedRole",
    a."proposedDate" AS "requestedDate",
    a."decidedBy",
    a."decidedRole",
    a."decidedDate",
    a."decisionNote"
FROM hr."corePunchAdjustment" a
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN hr."corePunch" c ON c."punchId" = a."targetPunchId"
WHERE a."validToDate" IS NULL;

CREATE OR REPLACE VIEW hr."vwAdjustmentHistory" AS
SELECT
    a."adjustmentId",
    a."adjustmentKey",
    a."revision",
    a."attendanceDate",
    e."employeeCode",
    e."displayName",
    a."actionCode",
    a."targetPunchId",
    a."newPunchDate",
    a."reasonCode",
    a."evidenceRef",
    a."statusCode",
    a."brdPass",
    a."brdViolationCodes",
    a."requiresFounderApproval",
    a."proposedBy",
    a."proposedRole",
    a."proposedDate",
    a."decidedBy",
    a."decidedRole",
    a."decidedDate",
    a."decisionNote",
    a."validFromDate",
    a."validToDate",
    (a."validToDate" IS NULL) AS "isCurrent"
FROM hr."corePunchAdjustment" a
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
ORDER BY a."adjustmentKey", a."revision" DESC;

CREATE OR REPLACE VIEW hr."vwFraudSignals" AS
WITH PunchOrdered AS (
    SELECT
        c."deviceEmployeeCode",
        (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "localDate",
        c."punchId",
        c."punchDate",
        NULLIF(BTRIM(COALESCE(c."deviceName", '')), '') AS "deviceName",
        LAG(c."punchDate") OVER (
            PARTITION BY c."deviceEmployeeCode", (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE
            ORDER BY c."punchDate", c."punchId"
        ) AS "prevPunchDate",
        LAG(NULLIF(BTRIM(COALESCE(c."deviceName", '')), '')) OVER (
            PARTITION BY c."deviceEmployeeCode", (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE
            ORDER BY c."punchDate", c."punchId"
        ) AS "prevDeviceName",
        EXISTS (
            SELECT 1
            FROM hr."corePunch" b
            WHERE NULLIF(BTRIM(COALESCE(c."deviceName", '')), '') IS NOT NULL
              AND b."deviceName" = c."deviceName"
              AND b."deviceEmployeeCode" <> c."deviceEmployeeCode"
              AND b."deviceEmployeeCode" NOT LIKE '900%'
              AND b."punchSource" = 'MITA'
              AND b."punchDate" BETWEEN (c."punchDate" - INTERVAL '10 seconds')
                                    AND (c."punchDate" + INTERVAL '10 seconds')
        ) AS "isCoPunchPair"
    FROM hr."corePunch" c
    WHERE c."punchSource" = 'MITA'
      AND c."deviceEmployeeCode" NOT LIKE '900%'
),
EmpDayRaw AS (
    SELECT
        "deviceEmployeeCode",
        "localDate",
        COUNT(*)::INTEGER AS "rawPunchCount",
        MIN("punchDate") AS "firstRawDate",
        MAX("punchDate") AS "lastRawDate",
        CASE
            WHEN COUNT(*) >= 2 THEN
                (EXTRACT(EPOCH FROM (DATE_TRUNC('minute', MAX("punchDate")) - DATE_TRUNC('minute', MIN("punchDate")))) / 60)::INTEGER
            ELSE 0
        END AS "rawSpanMin",
        COUNT(DISTINCT "deviceName")::INTEGER AS "distinctDeviceCount",
        BOOL_OR("prevPunchDate" IS NOT NULL AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 901 AND 1080) AS "hasDebounceEdge",
        BOOL_OR("prevPunchDate" IS NOT NULL AND "deviceName" IS NOT NULL AND "prevDeviceName" IS NOT NULL AND "deviceName" <> "prevDeviceName" AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 0 AND 300) AS "hasDeviceVelocity",
        BOOL_OR("prevPunchDate" IS NOT NULL AND EXTRACT(EPOCH FROM ("punchDate" - "prevPunchDate")) BETWEEN 120 AND 1800) AS "hasShortExtraGap",
        BOOL_OR("isCoPunchPair") AS "hasCoPunchPair"
    FROM PunchOrdered
    GROUP BY "deviceEmployeeCode", "localDate"
),
BaseSignals AS (
    SELECT
        COALESCE(p."payrollFinalId", -((e."employeeId" * 100000) + (COALESCE(p."attendanceDate", r."localDate") - DATE '2020-01-01'))) AS "signalRowId",
        e."employeeCode",
        e."displayName",
        COALESCE(b."branchCode", '—') AS "branchCode",
        COALESCE(e."deptName", '—') AS "deptName",
        COALESCE(p."attendanceDate", r."localDate") AS "attendanceDate",
        COALESCE(p."shiftCode", 'RAW_NO_PAYROLL'::VARCHAR(50)) AS "shiftCode",
        COALESCE(p."punchStatusFlag", 'RAW_ONLY'::VARCHAR(50)) AS "punchStatusFlag",
        COALESCE(r."rawPunchCount", 0) AS "rawPunchCount",
        COALESCE(r."rawSpanMin", 0) AS "rawSpanMin",
        COALESCE(r."distinctDeviceCount", 0) AS "distinctDeviceCount",
        COALESCE(p."totalWorkingMin", 0) AS "paidMin",
        COALESCE(p."otMin", 0) AS "paidOtMin",
        CASE
            WHEN p."shiftCode" ILIKE '%TX%'
             AND e."employeeCode" NOT IN ('PMK00018', 'PMK00062')
             AND COALESCE(r."rawPunchCount", 0) IN (4, 5)
             AND COALESCE(p."totalWorkingMin", 0) >= 600
             AND (COALESCE(r."rawSpanMin", 0) < 450 OR COALESCE(r."hasShortExtraGap", FALSE))
            THEN 1 ELSE 0
        END AS "sigTxPunchPadding",
        CASE WHEN COALESCE(r."hasDebounceEdge", FALSE) THEN 1 ELSE 0 END AS "sigDebounceEdge",
        CASE WHEN COALESCE(r."hasDeviceVelocity", FALSE) THEN 1 ELSE 0 END AS "sigDeviceVelocity",
        CASE WHEN COALESCE(r."hasCoPunchPair", FALSE) THEN 1 ELSE 0 END AS "sigCoPunchPair",
        CASE
            WHEN e."employeeCode" IN ('PMK00018', 'PMK00062')
             AND COALESCE(p."totalWorkingMin", 0) >= 600
             AND e."deviceEmployeeCode" IS NOT NULL
             AND (COALESCE(r."rawPunchCount", 0) <= 1 OR COALESCE(r."rawSpanMin", 0) < 240)
            THEN 1 ELSE 0
        END AS "sigFixed10hThin",
        CASE
            WHEN p."punchStatusFlag" IN (
                'Excess Punches', 'Missed Clock In', 'Missed Clock Out',
                'Missed Final Clock Out', 'Overlapping Shifts', '> 2 Shifts'
            )
              OR (e."deviceEmployeeCode" IS NOT NULL AND COALESCE(r."rawPunchCount", 0) = 0 AND COALESCE(p."totalWorkingMin", 0) > 0)
            THEN 1 ELSE 0
        END AS "sigPunchError",
        r."firstRawDate",
        r."lastRawDate"
    FROM EmpDayRaw r
    JOIN hr."vwEmployeeCurrent" e ON e."deviceEmployeeCode" = r."deviceEmployeeCode"
    LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    FULL OUTER JOIN hr."vwPayrollCurrent" p
      ON p."employeeId" = e."employeeId"
     AND p."attendanceDate" = r."localDate"
    WHERE e."employeeId" IS NOT NULL
      AND e."employeeCode" NOT LIKE 'DEMO%'
),
Scored AS (
    SELECT
        bs.*,
        LEAST(100, bs."sigTxPunchPadding" * 30 + bs."sigDebounceEdge" * 15 + bs."sigDeviceVelocity" * 35 + bs."sigCoPunchPair" * 20 + bs."sigFixed10hThin" * 30 + bs."sigPunchError" * 20)::INTEGER AS "riskScore",
        ARRAY_TO_STRING(
            ARRAY_REMOVE(ARRAY[
                CASE WHEN bs."sigTxPunchPadding" = 1 THEN 'TX_PUNCH_PADDING' END,
                CASE WHEN bs."sigDebounceEdge" = 1 THEN 'DEBOUNCE_EDGE' END,
                CASE WHEN bs."sigDeviceVelocity" = 1 THEN 'DEVICE_VELOCITY' END,
                CASE WHEN bs."sigCoPunchPair" = 1 THEN 'CO_PUNCH_PAIR' END,
                CASE WHEN bs."sigFixed10hThin" = 1 THEN 'FIXED10H_THIN' END,
                CASE WHEN bs."sigPunchError" = 1 THEN 'BR002_EXCESS_OR_MISSING' END
            ], NULL),
            ','
        ) AS "signalCodes"
    FROM BaseSignals bs
)
SELECT
    s."signalRowId", s."employeeCode", s."displayName", s."branchCode", s."deptName",
    s."attendanceDate", s."shiftCode", s."punchStatusFlag", s."rawPunchCount", s."rawSpanMin",
    s."distinctDeviceCount", s."paidMin", s."paidOtMin",
    GREATEST(0, s."paidMin" - s."rawSpanMin")::INTEGER AS "estimatedBenefitMin",
    s."riskScore",
    CASE WHEN s."riskScore" >= 60 THEN 'HIGH' WHEN s."riskScore" >= 30 THEN 'MED' WHEN s."riskScore" > 0 THEN 'LOW' ELSE 'NONE' END AS "riskTier",
    CASE
        WHEN (s."sigTxPunchPadding" + s."sigDebounceEdge" + s."sigDeviceVelocity" + s."sigCoPunchPair") > 0 THEN 'FRAUD_REVIEW'
        WHEN s."sigFixed10hThin" = 1 THEN 'POLICY_REVIEW'
        WHEN s."sigPunchError" = 1 THEN 'ERROR'
        ELSE 'CLEAN'
    END AS "riskClass",
    s."signalCodes", s."firstRawDate", s."lastRawDate", TRUE AS "partialCoverage"
FROM Scored s
WHERE s."riskScore" > 0;

CREATE OR REPLACE VIEW hr."vwPunchReviewQueue" AS
WITH DayWorst AS (
    SELECT
        p."employeeId",
        p."attendanceDate",
        BOOL_OR(p."punchStatusFlag" IS NULL OR BTRIM(p."punchStatusFlag") = '' OR p."punchStatusFlag" NOT IN ('Paired Punches', '4 Punches')) AS "hasAttentionFlag",
        BOOL_OR(p."totalWorkingMin" <= 0 OR p."totalWorkingMin" > 960) AS "hasAbnormalMinutes",
        SUM(p."totalWorkingMin")::INTEGER AS "dayTotalMin",
        SUM(p."dayMin")::INTEGER AS "dayDayMin",
        SUM(p."nightMin")::INTEGER AS "dayNightMin",
        SUM(p."otMin")::INTEGER AS "dayOtMin",
        MAX(p."totalWorkingMin")::INTEGER AS "dayMaxShiftMin"
    FROM hr."vwPayrollCurrent" p
    GROUP BY p."employeeId", p."attendanceDate"
),
DayRawPunches AS (
    SELECT
        e."employeeId",
        (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "attendanceDate",
        COUNT(*)::INTEGER AS "rawPunchCount"
    FROM hr."corePunch" c
    JOIN hr."vwEmployeeCurrent" e ON e."deviceEmployeeCode" = c."deviceEmployeeCode"
    WHERE c."punchSource" = 'MITA'
    GROUP BY e."employeeId", (c."punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE
),
DayFraud AS (
    SELECT DISTINCT f."employeeCode", f."attendanceDate"
    FROM hr."vwFraudSignals" f
    WHERE f."riskTier" IN ('MED', 'HIGH')
      AND NOT (
          f."employeeCode" IN ('PMK00018', 'PMK00062')
          AND f."signalCodes" IN ('FIXED10H_THIN', 'FIXED10H_THIN,BR002_EXCESS_OR_MISSING')
      )
),
DayAuto10h AS (
    SELECT e."employeeId", dw."attendanceDate"
    FROM DayWorst dw
    JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = dw."employeeId"
    JOIN DayRawPunches dr ON dr."employeeId" = dw."employeeId" AND dr."attendanceDate" = dw."attendanceDate"
    WHERE e."employeeCode" IN ('PMK00018', 'PMK00062')
      AND dr."rawPunchCount" >= 1
      AND dw."dayTotalMin" = 600
      AND dw."dayDayMin" = 480
      AND dw."dayOtMin" = 120
      AND dw."dayNightMin" = 0
      AND dw."dayMaxShiftMin" = 600
),
PendingAdj AS (
    SELECT DISTINCT a."employeeId", a."attendanceDate"
    FROM hr."corePunchAdjustment" a
    WHERE a."validToDate" IS NULL AND a."statusCode" = 'PROPOSED'
)
SELECT
    p."payrollFinalId" AS "riskRowId",
    p."attendanceDate",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    p."shiftCode",
    p."totalWorkingMin",
    p."punchStatusFlag",
    CASE WHEN e."employeeCode" LIKE 'DEMO%' THEN 'DEMO' ELSE 'PAYROLL' END AS "dataKind",
    CASE
        WHEN df."employeeCode" IS NOT NULL AND dw."hasAttentionFlag" AND a10."employeeId" IS NULL THEN 'ATTENTION'
        WHEN df."employeeCode" IS NOT NULL THEN 'ESCALATION'
        WHEN a10."employeeId" IS NOT NULL THEN 'GOOD'
        WHEN dw."hasAttentionFlag" THEN 'ATTENTION'
        WHEN dw."hasAbnormalMinutes" THEN 'ESCALATION'
        ELSE 'GOOD'
    END AS "reviewTier",
    CASE
        WHEN df."employeeCode" IS NOT NULL AND dw."hasAttentionFlag" AND a10."employeeId" IS NULL THEN COALESCE(NULLIF(BTRIM(p."punchStatusFlag"), ''), 'MIXED_DAY_EXCEPTION')::VARCHAR(50)
        WHEN df."employeeCode" IS NOT NULL THEN 'FRAUD_OR_POLICY_SIGNAL'
        WHEN a10."employeeId" IS NOT NULL THEN 'BRD_AUTO_10H'
        WHEN p."punchStatusFlag" IS NULL OR BTRIM(p."punchStatusFlag") = '' THEN 'MISSING_FLAG'
        WHEN p."punchStatusFlag" NOT IN ('Paired Punches', '4 Punches') THEN p."punchStatusFlag"
        WHEN dw."hasAttentionFlag" THEN 'MIXED_DAY_EXCEPTION'
        WHEN p."totalWorkingMin" <= 0 THEN 'ZERO_MINUTES'
        WHEN p."totalWorkingMin" > 960 THEN 'OVER_16H'
        ELSE 'CLEAN'
    END AS "reviewReason",
    (pa."employeeId" IS NOT NULL) AS "hasPendingAdjustment",
    (COALESCE(per."periodStatus", 'UNKNOWN') IN ('OPEN', 'REOPENED')) AS "isPeriodOpen",
    p."calculatedDate"
FROM hr."vwPayrollCurrent" p
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = p."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
JOIN DayWorst dw ON dw."employeeId" = p."employeeId" AND dw."attendanceDate" = p."attendanceDate"
LEFT JOIN DayAuto10h a10 ON a10."employeeId" = p."employeeId" AND a10."attendanceDate" = p."attendanceDate"
LEFT JOIN DayFraud df ON df."employeeCode" = e."employeeCode" AND df."attendanceDate" = p."attendanceDate"
LEFT JOIN PendingAdj pa ON pa."employeeId" = p."employeeId" AND pa."attendanceDate" = p."attendanceDate"
LEFT JOIN hr."corePayrollPeriod" per ON per."periodMonth" = DATE_TRUNC('month', p."attendanceDate")::DATE;

CREATE OR REPLACE VIEW hr."vwFounderCockpit" AS
SELECT
    (SELECT COUNT(*)::INTEGER FROM hr."coreBranch" WHERE "isActive" = TRUE) AS "branchCount",
    (SELECT COUNT(*)::INTEGER FROM hr."vwEmployeeCurrent" WHERE "isActive" = TRUE) AS "activeEmployeeCount",
    (SELECT COUNT(*)::INTEGER FROM hr."vwEmployeeCurrent" WHERE "isActive" = TRUE AND "employeeCode" LIKE 'DEMO%') AS "syntheticEmployeeCount",
    (SELECT COUNT(*)::INTEGER FROM hr."corePunch" WHERE "punchSource" = 'MITA' AND "deviceEmployeeCode" NOT LIKE '900%') AS "rawMitaPunchCount",
    (SELECT COUNT(*)::INTEGER FROM hr."corePunch" WHERE "deviceEmployeeCode" LIKE '900%') AS "syntheticPunchCount",
    (SELECT COUNT(*)::INTEGER FROM hr."vwPayrollCurrent") AS "calculatedPayrollRows",
    (SELECT COUNT(*)::INTEGER FROM hr."vwPunchReviewQueue" WHERE "reviewTier" = 'ATTENTION') AS "flaggedRiskCount",
    (SELECT COUNT(*)::INTEGER FROM hr."corePayrollPeriod" WHERE "periodStatus" = 'OPEN') AS "openPeriodCount",
    (SELECT MAX("reportedDate") FROM hr."coreAgentHeartbeat") AS "latestHeartbeatDate",
    (SELECT "status" FROM hr."coreAgentHeartbeat" ORDER BY "reportedDate" DESC, "heartbeatId" DESC LIMIT 1) AS "latestHeartbeatStatus",
    NOW() AS "snapshotDate";

-- Ownership & least-privilege grants
ALTER VIEW hr."vwEmployeeCurrent" OWNER TO hr_owner;
ALTER VIEW hr."vwShiftTemplateCurrent" OWNER TO hr_owner;
ALTER VIEW hr."vwPayrollCurrent" OWNER TO hr_owner;
ALTER VIEW hr."vwMitaChangeLog" OWNER TO hr_owner;
ALTER VIEW hr."vwEmployeeDirectory" OWNER TO hr_owner;
ALTER VIEW hr."vwDailyAttendance" OWNER TO hr_owner;
ALTER VIEW hr."vwBranchSummary" OWNER TO hr_owner;
ALTER VIEW hr."vwEmployeeSummary" OWNER TO hr_owner;
ALTER VIEW hr."vwEffectivePunch" OWNER TO hr_owner;
ALTER VIEW hr."vwAdjustmentInbox" OWNER TO hr_owner;
ALTER VIEW hr."vwAdjustmentHistory" OWNER TO hr_owner;
ALTER VIEW hr."vwFraudSignals" OWNER TO hr_owner;
ALTER VIEW hr."vwPunchReviewQueue" OWNER TO hr_owner;
ALTER VIEW hr."vwFounderCockpit" OWNER TO hr_owner;

GRANT SELECT ON
    hr."vwEmployeeCurrent",
    hr."vwShiftTemplateCurrent",
    hr."vwPayrollCurrent",
    hr."vwMitaChangeLog",
    hr."vwEmployeeDirectory",
    hr."vwDailyAttendance",
    hr."vwBranchSummary",
    hr."vwEmployeeSummary",
    hr."vwEffectivePunch",
    hr."vwAdjustmentInbox",
    hr."vwAdjustmentHistory",
    hr."vwFraudSignals",
    hr."vwPunchReviewQueue",
    hr."vwFounderCockpit"
TO hr_app;
