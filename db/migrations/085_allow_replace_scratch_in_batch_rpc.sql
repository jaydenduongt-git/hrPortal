-- Migration 085: M3-05 — allow REPLACE_SCRATCH in hr."fnRecordExcelImportBatch"
-- to match the table CHECK constraint added in Migration 053.
-- Preserves SECURITY DEFINER, hr_adjust_owner, pinned search_path, and least-privilege GRANTs.

BEGIN;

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
    IF v_style NOT IN ('MERGE_EMPTY', 'UPSERT_DIFF', 'REPLACE_DRAFT', 'REPLACE_SCRATCH') THEN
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

GRANT SELECT, INSERT ON TABLE hr."coreSchedExcelImportBatch" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreSchedExcelImportBatch_batchId_seq" TO hr_adjust_owner;
ALTER FUNCTION hr."fnRecordExcelImportBatch"(VARCHAR, TEXT, VARCHAR, VARCHAR, INTEGER, INTEGER, INTEGER, INTEGER, INTEGER, INTEGER, VARCHAR, VARCHAR)
    OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnRecordExcelImportBatch"(VARCHAR, TEXT, VARCHAR, VARCHAR, INTEGER, INTEGER, INTEGER, INTEGER, INTEGER, INTEGER, VARCHAR, VARCHAR)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnRecordExcelImportBatch"(VARCHAR, TEXT, VARCHAR, VARCHAR, INTEGER, INTEGER, INTEGER, INTEGER, INTEGER, INTEGER, VARCHAR, VARCHAR)
    TO hr_portal_rw;

COMMIT;
