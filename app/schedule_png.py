"""Server-side Zalo-ready PNG renderer for /lich schedule matrix (zero external CDN, strict CSP)."""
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


def _truncate_px(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    ell = "…"
    out = text
    while out and draw.textlength(out + ell, font=font) > max_w:
        out = out[:-1]
    return (out + ell) if out else ell


def render_schedule_png(matrix: dict[str, Any]) -> bytes:
    """Render a crisp 1080px-wide mobile-readable PNG of the selected branch/week schedule.

    Privacy: shows ONLY approved nicknames (+ optional display suffix), NO employee codes or full names.
    """
    branch = _nfc(matrix.get("activeBranch") or "CN1")
    week_start = matrix.get("activeWeek") or datetime.date(2026, 12, 28)
    status = _nfc(matrix.get("activeVersionStatus") or "DRAFT")
    days: list[datetime.date] = list(matrix.get("days") or [])
    shifts: list[dict[str, Any]] = list(matrix.get("shifts") or [])
    cells: dict[tuple[str, datetime.date], list[dict[str, Any]]] = dict(matrix.get("cells") or {})

    width = 1080
    pad = 24
    shift_col_w = 176
    day_col_w = (width - pad * 2 - shift_col_w) // 7

    f_title = _load_font(30)
    f_sub = _load_font(18)
    f_hdr = _load_font(19)
    f_shift = _load_font(15)
    f_chip = _load_font(15)
    f_tag = _load_font(13)

    # Measure row heights dynamically so every single shift fits cleanly without clipping
    chip_h = 26
    chip_gap = 4
    cell_pad_y = 8
    row_heights: list[int] = []
    for s in shifts:
        sc = str(s["shiftCode"])
        max_items = 1
        for d in days:
            cnt = len(cells.get((sc, d), []))
            if cnt > max_items:
                max_items = cnt
        h = max(56, max_items * (chip_h + chip_gap) + cell_pad_y * 2)
        row_heights.append(h)

    header_h = 112
    draft_h = 34 if status == "DRAFT" else 0
    thead_h = 56
    legend_h = 54
    body_h = sum(row_heights) if row_heights else 64
    height = pad + header_h + draft_h + thead_h + body_h + legend_h + pad

    # Cap total image height defensively to prevent memory abuse
    if height > 3800:
        height = 3800

    img = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(img)

    y = pad
    # Title bar
    draw.rounded_rectangle((pad, y, width - pad, y + header_h - 8), radius=12, fill="#0f172a")
    draw.text((pad + 20, y + 18), _nfc(f"LỊCH XOAY CA · {branch}"), fill="#ffffff", font=f_title)
    now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).strftime("%d/%m/%Y %H:%M")
    week_end = days[-1].strftime("%d/%m") if days else week_start.strftime("%d/%m")
    draw.text(
        (pad + 20, y + 60),
        _nfc(f"Tuần: {week_start.strftime('%d/%m/%Y')} – {week_end}  ·  Xuất lúc {now_vn} (GMT+7)"),
        fill="#cbd5e1",
        font=f_sub,
    )
    y += header_h

    if status == "DRAFT":
        draw.rectangle((pad, y, width - pad, y + draft_h - 6), fill="#fee2e2", outline="#dc2626", width=2)
        draw.text((pad + 16, y + 4), _nfc("BẢN NHÁP (DRAFT) — Vui lòng kiểm tra trước khi áp dụng chính thức"), fill="#991b1b", font=f_tag)
        y += draft_h

    # Table header
    draw.rectangle((pad, y, pad + shift_col_w, y + thead_h), fill="#e2e8f0", outline="#cbd5e1")
    draw.text((pad + 10, y + 17), _nfc("Ca / Giờ"), fill="#0f172a", font=f_hdr)
    for i, d in enumerate(days):
        x = pad + shift_col_w + i * day_col_w
        draw.rectangle((x, y, x + day_col_w, y + thead_h), fill="#e2e8f0", outline="#cbd5e1")
        lbl = f"{_DOW_VI[i]}"
        dt = d.strftime("%d/%m")
        draw.text((x + 12, y + 6), _nfc(lbl), fill="#0f172a", font=f_hdr)
        draw.text((x + 12, y + 30), _nfc(dt), fill="#334155", font=f_shift)
    y += thead_h

    # Body rows
    for idx, s in enumerate(shifts):
        if y + row_heights[idx] > height - legend_h - pad:
            break
        rh = row_heights[idx]
        sc = str(s["shiftCode"])
        is_added_row = bool(s.get("isAddedRow"))
        hdr_bg = "#dbeafe" if is_added_row else "#f8fafc"
        cell_bg = "#f0f9ff" if is_added_row else "#ffffff"

        draw.rectangle((pad, y, pad + shift_col_w, y + rh), fill=hdr_bg, outline="#cbd5e1")
        if is_added_row:
            draw.rectangle((pad, y, pad + 5, y + rh), fill="#2563eb")
        draw.text((pad + 10, y + 10), _truncate_px(draw, _nfc(sc), f_shift, shift_col_w - 18), fill="#0f172a", font=f_shift)
        draw.text((pad + 10, y + 30), _nfc(f"{s['startLocal']}–{s['endLocal']}"), fill="#475569", font=f_tag)

        for i, d in enumerate(days):
            x = pad + shift_col_w + i * day_col_w
            draw.rectangle((x, y, x + day_col_w, y + rh), fill=cell_bg, outline="#cbd5e1")
            items = cells.get((sc, d), [])
            cy = y + cell_pad_y
            for c in items:
                nick = _nfc(c.get("employeeNickName") or c.get("displayName") or "")
                suffix = _nfc(c.get("cellSuffix") or "").strip()
                was_added = bool(c.get("wasAdded"))
                label = f"{nick} {suffix}".strip() if suffix else nick

                if suffix:
                    fill, border, fg = "#ff8c00", "#9a3412", "#111827"
                elif was_added:
                    fill, border, fg = "#d1fae5", "#166534", "#064e3b"
                elif bool(c.get("wasReassigned")):
                    fill, border, fg = "#f1f5f9", "#64748b", "#0f172a"
                else:
                    fill, border, fg = "#f8fafc", "#cbd5e1", "#0f172a"

                draw.rounded_rectangle(
                    (x + 4, cy, x + day_col_w - 4, cy + chip_h),
                    radius=5,
                    fill=fill,
                    outline=border,
                    width=1,
                )
                txt = _truncate_px(draw, label, f_chip, day_col_w - 14)
                draw.text((x + 8, cy + 4), txt, fill=fg, font=f_chip)
                cy += chip_h + chip_gap
        y += rh

    # Legend bar
    y += 10
    draw.rounded_rectangle((pad, y, width - pad, y + 38), radius=8, fill="#f8fafc", outline="#e2e8f0")
    lx = pad + 12
    items_leg = (
        ("#ff8c00", "#9a3412", "Ghi chú cuối (vd: TC)"),
        ("#d1fae5", "#166534", "Mới thêm (+NV)"),
        ("#f1f5f9", "#64748b", "Đã đổi người"),
        ("#dbeafe", "#2563eb", "Hàng ca thêm"),
    )
    for bg, bd, txt in items_leg:
        draw.rounded_rectangle((lx, y + 10, lx + 18, y + 28), radius=3, fill=bg, outline=bd, width=2)
        draw.text((lx + 24, y + 10), _nfc(txt), fill="#334155", font=f_tag)
        lx += int(draw.textlength(_nfc(txt), font=f_tag)) + 52

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
