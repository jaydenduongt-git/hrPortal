-- 014_employee_alias.sql
-- PG-native employee alias/nickname lookup replacing Google Sheet 'Master - Danh Sách Nhân Viên VH'.
-- Fail-closed, zero fuzzy auto-merge, preserves Vietnamese diacritics (Thu != Thur).
-- Does NOT strip suffixes like 'TC': store 'A Châu' and 'A Châu TC' as explicit rows to same employeeId.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 1. Deterministic immutable alias key (Unicode NFC + uppercase + collapsed spaces; keeps accents!)
CREATE OR REPLACE FUNCTION hr."fnAliasKey"(p_raw TEXT)
RETURNS TEXT
LANGUAGE SQL
IMMUTABLE
STRICT
PARALLEL SAFE
AS $$
    SELECT UPPER(BTRIM(REGEXP_REPLACE(NORMALIZE(p_raw, NFC), '\s+', ' ', 'g')));
$$;

-- 2. Employee alias table (durable employeeId across SCD2 updates; temporal uniqueness!)
CREATE TABLE IF NOT EXISTS hr."coreEmployeeAlias" (
    "aliasId"        BIGSERIAL PRIMARY KEY,
    "employeeId"     BIGINT NOT NULL,
    "branchId"       INTEGER REFERENCES hr."coreBranch" ("branchId"),
    "branchScopeKey" INTEGER GENERATED ALWAYS AS (COALESCE("branchId", 0)) STORED,
    "aliasRaw"       VARCHAR(120) NOT NULL,
    "aliasKey"       TEXT GENERATED ALWAYS AS (hr."fnAliasKey"("aliasRaw")) STORED,
    "effectivePeriod" DATERANGE NOT NULL DEFAULT daterange(DATE '2026-01-01', NULL, '[)')
                     CHECK (NOT isempty("effectivePeriod")),
    "aliasSource"    VARCHAR(20) NOT NULL DEFAULT 'MANUAL'
                     CHECK ("aliasSource" IN ('SHEET_SEED', 'IMPORT_LEARNED', 'MANUAL', 'MITA_NICK')),
    "confirmedBy"    VARCHAR(120),
    "confirmedDate"  TIMESTAMPTZ,
    "createdDate"    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT "uxEmployeeAliasTemporal"
        UNIQUE ("aliasKey", "branchScopeKey", "effectivePeriod" WITHOUT OVERLAPS)
);

-- Reuse existing SCD2 durable employeeId existence trigger (from migration 007)
DROP TRIGGER IF EXISTS "trEmpRefAlias" ON hr."coreEmployeeAlias";
CREATE TRIGGER "trEmpRefAlias"
    BEFORE INSERT OR UPDATE OF "employeeId" ON hr."coreEmployeeAlias"
    FOR EACH ROW EXECUTE FUNCTION hr."fnCheckEmployeeExists"();

