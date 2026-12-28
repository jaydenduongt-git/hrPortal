-- 035_employee_portal_auth_and_my_view.sql
-- Adds dual-mode portal login support (Employee Code + scrypt PIN and Google/Email mapping)
-- on hr."corePortalUser" plus the read-only self-service view hr."vwMyAttendanceDaily"
-- for the mobile-first /my employee portal.
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

-- 1. Extend hr."corePortalUser" with PIN hash + lockout telemetry (zero plaintext PINs)
ALTER TABLE hr."corePortalUser"
    ADD COLUMN IF NOT EXISTS "pinHash"            TEXT,
    ADD COLUMN IF NOT EXISTS "pinFailedCount"     INTEGER NOT NULL DEFAULT 0 CHECK ("pinFailedCount" >= 0),
    ADD COLUMN IF NOT EXISTS "pinLockedUntilDate" TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS "lastLoginDate"      TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS "loginMethod"        VARCHAR(20);

-- 2. Read-only self-service view for /my (one row per employee/day/shift)
CREATE OR REPLACE VIEW hr."vwMyAttendanceDaily" AS
SELECT
    p."employeeCode",
    p."displayName",
    p."employeeNickName",
    p."branchCode",
    p."workBranchCode",
    p."deptName",
    p."attendanceDate",
    date_trunc('month', p."attendanceDate")::DATE AS "periodMonth",
    p."weekDayLabel" AS "dayOfWeek",
    p."shiftCode",
    p."shiftLabel",
    p."startLocal",
    p."endLocal",
    p."punch1",
    p."punch2",
    p."punch3",
    p."punch4",
    p."punchCount",
    p."totalWorkingMin",
    p."dayMin",
    p."nightMin",
    p."otMin",
    p."totalManDay",
    p."lateInMin",
    p."earlyOutMin",
    p."punchStatusFlag",
    p."decisionStatus",
    p."scheduleStatus",
    p."note",
    p."needsAttention"
FROM hr."vwPrelimReview" p;

GRANT SELECT ON hr."vwMyAttendanceDaily" TO hr_portal_ro, hr_portal_rw;

