-- 006_shift_template_times_view.sql
-- Week 4c: Expose scheduled shift start/end times on hr."vwDailyAttendance" (PG 18).
-- Uses case/Đ-normalized join against hr."coreShiftTemplate" (synced read-only from dbo.CaLamViecNew).
-- Strictly append-only columns at the end of hr."vwDailyAttendance" so all existing callers stay compatible.

GRANT SELECT ON hr."coreShiftTemplate" TO hr_owner;

CREATE OR REPLACE VIEW hr."vwDailyAttendance" AS
SELECT
    p."attendanceDate",
    e."employeeCode",
    e."displayName",
    b."branchCode",
    p."shiftCode",
    p."totalWorkingMin",
    p."dayMin",
    p."nightMin",
    p."otMin",
    p."totalManDay",
    p."punchStatusFlag",
    p."calculatedDate",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN t."startLocal"
        WHEN p."shiftCode" ~ '^PHAT_SINH_(AUTO_)?[0-9]{4}$'
            THEN TO_TIMESTAMP(RIGHT(p."shiftCode", 4), 'HH24MI')::TIME
        ELSE NULL::TIME
    END AS "shiftStartLocal",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN (t."startLocal" + MAKE_INTERVAL(mins => t."durationMin"))::TIME
        ELSE NULL::TIME
    END AS "shiftEndLocal",
    CASE
        WHEN t."shiftCode" IS NOT NULL
            THEN (EXTRACT(HOUR FROM t."startLocal")::INTEGER * 60 + EXTRACT(MINUTE FROM t."startLocal")::INTEGER + t."durationMin") >= 1440
        ELSE FALSE
    END AS "crossesMidnight",
    CASE
        WHEN t."shiftCode" IS NOT NULL THEN 'MASTER'::VARCHAR(20)
        WHEN p."shiftCode" ~ '^PHAT_SINH_(AUTO_)?[0-9]{4}$' THEN 'INFERRED'::VARCHAR(20)
        WHEN p."shiftCode" = 'AUTO_10H' THEN 'FIXED_10H'::VARCHAR(20)
        ELSE 'UNKNOWN'::VARCHAR(20)
    END AS "windowSource"
FROM hr."corePayrollFinal" p
JOIN hr."coreEmployee" e ON e."employeeId" = p."employeeId"
LEFT JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
LEFT JOIN hr."coreShiftTemplate" t
  ON REPLACE(UPPER(BTRIM(p."shiftCode")), 'Đ', 'D')
   = REPLACE(UPPER(BTRIM(t."shiftCode")), 'Đ', 'D')
 AND t."isCurrent" = TRUE;

ALTER VIEW hr."vwDailyAttendance" OWNER TO hr_owner;
GRANT SELECT ON hr."vwDailyAttendance" TO hr_app;
