-- 033_alias_dept_column.sql
-- Adds "deptName" (Bộ Phận from Google Sheet gid=213127040) to hr."coreEmployeeAlias"
-- so HR can edit Bộ Phận directly on /aliases without mutating SCD2 MITA-synced hr."coreEmployee".
-- Keeps hr."vwEmployeeAliases" column order unchanged and extends hr."fnUpdateEmployeeAlias".
-- Safe to apply 2x idempotently.

ALTER TABLE hr."coreEmployeeAlias"
    ADD COLUMN IF NOT EXISTS "deptName" VARCHAR(80);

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
    a."confirmedDate",
    a."isPreferredDisplay",
    COALESCE(NULLIF(BTRIM(a."deptName"), ''), e."deptName") AS "deptName",
    (a."effectivePeriod" @> CURRENT_DATE) AS "isActiveToday"
FROM hr."coreEmployeeAlias" a
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = a."branchId"
ORDER BY e."employeeCode" ASC, a."isPreferredDisplay" DESC, a."aliasRaw" ASC;

ALTER VIEW hr."vwEmployeeAliases" OWNER TO hr_owner;
GRANT SELECT ON hr."vwEmployeeAliases" TO hr_app;

-- Drop old 8-arg signature cleanly before creating the 9-arg signature with DEFAULT NULL
-- (preserves full backward compatibility for 8-arg callers in tests/integrations).
DROP FUNCTION IF EXISTS hr."fnUpdateEmployeeAlias"(BIGINT, VARCHAR, VARCHAR, DATE, DATE, BOOLEAN, VARCHAR, VARCHAR);

