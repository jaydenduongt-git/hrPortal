/* CSP-safe Employee Week Hover Card + Week-Wide Hover Spotlight for /lich. */
(function () {
  "use strict";

  var DELAY_MS = 150;
  var cache = new Map();
  var showTimer = null;
  var hideTimer = null;
  var activeChip = null;
  var cardEl = null;
  var isPinned = false;
  var dragState = null;
  var hasCustomPos = false;

  function ensureCard() {
    if (cardEl && cardEl.isConnected) return cardEl;
    cardEl = document.createElement("div");
    cardEl.id = "lwc-floating";
    cardEl.className = "lwc-floating";
    cardEl.hidden = true;
    cardEl.addEventListener("pointerenter", function () {
      if (hideTimer) window.clearTimeout(hideTimer);
    });
    cardEl.addEventListener("pointerleave", function () {
      if (!isPinned && !dragState) scheduleHide();
    });
    cardEl.addEventListener("pointerdown", function (evt) {
      if (evt.button !== 0) return;
      if (evt.target && evt.target.closest && evt.target.closest("[data-lwc-pin], [data-lwc-close], button, a, input, select")) return;
      var rect = cardEl.getBoundingClientRect();
      dragState = {
        pointerId: evt.pointerId,
        startX: evt.clientX,
        startY: evt.clientY,
        origLeft: rect.left,
        origTop: rect.top,
      };
      hasCustomPos = true;
      cardEl.classList.add("is-dragging");
      if (hideTimer) window.clearTimeout(hideTimer);
      evt.preventDefault();
    });
    window.addEventListener("pointermove", function (evt) {
      if (!dragState || !cardEl) return;
      var cw = cardEl.offsetWidth || 380;
      var ch = cardEl.offsetHeight || 260;
      var margin = 8;
      var nx = dragState.origLeft + (evt.clientX - dragState.startX);
      var ny = dragState.origTop + (evt.clientY - dragState.startY);
      if (nx < margin) nx = margin;
      if (nx + cw > window.innerWidth - margin) nx = Math.max(margin, window.innerWidth - cw - margin);
      if (ny < margin) ny = margin;
      if (ny + ch > window.innerHeight - margin) ny = Math.max(margin, window.innerHeight - ch - margin);
      cardEl.style.left = Math.round(nx) + "px";
      cardEl.style.top = Math.round(ny) + "px";
    });
    function endCardDrag() {
      if (!dragState) return;
      dragState = null;
      if (cardEl) cardEl.classList.remove("is-dragging");
    }
    window.addEventListener("pointerup", endCardDrag);
    window.addEventListener("pointercancel", endCardDrag);
    cardEl.addEventListener("click", function (evt) {
      var pinBtn = evt.target && evt.target.closest ? evt.target.closest("[data-lwc-pin]") : null;
      if (pinBtn) {
        evt.stopPropagation();
        isPinned = !isPinned;
        cardEl.classList.toggle("is-pinned", isPinned);
        pinBtn.classList.toggle("is-active", isPinned);
        pinBtn.textContent = isPinned ? "📌" : "📍";
        pinBtn.setAttribute("aria-pressed", isPinned ? "true" : "false");
        pinBtn.setAttribute("title", isPinned ? "Bỏ ghim thẻ" : "Ghim thẻ để không tự tắt");
        if (hideTimer) window.clearTimeout(hideTimer);
        return;
      }
      var closeBtn = evt.target && evt.target.closest ? evt.target.closest("[data-lwc-close]") : null;
      if (closeBtn) {
        evt.stopPropagation();
        forceHideCard();
      }
    });
    cardEl.addEventListener("pointerover", function (evt) {
      var tile = evt.target && evt.target.closest ? evt.target.closest(".lwc-day[data-lwc-day-lbl]") : null;
      if (!tile) return;
      var box = cardEl.querySelector("[data-lwc-detail-box]");
      var head = cardEl.querySelector("[data-lwc-detail-head]");
      var linesEl = cardEl.querySelector("[data-lwc-detail-lines]");
      if (!box || !head || !linesEl) return;
      cardEl.querySelectorAll(".lwc-day.is-preview").forEach(function (el) {
        el.classList.remove("is-preview");
      });
      tile.classList.add("is-preview");
      head.textContent = tile.getAttribute("data-lwc-day-lbl-full") || tile.getAttribute("data-lwc-day-lbl") || "";
      var headDateEl = cardEl.querySelector("[data-lwc-head-date]");
      if (headDateEl) {
        headDateEl.textContent = tile.getAttribute("data-lwc-day-lbl-full") || tile.getAttribute("data-lwc-day-lbl") || "";
      }
      var soboLink = cardEl.querySelector("[data-lwc-sobo-link]");
      var tileIso = (tile.getAttribute("data-lwc-day-iso") || "").trim();
      var tileHasMita = !!(tile.getAttribute("data-lwc-day-actual") || "").trim();
      if (soboLink) {
        if (tileHasMita && tileIso) {
          var empCode = soboLink.getAttribute("data-emp-code") || "";
          var lblFull = tile.getAttribute("data-lwc-day-lbl-full") || tileIso;
          soboLink.setAttribute(
            "href",
            "/duyet-cong/so-bo?tab=all&date_from=" + encodeURIComponent(tileIso) +
              "&date_to=" + encodeURIComponent(tileIso) +
              "&hl_emp=" + encodeURIComponent(empCode) +
              "&hl_date=" + encodeURIComponent(tileIso)
          );
          soboLink.setAttribute("title", "Mở Sơ duyệt ngày " + lblFull + " (tô nổi " + empCode + ")");
          soboLink.hidden = false;
        } else {
          soboLink.hidden = true;
        }
      }
      var hrsEl = cardEl.querySelector("[data-lwc-detail-hrs]");
      if (hrsEl) {
        var isLocked = tile.getAttribute("data-lwc-day-locked") === "1";
        var hrsRaw = tile.getAttribute("data-lwc-day-hours") || "";
        if (isLocked && hrsRaw) {
          var hrsNum = parseFloat(hrsRaw);
          hrsEl.textContent = hrsRaw + "h";
          hrsEl.classList.toggle("is-warn", !isNaN(hrsNum) && hrsNum > 8.0);
          hrsEl.hidden = false;
        } else {
          hrsEl.textContent = "";
          hrsEl.hidden = true;
        }
      }
      var raw = tile.getAttribute("data-lwc-day-detail") || "";
      linesEl.innerHTML = "";
      raw.split("\n").forEach(function (ln) {
        var trimmed = ln.trim();
        if (!trimmed) return;
        var row = document.createElement("div");
        row.className = "lwc-focus-line" + (trimmed.indexOf("Nghỉ") === 0 ? " lwc-off-line" : "");
        row.textContent = trimmed;
        linesEl.appendChild(row);
      });
      var actWrap = cardEl.querySelector("[data-lwc-detail-actual-wrap]");
      var actEl = cardEl.querySelector("[data-lwc-detail-actual]");
      var stEl = cardEl.querySelector("[data-lwc-detail-status]");
      if (actWrap && actEl) {
        var actTxt = (tile.getAttribute("data-lwc-day-actual") || "").trim();
        var stTxt = (tile.getAttribute("data-lwc-day-status") || "").trim();
        var stCls = (tile.getAttribute("data-lwc-day-late-cls") || "").trim();
        if (actTxt) {
          actEl.textContent = actTxt;
          if (stEl) {
            stEl.textContent = stTxt;
            stEl.className = "lwc-late-pill" + (stCls ? " " + stCls : "");
            stEl.hidden = !stTxt;
          }
          actWrap.hidden = false;
        } else {
          actEl.textContent = "";
          if (stEl) {
            stEl.textContent = "";
            stEl.hidden = true;
          }
          actWrap.hidden = true;
        }
      }
    });
    document.body.appendChild(cardEl);
    return cardEl;
  }

  function findWeekStart(chip) {
    var cell = chip && chip.closest ? chip.closest("td.lich-cell") : null;
    if (cell) {
      var d = cell.getAttribute("data-date");
      if (d) return d;
    }
    var anyCell = document.querySelector("td.lich-cell[data-date]");
    if (anyCell) return anyCell.getAttribute("data-date") || "";
    return "";
  }

  function clearSpotlight() {
    var chips = document.querySelectorAll(".lich-matrix .lich-chip");
    for (var i = 0; i < chips.length; i++) {
      chips[i].classList.remove("is-emp-hover-match", "is-emp-hover-dim");
    }
  }

  function applySpotlight(empCode) {
    if (!empCode) return;
    var target = empCode.toUpperCase();
    var chips = document.querySelectorAll(".lich-matrix .lich-chip");
    for (var i = 0; i < chips.length; i++) {
      var c = chips[i];
      var code = (c.getAttribute("data-emp-code") || "").toUpperCase();
      if (code === target) {
        c.classList.add("is-emp-hover-match");
        c.classList.remove("is-emp-hover-dim");
      } else {
        c.classList.add("is-emp-hover-dim");
        c.classList.remove("is-emp-hover-match");
      }
    }
  }

  function positionCard(chip) {
    if (hasCustomPos && cardEl && !cardEl.hidden) return;
    var el = ensureCard();
    var r = chip.getBoundingClientRect();
    el.hidden = false;
    var vw = window.innerWidth;
    var vh = window.innerHeight;
    var margin = 10;
    var cw = el.offsetWidth || 380;
    var ch = el.offsetHeight || 260;

    // Smart placement: prefer below, then above, then right/left side, then clamp 100% inside viewport
    var left = r.left + r.width / 2 - cw / 2;
    var top = r.bottom + margin;
    if (top + ch > vh - margin) {
      var aboveTop = r.top - ch - margin;
      if (aboveTop >= margin) {
        top = aboveTop;
      } else {
        // Place beside the chip vertically centered so the full card is 100% visible
        top = Math.max(margin, Math.min(vh - ch - margin, r.top + r.height / 2 - ch / 2));
        if (r.right + margin + cw <= vw - margin) {
          left = r.right + margin;
        } else if (r.left - margin - cw >= margin) {
          left = r.left - margin - cw;
        }
      }
    }
    if (left + cw > vw - margin) left = vw - cw - margin;
    if (left < margin) left = margin;
    if (top + ch > vh - margin) top = vh - ch - margin;
    if (top < margin) top = margin;
    el.style.left = Math.round(left) + "px";
    el.style.top = Math.round(top) + "px";
  }

  function forceHideCard() {
    isPinned = false;
    hasCustomPos = false;
    dragState = null;
    if (cardEl) cardEl.classList.remove("is-pinned", "is-dragging");
    hideCard();
  }

  function hideCard() {
    if (isPinned || dragState) return;
    hasCustomPos = false;
    if (showTimer) window.clearTimeout(showTimer);
    if (hideTimer) window.clearTimeout(hideTimer);
    showTimer = null;
    hideTimer = null;
    activeChip = null;
    if (cardEl) {
      cardEl.hidden = true;
      cardEl.innerHTML = "";
    }
    clearSpotlight();
  }

  function scheduleHide() {
    if (isPinned) return;
    if (hideTimer) window.clearTimeout(hideTimer);
    hideTimer = window.setTimeout(hideCard, 150);
  }

  function loadAndShow(chip) {
    if (!chip || !chip.isConnected) return;
    if (document.querySelector(".lich-cell-editor")) return;
    var empCode = (chip.getAttribute("data-emp-code") || "").trim().toUpperCase();
    var weekStart = findWeekStart(chip);
    if (!empCode || !weekStart) return;
    var focusDate = weekStart;
    var key = empCode + "|" + weekStart + "|" + focusDate;
    if (cache.has(key)) {
      var cached = cache.get(key);
      if (!cached) return;
      ensureCard().innerHTML = cached;
      positionCard(chip);
      window.requestAnimationFrame(function () { if (activeChip === chip) positionCard(chip); });
      return;
    }
    var url =
      "/partials/lich/employee-week-card?employee_code=" +
      encodeURIComponent(empCode) +
      "&week_start=" +
      encodeURIComponent(weekStart) +
      "&focus_date=" +
      encodeURIComponent(focusDate);
    fetch(url, { headers: { "HX-Request": "true" } })
      .then(function (r) { return r.ok ? r.text() : ""; })
      .then(function (html) {
        if (html) cache.set(key, html);
        if (!html || activeChip !== chip || !chip.isConnected) return;
        if (document.querySelector(".lich-cell-editor")) return;
        ensureCard().innerHTML = html;
        positionCard(chip);
        window.requestAnimationFrame(function () { if (activeChip === chip) positionCard(chip); });
      })
      .catch(function () { /* ignore */ });
  }

  document.addEventListener("pointerover", function (evt) {
    var chip = evt.target && evt.target.closest ? evt.target.closest(".lich-matrix .lich-chip[data-emp-code]") : null;
    if (!chip) return;
    if (isPinned) return;
    if (document.querySelector(".lich-cell-editor")) return;
    // Suppress plain native title tooltip while rich week card is active
    if (chip.hasAttribute("title") && !chip.hasAttribute("data-orig-title")) {
      chip.setAttribute("data-orig-title", chip.getAttribute("title") || "");
      chip.removeAttribute("title");
    }
    if (hideTimer) window.clearTimeout(hideTimer);
    if (activeChip === chip) return;
    activeChip = chip;
    applySpotlight(chip.getAttribute("data-emp-code"));
    if (showTimer) window.clearTimeout(showTimer);
    showTimer = window.setTimeout(function () {
      loadAndShow(chip);
    }, DELAY_MS);
  });

  document.addEventListener("pointerout", function (evt) {
    if (!activeChip) return;
    var related = evt.relatedTarget;
    if (related && (activeChip.contains(related) || (cardEl && cardEl.contains(related)))) {
      return;
    }
    scheduleHide();
  });

  document.addEventListener("click", function (evt) {
    if (cardEl && !cardEl.hidden && cardEl.contains(evt.target)) return;
    if (isPinned) return;
    hideCard();
  }, true);
  document.addEventListener("dragstart", hideCard, true);
  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape") forceHideCard();
  });
  document.addEventListener("htmx:afterSwap", function (evt) {
    var t = evt.detail && evt.detail.target;
    if (t && t.id && (t.id.startsWith("cell-") || t.classList.contains("lich-cell-editor"))) {
      cache.clear();
      hideCard();
    }
  });
})();
