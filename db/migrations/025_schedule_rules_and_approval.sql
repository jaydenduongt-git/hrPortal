-- 025_schedule_rules_and_approval.sql
-- Adds:
--   1. Per-shift rotationMode ('ROTATE' | 'COPY_FORWARD') on hr."coreBranchShift"
--   2. Per-week approval workflow on hr."coreSchedVersion" + hr."coreSchedApprovalAudit"
--   3. Read-only views: hr."vwRotationRuleMatrix", hr."vwStaffingRules", updated hr."vwScheduleVersions"
--   4. SECURITY DEFINER RPC: hr."fnTransitionScheduleApproval"
--   5. SECURITY DEFINER RPC: hr."fnGenerateWeeksFromAnchor" (12 x 7-day DRAFTs from full 7-day anchor week)
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

-- 1. rotationMode on hr."coreBranchShift"
ALTER TABLE hr."coreBranchShift"
    ADD COLUMN IF NOT EXISTS "rotationMode" VARCHAR(20) NOT NULL DEFAULT 'COPY_FORWARD';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_class r ON r.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE n.nspname = 'hr'
          AND r.relname = 'coreBranchShift'
          AND c.conname = 'chkCoreBranchShiftRotationMode'
    ) THEN
        ALTER TABLE hr."coreBranchShift"
            ADD CONSTRAINT "chkCoreBranchShiftRotationMode"
            CHECK ("rotationMode" IN ('ROTATE', 'COPY_FORWARD'));
    END IF;
END $$;

-- Classify rotating shifts (KH Ca1..3, DP, SH Ca1..2/CB*, XLDH, TN) vs fixed/copy-forward (KH Ca0, TX, CH, TLVH)
UPDATE hr."coreBranchShift"
SET "rotationMode" = CASE
    WHEN hr."fnShiftKey"("shiftCode"::text) ~ '_(KH_CA[1-9]|DP_|SH_|XLDH_|TN_)' THEN 'ROTATE'
    ELSE 'COPY_FORWARD'
END
WHERE "rotationMode" IS DISTINCT FROM CASE
    WHEN hr."fnShiftKey"("shiftCode"::text) ~ '_(KH_CA[1-9]|DP_|SH_|XLDH_|TN_)' THEN 'ROTATE'
    ELSE 'COPY_FORWARD'
END;

