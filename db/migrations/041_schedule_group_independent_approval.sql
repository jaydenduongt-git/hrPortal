-- 041_schedule_group_independent_approval.sql
-- Separates schedule approval lifecycles for KHO_HANG and BAN_HANG while keeping
-- ONE shared hr."coreSchedVersion" per (branchId, periodStart) so all 5 dependent
-- views and exCoreShiftNoOverlap (cross-group overlap protection) remain intact.
--
-- Features:
--   1. hr."coreSchedGroupApproval" keyed by ("versionId", "scheduleGroup")
--   2. "scheduleGroup" column on hr."coreSchedApprovalAudit"
--   3. One-time reset of legacy combined APPROVED/PUBLISHED rows to DRAFT (per Founder decision)
--   4. hr."vwScheduleGroupApprovals" (always exposes BOTH KHO_HANG & BAN_HANG per version)
--   5. hr."fnTransitionScheduleGroupApproval" (locks parent FOR UPDATE, recomputes parent atomically)
--   6. hr."fnTransitionScheduleGroupBatch" (sorted atomic 1-click batch for BAN_HANG CN1-CN4)
--   7. Trigger hr."trGuardApprovedGroupAssignment" blocking edits to PENDING_APPROVAL/APPROVED groups
-- Safe to apply 2x idempotently. Single schema hr, quoted camelCase, ...Date timestamps.

-- 1. Independent per-group approval table
CREATE TABLE IF NOT EXISTS hr."coreSchedGroupApproval" (
    "versionId"       BIGINT NOT NULL REFERENCES hr."coreSchedVersion"("versionId"),
    "scheduleGroup"   VARCHAR(20) NOT NULL CHECK ("scheduleGroup" IN ('KHO_HANG', 'BAN_HANG')),
    "approvalStatus"  VARCHAR(20) NOT NULL DEFAULT 'DRAFT'
                      CHECK ("approvalStatus" IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED')),
    "submittedBy"     VARCHAR(120),
    "submittedDate"   TIMESTAMPTZ,
    "approvedBy"      VARCHAR(120),
    "approvedDate"    TIMESTAMPTZ,
    "rejectionReason" TEXT,
    "updatedDate"     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY ("versionId", "scheduleGroup")
);

CREATE INDEX IF NOT EXISTS "idxCoreSchedGroupApprovalStatus"
    ON hr."coreSchedGroupApproval" ("scheduleGroup", "approvalStatus");

-- 2. Add scheduleGroup provenance to immutable approval audit log
ALTER TABLE hr."coreSchedApprovalAudit"
    ADD COLUMN IF NOT EXISTS "scheduleGroup" VARCHAR(20) NOT NULL DEFAULT 'ALL';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_class r ON r.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = r.relnamespace
        WHERE n.nspname = 'hr'
          AND r.relname = 'coreSchedApprovalAudit'
          AND c.conname = 'chkCoreSchedApprovalAuditGroup'
    ) THEN
        ALTER TABLE hr."coreSchedApprovalAudit"
            ADD CONSTRAINT "chkCoreSchedApprovalAuditGroup"
            CHECK ("scheduleGroup" IN ('ALL', 'KHO_HANG', 'BAN_HANG'));
    END IF;
END $$;

-- 3. Backfill BOTH groups as DRAFT for every existing version (idempotent; never overwrites existing rows)
INSERT INTO hr."coreSchedGroupApproval" ("versionId", "scheduleGroup", "approvalStatus")
SELECT v."versionId", g."scheduleGroup", 'DRAFT'
FROM hr."coreSchedVersion" v
CROSS JOIN (VALUES ('KHO_HANG'::VARCHAR(20)), ('BAN_HANG'::VARCHAR(20))) AS g("scheduleGroup")
ON CONFLICT ("versionId", "scheduleGroup") DO NOTHING;

