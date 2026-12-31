-- 059_my_attendance_approved_only.sql
-- Point hr."vwMyAttendanceDaily" strictly to final APPROVED records from
-- hr."coreAttendanceReviewDecision" (validToDate IS NULL AND status = 'APPROVED'),
-- enriched real-time with hr."vwPrelimReview", shift/branch metadata, and approval audit fields.
-- Zero unreviewed noise; matches /duyet-cong/da-duyet and Migration 058 reports 100%.

BEGIN;

DROP VIEW IF EXISTS hr."vwMyAttendanceDaily";

CREATE VIEW hr."vwMyAttendanceDaily" AS
SELECT
    e."employeeCode",
    e."displayName",
    COALESCE(pr."employeeNickName", hr."fnEmployeeNickName"(e."nickName"::text, e."displayName", e."employeeCode"::text)) AS "employeeNickName",
    COALESCE(b."branchCode", '—'::character varying(20))::character varying(20) AS "branchCode",
    COALESCE(pr."workBranchCode", b."branchCode", '—'::character varying(20))::character varying(20) AS "workBranchCode",
    COALESCE(pr."deptName", e."deptName", '—'::text) AS "deptName",
    d."attendanceDate",
    date_trunc('month'::text, d."attendanceDate"::timestamp with time zone)::date AS "periodMonth",
    COALESCE(
        pr."weekDayLabel",
        CASE EXTRACT(isodow FROM d."attendanceDate")::integer
            WHEN 1 THEN 'T2'::text
            WHEN 2 THEN 'T3'::text
            WHEN 3 THEN 'T4'::text
            WHEN 4 THEN 'T5'::text
            WHEN 5 THEN 'T6'::text
            WHEN 6 THEN 'T7'::text
            ELSE 'CN'::text
        END::character varying(10)
    ) AS "dayOfWeek",
    d."shiftCode",
    pr."shiftLabel",
    pr."startLocal",
    pr."endLocal",
    pr.punch1,
    pr.punch2,
    pr.punch3,
    pr.punch4,
    COALESCE(pr."punchCount", 0)::integer AS "punchCount",
    COALESCE(pr."totalWorkingMin", 0)::integer AS "totalWorkingMin",
    COALESCE(pr."dayMin", 0)::integer AS "dayMin",
    COALESCE(pr."nightMin", 0)::integer AS "nightMin",
    COALESCE(pr."otMin", 0)::integer AS "otMin",
    COALESCE(pr."totalManDay", 0.00)::numeric(10, 2) AS "totalManDay",
    pr."lateInMin",
    pr."earlyOutMin",
    pr."lateOutMin",
    COALESCE(pr."punchStatusFlag", 'OK'::character varying(50))::character varying(50) AS "punchStatusFlag",
    d.status::character varying(20) AS "decisionStatus",
    COALESCE(pr."scheduleStatus", 'Approved'::character varying(30))::character varying(30) AS "scheduleStatus",
    d.note,
    FALSE AS "needsAttention",
    d."allowEarly",
    d."allowLate",
    d."extraShiftFlag",
    d."reviewedBy",
    d."reviewedDate",
    d."approvedBy",
    d."approvedDate",
    COALESCE(pr."scheduleGroup", '—'::character varying(20))::character varying(20) AS "scheduleGroup",
    COALESCE(pp."periodStatus", 'OPEN'::character varying(20))::character varying(20) AS "periodStatus"
FROM hr."coreAttendanceReviewDecision" d
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = d."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN hr."vwPrelimReview" pr
    ON pr."employeeId" = d."employeeId"
   AND pr."attendanceDate" = d."attendanceDate"
   AND pr."shiftCode"::text = d."shiftCode"::text
LEFT JOIN hr."corePayrollPeriod" pp
    ON pp."periodMonth" = date_trunc('month'::text, d."attendanceDate"::timestamp with time zone)::date
WHERE d."validToDate" IS NULL
  AND d.status::text = 'APPROVED'::text;

GRANT SELECT ON hr."vwMyAttendanceDaily" TO hr_app, hr_portal_ro, hr_portal_rw;

COMMIT;
