# Quy trình Vận hành & Kiến trúc Hệ thống — PMK Foods HR Portal

> **Cập nhật:** 2026-12-28 · **Commit chuẩn:** `1f8bd83` · **CSDL:** PostgreSQL 18.6 (schema `hr`, migrations `001..037`) · **Múi giờ:** `Asia/Ho_Chi_Minh`

Tài liệu này mô tả toàn bộ **luồng nghiệp vụ đầu-cuối (end-to-end)**, **kiến trúc bảng/view/RPC**, **cơ chế khóa & bảo vệ dữ liệu**, **phân quyền (RBAC)** và **quy trình vận hành hàng ngày / hàng tuần / hàng tháng** của `hrPortal`.

---

## 1. Sơ đồ luồng dữ liệu đầu-cuối

```mermaid
flowchart LR
  M["MITACOSQL (Chỉ đọc)\nNHANVIEN · CheckInOut · CaLamViecNew"] -->|"Update from MITA\nsyncDaemon.py (SCD2)"| C["Lõi PG 18.6 (schema hr)\ncoreEmployee · coreShiftTemplate · corePunch"]
  L["Lịch làm việc\n/lich · /lich/nguyen-tac\n(Draft → Duyệt → Khóa Thứ Ba)"] --> E["Engine Tính Công\ncorePayrollFinal (SCD2)"]
  C --> E
  E -->|"Bỏ qua ngày LOCKED &\nbản ghi APPROVED"| P["Tầng 1: Sơ duyệt\n/duyet-cong/so-bo\n(vwPrelimReview · 32 cột)"]
  P -->|"Lưu → Duyệt lẻ/hàng loạt\n+ Khóa ngày (036)"| R["Tầng 2: Đã duyệt\n/duyet-cong/da-duyet\n(coreAttendanceReviewDecision)"]
  R -->|"Sau ngày 10 hàng tháng\nVERIFY → LOCK (SHA-256)"| F["Tầng 3: Chốt tháng Final\n/chot-cong\n(corePayrollPeriod · 037)"]
  F -.->|"Sau chốt tháng:\nCorrection Request (Δ kỳ sau)"| N["Kỳ lương tiếp theo\n(corePayrollCorrection)"]
  P --> MY["Cổng Nhân viên\n/login → /my (Mobile 375px)\n(vwMyAttendanceDaily · 035)"]
```

**Nguyên tắc bất biến:**
1. **KHÔNG BAO GIỜ ghi ngược về `MITACOSQL`.**
2. **Không xóa cứng dữ liệu lịch sử** — mọi thay đổi đi qua SCD2 hoặc bảng audit append-only.
3. **Lớp app (`app/db.py`) chỉ đọc `hr."vw*"` và chỉ ghi qua `SECURITY DEFINER` `hr."fn*"`.**
4. **CSP nghiêm ngặt:** `0` inline `style=` trên toàn bộ template; mọi JS nằm ở `app/static/`.
5. **0 dữ liệu PII nhạy cảm trong Git.**

---

## 2. Bản đồ màn hình & chức năng chính

| Nhóm | URL | Mục đích chính | Quyền truy cập |
| :--- | :--- | :--- | :--- |
| **Nhân viên** | `/login` | Đăng nhập kép: **Mã NV + PIN (`scrypt`)** hoặc **Google Email** | Công khai |
| **Nhân viên** | `/my` | Xem giờ làm, ca, giờ chấm công, OT, công tháng & trạng thái duyệt (chuẩn mobile `375px`) | `EMPLOYEE` *(chỉ xem chính mình)*, Staff *(xem trước `?emp=PMK000xxx`)* |
| **Lịch** | `/lich?group=KHO_HANG` / `BAN_HANG` | Quản lý lịch tuần (Kho Hàng / Bán Hàng), tạo nháp 12 tuần, khóa ngày lịch | `HR`, `OPS_PAYROLL`, `FOUNDER` |
| **Lịch** | `/aliases` *(Danh Sách NV)* | Quản lý alias/tên trên lịch (SCD2), bộ phận (`Kho Hàng`/`Bán Hàng`), **nút `🔑 TK` cấp/đặt lại PIN & Gmail** | `HR`, `FOUNDER` |
| **Lịch** | `/lich/nguyen-tac` | Bảng nguyên tắc xoay ca | `HR`, `OPS_PAYROLL`, `FOUNDER` |
| **Chấm công** | `/duyet-cong/so-bo` | **Sơ duyệt (Prelim Review):** 32 cột chuẩn Google Sheet, tự nhớ cột đã chọn, **Lưu / Duyệt lẻ / Duyệt hàng loạt**, **🔒 Khóa ngày / 🔓 Mở khóa** | `HR`, `OPS_PAYROLL`, `FOUNDER` *(xem: `AUDITOR`)* |
| **Chấm công** | `/duyet-cong/da-duyet` | **Đã duyệt (Reviewed):** sổ cái các bản ghi đã được duyệt từ Sơ duyệt | `HR`, `OPS_PAYROLL`, `FOUNDER`, `AUDITOR` |
| **Chấm công** | `/chot-cong` | **Chốt tháng (Final):** `VERIFY` / `LOCK` (kèm checksum SHA-256) / `REOPEN` & **Correction Request** (ghi `Δ` sang kỳ sau) | Xem: `HR`/`OPS_PAYROLL`/`FOUNDER`/`AUDITOR` · Verify/Duyệt Δ: `OPS_PAYROLL`/`FOUNDER` · Lock/Reopen: `FOUNDER` |
| **Đồng bộ** | `/sync` | Theo dõi sức khỏe đồng bộ, nút **`Update from MITA`** (xanh `≤ 2 ngày`, đỏ `> 2 ngày`) | `HR`, `OPS_PAYROLL`, `FOUNDER` |

