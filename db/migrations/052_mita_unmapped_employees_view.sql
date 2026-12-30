-- 052_mita_unmapped_employees_view.sql
-- Exposes active MITA employees missing a preferred schedule alias (plus any future
-- unmapped corePunch.deviceEmployeeCode) via hr."vwMitaUnmappedEmployees",
-- and adds hr."fnUpsertEmployeePreferredAlias" so HR can either create a brand-new
-- employee OR enrich/map an existing MITA employee in one click from /aliases.

DROP VIEW IF EXISTS hr."vwMitaUnmappedEmployees";
CREATE VIEW hr."vwMitaUnmappedEmployees" AS
WITH punch_stats AS (
    SELECT
        UPPER(TRIM(p."deviceEmployeeCode")) AS dev_key,
        COUNT(*) FILTER (WHERE p."punchDate" >= (CURRENT_DATE - 30))::INTEGER AS punch_30d,
        MAX(p."punchDate")::DATE AS last_punch_date
    FROM hr."corePunch" p
    WHERE NULLIF(TRIM(p."deviceEmployeeCode"), '') IS NOT NULL
    GROUP BY UPPER(TRIM(p."deviceEmployeeCode"))
),
emp_alias_flags AS (
    SELECT
        e."employeeId",
        e."employeeCode",
        e."deviceEmployeeCode",
        e."displayName",
        b."branchCode",
        e."deptName",
        COUNT(al."aliasId")::INTEGER AS alias_cnt,
        COALESCE(BOOL_OR(al."isPreferredDisplay"), FALSE) AS has_pref
    FROM hr."coreEmployee" e
    LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    LEFT JOIN hr."coreEmployeeAlias" al
      ON al."employeeId" = e."employeeId"
     AND al."effectivePeriod" @> CURRENT_DATE
    WHERE e."isCurrent" = TRUE
      AND e."isActive" = TRUE
      AND UPPER(e."employeeCode") <> '99999'
      AND UPPER(e."employeeCode") NOT LIKE 'DEMO%'
    GROUP BY e."employeeId", e."employeeCode", e."deviceEmployeeCode", e."displayName", b."branchCode", e."deptName"
)
SELECT
    'NO_PREF_ALIAS'::VARCHAR(24) AS "issueType",
    ef."employeeCode"::VARCHAR(50) AS "employeeCode",
    ef."deviceEmployeeCode"::VARCHAR(50) AS "deviceEmployeeCode",
    ef."displayName"::TEXT AS "displayName",
    ef."branchCode"::VARCHAR(20) AS "branchCode",
    ef."deptName"::TEXT AS "deptName",
    COALESCE(ps.punch_30d, 0) AS "punchCount30d",
    ps.last_punch_date AS "lastPunchDate",
    ef.alias_cnt AS "aliasCount"
FROM emp_alias_flags ef
LEFT JOIN punch_stats ps
  ON ps.dev_key = UPPER(TRIM(COALESCE(ef."deviceEmployeeCode", ef."employeeCode", '')))
WHERE ef.alias_cnt = 0 OR NOT ef.has_pref

UNION ALL

SELECT
    'UNMAPPED_PUNCH'::VARCHAR(24) AS "issueType",
    ps.dev_key::VARCHAR(50) AS "employeeCode",
    ps.dev_key::VARCHAR(50) AS "deviceEmployeeCode",
    ('Mã máy MITA ' || ps.dev_key)::TEXT AS "displayName",
    NULL::VARCHAR(20) AS "branchCode",
    NULL::TEXT AS "deptName",
    ps.punch_30d AS "punchCount30d",
    ps.last_punch_date AS "lastPunchDate",
    0 AS "aliasCount"
FROM punch_stats ps
WHERE ps.dev_key <> '99999'
  AND NOT EXISTS (
      SELECT 1 FROM hr."coreEmployee" e
      WHERE e."isCurrent" = TRUE
        AND (
            UPPER(TRIM(COALESCE(e."deviceEmployeeCode", ''))) = ps.dev_key
            OR UPPER(TRIM(e."employeeCode")) = ps.dev_key
        )
  )
