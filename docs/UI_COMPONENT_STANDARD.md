# PMK HR Portal — World-Class Menu, Filter & Grid Standard

Single source of truth for **every** navigation menu, filter bar, dropdown, and data grid across `hrPortal`.

## 1. Strict Security & CSP Rules (Non-Negotiable)
- `script-src 'self'`, `style-src 'self'` — **0 inline `style=` attributes, 0 inline `<script>`, 0 `eval`**.
- Server-side SQL filters/sorts MUST use an explicit column allowlist (e.g., `_PRELIM_COL_KEYS` in `app/db.py`).

## 2. Navigation & Cascading Menus (`base.html` + `nav.js` + `portal.css`)
- **Layering (`z-index`):** `.app-header` (`120`) < `.nav-menu` (`130`) < `.nav-submenu` (`140`) < Excel filter popups (`200`). Menus never clip under sticky grid headers (`4/5/12`).
- **Behavior:** Hover + click accessible, `Esc` and click-outside close, single active group highlight, rounded `10px` surface with crisp `#cbd5e1` border and elevation shadow.

## 3. Filter Bars & `<select>` Dropdowns (All Pages)
- Uniform **`30px` height**, **`7px` border-radius**, `#cbd5e1` border, `#94a3b8` hover, `#0f766e` focus ring across `.filter-bar`, `.pr-toolbar`, and `.lich-inline-select`.
- Shared styling applies automatically to every `select`, `input[type="text|search|date|number"]`, and submit button inside `.filter-bar` / `.pr-toolbar`.

## 4. Data Grids & Column Filter Popups (`hr-grid.js` + `.hr-grid-table`)
- **Single-row sticky `<thead>`** (`border-collapse: separate; border-spacing: 0;`) — never add a second filter row inside `<thead>`.
- **Frozen left columns (`.is-frozen`, `.is-frozen-edge`):** Opaque row-matched background (`#f1f5f9` header, `#fffbeb` attention, `#f0fdf4` approved, `#eef2ff` unscheduled), higher `z-index` on header corners (`12`) than scrolling headers (`4`).
- **Smart Sort (`↑ / ↓ / ⇅`):** Numbers/minutes/`%`, dates (`YYYY-MM-DD`, `DD/MM`), and diacritic-insensitive Vietnamese text.
- **Compact `▾` Filter Button → Viewport-Clamped `position: fixed; z-index: 200` Popup:**
  - Auto-clamped inside `[8px, innerWidth - width - 8px]` and `[8px, innerHeight - height - 8px]` — never clipped by `overflow` containers.
  - Auto-focused diacritic-insensitive Vietnamese search (`🔍 Tìm nhanh giá trị…`).
  - Multi-select distinct checkbox list including **`(Trống)`**, live `X đã chọn` badge, **`Chọn tất cả (đang hiện)`**, **`Bỏ chọn`**, **`Xoá lọc cột`**, **`✓ Áp dụng`**, **`✕`**, `Esc`, and click-outside close.
  - Solid teal `#0f766e` indicator on the `▾` button when a filter is active.
- **Coverage Rule:** Runs automatically on all standard `<table>` elements (including **0–1 row tables** and **HTMX-swapped partials** via `htmx:afterSwap`). Opt out only with:
  - `data-grid="server"` (Prelim Review SQL-backed sort/multi-select)
  - `data-grid="off"` or specialized classes (`.lich-matrix`, `.treegrid`, `.nested-grid`, `.matrix-table`).

## 5. Grouped Column Picker (Wide Tables — e.g. 32-col Prelim Review)
- Native `<details>` popover anchored right-aligned (`right: 0; max-width: calc(100vw - 24px)`) so it opens toward the left inside the viewport.
- Logical category groups with per-group `Tất cả · Bỏ`, one-click presets (`Mặc định`, `Soát giờ / Trễ`, `Tính công`, `Tất cả 32`, `Bỏ chọn`), live diacritic-insensitive search, live selected counter, and `Esc` close.

