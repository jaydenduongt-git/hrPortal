"""Server-side ultra-HD 3x retina (3240px, 300 DPI) PNG renderer for /lich schedule matrix."""
from __future__ import annotations

import datetime
import io
import os
import unicodedata
from typing import Any

from PIL import Image, ImageDraw, ImageFont

_REGULAR_FONT_CANDIDATES = (
    os.environ.get("LICH_PNG_FONT_PATH", "").strip(),
    "/System/Library/Fonts/Supplemental/Tahoma.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

_BOLD_FONT_CANDIDATES = (
    os.environ.get("LICH_PNG_BOLD_FONT_PATH", "").strip(),
    "/System/Library/Fonts/Supplemental/Tahoma Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    *_REGULAR_FONT_CANDIDATES,
)

_DOW_VI = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _BOLD_FONT_CANDIDATES if bold else _REGULAR_FONT_CANDIDATES
    for path in candidates:
        if path and os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _nfc(val: object) -> str:
    return unicodedata.normalize("NFC", str(val or ""))


def _wrap_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_w: int,
) -> list[str]:
    """Word-wrap text cleanly so ZERO characters are ever cut or replaced with ellipses."""
    raw = text.strip()
    if not raw:
        return [""]
    if draw.textlength(raw, font=font) <= max_w:
        return [raw]

    words = raw.split(" ")
    lines: list[str] = []
    cur = ""
    for word in words:
        cand = f"{cur} {word}".strip() if cur else word
        if draw.textlength(cand, font=font) <= max_w:
            cur = cand
            continue
        if cur:
            lines.append(cur)
            cur = ""
        if draw.textlength(word, font=font) <= max_w:
            cur = word
        else:
            chunk = ""
            for ch in word:
                if chunk and draw.textlength(chunk + ch, font=font) > max_w:
                    lines.append(chunk)
                    chunk = ch
                else:
                    chunk += ch
            cur = chunk
    if cur:
        lines.append(cur)
    return lines or [raw]