-- One-time reset of legacy combined APPROVED/PUBLISHED parent rows so KHO_HANG and BAN_HANG
-- start from an explicit independent DRAFT state (guarded so re-running migration 041 is a no-op).
DO $$
DECLARE
    v_rec RECORD;
    v_already_reset BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM hr."coreSchedApprovalAudit"
        WHERE "actorEmail" = 'migration:041' AND "actionCode" = 'REOPEN'
    ) INTO v_already_reset;

    IF NOT v_already_reset THEN
        FOR v_rec IN
            SELECT "versionId", "approvalStatus", status
            FROM hr."coreSchedVersion"
            WHERE "approvalStatus" <> 'DRAFT' OR status = 'PUBLISHED'
            ORDER BY "versionId" ASC
        LOOP
            UPDATE hr."coreSchedVersion"
            SET "approvalStatus" = 'DRAFT',
                status           = CASE WHEN status = 'PUBLISHED' THEN 'DRAFT' ELSE status END
            WHERE "versionId" = v_rec."versionId";

            INSERT INTO hr."coreSchedApprovalAudit" (
                "versionId", "scheduleGroup", "actionCode", "fromStatus", "toStatus",
                "reason", "actorEmail", "actorRole"
            ) VALUES (
                v_rec."versionId", 'ALL', 'REOPEN', v_rec."approvalStatus", 'DRAFT',
                'Reset để tách duyệt độc lập Kho Hàng & Bán Hàng (Migration 041)',
                'migration:041', 'SYSTEM'
            );
        END LOOP;
    END IF;
END $$;

-- 4. Read-only view exposing BOTH groups per schedule version (zero NULL gaps)
CREATE OR REPLACE VIEW hr."vwScheduleGroupApprovals" AS
SELECT
    v."versionId",
    b."branchCode",
    v."periodStart",
    v."horizonDays",
    v.status AS "versionStatus",
    g."scheduleGroup",
    COALESCE(ga."approvalStatus", 'DRAFT')::VARCHAR(20) AS "approvalStatus",
    ga."submittedBy",
    ga."submittedDate",
    ga."approvedBy",
    ga."approvedDate",
    ga."rejectionReason",
    ga."updatedDate"
FROM hr."coreSchedVersion" v
JOIN hr."coreBranch" b ON b."branchId" = v."branchId"
CROSS JOIN (VALUES ('KHO_HANG'::VARCHAR(20)), ('BAN_HANG'::VARCHAR(20))) AS g("scheduleGroup")
LEFT JOIN hr."coreSchedGroupApproval" ga
  ON ga."versionId" = v."versionId"
 AND ga."scheduleGroup" = g."scheduleGroup"
ORDER BY v."periodStart" DESC, b."branchCode" ASC, g."scheduleGroup" ASC, v."versionId" DESC;