ORDER BY "lastPunchDate" DESC NULLS LAST, "punchCount30d" DESC, "employeeCode" ASC;

CREATE OR REPLACE FUNCTION hr."fnUpsertEmployeePreferredAlias"(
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
    "aliasRaw"     TEXT,
    "actionCode"   VARCHAR
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
#variable_conflict use_column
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
    v_eid   BIGINT;
    v_aid   BIGINT;
    v_res   RECORD;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR') THEN
        RAISE EXCEPTION 'Role % không có quyền thêm/cập nhật nhân viên.', v_role USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF v_code = '' THEN
        RAISE EXCEPTION 'Vui lòng nhập Mã nhân viên.' USING ERRCODE = '22023';
    END IF;
    IF v_alias = '' THEN
        v_alias := v_name;
    END IF;

    SELECT e."employeeId" INTO v_eid
    FROM hr."coreEmployee" e
    WHERE UPPER(e."employeeCode") = v_code AND e."isCurrent" = TRUE
    LIMIT 1;

    IF v_eid IS NULL THEN
        SELECT * INTO v_res
        FROM hr."fnCreateEmployeeWithAlias"(
            v_code, v_name, v_alias, v_bc, v_dept, v_dev, v_email, v_role
        );
        RETURN QUERY SELECT v_res."employeeId", v_res."aliasId", v_res."employeeCode", v_res."aliasRaw", 'CREATED'::VARCHAR;
        RETURN;
    END IF;

    IF v_bc <> '' AND v_bc <> 'ALL' THEN
        SELECT b."branchId" INTO v_bid
        FROM hr."coreBranch" b
        WHERE UPPER(b."branchCode") = v_bc
        LIMIT 1;
    END IF;

    UPDATE hr."coreEmployee"
    SET "branchId"           = COALESCE(v_bid, "branchId"),
        "deptName"           = COALESCE(v_dept, "deptName"),
        "deviceEmployeeCode" = COALESCE(v_dev, "deviceEmployeeCode"),
        "updatedDate"        = clock_timestamp()
    WHERE "employeeId" = v_eid AND "isCurrent" = TRUE;

    UPDATE hr."coreEmployeeAlias"
    SET "isPreferredDisplay" = FALSE
    WHERE "employeeId" = v_eid
      AND "branchId" IS NULL
      AND "isPreferredDisplay" = TRUE;

    SELECT al."aliasId" INTO v_aid
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = v_eid
      AND al."branchId" IS NULL
      AND al."aliasKey" = hr."fnAliasKey"(v_alias)
      AND al."effectivePeriod" @> CURRENT_DATE
    ORDER BY al."aliasId" DESC
    LIMIT 1;

    IF v_aid IS NOT NULL THEN
        UPDATE hr."coreEmployeeAlias"
        SET "isPreferredDisplay" = TRUE,
            "aliasRaw"           = v_alias,
            "deptName"           = COALESCE(v_dept, "deptName"),
            "fullNameVi"         = COALESCE(NULLIF(v_name, ''), "fullNameVi"),
            "confirmedBy"        = v_email,
            "confirmedDate"      = clock_timestamp()
        WHERE "aliasId" = v_aid;
    ELSE
        INSERT INTO hr."coreEmployeeAlias" (
            "employeeId", "branchId", "aliasRaw",
            "effectivePeriod", "aliasSource", "confirmedBy", "confirmedDate",
            "isPreferredDisplay", "deptName", "fullNameVi"
        ) VALUES (
            v_eid, NULL, v_alias,
            daterange(CURRENT_DATE, NULL, '[)'), 'MANUAL',
            v_email, clock_timestamp(), TRUE, v_dept, NULLIF(v_name, '')
        )
        RETURNING "aliasId" INTO v_aid;
    END IF;

    RETURN QUERY SELECT v_eid, v_aid, v_code, v_alias, 'MAPPED'::VARCHAR;
END $function$;

GRANT SELECT ON hr."vwMitaUnmappedEmployees" TO hr_portal_ro;
GRANT EXECUTE ON FUNCTION hr."fnUpsertEmployeePreferredAlias"(VARCHAR, TEXT, TEXT, VARCHAR, TEXT, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
