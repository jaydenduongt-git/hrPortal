-- 056_allow_generate_104_weeks.sql
-- Allows generating up to 104 weeks (2 full years) in advance via
-- hr."fnGenerateWeeksFromAnchor" instead of the previous 12-week cap.
-- Keeps all existing idempotency, lock, payroll, and overlap guards intact.

CREATE OR REPLACE FUNCTION hr."fnGenerateWeeksFromAnchor"(
    p_anchor_monday DATE,
    p_target_start  DATE,
    p_weeks         INTEGER,
    p_branch_codes  CHARACTER VARYING[],
    p_commit        BOOLEAN,
    p_actor_email   CHARACTER VARYING,
    p_actor_role    CHARACTER VARYING
)
RETURNS TABLE(
    "branchCode"    CHARACTER VARYING,
    "targetWeek"    DATE,
    "isoWeek"       INTEGER,
    "actionStatus"  CHARACTER VARYING,
    "plannedRows"   INTEGER,
    "insertedRows"  INTEGER,
    "skippedReason" CHARACTER VARYING,
    "isTetWindow"   BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $function$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_bc        VARCHAR(20);
    v_bid       INTEGER;
    v_anchor_v  RECORD;
    v_w_idx     INTEGER;
    v_tgt_mon   DATE;
    v_tgt_v     RECORD;
    v_new_vid   BIGINT;
    v_period_st VARCHAR(20);
    v_audit_cnt INTEGER;
    v_exist_cnt INTEGER;
    v_lock_cnt  INTEGER;
    v_plan_cnt  INTEGER;
    v_ins_cnt   INTEGER;
    v_is_tet    BOOLEAN;
    v_day_off   INTEGER;
    v_skip_rsn  VARCHAR(120);
BEGIN
    IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
        RAISE EXCEPTION 'Không có quyền tạo bản nháp lịch.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF p_weeks IS NULL OR p_weeks < 1 OR p_weeks > 104 THEN
        RAISE EXCEPTION 'Số tuần phải từ 1 đến 104 (tối đa 2 năm).' USING ERRCODE = '22023';
    END IF;
    IF EXTRACT(ISODOW FROM p_anchor_monday) <> 1 OR EXTRACT(ISODOW FROM p_target_start) <> 1 THEN
        RAISE EXCEPTION 'Ngày gốc và ngày bắt đầu phải là Thứ Hai.' USING ERRCODE = '22023';
    END IF;

    FOREACH v_bc IN ARRAY COALESCE(p_branch_codes, ARRAY['CN1','CN2','CN3','CN4']::VARCHAR[]) LOOP
        v_bc := UPPER(BTRIM(v_bc));
        SELECT b."branchId" INTO v_bid FROM hr."coreBranch" b WHERE UPPER(b."branchCode") = v_bc;
        IF NOT FOUND THEN
            CONTINUE;
        END IF;

        SELECT v."versionId", v.status INTO v_anchor_v
        FROM hr."coreSchedVersion" v
        WHERE v."branchId" = v_bid AND v."periodStart" = p_anchor_monday
        ORDER BY CASE WHEN v.status = 'PUBLISHED' THEN 0 ELSE 1 END, v."versionId" DESC
        LIMIT 1;

        SELECT COUNT(*)::INTEGER INTO v_plan_cnt
        FROM hr."coreShiftAssignment" a
        WHERE v_anchor_v."versionId" IS NOT NULL
          AND a."versionId" = v_anchor_v."versionId";

        FOR v_w_idx IN 0..(p_weeks - 1) LOOP
            v_tgt_mon := p_target_start + (v_w_idx * 7);
            v_day_off := v_tgt_mon - p_anchor_monday;
            v_is_tet := (v_tgt_mon <= DATE '2027-02-14' AND (v_tgt_mon + 6) >= DATE '2027-02-01');
            v_skip_rsn := NULL;
            v_ins_cnt := 0;

            IF v_anchor_v."versionId" IS NULL OR v_plan_cnt = 0 THEN
                RETURN QUERY SELECT
                    v_bc, v_tgt_mon, EXTRACT(WEEK FROM v_tgt_mon)::INTEGER,
                    'SKIP'::VARCHAR, 0, 0, 'Tuần gốc chưa có dữ liệu'::VARCHAR, v_is_tet;
                CONTINUE;
            END IF;

            SELECT p."periodStatus" INTO v_period_st
            FROM hr."corePayrollPeriod" p
            WHERE p."periodMonth" = DATE_TRUNC('month', v_tgt_mon)::DATE;
            IF v_period_st = 'LOCKED' THEN
                v_skip_rsn := 'Kỳ lương đã khóa (LOCKED)';
            END IF;

            IF v_skip_rsn IS NULL THEN
                SELECT COUNT(*)::INTEGER INTO v_lock_cnt
                FROM hr."coreScheduleDayLock" dl
                WHERE dl."branchId" = v_bid
                  AND dl."isLocked" = TRUE
                  AND dl."attendanceDate" BETWEEN v_tgt_mon AND (v_tgt_mon + 6);
                IF v_lock_cnt > 0 THEN
                    v_skip_rsn := 'Có ngày đã khóa bởi HR';
                END IF;
            END IF;

            SELECT v."versionId", v.status, v."approvalStatus" INTO v_tgt_v
            FROM hr."coreSchedVersion" v
            WHERE v."branchId" = v_bid AND v."periodStart" = v_tgt_mon
            ORDER BY CASE WHEN v.status = 'PUBLISHED' THEN 0 ELSE 1 END, v."versionId" DESC
            LIMIT 1;

            IF v_skip_rsn IS NULL AND v_tgt_v."versionId" IS NOT NULL THEN
                IF v_tgt_v.status IN ('PUBLISHED', 'LOCKED') THEN
                    v_skip_rsn := 'Đã ' || v_tgt_v.status;
                ELSIF v_tgt_v."approvalStatus" IN ('PENDING_APPROVAL', 'APPROVED') THEN
                    v_skip_rsn := 'Đang ' || v_tgt_v."approvalStatus";
                ELSE
                    SELECT COUNT(*)::INTEGER INTO v_audit_cnt
                    FROM hr."coreShiftAssignmentAudit" au
                    WHERE au."versionId" = v_tgt_v."versionId";
                    SELECT COUNT(*)::INTEGER INTO v_exist_cnt
                    FROM hr."coreShiftAssignment" a
                    WHERE a."versionId" = v_tgt_v."versionId";
                    IF v_audit_cnt > 0 THEN
                        v_skip_rsn := 'DRAFT đã chỉnh tay';
                    ELSIF v_exist_cnt > 0 THEN
                        v_skip_rsn := 'Đã có lịch (' || v_exist_cnt || ' ca)';
                    END IF;
                END IF;
            END IF;

            IF v_skip_rsn IS NOT NULL THEN
                RETURN QUERY SELECT
                    v_bc, v_tgt_mon, EXTRACT(WEEK FROM v_tgt_mon)::INTEGER,
                    'SKIP'::VARCHAR, v_plan_cnt, 0, v_skip_rsn, v_is_tet;
                CONTINUE;
            END IF;

            IF NOT p_commit THEN
                RETURN QUERY SELECT
                    v_bc, v_tgt_mon, EXTRACT(WEEK FROM v_tgt_mon)::INTEGER,
                    'CREATE'::VARCHAR, v_plan_cnt, 0, NULL::VARCHAR, v_is_tet;
                CONTINUE;
            END IF;

            IF v_tgt_v."versionId" IS NOT NULL THEN
                v_new_vid := v_tgt_v."versionId";
            ELSE
                INSERT INTO hr."coreSchedVersion" (
                    "branchId", "periodStart", "horizonDays", status, "approvalStatus"
                ) VALUES (
                    v_bid, v_tgt_mon, 7, 'DRAFT', 'DRAFT'
                ) RETURNING "versionId" INTO v_new_vid;
            END IF;

            INSERT INTO hr."coreShiftAssignment" (
                "versionId", "employeeId", "templateId", "attendanceDate",
                "period", "origin", "workBranchId"
            )
            SELECT
                v_new_vid,
                a."employeeId",
                a."templateId",
                a."attendanceDate" + v_day_off,
                tstzrange(lower(a."period") + make_interval(days => v_day_off),
                          upper(a."period") + make_interval(days => v_day_off),
                          '[)'),
                a."origin",
                a."workBranchId"
            FROM hr."coreShiftAssignment" a
            WHERE a."versionId" = v_anchor_v."versionId"
              AND NOT EXISTS (
                  SELECT 1
                  FROM hr."coreShiftAssignment" ex
                  JOIN hr."coreSchedVersion" ev ON ev."versionId" = ex."versionId"
                  WHERE ex."employeeId" = a."employeeId"
                    AND ev.status IN ('DRAFT', 'PUBLISHED')
                    AND ex."period" && tstzrange(
                        lower(a."period") + make_interval(days => v_day_off),
                        upper(a."period") + make_interval(days => v_day_off),
                        '[)'
                    )
              );

            GET DIAGNOSTICS v_ins_cnt = ROW_COUNT;

            RETURN QUERY SELECT
                v_bc, v_tgt_mon, EXTRACT(WEEK FROM v_tgt_mon)::INTEGER,
                'CREATED'::VARCHAR, v_plan_cnt, v_ins_cnt, NULL::VARCHAR, v_is_tet;
        END LOOP;
    END LOOP;
END $function$;

GRANT EXECUTE ON FUNCTION hr."fnGenerateWeeksFromAnchor"(
    DATE, DATE, INTEGER, VARCHAR[], BOOLEAN, VARCHAR, VARCHAR
) TO hr_portal_rw;
