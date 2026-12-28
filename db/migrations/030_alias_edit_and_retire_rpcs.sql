-- 030_alias_edit_and_retire_rpcs.sql
-- Adds SCD2-safe Edit, Retire (close effectivePeriod, no hard DELETE), and Queue Resolve RPCs
-- for hr."coreEmployeeAlias", plus appends "deptName" and "isActiveToday" to hr."vwEmployeeAliases".
-- Safe to apply 2x idempotently.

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
    e."deptName",
    (a."effectivePeriod" @> CURRENT_DATE) AS "isActiveToday"
FROM hr."coreEmployeeAlias" a
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = a."branchId"
ORDER BY e."employeeCode" ASC, a."isPreferredDisplay" DESC, a."aliasRaw" ASC;

ALTER VIEW hr."vwEmployeeAliases" OWNER TO hr_owner;
GRANT SELECT ON hr."vwEmployeeAliases" TO hr_app;

-- 1. SCD2-safe update: changing aliasRaw or branchId closes the old row and inserts a new row.
CREATE OR REPLACE FUNCTION hr."fnUpdateEmployeeAlias"(
    p_alias_id       BIGINT,
    p_new_alias_raw  VARCHAR,
    p_branch_code    VARCHAR,
    p_effective_from DATE,
    p_effective_to   DATE,
    p_is_preferred   BOOLEAN,
    p_actor_email    VARCHAR,
    p_actor_role     VARCHAR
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

    -- Same key & branch scope: update period / preferred flag in place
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
            "effectivePeriod"    = daterange(v_start, v_end_excl, '[)'),
            "isPreferredDisplay" = v_pref,
            "confirmedBy"        = v_email,
            "confirmedDate"      = clock_timestamp()
        WHERE a."aliasId" = v_old."aliasId";

        RETURN QUERY SELECT v_old."aliasId", v_old."employeeId", v_alias_raw::VARCHAR,
                            v_branch_id, v_pref, 'UPDATED_IN_PLACE'::VARCHAR;
        RETURN;
    END IF;

    -- Key or branch changed -> preserve SCD2 history by closing old row before v_start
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
        "employeeId", "branchId", "aliasRaw", "effectivePeriod",
        "aliasSource", "isPreferredDisplay", "confirmedBy", "confirmedDate"
    )
    VALUES (
        v_old."employeeId", v_branch_id, v_alias_raw,
        daterange(v_start, v_end_excl, '[)'),
        'MANUAL', v_pref, v_email, clock_timestamp()
    )
    RETURNING ins."aliasId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_old."employeeId", v_alias_raw::VARCHAR,
                        v_branch_id, v_pref, 'SCD2_ROTATED'::VARCHAR;
END $$;

ALTER FUNCTION hr."fnUpdateEmployeeAlias"(BIGINT, VARCHAR, VARCHAR, DATE, DATE, BOOLEAN, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnUpdateEmployeeAlias"(BIGINT, VARCHAR, VARCHAR, DATE, DATE, BOOLEAN, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnUpdateEmployeeAlias"(BIGINT, VARCHAR, VARCHAR, DATE, DATE, BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;

-- 2. Retire alias (closes effectivePeriod, never hard-deletes)
CREATE OR REPLACE FUNCTION hr."fnRetireEmployeeAlias"(
    p_alias_id    BIGINT,
    p_end_date    DATE,
    p_actor_email VARCHAR,
    p_actor_role  VARCHAR
)
RETURNS TABLE (
    "aliasId"     BIGINT,
    "effectiveTo" DATE
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role  VARCHAR(30);
    v_email VARCHAR(120);
    v_old   RECORD;
    v_end   DATE;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % không có quyền ngừng hiệu lực alias.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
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

    v_end := COALESCE(p_end_date, CURRENT_DATE);
    IF v_end < lower(v_old."effectivePeriod") THEN
        v_end := lower(v_old."effectivePeriod");
    END IF;

    UPDATE hr."coreEmployeeAlias" a
    SET "effectivePeriod"    = daterange(lower(a."effectivePeriod"), v_end + 1, '[)'),
        "isPreferredDisplay" = FALSE,
        "confirmedBy"        = v_email,
        "confirmedDate"      = clock_timestamp()
    WHERE a."aliasId" = p_alias_id;

    RETURN QUERY SELECT p_alias_id, v_end;
END $$;

ALTER FUNCTION hr."fnRetireEmployeeAlias"(BIGINT, DATE, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnRetireEmployeeAlias"(BIGINT, DATE, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnRetireEmployeeAlias"(BIGINT, DATE, VARCHAR, VARCHAR) TO hr_portal_rw;

-- 3. Resolve an OPEN queue row directly by assigning an employeeCode
CREATE OR REPLACE FUNCTION hr."fnResolveAliasQueue"(
    p_queue_id       BIGINT,
    p_employee_code  VARCHAR,
    p_effective_from DATE,
    p_is_preferred   BOOLEAN,
    p_actor_email    VARCHAR,
    p_actor_role     VARCHAR
)
RETURNS TABLE (
    "queueId"       BIGINT,
    "aliasId"       BIGINT,
    "resolvedCount" INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role  VARCHAR(30);
    v_email VARCHAR(120);
    v_q     RECORD;
    v_res   RECORD;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % không có quyền xử lý hàng đợi alias.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_q
    FROM hr."coreAliasReviewQueue" q
    WHERE q."queueId" = p_queue_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy dòng hàng đợi #%.', p_queue_id
            USING ERRCODE = 'P0002';
    END IF;

    SELECT * INTO v_res
    FROM hr."fnLearnEmployeeAlias"(
        UPPER(TRIM(p_employee_code)),
        v_q."aliasRaw",
        v_q."branchId",
        COALESCE(p_effective_from, DATE '2026-12-01'),
        v_email,
        v_role
    );

    IF COALESCE(p_is_preferred, FALSE) AND v_q."branchId" IS NULL THEN
        PERFORM hr."fnSetPreferredDisplayAlias"(
            v_res."aliasId",
            COALESCE(p_effective_from, DATE '2026-12-01'),
            v_email,
            v_role
        );
    END IF;

    UPDATE hr."coreAliasReviewQueue" q
    SET "statusCode"   = 'RESOLVED',
        "resolvedBy"   = v_email,
        "resolvedDate" = clock_timestamp()
    WHERE q."queueId" = p_queue_id
      AND q."statusCode" = 'OPEN';

    RETURN QUERY SELECT p_queue_id, v_res."aliasId", COALESCE(v_res."resolvedCount", 1);
END $$;

ALTER FUNCTION hr."fnResolveAliasQueue"(BIGINT, VARCHAR, DATE, BOOLEAN, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnResolveAliasQueue"(BIGINT, VARCHAR, DATE, BOOLEAN, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnResolveAliasQueue"(BIGINT, VARCHAR, DATE, BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;
