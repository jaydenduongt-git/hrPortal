-- 015_slot_rotation_scheduler.sql
-- Flexible, deterministic 12-week slot-rotation scheduler in PostgreSQL 18.
-- Fixes exCoreShiftRestBlock (which falsely blocked BR-01 adjacent shifts & split shifts).
-- Uses elapsed Mondays from anchorMonday (100% immune to ISO Week 53 -> Week 1 rollover!).
-- Zero code changes needed to add new branches (CN5+), depts, or cycle lengths (1..12 weeks).
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 1. Fix hr."coreShiftAssignment": real overlap exclusion only + scheduling/approval columns
ALTER TABLE hr."coreShiftAssignment"
    DROP CONSTRAINT IF EXISTS "exCoreShiftRestBlock";

ALTER TABLE hr."coreShiftAssignment"
    ADD COLUMN IF NOT EXISTS "slotId"             INTEGER,
    ADD COLUMN IF NOT EXISTS "workBranchId"       INTEGER REFERENCES hr."coreBranch" ("branchId"),
    ADD COLUMN IF NOT EXISTS "coversAssignmentId" BIGINT,
    ADD COLUMN IF NOT EXISTS "allowEarly"         BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS "allowLate"          BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS "extraShiftFlag"     BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS "approvedBy"         VARCHAR(120),
    ADD COLUMN IF NOT EXISTS "approvedDate"       TIMESTAMPTZ;

-- Allow 'COVER' origin alongside existing values
DO $$
DECLARE
    v_con TEXT;
BEGIN
    SELECT conname INTO v_con
    FROM pg_constraint
    WHERE conrelid = 'hr."coreShiftAssignment"'::regclass
      AND contype = 'c'
      AND pg_get_constraintdef(oid) LIKE '%origin%';
    IF v_con IS NOT NULL THEN
        EXECUTE format('ALTER TABLE hr."coreShiftAssignment" DROP CONSTRAINT %I', v_con);
    END IF;
    ALTER TABLE hr."coreShiftAssignment"
        ADD CONSTRAINT "ckShiftAssignmentOrigin"
        CHECK ("origin" IN ('ROTATION', 'SWAP', 'COVER', 'PICKUP', 'EXTRA', 'OVERRIDE'));
END $$;

-- Real overlap exclusion on "period" ONLY (allows BR-01 touching shifts 11-18 + 18-22!)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'exCoreShiftNoOverlap'
    ) THEN
        ALTER TABLE hr."coreShiftAssignment"
            ADD CONSTRAINT "exCoreShiftNoOverlap"
            EXCLUDE USING gist (
                "versionId" WITH =,
                "employeeId" WITH =,
                "period" WITH &&
            );
    END IF;
END $$;

-- 2. Flexible Rotation Slot Roster (replaces Excel 'Danh mục' tab)
CREATE TABLE IF NOT EXISTS hr."coreRotationSlot" (
    "slotId"          SERIAL PRIMARY KEY,
    "branchId"        INTEGER NOT NULL REFERENCES hr."coreBranch" ("branchId"),
    "deptCode"        VARCHAR(30) NOT NULL,
    "slotNo"          INTEGER NOT NULL CHECK ("slotNo" BETWEEN 1 AND 12),
    "groupSize"       INTEGER NOT NULL DEFAULT 1 CHECK ("groupSize" BETWEEN 1 AND 12),
    "fixedTemplateId" INTEGER REFERENCES hr."coreShiftTemplate" ("templateId"),
    "isActive"        BOOLEAN NOT NULL DEFAULT TRUE,
    "createdDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE ("branchId", "deptCode", "slotNo")
);

