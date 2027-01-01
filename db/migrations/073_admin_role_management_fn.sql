-- 073_admin_role_management_fn.sql
-- FOUNDER-only Security & Role Management (Single Source of Truth in PostgreSQL):
--   1. Read-only view hr."vwPortalUsersAdmin" (never exposes pinHash).
--   2. SECURITY DEFINER fn hr."fnAdminSetPortalUserRole" owned by hr_adjust_owner
--      with PUBLIC EXECUTE revoked and pinned search_path.

BEGIN;

CREATE OR REPLACE VIEW hr."vwPortalUsersAdmin" AS
SELECT
    u."portalUserId",
    u.email,
    u."employeeId",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    u."roleCode",
    u."branchScope",
    u."isActive",
    u."lastLoginDate",
    u."loginMethod",
    (u."pinHash" IS NOT NULL) AS "hasPin",
    u."pinFailedCount",
    u."pinLockedUntilDate",
    u."createdDate",
    u."updatedDate"
FROM hr."corePortalUser" u
LEFT JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = u."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId";

GRANT SELECT ON hr."vwPortalUsersAdmin" TO hr_app, hr_portal_ro, hr_portal_rw;

CREATE OR REPLACE FUNCTION hr."fnAdminSetPortalUserRole"(
    p_email         VARCHAR,
    p_employee_code VARCHAR,
    p_role_code     VARCHAR,
    p_branch_scope  VARCHAR,
    p_is_active     BOOLEAN,
    p_actor_email   VARCHAR,
    p_actor_role    VARCHAR
)
RETURNS TABLE (
    "portalUserId" BIGINT,
    email          VARCHAR,
    "roleCode"     VARCHAR,
    "isActive"     BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_actor_role VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_actor_mail VARCHAR(200) := LOWER(BTRIM(COALESCE(p_actor_email, '')));
    v_email      VARCHAR(200) := LOWER(BTRIM(COALESCE(p_email, '')));
    v_emp_code   VARCHAR(30) := UPPER(BTRIM(COALESCE(p_employee_code, '')));
    v_role       VARCHAR(30) := UPPER(BTRIM(COALESCE(p_role_code, '')));
    v_scope      VARCHAR(100) := NULLIF(BTRIM(COALESCE(p_branch_scope, '')), '');
    v_emp_id     BIGINT;
    v_user_id    BIGINT;
    v_active     BOOLEAN := COALESCE(p_is_active, TRUE);
BEGIN
    IF v_actor_role <> 'FOUNDER' THEN
        RAISE EXCEPTION 'Chỉ FOUNDER mới được quản lý phân quyền người dùng.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' OR position('@' IN v_email) = 0 THEN
        RAISE EXCEPTION 'Email không hợp lệ: %', v_email USING ERRCODE = '22023';
    END IF;
    IF v_role NOT IN (
        'EMPLOYEE', 'AUDITOR', 'HR',
        'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG',
        'OPS_PAYROLL', 'FOUNDER'
    ) THEN
        RAISE EXCEPTION 'Vai trò không hợp lệ: %', v_role USING ERRCODE = '22023';
    END IF;
    IF v_email = v_actor_mail AND (v_role <> 'FOUNDER' OR NOT v_active) THEN
        RAISE EXCEPTION 'Không thể tự hạ quyền hoặc khóa tài khoản FOUNDER đang đăng nhập.' USING ERRCODE = '42501';
    END IF;

    IF v_emp_code <> '' THEN
        SELECT e."employeeId" INTO v_emp_id
        FROM hr."vwEmployeeCurrent" e
        WHERE UPPER(e."employeeCode") = v_emp_code
        LIMIT 1;
        IF v_emp_id IS NULL THEN
            RAISE EXCEPTION 'Không tìm thấy mã nhân viên: %', v_emp_code USING ERRCODE = '22023';
        END IF;
    END IF;

    INSERT INTO hr."corePortalUser" AS u (
        email, "employeeId", "roleCode", "branchScope", "isActive", "updatedDate"
    ) VALUES (
        v_email, v_emp_id, v_role, v_scope, v_active, clock_timestamp()
    )
    ON CONFLICT ON CONSTRAINT "corePortalUser_email_key" DO UPDATE
    SET "employeeId"  = COALESCE(EXCLUDED."employeeId", u."employeeId"),
        "roleCode"    = EXCLUDED."roleCode",
        "branchScope" = EXCLUDED."branchScope",
        "isActive"    = EXCLUDED."isActive",
        "updatedDate" = clock_timestamp()
    RETURNING u."portalUserId" INTO v_user_id;

    RETURN QUERY SELECT v_user_id, v_email, v_role, v_active;
END $$;

ALTER FUNCTION hr."fnAdminSetPortalUserRole"(VARCHAR, VARCHAR, VARCHAR, VARCHAR, BOOLEAN, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnAdminSetPortalUserRole"(VARCHAR, VARCHAR, VARCHAR, VARCHAR, BOOLEAN, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnAdminSetPortalUserRole"(VARCHAR, VARCHAR, VARCHAR, VARCHAR, BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;

COMMIT;
