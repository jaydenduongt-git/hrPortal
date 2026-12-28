-- 029_prelim_all_32_columns.sql
-- Appends the 13 missing columns from the "Prelim Review" sheet (32 sheet columns total)
-- to hr."vwPrelimReview" while preserving all 35 existing columns in exact order and
-- keeping INNER JOIN hr."coreBranch" so null-CN rows remain excluded.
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
        MIN(p."effectivePunchDate") AS "firstPunchDate",
        MAX(p."effectivePunchDate") AS "lastPunchDate",
        COUNT(*)::INTEGER AS "punchCount"
    FROM hr."vwEffectivePunch" p
    WHERE NOT COALESCE(p."isSuppressed", FALSE)
    GROUP BY p."employeeCode", p."attendanceDate"
),
payroll_base AS (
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
        ) AS "needsAttention",
        COALESCE(
            bs."scheduleGroup",
            CASE WHEN hr."fnShiftKey"(pf."shiftCode"::text) ~ '_(XLDH|TN)_' THEN 'BAN_HANG' ELSE 'KHO_HANG' END
        )::VARCHAR(20) AS "scheduleGroup",
        COALESCE(bs."deptName"::text, e."deptName") AS "deptName",
        COALESCE(wb."branchCode", b."branchCode")::VARCHAR(20) AS "workBranchCode",
        CASE
            WHEN COALESCE(wb."branchCode", b."branchCode") <> b."branchCode" THEN 'Khác CN'
            ELSE NULL
        END::VARCHAR(30) AS "branchWarning",
        bs."positionCode"::VARCHAR(40) AS "positionCode",
        CASE
            WHEN t."templateId" IS NOT NULL AND pa."firstPunchDate" IS NOT NULL THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        pa."firstPunchDate" - ((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh')
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "lateInMin",
        CASE
            WHEN t."templateId" IS NOT NULL AND pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        (((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh') + make_interval(mins => t."durationMin"))
                        - pa."lastPunchDate"
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "earlyOutMin",
        CASE
            WHEN t."templateId" IS NOT NULL AND pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN
                GREATEST(
                    0,
                    FLOOR(EXTRACT(EPOCH FROM (
                        pa."lastPunchDate"
                        - (((pf."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh') + make_interval(mins => t."durationMin"))
                    )) / 60.0)
                )::INTEGER
            ELSE NULL
        END AS "lateOutMin",
        e."deviceEmployeeCode"::VARCHAR(50) AS "deviceEmployeeCode",
        bs."shiftLabel"::VARCHAR(60) AS "shiftLabel",
        CASE EXTRACT(ISODOW FROM pf."attendanceDate")::INTEGER
            WHEN 1 THEN 'T2'
            WHEN 2 THEN 'T3'
            WHEN 3 THEN 'T4'
            WHEN 4 THEN 'T5'
            WHEN 5 THEN 'T6'
            WHEN 6 THEN 'T7'
            ELSE 'CN'
        END::VARCHAR(10) AS "weekDayLabel",
        COUNT(*) OVER (PARTITION BY pf."employeeId", pf."attendanceDate")::INTEGER AS "shiftCountDay",
        CASE
            WHEN COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED'
                 AND (
                     COALESCE(pf."punchStatusFlag", 'OK') NOT IN ('OK', 'Valid', 'Normal', 'Paired Punches', '4 Punches', '')
                     OR COALESCE(pf."extraShiftFlag", FALSE)
                     OR COALESCE(d."status", 'UNREVIEWED') = 'PENDING'
                 )
            THEN 1
            ELSE 0
        END::INTEGER AS "exceptionReview",
        CASE
            WHEN COALESCE(d."status", 'UNREVIEWED') = 'APPROVED' THEN 'Approved'
            WHEN wb."schedStatus" = 'PUBLISHED' THEN 'Approved'
            ELSE 'Scheduled'
        END::VARCHAR(30) AS "scheduleStatus"
    FROM hr."corePayrollFinal" pf
    JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = pf."employeeId"
    JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    LEFT JOIN LATERAL (
        SELECT bs0."scheduleGroup", bs0."deptName", bs0."positionCode", bs0."shiftLabel"
        FROM hr."coreBranchShift" bs0
        WHERE bs0."branchId" = e."branchId"
          AND bs0."shiftKey" = hr."fnShiftKey"(pf."shiftCode"::text)
          AND upper_inf(bs0."validPeriod")
        ORDER BY bs0."branchShiftId" DESC
        LIMIT 1
    ) bs ON TRUE
    LEFT JOIN LATERAL (
        SELECT b2."branchCode", sv."status" AS "schedStatus"
        FROM hr."coreShiftAssignment" sa
        JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
        JOIN hr."coreShiftTemplate" st2 ON st2."templateId" = sa."templateId"
        JOIN hr."coreBranch" b2 ON b2."branchId" = COALESCE(sa."workBranchId", sv."branchId")
        WHERE sa."employeeId" = pf."employeeId"
          AND sa."attendanceDate" = pf."attendanceDate"
          AND sv."status" IN ('DRAFT', 'PUBLISHED')
        ORDER BY
            CASE WHEN hr."fnShiftKey"(st2."shiftCode"::text) = hr."fnShiftKey"(pf."shiftCode"::text) THEN 0 ELSE 1 END,
            CASE WHEN sv."status" = 'PUBLISHED' THEN 0 ELSE 1 END,
            sa."assignmentId" DESC
        LIMIT 1
    ) wb ON TRUE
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
        (COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED') AS "needsAttention",
        COALESCE(
            emp_grp."scheduleGroup",
            'KHO_HANG'
        )::VARCHAR(20) AS "scheduleGroup",
        e."deptName" AS "deptName",
        b."branchCode"::VARCHAR(20) AS "workBranchCode",
        NULL::VARCHAR(30) AS "branchWarning",
        NULL::VARCHAR(40) AS "positionCode",
        NULL::INTEGER AS "lateInMin",
        NULL::INTEGER AS "earlyOutMin",
        NULL::INTEGER AS "lateOutMin",
        e."deviceEmployeeCode"::VARCHAR(50) AS "deviceEmployeeCode",
        'Không có lịch'::VARCHAR(60) AS "shiftLabel",
        CASE EXTRACT(ISODOW FROM pa."attendanceDate")::INTEGER
            WHEN 1 THEN 'T2'
            WHEN 2 THEN 'T3'
            WHEN 3 THEN 'T4'
            WHEN 4 THEN 'T5'
            WHEN 5 THEN 'T6'
            WHEN 6 THEN 'T7'
            ELSE 'CN'
        END::VARCHAR(10) AS "weekDayLabel",
        0::INTEGER AS "shiftCountDay",
        CASE WHEN COALESCE(d."status", 'UNREVIEWED') <> 'APPROVED' THEN 1 ELSE 0 END::INTEGER AS "exceptionReview",
        'Unscheduled'::VARCHAR(30) AS "scheduleStatus"
    FROM punch_agg pa
    JOIN hr."vwEmployeeCurrent" e ON e."employeeCode" = pa."employeeCode"
    JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
    LEFT JOIN LATERAL (
        SELECT
            CASE WHEN hr."fnShiftKey"(pf_last."shiftCode"::text) ~ '_(XLDH|TN)_' THEN 'BAN_HANG' ELSE 'KHO_HANG' END AS "scheduleGroup"
        FROM hr."corePayrollFinal" pf_last
        WHERE pf_last."employeeId" = e."employeeId"
          AND pf_last."isCurrent" = TRUE
        ORDER BY pf_last."attendanceDate" DESC
        LIMIT 1
    ) emp_grp ON TRUE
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
SELECT * FROM payroll_base
UNION ALL
SELECT * FROM unscheduled_punches
ORDER BY "branchCode" ASC, "attendanceDate" DESC, "employeeNickName" ASC, "shiftCode" ASC;

ALTER VIEW hr."vwPrelimReview" OWNER TO hr_owner;
GRANT SELECT ON hr."vwPrelimReview" TO hr_app;
