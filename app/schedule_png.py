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


def render_schedule_png(matrix: dict[str, Any]) -> bytes:
    """Render an ultra-HD 3240px-wide (3x retina, 300 DPI) lossless PNG with BOLD Vietnamese text.

    Designed to survive Zalo/chat JPEG recompression with razor-sharp legibility and ZERO clipped text.
    Privacy: shows ONLY approved nicknames (+ optional display suffix), NO employee codes or full names.
    """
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
    draw.rounded_rectangle((pad, y, width - pad, y + header_h - 22), radius=26, fill="#0f172a")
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

    # Table header (dark slate-900 band matching live /lich grid, amber underline on T7/CN)
    draw.rectangle((pad, y, pad + shift_col_w, y + thead_h), fill="#0f172a", outline="#334155", width=3)
    draw.text((pad + 24, y + 46), _nfc("Ca / Giờ"), fill="#ffffff", font=f_hdr)
    for i, d in enumerate(days):
        x = pad + shift_col_w + i * day_col_w
        is_wknd = i >= 5
        is_locked = d in day_locks
        hdr_fill = "#312e81" if is_locked else ("#1e293b" if is_wknd else "#0f172a")
        draw.rectangle((x, y, x + day_col_w, y + thead_h), fill=hdr_fill, outline="#334155", width=3)
        if is_locked:
            draw.rectangle((x, y + thead_h - 10, x + day_col_w, y + thead_h), fill="#818cf8")
        elif is_wknd:
            draw.rectangle((x, y + thead_h - 10, x + day_col_w, y + thead_h), fill="#f59e0b")
        lbl = f"{_DOW_VI[i]} [KHÓA]" if is_locked else _DOW_VI[i]
        draw.text((x + 28, y + 16), _nfc(lbl), fill="#ffffff", font=f_hdr)
        draw.text((x + 28, y + 82), _nfc(d.strftime("%d/%m")), fill="#e2e8f0", font=f_hdr_dt)
    y += thead_h

    # Body rows (zebra striping, weekend tint, crisp borders, bold black text, ZERO clipping)
    for r_idx, row in enumerate(wrapped_rows):
        s = row["shift"]
        rh = int(row["row_h"])
        is_even = (r_idx % 2 == 1)
        is_added_row = bool(s.get("isAddedRow"))
        hdr_bg = "#dbeafe" if is_added_row else ("#cbd5e1" if is_even else "#e2e8f0")

        draw.rectangle((pad, y, pad + shift_col_w, y + rh), fill=hdr_bg, outline="#475569", width=3)
        if is_added_row:
            draw.rectangle((pad, y, pad + 14, y + rh), fill="#1d4ed8")
        sy = y + cell_pad_y
        for line in row["sc_lines"]:
            draw.text((pad + 24, sy), line, fill="#000000", font=f_shift)
            sy += line_h_shift
        draw.text((pad + 24, sy + 4), _nfc(f"{s['startLocal']}–{s['endLocal']}"), fill="#0f172a", font=f_shift_tm)

        for i, chips in enumerate(row["day_chips"]):
            x = pad + shift_col_w + i * day_col_w
            is_wknd = i >= 5
            if is_added_row:
                cell_bg = "#eff6ff"
            elif is_wknd:
                cell_bg = "#fef3c7" if is_even else "#fffbeb"
            else:
                cell_bg = "#f1f5f9" if is_even else "#ffffff"
            draw.rectangle((x, y, x + day_col_w, y + rh), fill=cell_bg, outline="#64748b", width=3)
            cy = y + cell_pad_y
            for chip in chips:
                ch = int(chip["height"])
                if chip["suffix"]:
                    fill, border, fg = "#ff8c00", "#7c2d12", "#000000"
                elif chip["wasAdded"]:
                    fill, border, fg = "#bbf7d0", "#14532d", "#000000"
                elif chip["wasReassigned"]:
                    fill, border, fg = "#e2e8f0", "#334155", "#000000"
                else:
                    fill, border, fg = "#ffffff", "#475569", "#000000"

                draw.rounded_rectangle(
                    (x + 12, cy, x + day_col_w - 12, cy + ch),
                    radius=14,
                    fill=fill,
                    outline=border,
                    width=3,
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
