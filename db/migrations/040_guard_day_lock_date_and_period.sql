-- 040_guard_day_lock_date_and_period.sql
-- Hardens BOTH hr."fnToggleScheduleDayLock" and hr."fnToggleAttendanceDayLock":
--   1. Only allow lock/unlock on dates strictly BEFORE today (Asia/Ho_Chi_Minh).
--   2. Block BOTH lock and unlock inside any LOCKED payroll period.
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

CREATE OR REPLACE FUNCTION hr."fnToggleScheduleDayLock"(
    p_branch_code     VARCHAR,
    p_attendance_date DATE,
    p_lock            BOOLEAN,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS TABLE (
    "branchCode"     VARCHAR,
    "attendanceDate" DATE,
    "isLocked"       BOOLEAN,
    "actionCode"     VARCHAR,
    "actorEmail"     VARCHAR,
    "actionDate"     TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30);
    v_email     VARCHAR(120);
    v_bc        VARCHAR(20);
    v_bid       INTEGER;
    v_period_st VARCHAR(20);
    v_now       TIMESTAMPTZ := clock_timestamp();
    v_today_vn  DATE := (clock_timestamp() AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE;
    v_action    VARCHAR(10);
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Chỉ FOUNDER (Admin) hoặc HR mới có quyền khóa/mở khóa ngày.'
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;
    IF p_attendance_date IS NULL OR p_attendance_date >= v_today_vn THEN
        RAISE EXCEPTION 'Chỉ được khóa/mở khóa các ngày trước hôm nay (< %).', v_today_vn
            USING ERRCODE = '22023';
    END IF;

    v_bc := UPPER(BTRIM(COALESCE(p_branch_code, '')));
    SELECT b."branchId" INTO v_bid
    FROM hr."coreBranch" b
    WHERE UPPER(b."branchCode") = v_bc;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy chi nhánh %.', v_bc
            USING ERRCODE = 'P0002';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương tháng % đã chốt khóa (LOCKED). Không thể thay đổi khóa ngày.',
            TO_CHAR(DATE_TRUNC('month', p_attendance_date)::DATE, 'MM/YYYY')
            USING ERRCODE = '55000';
    END IF;

    v_action := CASE WHEN p_lock THEN 'LOCK' ELSE 'UNLOCK' END;

    INSERT INTO hr."coreScheduleDayLock" (
        "branchId", "attendanceDate", "isLocked",
        "lockedBy", "lockedDate", "unlockedBy", "unlockedDate"
    ) VALUES (
        v_bid, p_attendance_date, p_lock,
        CASE WHEN p_lock THEN v_email ELSE NULL END,
        CASE WHEN p_lock THEN v_now ELSE NULL END,
        CASE WHEN NOT p_lock THEN v_email ELSE NULL END,
        CASE WHEN NOT p_lock THEN v_now ELSE NULL END
    )
    ON CONFLICT ON CONSTRAINT "coreScheduleDayLock_pkey" DO UPDATE SET
        "isLocked"     = p_lock,
        "lockedBy"     = CASE WHEN p_lock THEN v_email ELSE hr."coreScheduleDayLock"."lockedBy" END,
        "lockedDate"   = CASE WHEN p_lock THEN v_now ELSE hr."coreScheduleDayLock"."lockedDate" END,
        "unlockedBy"   = CASE WHEN NOT p_lock THEN v_email ELSE hr."coreScheduleDayLock"."unlockedBy" END,
        "unlockedDate" = CASE WHEN NOT p_lock THEN v_now ELSE hr."coreScheduleDayLock"."unlockedDate" END;

    INSERT INTO hr."coreScheduleDayLockAudit" (
        "branchId", "attendanceDate", "actionCode", "actorEmail", "actorRole"
    ) VALUES (
        v_bid, p_attendance_date, v_action, v_email, v_role
    );

    RETURN QUERY SELECT v_bc, p_attendance_date, p_lock, v_action, v_email, v_now;
END $$;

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
    v_role      VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := BTRIM(COALESCE(p_actor_email, ''));
    v_grp       VARCHAR(20) := UPPER(BTRIM(COALESCE(NULLIF(p_schedule_group, ''), 'ALL')));
    v_reason    TEXT := NULLIF(BTRIM(COALESCE(p_reason, '')), '');
    v_now       TIMESTAMPTZ := clock_timestamp();
    v_today_vn  DATE := (clock_timestamp() AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE;
    v_period_st VARCHAR(20);
    v_row       hr."coreAttendanceDayLock"%ROWTYPE;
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
    IF p_attendance_date IS NULL OR p_attendance_date >= v_today_vn THEN
        RAISE EXCEPTION 'Chỉ được khóa/mở khóa ngày chấm công trước hôm nay (< %).', v_today_vn
            USING ERRCODE = '22023';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương tháng % đã chốt khóa (LOCKED). Không thể thay đổi khóa ngày.',
            TO_CHAR(DATE_TRUNC('month', p_attendance_date)::DATE, 'MM/YYYY')
            USING ERRCODE = '55000';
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
