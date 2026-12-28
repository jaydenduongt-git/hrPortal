-- 036_attendance_day_lock.sql
-- Adds attendance-day lock (separate from schedule-day lock) with append-only audit trail,
-- SECURITY DEFINER toggle RPC (HR/FOUNDER only), DB-level trigger guard blocking edits on
-- locked days, and read-only view hr."vwAttendanceDayLock".
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

CREATE TABLE IF NOT EXISTS hr."coreAttendanceDayLock" (
    "attendanceDate" DATE NOT NULL,
    "scheduleGroup"  VARCHAR(20) NOT NULL DEFAULT 'ALL'
                     CHECK ("scheduleGroup" IN ('ALL', 'KHO_HANG', 'BAN_HANG')),
    "isLocked"       BOOLEAN NOT NULL DEFAULT TRUE,
    "lockedBy"       VARCHAR(120) NOT NULL,
    "lockedRole"     VARCHAR(30) NOT NULL,
    "lockedDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    "reason"         TEXT,
    "revision"       INTEGER NOT NULL DEFAULT 1 CHECK ("revision" >= 1),
    PRIMARY KEY ("attendanceDate", "scheduleGroup")
);

CREATE TABLE IF NOT EXISTS hr."coreAttendanceDayLockAudit" (
    "auditId"        BIGSERIAL PRIMARY KEY,
    "attendanceDate" DATE NOT NULL,
    "scheduleGroup"  VARCHAR(20) NOT NULL,
    "actionCode"     VARCHAR(16) NOT NULL CHECK ("actionCode" IN ('LOCK', 'UNLOCK')),
    "reason"         TEXT,
    "actorEmail"     VARCHAR(120) NOT NULL,
    "actorRole"      VARCHAR(30) NOT NULL,
    "actionDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS "ixAttendanceDayLockAuditDate"
    ON hr."coreAttendanceDayLockAudit" ("attendanceDate" DESC, "actionDate" DESC);

-- Read-only view for portal UI (app/db.py strictly reads vw*/fn* only)
CREATE OR REPLACE VIEW hr."vwAttendanceDayLock" AS
SELECT
    l."attendanceDate",
    l."scheduleGroup",
    l."isLocked",
    l."lockedBy",
    l."lockedRole",
    l."lockedDate",
    l."reason",
    l."revision"
FROM hr."coreAttendanceDayLock" l
ORDER BY l."attendanceDate" DESC, l."scheduleGroup";

GRANT SELECT ON hr."vwAttendanceDayLock" TO hr_portal_ro, hr_portal_rw;

-- Helper: check if an attendance day (ALL or specific group) is currently locked
CREATE OR REPLACE FUNCTION hr."fnIsAttendanceDayLocked"(
    p_attendance_date DATE,
    p_schedule_group  VARCHAR DEFAULT 'ALL'
)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM hr."coreAttendanceDayLock" l
        WHERE l."attendanceDate" = p_attendance_date
          AND l."isLocked" = TRUE
          AND l."scheduleGroup" IN ('ALL', UPPER(BTRIM(COALESCE(NULLIF(p_schedule_group, ''), 'ALL'))))
    );
$$;

-- SECURITY DEFINER RPC: lock or unlock an attendance day (HR or FOUNDER only)
CREATE OR REPLACE FUNCTION hr."fnToggleAttendanceDayLock"(
    p_attendance_date DATE,
    p_schedule_group  VARCHAR,
    p_is_locked       BOOLEAN,
    p_reason          TEXT,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS TABLE (
    "attendanceDate" DATE,
    "scheduleGroup"  VARCHAR,
    "isLocked"       BOOLEAN,
    "revision"       INTEGER,
    "lockedBy"       VARCHAR,
    "lockedDate"     TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
#variable_conflict use_column
DECLARE
    v_role   VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_email  VARCHAR(120) := BTRIM(COALESCE(p_actor_email, ''));
    v_grp    VARCHAR(20) := UPPER(BTRIM(COALESCE(NULLIF(p_schedule_group, ''), 'ALL')));
    v_reason TEXT := NULLIF(BTRIM(COALESCE(p_reason, '')), '');
    v_now    TIMESTAMPTZ := clock_timestamp();
    v_row    hr."coreAttendanceDayLock"%ROWTYPE;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Chỉ HR hoặc Founder mới được khóa/mở khóa ngày chấm công.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF v_grp NOT IN ('ALL', 'KHO_HANG', 'BAN_HANG') THEN
        RAISE EXCEPTION 'Bộ phận không hợp lệ: %', v_grp USING ERRCODE = '22023';
    END IF;
    IF p_attendance_date IS NULL THEN
        RAISE EXCEPTION 'Thiếu ngày chấm công.' USING ERRCODE = '22023';
    END IF;

    INSERT INTO hr."coreAttendanceDayLock" (
        "attendanceDate", "scheduleGroup", "isLocked", "lockedBy", "lockedRole", "lockedDate", "reason", "revision"
    )
    VALUES (
        p_attendance_date, v_grp, p_is_locked, v_email, v_role, v_now, v_reason, 1
    )
    ON CONFLICT ("attendanceDate", "scheduleGroup") DO UPDATE
    SET "isLocked" = EXCLUDED."isLocked",
        "lockedBy" = EXCLUDED."lockedBy",
        "lockedRole" = EXCLUDED."lockedRole",
        "lockedDate" = EXCLUDED."lockedDate",
        "reason" = EXCLUDED."reason",
        "revision" = hr."coreAttendanceDayLock"."revision" + 1
    RETURNING * INTO v_row;

    INSERT INTO hr."coreAttendanceDayLockAudit" (
        "attendanceDate", "scheduleGroup", "actionCode", "reason", "actorEmail", "actorRole", "actionDate"
    )
    VALUES (
        p_attendance_date,
        v_grp,
        CASE WHEN p_is_locked THEN 'LOCK' ELSE 'UNLOCK' END,
        v_reason,
        v_email,
        v_role,
        v_now
    );

    RETURN QUERY SELECT
        v_row."attendanceDate",
        v_row."scheduleGroup",
        v_row."isLocked",
        v_row."revision",
        v_row."lockedBy",
        v_row."lockedDate";
END;
$$;

-- DB-level trigger guard: block new decisions/approvals on a LOCKED attendance day
CREATE OR REPLACE FUNCTION hr."fnGuardAttendanceDayLock"()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
#variable_conflict use_column
DECLARE
    v_date DATE := COALESCE(NEW."attendanceDate", OLD."attendanceDate");
BEGIN
    IF hr."fnIsAttendanceDayLocked"(v_date, 'ALL') THEN
        RAISE EXCEPTION 'Ngày chấm công % đã bị khóa. Vui lòng mở khóa trước khi chỉnh sửa.', v_date
            USING ERRCODE = '42501';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$;

DROP TRIGGER IF EXISTS "trGuardAttendanceDayLock" ON hr."coreAttendanceReviewDecision";
CREATE TRIGGER "trGuardAttendanceDayLock"
    BEFORE INSERT OR UPDATE ON hr."coreAttendanceReviewDecision"
    FOR EACH ROW EXECUTE FUNCTION hr."fnGuardAttendanceDayLock"();

REVOKE ALL ON FUNCTION hr."fnIsAttendanceDayLocked"(DATE, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnToggleAttendanceDayLock"(DATE, VARCHAR, BOOLEAN, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnIsAttendanceDayLocked"(DATE, VARCHAR) TO hr_portal_ro, hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnToggleAttendanceDayLock"(DATE, VARCHAR, BOOLEAN, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
