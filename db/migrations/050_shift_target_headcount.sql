-- 050_shift_target_headcount.sql
-- Adds optional per-shift targetHeadcount ("định biên ca") on hr."coreBranchShift"
-- with a lightweight read view hr."vwShiftTargetHeadcounts" and SECURITY DEFINER setter RPC.
-- Enables live Thiếu / Đủ / Dư (e.g. 4/6 red, 6/6 green, 7/6 amber) badges on /lich.

ALTER TABLE hr."coreBranchShift"
    ADD COLUMN IF NOT EXISTS "targetHeadcount" INTEGER;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ckCoreBranchShiftTargetHeadcount'
          AND conrelid = 'hr."coreBranchShift"'::regclass
    ) THEN
        ALTER TABLE hr."coreBranchShift"
            ADD CONSTRAINT "ckCoreBranchShiftTargetHeadcount"
            CHECK ("targetHeadcount" IS NULL OR ("targetHeadcount" >= 0 AND "targetHeadcount" <= 100));
    END IF;
END $$;

DROP VIEW IF EXISTS hr."vwShiftTargetHeadcounts";
CREATE VIEW hr."vwShiftTargetHeadcounts" AS
SELECT
    b."branchCode",
    bs."shiftCode",
    bs."scheduleGroup",
    bs."targetHeadcount",
    bs."startLocal",
    bs."endLocal"
FROM hr."coreBranchShift" bs
JOIN hr."coreBranch" b ON b."branchId" = bs."branchId"
WHERE upper_inf(bs."validPeriod");

CREATE OR REPLACE FUNCTION hr."fnSetShiftTargetHeadcount"(
    p_branch_code      VARCHAR,
    p_shift_code       VARCHAR,
    p_target_headcount INTEGER,
    p_actor_email      VARCHAR,
    p_actor_role       VARCHAR
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_bid  INTEGER;
    v_cnt  INTEGER := 0;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền chỉnh định biên ca.', v_role USING ERRCODE = '42501';
    END IF;
    IF p_target_headcount IS NOT NULL AND (p_target_headcount < 0 OR p_target_headcount > 100) THEN
        RAISE EXCEPTION 'Định biên ca phải từ 0 đến 100.' USING ERRCODE = '22023';
    END IF;

    SELECT "branchId" INTO v_bid
    FROM hr."coreBranch"
    WHERE UPPER("branchCode") = UPPER(TRIM(COALESCE(p_branch_code, '')))
    LIMIT 1;
    IF v_bid IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy chi nhánh %.', p_branch_code USING ERRCODE = 'P0002';
    END IF;

    UPDATE hr."coreBranchShift"
    SET "targetHeadcount" = p_target_headcount
    WHERE "branchId" = v_bid
      AND UPPER("shiftCode") = UPPER(TRIM(COALESCE(p_shift_code, '')))
      AND upper_inf("validPeriod");
    GET DIAGNOSTICS v_cnt = ROW_COUNT;

    IF v_cnt = 0 THEN
        RAISE EXCEPTION 'Không tìm thấy ca % tại %.', p_shift_code, p_branch_code USING ERRCODE = 'P0002';
    END IF;

    RETURN p_target_headcount;
END $function$;

GRANT SELECT ON hr."vwShiftTargetHeadcounts" TO hr_portal_ro;
GRANT EXECUTE ON FUNCTION hr."fnSetShiftTargetHeadcount"(VARCHAR, VARCHAR, INTEGER, VARCHAR, VARCHAR) TO hr_portal_rw;