---

## 3. Quy trình vận hành chuẩn (SOP)

### A. Lịch làm việc (Hàng quý & Hàng tuần)
1. **Lập lịch 12 tuần (Draft):** Trên `/lich`, dùng `fnGenerateWeeksFromAnchor` / bảng Nguyên tắc (`/lich/nguyen-tac`) để sinh bản nháp từ tuần neo.
2. **Rà soát & duyệt tuần:** Bộ phận Vận hành/HR kiểm tra nhân sự, chi nhánh, ca làm → duyệt qua `fnTransitionScheduleApproval` (`SUBMIT → APPROVE`).
3. **Khóa lịch hàng tuần (sáng Thứ Ba):** Khóa ngày lịch bằng `coreScheduleDayLock` (`fnToggleScheduleDayLock`). Sau khi khóa không được sửa trực tiếp khi chưa mở khóa có lý do.

### B. Xử lý chấm công hàng ngày
1. **Bước 1 — Update from MITA (`/sync`):**
   - Nhấn badge **`Update from MITA`** trên thanh trên cùng (hoặc `/sync`).
   - Hệ thống kéo chỉ đọc từ `MITACOSQL`: `NHANVIEN`, `CheckInOut`, `CaLamViecNew`.
   - `syncEmployeePayroll.py` chỉ đồng bộ nhân sự (`NHANVIEN`, SCD2) và kiểm tra giữ nguyên số lượt chấm MITA gốc; luồng copy bảng lương cũ `dbo.tbl_AttendancePayrollFinal` (`sync_payroll=True`) đã **ngưng dùng (retired, fail-closed bằng `ValueError`)**. HR Portal sở hữu toàn bộ quyết định công/lương cuối cùng.
2. **Bước 2 — Kiểm tra & Sơ duyệt (`/duyet-cong/so-bo`):**
   - Tự động hiển thị các trường hợp cần xử lý (`Missed Clock…`, `Excess Punches`, `No Punch`, `No Name on Calendar`, và các cờ BRD).
   - Chọn cột hiển thị (`Chọn cột hiển thị`) — lựa chọn gần nhất được lưu tự động theo trình duyệt (cookie `pmk_cols_prelim_review` + `localStorage`).
   - Đánh dấu `Sớm` / `Trễ` / `PS`, ghi chú → bấm **`Lưu`** → chuyển trạng thái `PENDING`.
   - Bấm **`✓ Duyệt`** (từng dòng), **`✓ Duyệt đã chọn`**, hoặc **`✓ Duyệt tất cả`** → chuyển sang **`/duyet-cong/da-duyet`**.
3. **Bước 3 — Khóa ngày chấm công (`/duyet-cong/so-bo`):**
   - Sau khi duyệt xong một ngày, `HR` hoặc `FOUNDER` chọn ngày → bấm **`🔒 Khóa ngày`**.
   - Cơ chế khóa tầng DB (`trGuardAttendanceDayLock`) chặn mọi chỉnh sửa trên ngày đó; `syncDaemon` cũng bỏ qua không ghi đè.
   - Mọi thao tác khóa/mở khóa được ghi vào `hr."coreAttendanceDayLockAudit"`.

