-- Migration 091: Match CĐ/CD shift variants via hr."fnShiftKey" in hr."fnRecordAttendanceDecision"
-- Root cause: vwPrelimReview normalizes shiftCode via hr."fnShiftKey" and picks the latest
-- active decision via LATERAL (ORDER BY decisionId DESC LIMIT 1), while fnRecordAttendanceDecision
-- still compared raw shiftCode equality. A DRAFT using the alternate CĐ/CD variant could shadow
-- an APPROVED decision and bypass revision/revoke guards.

CREATE OR REPLACE FUNCTION hr."fnRecordAttendanceDecision"(
    p_employee_code   character varying,
    p_attendance_date date,
    p_shift_code      character varying,
    p_expected_rev    integer,
    p_allow_early     boolean,
    p_allow_late      boolean,
    p_extra_shift     boolean,
    p_note            text,
    p_actor_email     character varying,
    p_actor_role      character varying
)
RETURNS TABLE(
    "decisionId"     bigint,
    "employeeCode"   character varying,
    "attendanceDate" date,
    "shiftCode"      character varying,
    revision         integer,
    "decisionStatus" character varying,
    "allowEarly"     boolean,
    "allowLate"      boolean,
    "extraShiftFlag" boolean,
    note             text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_code      VARCHAR(50) := UPPER(TRIM(COALESCE(p_employee_code, '')));
    v_shift     VARCHAR(50) := TRIM(COALESCE(p_shift_code, ''));
    v_shift_key TEXT := hr."fnShiftKey"(v_shift);
    v_note      TEXT := NULLIF(BTRIM(COALESCE(p_note, '')), '');
    v_eid       BIGINT;
    v_period_st VARCHAR(20);
    v_cur       RECORD;
    v_new_rev   INTEGER := 1;
    v_new_id    BIGINT;
    v_now       TIMESTAMPTZ;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền ghi nhận quyết định duyệt công.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' OR v_code = '' OR v_shift = '' OR p_attendance_date IS NULL THEN
        RAISE EXCEPTION 'Thiếu thông tin nhân viên, ngày hoặc ca làm việc.' USING ERRCODE = '22023';
    END IF;

    SELECT e."employeeId" INTO v_eid
    FROM hr."vwEmployeeCurrent" e
    WHERE UPPER(e."employeeCode") = v_code
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy nhân viên %.', v_code USING ERRCODE = 'P0002';
    END IF;

    IF v_role IN ('APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
        IF NOT EXISTS (
            SELECT 1 FROM hr."vwPrelimReview" v
            WHERE v."employeeId" = v_eid
              AND v."attendanceDate" = p_attendance_date
              AND hr."fnShiftKey"(v."shiftCode"::text) = v_shift_key
              AND v."scheduleGroup" = REPLACE(v_role, 'APPROVER_', '')
              AND v."shiftCode"::text <> 'UNSCHEDULED'
        ) THEN
            RAISE EXCEPTION 'Đội duyệt % chỉ được ghi nhận ca thuộc nhóm %.',
                v_role, REPLACE(v_role, 'APPROVER_', '')
                USING ERRCODE = '42501';
        END IF;
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương của ngày % đã khóa (LOCKED).', p_attendance_date USING ERRCODE = '55000';
    END IF;

    -- Serialize concurrent writers for (employee, date, normalized shiftKey),
    -- including when no active decision row exists yet (where FOR UPDATE locks 0 rows).
    -- Use ISO YYYY-MM-DD (DateStyle-independent) so all sessions derive the same lock key.
    PERFORM pg_advisory_xact_lock(
        hashtextextended(v_eid::text || '|' || to_char(p_attendance_date, 'YYYY-MM-DD') || '|' || v_shift_key, 0)
    );

    -- Lock the active decision for this normalized shiftKey, prioritizing APPROVED
    -- so a DRAFT under an alternate CĐ/CD variant can never shadow an APPROVED row.
    SELECT d.* INTO v_cur
    FROM hr."coreAttendanceReviewDecision" d
    WHERE d."employeeId" = v_eid
      AND d."attendanceDate" = p_attendance_date
      AND hr."fnShiftKey"(d."shiftCode"::text) = v_shift_key
      AND d."validToDate" IS NULL
    ORDER BY CASE WHEN d."status" = 'APPROVED' THEN 0 ELSE 1 END, d."decisionId" DESC
    LIMIT 1
    FOR UPDATE;

    IF FOUND THEN
        IF v_cur."status" = 'APPROVED' THEN
            RAISE EXCEPTION 'Bản ghi đã được duyệt (APPROVED). Vui lòng Thu hồi (Revoke) trước khi chỉnh sửa.' USING ERRCODE = '55000';
        END IF;
        IF p_expected_rev IS NOT NULL AND v_cur."revision" <> p_expected_rev THEN
            RAISE EXCEPTION 'Bản ghi đã bị người khác cập nhật (revision % ≠ %). Vui lòng tải lại.',
                v_cur."revision", p_expected_rev USING ERRCODE = '40001';
        END IF;
        v_new_rev := v_cur."revision" + 1;
        v_now := clock_timestamp();
        -- Close all active rows for this normalized shiftKey (including alternate CĐ/CD variants)
        -- so no stale row can resurface after closing the latest decision.
        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."employeeId" = v_eid
          AND d."attendanceDate" = p_attendance_date
          AND hr."fnShiftKey"(d."shiftCode"::text) = v_shift_key
          AND d."validToDate" IS NULL;
    ELSE
        v_now := clock_timestamp();
    END IF;

    INSERT INTO hr."coreAttendanceReviewDecision" AS ins (
        "employeeId", "attendanceDate", "shiftCode", "revision",
        "allowEarly", "allowLate", "extraShiftFlag", "note",
        "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
        "validFromDate"
    ) VALUES (
        v_eid, p_attendance_date, v_shift, v_new_rev,
        COALESCE(p_allow_early, FALSE), COALESCE(p_allow_late, FALSE), COALESCE(p_extra_shift, FALSE), v_note,
        'DRAFT', 'PORTAL', v_email, v_role, v_now,
        v_now
    ) RETURNING ins."decisionId" INTO v_new_id;

    RETURN QUERY SELECT
        v_new_id, v_code, p_attendance_date, v_shift, v_new_rev, 'DRAFT'::VARCHAR,
        COALESCE(p_allow_early, FALSE), COALESCE(p_allow_late, FALSE), COALESCE(p_extra_shift, FALSE), v_note;
END $function$;

ALTER FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
ALTER FUNCTION hr."fnRecordAttendanceDecision"(VARCHAR, DATE, VARCHAR, INTEGER, BOOLEAN, BOOLEAN, BOOLEAN, TEXT, VARCHAR, VARCHAR) SET search_path = pg_catalog, hr, pg_temp;

CREATE OR REPLACE FUNCTION hr."fnApproveAttendanceDecision"(
    p_decision_id  BIGINT,
    p_action       VARCHAR,
    p_actor_email  VARCHAR,
    p_actor_role   VARCHAR
)
RETURNS TABLE (
    "decisionId"     BIGINT,
    "decisionStatus" VARCHAR,
    "approvedBy"     VARCHAR,
    "approvedDate"   TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role         VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email        VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_act          VARCHAR(20) := UPPER(TRIM(COALESCE(p_action, '')));
    v_cur          RECORD;
    v_shift_key    TEXT;
    v_period_st    VARCHAR(20);
    v_new_st       VARCHAR(20);
    v_new_id       BIGINT;
    v_now          TIMESTAMPTZ;
    v_target_group VARCHAR(20);
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL', 'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
        RAISE EXCEPTION 'Không có quyền duyệt quyết định chấm công.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người duyệt.' USING ERRCODE = '22023';
    END IF;
    IF v_act NOT IN ('APPROVE', 'REVOKE') THEN
        RAISE EXCEPTION 'Hành động không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;

    -- Read key without row lock first so lock ordering ALWAYS matches fnRecordAttendanceDecision
    -- (advisory lock -> row lock) and prevents deadlocks under concurrent calls.
    SELECT d."employeeId", d."attendanceDate", d."shiftCode"
    INTO v_cur
    FROM hr."coreAttendanceReviewDecision" d
    WHERE d."decisionId" = p_decision_id
      AND d."validToDate" IS NULL;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy quyết định đang hiệu lực id=%', p_decision_id USING ERRCODE = 'P0002';
    END IF;

    v_shift_key := hr."fnShiftKey"(v_cur."shiftCode"::text);
    PERFORM pg_advisory_xact_lock(
        hashtextextended(v_cur."employeeId"::text || '|' || to_char(v_cur."attendanceDate", 'YYYY-MM-DD') || '|' || v_shift_key, 0)
    );

    -- Re-check active state and acquire row lock after advisory lock.
    SELECT d.* INTO v_cur
    FROM hr."coreAttendanceReviewDecision" d
    WHERE d."decisionId" = p_decision_id
      AND d."validToDate" IS NULL
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy quyết định đang hiệu lực id=%', p_decision_id USING ERRCODE = 'P0002';
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', v_cur."attendanceDate")::DATE
    FOR SHARE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương của ngày % đã khóa (LOCKED).', v_cur."attendanceDate" USING ERRCODE = '55000';
    END IF;

    IF v_role IN ('APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
        SELECT v."scheduleGroup" INTO v_target_group
        FROM hr."vwPrelimReview" v
        WHERE v."employeeId" = v_cur."employeeId"
          AND v."attendanceDate" = v_cur."attendanceDate"
          AND hr."fnShiftKey"(v."shiftCode"::text) = v_shift_key
        LIMIT 1;
        IF v_target_group IS DISTINCT FROM REPLACE(v_role, 'APPROVER_', '') THEN
            RAISE EXCEPTION 'Đội duyệt % chỉ được thao tác nhóm % (gặp %).',
                v_role, REPLACE(v_role, 'APPROVER_', ''), COALESCE(v_target_group, 'UNKNOWN')
                USING ERRCODE = '42501';
        END IF;
    END IF;

    v_now := clock_timestamp();
    IF v_act = 'APPROVE' THEN
        IF v_cur."status" NOT IN ('DRAFT', 'PENDING') THEN
            RAISE EXCEPTION 'Chỉ được duyệt bản ghi DRAFT/PENDING (hiện tại: %).', v_cur."status"
                USING ERRCODE = '55000';
        END IF;
        -- Never silently overwrite a different active APPROVED variant (e.g. CĐ vs CD)
        -- or a newer active DRAFT sharing the same normalized shiftKey.
        IF EXISTS (
            SELECT 1 FROM hr."coreAttendanceReviewDecision" d_app
            WHERE d_app."employeeId" = v_cur."employeeId"
              AND d_app."attendanceDate" = v_cur."attendanceDate"
              AND hr."fnShiftKey"(d_app."shiftCode"::text) = v_shift_key
              AND d_app."validToDate" IS NULL
              AND (
                  (d_app."status" = 'APPROVED' AND d_app."decisionId" <> v_cur."decisionId")
                  OR (v_cur."status" <> 'APPROVED' AND d_app."decisionId" > v_cur."decisionId")
              )
        ) THEN
            RAISE EXCEPTION 'Đã tồn tại quyết định APPROVED hoặc bản nháp mới hơn cho cùng ca. Vui lòng tải lại/Thu hồi trước khi duyệt.'
                USING ERRCODE = '55000';
        END IF;
        IF v_cur."extraShiftFlag" AND v_role <> 'FOUNDER' AND LOWER(v_cur."reviewedBy") = LOWER(v_email) THEN
            RAISE EXCEPTION 'Ca Phát Sinh yêu cầu người thứ 2 duyệt (khác người ghi nhận, trừ FOUNDER).'
                USING ERRCODE = '42501';
        END IF;
        v_new_st := 'APPROVED';
        -- Close all active variants for this normalized shiftKey so no stale row can resurface.
        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."employeeId" = v_cur."employeeId"
          AND d."attendanceDate" = v_cur."attendanceDate"
          AND hr."fnShiftKey"(d."shiftCode"::text) = v_shift_key
          AND d."validToDate" IS NULL;
    ELSE
        -- Prevent revoking a stale older DRAFT from creating a newer REVOKED row that shadows the latest DRAFT.
        IF v_cur."status" <> 'APPROVED' AND EXISTS (
            SELECT 1 FROM hr."coreAttendanceReviewDecision" d_new
            WHERE d_new."employeeId" = v_cur."employeeId"
              AND d_new."attendanceDate" = v_cur."attendanceDate"
              AND hr."fnShiftKey"(d_new."shiftCode"::text) = v_shift_key
              AND d_new."validToDate" IS NULL
              AND d_new."decisionId" > v_cur."decisionId"
        ) THEN
            RAISE EXCEPTION 'Bản nháp đã cũ hơn quyết định hiện tại cho cùng ca. Vui lòng tải lại.'
                USING ERRCODE = '55000';
        END IF;
        -- REVOKE only closes the exact targeted decision row so revoking a DRAFT
        -- can never silently close a different active APPROVED variant.
        v_new_st := 'REVOKED';
        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."decisionId" = v_cur."decisionId"
          AND d."validToDate" IS NULL;
    END IF;

    INSERT INTO hr."coreAttendanceReviewDecision" AS ins (
        "employeeId", "attendanceDate", "shiftCode", "revision",
        "allowEarly", "allowLate", "extraShiftFlag", "extraStartLocal", "extraEndLocal", "note",
        "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
        "approvedBy", "approvedRole", "approvedDate", "validFromDate"
    ) VALUES (
        v_cur."employeeId", v_cur."attendanceDate", v_cur."shiftCode", v_cur."revision" + 1,
        v_cur."allowEarly", v_cur."allowLate", v_cur."extraShiftFlag", v_cur."extraStartLocal", v_cur."extraEndLocal", v_cur."note",
        v_new_st, v_cur."sourceCode", v_cur."reviewedBy", v_cur."reviewedRole", v_cur."reviewedDate",
        v_email, v_role, v_now, v_now
    ) RETURNING ins."decisionId" INTO v_new_id;

    RETURN QUERY SELECT v_new_id, v_new_st, v_email, v_now;
END $$;

ALTER FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) TO hr_portal_rw;
ALTER FUNCTION hr."fnApproveAttendanceDecision"(BIGINT, VARCHAR, VARCHAR, VARCHAR) SET search_path = pg_catalog, hr, pg_temp;

CREATE OR REPLACE FUNCTION hr."fnBulkApproveAttendanceDecisions"(
    p_decision_ids bigint[],
    p_actor_email  character varying,
    p_actor_role   character varying
)
RETURNS TABLE("approvedCount" integer, "skippedCount" integer)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'hr', 'pg_temp'
AS $function$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_did       BIGINT;
    v_cur       RECORD;
    v_shift_key TEXT;
    v_period_st VARCHAR(20);
    v_ok        INTEGER := 0;
    v_skip      INTEGER := 0;
    v_now       TIMESTAMPTZ;
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'APPROVER_BAN_HANG', 'APPROVER_KHO_HANG', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền duyệt hàng loạt.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người duyệt.' USING ERRCODE = '22023';
    END IF;

    -- Sort deterministically by normalized advisory lock key, then decisionId,
    -- so concurrent batches with different CĐ/CD variant IDs never deadlock.
    FOR v_did IN
        SELECT d_ord."decisionId"
        FROM (
            SELECT DISTINCT ON (x)
                x AS "decisionId",
                COALESCE(
                    (
                        SELECT hashtextextended(
                            d."employeeId"::text || '|' || to_char(d."attendanceDate", 'YYYY-MM-DD') || '|' || hr."fnShiftKey"(d."shiftCode"::text),
                            0
                        )
                        FROM hr."coreAttendanceReviewDecision" d
                        WHERE d."decisionId" = x
                    ),
                    0::bigint
                ) AS "lockKey"
            FROM unnest(COALESCE(p_decision_ids, ARRAY[]::BIGINT[])) AS x
            WHERE x IS NOT NULL
        ) d_ord
        ORDER BY d_ord."lockKey", d_ord."decisionId"
    LOOP
        -- Read key without row lock first to keep lock ordering advisory -> row lock.
        SELECT d."employeeId", d."attendanceDate", d."shiftCode"
        INTO v_cur
        FROM hr."coreAttendanceReviewDecision" d
        WHERE d."decisionId" = v_did
          AND d."validToDate" IS NULL
          AND d."status" IN ('DRAFT', 'PENDING');
        IF NOT FOUND THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        v_shift_key := hr."fnShiftKey"(v_cur."shiftCode"::text);
        PERFORM pg_advisory_xact_lock(
            hashtextextended(v_cur."employeeId"::text || '|' || to_char(v_cur."attendanceDate", 'YYYY-MM-DD') || '|' || v_shift_key, 0)
        );

        SELECT d.* INTO v_cur
        FROM hr."coreAttendanceReviewDecision" d
        WHERE d."decisionId" = v_did
          AND d."validToDate" IS NULL
          AND d."status" IN ('DRAFT', 'PENDING')
        FOR UPDATE;
        IF NOT FOUND THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        -- Skip if another active APPROVED variant or a newer DRAFT exists for this normalized shiftKey.
        IF EXISTS (
            SELECT 1 FROM hr."coreAttendanceReviewDecision" d_app
            WHERE d_app."employeeId" = v_cur."employeeId"
              AND d_app."attendanceDate" = v_cur."attendanceDate"
              AND hr."fnShiftKey"(d_app."shiftCode"::text) = v_shift_key
              AND d_app."validToDate" IS NULL
              AND (
                  (d_app."status" = 'APPROVED' AND d_app."decisionId" <> v_cur."decisionId")
                  OR d_app."decisionId" > v_cur."decisionId"
              )
        ) THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        SELECT p."periodStatus" INTO v_period_st
        FROM hr."corePayrollPeriod" p
        WHERE p."periodMonth" = DATE_TRUNC('month', v_cur."attendanceDate")::DATE
        FOR SHARE;
        IF v_period_st = 'LOCKED' THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        IF v_role IN ('APPROVER_BAN_HANG', 'APPROVER_KHO_HANG') THEN
            IF NOT EXISTS (
                SELECT 1 FROM hr."vwPrelimReview" v
                WHERE v."employeeId" = v_cur."employeeId"
                  AND v."attendanceDate" = v_cur."attendanceDate"
                  AND hr."fnShiftKey"(v."shiftCode"::text) = v_shift_key
                  AND v."scheduleGroup" = REPLACE(v_role, 'APPROVER_', '')
                  AND v."shiftCode"::text <> 'UNSCHEDULED'
            ) THEN
                v_skip := v_skip + 1;
                CONTINUE;
            END IF;
        END IF;
        IF v_cur."extraShiftFlag" AND v_role <> 'FOUNDER' AND LOWER(v_cur."reviewedBy") = LOWER(v_email) THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        v_now := clock_timestamp();
        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."employeeId" = v_cur."employeeId"
          AND d."attendanceDate" = v_cur."attendanceDate"
          AND hr."fnShiftKey"(d."shiftCode"::text) = v_shift_key
          AND d."validToDate" IS NULL;

        INSERT INTO hr."coreAttendanceReviewDecision" (
            "employeeId", "attendanceDate", "shiftCode", "revision",
            "allowEarly", "allowLate", "extraShiftFlag", "extraStartLocal", "extraEndLocal", "note",
            "status", "sourceCode", "reviewedBy", "reviewedRole", "reviewedDate",
            "approvedBy", "approvedRole", "approvedDate", "validFromDate"
        ) VALUES (
            v_cur."employeeId", v_cur."attendanceDate", v_cur."shiftCode", v_cur."revision" + 1,
            v_cur."allowEarly", v_cur."allowLate", v_cur."extraShiftFlag", v_cur."extraStartLocal", v_cur."extraEndLocal", v_cur."note",
            'APPROVED', v_cur."sourceCode", v_cur."reviewedBy", v_cur."reviewedRole", v_cur."reviewedDate",
            v_email, v_role, v_now, v_now
        );
        v_ok := v_ok + 1;
    END LOOP;

    RETURN QUERY SELECT v_ok, v_skip;
END $function$;

ALTER FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) TO hr_portal_rw;
ALTER FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) SET search_path = pg_catalog, hr, pg_temp;