## 6. Floating Cards, Popups & Icon Buttons (e.g. `/lich` Hover Card)
- **100% Viewport Fit:** Place smartly (**below → above → right/left → clamp `10px`** inside viewport), re-run `positionCard()` inside `requestAnimationFrame` after HTML render, and set `max-height: calc(100vh - 20px); max-width: calc(100vw - 20px); overflow-y: auto;`.
- **No Nested Floating Sub-Tooltips:** Do not put native/custom `title=` tooltips on tiles inside a floating card (they blanket the card header/KPIs). Use an inline live detail box instead.
- **Pin / Unpin Persistence (ALL Floating Cards & Edit Modals):** Every floating card or edit popup MUST include a square `26×26px` pin/unpin button immediately left of `✕` that toggles unmistakably (**`📍`** unpinned / **`📌`** pinned + `--ui-active-*` orange highlight) and persists in `localStorage`. Pinned popups MUST stay open across `pointerleave`, outside clicks, and `dragstart` (with non-blocking backdrop `pointer-events: none;` on modal backdrops so the table behind remains usable) and close ONLY via unpin, **`✕`**, or **`Esc`**.
- **Drag Anywhere:** Bind `pointermove` / `pointerup` on **`window`** (not just the card element), allow dragging from anywhere on the card except `button, a, input, select`, and clamp inside `[8px, viewport - size - 8px]`.
- **Square Icon Buttons:** Always enforce `flex: 0 0 26px; width: 26px; height: 26px; min-width: 26px; min-height: 26px; aspect-ratio: 1 / 1;` so icons never stretch into tall ovals.
- **`[hidden]` with `display: flex`:** Any flex element toggled with the HTML `hidden` attribute MUST declare `.class[hidden] { display: none !important; }` in CSS.

## 7. Canonical Selected / Active Highlight Standard (`:root --ui-active-*`)
- **Single Source of Truth (Phương án 1 — PMK Orange):** Every selected/active item across the entire app uses `--ui-active-bg` (`linear-gradient(135deg, #f97316 0%, #ea580c 100%)`), `--ui-active-solid` (`#ea580c`), `--ui-active-border` (`#c2410c`), `--ui-active-text` (`#ffffff`), and `--ui-active-shadow` defined in `:root` in `app/static/portal.css`.
- **Automatic Inheritance for Future Components:** Any new tab, pill, button, link, or option automatically picks up the unified highlight by using standard HTML/ARIA semantics (`role="tab" aria-selected="true"`, `role="option" aria-selected="true"`, `aria-current="page"`, `data-ui-active="true"`, or class `.ui-active`). Never hardcode ad-hoc active colors (`#0f172a`, `#065f46`, `#f59e0b`).
- **Status Colors Stay Distinct:** Informational badges (`Đã duyệt`, `Nháp`, `Hôm nay`, `Đã có lịch`) MUST NOT use `--ui-active-*` so users never confuse status with selection.

## 8. Seamless In-Place Refresh Standard (Zero Full-Page Flicker)
- **Navigation Links:** On interactive workspace views (`/lich`), all in-page navigation links (`.lich-seg-btn`, `.lich-branch-btn`, `.lich-wk-arrow`, `.lich-cal-br-btn`, `.lich-wk-pill`, `.lich-cal-qbtn`, and any future link marked **`data-seamless-link`**) swap DOM in place via `fetch()` + `DOMParser` without reloading the browser tab.
- **Action Forms:** All day/row action forms (e.g. `form.lich-lock-form`, `day-run-so-bo`, and any future form marked **`data-seamless="true"`**) MUST submit via `fetch()` + `DOMParser` swap of `<main>`, restoring `window.scrollX/Y`, re-running `htmx.process()`, re-initializing DnD, and refreshing any active Jump Session bar.
- **Day Action Parity:** On `/lich`, both **`▶` (Run Sơ bộ)** and **`🔒/🔓` (Khóa)** MUST share the exact same guard rules (`d < today_vn` and payroll month not `LOCKED`) on both UI (`disabled` + `.is-disabled`) and backend endpoints.