### C. Chốt và khóa dữ liệu tháng (Sau ngày 10 hàng tháng)
1. **Mở `/chot-cong`** để rà soát tổng số dòng, số NV, tổng công, tổng giờ, OT của tháng trước.
2. **`OPS_PAYROLL` hoặc `FOUNDER`** bấm **`✓ Verify`** để xác nhận kỳ lương (`OPEN → VERIFIED`).
3. **`FOUNDER`** bấm **`🔒 Khóa tháng`**:
   - Hệ thống tính mã **`SHA-256 checksum`** trên toàn bộ `hr."vwPayrollCurrent"` của tháng đó.
   - Tăng `lockVersion`, chuyển trạng thái sang **`LOCKED`**, ghi `hr."corePayrollPeriodAudit"`.
   - Trigger `trCorePayrollFinalPeriod` (migration `004`) chặn sửa/xóa trực tiếp `corePayrollFinal` của tháng đã khóa.
4. **Mở lại kỳ (chỉ trường hợp đặc biệt):** Chỉ **`FOUNDER`** được bấm **`🔓 Mở lại`** và bắt buộc nhập **lý do**.

### D. Điều chỉnh sau chốt tháng (Correction Request)
1. `HR`, `OPS_PAYROLL`, hoặc `FOUNDER` tạo yêu cầu trên `/chot-cong` với:
   - `Kỳ gốc`, `Mã NV`, `Ngày`, `Ca`, **`Δ phút làm`**, **`Δ phút OT`**, **`Δ công`**, **`Kỳ lương bù`** (tùy chọn), và **`Lý do`**.
2. **Bắt buộc maker-checker ở tầng DB (`decidedBy <> requestedBy`):**
   - Một người khác có quyền `OPS_PAYROLL` hoặc `FOUNDER` bấm **`✓ Duyệt`** (`APPROVED`) hoặc **`✕ Từ chối`** (`REJECTED`).
3. Khi đã bù lương ở kỳ tiếp theo, bấm **`✓ Đã bù lương`** (`SETTLED`).

### E. Cấp tài khoản & Nhân viên tự xem (`/aliases` → `/login` → `/my`)
1. `HR` hoặc `FOUNDER` mở **`/aliases` (`Danh Sách NV`)** → bấm nút **`🔑 TK`** ở dòng nhân viên:
   - Nhập **Email Google** (dùng cho đăng nhập Google Email / Cloud Run IAP sau này)
   - Và/hoặc **Mã PIN (4–32 ký tự)** (được băm `hashlib.scrypt`, không lưu plaintext)
   - Chọn **Vai trò** (`EMPLOYEE` mặc định; chỉ `FOUNDER` mới được cấp `FOUNDER` — có kiểm tra cả ở server).
2. Nhân viên mở **`/login`**, chọn **`Mã NV + PIN`** hoặc **`Google / Email`**.
   - Nhập sai PIN 5 lần → tự động khóa **15 phút** (`pinLockedUntilDate`).
3. Sau khi đăng nhập, nhân viên vào thẳng **`/my`**:
   - Chỉ thấy **2 mục menu:** `Giờ làm của tôi` và `Đăng xuất`.
   - Chỉ xem được đúng dữ liệu của mã NV mình (`enforce_self_scope()`).

---

## 4. Kiến trúc bảng, view & RPC mới nhất (`035`–`037`)

| Migration | Đối tượng DB | Vai trò |
| :--- | :--- | :--- |
| **`035`** | `corePortalUser` *(+`pinHash`, `pinFailedCount`, `pinLockedUntilDate`, `lastLoginDate`, `loginMethod`)* | Đăng nhập kép `scrypt` PIN + Google Email, khóa 15p sau 5 lần sai |
| **`035`** | `vwMyAttendanceDaily` | View chỉ đọc dữ liệu giờ làm từng ngày cho `/my` (`2,973` dòng / `66` NV) |
| **`035`** | `fnLookupPortalLoginByEmail`, `fnLookupPortalLoginByCode`, `fnRecordPortalLoginResult`, `fnSetPortalUserPin` | `SECURITY DEFINER` RPC xác thực & cấp tài khoản |
| **`036`** | `coreAttendanceDayLock`, `coreAttendanceDayLockAudit`, `vwAttendanceDayLock` | Khóa ngày chấm công độc lập với khóa lịch + lịch sử audit |
| **`036`** | `fnToggleAttendanceDayLock`, `fnIsAttendanceDayLocked`, `trGuardAttendanceDayLock` | Khóa/mở khóa (`HR`/`FOUNDER`) & trigger chặn ghi trên ngày đã khóa |
| **`037`** | `corePayrollPeriodAudit`, `corePayrollCorrection`, `vwPayrollPeriodSummary`, `vwPayrollCorrection` | Audit chốt tháng & yêu cầu điều chỉnh ghi `Δ` kỳ lương sau |
| **`037`** | `fnClosePayrollPeriod`, `fnRequestPayrollCorrection`, `fnDecidePayrollCorrection` | `VERIFY` / `LOCK` (SHA-256) / `REOPEN` & maker-checker cho Correction |

