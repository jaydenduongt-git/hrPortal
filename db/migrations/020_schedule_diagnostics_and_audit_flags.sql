-- 020_schedule_diagnostics_and_audit_flags.sql
-- Adds:
--   1. Audit-derived "wasAdded" and "wasReassigned" flags on hr."vwScheduleMatrix" (append-only)
--      so newly added employees (+NV) render distinct mint/emerald green vs reassigned dashed slate.
--   2. Single authoritative PG diagnostic function hr."fnScheduleCellDiagnostics" returning
--      structured {level: BLOCK|WARN|HINT, code, title, detail, fixHint} across ALL branches & ±1 day.
-- Single schema hr, quoted camelCase prefixes (core*/vw*/fn*), ...Date timestamps.
-- Safe to apply 2x idempotently.

-- 1. Extend hr."vwScheduleMatrix" with audit-derived wasAdded / wasReassigned (append-only!)
CREATE OR REPLACE VIEW hr."vwScheduleMatrix" AS
SELECT
    a."assignmentId",
    a."versionId",
    v."status" AS "versionStatus",
    v."periodStart",
    a."attendanceDate",
    b."branchCode",
    t."shiftCode",
    t."startLocal" AS "shiftStartLocal",
    (t."startLocal" + MAKE_INTERVAL(mins => t."durationMin"))::TIME AS "shiftEndLocal",
    a."employeeId",
    e."employeeCode",
    e."displayName",
    a."origin",
    a."approvedBy",
    a."approvedDate",
    a."templateId",
    hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"), e."displayName", e."employeeCode") AS "employeeNickName",
    a."cellSuffix",
    (a."cellSuffix" IS NOT NULL) AS "hasCellSuffix",
    CASE
        WHEN a."cellSuffix" IS NOT NULL
            THEN hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"), e."displayName", e."employeeCode") || ' ' || a."cellSuffix"
        ELSE hr."fnEmployeeNickName"(COALESCE(pn."aliasRaw", e."nickName"), e."displayName", e."employeeCode")
    END AS "cellLabel",
    v."horizonDays",
    COALESCE(au."actionCode" = 'ADD', FALSE) AS "wasAdded",
    COALESCE(au."actionCode" = 'REASSIGN', FALSE) AS "wasReassigned"
FROM hr."coreShiftAssignment" a
JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
JOIN hr."coreBranch" b ON b."branchId" = COALESCE(a."workBranchId", v."branchId")
JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = a."employeeId"
LEFT JOIN LATERAL (
    SELECT al."aliasRaw"
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = a."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = TRUE
      AND al."effectivePeriod" @> a."attendanceDate"
    ORDER BY al."aliasId" DESC
    LIMIT 1
) pn ON TRUE
LEFT JOIN LATERAL (
    SELECT aud."actionCode"
    FROM hr."coreShiftAssignmentAudit" aud
    WHERE aud."assignmentId" = a."assignmentId"
      AND aud."actionCode" IN ('ADD', 'REASSIGN')
    ORDER BY aud."auditId" DESC
    LIMIT 1
) au ON TRUE
ORDER BY t."startLocal" ASC, t."shiftCode" ASC, a."attendanceDate" ASC, e."employeeCode" ASC;

