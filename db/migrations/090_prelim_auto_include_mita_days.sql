-- 090_prelim_auto_include_mita_days.sql
-- Auto-include past APPROVED-group schedule days that already have MITA / approved
-- punches (pa."employeeCode" IS NOT NULL) in hr."vwPrelimReview", even while the
-- day is unlocked on /lich, so schedule edits for BAN_HANG, KHO_HANG, and ALL
-- immediately reflect in Prelim without manual re-run or re-locking.
-- Payroll month LOCKED guards remain completely unchanged.
-- Idempotent: safe to run twice. No DROP TABLE/VIEW.

-- Canonical view definition: hr."vwPrelimReview" (Single Source of Truth)
-- Legacy retired corePayrollFinal branch removed in Migration 072.
-- Uses CREATE OR REPLACE VIEW only (preserves all 7 dependent views and GRANTs).

CREATE OR REPLACE VIEW hr."vwPrelimReview" AS
 WITH punch_dedup AS (
         SELECT p."employeeCode",
            p."attendanceDate",
            p."effectivePunchDate",
            lag(p."effectivePunchDate") OVER (PARTITION BY p."employeeCode", p."attendanceDate" ORDER BY p."effectivePunchDate") AS "prevPunchDate"
           FROM hr."vwEffectivePunch" p
          WHERE NOT COALESCE(p."isSuppressed", false)
            AND (p."punchId" IS NOT NULL OR p."adjustmentStatus"::text = 'APPROVED'::text)
        ), punch_grouped AS (
         SELECT p."employeeCode",
            p."attendanceDate",
            array_agg(p."effectivePunchDate" ORDER BY p."effectivePunchDate") AS "punchTsArr",
            array_agg(to_char(timezone('Asia/Ho_Chi_Minh'::text, p."effectivePunchDate"), 'HH24:MI'::text) ORDER BY p."effectivePunchDate") AS "punchTxtArr",
            count(*)::integer AS "punchCount"
           FROM punch_dedup p
          WHERE p."prevPunchDate" IS NULL OR EXTRACT(epoch FROM p."effectivePunchDate" - p."prevPunchDate") > 900::numeric
          GROUP BY p."employeeCode", p."attendanceDate"
        ), punch_agg AS (
         SELECT p."employeeCode",
            p."attendanceDate",
            p."punchTxtArr"[1] AS punch1,
            p."punchTxtArr"[2] AS punch2,
            p."punchTxtArr"[3] AS punch3,
            p."punchTxtArr"[4] AS punch4,
            p."punchTsArr"[1] AS "firstPunchDate",
            p."punchTsArr"[p."punchCount"] AS "lastPunchDate",
            p."punchCount",
                CASE
                    WHEN p."punchCount" = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM (p."punchTsArr"[2] - p."punchTsArr"[1]) + (p."punchTsArr"[4] - p."punchTsArr"[3])) / 60.0))::integer
                    WHEN p."punchCount" >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM p."punchTsArr"[p."punchCount"] - p."punchTsArr"[1]) / 60.0))::integer
                    ELSE 0
                END AS "computedWorkMin",
                CASE
                    WHEN p."punchCount" = 4 THEN hr."fnNightOverlapMin"(p."punchTsArr"[1], p."punchTsArr"[2]) + hr."fnNightOverlapMin"(p."punchTsArr"[3], p."punchTsArr"[4])
                    WHEN p."punchCount" >= 2 THEN hr."fnNightOverlapMin"(p."punchTsArr"[1], p."punchTsArr"[p."punchCount"])
                    ELSE 0
                END AS "computedNightMin",
            p."punchTsArr"
           FROM punch_grouped p
        ), pref_alias AS (
         SELECT al."employeeId",
            al."effectivePeriod",
            al."aliasRaw"
           FROM hr."coreEmployeeAlias" al
          WHERE al."branchId" IS NULL AND al."isPreferredDisplay" = true
        ), approved_schedule_base AS (
         SELECT NULL::bigint AS "payrollFinalId",
            sa."employeeId",
            e."employeeCode",
            e."displayName",
            hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
            COALESCE(b."branchCode", '—'::character varying)::character varying(20) AS "branchCode",
            sa."attendanceDate",
            t."shiftCode",
            t."startLocal",
            t."startLocal" + make_interval(mins => t."durationMin") AS "endLocal",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa.punch1
                        ELSE pa.punch3
                    END
                    ELSE pa.punch1
                END AS punch1,
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa.punch2
                        ELSE pa.punch4
                    END
                    ELSE pa.punch2
                END AS punch2,
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN NULL::text
                    ELSE pa.punch3
                END AS punch3,
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN NULL::text
                    ELSE pa.punch4
                END AS punch4,
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN 2
                    ELSE COALESCE(pa."punchCount", 0)
                END AS "punchCount",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN ov."overrideMinutes"
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND NOT bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60)
                    WHEN ov."overrideMinutes" IS NULL AND count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 1 AND t."shiftCode"::text ILIKE '%TX%' AND COALESCE(pa."punchCount", 0) >= 4 THEN GREATEST(600, COALESCE(pa."computedWorkMin", 0))
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN COALESCE(pa."computedWorkMin", 0)
                    ELSE 0
                END AS "totalWorkingMin",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(ov."overrideMinutes", 480)
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0, GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer -
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN hr."fnNightOverlapMin"(pa."punchTsArr"[1], pa."punchTsArr"[2])
                        ELSE hr."fnNightOverlapMin"(pa."punchTsArr"[3], pa."punchTsArr"[4])
                    END - GREATEST(0, GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer - GREATEST(480, COALESCE(t."durationMin", 480))))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND NOT bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer)))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer)))
                    WHEN ov."overrideMinutes" IS NULL AND count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 1 AND t."shiftCode"::text ILIKE '%TX%' AND COALESCE(pa."punchCount", 0) >= 4 THEN GREATEST(0, GREATEST(600, COALESCE(pa."computedWorkMin", 0)) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, GREATEST(600, COALESCE(pa."computedWorkMin", 0)) - 480))
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, COALESCE(t."durationMin", 480))))
                    ELSE 0
                END AS "dayMin",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN hr."fnNightOverlapMin"(pa."punchTsArr"[1], pa."punchTsArr"[2])
                        ELSE hr."fnNightOverlapMin"(pa."punchTsArr"[3], pa."punchTsArr"[4])
                    END
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN COALESCE(pa."computedNightMin", 0)
                    ELSE 0
                END AS "nightMin",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, ov."overrideMinutes" - 480)
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0, GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0))::integer - GREATEST(480, COALESCE(t."durationMin", 480)))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND NOT bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer))
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, sum(COALESCE(t."durationMin", 0)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer))
                    WHEN ov."overrideMinutes" IS NULL AND count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 1 AND t."shiftCode"::text ILIKE '%TX%' AND COALESCE(pa."punchCount", 0) >= 4 THEN GREATEST(0, GREATEST(600, COALESCE(pa."computedWorkMin", 0)) - 480)
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN GREATEST(0, COALESCE(pa."computedWorkMin", 0) - GREATEST(480, COALESCE(t."durationMin", 480)))
                    ELSE 0
                END AS "otMin",
                CASE
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(1.00, round(ov."overrideMinutes"::numeric / 480.0, 2))::numeric(10,2)
                    WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0.00::numeric(10,2)
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN LEAST(1.00, round(GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2] - pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[4] - pa."punchTsArr"[3]
                    END) / 60.0)) / 480.0, 2))::numeric(10,2)
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 AND NOT bool_or(t."shiftCode"::text ILIKE '%TX%') OVER (PARTITION BY sa."employeeId", sa."attendanceDate") AND row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(1.00, round(GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 60)::numeric / 480.0, 2))::numeric(10,2)
                    WHEN ov."overrideMinutes" IS NULL AND count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 1 AND t."shiftCode"::text ILIKE '%TX%' AND COALESCE(pa."punchCount", 0) >= 4 THEN LEAST(1.00, round(GREATEST(600, COALESCE(pa."computedWorkMin", 0))::numeric / 480.0, 2))::numeric(10,2)
                    WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN LEAST(1.00, round(COALESCE(pa."computedWorkMin", 0)::numeric / 480.0, 2))::numeric(10,2)
                    ELSE 0.00::numeric(10,2)
                END AS "totalManDay",
                CASE
                    WHEN COALESCE(pa."punchCount", 0) = 0 THEN 'Missing All Punches'::text
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN 'Paired Punches'::text
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND ((t."startLocal" + make_interval(mins => t."durationMin")) = lead(t."startLocal") OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") OR t."startLocal" = lag(t."startLocal" + make_interval(mins => t."durationMin")) OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId")) AND COALESCE(pa."punchCount", 0) = 2 THEN 'Paired Punches'::text
                    WHEN COALESCE(pa."punchCount", 0) < GREATEST(2::bigint, sum(COALESCE(t."expectedPunches", 2)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate"))::integer THEN 'Missing Punch'::text
                    WHEN COALESCE(pa."punchCount", 0) = GREATEST(2::bigint, sum(COALESCE(t."expectedPunches", 2)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate"))::integer AND COALESCE(pa."punchCount", 0) = 4 THEN '4 Punches'::text
                    WHEN COALESCE(pa."punchCount", 0) = GREATEST(2::bigint, sum(COALESCE(t."expectedPunches", 2)) OVER (PARTITION BY sa."employeeId", sa."attendanceDate"))::integer THEN 'Paired Punches'::text
                    ELSE 'Excess Punches'::text
                END::character varying(50) AS "punchStatusFlag",
            COALESCE(sa."allowEarly", false) AS "srcAllowEarly",
            COALESCE(sa."allowLate", false) AS "srcAllowLate",
            COALESCE(sa."extraShiftFlag", false) AS "srcExtraShiftFlag",
            d."decisionId",
            COALESCE(d.revision, 0) AS revision,
            COALESCE(d.status, 'UNREVIEWED'::character varying)::character varying(20) AS "decisionStatus",
            COALESCE(d."allowEarly", sa."allowEarly", false) AS "allowEarly",
            COALESCE(d."allowLate", sa."allowLate", false) AS "allowLate",
            COALESCE(d."extraShiftFlag", sa."extraShiftFlag", false) AS "extraShiftFlag",
            COALESCE(d.note, sa.note) AS note,
            d."reviewedBy",
            d."approvedBy",
            COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AND ((COALESCE(pa."punchCount", 0) <> ALL (ARRAY[2, 4])) OR COALESCE(d."extraShiftFlag", sa."extraShiftFlag", false) OR COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'PENDING'::text OR (ov."overrideMinutes" IS NULL AND COALESCE(pa."computedWorkMin", 0) > 960)) AS "needsAttention",
            COALESCE(bs."scheduleGroup", 'KHO_HANG'::character varying)::character varying(20) AS "scheduleGroup",
            COALESCE(bs."deptName"::text, e."deptName") AS "deptName",
            COALESCE(wb."branchCode", b."branchCode") AS "workBranchCode",
                CASE
                    WHEN COALESCE(wb."branchCode", b."branchCode")::text <> b."branchCode"::text THEN 'Khác CN'::text
                    ELSE NULL::text
                END::character varying(30) AS "branchWarning",
            bs."positionCode",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[1]
                        ELSE pa."punchTsArr"[3]
                    END - ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text)) / 60.0))::integer
                    WHEN pa."firstPunchDate" IS NOT NULL THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM pa."firstPunchDate" - ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text)) / 60.0))::integer
                    ELSE NULL::integer
                END AS "lateInMin",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin") -
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2]
                        ELSE pa."punchTsArr"[4]
                    END) / 60.0))::integer
                    WHEN pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM ((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin") - pa."lastPunchDate") / 60.0))::integer
                    ELSE NULL::integer
                END AS "earlyOutMin",
                CASE
                    WHEN count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate") = 2 AND COALESCE(pa."punchCount", 0) = 4 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM
                    CASE
                        WHEN row_number() OVER (PARTITION BY sa."employeeId", sa."attendanceDate" ORDER BY t."startLocal", sa."assignmentId") = 1 THEN pa."punchTsArr"[2]
                        ELSE pa."punchTsArr"[4]
                    END - (((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin"))) / 60.0))::integer
                    WHEN pa."lastPunchDate" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 2 THEN GREATEST(0::numeric, floor(EXTRACT(epoch FROM pa."lastPunchDate" - (((sa."attendanceDate" + t."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh'::text) + make_interval(mins => t."durationMin"))) / 60.0))::integer
                    ELSE NULL::integer
                END AS "lateOutMin",
            e."deviceEmployeeCode",
            bs."shiftLabel"::character varying(60) AS "shiftLabel",
                CASE EXTRACT(isodow FROM sa."attendanceDate")::integer
                    WHEN 1 THEN 'T2'::text
                    WHEN 2 THEN 'T3'::text
                    WHEN 3 THEN 'T4'::text
                    WHEN 4 THEN 'T5'::text
                    WHEN 5 THEN 'T6'::text
                    WHEN 6 THEN 'T7'::text
                    ELSE 'CN'::text
                END::character varying(10) AS "weekDayLabel",
            count(*) OVER (PARTITION BY sa."employeeId", sa."attendanceDate")::integer AS "shiftCountDay",
                CASE
                    WHEN COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AND ((COALESCE(pa."punchCount", 0) <> ALL (ARRAY[2, 4])) OR COALESCE(d."extraShiftFlag", sa."extraShiftFlag", false) OR COALESCE(d.status, 'UNREVIEWED'::character varying)::text = 'PENDING'::text OR (ov."overrideMinutes" IS NULL AND COALESCE(pa."computedWorkMin", 0) > 960)) THEN 1
                    ELSE 0
                END AS "exceptionReview",
            'Approved'::character varying(30) AS "scheduleStatus"
           FROM hr."coreShiftAssignment" sa
             JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
             JOIN hr."coreShiftTemplate" t ON t."templateId" = sa."templateId"
             JOIN hr."coreBranchShift" bs ON bs."branchId" = sv."branchId" AND bs."shiftKey" = hr."fnShiftKey"(t."shiftCode"::text) AND upper_inf(bs."validPeriod")
             JOIN hr."coreSchedGroupApproval" ga ON ga."versionId" = sv."versionId" AND ga."scheduleGroup"::text = bs."scheduleGroup"::text AND ga."approvalStatus"::text = 'APPROVED'::text
             JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = sa."employeeId"
             JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
             LEFT JOIN hr."coreBranch" wb ON wb."branchId" = COALESCE(sa."workBranchId", sv."branchId")
             LEFT JOIN pref_alias pn ON pn."employeeId" = sa."employeeId" AND pn."effectivePeriod" @> sa."attendanceDate"
             LEFT JOIN punch_agg pa ON pa."employeeCode"::text = e."employeeCode"::text AND pa."attendanceDate" = sa."attendanceDate"
             LEFT JOIN LATERAL ( SELECT d_1.*
                   FROM hr."coreAttendanceReviewDecision" d_1
                  WHERE d_1."employeeId" = sa."employeeId" AND d_1."attendanceDate" = sa."attendanceDate" AND hr."fnShiftKey"(d_1."shiftCode"::text) = hr."fnShiftKey"(t."shiftCode"::text) AND d_1."validToDate" IS NULL
                  ORDER BY CASE WHEN d_1."status"::text = 'APPROVED'::text THEN 0 ELSE 1 END, d_1."decisionId" DESC
                 LIMIT 1) d ON true
             LEFT JOIN LATERAL ( SELECT o."overrideMinutes"
                   FROM hr."coreBrdEmployeeOverride" o
                  WHERE o."employeeCode"::text = e."employeeCode"::text AND o."ruleCode"::text = 'AUTO_10H'::text AND o."effectiveFrom" <= sa."attendanceDate" AND (o."effectiveTo" IS NULL OR o."effectiveTo" >= sa."attendanceDate")
                  ORDER BY o."effectiveFrom" DESC, o."overrideId" DESC
                 LIMIT 1) ov ON true
          WHERE sa."attendanceDate" < timezone('Asia/Ho_Chi_Minh'::text, now())::date AND (EXISTS ( SELECT 1
                   FROM hr."coreScheduleDayLock" dl
                  WHERE dl."branchId" = sv."branchId" AND dl."attendanceDate" = sa."attendanceDate" AND dl."isLocked" = true) OR pa."employeeCode" IS NOT NULL)
        ), unscheduled_punches AS (
         SELECT NULL::bigint AS "payrollFinalId",
            e."employeeId",
            e."employeeCode",
            e."displayName",
            hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"::character varying)::text, e."displayName", e."employeeCode"::text) AS "employeeNickName",
            COALESCE(b."branchCode", '—'::character varying)::character varying(20) AS "branchCode",
            pa."attendanceDate",
            'UNSCHEDULED'::character varying(50) AS "shiftCode",
            NULL::time without time zone AS "startLocal",
            NULL::time without time zone AS "endLocal",
            pa.punch1,
            pa.punch2,
            pa.punch3,
            pa.punch4,
            pa."punchCount",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN ov."overrideMinutes"
                ELSE COALESCE(pa."computedWorkMin", 0)
            END AS "totalWorkingMin",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN LEAST(ov."overrideMinutes", 480)
                ELSE GREATEST(0, COALESCE(pa."computedWorkMin", 0) - COALESCE(pa."computedNightMin", 0) - GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 480))
            END AS "dayMin",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN 0
                ELSE COALESCE(pa."computedNightMin", 0)
            END AS "nightMin",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN GREATEST(0, ov."overrideMinutes" - 480)
                ELSE GREATEST(0, COALESCE(pa."computedWorkMin", 0) - 480)
            END AS "otMin",
            CASE
                WHEN ov."overrideMinutes" IS NOT NULL AND COALESCE(pa."punchCount", 0) >= 1 THEN LEAST(1.00, round(ov."overrideMinutes"::numeric / 480.0, 2))::numeric(10,2)
                ELSE LEAST(1.00, round(COALESCE(pa."computedWorkMin", 0)::numeric / 480.0, 2))::numeric(10,2)
            END AS "totalManDay",
            'No Name on Calendar'::character varying(50) AS "punchStatusFlag",
            false AS "srcAllowEarly",
            false AS "srcAllowLate",
            true AS "srcExtraShiftFlag",
            d."decisionId",
            COALESCE(d.revision, 0) AS revision,
            COALESCE(d.status, 'UNREVIEWED'::character varying)::character varying(20) AS "decisionStatus",
            COALESCE(d."allowEarly", false) AS "allowEarly",
            COALESCE(d."allowLate", false) AS "allowLate",
            COALESCE(d."extraShiftFlag", true) AS "extraShiftFlag",
            d.note,
            d."reviewedBy",
            d."approvedBy",
            COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text AS "needsAttention",
            COALESCE(emp_grp."scheduleGroup", 'UNSCHEDULED'::text)::character varying(20) AS "scheduleGroup",
            e."deptName",
            b."branchCode" AS "workBranchCode",
            NULL::character varying(30) AS "branchWarning",
            NULL::character varying(40) AS "positionCode",
            NULL::integer AS "lateInMin",
            NULL::integer AS "earlyOutMin",
            NULL::integer AS "lateOutMin",
            e."deviceEmployeeCode",
            'Không có lịch'::character varying(60) AS "shiftLabel",
                CASE EXTRACT(isodow FROM pa."attendanceDate")::integer
                    WHEN 1 THEN 'T2'::text
                    WHEN 2 THEN 'T3'::text
                    WHEN 3 THEN 'T4'::text
                    WHEN 4 THEN 'T5'::text
                    WHEN 5 THEN 'T6'::text
                    WHEN 6 THEN 'T7'::text
                    ELSE 'CN'::text
                END::character varying(10) AS "weekDayLabel",
            0 AS "shiftCountDay",
                CASE
                    WHEN COALESCE(d.status, 'UNREVIEWED'::character varying)::text <> 'APPROVED'::text THEN 1
                    ELSE 0
                END AS "exceptionReview",
            'Unscheduled'::character varying(30) AS "scheduleStatus"
           FROM punch_agg pa
             JOIN hr."vwEmployeeCurrent" e ON e."employeeCode"::text = pa."employeeCode"::text
             JOIN hr."coreBranch" b ON b."branchId" = e."branchId"
             LEFT JOIN LATERAL ( SELECT NULL::text AS "scheduleGroup" ) emp_grp ON true
             LEFT JOIN pref_alias pn ON pn."employeeId" = e."employeeId" AND pn."effectivePeriod" @> pa."attendanceDate"
             LEFT JOIN hr."coreAttendanceReviewDecision" d ON d."employeeId" = e."employeeId" AND d."attendanceDate" = pa."attendanceDate" AND d."shiftCode"::text = 'UNSCHEDULED'::text AND d."validToDate" IS NULL
             LEFT JOIN LATERAL ( SELECT o."overrideMinutes"
                   FROM hr."coreBrdEmployeeOverride" o
                  WHERE o."employeeCode"::text = e."employeeCode"::text AND o."ruleCode"::text = 'AUTO_10H'::text AND o."effectiveFrom" <= pa."attendanceDate" AND (o."effectiveTo" IS NULL OR o."effectiveTo" >= pa."attendanceDate")
                  ORDER BY o."effectiveFrom" DESC, o."overrideId" DESC
                 LIMIT 1) ov ON true
          WHERE NOT (EXISTS ( SELECT 1
                   FROM hr."coreShiftAssignment" sa
                     JOIN hr."coreSchedVersion" sv ON sv."versionId" = sa."versionId"
                  WHERE sa."employeeId" = e."employeeId" AND sa."attendanceDate" = pa."attendanceDate" AND (sv.status::text = ANY (ARRAY['DRAFT'::character varying::text, 'PUBLISHED'::character varying::text]))))
        )
 SELECT approved_schedule_base."payrollFinalId",
    approved_schedule_base."employeeId",
    approved_schedule_base."employeeCode",
    approved_schedule_base."displayName",
    approved_schedule_base."employeeNickName",
    approved_schedule_base."branchCode",
    approved_schedule_base."attendanceDate",
    approved_schedule_base."shiftCode",
    approved_schedule_base."startLocal",
    approved_schedule_base."endLocal",
    approved_schedule_base.punch1,
    approved_schedule_base.punch2,
    approved_schedule_base.punch3,
    approved_schedule_base.punch4,
    approved_schedule_base."punchCount",
    approved_schedule_base."totalWorkingMin",
    approved_schedule_base."dayMin",
    approved_schedule_base."nightMin",
    approved_schedule_base."otMin",
    approved_schedule_base."totalManDay",
    approved_schedule_base."punchStatusFlag",
    approved_schedule_base."srcAllowEarly",
    approved_schedule_base."srcAllowLate",
    approved_schedule_base."srcExtraShiftFlag",
    approved_schedule_base."decisionId",
    approved_schedule_base.revision,
    approved_schedule_base."decisionStatus",
    approved_schedule_base."allowEarly",
    approved_schedule_base."allowLate",
    approved_schedule_base."extraShiftFlag",
    approved_schedule_base.note,
    approved_schedule_base."reviewedBy",
    approved_schedule_base."approvedBy",
    approved_schedule_base."needsAttention",
    approved_schedule_base."scheduleGroup",
    approved_schedule_base."deptName",
    approved_schedule_base."workBranchCode",
    approved_schedule_base."branchWarning",
    approved_schedule_base."positionCode",
    approved_schedule_base."lateInMin",
    approved_schedule_base."earlyOutMin",
    approved_schedule_base."lateOutMin",
    approved_schedule_base."deviceEmployeeCode",
    approved_schedule_base."shiftLabel",
    approved_schedule_base."weekDayLabel",
    approved_schedule_base."shiftCountDay",
    approved_schedule_base."exceptionReview",
    approved_schedule_base."scheduleStatus"
   FROM approved_schedule_base
UNION ALL
 SELECT unscheduled_punches."payrollFinalId",
    unscheduled_punches."employeeId",
    unscheduled_punches."employeeCode",
    unscheduled_punches."displayName",
    unscheduled_punches."employeeNickName",
    unscheduled_punches."branchCode",
    unscheduled_punches."attendanceDate",
    unscheduled_punches."shiftCode",
    unscheduled_punches."startLocal",
    unscheduled_punches."endLocal",
    unscheduled_punches.punch1,
    unscheduled_punches.punch2,
    unscheduled_punches.punch3,
    unscheduled_punches.punch4,
    unscheduled_punches."punchCount",
    unscheduled_punches."totalWorkingMin",
    unscheduled_punches."dayMin",
    unscheduled_punches."nightMin",
    unscheduled_punches."otMin",
    unscheduled_punches."totalManDay",
    unscheduled_punches."punchStatusFlag",
    unscheduled_punches."srcAllowEarly",
    unscheduled_punches."srcAllowLate",
    unscheduled_punches."srcExtraShiftFlag",
    unscheduled_punches."decisionId",
    unscheduled_punches.revision,
    unscheduled_punches."decisionStatus",
    unscheduled_punches."allowEarly",
    unscheduled_punches."allowLate",
    unscheduled_punches."extraShiftFlag",
    unscheduled_punches.note,
    unscheduled_punches."reviewedBy",
    unscheduled_punches."approvedBy",
    unscheduled_punches."needsAttention",
    unscheduled_punches."scheduleGroup",
    unscheduled_punches."deptName",
    unscheduled_punches."workBranchCode",
    unscheduled_punches."branchWarning",
    unscheduled_punches."positionCode",
    unscheduled_punches."lateInMin",
    unscheduled_punches."earlyOutMin",
    unscheduled_punches."lateOutMin",
    unscheduled_punches."deviceEmployeeCode",
    unscheduled_punches."shiftLabel",
    unscheduled_punches."weekDayLabel",
    unscheduled_punches."shiftCountDay",
    unscheduled_punches."exceptionReview",
    unscheduled_punches."scheduleStatus"
   FROM unscheduled_punches
;

GRANT SELECT ON hr."vwPrelimReview" TO hr_app, hr_portal_ro, hr_portal_rw;
ALTER VIEW hr."vwPrelimReview" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleDayLocks" TO hr_portal_rw;
GRANT SELECT ON hr."vwPayrollPeriodStatus" TO hr_portal_rw;