-- 3. SECURITY DEFINER RPCs for dual-mode login (Google/Email & Employee Code + PIN)
CREATE OR REPLACE FUNCTION hr."fnLookupPortalLoginByEmail"(p_email VARCHAR)
RETURNS TABLE (
    "portalUserId" BIGINT,
    "email"        VARCHAR,
    "employeeCode" VARCHAR,
    "displayName"  TEXT,
    "roleCode"     VARCHAR,
    "isActive"     BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_email VARCHAR(200) := LOWER(BTRIM(COALESCE(p_email, '')));
BEGIN
    IF v_email = '' THEN
        RETURN;
    END IF;
    RETURN QUERY
    SELECT
        u."portalUserId",
        u."email",
        COALESCE(e."employeeCode", '')::VARCHAR,
        COALESCE(e."displayName", u."email"::text),
        u."roleCode",
        u."isActive"
    FROM hr."corePortalUser" u
    LEFT JOIN hr."coreEmployee" e ON e."employeeId" = u."employeeId"
    WHERE LOWER(BTRIM(u."email")) = v_email
      AND u."isActive" = TRUE
    LIMIT 1;
END;
$$;

CREATE OR REPLACE FUNCTION hr."fnLookupPortalLoginByCode"(p_employee_code VARCHAR)
RETURNS TABLE (
    "portalUserId"       BIGINT,
    "email"              VARCHAR,
    "employeeCode"       VARCHAR,
    "displayName"        TEXT,
    "roleCode"           VARCHAR,
    "isActive"           BOOLEAN,
    "pinHash"            TEXT,
    "pinFailedCount"     INTEGER,
    "pinLockedUntilDate" TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_code VARCHAR(50) := UPPER(BTRIM(COALESCE(p_employee_code, '')));
BEGIN
    IF v_code = '' THEN
        RETURN;
    END IF;
    RETURN QUERY
    SELECT
        u."portalUserId",
        u."email",
        e."employeeCode"::VARCHAR,
        e."displayName",
        u."roleCode",
        u."isActive",
        u."pinHash",
        u."pinFailedCount",
        u."pinLockedUntilDate"
    FROM hr."corePortalUser" u
    INNER JOIN hr."coreEmployee" e ON e."employeeId" = u."employeeId"
    WHERE UPPER(BTRIM(e."employeeCode")) = v_code
      AND u."isActive" = TRUE
    LIMIT 1;
END;
$$;

CREATE OR REPLACE FUNCTION hr."fnRecordPortalLoginResult"(
    p_portal_user_id BIGINT,
    p_success        BOOLEAN,
    p_method         VARCHAR
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_method VARCHAR(20) := UPPER(BTRIM(COALESCE(p_method, '')));
    v_now    TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF p_portal_user_id IS NULL THEN
        RETURN;
    END IF;
    IF p_success THEN
        UPDATE hr."corePortalUser"
        SET "pinFailedCount" = 0,
            "pinLockedUntilDate" = NULL,
            "lastLoginDate" = v_now,
            "loginMethod" = NULLIF(v_method, ''),
            "updatedDate" = v_now
        WHERE "portalUserId" = p_portal_user_id;
    ELSE
        UPDATE hr."corePortalUser"
        SET "pinFailedCount" = "pinFailedCount" + 1,
            "pinLockedUntilDate" = CASE
                WHEN "pinFailedCount" + 1 >= 5 THEN v_now + interval '15 minutes'
                ELSE "pinLockedUntilDate"
            END,
            "updatedDate" = v_now
        WHERE "portalUserId" = p_portal_user_id;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION hr."fnSetPortalUserPin"(
    p_employee_code VARCHAR,
    p_pin_hash      TEXT,
    p_email         VARCHAR,
    p_role_code     VARCHAR,
    p_actor_email   VARCHAR,
    p_actor_role    VARCHAR
)
RETURNS TABLE (
    "portalUserId" BIGINT,
    "employeeCode" VARCHAR,
    "email"        VARCHAR,
    "roleCode"     VARCHAR
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_actor_role VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_code       VARCHAR(50) := UPPER(BTRIM(COALESCE(p_employee_code, '')));
    v_role       VARCHAR(30) := UPPER(BTRIM(COALESCE(NULLIF(p_role_code, ''), 'EMPLOYEE')));
    v_email      VARCHAR(200);
    v_emp_id     BIGINT;
    v_uid        BIGINT;
    v_now        TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_actor_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Chỉ Founder hoặc HR mới được cấp/đặt lại PIN nhân viên.' USING ERRCODE = '42501';
    END IF;
    IF v_role NOT IN ('EMPLOYEE', 'AUDITOR', 'HR', 'OPS_PAYROLL', 'FOUNDER') THEN
        RAISE EXCEPTION 'Vai trò không hợp lệ: %', v_role USING ERRCODE = '22023';
    END IF;
    IF v_code = '' THEN
        RAISE EXCEPTION 'Thiếu mã nhân viên.' USING ERRCODE = '22023';
    END IF;
    SELECT e."employeeId" INTO v_emp_id
    FROM hr."coreEmployee" e
    WHERE UPPER(BTRIM(e."employeeCode")) = v_code
      AND upper_inf(e."validPeriod")
    LIMIT 1;
    IF v_emp_id IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên: %', v_code USING ERRCODE = '22023';
    END IF;
    v_email := LOWER(BTRIM(COALESCE(NULLIF(p_email, ''), v_code || '@local.pmk')));
    INSERT INTO hr."corePortalUser" ("email", "employeeId", "roleCode", "pinHash", "isActive", "createdDate", "updatedDate")
    VALUES (v_email, v_emp_id, v_role, NULLIF(p_pin_hash, ''), TRUE, v_now, v_now)
    ON CONFLICT ("email") DO UPDATE
    SET "employeeId" = EXCLUDED."employeeId",
        "roleCode" = EXCLUDED."roleCode",
        "pinHash" = COALESCE(EXCLUDED."pinHash", hr."corePortalUser"."pinHash"),
        "pinFailedCount" = 0,
        "pinLockedUntilDate" = NULL,
        "isActive" = TRUE,
        "updatedDate" = v_now
    RETURNING hr."corePortalUser"."portalUserId" INTO v_uid;

    RETURN QUERY SELECT v_uid, v_code, v_email, v_role;
END;
$$;

REVOKE ALL ON FUNCTION hr."fnLookupPortalLoginByEmail"(VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnLookupPortalLoginByCode"(VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnRecordPortalLoginResult"(BIGINT, BOOLEAN, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnSetPortalUserPin"(VARCHAR, TEXT, VARCHAR, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION hr."fnLookupPortalLoginByEmail"(VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnLookupPortalLoginByCode"(VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnRecordPortalLoginResult"(BIGINT, BOOLEAN, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnSetPortalUserPin"(VARCHAR, TEXT, VARCHAR, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