CREATE TABLE IF NOT EXISTS hr."coreSlotHolder" (
    "holderId"        BIGSERIAL PRIMARY KEY,
    "slotId"          INTEGER NOT NULL REFERENCES hr."coreRotationSlot" ("slotId"),
    "employeeId"      BIGINT NOT NULL,
    "effectivePeriod" DATERANGE NOT NULL DEFAULT daterange(DATE '2026-01-01', NULL, '[)')
                      CHECK (NOT isempty("effectivePeriod")),
    "assignedBy"      VARCHAR(120),
    "assignedDate"    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT "uxSlotHolderSlotTemporal"
        UNIQUE ("slotId", "effectivePeriod" WITHOUT OVERLAPS),
    CONSTRAINT "uxSlotHolderEmpTemporal"
        UNIQUE ("employeeId", "effectivePeriod" WITHOUT OVERLAPS)
);

DROP TRIGGER IF EXISTS "trEmpRefSlotHolder" ON hr."coreSlotHolder";
CREATE TRIGGER "trEmpRefSlotHolder"
    BEFORE INSERT OR UPDATE OF "employeeId" ON hr."coreSlotHolder"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

-- 3. Data-driven Rotation Patterns (replaces Excel 'Nguyên tắc' tab; cycleWeeks 1..12)
CREATE TABLE IF NOT EXISTS hr."coreRotationPattern" (
    "patternId"       BIGSERIAL PRIMARY KEY,
    "patternCode"     VARCHAR(60) NOT NULL,
    "branchId"        INTEGER NOT NULL REFERENCES hr."coreBranch" ("branchId"),
    "deptCode"        VARCHAR(30) NOT NULL,
    "groupSize"       INTEGER NOT NULL CHECK ("groupSize" BETWEEN 1 AND 12),
    "cycleWeeks"      INTEGER NOT NULL CHECK ("cycleWeeks" BETWEEN 1 AND 12),
    "cycleWeek"       INTEGER NOT NULL CHECK ("cycleWeek" BETWEEN 1 AND 12),
    "isoDow"          INTEGER NOT NULL CHECK ("isoDow" BETWEEN 1 AND 7),
    "slotNo"          INTEGER NOT NULL CHECK ("slotNo" BETWEEN 1 AND 12),
    "templateId"      INTEGER REFERENCES hr."coreShiftTemplate" ("templateId"), -- NULL = day off
    "coverBranchId"   INTEGER REFERENCES hr."coreBranch" ("branchId"),
    "effectivePeriod" DATERANGE NOT NULL DEFAULT daterange(DATE '2026-01-01', NULL, '[)')
                      CHECK (NOT isempty("effectivePeriod")),
    "createdDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK ("cycleWeek" <= "cycleWeeks"),
    CHECK ("slotNo" <= "groupSize"),
    CONSTRAINT "uxRotationPatternTemporal"
        UNIQUE ("patternCode", "cycleWeek", "isoDow", "slotNo", "effectivePeriod" WITHOUT OVERLAPS)
);

