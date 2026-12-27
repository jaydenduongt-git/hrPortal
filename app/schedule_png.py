"""Server-side ultra-sharp 2x retina PNG renderer for /lich schedule matrix (zero external CDN, strict CSP)."""
from __future__ import annotations

import datetime
import io
import os
import unicodedata
from typing import Any

from PIL import Image, ImageDraw, ImageFont

_FONT_CANDIDATES = (
    os.environ.get("LICH_PNG_FONT_PATH", "").strip(),
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

_DOW_VI = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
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
        # Handle single token wider than max_w (e.g. long shiftCode with underscores)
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
    """Render a super-sharp 2160px-wide (2x retina) lossless PNG with ZERO clipped text.

    Privacy: shows ONLY approved nicknames (+ optional display suffix), NO employee codes or full names.
    """
    branch = _nfc(matrix.get("activeBranch") or "CN1")
    week_start = matrix.get("activeWeek") or datetime.date(2026, 12, 28)
    status = _nfc(matrix.get("activeVersionStatus") or "DRAFT")
    days: list[datetime.date] = list(matrix.get("days") or [])
    shifts: list[dict[str, Any]] = list(matrix.get("shifts") or [])
    cells: dict[tuple[str, datetime.date], list[dict[str, Any]]] = dict(matrix.get("cells") or {})

    # 2x Retina canvas (2160px wide = crisp text even when zoomed on phones & Zalo)
    width = 2160
    pad = 40
    shift_col_w = 340
    day_col_w = (width - pad * 2 - shift_col_w) // 7
    chip_inner_pad_x = 12
    chip_text_max_w = day_col_w - 16 - chip_inner_pad_x * 2
    shift_text_max_w = shift_col_w - 28

    f_title = _load_font(56)
    f_sub = _load_font(32)
    f_hdr = _load_font(36)
    f_hdr_dt = _load_font(28)
    f_shift = _load_font(27)
    f_shift_tm = _load_font(24)
    f_chip = _load_font(28)
    f_tag = _load_font(24)

    # Scratch draw context for exact pixel measurement
    scratch = Image.new("RGB", (10, 10), "#ffffff")
    m_draw = ImageDraw.Draw(scratch)

    line_h_chip = 34
    chip_pad_y = 9
    chip_gap = 8
    cell_pad_y = 14
    line_h_shift = 34

    # Pre-wrap every shift header & cell chip so nothing is ever cut off
    wrapped_rows: list[dict[str, Any]] = []
    for s in shifts:
        sc = _nfc(s["shiftCode"])
        sc_lines = _wrap_lines(m_draw, sc, f_shift, shift_text_max_w)
        shift_hdr_h = cell_pad_y * 2 + len(sc_lines) * line_h_shift + 32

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
                "row_h": max(92, max_day_h),
            }
        )

    header_h = 188
    draft_h = 62 if status == "DRAFT" else 0
    thead_h = 104
    legend_h = 92
    body_h = sum(r["row_h"] for r in wrapped_rows) if wrapped_rows else 120
    height = pad + header_h + draft_h + thead_h + body_h + legend_h + pad

    img = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(img)

    y = pad
    # Title bar
    draw.rounded_rectangle((pad, y, width - pad, y + header_h - 16), radius=20, fill="#0f172a")
    draw.text((pad + 36, y + 28), _nfc(f"LỊCH XOAY CA · {branch}"), fill="#ffffff", font=f_title)
    now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).strftime("%d/%m/%Y %H:%M")
    week_end = days[-1].strftime("%d/%m") if days else week_start.strftime("%d/%m")
    draw.text(
        (pad + 36, y + 104),
        _nfc(f"Tuần: {week_start.strftime('%d/%m/%Y')} – {week_end}  ·  Xuất lúc {now_vn} (GMT+7)"),
        fill="#cbd5e1",
        font=f_sub,
    )
    y += header_h

    if status == "DRAFT":
        draw.rounded_rectangle((pad, y, width - pad, y + draft_h - 12), radius=10, fill="#fee2e2", outline="#dc2626", width=3)
        draw.text((pad + 28, y + 11), _nfc("BẢN NHÁP (DRAFT) — Vui lòng kiểm tra trước khi áp dụng chính thức"), fill="#991b1b", font=f_tag)
        y += draft_h

    # Table header
    draw.rectangle((pad, y, pad + shift_col_w, y + thead_h), fill="#e2e8f0", outline="#94a3b8", width=2)
    draw.text((pad + 18, y + 32), _nfc("Ca / Khung giờ"), fill="#0f172a", font=f_hdr)
    for i, d in enumerate(days):
        x = pad + shift_col_w + i * day_col_w
        draw.rectangle((x, y, x + day_col_w, y + thead_h), fill="#e2e8f0", outline="#94a3b8", width=2)
        draw.text((x + 20, y + 12), _nfc(_DOW_VI[i]), fill="#0f172a", font=f_hdr)
        draw.text((x + 20, y + 56), _nfc(d.strftime("%d/%m")), fill="#334155", font=f_hdr_dt)
    y += thead_h

    # Body rows (ZERO clipping!)
    for row in wrapped_rows:
        s = row["shift"]
        rh = int(row["row_h"])
        is_added_row = bool(s.get("isAddedRow"))
        hdr_bg = "#dbeafe" if is_added_row else "#f8fafc"
        cell_bg = "#f0f9ff" if is_added_row else "#ffffff"

        draw.rectangle((pad, y, pad + shift_col_w, y + rh), fill=hdr_bg, outline="#94a3b8", width=2)
        if is_added_row:
            draw.rectangle((pad, y, pad + 8, y + rh), fill="#2563eb")
        sy = y + cell_pad_y
        for line in row["sc_lines"]:
            draw.text((pad + 16, sy), line, fill="#0f172a", font=f_shift)
            sy += line_h_shift
        draw.text((pad + 16, sy + 2), _nfc(f"{s['startLocal']}–{s['endLocal']}"), fill="#475569", font=f_shift_tm)

        for i, chips in enumerate(row["day_chips"]):
            x = pad + shift_col_w + i * day_col_w
            draw.rectangle((x, y, x + day_col_w, y + rh), fill=cell_bg, outline="#94a3b8", width=2)
            cy = y + cell_pad_y
            for chip in chips:
                ch = int(chip["height"])
                if chip["suffix"]:
                    fill, border, fg = "#ff8c00", "#9a3412", "#111827"
                elif chip["wasAdded"]:
                    fill, border, fg = "#d1fae5", "#166534", "#064e3b"
                elif chip["wasReassigned"]:
                    fill, border, fg = "#f1f5f9", "#475569", "#0f172a"
                else:
                    fill, border, fg = "#f8fafc", "#cbd5e1", "#0f172a"

                draw.rounded_rectangle(
                    (x + 8, cy, x + day_col_w - 8, cy + ch),
                    radius=10,
                    fill=fill,
                    outline=border,
                    width=2,
                )
                ty = cy + chip_pad_y
                for line in chip["lines"]:
                    draw.text((x + 8 + chip_inner_pad_x, ty), line, fill=fg, font=f_chip)
                    ty += line_h_chip
                cy += ch + chip_gap
        y += rh

    # Legend bar
    y += 18
    draw.rounded_rectangle((pad, y, width - pad, y + 66), radius=14, fill="#f8fafc", outline="#cbd5e1", width=2)
    lx = pad + 26
    items_leg = (
        ("#ff8c00", "#9a3412", "Ghi chú cuối (vd: TC)"),
        ("#d1fae5", "#166534", "Mới thêm (+NV)"),
        ("#f1f5f9", "#475569", "Đã đổi người"),
        ("#dbeafe", "#2563eb", "Hàng ca thêm"),
    )
    for bg, bd, txt in items_leg:
        draw.rounded_rectangle((lx, y + 16, lx + 34, y + 50), radius=6, fill=bg, outline=bd, width=3)
        draw.text((lx + 46, y + 19), _nfc(txt), fill="#1e293b", font=f_tag)
        lx += int(draw.textlength(_nfc(txt), font=f_tag)) + 98

    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()