-- 5. SECURITY DEFINER RPC: transition ONE schedule group atomically with parent lock
CREATE OR REPLACE FUNCTION hr."fnTransitionScheduleGroupApproval"(
    p_version_id     BIGINT,
    p_schedule_group VARCHAR,
    p_action         VARCHAR,
    p_reason         TEXT,
    p_actor_email    VARCHAR,
    p_actor_role     VARCHAR
)
RETURNS TABLE (
    "versionId"            BIGINT,
    "branchCode"           VARCHAR,
    "periodStart"          DATE,
    "scheduleGroup"        VARCHAR,
    "versionStatus"        VARCHAR,
    "groupApprovalStatus"  VARCHAR,
    "parentApprovalStatus" VARCHAR,
    "actionCode"           VARCHAR,
    "actorEmail"           VARCHAR,
    "actionDate"           TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
#variable_conflict use_column
DECLARE
    v_role      VARCHAR(30) := UPPER(TRIM(COALESCE(p_actor_role, '')));
    v_email     VARCHAR(120) := TRIM(COALESCE(p_actor_email, ''));
    v_grp       VARCHAR(20) := UPPER(TRIM(COALESCE(p_schedule_group, '')));
    v_act       VARCHAR(20) := UPPER(TRIM(COALESCE(p_action, '')));
    v_reason    TEXT := NULLIF(BTRIM(COALESCE(p_reason, '')), '');
    v_ver       RECORD;
    v_ga        RECORD;
    v_bc        VARCHAR(20);
    v_period_st VARCHAR(20);
    v_from      VARCHAR(20);
    v_to_grp    VARCHAR(20);
    v_to_parent VARCHAR(20);
    v_to_ver    VARCHAR(20);
    v_other_st  VARCHAR(20);
    v_now       TIMESTAMPTZ := clock_timestamp();
BEGIN
    IF v_email = '' THEN
        RAISE EXCEPTION 'Thiếu thông tin người thực hiện.' USING ERRCODE = '22023';
    END IF;
    IF v_grp NOT IN ('KHO_HANG', 'BAN_HANG') THEN
        RAISE EXCEPTION 'Nhóm lịch không hợp lệ: % (chỉ chấp nhận KHO_HANG hoặc BAN_HANG).', v_grp
            USING ERRCODE = '22023';
    END IF;
    IF v_act NOT IN ('SUBMIT', 'APPROVE', 'REJECT', 'REOPEN') THEN
        RAISE EXCEPTION 'Hành động duyệt không hợp lệ: %', v_act USING ERRCODE = '22023';
    END IF;

    -- Always lock parent coreSchedVersion FIRST to serialize concurrent KHO_HANG / BAN_HANG transitions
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

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', v_ver."periodStart")::DATE;
    IF v_period_st = 'LOCKED' THEN
        RAISE EXCEPTION 'Kỳ lương của tuần % đã khóa (LOCKED).', v_ver."periodStart" USING ERRCODE = '55000';
    END IF;

    -- Ensure BOTH child rows exist for this version
    INSERT INTO hr."coreSchedGroupApproval" ("versionId", "scheduleGroup", "approvalStatus")
    VALUES (p_version_id, 'KHO_HANG', 'DRAFT'), (p_version_id, 'BAN_HANG', 'DRAFT')
    ON CONFLICT ("versionId", "scheduleGroup") DO NOTHING;

    SELECT * INTO v_ga
    FROM hr."coreSchedGroupApproval" ga
    WHERE ga."versionId" = p_version_id
      AND ga."scheduleGroup" = v_grp
    FOR UPDATE;

    v_from := v_ga."approvalStatus";

    IF v_act = 'SUBMIT' THEN
        IF v_role NOT IN ('FOUNDER', 'HR', 'OPS_PAYROLL') THEN
            RAISE EXCEPTION 'Không có quyền gửi duyệt lịch.' USING ERRCODE = '42501';
        END IF;
        IF v_from NOT IN ('DRAFT', 'REJECTED') THEN
            RAISE EXCEPTION 'Chỉ nhóm ở trạng thái DRAFT/REJECTED mới gửi duyệt được (hiện tại: %).', v_from
                USING ERRCODE = '55000';
        END IF;
        v_to_grp := 'PENDING_APPROVAL';
        UPDATE hr."coreSchedGroupApproval" ga
        SET "approvalStatus"  = v_to_grp,
            "submittedBy"     = v_email,
            "submittedDate"   = v_now,
            "rejectionReason" = NULL,
            "updatedDate"     = v_now
        WHERE ga."versionId" = p_version_id AND ga."scheduleGroup" = v_grp;

    ELSIF v_act = 'APPROVE' THEN
        IF v_role NOT IN ('FOUNDER', 'HR') THEN
            RAISE EXCEPTION 'Chỉ FOUNDER (Admin) hoặc HR mới có quyền duyệt lịch.' USING ERRCODE = '42501';
        END IF;
        IF v_from <> 'PENDING_APPROVAL' THEN
            RAISE EXCEPTION 'Chỉ nhóm đang CHỜ DUYỆT mới duyệt được (hiện tại: %).', v_from
                USING ERRCODE = '55000';
        END IF;
        IF v_role <> 'FOUNDER' AND v_ga."submittedBy" IS NOT NULL AND LOWER(v_ga."submittedBy") = LOWER(v_email) THEN
            RAISE EXCEPTION 'Người gửi duyệt không được tự duyệt (trừ FOUNDER).' USING ERRCODE = '42501';
        END IF;
        v_to_grp := 'APPROVED';
        UPDATE hr."coreSchedGroupApproval" ga
        SET "approvalStatus" = v_to_grp,
            "approvedBy"     = v_email,
            "approvedDate"   = v_now,
            "updatedDate"    = v_now
        WHERE ga."versionId" = p_version_id AND ga."scheduleGroup" = v_grp;

    ELSIF v_act = 'REJECT' THEN
        IF v_role NOT IN ('FOUNDER', 'HR') THEN
            RAISE EXCEPTION 'Chỉ FOUNDER (Admin) hoặc HR mới có quyền từ chối lịch.' USING ERRCODE = '42501';
        END IF;
        IF v_from <> 'PENDING_APPROVAL' THEN
            RAISE EXCEPTION 'Chỉ nhóm đang CHỜ DUYỆT mới từ chối được (hiện tại: %).', v_from
                USING ERRCODE = '55000';
        END IF;
        IF v_reason IS NULL THEN
            RAISE EXCEPTION 'Vui lòng nhập lý do từ chối.' USING ERRCODE = '22023';
        END IF;
        v_to_grp := 'REJECTED';
        UPDATE hr."coreSchedGroupApproval" ga
        SET "approvalStatus"  = v_to_grp,
            "rejectionReason" = v_reason,
            "updatedDate"     = v_now
        WHERE ga."versionId" = p_version_id AND ga."scheduleGroup" = v_grp;

    ELSIF v_act = 'REOPEN' THEN
        IF v_role NOT IN ('FOUNDER', 'HR') THEN
            RAISE EXCEPTION 'Chỉ FOUNDER (Admin) hoặc HR mới có quyền mở lại lịch.' USING ERRCODE = '42501';
        END IF;
        IF v_from = 'DRAFT' THEN
            RAISE EXCEPTION 'Nhóm % đang ở trạng thái DRAFT.', v_grp USING ERRCODE = '55000';
        END IF;
        v_to_grp := 'DRAFT';
        UPDATE hr."coreSchedGroupApproval" ga
        SET "approvalStatus" = v_to_grp,
            "updatedDate"    = v_now
        WHERE ga."versionId" = p_version_id AND ga."scheduleGroup" = v_grp;
    END IF;

    -- Read sibling group status while parent row is locked
    SELECT ga."approvalStatus" INTO v_other_st
    FROM hr."coreSchedGroupApproval" ga
    WHERE ga."versionId" = p_version_id
      AND ga."scheduleGroup" <> v_grp;

    -- Derive parent coreSchedVersion status atomically: PUBLISHED/APPROVED ONLY at 2/2 APPROVED
    IF v_to_grp = 'APPROVED' AND v_other_st = 'APPROVED' THEN
        v_to_parent := 'APPROVED';
        v_to_ver    := 'PUBLISHED';
        UPDATE hr."coreSchedVersion" cv
        SET status = 'DRAFT'
        WHERE cv."branchId" = v_ver."branchId"
          AND cv."periodStart" = v_ver."periodStart"
          AND cv.status = 'PUBLISHED'
          AND cv."versionId" <> p_version_id;

        UPDATE hr."coreSchedVersion" cv
        SET "approvalStatus" = v_to_parent,
            status           = v_to_ver,
            "approvedBy"     = v_email,
            "approvedDate"   = v_now,
            "publishedBy"    = v_email,
            "publishedDate"  = v_now
        WHERE cv."versionId" = p_version_id;
    ELSE
        IF v_to_grp = 'REJECTED' OR v_other_st = 'REJECTED' THEN
            v_to_parent := 'REJECTED';
        ELSIF v_to_grp = 'PENDING_APPROVAL' OR v_other_st = 'PENDING_APPROVAL' THEN
            v_to_parent := 'PENDING_APPROVAL';
        ELSE
            v_to_parent := 'DRAFT';
        END IF;
        v_to_ver := CASE WHEN v_ver.status = 'LOCKED' THEN 'LOCKED' ELSE 'DRAFT' END;
        UPDATE hr."coreSchedVersion" cv
        SET "approvalStatus" = v_to_parent,
            status           = v_to_ver
        WHERE cv."versionId" = p_version_id;
    END IF;

    INSERT INTO hr."coreSchedApprovalAudit" (
        "versionId", "scheduleGroup", "actionCode", "fromStatus", "toStatus",
        "reason", "actorEmail", "actorRole"
    ) VALUES (
        p_version_id, v_grp, v_act, v_from, v_to_grp, v_reason, v_email, v_role
    );

    RETURN QUERY SELECT
        p_version_id, v_bc, v_ver."periodStart", v_grp, v_to_ver, v_to_grp, v_to_parent, v_act, v_email, v_now;
END $$;

-- 6. SECURITY DEFINER RPC: atomic sorted 1-click batch transition for BAN_HANG (CN1-CN4)
CREATE OR REPLACE FUNCTION hr."fnTransitionScheduleGroupBatch"(
    p_version_ids    BIGINT[],
    p_schedule_group VARCHAR,
    p_action         VARCHAR,
    p_reason         TEXT,
    p_actor_email    VARCHAR,
    p_actor_role     VARCHAR
)
RETURNS TABLE (
    "versionId"            BIGINT,
    "branchCode"           VARCHAR,
    "periodStart"          DATE,
    "scheduleGroup"        VARCHAR,
    "versionStatus"        VARCHAR,
    "groupApprovalStatus"  VARCHAR,
    "parentApprovalStatus" VARCHAR,
    "actionCode"           VARCHAR,
    "actorEmail"           VARCHAR,
    "actionDate"           TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
#variable_conflict use_column
DECLARE
    v_vid BIGINT;
BEGIN
    IF p_version_ids IS NULL OR array_length(p_version_ids, 1) IS NULL THEN
        RAISE EXCEPTION 'Danh sách versionId trống.' USING ERRCODE = '22023';
    END IF;

    -- Always iterate in ascending versionId order to avoid deadlocks across concurrent batches
    FOR v_vid IN
        SELECT DISTINCT x
        FROM unnest(p_version_ids) AS x
        WHERE x IS NOT NULL
        ORDER BY x ASC
    LOOP
        RETURN QUERY
        SELECT * FROM hr."fnTransitionScheduleGroupApproval"(
            v_vid, p_schedule_group, p_action, p_reason, p_actor_email, p_actor_role
        );
    END LOOP;
END $$;

-- 7. Fail-closed guard on legacy 5-arg RPC (no silent un-grouped approval bypass)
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
BEGIN
    RAISE EXCEPTION 'Hàm duyệt cũ đã ngưng sử dụng. Vui lòng dùng fnTransitionScheduleGroupApproval theo từng nhóm KHO_HANG / BAN_HANG.'
        USING ERRCODE = '0A000';
END $$;

-- 8. Guard trigger: block INSERT/UPDATE/DELETE of assignments in PENDING_APPROVAL or APPROVED groups
CREATE OR REPLACE FUNCTION hr."fnGuardApprovedGroupAssignment"()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_grp VARCHAR(20);
    v_st  VARCHAR(20);
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        SELECT bs."scheduleGroup" INTO v_grp
        FROM hr."coreSchedVersion" v
        JOIN hr."coreShiftTemplate" t ON t."templateId" = OLD."templateId"
        JOIN hr."coreBranchShift" bs
          ON bs."branchId" = v."branchId"
         AND bs."shiftCode" = t."shiftCode"
         AND upper_inf(bs."validPeriod")
        WHERE v."versionId" = OLD."versionId"
        LIMIT 1;

        IF v_grp IS NOT NULL THEN
            SELECT ga."approvalStatus" INTO v_st
            FROM hr."coreSchedGroupApproval" ga
            WHERE ga."versionId" = OLD."versionId"
              AND ga."scheduleGroup" = v_grp;
            IF v_st IN ('PENDING_APPROVAL', 'APPROVED') THEN
                RAISE EXCEPTION 'Không thể chỉnh sửa ca của nhóm % khi đang ở trạng thái %.', v_grp, v_st
                    USING ERRCODE = '55000';
            END IF;
        END IF;
    END IF;

    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        SELECT bs."scheduleGroup" INTO v_grp
        FROM hr."coreSchedVersion" v
        JOIN hr."coreShiftTemplate" t ON t."templateId" = NEW."templateId"
        JOIN hr."coreBranchShift" bs
          ON bs."branchId" = v."branchId"
         AND bs."shiftCode" = t."shiftCode"
         AND upper_inf(bs."validPeriod")
        WHERE v."versionId" = NEW."versionId"
        LIMIT 1;

        IF v_grp IS NOT NULL THEN
            SELECT ga."approvalStatus" INTO v_st
            FROM hr."coreSchedGroupApproval" ga
            WHERE ga."versionId" = NEW."versionId"
              AND ga."scheduleGroup" = v_grp;
            IF v_st IN ('PENDING_APPROVAL', 'APPROVED') THEN
                RAISE EXCEPTION 'Không thể thêm/cập nhật ca vào nhóm % khi đang ở trạng thái %.', v_grp, v_st
                    USING ERRCODE = '55000';
            END IF;
        END IF;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS "trGuardApprovedGroupAssignment" ON hr."coreShiftAssignment";
CREATE TRIGGER "trGuardApprovedGroupAssignment"
    BEFORE INSERT OR UPDATE OR DELETE ON hr."coreShiftAssignment"
    FOR EACH ROW
    EXECUTE FUNCTION hr."fnGuardApprovedGroupAssignment"();

-- 9. Explicit least-privilege RBAC grants (matches migrations 037/039)
REVOKE ALL ON TABLE hr."coreSchedGroupApproval" FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_ro') THEN
        REVOKE ALL ON TABLE hr."coreSchedGroupApproval" FROM hr_portal_ro;
        GRANT SELECT ON hr."vwScheduleGroupApprovals" TO hr_portal_ro;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_rw') THEN
        GRANT SELECT ON hr."vwScheduleGroupApprovals" TO hr_portal_rw;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_app') THEN
        GRANT SELECT ON hr."vwScheduleGroupApprovals" TO hr_app;
    END IF;
END $$;

REVOKE ALL ON FUNCTION hr."fnTransitionScheduleGroupApproval"(BIGINT, VARCHAR, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnTransitionScheduleGroupBatch"(BIGINT[], VARCHAR, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
REVOKE ALL ON FUNCTION hr."fnTransitionScheduleApproval"(BIGINT, VARCHAR, TEXT, VARCHAR, VARCHAR) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_portal_rw') THEN
        GRANT EXECUTE ON FUNCTION hr."fnTransitionScheduleGroupApproval"(BIGINT, VARCHAR, VARCHAR, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
        GRANT EXECUTE ON FUNCTION hr."fnTransitionScheduleGroupBatch"(BIGINT[], VARCHAR, VARCHAR, TEXT, VARCHAR, VARCHAR) TO hr_portal_rw;
    END IF;
END $$;
