-- 054_fix_alias_same_day_update.sql
-- Fixes two real defects in hr."fnUpdateEmployeeAlias":
--   1. Same-day edit (e.g. fixing a typo "A Hoa" -> "A Hòa" on the day the alias was
--      just created): previously bumped effectiveFrom to lower("effectivePeriod") + 1
--      (tomorrow), making the updated alias inactive today (isActiveToday = false).
--      Now updates IN-PLACE when v_start = lower(v_old."effectivePeriod"), keeping
--      it active immediately today.
--   2. SCD2 rotation now preserves v_old."fullNameVi" on the newly inserted row.

CREATE OR REPLACE FUNCTION hr."fnUpdateEmployeeAlias"(
    p_alias_id        BIGINT,
    p_new_alias_raw   CHARACTER VARYING,
    p_branch_code     CHARACTER VARYING,
    p_effective_from  DATE,
    p_effective_to    DATE,
    p_is_preferred    BOOLEAN,
    p_actor_email     CHARACTER VARYING,
    p_actor_role      CHARACTER VARYING,
    p_dept_name       CHARACTER VARYING DEFAULT NULL::CHARACTER VARYING
)
RETURNS TABLE(
    "aliasId"            BIGINT,
    "employeeId"         BIGINT,
    "aliasRaw"           CHARACTER VARYING,
    "branchId"           INTEGER,
    "isPreferredDisplay" BOOLEAN,
    "actionTaken"        CHARACTER VARYING
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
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

    -- Update in-place when key & branch match OR when correcting a same-day entry
    IF (hr."fnAliasKey"(v_alias_raw) = v_old."aliasKey"
        AND COALESCE(v_branch_id, 0) = v_old."branchScopeKey")
       OR (v_start = lower(v_old."effectivePeriod")) THEN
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
            "branchId"           = v_branch_id,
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
        "employeeId", "branchId", "aliasRaw", "deptName", "fullNameVi",
        "effectivePeriod", "aliasSource", "isPreferredDisplay",
        "confirmedBy", "confirmedDate"
    )
    VALUES (
        v_old."employeeId", v_branch_id, v_alias_raw, v_dept, v_old."fullNameVi",
        daterange(v_start, v_end_excl, '[)'),
        'MANUAL', v_pref, v_email, clock_timestamp()
    )
    RETURNING ins."aliasId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_old."employeeId", v_alias_raw::VARCHAR,
                        v_branch_id, v_pref, 'SCD2_ROTATED'::VARCHAR;
END $function$;

GRANT EXECUTE ON FUNCTION hr."fnUpdateEmployeeAlias"(
    BIGINT, VARCHAR, VARCHAR, DATE, DATE, BOOLEAN, VARCHAR, VARCHAR, VARCHAR
) TO hr_portal_rw;