-- 3. Alias review queue (quarantines UNKNOWN / AMBIGUOUS / CODE_CONFLICT cells)
CREATE TABLE IF NOT EXISTS hr."coreAliasReviewQueue" (
    "queueId"            BIGSERIAL PRIMARY KEY,
    "sourceRef"          VARCHAR(120),
    "branchId"           INTEGER REFERENCES hr."coreBranch" ("branchId"),
    "attendanceDate"     DATE,
    "aliasRaw"           VARCHAR(120) NOT NULL,
    "aliasKey"           TEXT GENERATED ALWAYS AS (hr."fnAliasKey"("aliasRaw")) STORED,
    "reasonCode"         VARCHAR(20) NOT NULL
                         CHECK ("reasonCode" IN ('UNKNOWN', 'AMBIGUOUS', 'CODE_CONFLICT')),
    "statusCode"         VARCHAR(20) NOT NULL DEFAULT 'OPEN'
                         CHECK ("statusCode" IN ('OPEN', 'RESOLVED', 'IGNORED')),
    "resolvedEmployeeId" BIGINT,
    "resolvedBy"         VARCHAR(120),
    "resolvedDate"       TIMESTAMPTZ,
    "createdDate"        TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS "ixAliasReviewQueueOpenKey"
    ON hr."coreAliasReviewQueue" ("aliasKey", "statusCode")
    WHERE "statusCode" = 'OPEN';

-- 4. Seed unambiguous nicknames from hr."vwEmployeeCurrent" (skips DEMO & any collision safely)
WITH candidates AS (
    SELECT
        e."employeeId",
        e."nickName",
        hr."fnAliasKey"(e."nickName") AS akey,
        COUNT(*) OVER (PARTITION BY hr."fnAliasKey"(e."nickName")) AS cnt
    FROM hr."vwEmployeeCurrent" e
    WHERE e."employeeCode" NOT LIKE 'DEMO%'
      AND e."nickName" IS NOT NULL
      AND BTRIM(e."nickName") <> ''
)
INSERT INTO hr."coreEmployeeAlias" (
    "employeeId", "branchId", "aliasRaw", "effectivePeriod", "aliasSource",
    "confirmedBy", "confirmedDate"
)
SELECT
    c."employeeId",
    NULL,
    c."nickName",
    daterange(DATE '2026-01-01', NULL, '[)'),
    'MITA_NICK',
    'migration-014@pmk',
    clock_timestamp()
FROM candidates c
WHERE c.cnt = 1
  AND NOT EXISTS (
      SELECT 1 FROM hr."coreEmployeeAlias" a
      WHERE a."aliasKey" = c.akey
        AND a."branchScopeKey" = 0
        AND a."effectivePeriod" && daterange(DATE '2026-01-01', NULL, '[)')
  );

-- 5. Deterministic resolver (ZERO fuzzy auto-merge)
CREATE OR REPLACE FUNCTION hr."fnResolveEmployee"(
    p_alias_raw     TEXT,
    p_branch_id     INTEGER DEFAULT NULL,
    p_work_date     DATE DEFAULT CURRENT_DATE,
    p_employee_code VARCHAR DEFAULT NULL
)
RETURNS TABLE (
    "employeeId"   BIGINT,
    "employeeCode" VARCHAR,
    "matchStatus"  VARCHAR,
    "matchSource"  VARCHAR
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_key      TEXT;
    v_code     VARCHAR(50);
    v_emp_code RECORD;
    v_branch_c INTEGER;
    v_global_c INTEGER;
    v_match    RECORD;
BEGIN
    v_code := NULLIF(UPPER(BTRIM(COALESCE(p_employee_code, ''))), '');
    v_key := CASE WHEN p_alias_raw IS NULL OR BTRIM(p_alias_raw) = '' THEN NULL ELSE hr."fnAliasKey"(p_alias_raw) END;

    -- Step 1: explicit employeeCode wins; flag CODE_CONFLICT if alias points elsewhere
    IF v_code IS NOT NULL THEN
        SELECT e."employeeId", e."employeeCode" INTO v_emp_code
        FROM hr."coreEmployee" e
        WHERE e."isCurrent" = TRUE AND UPPER(e."employeeCode") = v_code
        LIMIT 1;
        IF NOT FOUND THEN
            RETURN QUERY SELECT NULL::BIGINT, v_code, 'UNKNOWN'::VARCHAR, 'CODE_NOT_FOUND'::VARCHAR;
            RETURN;
        END IF;
        IF v_key IS NOT NULL THEN
            SELECT a."employeeId" INTO v_match
            FROM hr."coreEmployeeAlias" a
            WHERE a."aliasKey" = v_key
              AND (a."branchId" = p_branch_id OR a."branchId" IS NULL)
              AND a."effectivePeriod" @> p_work_date
            ORDER BY CASE WHEN a."branchId" IS NOT NULL THEN 0 ELSE 1 END
            LIMIT 1;
            IF FOUND AND v_match."employeeId" <> v_emp_code."employeeId" THEN
                RETURN QUERY SELECT v_emp_code."employeeId", v_emp_code."employeeCode", 'CODE_CONFLICT'::VARCHAR, 'EMPLOYEE_CODE'::VARCHAR;
                RETURN;
            END IF;
        END IF;
        RETURN QUERY SELECT v_emp_code."employeeId", v_emp_code."employeeCode", 'MATCHED'::VARCHAR, 'EMPLOYEE_CODE'::VARCHAR;
        RETURN;
    END IF;

    IF v_key IS NULL THEN
        RETURN QUERY SELECT NULL::BIGINT, NULL::VARCHAR, 'UNKNOWN'::VARCHAR, 'EMPTY_ALIAS'::VARCHAR;
        RETURN;
    END IF;

    -- Step 2: branch-scoped alias takes priority
    IF p_branch_id IS NOT NULL THEN
        SELECT COUNT(*) INTO v_branch_c
        FROM hr."coreEmployeeAlias" a
        WHERE a."aliasKey" = v_key
          AND a."branchId" = p_branch_id
          AND a."effectivePeriod" @> p_work_date;

        IF v_branch_c = 1 THEN
            SELECT a."employeeId", e."employeeCode" INTO v_match
            FROM hr."coreEmployeeAlias" a
            JOIN hr."coreEmployee" e ON e."employeeId" = a."employeeId" AND e."isCurrent" = TRUE
            WHERE a."aliasKey" = v_key
              AND a."branchId" = p_branch_id
              AND a."effectivePeriod" @> p_work_date
            LIMIT 1;
            IF FOUND THEN
                RETURN QUERY SELECT v_match."employeeId", v_match."employeeCode", 'MATCHED'::VARCHAR, 'BRANCH_ALIAS'::VARCHAR;
                RETURN;
            END IF;
        ELSIF v_branch_c > 1 THEN
            RETURN QUERY SELECT NULL::BIGINT, NULL::VARCHAR, 'AMBIGUOUS'::VARCHAR, 'BRANCH_ALIAS'::VARCHAR;
            RETURN;
        END IF;
    END IF;

    -- Step 3: global alias (branchId IS NULL)
    SELECT COUNT(*) INTO v_global_c
    FROM hr."coreEmployeeAlias" a
    WHERE a."aliasKey" = v_key
      AND a."branchId" IS NULL
      AND a."effectivePeriod" @> p_work_date;

    IF v_global_c = 1 THEN
        SELECT a."employeeId", e."employeeCode" INTO v_match
        FROM hr."coreEmployeeAlias" a
        JOIN hr."coreEmployee" e ON e."employeeId" = a."employeeId" AND e."isCurrent" = TRUE
        WHERE a."aliasKey" = v_key
          AND a."branchId" IS NULL
          AND a."effectivePeriod" @> p_work_date
        LIMIT 1;
        IF FOUND THEN
            RETURN QUERY SELECT v_match."employeeId", v_match."employeeCode", 'MATCHED'::VARCHAR, 'GLOBAL_ALIAS'::VARCHAR;
            RETURN;
        END IF;
    ELSIF v_global_c > 1 THEN
        RETURN QUERY SELECT NULL::BIGINT, NULL::VARCHAR, 'AMBIGUOUS'::VARCHAR, 'GLOBAL_ALIAS'::VARCHAR;
        RETURN;
    END IF;

    RETURN QUERY SELECT NULL::BIGINT, NULL::VARCHAR, 'UNKNOWN'::VARCHAR, 'NO_MATCH'::VARCHAR;
END $$;

-- 6. Self-learning RPC: save explicit alias & auto-resolve matching OPEN review queue rows
CREATE OR REPLACE FUNCTION hr."fnLearnEmployeeAlias"(
    p_employee_code  VARCHAR,
    p_alias_raw      VARCHAR,
    p_branch_id      INTEGER,
    p_effective_from DATE,
    p_actor_email    VARCHAR,
    p_actor_role     VARCHAR
)
RETURNS TABLE (
    "aliasId"        BIGINT,
    "employeeId"     BIGINT,
    "aliasKey"       TEXT,
    "resolvedCount"  INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role     VARCHAR(30);
    v_email    VARCHAR(120);
    v_emp_id   BIGINT;
    v_alias_id BIGINT;
    v_akey     TEXT;
    v_resolved INTEGER := 0;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % is not permitted to manage employee aliases.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' OR BTRIM(COALESCE(p_alias_raw, '')) = '' OR p_effective_from IS NULL THEN
        RAISE EXCEPTION 'employeeCode, aliasRaw, effectiveFrom, and actorEmail are required.'
            USING ERRCODE = '22023';
    END IF;

    SELECT e."employeeId" INTO v_emp_id
    FROM hr."coreEmployee" e
    WHERE e."isCurrent" = TRUE AND UPPER(e."employeeCode") = UPPER(BTRIM(p_employee_code))
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Active employeeCode=% not found.', p_employee_code
            USING ERRCODE = 'P0002';
    END IF;

    v_akey := hr."fnAliasKey"(p_alias_raw);

    INSERT INTO hr."coreEmployeeAlias" (
        "employeeId", "branchId", "aliasRaw", "effectivePeriod",
        "aliasSource", "confirmedBy", "confirmedDate"
    )
    VALUES (
        v_emp_id, p_branch_id, BTRIM(p_alias_raw),
        daterange(p_effective_from, NULL, '[)'),
        'IMPORT_LEARNED', v_email, clock_timestamp()
    )
    RETURNING hr."coreEmployeeAlias"."aliasId" INTO v_alias_id;

    UPDATE hr."coreAliasReviewQueue" q
    SET "statusCode"         = 'RESOLVED',
        "resolvedEmployeeId" = v_emp_id,
        "resolvedBy"         = v_email,
        "resolvedDate"       = clock_timestamp()
    WHERE q."statusCode" = 'OPEN'
      AND q."aliasKey" = v_akey
      AND (p_branch_id IS NULL OR q."branchId" = p_branch_id);
    GET DIAGNOSTICS v_resolved = ROW_COUNT;

    RETURN QUERY SELECT v_alias_id, v_emp_id, v_akey, v_resolved;
END $$;

-- 7. Close an alias without deleting history
CREATE OR REPLACE FUNCTION hr."fnEndEmployeeAlias"(
    p_alias_id    BIGINT,
    p_end_date    DATE,
    p_actor_email VARCHAR,
    p_actor_role  VARCHAR
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role VARCHAR(30);
    v_cur  RECORD;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % is not permitted to end employee aliases.', v_role
            USING ERRCODE = '42501';
    END IF;
    SELECT * INTO v_cur FROM hr."coreEmployeeAlias" WHERE "aliasId" = p_alias_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'aliasId=% not found.', p_alias_id USING ERRCODE = 'P0002';
    END IF;
    IF p_end_date <= lower(v_cur."effectivePeriod") THEN
        RAISE EXCEPTION 'endDate % must be strictly after start %.', p_end_date, lower(v_cur."effectivePeriod")
            USING ERRCODE = '22023';
    END IF;
    UPDATE hr."coreEmployeeAlias"
    SET "effectivePeriod" = daterange(lower("effectivePeriod"), p_end_date, '[)')
    WHERE "aliasId" = p_alias_id;
    RETURN TRUE;
END $$;

-- 8. Read-only safe views (display inclusive 9999-12-31 for open aliases)
CREATE OR REPLACE VIEW hr."vwEmployeeAliases" AS
SELECT
    a."aliasId",
    a."employeeId",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    a."aliasRaw",
    a."aliasKey",
    lower(a."effectivePeriod") AS "effectiveFrom",
    COALESCE(upper(a."effectivePeriod") - 1, DATE '9999-12-31') AS "effectiveTo",
    a."aliasSource",
    a."confirmedBy",
    a."confirmedDate"
FROM hr."coreEmployeeAlias" a
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = a."branchId"
ORDER BY e."employeeCode" ASC, a."aliasRaw" ASC;

CREATE OR REPLACE VIEW hr."vwAliasReviewQueue" AS
SELECT
    q."queueId",
    q."sourceRef",
    b."branchCode",
    q."attendanceDate",
    q."aliasRaw",
    q."aliasKey",
    q."reasonCode",
    q."statusCode",
    q."resolvedEmployeeId",
    q."resolvedBy",
    q."resolvedDate",
    q."createdDate"
FROM hr."coreAliasReviewQueue" q
LEFT JOIN hr."coreBranch" b ON b."branchId" = q."branchId"
ORDER BY CASE q."statusCode" WHEN 'OPEN' THEN 0 ELSE 1 END, q."queueId" DESC;

-- 9. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreEmployeeAlias", hr."coreAliasReviewQueue" TO hr_owner;
ALTER VIEW hr."vwEmployeeAliases" OWNER TO hr_owner;
ALTER VIEW hr."vwAliasReviewQueue" OWNER TO hr_owner;
GRANT SELECT ON hr."vwEmployeeAliases", hr."vwAliasReviewQueue" TO hr_app;

GRANT SELECT, INSERT, UPDATE ON hr."coreEmployeeAlias", hr."coreAliasReviewQueue" TO hr_adjust_owner;
GRANT SELECT ON hr."coreEmployee" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreEmployeeAlias_aliasId_seq" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreAliasReviewQueue_queueId_seq" TO hr_adjust_owner;

ALTER FUNCTION hr."fnResolveEmployee"(TEXT, INTEGER, DATE, VARCHAR) OWNER TO hr_adjust_owner;
ALTER FUNCTION hr."fnLearnEmployeeAlias"(VARCHAR, VARCHAR, INTEGER, DATE, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
ALTER FUNCTION hr."fnEndEmployeeAlias"(BIGINT, DATE, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;

REVOKE ALL ON FUNCTION hr."fnResolveEmployee"(TEXT, INTEGER, DATE, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnLearnEmployeeAlias"(VARCHAR, VARCHAR, INTEGER, DATE, VARCHAR, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnEndEmployeeAlias"(BIGINT, DATE, VARCHAR, VARCHAR) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION hr."fnResolveEmployee"(TEXT, INTEGER, DATE, VARCHAR) TO hr_portal_ro, hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnLearnEmployeeAlias"(VARCHAR, VARCHAR, INTEGER, DATE, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnEndEmployeeAlias"(BIGINT, DATE, VARCHAR, VARCHAR) TO hr_portal_rw;
