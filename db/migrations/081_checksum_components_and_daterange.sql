-- 081_checksum_components_and_daterange.sql
-- Batch C1:
--   1. Include dayMin, nightMin, and otMin in fnClosePayrollPeriod LOCK checksum
--      so shifts between regular/OT/night buckets always invalidate checksum.
--   2. Replace date_trunc('month', attendanceDate) with sargable date range.
--   3. Preserve hr_adjust_owner ownership, 0 PUBLIC EXEC, and pinned search_path.

BEGIN;

CREATE OR REPLACE FUNCTION hr."fnClosePayrollPeriod"(
    p_period_month date,
    p_action character varying,
    p_reason text,
    p_actor_email character varying,
    p_actor_role character varying
)
RETURNS TABLE(
    "periodMonth" date,
    "periodStatus" character varying,
    "lockVersion" integer,
    "finalChecksum" character
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
#variable_conflict use_column
DECLARE
    v_month    DATE := date_trunc('month', p_period_month)::DATE;
    v_next_mo  DATE := (date_trunc('month', p_period_month) + INTERVAL '1 month')::DATE;
    v_act      VARCHAR(20) := UPPER(BTRIM(COALESCE(p_action, '')));
    v_role     VARCHAR(30) := UPPER(BTRIM(COALESCE(p_actor_role, '')));
    v_email    VARCHAR(120) := BTRIM(COALESCE(p_actor_email, ''));
    v_reason   TEXT := NULLIF(BTRIM(COALESCE(p_reason, '')), '');
    v_prev     VARCHAR(20);
    v_next     VARCHAR(20);
    v_ver      INTEGER := 0;
    v_checksum CHAR(64);
    v_now      TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF v_act NOT IN ('VERIFY', 'LOCK', 'REOPEN') THEN
        RAISE EXCEPTION 'Hành động chốt tháng không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;
    IF v_act = 'VERIFY' AND v_role NOT IN ('FOUNDER', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Chỉ OPS_PAYROLL hoặc FOUNDER mới được xác nhận kỳ lương.' USING ERRCODE = '42501';
    END IF;
    IF v_act IN ('LOCK', 'REOPEN') AND v_role <> 'FOUNDER' THEN
        RAISE EXCEPTION 'Chỉ FOUNDER mới được khóa/mở khóa kỳ lương tháng.' USING ERRCODE = '42501';
    END IF;
    IF v_act = 'REOPEN' AND v_reason IS NULL THEN
        RAISE EXCEPTION 'Mở khóa kỳ lương bắt buộc phải có lý do.' USING ERRCODE = '22023';
    END IF;

    INSERT INTO hr."corePayrollPeriod" ("periodMonth", "periodStatus")
    VALUES (v_month, 'OPEN')
    ON CONFLICT ("periodMonth") DO NOTHING;

    SELECT pp."periodStatus", pp."lockVersion"
      INTO v_prev, v_ver
    FROM hr."corePayrollPeriod" pp
    WHERE pp."periodMonth" = v_month
    FOR UPDATE;

    IF v_act = 'VERIFY' THEN
        IF v_prev = 'LOCKED' THEN
            RAISE EXCEPTION 'Kỳ lương % đã khóa (LOCKED). FOUNDER phải Mở khóa (REOPEN) trước khi xác nhận lại.', v_month
                USING ERRCODE = '55000';
        END IF;
        v_next := 'VERIFIED';
    ELSIF v_act = 'LOCK' THEN
        v_next := 'LOCKED';
        v_ver := v_ver + 1;
        SELECT encode(
            sha256(
                convert_to(
                    COALESCE(
                        string_agg(
                            p."employeeCode"::text || '|' || p."attendanceDate"::text || '|' ||
                            p."shiftCode" || '|' || COALESCE(p."totalWorkingMin", 0)::text || '|' ||
                            COALESCE(p."dayMin", 0)::text || '|' ||
                            COALESCE(p."nightMin", 0)::text || '|' ||
                            COALESCE(p."otMin", 0)::text || '|' ||
                            COALESCE(p."totalManDay", 0)::text,
                            ';' ORDER BY p."employeeCode", p."attendanceDate", p."shiftCode"
                        ),
                        'EMPTY'
                    ),
                    'UTF8'
                )
            ),
            'hex'
        )::CHAR(64)
          INTO v_checksum
        FROM hr."vwDailyAttendance" p
        WHERE p."attendanceDate" >= v_month
          AND p."attendanceDate" < v_next_mo;
    ELSE
        v_next := 'REOPENED';
        v_ver := v_ver + 1;
    END IF;

    UPDATE hr."corePayrollPeriod"
    SET "periodStatus" = v_next,
        "lockVersion" = v_ver,
        "finalChecksum" = COALESCE(v_checksum, hr."corePayrollPeriod"."finalChecksum"),
        "verifiedBy" = CASE WHEN v_act = 'VERIFY' THEN v_email ELSE "verifiedBy" END,
        "verifiedDate" = CASE WHEN v_act = 'VERIFY' THEN v_now ELSE "verifiedDate" END,
        "lockedBy" = CASE WHEN v_act = 'LOCK' THEN v_email ELSE "lockedBy" END,
        "lockedDate" = CASE WHEN v_act = 'LOCK' THEN v_now ELSE "lockedDate" END,
        "updatedDate" = v_now
    WHERE "periodMonth" = v_month;

    INSERT INTO hr."corePayrollPeriodAudit" (
        "periodMonth", "actionCode", "fromStatus", "toStatus", "lockVersion", "checksum", "reason", "actorEmail", "actorRole", "actionDate"
    )
    VALUES (
        v_month, v_act, v_prev, v_next, v_ver, v_checksum, v_reason, v_email, v_role, v_now
    );

    RETURN QUERY SELECT v_month, v_next, v_ver, v_checksum;
END;
$function$;

ALTER FUNCTION hr."fnClosePayrollPeriod"(DATE, VARCHAR, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnClosePayrollPeriod"(DATE, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnClosePayrollPeriod"(DATE, VARCHAR, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
ALTER FUNCTION hr."fnClosePayrollPeriod"(DATE, VARCHAR, TEXT, VARCHAR, VARCHAR) SET search_path = pg_catalog, hr, pg_temp;

COMMIT;
