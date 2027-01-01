-- 076_append_only_audit_event.sql
-- Closes all remaining who-did-what audit gaps identified in the 3-model audit:
--   1. Creates append-only hr."coreAuditEvent" (immutable via trigger; no UPDATE/DELETE).
--   2. Updates hr."fnAdminSetPortalUserRole" to record before/after JSONB + actor/role
--      into hr."coreAuditEvent" on every account creation, role change, or lock/unlock.
--   3. Adds "updatedRole" + audit triggers on hr."coreBrdRuleConfig" and
--      hr."coreBrdEmployeeOverride".
--   4. Adds nullable "revokeReason" column to hr."coreAttendanceReviewDecision".
--   5. Exposes read-only hr."vwAuditEventRecent" (GRANT SELECT to hr_app, hr_portal_ro, hr_portal_rw).

BEGIN;

-- 1. Append-only immutable audit ledger
CREATE TABLE IF NOT EXISTS hr."coreAuditEvent" (
    "auditEventId" BIGSERIAL PRIMARY KEY,
    "entityName"   VARCHAR(80) NOT NULL,
    "entityKey"    VARCHAR(200) NOT NULL,
    "actionCode"   VARCHAR(30) NOT NULL,
    "beforeJson"   JSONB,
    "afterJson"    JSONB,
    "actorEmail"   VARCHAR(200) NOT NULL,
    "actorRole"    VARCHAR(30) NOT NULL,
    "reason"       TEXT,
    "eventDate"    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS "ixCoreAuditEvent_entity"
    ON hr."coreAuditEvent" ("entityName", "entityKey", "eventDate" DESC);

CREATE OR REPLACE FUNCTION hr."fnBlockAuditEventMutation"()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
BEGIN
    RAISE EXCEPTION 'hr."coreAuditEvent" is append-only (UPDATE/DELETE forbidden).'
        USING ERRCODE = '42501';
END $$;

ALTER FUNCTION hr."fnBlockAuditEventMutation"() OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnBlockAuditEventMutation"() FROM PUBLIC;
ALTER FUNCTION hr."fnBlockAuditEventMutation"() SET search_path = pg_catalog, hr, pg_temp;

DROP TRIGGER IF EXISTS "trCoreAuditEventImmutable" ON hr."coreAuditEvent";
CREATE TRIGGER "trCoreAuditEventImmutable"
    BEFORE UPDATE OR DELETE ON hr."coreAuditEvent"
    FOR EACH ROW EXECUTE FUNCTION hr."fnBlockAuditEventMutation"();

REVOKE ALL ON TABLE hr."coreAuditEvent" FROM PUBLIC, hr_portal_ro, hr_portal_rw;
GRANT SELECT, INSERT ON TABLE hr."coreAuditEvent" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreAuditEvent_auditEventId_seq" TO hr_adjust_owner;

CREATE OR REPLACE VIEW hr."vwAuditEventRecent" AS
SELECT
    "auditEventId",
    "entityName",
    "entityKey",
    "actionCode",
    "beforeJson",
    "afterJson",
    "actorEmail",
    "actorRole",
    "reason",
    "eventDate"
FROM hr."coreAuditEvent"
ORDER BY "auditEventId" DESC;

GRANT SELECT ON hr."vwAuditEventRecent" TO hr_app, hr_portal_ro, hr_portal_rw;

-- 2. Add updatedRole + audit trigger on BRD SSOT tables
ALTER TABLE hr."coreBrdRuleConfig"
    ADD COLUMN IF NOT EXISTS "updatedRole" VARCHAR(30) NOT NULL DEFAULT 'SYSTEM';

ALTER TABLE hr."coreBrdEmployeeOverride"
    ADD COLUMN IF NOT EXISTS "updatedRole" VARCHAR(30) NOT NULL DEFAULT 'SYSTEM';

CREATE OR REPLACE FUNCTION hr."fnAuditBrdConfigChange"()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_key   TEXT;
    v_actor VARCHAR(200);
    v_role  VARCHAR(30);
    v_bef   JSONB;
    v_aft   JSONB;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_bef := to_jsonb(OLD);
        v_aft := NULL;
        v_key := COALESCE(OLD."ruleCode", '');
        v_actor := COALESCE(OLD."updatedBy", current_user);
        v_role := COALESCE(OLD."updatedRole", 'SYSTEM');
    ELSIF TG_OP = 'INSERT' THEN
        v_bef := NULL;
        v_aft := to_jsonb(NEW);
        v_key := COALESCE(NEW."ruleCode", '');
        v_actor := COALESCE(NEW."updatedBy", current_user);
        v_role := COALESCE(NEW."updatedRole", 'SYSTEM');
    ELSE
        v_bef := to_jsonb(OLD);
        v_aft := to_jsonb(NEW);
        v_key := COALESCE(NEW."ruleCode", '');
        v_actor := COALESCE(NEW."updatedBy", current_user);
        v_role := COALESCE(NEW."updatedRole", 'SYSTEM');
    END IF;

    INSERT INTO hr."coreAuditEvent" (
        "entityName", "entityKey", "actionCode",
        "beforeJson", "afterJson", "actorEmail", "actorRole", "eventDate"
    ) VALUES (
        TG_TABLE_NAME, v_key, TG_OP,
        v_bef, v_aft, v_actor, v_role, clock_timestamp()
    );

    RETURN COALESCE(NEW, OLD);
END $$;

ALTER FUNCTION hr."fnAuditBrdConfigChange"() OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnAuditBrdConfigChange"() FROM PUBLIC;
ALTER FUNCTION hr."fnAuditBrdConfigChange"() SET search_path = pg_catalog, hr, pg_temp;

DROP TRIGGER IF EXISTS "trAuditBrdRuleConfig" ON hr."coreBrdRuleConfig";
CREATE TRIGGER "trAuditBrdRuleConfig"
    AFTER INSERT OR UPDATE OR DELETE ON hr."coreBrdRuleConfig"
    FOR EACH ROW EXECUTE FUNCTION hr."fnAuditBrdConfigChange"();

DROP TRIGGER IF EXISTS "trAuditBrdEmployeeOverride" ON hr."coreBrdEmployeeOverride";
CREATE TRIGGER "trAuditBrdEmployeeOverride"
    AFTER INSERT OR UPDATE OR DELETE ON hr."coreBrdEmployeeOverride"
    FOR EACH ROW EXECUTE FUNCTION hr."fnAuditBrdConfigChange"();

-- 3. Separate revokeReason column on coreAttendanceReviewDecision
ALTER TABLE hr."coreAttendanceReviewDecision"
    ADD COLUMN IF NOT EXISTS "revokeReason" TEXT;

-- 4. Update fnAdminSetPortalUserRole to write immutable before/after audit rows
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
    v_before     JSONB;
    v_after      JSONB;
    v_action     VARCHAR(30);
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

    SELECT jsonb_build_object(
        'portalUserId', u."portalUserId",
        'email', u.email,
        'employeeId', u."employeeId",
        'roleCode', u."roleCode",
        'branchScope', u."branchScope",
        'isActive', u."isActive"
    )
    INTO v_before
    FROM hr."corePortalUser" u
    WHERE u.email = v_email;

    v_action := CASE WHEN v_before IS NULL THEN 'CREATE' ELSE 'UPDATE' END;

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

    SELECT jsonb_build_object(
        'portalUserId', u."portalUserId",
        'email', u.email,
        'employeeId', u."employeeId",
        'roleCode', u."roleCode",
        'branchScope', u."branchScope",
        'isActive', u."isActive"
    )
    INTO v_after
    FROM hr."corePortalUser" u
    WHERE u."portalUserId" = v_user_id;

    INSERT INTO hr."coreAuditEvent" (
        "entityName", "entityKey", "actionCode",
        "beforeJson", "afterJson", "actorEmail", "actorRole", "eventDate"
    ) VALUES (
        'corePortalUser', v_email, v_action,
        v_before, v_after, v_actor_mail, v_actor_role, clock_timestamp()
    );

    RETURN QUERY SELECT v_user_id, v_email, v_role, v_active;
END $$;

ALTER FUNCTION hr."fnAdminSetPortalUserRole"(VARCHAR, VARCHAR, VARCHAR, VARCHAR, BOOLEAN, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnAdminSetPortalUserRole"(VARCHAR, VARCHAR, VARCHAR, VARCHAR, BOOLEAN, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnAdminSetPortalUserRole"(VARCHAR, VARCHAR, VARCHAR, VARCHAR, BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;
ALTER FUNCTION hr."fnAdminSetPortalUserRole"(VARCHAR, VARCHAR, VARCHAR, VARCHAR, BOOLEAN, VARCHAR, VARCHAR) SET search_path = pg_catalog, hr, pg_temp;

COMMIT;