CREATE OR REPLACE FUNCTION hr."fnUpdateEmployeeAlias"(
    p_alias_id       BIGINT,
    p_new_alias_raw  VARCHAR,
    p_branch_code    VARCHAR,
    p_effective_from DATE,
    p_effective_to   DATE,
    p_is_preferred   BOOLEAN,
    p_actor_email    VARCHAR,
    p_actor_role     VARCHAR,
    p_dept_name      VARCHAR DEFAULT NULL
)
RETURNS TABLE (
    "aliasId"            BIGINT,
    "employeeId"         BIGINT,
    "aliasRaw"           VARCHAR,
    "branchId"           INTEGER,
    "isPreferredDisplay" BOOLEAN,
    "actionTaken"        VARCHAR
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30);
    v_email     VARCHAR(120);
    v_alias_raw VARCHAR(120);
    v_dept      VARCHAR(80);
    v_bcode     VARCHAR(20);
    v_branch_id INTEGER := NULL;
    v_old       RECORD;
    v_start     DATE;
    v_end_excl  DATE;
    v_new_id    BIGINT;
    v_pref      BOOLEAN;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % không có quyền chỉnh sửa alias.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;

    v_alias_raw := TRIM(COALESCE(p_new_alias_raw, ''));
    IF v_alias_raw = '' THEN
        RAISE EXCEPTION 'Tên alias không được để trống.'
            USING ERRCODE = '22023';
    END IF;

    v_bcode := UPPER(TRIM(COALESCE(p_branch_code, '')));
    IF v_bcode <> '' AND v_bcode <> 'ALL' THEN
        SELECT b."branchId" INTO v_branch_id
        FROM hr."coreBranch" b
        WHERE b."branchCode" = v_bcode
        LIMIT 1;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Không tìm thấy chi nhánh %.', v_bcode
                USING ERRCODE = 'P0002';
        END IF;
    END IF;

    v_pref := COALESCE(p_is_preferred, FALSE);
    IF v_pref AND v_branch_id IS NOT NULL THEN
        RAISE EXCEPTION 'Chỉ alias toàn công ty (Toàn CT) mới được đặt làm ★ Ưu tiên.'
            USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_old
    FROM hr."coreEmployeeAlias" a
    WHERE a."aliasId" = p_alias_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy alias #%.', p_alias_id
            USING ERRCODE = 'P0002';
    END IF;

    v_dept := CASE
        WHEN p_dept_name IS NULL THEN v_old."deptName"
        ELSE NULLIF(TRIM(p_dept_name), '')
    END;

    v_start := COALESCE(p_effective_from, lower(v_old."effectivePeriod"));
    IF p_effective_to IS NULL OR p_effective_to >= DATE '9999-12-30' THEN
        v_end_excl := NULL;
    ELSE
        IF p_effective_to < v_start THEN
            RAISE EXCEPTION 'Ngày kết thúc (%) phải >= ngày bắt đầu (%).', p_effective_to, v_start
                USING ERRCODE = '22023';
        END IF;
        v_end_excl := p_effective_to + 1;
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended('hr_alias_pref|' || v_old."employeeId"::TEXT, 0));

    IF hr."fnAliasKey"(v_alias_raw) = v_old."aliasKey"
       AND COALESCE(v_branch_id, 0) = v_old."branchScopeKey" THEN
        IF v_pref THEN
            UPDATE hr."coreEmployeeAlias" a
            SET "isPreferredDisplay" = FALSE
            WHERE a."employeeId" = v_old."employeeId"
              AND a."aliasId" <> v_old."aliasId"
              AND a."isPreferredDisplay" = TRUE
              AND a."effectivePeriod" && daterange(v_start, v_end_excl, '[)');
        END IF;

        UPDATE hr."coreEmployeeAlias" a
        SET "aliasRaw"           = v_alias_raw,
            "deptName"           = v_dept,
            "effectivePeriod"    = daterange(v_start, v_end_excl, '[)'),
            "isPreferredDisplay" = v_pref,
            "confirmedBy"        = v_email,
            "confirmedDate"      = clock_timestamp()
        WHERE a."aliasId" = v_old."aliasId";

        RETURN QUERY SELECT v_old."aliasId", v_old."employeeId", v_alias_raw::VARCHAR,
                            v_branch_id, v_pref, 'UPDATED_IN_PLACE'::VARCHAR;
        RETURN;
    END IF;

    IF v_start <= lower(v_old."effectivePeriod") THEN
        v_start := GREATEST(CURRENT_DATE, lower(v_old."effectivePeriod") + 1);
    END IF;

    UPDATE hr."coreEmployeeAlias" a
    SET "effectivePeriod"    = daterange(lower(a."effectivePeriod"), v_start, '[)'),
        "isPreferredDisplay" = CASE WHEN v_pref THEN FALSE ELSE a."isPreferredDisplay" END,
        "confirmedBy"        = v_email,
        "confirmedDate"      = clock_timestamp()
    WHERE a."aliasId" = v_old."aliasId";

    IF v_pref THEN
        UPDATE hr."coreEmployeeAlias" a
        SET "isPreferredDisplay" = FALSE
        WHERE a."employeeId" = v_old."employeeId"
          AND a."isPreferredDisplay" = TRUE
          AND a."effectivePeriod" && daterange(v_start, v_end_excl, '[)');
    END IF;

    INSERT INTO hr."coreEmployeeAlias" AS ins (
        "employeeId", "branchId", "aliasRaw", "deptName", "effectivePeriod",
        "aliasSource", "isPreferredDisplay", "confirmedBy", "confirmedDate"
    )
    VALUES (
        v_old."employeeId", v_branch_id, v_alias_raw, v_dept,
        daterange(v_start, v_end_excl, '[)'),
        'MANUAL', v_pref, v_email, clock_timestamp()
    )
    RETURNING ins."aliasId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_old."employeeId", v_alias_raw::VARCHAR,
                        v_branch_id, v_pref, 'SCD2_ROTATED'::VARCHAR;
END $$;

ALTER FUNCTION hr."fnUpdateEmployeeAlias"(BIGINT, VARCHAR, VARCHAR, DATE, DATE, BOOLEAN, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnUpdateEmployeeAlias"(BIGINT, VARCHAR, VARCHAR, DATE, DATE, BOOLEAN, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnUpdateEmployeeAlias"(BIGINT, VARCHAR, VARCHAR, DATE, DATE, BOOLEAN, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
