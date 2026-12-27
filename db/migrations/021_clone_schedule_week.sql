-- 021_clone_schedule_week.sql
-- Option A: Safe 1-week schedule cloning RPC hr."fnCloneScheduleWeek"
-- Copies an existing week's assignments (DRAFT or PUBLISHED) to a target Monday (+7 days)
-- as a brand new DRAFT version. Defaults to stripping display-only TC suffixes.
-- Blocks LOCKED payroll periods, PUBLISHED/LOCKED target versions, and overwriting non-empty DRAFTs.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

CREATE OR REPLACE FUNCTION hr."fnCloneScheduleWeek"(
    p_source_version_id   BIGINT,
    p_target_period_start DATE,
    p_copy_suffixes       BOOLEAN DEFAULT FALSE,
    p_actor_email         VARCHAR DEFAULT '',
    p_actor_role          VARCHAR DEFAULT ''
)
RETURNS TABLE (
    "newVersionId" BIGINT,
    "clonedCount"  INTEGER,
    "skippedCount" INTEGER,
    "restWarnings" INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role       VARCHAR(30);
    v_email      VARCHAR(120);
    v_src        RECORD;
    v_existing   RECORD;
    v_locked     BOOLEAN;
    v_new_vid    BIGINT;
    v_day_offset INTEGER;
    v_cloned     INTEGER := 0;
    v_skipped    INTEGER := 0;
    v_warnings   INTEGER := 0;
    v_rec        RECORD;
    v_new_date   DATE;
    v_start_ts   TIMESTAMPTZ;
    v_end_ts     TIMESTAMPTZ;
    v_period     TSTZRANGE;
    v_overlap    BOOLEAN;
    v_new_aid    BIGINT;
BEGIN
    v_role := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email := TRIM(COALESCE(p_actor_email, ''));
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Role % không có quyền sao chép lịch.', v_role
            USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.'
            USING ERRCODE = '22023';
    END IF;
    IF EXTRACT(ISODOW FROM p_target_period_start) <> 1 THEN
        RAISE EXCEPTION 'Ngày bắt đầu tuần đích % phải là Thứ Hai.', p_target_period_start
            USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_src
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_source_version_id
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy bản lịch nguồn #%.', p_source_version_id
            USING ERRCODE = 'P0002';
    END IF;

    -- Block overlapping any LOCKED payroll period
    SELECT EXISTS (
        SELECT 1 FROM hr."corePayrollPeriod" pp
        WHERE pp."periodStatus" = 'LOCKED'
          AND pp."periodMonth" >= DATE_TRUNC('month', p_target_period_start)::DATE
          AND pp."periodMonth" < DATE_TRUNC('month', p_target_period_start + 6)::DATE + INTERVAL '1 month'
    ) INTO v_locked;
    IF v_locked THEN
        RAISE EXCEPTION 'Không thể sao chép lịch vào kỳ lương đã khóa (LOCKED).'
            USING ERRCODE = '55000';
    END IF;

    -- Serialize cloning for same (branch, target week)
    PERFORM pg_advisory_xact_lock(
        hashtextextended('hr_sched_clone|' || v_src."branchId"::TEXT || '|' || p_target_period_start::TEXT, 0)
    );

    SELECT v."versionId", v."status"
      INTO v_existing
    FROM hr."coreSchedVersion" v
    WHERE v."branchId" = v_src."branchId"
      AND v."periodStart" = p_target_period_start
    ORDER BY v."versionId" DESC
    LIMIT 1;
    IF FOUND THEN
        IF v_existing."status" IN ('PUBLISHED', 'LOCKED') THEN
            RAISE EXCEPTION 'Tuần đích % đã có bản lịch % (#%).', p_target_period_start, v_existing."status", v_existing."versionId"
                USING ERRCODE = '55000';
        END IF;
        -- Never silently overwrite an existing non-empty DRAFT
        IF EXISTS (
            SELECT 1 FROM hr."coreShiftAssignment" a WHERE a."versionId" = v_existing."versionId"
        ) THEN
            RAISE EXCEPTION 'Tuần đích % đã có bản nháp DRAFT (#%) đang có dữ liệu. Vui lòng mở tuần đó để chỉnh sửa.',
                p_target_period_start, v_existing."versionId"
                USING ERRCODE = '55000';
        END IF;
        v_new_vid := v_existing."versionId";
    ELSE
        INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "horizonDays", "status")
        VALUES (v_src."branchId", p_target_period_start, 7, 'DRAFT')
        RETURNING hr."coreSchedVersion"."versionId" INTO v_new_vid;
    END IF;

    v_day_offset := (p_target_period_start - v_src."periodStart");

    FOR v_rec IN
        SELECT
            a."employeeId",
            a."templateId",
            a."attendanceDate",
            a."workBranchId",
            a."cellSuffix",
            t."startLocal",
            t."durationMin",
            t."shiftCode",
            e."isActive"
        FROM hr."coreShiftAssignment" a
        JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
        JOIN hr."coreEmployee" e ON e."employeeId" = a."employeeId" AND e."isCurrent" = TRUE
        WHERE a."versionId" = v_src."versionId"
          AND a."attendanceDate" BETWEEN v_src."periodStart" AND (v_src."periodStart" + 6)
        ORDER BY a."attendanceDate" ASC, t."startLocal" ASC, a."employeeId" ASC
    LOOP
        v_new_date := v_rec."attendanceDate" + v_day_offset;

        -- Skip inactive employees or employees on APPROVED leave
        IF COALESCE(v_rec."isActive", TRUE) = FALSE THEN
            v_skipped := v_skipped + 1;
            CONTINUE;
        END IF;
        IF EXISTS (
            SELECT 1 FROM hr."coreLeaveRequest" lr
            WHERE lr."employeeId" = v_rec."employeeId"
              AND lr."leaveDate" = v_new_date
              AND lr."statusCode" = 'APPROVED'
        ) THEN
            v_skipped := v_skipped + 1;
            CONTINUE;
        END IF;

        v_start_ts := ((v_new_date + v_rec."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh');
        v_end_ts   := v_start_ts + MAKE_INTERVAL(mins => v_rec."durationMin");
        v_period   := tstzrange(v_start_ts, v_end_ts, '[)');

        -- Skip cross-branch overlaps rather than failing whole week
        SELECT EXISTS (
            SELECT 1
            FROM hr."coreShiftAssignment" other
            JOIN hr."coreSchedVersion" ov ON ov."versionId" = other."versionId"
            WHERE other."employeeId" = v_rec."employeeId"
              AND ov."status" IN ('DRAFT', 'PUBLISHED')
              AND other."period" && v_period
        ) INTO v_overlap;
        IF v_overlap THEN
            v_skipped := v_skipped + 1;
            CONTINUE;
        END IF;

        INSERT INTO hr."coreShiftAssignment" (
            "versionId", "employeeId", "templateId", "attendanceDate",
            "period", "origin", "workBranchId", "cellSuffix",
            "approvedBy", "approvedDate"
        ) VALUES (
            v_new_vid,
            v_rec."employeeId",
            v_rec."templateId",
            v_new_date,
            v_period,
            'ROTATION',
            COALESCE(v_rec."workBranchId", v_src."branchId"),
            CASE WHEN p_copy_suffixes THEN v_rec."cellSuffix" ELSE NULL END,
            v_email,
            clock_timestamp()
        )
        RETURNING hr."coreShiftAssignment"."assignmentId" INTO v_new_aid;

        v_cloned := v_cloned + 1;
    END LOOP;

    SELECT COUNT(*)::INTEGER INTO v_warnings
    FROM hr."fnCheckScheduleRestGap"(v_new_vid);

    RETURN QUERY SELECT v_new_vid, v_cloned, v_skipped, v_warnings;
END $$;

GRANT SELECT ON hr."coreLeaveRequest" TO hr_adjust_owner;
ALTER FUNCTION hr."fnCloneScheduleWeek"(BIGINT, DATE, BOOLEAN, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnCloneScheduleWeek"(BIGINT, DATE, BOOLEAN, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnCloneScheduleWeek"(BIGINT, DATE, BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;
