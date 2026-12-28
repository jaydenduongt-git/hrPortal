-- 027_prelim_full_queue_and_bulk_approve.sql
-- 1. Upgrades hr."vwPrelimReview" to include ALL 5 exception categories:
--      (a) Missed Clock...  (b) Excess Punches  (c) No Punch
--      (d) Have punches but no name on the calendar (UNSCHEDULED_PUNCH)
--      (e) Anything else not meeting BRD (> 2 Shifts, Overlapping Shifts, etc.)
--    And hides already-APPROVED rows from needsAttention so clicking "Duyệt"
--    cleanly moves them from Sơ duyệt (Cần xử lý) -> Đã duyệt (Reviewed).
-- 2. Adds hr."fnBulkApproveAttendanceDecisions" for HR mass approval.
-- Safe to apply 2x idempotently.

CREATE OR REPLACE VIEW hr."vwPrelimReview" AS
WITH punch_agg AS (
    SELECT
        p."employeeCode",
        p."attendanceDate",
        (ARRAY_AGG(TO_CHAR(timezone('Asia/Ho_Chi_Minh', p."effectivePunchDate"), 'HH24:MI')
            ORDER BY p."effectivePunchDate"))[1] AS "punch1",
        (ARRAY_AGG(TO_CHAR(timezone('Asia/Ho_Chi_Minh', p."effectivePunchDate"), 'HH24:MI')
            ORDER BY p."effectivePunchDate"))[2] AS "punch2",
        (ARRAY_AGG(TO_CHAR(timezone('Asia/Ho_Chi_Minh', p."effectivePunchDate"), 'HH24:MI')
            ORDER BY p."effectivePunchDate"))[3] AS "punch3",
        (ARRAY_AGG(TO_CHAR(timezone('Asia/Ho_Chi_Minh', p."effectivePunchDate"), 'HH24:MI')
            ORDER BY p."effectivePunchDate"))[4] AS "punch4",
        COUNT(*)::INTEGER AS "punchCount"
    FROM hr."vwEffectivePunch" p
    WHERE NOT COALESCE(p."isSuppressed", FALSE)
    GROUP BY p."employeeCode", p."attendanceDate"
),
payroll_rows AS (
    SELECT
        pf."payrollFinalId",
        pf."employeeId",
        e."employeeCode",
        e."displayName",
        hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
        COALESCE(b."branchCode", '—')::VARCHAR(20) AS "branchCode",
        pf."attendanceDate",
        pf."shiftCode",
        t."startLocal",
        CASE
            WHEN t."templateId" IS NOT NULL THEN (t."startLocal" + make_interval(mins => t."durationMin"))
            ELSE NULL
        END AS "endLocal",
        pa."punch1",
        pa."punch2",
        pa."punch3",
        pa."punch4",
        COALESCE(pa."punchCount", 0) AS "punchCount",
        pf."totalWorkingMin",
        pf."dayMin",
        pf."nightMin",
        pf."otMin",
        pf."totalManDay",
        pf."punchStatusFlag",
        pf."allowEarly" AS "srcAllowEarly",
        pf."allowLate" AS "srcAllowLate",
        pf."extraShiftFlag" AS "srcExtraShiftFlag",
        d."decisionId",
        COALESCE(d."revision", 0) AS "revision",
        COALESCE(d."status", 'UNREVIEWED')::VARCHAR(20) AS "decisionStatus",
        COALESCE(d."allowEarly", pf."allowEarly") AS "allowEarly",
        COALESCE(d."allowLate", pf."allowLate") AS "allowLate",
        COALESCE(d."extraShiftFlag", pf."extraShiftFlag") AS "extraShiftFlag",
        d."note",
        d."reviewedBy",
        d."approvedBy",
        (
            COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED'
            AND (
                COALESCE(pf."punchStatusFlag", 'OK') NOT IN ('OK', 'Valid', 'Normal', 'Paired Punches', '4 Punches', '')
                OR COALESCE(pf."extraShiftFlag", FALSE)
                OR COALESCE(d."status", 'UNREVIEWED') = 'PENDING'
            )
        ) AS "needsAttention"
    FROM hr."corePayrollFinal" pf
    JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = pf."employeeId"
    LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    LEFT JOIN LATERAL (
        SELECT st."templateId", st."startLocal", st."durationMin"
        FROM hr."coreShiftTemplate" st
        WHERE hr."fnShiftKey"(st."shiftCode"::text) = hr."fnShiftKey"(pf."shiftCode"::text)
          AND st."effectiveStatus" = 'ACTIVE'
          AND upper_inf(st."validPeriod")
        ORDER BY st."versionNo" DESC
        LIMIT 1
    ) t ON TRUE
    LEFT JOIN LATERAL (
        SELECT al."aliasRaw"
        FROM hr."coreEmployeeAlias" al
        WHERE al."employeeId" = pf."employeeId"
          AND al."branchId" IS NULL
          AND al."isPreferredDisplay" = TRUE
          AND al."effectivePeriod" @> pf."attendanceDate"
        ORDER BY al."aliasId" DESC
        LIMIT 1
    ) pn ON TRUE
    LEFT JOIN punch_agg pa
        ON pa."employeeCode" = e."employeeCode"
       AND pa."attendanceDate" = pf."attendanceDate"
    LEFT JOIN hr."coreAttendanceReviewDecision" d
        ON d."employeeId" = pf."employeeId"
       AND d."attendanceDate" = pf."attendanceDate"
       AND d."shiftCode" = pf."shiftCode"
       AND d."validToDate" IS NULL
    WHERE pf."isCurrent" = TRUE
),
unscheduled_punches AS (
    SELECT
        NULL::BIGINT AS "payrollFinalId",
        e."employeeId",
        e."employeeCode",
        e."displayName",
        hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
        COALESCE(b."branchCode", '—')::VARCHAR(20) AS "branchCode",
        pa."attendanceDate",
        'UNSCHEDULED'::VARCHAR(50) AS "shiftCode",
        NULL::TIME AS "startLocal",
        NULL::TIME AS "endLocal",
        pa."punch1",
        pa."punch2",
        pa."punch3",
        pa."punch4",
        pa."punchCount",
        0 AS "totalWorkingMin",
        0 AS "dayMin",
        0 AS "nightMin",
        0 AS "otMin",
        0.00::NUMERIC(10,2) AS "totalManDay",
        'No Name on Calendar'::VARCHAR(50) AS "punchStatusFlag",
        FALSE AS "srcAllowEarly",
        FALSE AS "srcAllowLate",
        TRUE AS "srcExtraShiftFlag",
        d."decisionId",
        COALESCE(d."revision", 0) AS "revision",
        COALESCE(d."status", 'UNREVIEWED')::VARCHAR(20) AS "decisionStatus",
        COALESCE(d."allowEarly", FALSE) AS "allowEarly",
        COALESCE(d."allowLate", FALSE) AS "allowLate",
        COALESCE(d."extraShiftFlag", TRUE) AS "extraShiftFlag",
        d."note",
        d."reviewedBy",
        d."approvedBy",
        (COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED') AS "needsAttention"
    FROM punch_agg pa
    JOIN hr."vwEmployeeCurrent" e ON e."employeeCode" = pa."employeeCode"
    LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    LEFT JOIN LATERAL (
        SELECT al."aliasRaw"
        FROM hr."coreEmployeeAlias" al
        WHERE al."employeeId" = e."employeeId"
          AND al."branchId" IS NULL
          AND al."isPreferredDisplay" = TRUE
          AND al."effectivePeriod" @> pa."attendanceDate"
        ORDER BY al."aliasId" DESC
        LIMIT 1
    ) pn ON TRUE
    LEFT JOIN hr."coreAttendanceReviewDecision" d
        ON d."employeeId" = e."employeeId"
       AND d."attendanceDate" = pa."attendanceDate"
       AND d."shiftCode" = 'UNSCHEDULED'
       AND d."validToDate" IS NULL
    WHERE NOT EXISTS (
        SELECT 1 FROM hr."corePayrollFinal" pf2
        WHERE pf2."employeeId" = e."employeeId"
          AND pf2."attendanceDate" = pa."attendanceDate"
          AND pf2."isCurrent" = TRUE
    )
    AND NOT EXISTS (
        SELECT 1 FROM hr."coreShiftAssignment" sa
        JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
        WHERE sa."employeeId" = e."employeeId"
          AND sa."attendanceDate" = pa."attendanceDate"
          AND sv.status IN ('DRAFT', 'PUBLISHED')
    )
)
SELECT * FROM payroll_rows
UNION ALL
SELECT * FROM unscheduled_punches
ORDER BY "attendanceDate" DESC, "employeeCode" ASC, "shiftCode" ASC;

-- Bulk approve RPC for HR specialists (skips locked periods & self-approved Ca Phát Sinh for non-FOUNDER)
CREATE OR REPLACE FUNCTION hr."fnBulkApproveAttendanceDecisions"(
    p_decision_ids BIGINT[],
    p_actor_email  VARCHAR,
    p_actor_role   VARCHAR
)
RETURNS TABLE (
    "approvedCount" INTEGER,
    "skippedCount"  INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_did       BIGINT;
    v_cur       RECORD;
    v_period_st VARCHAR(20);
    v_ok        INTEGER := 0;
    v_skip      INTEGER := 0;
    v_now       TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền duyệt hàng loạt.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người duyệt.' USING ERRCODE = '22023';
    END IF;

    FOREACH v_did IN ARRAY COALESCE(p_decision_ids, ARRAY[]::BIGINT[]) LOOP
        SELECT d.* INTO v_cur
        FROM hr."coreAttendanceReviewDecision" d
        WHERE d."decisionId" = v_did
          AND d."validToDate" IS NULL
          AND d."status" = 'PENDING'
        FOR UPDATE;
        IF NOT FOUND THEN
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

        IF v_cur."extraShiftFlag" AND v_role <> 'FOUNDER' AND LOWER(v_cur."reviewedBy") = LOWER(v_email) THEN
            v_skip := v_skip + 1;
            CONTINUE;
        END IF;

        UPDATE hr."coreAttendanceReviewDecision" d
        SET "validToDate" = v_now
        WHERE d."decisionId" = v_cur."decisionId";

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
END $$;

GRANT SELECT ON hr."coreShiftAssignment", hr."coreSchedVersion" TO hr_owner;
ALTER VIEW hr."vwPrelimReview" OWNER TO hr_owner;
GRANT SELECT ON hr."vwPrelimReview" TO hr_app;

ALTER FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnBulkApproveAttendanceDecisions"(BIGINT[], VARCHAR, VARCHAR) TO hr_portal_rw;
