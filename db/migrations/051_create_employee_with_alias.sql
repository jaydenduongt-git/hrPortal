-- 051_create_employee_with_alias.sql
-- Adds SECURITY DEFINER RPC hr."fnCreateEmployeeWithAlias" so HR/Founder can create
-- a new employee record (hr."coreEmployee") and preferred schedule alias (hr."coreEmployeeAlias")
-- atomically from /aliases.

CREATE OR REPLACE FUNCTION hr."fnCreateEmployeeWithAlias"(
    p_employee_code VARCHAR,
    p_display_name  TEXT,
    p_alias_raw     TEXT,
    p_branch_code   VARCHAR,
    p_dept_name     TEXT,
    p_device_code   VARCHAR,
    p_actor_email   VARCHAR,
    p_actor_role    VARCHAR
)
RETURNS TABLE (
    "employeeId"   BIGINT,
    "aliasId"      BIGINT,
    "employeeCode" VARCHAR,
    "aliasRaw"     TEXT
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role  VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_code  VARCHAR(50) := UPPER(TRIM(COALESCE(p_employee_code, '')));
    v_name  TEXT := TRIM(COALESCE(p_display_name, ''));
    v_alias TEXT := TRIM(COALESCE(p_alias_raw, ''));
    v_dept  TEXT := NULLIF(TRIM(COALESCE(p_dept_name, '')), '');
    v_dev   VARCHAR(50) := NULLIF(TRIM(COALESCE(p_device_code, '')), '');
    v_bc    VARCHAR(20) := UPPER(TRIM(COALESCE(p_branch_code, '')));
    v_bid   INTEGER := NULL;
    v_key   TEXT;
    v_eid   BIGINT;
    v_aid   BIGINT;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % không có quyền thêm nhân viên mới.', v_role USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF v_code = '' OR v_code !~ '^[A-Z0-9_-]{3,30}$' THEN
        RAISE EXCEPTION 'Mã nhân viên không hợp lệ (3–30 ký tự chữ/số, ví dụ: PMK00250).' USING ERRCODE = '22023';
    END IF;
    IF v_name = '' THEN
        RAISE EXCEPTION 'Vui lòng nhập Họ và Tên nhân viên.' USING ERRCODE = '22023';
    END IF;
    IF v_alias = '' THEN
        v_alias := v_name;
    END IF;

    IF EXISTS (
        SELECT 1 FROM hr."coreEmployee" e
        WHERE UPPER(e."employeeCode") = v_code AND e."isCurrent" = TRUE
    ) THEN
        RAISE EXCEPTION 'Mã nhân viên % đã tồn tại trong hệ thống.', v_code USING ERRCODE = '23505';
    END IF;

    IF v_bc <> '' AND v_bc <> 'ALL' THEN
        SELECT b."branchId" INTO v_bid
        FROM hr."coreBranch" b
        WHERE UPPER(b."branchCode") = v_bc
        LIMIT 1;
        IF v_bid IS NULL THEN
            RAISE EXCEPTION 'Không tìm thấy chi nhánh %.', v_bc USING ERRCODE = 'P0002';
        END IF;
    END IF;

    INSERT INTO hr."coreEmployee" (
        "employeeCode", "deviceEmployeeCode", "displayName", "nickName",
        "branchId", "deptName", "isActive", "versionNo", "changeType", "validPeriod"
    ) VALUES (
        v_code, v_dev, v_name, v_alias,
        v_bid, v_dept, TRUE, 1, 'INSERT', tstzrange(clock_timestamp(), NULL, '[)')
    )
    RETURNING hr."coreEmployee"."employeeId" INTO v_eid;

    v_key := hr."fnAliasKey"(v_alias);
    INSERT INTO hr."coreEmployeeAlias" (
        "employeeId", "branchId", "aliasRaw", "aliasKey",
        "effectivePeriod", "aliasSource", "confirmedBy", "confirmedDate",
        "isPreferredDisplay", "deptName", "fullNameVi"
    ) VALUES (
        v_eid, NULL, v_alias, v_key,
        daterange(CURRENT_DATE, NULL, '[)'), 'MANUAL',
        v_email, clock_timestamp(), TRUE, v_dept, v_name
    )
    RETURNING hr."coreEmployeeAlias"."aliasId" INTO v_aid;

    RETURN QUERY SELECT v_eid, v_aid, v_code, v_alias;
END $function$;

GRANT EXECUTE ON FUNCTION hr."fnCreateEmployeeWithAlias"(VARCHAR, TEXT, TEXT, VARCHAR, TEXT, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