---

## 5. Phân quyền (RBAC Matrix)

| Vai trò | `/my` | `/lich` | `/aliases` + `🔑 TK` | `/duyet-cong/so-bo` | `🔒 Khóa ngày` | `/chot-cong` (`VERIFY`) | `/chot-cong` (`LOCK`/`REOPEN`) | Duyệt `Correction` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `EMPLOYEE` | ✅ *(tự xem)* | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| `AUDITOR` | ✅ *(xem trước)* | Xem | Xem | Xem | ❌ | Xem | ❌ | Xem |
| `HR` | ✅ *(xem trước)* | ✅ | ✅ *(trừ cấp `FOUNDER`)* | ✅ | ✅ | ❌ *(gửi `Δ`)* | ❌ | ❌ |
| `OPS_PAYROLL` | ✅ *(xem trước)* | ✅ | Xem | ✅ | ❌ | ✅ | ❌ | ✅ *(≠ người gửi)* |
| `FOUNDER` | ✅ *(xem trước)* | ✅ | ✅ *(toàn quyền)* | ✅ | ✅ | ✅ | ✅ | ✅ *(≠ người gửi)* |

---

## 6. Cơ chế bảo vệ & Khôi phục dữ liệu

- **Khóa 4 cấp:** Bản ghi (`APPROVED`) → Ngày (`coreAttendanceDayLock` & `coreScheduleDayLock`) → Tuần (`coreSchedVersion`) → Tháng (`corePayrollPeriod` + `trCorePayrollFinalPeriod`).
- **Chống ghi đè khi sync lại:** `ingest/mitaco/syncEmployeePayroll.py` bỏ qua hoàn toàn mọi ngày `LOCKED` và mọi khóa `(employeeId, attendanceDate, shiftCode)` đang `APPROVED`.
- **Mã hóa & CSRF:** PIN băm `scrypt`; cookie phiên `pmk_session` ký HMAC-SHA256 (`HttpOnly; SameSite=Lax`, hạn 12 giờ); mọi `POST` đều bắt buộc CSRF token + kiểm tra `Origin`.
- **Áp migration an toàn (local PG 18.6):**
  ```bash
  psql "postgresql://127.0.0.1:5436/pmk_hr_local" -v ON_ERROR_STOP=1 -f db/migrations/035_employee_portal_auth_and_my_view.sql
  psql "postgresql://127.0.0.1:5436/pmk_hr_local" -v ON_ERROR_STOP=1 -f db/migrations/036_attendance_day_lock.sql
  psql "postgresql://127.0.0.1:5436/pmk_hr_local" -v ON_ERROR_STOP=1 -f db/migrations/037_monthly_finalization_and_corrections.sql
  ```

---

## 7. Hướng nâng cấp tiếp theo (Backlog tùy chọn)

1. **Test E2E thực tế:** Cấp 1 tài khoản `EMPLOYEE` trên `/aliases` → đăng nhập `/login` → kiểm tra `/my` (375px), khóa ngày ở `/duyet-cong/so-bo`, gửi `Correction Request` ở `/chot-cong`.
2. **Parity View 3 tầng:** Thêm `hr."vwAttendancePipelineParity"` đối soát `MITA ↔ Pre-Review ↔ Reviewed ↔ Final + ΔCorrection`.
3. **Tự động hóa Thứ Ba:** Script nhắc/khóa lịch sáng Thứ Ba + `coreSchedChangeRequest` sau khi khóa.
4. **Production Readiness:** Tách role `OPS_SCHEDULER` riêng + bật xác thực chữ ký **Google IAP JWT** trên Cloud Run.

---

## 8. Lịch sử commit liên quan gần nhất

- `23a23f6` — Persist last-used `Chọn cột hiển thị` selection (cookie + `localStorage`).
- `d768059` + `ea33a00` — Dual login (`PIN` + `Google Email`), `/my` mobile-first portal, migration `035`.
- `4bbf8de` — Nút **`🔑 TK`** cấp/reset PIN & liên kết Gmail ngay trên `/aliases` (`Danh Sách NV`).
- `ec8e586` — `coreAttendanceDayLock` + trigger + chặn `syncDaemon` ghi đè, migration `036`.
- `1f8bd83` — Chốt tháng `/chot-cong` (`VERIFY`/`LOCK` SHA-256/`REOPEN`) + `Correction Request` (`Δ` kỳ sau), migration `037`.