-- 2. Authoritative PG diagnostic RPC: BLOCK / WARN / HINT with real reasons & fix hints
CREATE OR REPLACE FUNCTION hr."fnScheduleCellDiagnostics"(
    p_version_id      BIGINT,
    p_shift_code      VARCHAR,
    p_attendance_date DATE,
    p_employee_code   VARCHAR,
    p_cell_suffix     VARCHAR DEFAULT NULL
)
RETURNS TABLE (
    "level"   VARCHAR,
    "code"    VARCHAR,
    "title"   TEXT,
    "detail"  TEXT,
    "fixHint" TEXT
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, hr, pg_temp
AS $$
DECLARE
    v_ver          RECORD;
    v_ver_branch   VARCHAR(20);
    v_period_st    VARCHAR(20);
    v_shift_key    TEXT;
    v_cat_has_rows BOOLEAN;
    v_cat_branch   INTEGER;
    v_tpl          RECORD;
    v_emp          RECORD;
    v_emp_branch   VARCHAR(20);
    v_emp_code     VARCHAR(50);
    v_pref_nick    TEXT;
    v_nick         TEXT;
    v_nick_dup     INTEGER := 0;
    v_suffix       TEXT;
    v_start_ts     TIMESTAMPTZ;
    v_end_ts       TIMESTAMPTZ;
    v_period       TSTZRANGE;
    v_ov           RECORD;
    v_rg           RECORD;
    v_same_day_cnt INTEGER := 0;
    v_gap_min      INTEGER;
    v_ov_min       INTEGER;
    v_miss_min     INTEGER;
BEGIN
    SELECT * INTO v_ver
    FROM hr."coreSchedVersion" v
    WHERE v."versionId" = p_version_id;
    IF NOT FOUND THEN
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'VERSION_NOT_FOUND'::VARCHAR,
            'Không tìm thấy bản lịch'::TEXT,
            format('Bản lịch #%s không tồn tại.', p_version_id)::TEXT,
            'Tải lại trang /lich để lấy phiên bản mới nhất.'::TEXT;
        RETURN;
    END IF;

    SELECT b."branchCode" INTO v_ver_branch
    FROM hr."coreBranch" b WHERE b."branchId" = v_ver."branchId";

    IF v_ver."status" <> 'DRAFT' THEN
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'VERSION_NOT_DRAFT'::VARCHAR,
            'Bản lịch đã khóa chỉnh sửa'::TEXT,
            format('Bản lịch %s hiện ở trạng thái %s.', v_ver_branch, v_ver."status")::TEXT,
            'Chỉ có thể thêm người vào bản DRAFT.'::TEXT;
    END IF;

    IF p_attendance_date < v_ver."periodStart"
       OR p_attendance_date >= (v_ver."periodStart" + v_ver."horizonDays") THEN
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'OUT_OF_HORIZON'::VARCHAR,
            'Ngày ngoài phạm vi lịch'::TEXT,
            format('Ngày %s không nằm trong khoảng %s → %s.',
                   to_char(p_attendance_date, 'DD/MM/YYYY'),
                   to_char(v_ver."periodStart", 'DD/MM/YYYY'),
                   to_char(v_ver."periodStart" + v_ver."horizonDays" - 1, 'DD/MM/YYYY'))::TEXT,
            'Chọn ngày nằm trong tuần lịch đang mở.'::TEXT;
    END IF;

    SELECT p."periodStatus" INTO v_period_st
    FROM hr."corePayrollPeriod" p
    WHERE p."periodMonth" = DATE_TRUNC('month', p_attendance_date)::DATE;
    IF v_period_st = 'LOCKED' THEN
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'PERIOD_LOCKED'::VARCHAR,
            'Kỳ lương đã khóa'::TEXT,
            format('Tháng %s đang ở trạng thái LOCKED.', to_char(p_attendance_date, 'MM/YYYY'))::TEXT,
            'Liên hệ Founder nếu cần mở lại kỳ lương.'::TEXT;
    ELSIF v_period_st = 'VERIFIED' THEN
        RETURN QUERY SELECT
            'WARN'::VARCHAR, 'PERIOD_VERIFIED'::VARCHAR,
            'Kỳ lương đã đối soát'::TEXT,
            format('Tháng %s đang ở trạng thái VERIFIED.', to_char(p_attendance_date, 'MM/YYYY'))::TEXT,
            'Kiểm tra kỹ trước khi thay đổi lịch đã đối soát.'::TEXT;
    END IF;

    v_shift_key := hr."fnShiftKey"(p_shift_code);
    SELECT EXISTS (
        SELECT 1 FROM hr."coreBranchShift" bs
        WHERE bs."branchId" = v_ver."branchId" AND upper_inf(bs."validPeriod")
    ) INTO v_cat_has_rows;
    IF v_cat_has_rows THEN
        SELECT bs."branchId" INTO v_cat_branch
        FROM hr."coreBranchShift" bs
        WHERE bs."shiftKey" = v_shift_key AND upper_inf(bs."validPeriod")
        LIMIT 1;
        IF NOT FOUND OR v_cat_branch <> v_ver."branchId" THEN
            RETURN QUERY SELECT
                'BLOCK'::VARCHAR, 'CROSS_CN_SHIFT'::VARCHAR,
                'Ca không thuộc chi nhánh này'::TEXT,
                format('Ca %s không nằm trong danh mục ca của %s.', BTRIM(p_shift_code), v_ver_branch)::TEXT,
                format('Chọn ca thuộc %s hoặc chuyển sang tab chi nhánh đúng.', v_ver_branch)::TEXT;
        END IF;
    END IF;

    SELECT t."templateId", t."shiftCode", t."startLocal", t."durationMin"
      INTO v_tpl
    FROM hr."coreShiftTemplate" t
    WHERE hr."fnShiftKey"(t."shiftCode") = v_shift_key
      AND t."effectiveStatus" = 'ACTIVE'
      AND t."effectivePeriod" IS NOT NULL
      AND t."effectivePeriod" @> p_attendance_date
    ORDER BY t."versionNo" DESC
    LIMIT 1;
    IF NOT FOUND THEN
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'SHIFT_NOT_ACTIVE'::VARCHAR,
            'Ca chưa có hiệu lực'::TEXT,
            format('Không tìm thấy ca %s còn hiệu lực ngày %s.', BTRIM(p_shift_code), to_char(p_attendance_date, 'DD/MM/YYYY'))::TEXT,
            'Kiểm tra lại danh mục ca và ngày hiệu lực.'::TEXT;
        RETURN;
    END IF;

    v_emp_code := UPPER(BTRIM(COALESCE(p_employee_code, '')));
    SELECT e."employeeId", e."employeeCode", e."displayName", e."nickName",
           e."branchId", e."isActive", e."hireDate"
      INTO v_emp
    FROM hr."coreEmployee" e
    WHERE e."isCurrent" = TRUE AND UPPER(e."employeeCode") = v_emp_code
    LIMIT 1;
    IF NOT FOUND THEN
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'EMP_NOT_FOUND'::VARCHAR,
            'Không tìm thấy nhân viên'::TEXT,
            format('Mã NV %s không tồn tại trong hệ thống.', v_emp_code)::TEXT,
            'Tìm lại bằng biệt danh hoặc mã NV chính xác.'::TEXT;
        RETURN;
    END IF;

    SELECT b."branchCode" INTO v_emp_branch
    FROM hr."coreBranch" b WHERE b."branchId" = v_emp."branchId";

    IF COALESCE(v_emp."isActive", TRUE) = FALSE THEN
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'EMP_INACTIVE'::VARCHAR,
            'Nhân viên đã ngừng hoạt động'::TEXT,
            format('%s (%s) hiện không còn active.', v_emp."displayName", v_emp."employeeCode")::TEXT,
            'Chọn nhân viên đang làm việc hoặc cập nhật hồ sơ HR.'::TEXT;
    END IF;

    IF v_emp."hireDate" IS NOT NULL AND v_emp."hireDate" > p_attendance_date THEN
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'EMP_NOT_HIRED_YET'::VARCHAR,
            'Chưa đến ngày nhận việc'::TEXT,
            format('%s bắt đầu làm từ %s (sau ngày ca %s).',
                   v_emp."employeeCode",
                   to_char(v_emp."hireDate", 'DD/MM/YYYY'),
                   to_char(p_attendance_date, 'DD/MM/YYYY'))::TEXT,
            'Chọn ngày từ ngày nhận việc trở đi.'::TEXT;
    ELSIF v_emp."hireDate" IS NOT NULL AND v_emp."hireDate" >= (p_attendance_date - 30) THEN
        RETURN QUERY SELECT
            'HINT'::VARCHAR, 'NEW_HIRE_30D'::VARCHAR,
            'Nhân sự mới (< 30 ngày)'::TEXT,
            format('Ngày nhận việc: %s.', to_char(v_emp."hireDate", 'DD/MM/YYYY'))::TEXT,
            'Nên bố trí kèm người hướng dẫn trong ca đầu.'::TEXT;
    END IF;

    SELECT al."aliasRaw" INTO v_pref_nick
    FROM hr."coreEmployeeAlias" al
    WHERE al."employeeId" = v_emp."employeeId"
      AND al."branchId" IS NULL
      AND al."isPreferredDisplay" = TRUE
      AND al."effectivePeriod" @> p_attendance_date
    ORDER BY al."aliasId" DESC
    LIMIT 1;

    IF v_pref_nick IS NULL THEN
        RETURN QUERY SELECT
            'HINT'::VARCHAR, 'NO_PREFERRED_NICK'::VARCHAR,
            'Chưa gắn tên hiển thị ưu tiên (★)'::TEXT,
            'Đang dùng tên mặc định từ MITA.'::TEXT,
            'Vào /aliases để chọn ★ tên viết tắt chuẩn cho lịch.'::TEXT;
    END IF;

    v_nick := hr."fnEmployeeNickName"(COALESCE(v_pref_nick, v_emp."nickName"), v_emp."displayName", v_emp."employeeCode");

    SELECT COUNT(*)::INTEGER INTO v_nick_dup
    FROM hr."vwScheduleEmployeeOptions" o
    WHERE hr."fnAliasKey"(o."employeeNickName") = hr."fnAliasKey"(v_nick);
    IF v_nick_dup > 1 THEN
        RETURN QUERY SELECT
            'HINT'::VARCHAR, 'DUPLICATE_NICKNAME'::VARCHAR,
            'Trùng biệt danh'::TEXT,
            format('Có %s nhân viên cùng biệt danh "%s".', v_nick_dup, v_nick)::TEXT,
            format('Đối chiếu kỹ mã NV %s trước khi xác nhận.', v_emp."employeeCode")::TEXT;
    END IF;

    -- Cross-CN home branch warning
    IF v_emp_branch IS NOT NULL AND v_ver_branch IS NOT NULL AND v_emp_branch <> v_ver_branch THEN
        RETURN QUERY SELECT
            'WARN'::VARCHAR, 'CROSS_CN_HOME'::VARCHAR,
            'Nhân viên khác chi nhánh gốc'::TEXT,
            format('%s thuộc %s nhưng đang xếp vào lịch %s.', v_emp."employeeCode", v_emp_branch, v_ver_branch)::TEXT,
            'Tích xác nhận đúng người nếu đây là điều động/hỗ trợ.'::TEXT;
    END IF;

    -- Suffix validation
    v_suffix := hr."fnNormalizeCellSuffix"(p_cell_suffix);
    IF v_suffix IS NOT NULL THEN
        IF char_length(v_suffix) > 20 THEN
            RETURN QUERY SELECT
                'BLOCK'::VARCHAR, 'SUFFIX_TOO_LONG'::VARCHAR,
                'Ghi chú quá dài'::TEXT,
                format('Hiện %s/20 ký tự.', char_length(v_suffix))::TEXT,
                'Rút gọn ghi chú còn tối đa 20 ký tự (vd: TC).'::TEXT;
        END IF;
        IF v_suffix ~ E'[\\x00-\\x1F\\x7F]'
           OR v_suffix ~ E'[\\u202A-\\u202E\\u2066-\\u2069]' THEN
            RETURN QUERY SELECT
                'BLOCK'::VARCHAR, 'SUFFIX_INVALID_CHAR'::VARCHAR,
                'Ghi chú chứa ký tự không hợp lệ'::TEXT,
                'Phát hiện ký tự điều khiển ẩn.'::TEXT,
                'Xóa ký tự lạ và chỉ giữ chữ/số/dấu cách.'::TEXT;
        END IF;
        IF hr."fnAliasKey"(v_suffix) = hr."fnAliasKey"(v_nick)
           OR hr."fnAliasKey"(v_suffix) LIKE hr."fnAliasKey"(v_nick) || ' %' THEN
            RETURN QUERY SELECT
                'BLOCK'::VARCHAR, 'SUFFIX_REPEATS_NAME'::VARCHAR,
                'Ghi chú lặp lại tên nhân viên'::TEXT,
                format('Không cần nhập lại "%s".', v_nick)::TEXT,
                'Chỉ nhập phần thêm ở cuối (vd: TC).'::TEXT;
        END IF;
    END IF;

    -- Time-range overlap & rest gap checks across ALL DRAFT/PUBLISHED versions & branches (±1 day)
    v_start_ts := ((p_attendance_date + v_tpl."startLocal") AT TIME ZONE 'Asia/Ho_Chi_Minh');
    v_end_ts   := v_start_ts + MAKE_INTERVAL(mins => v_tpl."durationMin");
    v_period   := tstzrange(v_start_ts, v_end_ts, '[)');

    FOR v_ov IN
        SELECT
            ob."branchCode",
            ot."shiftCode",
            ov."status",
            other."attendanceDate",
            other."period"
        FROM hr."coreShiftAssignment" other
        JOIN hr."coreSchedVersion" ov ON ov."versionId" = other."versionId"
        JOIN hr."coreBranch" ob ON ob."branchId" = COALESCE(other."workBranchId", ov."branchId")
        JOIN hr."coreShiftTemplate" ot ON ot."templateId" = other."templateId"
        WHERE other."employeeId" = v_emp."employeeId"
          AND ov."status" IN ('DRAFT', 'PUBLISHED')
          AND other."period" && v_period
        ORDER BY lower(other."period") ASC
        LIMIT 3
    LOOP
        v_ov_min := GREATEST(
            1,
            ROUND(EXTRACT(EPOCH FROM (LEAST(upper(v_ov."period"), v_end_ts) - GREATEST(lower(v_ov."period"), v_start_ts))) / 60.0)::INTEGER
        );
        RETURN QUERY SELECT
            'BLOCK'::VARCHAR, 'SHIFT_OVERLAP'::VARCHAR,
            'Trùng giờ ca làm việc'::TEXT,
            format('Trùng %s · %s (%s–%s ngày %s, chồng %s phút).',
                   v_ov."branchCode",
                   v_ov."shiftCode",
                   to_char(lower(v_ov."period") AT TIME ZONE 'Asia/Ho_Chi_Minh', 'HH24:MI'),
                   to_char(upper(v_ov."period") AT TIME ZONE 'Asia/Ho_Chi_Minh', 'HH24:MI'),
                   to_char(v_ov."attendanceDate", 'DD/MM'),
                   v_ov_min)::TEXT,
            'Đổi sang nhân viên khác hoặc gỡ ca bị trùng trước.'::TEXT;
    END LOOP;

    -- Same-day second shift warning (non-overlapping)
    SELECT COUNT(*)::INTEGER INTO v_same_day_cnt
    FROM hr."coreShiftAssignment" other
    JOIN hr."coreSchedVersion" ov ON ov."versionId" = other."versionId"
    WHERE other."employeeId" = v_emp."employeeId"
      AND ov."status" IN ('DRAFT', 'PUBLISHED')
      AND other."attendanceDate" = p_attendance_date
      AND NOT (other."period" && v_period);
    IF v_same_day_cnt > 0 THEN
        RETURN QUERY SELECT
            'WARN'::VARCHAR, 'DOUBLE_SHIFT_SAME_DAY'::VARCHAR,
            'Làm 2 ca trong cùng ngày'::TEXT,
            format('%s đã có %s ca khác ngày %s.', v_nick, v_same_day_cnt, to_char(p_attendance_date, 'DD/MM'))::TEXT,
            'Xác nhận nhân viên đồng ý ca gãy / tăng cường.'::TEXT;
    END IF;

    -- Inter-shift rest gap < 12h (720 min) across ALL branches & ±1 day
    FOR v_rg IN
        SELECT
            ob."branchCode",
            ot."shiftCode",
            other."period",
            CASE
                WHEN upper(other."period") <= v_start_ts
                    THEN ROUND(EXTRACT(EPOCH FROM (v_start_ts - upper(other."period"))) / 60.0)::INTEGER
                ELSE ROUND(EXTRACT(EPOCH FROM (lower(other."period") - v_end_ts)) / 60.0)::INTEGER
            END AS gap_min
        FROM hr."coreShiftAssignment" other
        JOIN hr."coreSchedVersion" ov ON ov."versionId" = other."versionId"
        JOIN hr."coreBranch" ob ON ob."branchId" = COALESCE(other."workBranchId", ov."branchId")
        JOIN hr."coreShiftTemplate" ot ON ot."templateId" = other."templateId"
        WHERE other."employeeId" = v_emp."employeeId"
          AND ov."status" IN ('DRAFT', 'PUBLISHED')
          AND NOT (other."period" && v_period)
          AND other."attendanceDate" BETWEEN (p_attendance_date - 1) AND (p_attendance_date + 1)
    LOOP
        v_gap_min := v_rg.gap_min;
        IF v_gap_min >= 0 AND v_gap_min < 720 THEN
            v_miss_min := 720 - v_gap_min;
            RETURN QUERY SELECT
                'WARN'::VARCHAR, 'REST_GAP_LT_12H'::VARCHAR,
                'Nghỉ giữa 2 ca dưới 12 giờ'::TEXT,
                format('Nghỉ %sh%02d với %s · %s (thiếu %sh%02d để đủ 12h).',
                       v_gap_min / 60, v_gap_min % 60,
                       v_rg."branchCode", v_rg."shiftCode",
                       v_miss_min / 60, v_miss_min % 60)::TEXT,
                'Cân nhắc đổi người để đảm bảo sức khỏe và quy định nghỉ.'::TEXT;
        END IF;
    END LOOP;
END $$;

-- 3. Ownership & least-privilege RBAC grants
GRANT SELECT ON hr."coreShiftAssignmentAudit" TO hr_owner;
ALTER VIEW hr."vwScheduleMatrix" OWNER TO hr_owner;
GRANT SELECT ON hr."vwScheduleMatrix" TO hr_app;

GRANT SELECT ON hr."coreBranchShift", hr."coreBranch", hr."coreSchedVersion",
                hr."corePayrollPeriod", hr."coreShiftTemplate", hr."coreEmployee",
                hr."coreEmployeeAlias", hr."coreShiftAssignment", hr."vwScheduleEmployeeOptions"
    TO hr_adjust_owner;
ALTER FUNCTION hr."fnScheduleCellDiagnostics"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR) OWNER TO hr_adjust_owner;
REVOKE ALL ON FUNCTION hr."fnScheduleCellDiagnostics"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr."fnScheduleCellDiagnostics"(BIGINT, VARCHAR, DATE, VARCHAR, VARCHAR) TO hr_portal_ro, hr_portal_rw;
