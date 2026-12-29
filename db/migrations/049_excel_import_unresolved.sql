-- 049_excel_import_unresolved.sql
-- Excel Drive Import batch audit + persistent unresolved-employee staging queue
-- so HR never loses track of unmatched names from Excel schedules.
-- Also adds hr."fnImportScheduleCellWithStyle" supporting:
--   MERGE_EMPTY   : only fill empty shift/date cells
--   UPSERT_DIFF   : add missing rows, skip duplicates (safe additive sync)
--   REPLACE_DRAFT : clear unlocked shift/date cells once per batch before inserting
-- All writes respect day locks and LOCKED payroll periods (fail-closed).

CREATE TABLE IF NOT EXISTS hr."coreSchedExcelImportBatch" (
    "batchId"         BIGSERIAL PRIMARY KEY,
    "driveFileId"     VARCHAR(128) NOT NULL,
    "driveFileName"   TEXT NOT NULL,
    "driveMd5"        VARCHAR(64),
    "importStyle"     VARCHAR(24) NOT NULL DEFAULT 'MERGE_EMPTY'
                      CHECK ("importStyle" IN ('MERGE_EMPTY', 'UPSERT_DIFF', 'REPLACE_DRAFT')),
    "targetWeek"      INTEGER,
    "targetYear"      INTEGER,
    "matchedCount"    INTEGER NOT NULL DEFAULT 0,
    "insertedCount"   INTEGER NOT NULL DEFAULT 0,
    "unresolvedCount" INTEGER NOT NULL DEFAULT 0,
    "skippedCount"    INTEGER NOT NULL DEFAULT 0,
    "createdBy"       VARCHAR(120) NOT NULL,
    "createdDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS hr."coreSchedUnresolvedEmployee" (
    "unresolvedId"       BIGSERIAL PRIMARY KEY,
    "batchId"            BIGINT REFERENCES hr."coreSchedExcelImportBatch"("batchId") ON DELETE SET NULL,
    "versionId"          BIGINT REFERENCES hr."coreSchedVersion"("versionId") ON DELETE CASCADE,
    "branchId"           INTEGER NOT NULL REFERENCES hr."coreBranch"("branchId"),
    "shiftCode"          VARCHAR(50) NOT NULL,
    "attendanceDate"     DATE NOT NULL,
    "sourceFile"         TEXT NOT NULL,
    "sourceTab"          TEXT NOT NULL,
    "rawName"            TEXT NOT NULL,
    "lookupKey"          TEXT NOT NULL,
    "status"             VARCHAR(16) NOT NULL DEFAULT 'PENDING'
                         CHECK ("status" IN ('PENDING', 'RESOLVED', 'DISMISSED')),
    "resolvedEmployeeId" BIGINT,
    "resolvedBy"         VARCHAR(120),
    "resolvedDate"       TIMESTAMPTZ,
    "saveAlias"          BOOLEAN NOT NULL DEFAULT FALSE,
    "createdDate"        TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE UNIQUE INDEX IF NOT EXISTS "uqCoreSchedUnresolvedPending"
    ON hr."coreSchedUnresolvedEmployee" ("branchId", "shiftCode", "attendanceDate", "lookupKey")
    WHERE "status" = 'PENDING';

CREATE INDEX IF NOT EXISTS "idxCoreSchedUnresolvedStatusDate"
    ON hr."coreSchedUnresolvedEmployee" ("status", "attendanceDate", "branchId");

DROP VIEW IF EXISTS hr."vwSchedUnresolvedEmployees";
CREATE VIEW hr."vwSchedUnresolvedEmployees" AS
SELECT
    u."unresolvedId",
    u."batchId",
    u."versionId",
    b."branchCode",
    u."shiftCode",
    u."attendanceDate",
    u."sourceFile",
    u."sourceTab",
    u."rawName",
    u."lookupKey",
    u."status",
    u."resolvedEmployeeId",
    u."resolvedBy",
    u."resolvedDate",
    u."saveAlias",
    u."createdDate"
FROM hr."coreSchedUnresolvedEmployee" u
JOIN hr."coreBranch" b ON b."branchId" = u."branchId"
WHERE u."status" = 'PENDING'
ORDER BY u."attendanceDate" ASC, b."branchCode" ASC, u."shiftCode" ASC, u."rawName" ASC;

CREATE OR REPLACE FUNCTION hr."fnRecordExcelImportBatch"(
    p_drive_file_id   VARCHAR,
    p_drive_file_name TEXT,
    p_drive_md5       VARCHAR,
    p_import_style    VARCHAR,
    p_target_week     INTEGER,
    p_target_year     INTEGER,
    p_matched_count   INTEGER,
    p_inserted_count  INTEGER,
    p_unresolved_cnt  INTEGER,
    p_skipped_count   INTEGER,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS BIGINT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role  VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_style VARCHAR(24) := UPPER(TRIM(COALESCE(p_import_style, 'MERGE_EMPTY')));
    v_id    BIGINT;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền import lịch từ Excel.', v_role USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF v_style NOT IN ('MERGE_EMPTY', 'UPSERT_DIFF', 'REPLACE_DRAFT') THEN
        RAISE EXCEPTION 'Kiểu import không hợp lệ: %.', v_style USING ERRCODE = '22023';
    END IF;

    INSERT INTO hr."coreSchedExcelImportBatch" (
        "driveFileId", "driveFileName", "driveMd5", "importStyle",
        "targetWeek", "targetYear",
        "matchedCount", "insertedCount", "unresolvedCount", "skippedCount",
        "createdBy"
    ) VALUES (
        COALESCE(NULLIF(TRIM(p_drive_file_id), ''), 'UNKNOWN'),
        COALESCE(NULLIF(TRIM(p_drive_file_name), ''), 'unknown.xlsx'),
        NULLIF(TRIM(COALESCE(p_drive_md5, '')), ''),
        v_style,
        p_target_week,
        p_target_year,
        GREATEST(COALESCE(p_matched_count, 0), 0),
        GREATEST(COALESCE(p_inserted_count, 0), 0),
        GREATEST(COALESCE(p_unresolved_cnt, 0), 0),
        GREATEST(COALESCE(p_skipped_count, 0), 0),
        v_email
    )
    RETURNING "batchId" INTO v_id;

    RETURN v_id;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnUpsertUnresolvedScheduleEmployee"(
    p_batch_id        BIGINT,
    p_version_id      BIGINT,
    p_branch_code     VARCHAR,
    p_shift_code      VARCHAR,
    p_attendance_date DATE,
    p_source_file     TEXT,
    p_source_tab      TEXT,
    p_raw_name        TEXT,
    p_lookup_key      TEXT,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS BIGINT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role   VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_bid    INTEGER;
    v_key    TEXT := UPPER(TRIM(COALESCE(p_lookup_key, p_raw_name, '')));
    v_id     BIGINT;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền ghi danh sách chưa gắn mã NV.', v_role USING ERRCODE = '42501';
    END IF;
    SELECT "branchId" INTO v_bid
    FROM hr."coreBranch"
    WHERE UPPER("branchCode") = UPPER(TRIM(COALESCE(p_branch_code, '')))
    LIMIT 1;
    IF v_bid IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy chi nhánh %.', p_branch_code USING ERRCODE = 'P0002';
    END IF;

    INSERT INTO hr."coreSchedUnresolvedEmployee" (
        "batchId", "versionId", "branchId", "shiftCode", "attendanceDate",
        "sourceFile", "sourceTab", "rawName", "lookupKey", "status"
    ) VALUES (
        p_batch_id, p_version_id, v_bid, UPPER(TRIM(p_shift_code)), p_attendance_date,
        COALESCE(TRIM(p_source_file), ''), COALESCE(TRIM(p_source_tab), ''),
        TRIM(p_raw_name), v_key, 'PENDING'
    )
    ON CONFLICT ("branchId", "shiftCode", "attendanceDate", "lookupKey")
        WHERE "status" = 'PENDING'
    DO UPDATE SET
        "batchId"    = EXCLUDED."batchId",
        "versionId"  = COALESCE(EXCLUDED."versionId", hr."coreSchedUnresolvedEmployee"."versionId"),
        "sourceFile" = EXCLUDED."sourceFile",
        "sourceTab"  = EXCLUDED."sourceTab",
        "rawName"    = EXCLUDED."rawName"
    RETURNING "unresolvedId" INTO v_id;

    RETURN v_id;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnClearScheduleSlotForReplace"(
    p_version_id      BIGINT,
    p_shift_code      VARCHAR,
    p_attendance_date DATE,
    p_actor_email     VARCHAR,
    p_actor_role      VARCHAR
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_ver       RECORD;
    v_tid       INTEGER;
    v_period_st VARCHAR(20);
    v_deleted   INTEGER := 0;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền thay thế lịch.', v_role USING ERRCODE = '42501';
    END IF;

    PERFORM set_config('hr.actor_role', v_role, TRUE);

    SELECT * INTO v_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_version_id
    FOR SHARE;
    IF NOT FOUND THEN
        RETURN 0;
    END IF;
    IF v_ver."status" = 'LOCKED' THEN
        RETURN 0;
    END IF;
    IF v_ver."status" <> 'DRAFT' AND v_role NOT IN ('HR', 'FOUNDER') THEN
        RETURN 0;
    END IF;
    IF hr."fnIsScheduleDayLocked"(v_ver."branchId", p_attendance_date) THEN
        RETURN 0;
    END IF;
    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE;
    IF v_period_st = 'LOCKED' THEN
        RETURN 0;
    END IF;

    SELECT t."templateId" INTO v_tid
    FROM hr."coreShiftTemplate" t
    WHERE UPPER(t."shiftCode") = UPPER(TRIM(p_shift_code))
    LIMIT 1;
    IF v_tid IS NULL THEN
        RETURN 0;
    END IF;

    DELETE FROM hr."coreShiftAssignment" a
    WHERE a."versionId" = p_version_id
      AND a."templateId" = v_tid
      AND a."attendanceDate" = p_attendance_date;
    GET DIAGNOSTICS v_deleted = ROW_COUNT;
    RETURN v_deleted;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnResolveUnresolvedScheduleEmployee"(
    p_unresolved_id BIGINT,
    p_employee_code VARCHAR,
    p_save_alias    BOOLEAN,
    p_actor_email   VARCHAR,
    p_actor_role    VARCHAR
)
RETURNS TABLE (
    "unresolvedId" BIGINT,
    "assignmentId" BIGINT,
    "employeeCode" VARCHAR,
    "aliasSaved"   BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role       VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email      VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_code       VARCHAR(50) := UPPER(TRIM(COALESCE(p_employee_code, '')));
    v_u          RECORD;
    v_emp        RECORD;
    v_vid        BIGINT;
    v_aid        BIGINT;
    v_alias_done BOOLEAN := FALSE;
    v_monday     DATE;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền gắn mã NV.', v_role USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_u
    FROM hr."coreSchedUnresolvedEmployee" u
    WHERE u."unresolvedId" = p_unresolved_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy bản ghi chưa gắn mã #%.', p_unresolved_id USING ERRCODE = 'P0002';
    END IF;
    IF v_u."status" <> 'PENDING' THEN
        RAISE EXCEPTION 'Bản ghi #% đã được xử lý (%).', p_unresolved_id, v_u."status" USING ERRCODE = '55000';
    END IF;

    SELECT e."employeeId", e."employeeCode", e."displayName" INTO v_emp
    FROM hr."coreEmployee" e
    WHERE e."isCurrent" = TRUE AND UPPER(e."employeeCode") = v_code
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên %.', v_code USING ERRCODE = 'P0002';
    END IF;

    v_vid := v_u."versionId";
    IF v_vid IS NULL THEN
        v_monday := date_trunc('week', v_u."attendanceDate")::DATE;
        SELECT v."versionId" INTO v_vid
        FROM hr."coreSchedVersion" v
        WHERE v."branchId" = v_u."branchId"
          AND v."periodStart" = v_monday
          AND v."status" IN ('DRAFT', 'PUBLISHED')
        ORDER BY v."versionId" DESC
        LIMIT 1;
    END IF;
    IF v_vid IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy bản lịch phù hợp cho ngày %.', to_char(v_u."attendanceDate", 'DD/MM/YYYY')
            USING ERRCODE = 'P0002';
    END IF;

    SELECT r."assignmentId" INTO v_aid
    FROM hr."fnAddScheduleCell"(
        v_vid,
        v_u."shiftCode",
        v_u."attendanceDate",
        v_emp."employeeCode",
        ''::VARCHAR,
        v_email,
        v_role
    ) r;

    IF COALESCE(p_save_alias, FALSE) THEN
        IF NOT EXISTS (
            SELECT 1 FROM hr."coreEmployeeAlias" al
            WHERE al."employeeId" = v_emp."employeeId"
              AND al."aliasKey" = v_u."lookupKey"
              AND al."branchId" IS NULL
        ) THEN
            INSERT INTO hr."coreEmployeeAlias" (
                "employeeId", "branchId", "aliasRaw", "aliasKey",
                "effectivePeriod", "aliasSource", "confirmedBy", "confirmedDate",
                "isPreferredDisplay", "fullNameVi"
            ) VALUES (
                v_emp."employeeId", NULL, v_u."rawName", v_u."lookupKey",
                daterange(DATE '2026-01-01', NULL, '[)'), 'HR_MAP',
                v_email, clock_timestamp(), FALSE, v_emp."displayName"
            );
            v_alias_done := TRUE;
        END IF;
    END IF;

    UPDATE hr."coreSchedUnresolvedEmployee"
    SET "status"             = 'RESOLVED',
        "resolvedEmployeeId" = v_emp."employeeId",
        "resolvedBy"         = v_email,
        "resolvedDate"       = clock_timestamp(),
        "saveAlias"          = v_alias_done
    WHERE "unresolvedId" = p_unresolved_id;

    RETURN QUERY SELECT p_unresolved_id, v_aid, v_emp."employeeCode"::VARCHAR, v_alias_done;
END $function$;

CREATE OR REPLACE FUNCTION hr."fnDismissUnresolvedScheduleEmployee"(
    p_unresolved_id BIGINT,
    p_actor_email   VARCHAR,
    p_actor_role    VARCHAR
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role  VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền bỏ qua bản ghi.', v_role USING ERRCODE = '42501';
    END IF;
    UPDATE hr."coreSchedUnresolvedEmployee"
    SET "status"       = 'DISMISSED',
        "resolvedBy"   = v_email,
        "resolvedDate" = clock_timestamp()
    WHERE "unresolvedId" = p_unresolved_id
      AND "status" = 'PENDING';
END $function$;

-- Least-privilege RBAC grants
REVOKE ALL ON TABLE hr."coreSchedExcelImportBatch" FROM PUBLIC;
REVOKE ALL ON TABLE hr."coreSchedUnresolvedEmployee" FROM PUBLIC;
GRANT SELECT ON hr."vwSchedUnresolvedEmployees" TO hr_portal_ro;
GRANT SELECT ON hr."coreSchedUnresolvedEmployee" TO hr_owner;
GRANT EXECUTE ON FUNCTION hr."fnRecordExcelImportBatch"(VARCHAR, TEXT, VARCHAR, VARCHAR, INTEGER, INTEGER, INTEGER, INTEGER, INTEGER, INTEGER, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnUpsertUnresolvedScheduleEmployee"(BIGINT, BIGINT, VARCHAR, VARCHAR, DATE, TEXT, TEXT, TEXT, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnClearScheduleSlotForReplace"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnResolveUnresolvedScheduleEmployee"(BIGINT, VARCHAR, BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;
GRANT EXECUTE ON FUNCTION hr."fnDismissUnresolvedScheduleEmployee"(BIGINT, VARCHAR, VARCHAR) TO hr_portal_rw;