-- 2. Approval workflow columns on hr."coreSchedVersion" (keeps status='DRAFT'|'PUBLISHED'|'LOCKED' intact)
ALTER TABLE hr."coreSchedVersion"
    ADD COLUMN IF NOT EXISTS "approvalStatus"  VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
    ADD COLUMN IF NOT EXISTS "submittedBy"     VARCHAR(120),
    ADD COLUMN IF NOT EXISTS "submittedDate"   TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS "approvedBy"      VARCHAR(120),
    ADD COLUMN IF NOT EXISTS "approvedDate"    TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS "rejectionReason" TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_class r ON r.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE n.nspname = 'hr'
          AND r.relname = 'coreSchedVersion'
          AND c.conname = 'chkCoreSchedVersionApprovalStatus'
    ) THEN
        ALTER TABLE hr."coreSchedVersion"
            ADD CONSTRAINT "chkCoreSchedVersionApprovalStatus"
            CHECK ("approvalStatus" IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED'));
    END IF;
END $$;

-- Immutable approval audit log
CREATE TABLE IF NOT EXISTS hr."coreSchedApprovalAudit" (
    "auditId"        BIGSERIAL PRIMARY KEY,
    "versionId"      BIGINT NOT NULL REFERENCES hr."coreSchedVersion"("versionId"),
    "actionCode"     VARCHAR(20) NOT NULL CHECK ("actionCode" IN ('SUBMIT', 'APPROVE', 'REJECT', 'REOPEN')),
    "fromStatus"     VARCHAR(20) NOT NULL,
    "toStatus"       VARCHAR(20) NOT NULL,
    "reason"         TEXT,
    "actorEmail"     VARCHAR(120) NOT NULL,
    "actorRole"      VARCHAR(30) NOT NULL,
    "createdDate"    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

-- 3. Views (read-only, zero PII)
CREATE OR REPLACE VIEW hr."vwScheduleVersions" AS
SELECT
    v."versionId",
    b."branchCode",
    v."periodStart",
    v."horizonDays",
    v.status AS "versionStatus",
    v."createdDate",
    v."approvalStatus",
    v."submittedBy",
    v."submittedDate",
    v."approvedBy",
    v."approvedDate",
    v."rejectionReason"
FROM hr."coreSchedVersion" v
JOIN hr."coreBranch" b ON b."branchId" = v."branchId"
ORDER BY v."periodStart" DESC, b."branchCode" ASC, v."versionId" DESC;

CREATE OR REPLACE VIEW hr."vwRotationRuleMatrix" AS
SELECT
    p."patternCode",
    b."branchCode",
    p."deptCode",
    p."groupSize",
    p."cycleWeeks",
    p."cycleWeek",
    p."slotNo",
    p."isoDow",
    t."shiftCode",
    t."startLocal",
    CASE
        WHEN t."templateId" IS NOT NULL THEN (t."startLocal" + make_interval(mins => t."durationMin"))
        ELSE NULL
    END AS "endLocal",
    lower(p."effectivePeriod") AS "effectiveFrom",
    CASE WHEN upper_inf(p."effectivePeriod") THEN NULL ELSE upper(p."effectivePeriod") - 1 END AS "effectiveTo"
FROM hr."coreRotationPattern" p
JOIN hr."coreBranch" b ON b."branchId" = p."branchId"
LEFT JOIN hr."coreShiftTemplate" t ON t."templateId" = p."templateId"
WHERE p."effectivePeriod" @> (timezone('Asia/Ho_Chi_Minh', now()))::DATE
   OR upper_inf(p."effectivePeriod")
ORDER BY b."branchCode", p."patternCode", p."slotNo", p."cycleWeek", p."isoDow";

CREATE OR REPLACE VIEW hr."vwStaffingRules" AS
SELECT
    r."ruleId",
    b."branchCode",
    r."deptCode",
    r."minHeadcount",
    r."vacancyPriority",
    lower(r."effectivePeriod") AS "effectiveFrom",
    CASE WHEN upper_inf(r."effectivePeriod") THEN NULL ELSE upper(r."effectivePeriod") - 1 END AS "effectiveTo"
FROM hr."coreStaffingRule" r
JOIN hr."coreBranch" b ON b."branchId" = r."branchId"
WHERE r."effectivePeriod" @> (timezone('Asia/Ho_Chi_Minh', now()))::DATE
   OR upper_inf(r."effectivePeriod")
ORDER BY b."branchCode", r."deptCode";

CREATE OR REPLACE VIEW hr."vwBranchShiftRotationModes" AS
SELECT
    b."branchCode",
    bs."shiftCode",
    bs."scheduleGroup",
    bs."rotationMode",
    bs."deptName",
    bs."positionCode",
    bs."startLocal",
    bs."endLocal"
FROM hr."coreBranchShift" bs
JOIN hr."coreBranch" b ON b."branchId" = bs."branchId"
WHERE upper_inf(bs."validPeriod")
ORDER BY b."branchCode", bs."scheduleGroup", bs."startLocal", bs."shiftCode";

-- 4. SECURITY DEFINER RPC: transition weekly approval status
CREATE OR REPLACE FUNCTION hr."fnTransitionScheduleApproval"(
    p_version_id  BIGINT,
    p_action      VARCHAR,
    p_reason      TEXT,
    p_actor_email VARCHAR,
    p_actor_role  VARCHAR
)
RETURNS TABLE (
    "versionId"      BIGINT,
    "branchCode"     VARCHAR,
    "periodStart"    DATE,
    "versionStatus"  VARCHAR,
    "approvalStatus" VARCHAR,
    "actionCode"     VARCHAR,
    "actorEmail"     VARCHAR,
    "actionDate"     TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_act       VARCHAR(20) := UPPER(TRIM(COALESCE(p_action, '')));
    v_reason    TEXT := NULLIF(BTRIM(COALESCE(p_reason, '')), '');
    v_ver       RECORD;
    v_bc        VARCHAR(20);
    v_period_st VARCHAR(20);
    v_from      VARCHAR(20);
    v_to_app    VARCHAR(20);
    v_to_ver    VARCHAR(20);
    v_now       TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF v_act NOT IN ('SUBMIT', 'APPROVE', 'REJECT', 'REOPEN') THEN
        RAISE EXCEPTION 'Hành động duyệt không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;

    SELECT v.*, b."branchCode" AS bc
      INTO v_ver
    FROM hr."coreSchedVersion" v
    JOIN hr."coreBranch" b ON b."branchId" = v."branchId"
    WHERE v."versionId" = p_version_id
    FOR UPDATE OF v;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy bản lịch versionId=%', p_version_id USING ERRCODE = 'P0002';
    END IF;

    v_bc := v_ver.bc;
    v_from := v_ver."approvalStatus";

    -- Block changes in LOCKED payroll months
    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', v_ver."periodStart")::DATE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương của tuần % đã khóa (LOCKED).', v_ver."periodStart" USING ERRCODE = '55000';
    END IF;

    IF v_act = 'SUBMIT' THEN
        IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
            RAISE EXCEPTION 'Không có quyền gửi duyệt lịch.' USING ERRCODE = '42501';
        END IF;
        IF v_from NOT IN ('DRAFT', 'REJECTED') THEN
            RAISE EXCEPTION 'Chỉ tuần ở trạng thái DRAFT/REJECTED mới gửi duyệt được (hiện tại: %).', v_from
                USING ERRCODE = '55000';
        END IF;
        v_to_app := 'PENDING_APPROVAL';
        v_to_ver := v_ver.status;
        UPDATE hr."coreSchedVersion" cv
        SET "approvalStatus"  = v_to_app,
            "submittedBy"     = v_email,
            "submittedDate"   = v_now,
            "rejectionReason" = NULL
        WHERE cv."versionId" = p_version_id;

    ELSIF v_act = 'APPROVE' THEN
        IF v_role NOT IN ('FOUNDER', 'HR') THEN
            RAISE EXCEPTION 'Chỉ FOUNDER (Admin) hoặc HR mới có quyền duyệt lịch.' USING ERRCODE = '42501';
        END IF;
        IF v_from <> 'PENDING_APPROVAL' THEN
            RAISE EXCEPTION 'Chỉ tuần đang CHỜ DUYỆT mới duyệt được (hiện tại: %).', v_from
                USING ERRCODE = '55000';
        END IF;
        -- Maker-checker: block self-approval for non-FOUNDER roles
        IF v_role <> 'FOUNDER' AND v_ver."submittedBy" IS NOT NULL AND LOWER(v_ver."submittedBy") = LOWER(v_email) THEN
            RAISE EXCEPTION 'Người gửi duyệt không được tự duyệt (trừ FOUNDER).' USING ERRCODE = '42501';
        END IF;
        v_to_app := 'APPROVED';
        v_to_ver := 'PUBLISHED';
        -- Retire any previous PUBLISHED version for same (branchId, periodStart) so uxCoreSchedPublished passes
        UPDATE hr."coreSchedVersion" cv
        SET status = 'DRAFT'
        WHERE cv."branchId" = v_ver."branchId"
          AND cv."periodStart" = v_ver."periodStart"
          AND cv.status = 'PUBLISHED'
          AND cv."versionId" <> p_version_id;

        UPDATE hr."coreSchedVersion" cv
        SET "approvalStatus" = v_to_app,
            status           = v_to_ver,
            "approvedBy"     = v_email,
            "approvedDate"   = v_now,
            "publishedBy"    = v_email,
            "publishedDate"  = v_now
        WHERE cv."versionId" = p_version_id;

    ELSIF v_act = 'REJECT' THEN
        IF v_role NOT IN ('FOUNDER', 'HR') THEN
            RAISE EXCEPTION 'Chỉ FOUNDER (Admin) hoặc HR mới có quyền từ chối lịch.' USING ERRCODE = '42501';
        END IF;
        IF v_from <> 'PENDING_APPROVAL' THEN
            RAISE EXCEPTION 'Chỉ tuần đang CHỜ DUYỆT mới từ chối được (hiện tại: %).', v_from
                USING ERRCODE = '55000';
        END IF;
        IF v_reason IS NULL THEN
            RAISE EXCEPTION 'Vui lòng nhập lý do từ chối.' USING ERRCODE = '22023';
        END IF;
        v_to_app := 'REJECTED';
        v_to_ver := 'DRAFT';
        UPDATE hr."coreSchedVersion" cv
        SET "approvalStatus"  = v_to_app,
            status            = v_to_ver,
            "rejectionReason" = v_reason
        WHERE cv."versionId" = p_version_id;

    ELSIF v_act = 'REOPEN' THEN
        IF v_role NOT IN ('FOUNDER', 'HR') THEN
            RAISE EXCEPTION 'Chỉ FOUNDER (Admin) hoặc HR mới có quyền mở lại lịch.' USING ERRCODE = '42501';
        END IF;
        IF v_from = 'DRAFT' AND v_ver.status = 'DRAFT' THEN
            RAISE EXCEPTION 'Tuần này đang ở trạng thái DRAFT.' USING ERRCODE = '55000';
        END IF;
        v_to_app := 'DRAFT';
        v_to_ver := 'DRAFT';
        UPDATE hr."coreSchedVersion" cv
        SET "approvalStatus" = v_to_app,
            status           = v_to_ver
        WHERE cv."versionId" = p_version_id;
    END IF;

    INSERT INTO hr."coreSchedApprovalAudit" (
        "versionId", "actionCode", "fromStatus", "toStatus", "reason", "actorEmail", "actorRole"
    ) VALUES (
        p_version_id, v_act, v_from, v_to_app, v_reason, v_email, v_role
    );

    RETURN QUERY SELECT
        p_version_id, v_bc, v_ver."periodStart", v_to_ver, v_to_app, v_act, v_email, v_now;
END $$;

-- 5. SECURITY DEFINER RPC: Generate 1..12 weekly DRAFTs from full 7-day operating anchor week
CREATE OR REPLACE FUNCTION hr."fnGenerateWeeksFromAnchor"(
    p_anchor_monday DATE,
    p_target_start  DATE,
    p_weeks         INTEGER,
    p_branch_codes  VARCHAR[],
    p_commit        BOOLEAN,
    p_actor_email   VARCHAR,
    p_actor_role    VARCHAR
)
RETURNS TABLE (
    "branchCode"     VARCHAR,
    "targetWeek"     DATE,
    "isoWeek"        INTEGER,
    "actionStatus"   VARCHAR,
    "plannedRows"    INTEGER,
    "insertedRows"   INTEGER,
    "skippedReason"  VARCHAR,
    "isTetWindow"    BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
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
        RAISE EXCEPTION 'Không có quyền tạo bản nháp lịch 12 tuần.' USING ERRCODE = '42501';
    END IF;
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF p_weeks IS NULL OR p_weeks < 1 OR p_weeks > 12 THEN
        RAISE EXCEPTION 'Số tuần phải từ 1 đến 12.' USING ERRCODE = '22023';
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
            -- Flag Tết Nguyên Đán 2027 (2027-02-06 falls in week 2027-02-01..2027-02-14)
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

            -- Commit: reuse empty DRAFT or create new 7-day DRAFT version
            IF v_tgt_v."versionId" IS NOT NULL THEN
                v_new_vid := v_tgt_v."versionId";
            ELSE
                INSERT INTO hr."coreSchedVersion" (
                    "branchId", "periodStart", "horizonDays", status, "approvalStatus"
                ) VALUES (
                    v_bid, v_tgt_mon, 7, 'DRAFT', 'DRAFT'
                ) RETURNING "versionId" INTO v_new_vid;
            END IF;

            -- Copy full 7-day anchor week shifted by v_day_off, skipping cross-version overlaps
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
END $$;

-- 6. Least-privilege ownership & RBAC grants
GRANT SELECT ON hr."coreBranchShift", hr."coreBranch", hr."coreShiftTemplate",
                hr."coreSchedVersion", hr."coreRotationPattern", hr."coreStaffingRule" TO hr_owner;

ALTER VIEW hr."vwScheduleVersions" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleVersions" TO hr_app;

ALTER VIEW hr."vwRotationRuleMatrix" OWNER TO hr_owner;
GRANT SELECT ON hr."vwRotationRuleMatrix" TO hr_app;

ALTER VIEW hr."vwStaffingRules" OWNER TO hr_owner;
GRANT SELECT ON hr."vwStaffingRules" TO hr_app;

ALTER VIEW hr."vwBranchShiftRotationModes" OWNER TO hr_owner;
GRANT SELECT ON hr."vwBranchShiftRotationModes" TO hr_app;

GRANT SELECT, INSERT, UPDATE ON hr."coreSchedVersion" TO hr_adjust_owner;
GRANT SELECT, INSERT ON hr."coreSchedApprovalAudit" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreSchedApprovalAudit_auditId_seq" TO hr_adjust_owner;
GRANT SELECT, INSERT ON hr."coreShiftAssignment" TO hr_adjust_owner;
GRANT USAGE, SELECT ON SEQUENCE hr."coreShiftAssignment_assignmentId_seq" TO hr_adjust_owner;
GRANT SELECT ON hr."coreBranch", hr."corePayrollPeriod", hr."coreScheduleDayLock", hr."coreShiftAssignmentAudit" TO hr_adjust_owner;

ALTER FUNCTION hr."fnTransitionScheduleApproval"(BIGINT, VARCHAR, TEXT, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnTransitionScheduleApproval"(BIGINT, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnTransitionScheduleApproval"(BIGINT, VARCHAR, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;

ALTER FUNCTION hr."fnGenerateWeeksFromAnchor"(DATE, DATE, INTEGER, VARCHAR[], BOOLEAN, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnGenerateWeeksFromAnchor"(DATE, DATE, INTEGER, VARCHAR[], BOOLEAN, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnGenerateWeeksFromAnchor"(DATE, DATE, INTEGER, VARCHAR[], BOOLEAN, VARCHAR, VARCHAR) TO hr_portal_rw;