-- 4. Minimum staffing & vacancy priority rules
CREATE TABLE IF NOT EXISTS hr."coreStaffingRule" (
    "ruleId"          SERIAL PRIMARY KEY,
    "branchId"        INTEGER NOT NULL REFERENCES hr."coreBranch" ("branchId"),
    "deptCode"        VARCHAR(30) NOT NULL,
    "minHeadcount"    INTEGER NOT NULL CHECK ("minHeadcount" >= 0),
    "vacancyPriority" TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    "effectivePeriod" DATERANGE NOT NULL DEFAULT daterange(DATE '2026-01-01', NULL, '[)')
                      CHECK (NOT isempty("effectivePeriod")),
    "createdDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

-- 5. Leave requests (subtracted during schedule expansion & cover suggestions)
CREATE TABLE IF NOT EXISTS hr."coreLeaveRequest" (
    "leaveId"      BIGSERIAL PRIMARY KEY,
    "employeeId"   BIGINT NOT NULL,
    "leaveDate"    DATE NOT NULL,
    "leaveType"    VARCHAR(20) NOT NULL DEFAULT 'OFF'
                   CHECK ("leaveType" IN ('OFF', 'ANNUAL', 'SICK', 'PAID_115', 'UNPAID')),
    "statusCode"   VARCHAR(20) NOT NULL DEFAULT 'PENDING'
                   CHECK ("statusCode" IN ('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')),
    "reason"       TEXT,
    "decidedBy"    VARCHAR(120),
    "decidedDate"  TIMESTAMPTZ,
    "createdDate"  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE ("employeeId", "leaveDate")
);

DROP TRIGGER IF EXISTS "trEmpRefLeave" ON hr."coreLeaveRequest";
CREATE TRIGGER "trEmpRefLeave"
    BEFORE INSERT OR UPDATE OF "employeeId" ON hr."coreLeaveRequest"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

-- Add optional horizonDays to coreSchedVersion (reuses existing table!)
ALTER TABLE hr."coreSchedVersion"
    ADD COLUMN IF NOT EXISTS "horizonDays" INTEGER NOT NULL DEFAULT 84;

-- 6. Inter-day >= 12h rest validator (between consecutive days' work envelopes, NOT within split/BR-01 day)
CREATE OR REPLACE FUNCTION hr."fnCheckScheduleRestGap"(p_version_id BIGINT)
RETURNS TABLE (
    "employeeId"     BIGINT,
    "prevDate"       DATE,
    "nextDate"       DATE,
    "restMinutes"    INTEGER
)
LANGUAGE SQL
STABLE
AS $$
    WITH day_span AS (
        SELECT
            a."employeeId",
            (lower(a."period") AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS work_date,
            MIN(lower(a."period")) AS day_start,
            MAX(upper(a."period")) AS day_end
        FROM hr."coreShiftAssignment" a
        WHERE a."versionId" = p_version_id
        GROUP BY a."employeeId", 2
    ),
    pairs AS (
        SELECT
            d."employeeId",
            d.work_date AS prev_date,
            LEAD(d.work_date) OVER (PARTITION BY d."employeeId" ORDER BY d.work_date) AS next_date,
            d.day_end AS prev_end,
            LEAD(d.day_start) OVER (PARTITION BY d."employeeId" ORDER BY d.work_date) AS next_start
        FROM day_span d
    )
    SELECT
        p."employeeId",
        p.prev_date,
        p.next_date,
        ROUND(EXTRACT(EPOCH FROM (p.next_start - p.prev_end)) / 60.0)::INTEGER AS rest_min
    FROM pairs p
    WHERE p.next_date = p.prev_date + 1
      AND p.next_start - p.prev_end < INTERVAL '12 hours';
$$;

-- 7. Deterministic Draft Generator using elapsed Mondays from anchorMonday (Week 53->1 safe!)
CREATE OR REPLACE FUNCTION hr."fnGenerateRotationDraft"(
    p_pattern_code  VARCHAR,
    p_anchor_monday DATE,
    p_cycle_start   DATE,
    p_horizon_days  INTEGER,
    p_actor_email   VARCHAR,
    p_actor_role    VARCHAR
)
RETURNS TABLE (
    "versionId"     BIGINT,
    "assignedCount" INTEGER,
    "cycleWeeks"    INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role       VARCHAR(30);
    v_email      VARCHAR(120);
    v_branch_id  INTEGER;
    v_dept       VARCHAR(30);
    v_cycle_wks  INTEGER;
    v_ver_id     BIGINT;
    v_cnt        INTEGER := 0;
    v_locked     BOOLEAN;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % is not permitted to generate schedules.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF EXTRACT(ISODOW FROM p_anchor_monday) <> 1 THEN
        RAISE EXCEPTION 'anchorMonday % must be a Monday (ISODOW=1).', p_anchor_monday
            USING ERRCODE = '22023';
    END IF;
    IF p_horizon_days < 7 OR p_horizon_days > 84 THEN
        RAISE EXCEPTION 'horizonDays % must be between 7 and 84.', p_horizon_days
            USING ERRCODE = '22023';
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM hr."corePayrollPeriod" pp
        WHERE pp."periodStatus" = 'LOCKED'
          AND pp."periodMonth" >= DATE_TRUNC('month', p_cycle_start)::DATE
          AND pp."periodMonth" < DATE_TRUNC('month', p_cycle_start + (p_horizon_days - 1))::DATE + INTERVAL '1 month'
    ) INTO v_locked;
    IF v_locked THEN
        RAISE EXCEPTION 'Cannot generate schedule overlapping a LOCKED payroll period.'
            USING ERRCODE = '55000';
    END IF;

    SELECT p."branchId", p."deptCode", MAX(p."cycleWeeks")
      INTO v_branch_id, v_dept, v_cycle_wks
    FROM hr."coreRotationPattern" p
    WHERE p."patternCode" = p_pattern_code
      AND p."effectivePeriod" @> p_cycle_start
    GROUP BY p."branchId", p."deptCode"
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Rotation pattern % not found effective on %.', p_pattern_code, p_cycle_start
            USING ERRCODE = 'P0002';
    END IF;

    INSERT INTO hr."coreSchedVersion" (
        "branchId", "periodStart", "horizonDays", "status"
    )
    VALUES (
        v_branch_id, p_cycle_start, p_horizon_days, 'DRAFT'
    )
    RETURNING hr."coreSchedVersion"."versionId" INTO v_ver_id;

    INSERT INTO hr."coreShiftAssignment" (
        "versionId", "employeeId", "templateId", "attendanceDate", "period", "origin", "slotId", "workBranchId"
    )
    SELECT
        v_ver_id,
        h."employeeId",
        pat."templateId",
        gs.d::DATE,
        tstzrange(
            (gs.d::TIMESTAMP + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh',
            ((gs.d::TIMESTAMP + t."startLocal") + MAKE_INTERVAL(mins => t."durationMin")) AT TIME ZONE 'Asia/Ho_Chi_Minh',
            '[)'
        ),
        CASE WHEN pat."coverBranchId" IS NOT NULL THEN 'COVER' ELSE 'ROTATION' END,
        s."slotId",
        COALESCE(pat."coverBranchId", s."branchId")
    FROM generate_series(p_cycle_start, p_cycle_start + (p_horizon_days - 1), INTERVAL '1 day') AS gs(d)
    JOIN hr."coreRotationPattern" pat
      ON pat."patternCode" = p_pattern_code
     AND pat."effectivePeriod" @> gs.d::DATE
     AND pat."isoDow" = EXTRACT(ISODOW FROM gs.d::DATE)::INTEGER
     AND pat."cycleWeek" = (
         ((FLOOR((gs.d::DATE - p_anchor_monday) / 7.0)::INTEGER % v_cycle_wks) + v_cycle_wks) % v_cycle_wks
     ) + 1
     AND pat."templateId" IS NOT NULL
    JOIN hr."coreRotationSlot" s
      ON s."branchId" = pat."branchId"
     AND s."deptCode" = pat."deptCode"
     AND s."slotNo" = pat."slotNo"
     AND s."isActive" = TRUE
    JOIN hr."coreSlotHolder" h
      ON h."slotId" = s."slotId"
     AND h."effectivePeriod" @> gs.d::DATE
    JOIN hr."coreShiftTemplate" t
      ON t."templateId" = pat."templateId"
    WHERE NOT EXISTS (
        SELECT 1 FROM hr."coreLeaveRequest" lr
        WHERE lr."employeeId" = h."employeeId"
          AND lr."leaveDate" = gs.d::DATE
          AND lr."statusCode" = 'APPROVED'
    );
    GET DIAGNOSTICS v_cnt = ROW_COUNT;

    RETURN QUERY SELECT v_ver_id, v_cnt, v_cycle_wks;
END $$;

-- 8. Read-only views for /lich UI & analytics
CREATE OR REPLACE VIEW hr."vwScheduleResolved" AS
SELECT
    a."assignmentId",
    a."versionId",
    v."status" AS "versionStatus",
    (lower(a."period") AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "attendanceDate",
    e."employeeCode",
    e."displayName",
    b."branchCode" AS "workBranchCode",
    s."deptCode",
    s."slotNo",
    t."shiftCode",
    t."startLocal" AS "shiftStartLocal",
    (t."startLocal" + MAKE_INTERVAL(mins => t."durationMin"))::TIME AS "shiftEndLocal",
    a."origin",
    a."allowEarly",
    a."allowLate",
    a."extraShiftFlag",
    a."approvedBy",
    a."approvedDate"
FROM hr."coreShiftAssignment" a
JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
LEFT JOIN hr."coreRotationSlot" s ON s."slotId" = a."slotId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = COALESCE(a."workBranchId", v."branchId")
ORDER BY 4 ASC, b."branchCode" ASC, s."deptCode" ASC, s."slotNo" ASC;

CREATE OR REPLACE VIEW hr."vwStaffingGap" AS
SELECT
    a."versionId",
    r."branchId",
    b."branchCode",
    r."deptCode",
    (lower(a."period") AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "attendanceDate",
    COUNT(DISTINCT a."employeeId")::INTEGER AS "scheduledCount",
    r."minHeadcount",
    GREATEST(0, r."minHeadcount" - COUNT(DISTINCT a."employeeId")::INTEGER) AS "deficitCount",
    r."vacancyPriority"
FROM hr."coreStaffingRule" r
JOIN hr."coreBranch" b ON b."branchId" = r."branchId"
JOIN hr."coreRotationSlot" s ON s."branchId" = r."branchId" AND s."deptCode" = r."deptCode"
JOIN hr."coreShiftAssignment" a ON a."slotId" = s."slotId"
GROUP BY a."versionId", r."branchId", b."branchCode", r."deptCode", 5, r."minHeadcount", r."vacancyPriority";

CREATE OR REPLACE VIEW hr."vwFairness12w" AS
SELECT
    a."versionId",
    v."periodStart" AS "horizonStart",
    (v."periodStart" + (v."horizonDays" - 1))::DATE AS "horizonEnd",
    e."employeeCode",
    e."displayName",
    COUNT(DISTINCT (lower(a."period") AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE)::INTEGER AS "workDays",
    GREATEST(0, v."horizonDays" - COUNT(DISTINCT (lower(a."period") AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE)::INTEGER) AS "offDays",
    COUNT(*) FILTER (WHERE EXTRACT(ISODOW FROM (lower(a."period") AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE) IN (6, 7))::INTEGER AS "weekendShifts"
FROM hr."coreShiftAssignment" a
JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
GROUP BY a."versionId", v."periodStart", v."horizonDays", e."employeeCode", e."displayName"
ORDER BY e."employeeCode" ASC;

-- 9. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreShiftAssignment", hr."coreSchedVersion", hr."coreRotationSlot", hr."coreStaffingRule", hr."coreShiftTemplate", hr."coreBranch" TO hr_owner;
ALTER VIEW hr."vwScheduleResolved" OWNER TO hr_owner;
ALTER VIEW hr."vwStaffingGap" OWNER TO hr_owner;
ALTER VIEW hr."vwFairness12w" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleResolved", hr."vwStaffingGap", hr."vwFairness12w" TO hr_app;

GRANT SELECT, INSERT, UPDATE ON hr."coreSchedVersion", hr."coreShiftAssignment", hr."coreRotationSlot", hr."coreSlotHolder", hr."coreRotationPattern", hr."coreStaffingRule", hr."coreLeaveRequest" TO hr_adjust_owner;
GRANT SELECT ON hr."coreShiftTemplate", hr."corePayrollPeriod" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreSchedVersion_versionId_seq", hr."coreShiftAssignment_assignmentId_seq" TO hr_adjust_owner;

ALTER FUNCTION hr."fnGenerateRotationDraft"(VARCHAR, DATE, DATE, INTEGER, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnGenerateRotationDraft"(VARCHAR, DATE, DATE, INTEGER, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnGenerateRotationDraft"(VARCHAR, DATE, DATE, INTEGER, VARCHAR, VARCHAR) TO hr_portal_rw;
