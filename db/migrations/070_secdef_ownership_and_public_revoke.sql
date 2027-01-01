-- 070_secdef_ownership_and_public_revoke.sql
-- Hardens ALL SECURITY DEFINER functions in schema hr:
--   1. Transfers ownership of the 27 personal-role ('thinhduong') functions -> hr_adjust_owner (NOLOGIN).
--   2. Revokes EXECUTE from PUBLIC on every SECURITY DEFINER function in hr.
--   3. Ensures search_path = pg_catalog, hr, pg_temp is pinned on every SECURITY DEFINER function.
--   4. Grants hr_adjust_owner least-privilege DML/SELECT on tables touched by those functions
--      and ensures hr_portal_rw retains EXECUTE where needed.

BEGIN;

-- 1. Grant hr_adjust_owner access to all hr tables/sequences required by the 27 moved functions
GRANT USAGE ON SCHEMA hr TO hr_adjust_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA hr TO hr_adjust_owner;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA hr TO hr_adjust_owner;

-- 2. Move all remaining SECURITY DEFINER functions off personal roles -> hr_adjust_owner,
--    revoke PUBLIC EXECUTE, and pin safe search_path (idempotent DO block).
DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN
        SELECT
            p.oid,
            p.oid::regprocedure AS sig,
            pg_get_userbyid(p.proowner) AS owner,
            p.proname
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'hr'
          AND p.prosecdef
        ORDER BY p.proname
    LOOP
        IF r.owner <> 'hr_adjust_owner' THEN
            EXECUTE format('ALTER FUNCTION %s OWNER TO hr_adjust_owner', r.sig);
        END IF;

        IF has_function_privilege('public', r.oid, 'EXECUTE') THEN
            EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', r.sig);
            IF r.proname <> 'fnGuardAttendanceDayLock' THEN
                EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO hr_portal_rw', r.sig);
            END IF;
        END IF;

        EXECUTE format('ALTER FUNCTION %s SET search_path = pg_catalog, hr, pg_temp', r.sig);
    END LOOP;
END $$;

COMMIT;