def _render_unified_schedule_png(matrix: dict[str, Any]) -> bytes:
    """Render unified multi-branch Bán Hàng matrix (CN1..CN4 in one 3x retina PNG)."""
    week_start = matrix.get("activeWeek") or datetime.date(2026, 12, 28)
    days: list[datetime.date] = list(matrix.get("days") or [])
    sections: list[dict[str, Any]] = list(matrix.get("sections") or [])
    cells: dict[tuple[str, str, datetime.date], list[dict[str, Any]]] = dict(matrix.get("cells") or {})
    group_label = _nfc(matrix.get("activeGroupLabel") or "Bán Hàng").upper()

    width = 3240
    pad = 48
    shift_col_w = 500
    day_col_w = (width - 2 * pad - shift_col_w) // max(len(days), 1)
    cell_pad_x = 18
    cell_pad_y = 14
    line_gap = 8
    chip_pad_x = 12
    chip_pad_y = 8
    chip_gap_y = 8

    f_title = _load_font(68, bold=True)
    f_sub = _load_font(36, bold=True)
    f_hdr = _load_font(40, bold=True)
    f_sec = _load_font(36, bold=True)
    f_shift = _load_font(34, bold=True)
    f_time = _load_font(28, bold=True)
    f_chip = _load_font(32, bold=True)
    f_leg = _load_font(30, bold=True)

    probe = ImageDraw.Draw(Image.new("RGB", (1, 1), "#ffffff"))
    max_text_w = day_col_w - 2 * cell_pad_x - 2 * chip_pad_x - 4
    line_h = 40
    sec_h = 74

    rendered_blocks: list[dict[str, Any]] = []
    for sec in sections:
        bc = str(sec["branchCode"])
        sec_locks = sec.get("dayLocks") or {}
        sec_rows: list[dict[str, Any]] = []
        for s in sec.get("shifts") or []:
            sc = str(s["shiftCode"])
            wrapped_days: list[list[dict[str, Any]]] = []
            max_day_h = 84
            for d in days:
                items = cells.get((bc, sc, d), [])
                day_chips: list[dict[str, Any]] = []
                cur_h = cell_pad_y
                for item in items:
                    lbl = _nfc(item.get("cellLabel") or item.get("employeeNickName") or "")
                    if item.get("origin") == "COVER":
                        lbl = f"{lbl} [Hỗ trợ]"
                    lines = _wrap_lines(probe, lbl, f_chip, max_text_w)
                    ch = len(lines) * line_h + 2 * chip_pad_y
                    day_chips.append({"lines": lines, "h": ch, "item": item})
                    cur_h += ch + chip_gap_y
                cur_h += cell_pad_y
                max_day_h = max(max_day_h, cur_h)
                wrapped_days.append(day_chips)
            sec_rows.append({"shift": s, "days": wrapped_days, "row_h": max_day_h})
        rendered_blocks.append({"sec": sec, "locks": sec_locks, "rows": sec_rows})

    header_h = 224
    thead_h = 128
    legend_h = 112
    body_h = sum(sec_h + sum(r["row_h"] for r in b["rows"]) for b in rendered_blocks) or 180
    height = pad + header_h + thead_h + body_h + legend_h + pad

    img = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(img)

    y = pad
    draw.rounded_rectangle((pad, y, width - pad, y + header_h - 20), radius=24, fill="#065f46")
    draw.rectangle((pad + 20, y + header_h - 30, width - pad - 20, y + header_h - 24), fill="#d97706")
    draw.text((pad + 48, y + 36), _nfc(f"LỊCH XOAY CA · {group_label} · CN1–CN4"), fill="#fffbeb", font=f_title)
    now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).strftime("%d/%m/%Y %H:%M")
    week_end = days[-1].strftime("%d/%m") if days else week_start.strftime("%d/%m")
    week_num = week_start.isocalendar()[1]
    draw.text(
        (pad + 48, y + 136),
        _nfc(f"Tuần {week_num}: {week_start.strftime('%d/%m/%Y')} – {week_end}  ·  Sắp xếp Ca tăng dần  ·  Xuất lúc {now_vn}"),
        fill="#fde68a",
        font=f_sub,
    )
    y += header_h

    draw.rectangle((pad, y, pad + shift_col_w, y + thead_h), fill="#e0f2fe", outline="#38bdf8", width=2)
    draw.text((pad + shift_col_w // 2, y + thead_h // 2), _nfc("Ca ↑"), fill="#0c4a6e", font=f_hdr, anchor="mm")
    for i, d in enumerate(days):
        x = pad + shift_col_w + i * day_col_w
        is_wknd = i >= 5
        draw.rectangle((x, y, x + day_col_w, y + thead_h), fill="#e0f2fe" if is_wknd else "#f0f9ff", outline="#38bdf8", width=2)
        if is_wknd:
            draw.rectangle((x, y + thead_h - 5, x + day_col_w, y + thead_h), fill="#0284c7")
        draw.text((x + day_col_w // 2, y + 36), _nfc(_DOW_VI[i]), fill="#0c4a6e", font=f_hdr, anchor="mm")
        draw.text((x + day_col_w // 2, y + 90), _nfc(d.strftime("%d/%m/%Y")), fill="#0369a1", font=f_time, anchor="mm")
    y += thead_h

    for blk in rendered_blocks:
        sec = blk["sec"]
        sec_locks = blk["locks"]
        draw.rectangle((pad, y, width - pad, y + sec_h), fill="#e0f2fe", outline="#7dd3fc", width=2)
        draw.text((pad + 24, y + 18), _nfc(sec["branchLabel"]), fill="#0c4a6e", font=f_sec)
        for i, d in enumerate(days):
            if d in sec_locks:
                lx = pad + shift_col_w + i * day_col_w
                draw.rectangle((lx, y, lx + day_col_w, y + sec_h), fill="#fee2e2", outline="#dc2626", width=2)
                draw.text((lx + day_col_w // 2, y + sec_h // 2), _nfc("[KHÓA]"), fill="#b91c1c", font=f_time, anchor="mm")
        y += sec_h

        for r_idx, row in enumerate(blk["rows"]):
            s = row["shift"]
            rh = row["row_h"]
            bg_row = "#fcfcfa" if r_idx % 2 == 1 else "#ffffff"
            draw.rectangle((pad, y, pad + shift_col_w, y + rh), fill=bg_row, outline="#bae6fd", width=2)
            draw.text((pad + 20, y + 14), _nfc(s["shiftCode"]), fill="#0f172a", font=f_shift)
            draw.text((pad + 20, y + 58), _nfc(f"{s['startLocal']}–{s['endLocal']}"), fill="#334155", font=f_time)
            for i, d in enumerate(days):
                x = pad + shift_col_w + i * day_col_w
                is_locked = d in sec_locks
                is_wknd = i >= 5
                c_bg = "#fef2f2" if is_locked else ("#f8fafc" if is_wknd else bg_row)
                draw.rectangle((x, y, x + day_col_w, y + rh), fill=c_bg, outline="#bae6fd", width=2)
                cy = y + cell_pad_y
                for chip in row["days"][i]:
                    item = chip["item"]
                    has_suf = bool(item.get("hasCellSuffix"))
                    is_cover = item.get("origin") == "COVER"
                    if has_suf:
                        c_fill, c_out = "#ffedd5", "#c2410c"
                    elif is_cover:
                        c_fill, c_out = "#e0f2fe", "#0369a1"
                    else:
                        c_fill, c_out = "#ffffff", "#7dd3fc"
                    draw.rounded_rectangle(
                        (x + cell_pad_x, cy, x + day_col_w - cell_pad_x, cy + chip["h"]),
                        radius=10,
                        fill=c_fill,
                        outline=c_out,
                        width=2,
                    )
                    ty = cy + chip_pad_y
                    for line in chip["lines"]:
                        draw.text((x + cell_pad_x + chip_pad_x, ty), line, fill="#0f172a", font=f_chip)
                        ty += line_h
                    cy += chip["h"] + chip_gap_y
            y += rh

    draw.text(
        (pad + 12, y + 32),
        _nfc("Chú giải:   Cam = Ghi chú (TC)   ·   Xanh dương = Hỗ trợ chéo CN   ·   Đỏ nhạt = Ngày đã khóa"),
        fill="#334155",
        font=f_leg,
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=3, dpi=(300, 300))
    return buf.getvalue()


def render_schedule_png(matrix: dict[str, Any]) -> bytes:
    """Render an ultra-HD 3240px-wide (3x retina, 300 DPI) lossless PNG with BOLD Vietnamese text.

    Designed to survive Zalo/chat JPEG recompression with razor-sharp legibility and ZERO clipped text.
    Privacy: shows ONLY approved nicknames (+ optional display suffix), NO employee codes or full names.
    """
    if matrix.get("isUnified"):
        return _render_unified_schedule_png(matrix)
    branch = _nfc(matrix.get("activeBranch") or "CN1")
    week_start = matrix.get("activeWeek") or datetime.date(2026, 12, 28)
    status = _nfc(matrix.get("activeVersionStatus") or "DRAFT")
    days: list[datetime.date] = list(matrix.get("days") or [])
    day_locks: dict[datetime.date, Any] = dict(matrix.get("dayLocks") or {})
    shifts: list[dict[str, Any]] = list(matrix.get("shifts") or [])
    cells: dict[tuple[str, datetime.date], list[dict[str, Any]]] = dict(matrix.get("cells") or {})

    # 3x Ultra-HD canvas (3240px wide, 300 DPI, bold Tahoma/Arial strokes)
    width = 3240
    pad = 54
    shift_col_w = 500
    day_col_w = (width - pad * 2 - shift_col_w) // 7
    chip_inner_pad_x = 18
    chip_text_max_w = day_col_w - 24 - chip_inner_pad_x * 2
    shift_text_max_w = shift_col_w - 40

    f_title = _load_font(84, bold=True)
    f_sub = _load_font(44, bold=False)
    f_hdr = _load_font(52, bold=True)
    f_hdr_dt = _load_font(42, bold=True)
    f_shift = _load_font(40, bold=True)
    f_shift_tm = _load_font(36, bold=False)
    f_chip = _load_font(41, bold=True)
    f_tag = _load_font(36, bold=True)

    scratch = Image.new("RGB", (10, 10), "#ffffff")
    m_draw = ImageDraw.Draw(scratch)

    line_h_chip = 52
    chip_pad_y = 13
    chip_gap = 12
    cell_pad_y = 18
    line_h_shift = 52

    wrapped_rows: list[dict[str, Any]] = []
    for s in shifts:
        sc = _nfc(s["shiftCode"])
        sc_lines = _wrap_lines(m_draw, sc, f_shift, shift_text_max_w)
        shift_hdr_h = cell_pad_y * 2 + len(sc_lines) * line_h_shift + 48

        day_items_wrapped: list[list[dict[str, Any]]] = []
        max_day_h = shift_hdr_h
        for d in days:
            items = cells.get((str(s["shiftCode"]), d), [])
            wrapped_chips: list[dict[str, Any]] = []
            col_h = cell_pad_y * 2
            for c in items:
                nick = _nfc(c.get("employeeNickName") or c.get("displayName") or "")
                suffix = _nfc(c.get("cellSuffix") or "").strip()
                label = f"{nick} {suffix}".strip() if suffix else nick
                lines = _wrap_lines(m_draw, label, f_chip, chip_text_max_w)
                ch = chip_pad_y * 2 + len(lines) * line_h_chip
                wrapped_chips.append(
                    {
                        "lines": lines,
                        "height": ch,
                        "suffix": suffix,
                        "wasAdded": bool(c.get("wasAdded")),
                        "wasReassigned": bool(c.get("wasReassigned")),
                    }
                )
                col_h += ch + chip_gap
            if wrapped_chips:
                col_h -= chip_gap
            day_items_wrapped.append(wrapped_chips)
            if col_h > max_day_h:
                max_day_h = col_h

        wrapped_rows.append(
            {
                "shift": s,
                "sc_lines": sc_lines,
                "day_chips": day_items_wrapped,
                "row_h": max(136, max_day_h),
            }
        )

    header_h = 264
    draft_h = 88 if status == "DRAFT" else 0
    thead_h = 152
    legend_h = 132
    body_h = sum(r["row_h"] for r in wrapped_rows) if wrapped_rows else 180
    height = pad + header_h + draft_h + thead_h + body_h + legend_h + pad

    img = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(img)

    y = pad
    # Title bar
    group_label = _nfc(matrix.get("activeGroupLabel") or "Kho Hàng").upper()
    draw.rounded_rectangle((pad, y, width - pad, y + header_h - 22), radius=26, fill="#065f46")
    draw.rectangle((pad + 20, y + header_h - 32, width - pad - 20, y + header_h - 26), fill="#d97706")
    draw.text((pad + 50, y + 38), _nfc(f"LỊCH XOAY CA · {group_label} · {branch}"), fill="#ffffff", font=f_title)
    now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).strftime("%d/%m/%Y %H:%M")
    week_end = days[-1].strftime("%d/%m") if days else week_start.strftime("%d/%m")
    week_num = week_start.isocalendar()[1]
    draw.text(
        (pad + 50, y + 148),
        _nfc(f"Tuần {week_num}: {week_start.strftime('%d/%m/%Y')} – {week_end}  ·  Xuất lúc {now_vn} (GMT+7)"),
        fill="#e2e8f0",
        font=f_sub,
    )
    y += header_h

    if status == "DRAFT":
        draw.rounded_rectangle((pad, y, width - pad, y + draft_h - 16), radius=14, fill="#fee2e2", outline="#b91c1c", width=4)
        draw.text((pad + 40, y + 14), _nfc("BẢN NHÁP (DRAFT) — Vui lòng kiểm tra trước khi áp dụng chính thức"), fill="#7f1d1d", font=f_tag)
        y += draft_h

    # Table header (true live light sea-blue grid palette, centered, full dd/mm/yyyy)
    draw.rectangle((pad, y, pad + shift_col_w, y + thead_h), fill="#e0f2fe", outline="#38bdf8", width=2)
    draw.text((pad + shift_col_w // 2, y + thead_h // 2), _nfc("Ca ↑"), fill="#0c4a6e", font=f_hdr, anchor="mm")
    for i, d in enumerate(days):
        x = pad + shift_col_w + i * day_col_w
        is_wknd = i >= 5
        is_locked = d in day_locks
        hdr_fill = "#fee2e2" if is_locked else ("#e0f2fe" if is_wknd else "#f0f9ff")
        hdr_out = "#dc2626" if is_locked else "#38bdf8"
        hdr_fg = "#b91c1c" if is_locked else "#0c4a6e"
        draw.rectangle((x, y, x + day_col_w, y + thead_h), fill=hdr_fill, outline=hdr_out, width=2)
        if is_locked:
            draw.rectangle((x, y + thead_h - 6, x + day_col_w, y + thead_h), fill="#dc2626")
        elif is_wknd:
            draw.rectangle((x, y + thead_h - 5, x + day_col_w, y + thead_h), fill="#0284c7")
        lbl = f"{_DOW_VI[i]} [KHÓA]" if is_locked else _DOW_VI[i]
        draw.text((x + day_col_w // 2, y + 36), _nfc(lbl), fill=hdr_fg, font=f_hdr, anchor="mm")
        draw.text((x + day_col_w // 2, y + 92), _nfc(d.strftime("%d/%m/%Y")), fill="#b91c1c" if is_locked else "#0369a1", font=f_hdr_dt, anchor="mm")
    y += thead_h

    # Body rows (crisp light sea-blue gridlines #bae6fd matching live /lich grid)
    for r_idx, row in enumerate(wrapped_rows):
        s = row["shift"]
        rh = int(row["row_h"])
        is_even = (r_idx % 2 == 1)
        is_added_row = bool(s.get("isAddedRow"))
        hdr_bg = "#e0f2fe" if is_added_row else ("#f0f9ff" if is_even else "#ffffff")

        draw.rectangle((pad, y, pad + shift_col_w, y + rh), fill=hdr_bg, outline="#bae6fd", width=2)
        if is_added_row:
            draw.rectangle((pad, y, pad + 10, y + rh), fill="#0369a1")
        sy = y + cell_pad_y
        for line in row["sc_lines"]:
            draw.text((pad + 24, sy), line, fill="#0f172a", font=f_shift)
            sy += line_h_shift
        draw.text((pad + 24, sy + 4), _nfc(f"{s['startLocal']}–{s['endLocal']}"), fill="#334155", font=f_shift_tm)

        for i, chips in enumerate(row["day_chips"]):
            x = pad + shift_col_w + i * day_col_w
            is_wknd = i >= 5
            is_locked = days[i] in day_locks
            if is_locked:
                cell_bg = "#fef2f2"
            elif is_added_row:
                cell_bg = "#f0f9ff"
            elif is_wknd:
                cell_bg = "#f8fafc"
            else:
                cell_bg = "#fcfcfa" if is_even else "#ffffff"
            draw.rectangle((x, y, x + day_col_w, y + rh), fill=cell_bg, outline="#bae6fd", width=2)
            cy = y + cell_pad_y
            for chip in chips:
                ch = int(chip["height"])
                if chip["suffix"]:
                    fill, border, fg = "#ffedd5", "#c2410c", "#0f172a"
                elif chip["wasAdded"]:
                    fill, border, fg = "#dcfce7", "#15803d", "#0f172a"
                elif chip["wasReassigned"]:
                    fill, border, fg = "#e2e8f0", "#475569", "#0f172a"
                else:
                    fill, border, fg = "#ffffff", "#7dd3fc", "#0f172a"

                draw.rounded_rectangle(
                    (x + 12, cy, x + day_col_w - 12, cy + ch),
                    radius=14,
                    fill=fill,
                    outline=border,
                    width=2,
                )
                ty = cy + chip_pad_y
                for line in chip["lines"]:
                    draw.text((x + 12 + chip_inner_pad_x, ty), line, fill=fg, font=f_chip)
                    ty += line_h_chip
                cy += ch + chip_gap
        y += rh

    # Legend bar
    y += 26
    draw.rounded_rectangle((pad, y, width - pad, y + 96), radius=18, fill="#f1f5f9", outline="#64748b", width=3)
    lx = pad + 38
    items_leg = (
        ("#ff8c00", "#7c2d12", "Ghi chú cuối (vd: TC)"),
        ("#bbf7d0", "#14532d", "Mới thêm (+NV)"),
        ("#e2e8f0", "#334155", "Đã đổi người"),
        ("#dbeafe", "#1d4ed8", "Hàng ca thêm"),
    )
    for bg, bd, txt in items_leg:
        draw.rounded_rectangle((lx, y + 23, lx + 50, y + 73), radius=8, fill=bg, outline=bd, width=4)
        draw.text((lx + 68, y + 25), _nfc(txt), fill="#000000", font=f_tag)
        lx += int(draw.textlength(_nfc(txt), font=f_tag)) + 146

    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=3, dpi=(300, 300))
    return buf.getvalue()
