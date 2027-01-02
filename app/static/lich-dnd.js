/* CSP-safe Drag & Drop (MOVE / Alt+COPY) with:
 *   - Zero-flicker in-place DOM updates (no full page reload)
 *   - 10-step persistent Undo stack (+ Cmd/Ctrl+Z shortcut)
 *   - Smooth pulse highlight on moved & undone chips
 *   - Live daily headcount recalculation
 *   - Employee spotlight filter
 */
(function () {
  "use strict";

  var UNDO_KEY = "pmk_lich_undo_stack_v1";
  var MAX_UNDO = 10;
  var dragChip = null;

  function getCsrf() {
    var el = document.querySelector('input[name="csrf_token"]');
    return el ? el.value : "";
  }

  function loadUndoStack() {
    try {
      var raw = sessionStorage.getItem(UNDO_KEY);
      var arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr : [];
    } catch (_e) {
      return [];
    }
  }

  function saveUndoStack(stack) {
    try {
      sessionStorage.setItem(UNDO_KEY, JSON.stringify(stack.slice(-MAX_UNDO)));
    } catch (_e) {
      /* ignore quota */
    }
    syncUndoButton(stack.length);
  }

  function ensureUndoButton() {
    var btn = document.getElementById("lich-undo-stack-btn");
    if (btn) return btn;
    var spot = document.getElementById("lich-emp-spotlight");
    if (!spot || !spot.parentNode) return null;
    btn = document.createElement("button");
    btn.type = "button";
    btn.id = "lich-undo-stack-btn";
    btn.className = "btn lich-ctl-btn lich-undo-stack-btn";
    btn.hidden = true;
    btn.addEventListener("click", triggerUndo);
    spot.parentNode.insertBefore(btn, spot);
    return btn;
  }

  function isScheduleApprovedOrLocked() {
    var pill = document.querySelector(".lich-status-pill");
    if (!pill) return false;
    var txt = (pill.textContent || "").toUpperCase();
    return txt.indexOf("ĐÃ DUYỆT") >= 0 || txt.indexOf("ĐÃ KHÓA") >= 0 || pill.classList.contains("is-pub");
  }

  function syncUndoButton() {
    var btn = document.getElementById("lich-undo-stack-btn");
    if (btn && btn.parentNode) btn.parentNode.removeChild(btn);
  }

  function showToast(msg, kind, showUndoBtn) {
    var t = document.getElementById("lich-toast");
    if (!t) return;
    t.textContent = "";
    t.className = "lich-toast lich-toast-" + (kind || "ok");
    var span = document.createElement("span");
    span.textContent = msg;
    t.appendChild(span);
    if (showUndoBtn && loadUndoStack().length > 0) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "lich-undo-btn";
      btn.textContent = "↺ Hoàn tác";
      btn.addEventListener("click", triggerUndo);
      t.appendChild(btn);
    }
    if (t._hideTimer) window.clearTimeout(t._hideTimer);
    t._hideTimer = window.setTimeout(function () {
      t.className = "lich-toast lich-toast-hidden";
    }, 6000);
  }

  function markLastStep(el, isUndo) {
    var prev = document.querySelectorAll(".lich-chip-last-move, .lich-chip-last-undo");
    for (var i = 0; i < prev.length; i++) {
      prev[i].classList.remove("lich-chip-last-move", "lich-chip-last-undo");
    }
    if (!el) return;
    el.classList.add(isUndo ? "lich-chip-last-undo" : "lich-chip-last-move");
    try {
      sessionStorage.setItem("pmk_lich_last_chip", JSON.stringify({ id: el.id, isUndo: !!isUndo }));
    } catch (_e) {
      /* ignore */
    }
  }

  function restoreLastChipHighlight() {
    try {
      if (isScheduleApprovedOrLocked()) {
        sessionStorage.removeItem("pmk_lich_last_chip");
        var stale = document.querySelectorAll(".lich-chip-last-move, .lich-chip-last-undo");
        for (var j = 0; j < stale.length; j++) {
          stale[j].classList.remove("lich-chip-last-move", "lich-chip-last-undo");
        }
        return;
      }
      var raw = sessionStorage.getItem("pmk_lich_last_chip");
      if (!raw) return;
      var info = JSON.parse(raw);
      if (info && info.id) {
        var el = document.getElementById(info.id);
        if (el) el.classList.add(info.isUndo ? "lich-chip-last-undo" : "lich-chip-last-move");
      }
    } catch (_e) {
      /* ignore */
    }
  }

  function flashChip(el, cls) {
    if (!el) return;
    el.classList.remove("lich-chip-flash", "lich-chip-undo-flash");
    void el.offsetWidth;
    el.classList.add(cls);
    window.setTimeout(function () {
      if (el && el.classList) el.classList.remove(cls);
    }, 1800);
  }

  function recalcDailyTotals() {
    var table = document.querySelector(".lich-matrix");
    if (!table) return;
    var totalCells = table.querySelectorAll("tfoot .lich-total-cell");
    if (!totalCells.length) return;
    var counts = [];
    for (var c = 0; c < totalCells.length; c++) counts.push(0);

    var rows = table.querySelectorAll("tbody tr");
    for (var r = 0; r < rows.length; r++) {
      var tds = rows[r].querySelectorAll("td.lich-cell");
      if (tds.length !== totalCells.length) continue;
      for (var i = 0; i < tds.length; i++) {
        counts[i] += tds[i].querySelectorAll(".lich-chip").length;
      }
    }
    for (var j = 0; j < totalCells.length; j++) {
      totalCells[j].textContent = String(counts[j]);
    }
  }

  function normShiftKey(shiftCode) {
    return String(shiftCode || "").normalize("NFC").trim().toUpperCase().replace(/Đ/g, "D");
  }

  function findTargetCell(versionId, shiftCode, dateIso) {
    var cells = document.querySelectorAll('.lich-cell[data-drop-cell="1"]');
    var scKey = normShiftKey(shiftCode);
    for (var i = 0; i < cells.length; i++) {
      var c = cells[i];
      if (
        String(c.getAttribute("data-version-id")) === String(versionId) &&
        normShiftKey(c.getAttribute("data-shift-code")) === scKey &&
        String(c.getAttribute("data-date")) === String(dateIso)
      ) {
        return c;
      }
    }
    return null;
  }

  function applyChipDomUpdate(srcChip, targetCell, data, isCopy, isUndo) {
    var wrap = targetCell.querySelector(".lich-cell-items");
    if (!wrap) return null;
    var emptyMark = wrap.querySelector(".lich-empty");
    if (emptyMark) emptyMark.remove();

    var node = isCopy ? srcChip.cloneNode(true) : srcChip;
    node.id = "cell-" + data.newAssignmentId;
    node.setAttribute("data-assignment-id", String(data.newAssignmentId));
    node.setAttribute("hx-get", "/partials/lich/cell/" + data.newAssignmentId + "/edit");
    node.classList.remove("is-dragging");

    if (data.overlapCount > 0) {
      node.classList.add("lich-chip-warn");
    } else {
      node.classList.remove("lich-chip-warn");
    }

    var addBtn = wrap.querySelector(".lich-add-btn");
    if (addBtn) {
      wrap.insertBefore(node, addBtn);
    } else {
      wrap.appendChild(node);
    }

    if (window.htmx && typeof window.htmx.process === "function") {
      window.htmx.process(node);
    }
    recalcDailyTotals();
    markLastStep(node, isUndo);
    flashChip(node, isUndo ? "lich-chip-undo-flash" : "lich-chip-flash");
    return node;
  }

  function performMove(payload, mode) {
    var body = {
      csrf_token: getCsrf(),
      assignment_id: Number(payload.assignment_id),
      target_version_id: Number(payload.target_version_id),
      target_shift_code: String(payload.target_shift_code),
      target_date: String(payload.target_date),
      copy_mode: payload.copy_mode ? "1" : "0"
    };

    var srcChip = document.getElementById("cell-" + payload.assignment_id);
    if (srcChip) srcChip.classList.add("is-moving");

    return fetch("/api/lich/cell/move", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (srcChip) srcChip.classList.remove("is-moving");
        if (!data || !data.ok) {
          showToast("⚠ " + ((data && data.error) || "Không thể di chuyển ca."), "err", false);
          return false;
        }
        if (data.actionCode === "NOOP") return true;
        if (typeof window.__pmkRecordLichChange === "function" && data.employeeCode) {
          if (data.sourceDate) window.__pmkRecordLichChange(data.employeeCode, data.sourceDate);
          if (data.targetDate) window.__pmkRecordLichChange(data.employeeCode, data.targetDate);
        }

        var targetCell = findTargetCell(data.targetVersionId, data.targetShiftCode, data.targetDate);
        if (srcChip && targetCell) {
          applyChipDomUpdate(srcChip, targetCell, data, data.actionCode === "COPY", mode === "UNDO");
        } else {
          window.location.reload();
          return true;
        }

        if (mode === "USER" && data.actionCode === "MOVE") {
          var stack = loadUndoStack();
          stack.push({
            assignment_id: data.newAssignmentId,
            target_version_id: data.sourceVersionId,
            target_shift_code: data.sourceShiftCode,
            target_date: data.sourceDate,
            label: (data.employeeNickName || data.employeeCode) + " → " + data.sourceShiftCode + " (" + data.sourceDate + ")"
          });
          saveUndoStack(stack);
          showToast(
            "✓ Đã chuyển " + (data.employeeNickName || data.employeeCode) + " → " + data.targetShiftCode +
              (data.overlapCount > 0 ? " · ⚠ Trùng ca" : ""),
            data.overlapCount > 0 ? "warn" : "ok",
            true
          );
        } else if (mode === "USER" && data.actionCode === "COPY") {
          showToast(
            "✓ Đã sao chép " + (data.employeeNickName || data.employeeCode) + " → " + data.targetShiftCode +
              (data.overlapCount > 0 ? " · ⚠ Trùng ca" : ""),
            data.overlapCount > 0 ? "warn" : "ok",
            false
          );
        } else if (mode === "UNDO") {
          showToast(
            "↺ Đã hoàn tác: " + (data.employeeNickName || data.employeeCode) + " → " + data.targetShiftCode,
            "ok",
            true
          );
        }
        return true;
      })
      .catch(function () {
        if (srcChip) srcChip.classList.remove("is-moving");
        showToast("⚠ Lỗi kết nối khi di chuyển ca.", "err", false);
        return false;
      });
  }

  function triggerUndo() {
    var stack = loadUndoStack();
    if (!stack.length) {
      showToast("Không có thao tác nào để hoàn tác.", "warn", false);
      return;
    }
    var item = stack.pop();
    saveUndoStack(stack);
    performMove({
      assignment_id: item.assignment_id,
      target_version_id: item.target_version_id,
      target_shift_code: item.target_shift_code,
      target_date: item.target_date,
      copy_mode: false
    }, "UNDO").then(function (ok) {
      if (!ok) {
        var restore = loadUndoStack();
        restore.push(item);
        saveUndoStack(restore);
      }
    });
  }

  function initDragDrop() {
    if (window.__pmkLichDndBound) return;
    window.__pmkLichDndBound = true;
    document.addEventListener("dragstart", function (evt) {
      var chip = evt.target && evt.target.closest ? evt.target.closest('.lich-chip[draggable="true"]') : null;
      if (!chip) return;
      dragChip = chip;
      chip.classList.add("is-dragging");
      if (evt.dataTransfer) {
        evt.dataTransfer.effectAllowed = "copyMove";
        evt.dataTransfer.setData("text/plain", chip.getAttribute("data-assignment-id") || "");
      }
    });

    document.addEventListener("dragend", function () {
      if (dragChip) dragChip.classList.remove("is-dragging");
      dragChip = null;
      var overs = document.querySelectorAll(".lich-drop-over");
      for (var i = 0; i < overs.length; i++) overs[i].classList.remove("lich-drop-over");
    });

    document.addEventListener("dragover", function (evt) {
      if (!dragChip) return;
      var cell = evt.target && evt.target.closest ? evt.target.closest('.lich-cell[data-drop-cell="1"]') : null;
      if (!cell) return;
      evt.preventDefault();
      if (evt.dataTransfer) {
        evt.dataTransfer.dropEffect = (evt.altKey || evt.ctrlKey) ? "copy" : "move";
      }
      cell.classList.add("lich-drop-over");
    });

    document.addEventListener("dragleave", function (evt) {
      var cell = evt.target && evt.target.closest ? evt.target.closest('.lich-cell[data-drop-cell="1"]') : null;
      if (!cell) return;
      if (evt.relatedTarget && cell.contains(evt.relatedTarget)) return;
      cell.classList.remove("lich-drop-over");
    });

    document.addEventListener("drop", function (evt) {
      if (!dragChip) return;
      var cell = evt.target && evt.target.closest ? evt.target.closest('.lich-cell[data-drop-cell="1"]') : null;
      if (!cell) return;
      evt.preventDefault();
      cell.classList.remove("lich-drop-over");
      var aid = dragChip.getAttribute("data-assignment-id");
      var tvid = cell.getAttribute("data-version-id");
      var tsc = cell.getAttribute("data-shift-code");
      var tdt = cell.getAttribute("data-date");
      if (!aid || !tvid || !tsc || !tdt) return;
      performMove({
        assignment_id: aid,
        target_version_id: tvid,
        target_shift_code: tsc,
        target_date: tdt,
        copy_mode: !!(evt.altKey || evt.ctrlKey)
      }, "USER");
    });

    function closeEditorForm(openEd, overrideUrl) {
      if (!openEd) return;
      var url = overrideUrl || "";
      if (!url) {
        var aidInput = openEd.querySelector('input[name="assignment_id"]');
        var aid = aidInput ? aidInput.value : "";
        if (aid) {
          url = "/partials/lich/cell/" + encodeURIComponent(aid);
        } else {
          var vInput = openEd.querySelector('input[name="version_id"]');
          var sInput = openEd.querySelector('input[name="shift_code"]');
          var dInput = openEd.querySelector('input[name="attendance_date"]');
          var bInput = openEd.querySelector('input[name="branch_code"]');
          if (vInput && sInput && dInput) {
            url =
              "/partials/lich/cell/add-btn?version_id=" +
              encodeURIComponent(vInput.value) +
              "&shift_code=" +
              encodeURIComponent(sInput.value) +
              "&attendance_date=" +
              encodeURIComponent(dInput.value) +
              "&branch_code=" +
              encodeURIComponent(bInput ? bInput.value : "");
          } else {
            var closerBtn = openEd.querySelector(".lich-ed-close, .lich-ed-cancel, .lich-cancel");
            url = closerBtn ? (closerBtn.getAttribute("hx-get") || "") : "";
          }
        }
      }
      if (!url) return;
      fetch(url, {
        headers: { "HX-Request": "true" }
      })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) {
          if (!html || !openEd.isConnected) return;
          var tmp = document.createElement("div");
          tmp.innerHTML = html.trim();
          var nextEl = tmp.firstElementChild;
          if (!nextEl) return;
          openEd.replaceWith(nextEl);
          if (window.htmx && typeof window.htmx.process === "function") {
            window.htmx.process(nextEl);
          }
        })
        .catch(function () { /* ignore */ });
    }

    document.addEventListener("keydown", function (evt) {
      if (evt.key === "Escape") {
        var openEd = document.querySelector(".lich-cell-editor");
        if (openEd) {
          evt.preventDefault();
          closeEditorForm(openEd);
          return;
        }
      }
      var tag = evt.target && evt.target.tagName ? evt.target.tagName.toLowerCase() : "";
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if ((evt.metaKey || evt.ctrlKey) && !evt.shiftKey && evt.key && evt.key.toLowerCase() === "z") {
        if (loadUndoStack().length > 0) {
          evt.preventDefault();
          triggerUndo();
        }
      }
    });

    var downInsideEditor = false;
    document.addEventListener("pointerdown", function (evt) {
      var openEd = document.querySelector(".lich-cell-editor");
      downInsideEditor = !!(openEd && evt.target && openEd.contains(evt.target));
    }, true);

    document.addEventListener("click", function (evt) {
      var openEd = document.querySelector(".lich-cell-editor");
      if (!openEd) {
        downInsideEditor = false;
        return;
      }
      var closer = evt.target && evt.target.closest ? evt.target.closest(".lich-ed-close, .lich-ed-cancel, .lich-cancel") : null;
      if (closer && openEd.contains(closer)) {
        evt.preventDefault();
        evt.stopPropagation();
        downInsideEditor = false;
        closeEditorForm(openEd, closer.getAttribute("hx-get") || "");
        return;
      }
      if (downInsideEditor) {
        downInsideEditor = false;
        return;
      }
      if (!openEd.contains(evt.target)) {
        closeEditorForm(openEd);
      }
    }, true);
  }

  function normalizeVi(str) {
    return String(str || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/đ/g, "d")
      .replace(/Đ/g, "D")
      .toLowerCase()
      .replace(/\s+/g, " ")
      .trim();
  }

  function collectWeekEmployees() {
    var map = {};
    var chips = document.querySelectorAll(".lich-matrix .lich-chip[data-emp-code]");
    for (var i = 0; i < chips.length; i++) {
      var c = chips[i];
      var code = (c.getAttribute("data-emp-code") || "").trim().toUpperCase();
      if (!code) continue;
      if (!map[code]) {
        var nameEl = c.querySelector(".lich-chip-name");
        var nick = nameEl ? nameEl.textContent.trim() : "";
        var fullName = (c.getAttribute("data-emp-name") || "").trim();
        map[code] = {
          code: code,
          nick: nick || fullName || code,
          fullName: fullName,
          count: 0,
          normCode: normalizeVi(code),
          normNick: normalizeVi(nick),
          normFull: normalizeVi(fullName),
        };
      }
      map[code].count += 1;
    }
    return Object.keys(map)
      .map(function (k) { return map[k]; })
      .sort(function (a, b) {
        return a.nick.localeCompare(b.nick, "vi");
      });
  }

  function scoreEmployee(emp, qNorm) {
    if (!qNorm) return 100;
    if (emp.normCode === qNorm || emp.normNick === qNorm || emp.normFull === qNorm) return 1;
    if (emp.normNick.indexOf(qNorm) === 0) return 2;
    if (emp.normCode.indexOf(qNorm) >= 0) return 3;
    if (emp.normNick.indexOf(qNorm) >= 0) return 4;
    if (emp.normFull.indexOf(qNorm) >= 0) return 5;
    return -1;
  }

  function applySpotlightByCode(empCode) {
    var target = String(empCode || "").toUpperCase();
    var chips = document.querySelectorAll(".lich-matrix .lich-chip");
    for (var i = 0; i < chips.length; i++) {
      var c = chips[i];
      if (!target) {
        c.classList.remove("is-spot-match", "is-spot-dim");
        continue;
      }
      var code = (c.getAttribute("data-emp-code") || "").trim().toUpperCase();
      if (code === target) {
        c.classList.add("is-spot-match");
        c.classList.remove("is-spot-dim");
      } else {
        c.classList.add("is-spot-dim");
        c.classList.remove("is-spot-match");
      }
    }
  }

  function applySpotlightFuzzy(qNorm) {
    var chips = document.querySelectorAll(".lich-matrix .lich-chip");
    for (var i = 0; i < chips.length; i++) {
      var c = chips[i];
      if (!qNorm) {
        c.classList.remove("is-spot-match", "is-spot-dim");
        continue;
      }
      var hay = normalizeVi(
        (c.getAttribute("data-emp-code") || "") + " " +
        (c.getAttribute("data-emp-name") || "") + " " +
        (c.textContent || "")
      );
      if (hay.indexOf(qNorm) >= 0) {
        c.classList.add("is-spot-match");
        c.classList.remove("is-spot-dim");
      } else {
        c.classList.add("is-spot-dim");
        c.classList.remove("is-spot-match");
      }
    }
  }

  function initSpotlight() {
    var input = document.getElementById("lich-emp-spotlight");
    if (!input || !input.parentNode) return;

    var wrap = document.createElement("div");
    wrap.className = "lich-spot-wrap";
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);

    var clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "lich-spot-clear";
    clearBtn.textContent = "✕";
    clearBtn.title = "Xóa tìm kiếm";
    clearBtn.hidden = true;
    wrap.appendChild(clearBtn);

    var menu = document.createElement("div");
    menu.className = "lich-spot-menu";
    menu.setAttribute("role", "listbox");
    menu.hidden = true;
    wrap.appendChild(menu);

    var matches = [];
    var activeIdx = -1;
    var lockedCode = "";

    function hideMenu() {
      menu.hidden = true;
      activeIdx = -1;
    }

    function pickEmployee(emp) {
      if (!emp) return;
      lockedCode = emp.code;
      input.value = emp.nick + " (" + emp.code + ")";
      clearBtn.hidden = false;
      applySpotlightByCode(emp.code);
      hideMenu();
    }

    function renderMenu(qRaw) {
      var qNorm = normalizeVi(qRaw);
      var all = collectWeekEmployees();
      var scored = [];
      for (var i = 0; i < all.length; i++) {
        var s = scoreEmployee(all[i], qNorm);
        if (s > 0) scored.push({ emp: all[i], score: s });
      }
      scored.sort(function (a, b) {
        if (a.score !== b.score) return a.score - b.score;
        return a.emp.nick.localeCompare(b.emp.nick, "vi");
      });
      matches = scored.slice(0, 12).map(function (x) { return x.emp; });
      menu.innerHTML = "";
      if (!matches.length) {
        var empty = document.createElement("div");
        empty.className = "lich-spot-empty";
        empty.textContent = "Không thấy nhân viên trong tuần này.";
        menu.appendChild(empty);
        menu.hidden = false;
        activeIdx = -1;
        return;
      }
      activeIdx = qNorm ? 0 : -1;
      for (var j = 0; j < matches.length; j++) {
        var e = matches[j];
        var item = document.createElement("button");
        item.type = "button";
        item.className = "lich-spot-item" + (j === activeIdx ? " is-active" : "");
        item.setAttribute("role", "option");
        item.setAttribute("data-emp-code", e.code);
        var top = document.createElement("span");
        top.className = "lich-spot-item-top";
        var strong = document.createElement("strong");
        strong.textContent = e.nick;
        var cnt = document.createElement("span");
        cnt.className = "lich-spot-cnt";
        cnt.textContent = e.count + " ca";
        top.appendChild(strong);
        top.appendChild(cnt);
        var meta = document.createElement("span");
        meta.className = "lich-spot-meta";
        meta.textContent = e.code + (e.fullName && e.fullName !== e.nick ? " · " + e.fullName : "");
        item.appendChild(top);
        item.appendChild(meta);
        (function (empObj) {
          item.addEventListener("pointerdown", function (evt) {
            evt.preventDefault();
            pickEmployee(empObj);
          });
        })(e);
        menu.appendChild(item);
      }
      menu.hidden = false;
    }

    function syncActive() {
      var items = menu.querySelectorAll(".lich-spot-item");
      for (var i = 0; i < items.length; i++) {
        items[i].classList.toggle("is-active", i === activeIdx);
      }
      if (activeIdx >= 0 && items[activeIdx]) {
        items[activeIdx].scrollIntoView({ block: "nearest" });
      }
    }

    input.addEventListener("focus", function () {
      if (!lockedCode) renderMenu(input.value);
    });

    input.addEventListener("input", function () {
      lockedCode = "";
      var val = (input.value || "").trim();
      clearBtn.hidden = !val;
      if (!val) {
        applySpotlightByCode("");
        renderMenu("");
        return;
      }
      applySpotlightFuzzy(normalizeVi(val));
      renderMenu(val);
    });

    input.addEventListener("keydown", function (evt) {
      if (evt.key === "ArrowDown") {
        evt.preventDefault();
        if (menu.hidden) renderMenu(input.value);
        if (matches.length) {
          activeIdx = (activeIdx + 1) % matches.length;
          syncActive();
        }
      } else if (evt.key === "ArrowUp") {
        evt.preventDefault();
        if (matches.length) {
          activeIdx = activeIdx <= 0 ? matches.length - 1 : activeIdx - 1;
          syncActive();
        }
      } else if (evt.key === "Enter") {
        if (!menu.hidden && matches.length) {
          evt.preventDefault();
          pickEmployee(matches[activeIdx >= 0 ? activeIdx : 0]);
        }
      } else if (evt.key === "Escape") {
        hideMenu();
        if (!input.value) applySpotlightByCode("");
      }
    });

    clearBtn.addEventListener("click", function () {
      lockedCode = "";
      input.value = "";
      clearBtn.hidden = true;
      applySpotlightByCode("");
      hideMenu();
      input.focus();
    });

    document.addEventListener("click", function (evt) {
      if (!wrap.contains(evt.target)) hideMenu();
    });
  }

  function initCalendarPicker() {
    var CAL_YR_KEY = "pmk_lich_cal_yr";
    var CAL_REOPEN_KEY = "pmk_lich_cal_reopen";
    var CAL_PREFS_KEY = "pmk_lich_prefs_v1";
    var CAL_PIN_KEY = "pmk_lich_cal_pinned_v1";

    function isCalPinned() {
      try {
        return localStorage.getItem(CAL_PIN_KEY) === "1";
      } catch (_e) {
        return false;
      }
    }

    function setCalPinned(on) {
      try {
        localStorage.setItem(CAL_PIN_KEY, on ? "1" : "0");
      } catch (_e) {
        /* ignore */
      }
      document.querySelectorAll("details.lich-cal-picker").forEach(function (d) {
        syncCalPinUI(d);
      });
    }

    function syncCalPinUI(det) {
      if (!det) return;
      var pinned = isCalPinned();
      det.classList.toggle("is-pinned", pinned);
      var pinBtn = det.querySelector("[data-lich-cal-pin]");
      if (pinBtn) {
        pinBtn.classList.toggle("is-pinned", pinned);
        pinBtn.setAttribute("aria-pressed", pinned ? "true" : "false");
        pinBtn.setAttribute("title", pinned ? "Bỏ ghim lịch (đang ghim)" : "Ghim lịch");
        pinBtn.textContent = pinned ? "📌" : "📍";
      }
    }
    window.__pmkSyncCalPinUI = syncCalPinUI;

    // Remember user's last selected group / branch / week / year across visits
    try {
      var curParams = new URLSearchParams(window.location.search);
      var hasExplicit = curParams.has("group") || curParams.has("branch") || curParams.has("week");
      if (hasExplicit) {
        var prefs = {
          group: curParams.get("group") || "",
          branch: curParams.get("branch") || "",
          week: curParams.get("week") || "",
        };
        localStorage.setItem(CAL_PREFS_KEY, JSON.stringify(prefs));
      } else if (window.location.pathname === "/lich") {
        var savedRaw = localStorage.getItem(CAL_PREFS_KEY);
        if (savedRaw) {
          var saved = JSON.parse(savedRaw);
          if (saved && (saved.group || saved.branch || saved.week)) {
            var q = new URLSearchParams();
            if (saved.group) q.set("group", saved.group);
            if (saved.branch && saved.group !== "BAN_HANG") q.set("branch", saved.branch);
            if (saved.week) q.set("week", saved.week);
            var targetUrl = "/lich?" + q.toString();
            if (targetUrl !== window.location.pathname + window.location.search) {
              window.location.replace(targetUrl);
              return;
            }
          }
        }
      }
    } catch (_e) {
      /* ignore */
    }

    function selectCalYear(pop, yr) {
      if (!pop || !yr) return;
      var targetTab = pop.querySelector('[data-lich-cal-yr="' + yr + '"]');
      if (!targetTab) return;
      pop.querySelectorAll("[data-lich-cal-yr]").forEach(function (b) {
        var on = b === targetTab;
        b.classList.toggle("is-active", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
      pop.querySelectorAll("[data-lich-cal-pane]").forEach(function (p) {
        var show = p.getAttribute("data-lich-cal-pane") === yr;
        p.hidden = !show;
        p.classList.toggle("is-active", show);
      });
    }

    // Restore persisted year tab + keep picker open after switching CN inside picker
    try {
      var savedYr = sessionStorage.getItem(CAL_YR_KEY) || "";
      var shouldReopen = sessionStorage.getItem(CAL_REOPEN_KEY) === "1";
      var detInit = document.querySelector("details.lich-cal-picker");
      if (detInit) {
        var popInit = detInit.querySelector(".lich-cal-popover");
        if (shouldReopen && savedYr && popInit) {
          selectCalYear(popInit, savedYr);
        } else if (popInit) {
          // Keep year tab synced with the server-rendered active week (matches orange Tuần button)
          var serverActTab = popInit.querySelector("[data-lich-cal-yr].is-active");
          if (serverActTab) {
            sessionStorage.setItem(CAL_YR_KEY, serverActTab.getAttribute("data-lich-cal-yr") || "");
          }
        }
        if (shouldReopen || isCalPinned()) {
          detInit.open = true;
          if (shouldReopen) sessionStorage.removeItem(CAL_REOPEN_KEY);
        }
        syncCalPinUI(detInit);
      }
    } catch (_e) {
      /* ignore */
    }

    function swapBranchSmooth(url, keepCalOpen, keepYearTab) {
      var curPop = document.querySelector("details.lich-cal-picker .lich-cal-popover");
      var curActiveYr = "";
      if (curPop) {
        var actT = curPop.querySelector("[data-lich-cal-yr].is-active");
        if (actT) curActiveYr = actT.getAttribute("data-lich-cal-yr") || "";
      }
      var curShell = document.querySelector("section.lich-shell");
      if (curShell) curShell.setAttribute("aria-busy", "true");
      fetch(url, { credentials: "same-origin" })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.text();
        })
        .then(function (html) {
          var doc = new DOMParser().parseFromString(html, "text/html");
          var newShell = doc.querySelector("section.lich-shell");
          var oldShell = document.querySelector("section.lich-shell");
          if (!newShell || !oldShell) {
            window.location.href = url;
            return;
          }
          // Swap calendar picker contents IN PLACE so popup never closes or flickers
          var oldDet = oldShell.querySelector("details.lich-cal-picker");
          var newDet = newShell.querySelector("details.lich-cal-picker");
          var oldCalOpen = keepCalOpen && oldDet && oldDet.open;
          var oldScroll = 0;
          var oldBody = oldDet ? oldDet.querySelector(".lich-cal-body") : null;
          if (oldBody) oldScroll = oldBody.scrollTop;

          if (oldCalOpen && oldDet && newDet) {
            // Update only the inner popover content and summary without closing <details>
            var oldSum = oldDet.querySelector("summary");
            var newSum = newDet.querySelector("summary");
            if (oldSum && newSum) oldSum.innerHTML = newSum.innerHTML;
            var oldPop = oldDet.querySelector(".lich-cal-popover");
            var newPop = newDet.querySelector(".lich-cal-popover");
            if (oldPop && newPop) {
              if (keepYearTab && curActiveYr) {
                selectCalYear(newPop, curActiveYr);
              } else {
                var srvTab = newPop.querySelector("[data-lich-cal-yr].is-active");
                if (srvTab) {
                  try {
                    sessionStorage.setItem(CAL_YR_KEY, srvTab.getAttribute("data-lich-cal-yr") || "");
                  } catch (_e) {
                    /* ignore */
                  }
                }
              }
              oldPop.innerHTML = newPop.innerHTML;
              var newBody = oldPop.querySelector(".lich-cal-body");
              if (newBody) newBody.scrollTop = oldScroll;
              syncCalPinUI(oldDet);
            }
            // Replace everything EXCEPT the open calendar picker node
            var oldMain = document.querySelector("main") || oldShell.parentNode;
            var newMain = doc.querySelector("main");
            if (oldMain && newMain) {
              var oldShellNodes = Array.prototype.slice.call(oldMain.children);
              // Swap non-shell siblings (matrix card, banners, etc.)
              var oldIdx = oldShellNodes.indexOf(oldShell);
              var newShellNodes = Array.prototype.slice.call(newMain.children);
              var newIdx = newShellNodes.indexOf(newShell);
              // Replace top bar left & bottom row inside shell
              var oldTopLeft = oldShell.querySelector(".lich-cmd-top .lich-cmd-left");
              var newTopLeft = newShell.querySelector(".lich-cmd-top .lich-cmd-left");
              if (oldTopLeft && newTopLeft) oldTopLeft.innerHTML = newTopLeft.innerHTML;
              var oldBottom = oldShell.querySelector(".lich-cmd-bottom");
              var newBottom = newShell.querySelector(".lich-cmd-bottom");
              if (oldBottom && newBottom) oldBottom.innerHTML = newBottom.innerHTML;
              // Replace prev/next week arrows around picker
              var arrowsOld = oldShell.querySelectorAll(".lich-wk-arrow");
              var arrowsNew = newShell.querySelectorAll(".lich-wk-arrow");
              if (arrowsOld.length === arrowsNew.length) {
                for (var ai = 0; ai < arrowsOld.length; ai++) {
                  arrowsOld[ai].setAttribute("href", arrowsNew[ai].getAttribute("href") || "");
                  arrowsOld[ai].setAttribute("title", arrowsNew[ai].getAttribute("title") || "");
                }
              }
              // Replace all siblings after shell (banners, matrix grid, generator)
              for (var k = oldShellNodes.length - 1; k > oldIdx; k--) {
                oldMain.removeChild(oldShellNodes[k]);
              }
              for (var m = newIdx + 1; m < newShellNodes.length; m++) {
                oldMain.appendChild(document.importNode(newShellNodes[m], true));
              }
            }
          } else {
            var oMain = document.querySelector("main");
            var nMain = doc.querySelector("main");
            if (oMain && nMain) {
              oMain.innerHTML = nMain.innerHTML;
              if (keepYearTab && curActiveYr) {
                var np = oMain.querySelector(".lich-cal-popover");
                if (np) selectCalYear(np, curActiveYr);
              }
            }
          }
          var sAfter = document.querySelector("section.lich-shell");
          if (sAfter) sAfter.removeAttribute("aria-busy");
          if (doc.title) document.title = doc.title;
          window.history.pushState({}, "", url);
          try {
            var up = new URL(url, window.location.origin).searchParams;
            localStorage.setItem(CAL_PREFS_KEY, JSON.stringify({
              group: up.get("group") || "",
              branch: up.get("branch") || "",
              week: up.get("week") || "",
            }));
          } catch (_e) {
            /* ignore */
          }
          if (window.htmx && typeof window.htmx.process === "function") {
            window.htmx.process(document.querySelector("main") || document.body);
          }
          initDragDrop();
          syncUndoButton(loadUndoStack().length);
          syncCalPinUI(document.querySelector("details.lich-cal-picker"));
          initSpotlight();
          if (typeof window.__pmkRefreshJumpSession === "function") {
            window.__pmkRefreshJumpSession();
          }
        })
        .catch(function () {
          window.location.href = url;
        });
    }

    document.addEventListener("click", function (evt) {
      var pinBtn = evt.target && evt.target.closest ? evt.target.closest("[data-lich-cal-pin]") : null;
      if (pinBtn) {
        evt.preventDefault();
        evt.stopPropagation();
        var nextPin = !isCalPinned();
        setCalPinned(nextPin);
        var detPin = pinBtn.closest("details.lich-cal-picker");
        if (detPin && nextPin) detPin.open = true;
        return;
      }
      var brBtn = evt.target && evt.target.closest ? evt.target.closest(".lich-cal-br-btn, .lich-branches .lich-branch-btn, .lich-seg .lich-seg-btn, .lich-wk-arrow, .lich-cal-popover .lich-wk-pill, .lich-cal-popover .lich-cal-qbtn, [data-seamless-link]") : null;
      if (brBtn && evt.button === 0 && !evt.metaKey && !evt.ctrlKey && !evt.shiftKey) {
        var href = brBtn.getAttribute("href") || "";
        if (href && href.indexOf("/lich") === 0) {
          evt.preventDefault();
          var inPicker = !!brBtn.closest(".lich-cal-popover");
          var isBranchSwitch = brBtn.matches(".lich-cal-br-btn, .lich-branches .lich-branch-btn");
          if (isBranchSwitch) {
            try {
              var p0 = document.querySelector(".lich-cal-popover");
              var actTab = p0 ? p0.querySelector("[data-lich-cal-yr].is-active") : null;
              if (actTab) sessionStorage.setItem(CAL_YR_KEY, actTab.getAttribute("data-lich-cal-yr") || "");
            } catch (_e) {
              /* ignore */
            }
          }
          swapBranchSmooth(href, inPicker, isBranchSwitch);
          return;
        }
      }
      var tab = evt.target && evt.target.closest ? evt.target.closest("[data-lich-cal-yr]") : null;
      if (tab) {
        evt.preventDefault();
        var yr = tab.getAttribute("data-lich-cal-yr");
        var pop = tab.closest(".lich-cal-popover");
        if (!pop || !yr) return;
        selectCalYear(pop, yr);
        try {
          sessionStorage.setItem(CAL_YR_KEY, yr);
        } catch (_e) {
          /* ignore */
        }
        return;
      }
      var closeBtn = evt.target && evt.target.closest ? evt.target.closest("[data-lich-cal-close]") : null;
      if (closeBtn) {
        evt.preventDefault();
        var det = closeBtn.closest("details.lich-cal-picker");
        if (det) det.open = false;
        setCalPinned(false);
        return;
      }
      if (!evt.target || !evt.target.isConnected) return;
      if (isCalPinned()) return;
      document.querySelectorAll("details.lich-cal-picker[open]").forEach(function (det) {
        if (!det.contains(evt.target)) det.open = false;
      });
    });
    document.addEventListener("keydown", function (evt) {
      if (evt.key === "Escape") {
        document.querySelectorAll("details.lich-cal-picker[open]").forEach(function (det) {
          det.open = false;
        });
        setCalPinned(false);
      }
    });
  }

  function initJumpSessionBar() {
    var KEY = "pmk_sobo_return_ctx_v1";
    var CHANGED_KEY = "pmk_lich_changed_rows_v1";
    var CHANGED_TTL_MS = 24 * 3600 * 1000;

    function recordLichChange(empCode, dateIso) {
      var emp = String(empCode || "").trim().toUpperCase();
      var dt = String(dateIso || "").trim().slice(0, 10);
      if (!emp || !/^\d{4}-\d{2}-\d{2}$/.test(dt)) return;
      try {
        var now = Date.now();
        var raw = localStorage.getItem(CHANGED_KEY);
        var list = raw ? JSON.parse(raw) : [];
        if (!Array.isArray(list)) list = [];
        list = list.filter(function (it) {
          return it && it.emp && it.date && (now - Number(it.ts || 0) < CHANGED_TTL_MS);
        });
        var existing = null;
        for (var i = 0; i < list.length; i++) {
          if (list[i].emp === emp && list[i].date === dt) {
            existing = list[i];
            break;
          }
        }
        if (existing) {
          existing.ts = now;
          existing.count = Number(existing.count || 1) + 1;
        } else {
          list.push({ emp: emp, date: dt, ts: now, count: 1 });
        }
        if (list.length > 60) list = list.slice(list.length - 60);
        localStorage.setItem(CHANGED_KEY, JSON.stringify(list));
      } catch (_e) {
        /* ignore */
      }
    }
    window.__pmkRecordLichChange = recordLichChange;

    function extractMutationTargets(params, elt, fallbackCtx) {
      var emps = [];
      var dates = [];
      if (params && typeof params === "object") {
        ["employee_code", "new_employee_code", "emp_code"].forEach(function (k) {
          if (params[k]) emps.push(String(params[k]).trim().toUpperCase());
        });
        ["attendance_date", "target_date", "source_date", "date"].forEach(function (k) {
          if (params[k]) dates.push(String(params[k]).trim().slice(0, 10));
        });
      }
      if (elt && elt.closest) {
        var chip = elt.closest("button.lich-chip[data-emp-code]");
        if (chip && emps.length === 0) emps.push((chip.getAttribute("data-emp-code") || "").toUpperCase());
        var td = elt.closest("td.lich-cell[data-date]");
        if (td && dates.length === 0) dates.push((td.getAttribute("data-date") || "").slice(0, 10));
      }
      if (emps.length === 0 && fallbackCtx && fallbackCtx.focusEmp) emps.push(fallbackCtx.focusEmp.toUpperCase());
      if (dates.length === 0 && fallbackCtx && fallbackCtx.focusDate) dates.push(fallbackCtx.focusDate.slice(0, 10));
      emps.forEach(function (e) {
        dates.forEach(function (d) {
          recordLichChange(e, d);
        });
      });
    }

    function loadCtx() {
      try {
        var raw = sessionStorage.getItem(KEY);
        if (!raw) return null;
        var obj = JSON.parse(raw);
        if (!obj || typeof obj.returnTo !== "string" || obj.returnTo.indexOf("/duyet-cong/so-bo") !== 0) {
          return null;
        }
        return obj;
      } catch (_e) {
        return null;
      }
    }

    function saveCtx(ctx) {
      try {
        if (!ctx) {
          sessionStorage.removeItem(KEY);
        } else {
          sessionStorage.setItem(KEY, JSON.stringify(ctx));
        }
      } catch (_e) {
        /* ignore */
      }
    }

    function applyChipHighlight(ctx) {
      if (!ctx || !ctx.focusEmp) return 0;
      var matched = 0;
      document.querySelectorAll("button.lich-chip[data-emp-code]").forEach(function (chip) {
        var emp = (chip.getAttribute("data-emp-code") || "").toUpperCase();
        var td = chip.closest("td.lich-cell");
        var dt = td ? (td.getAttribute("data-date") || td.getAttribute("data-cell-date") || "") : "";
        var ok = emp === ctx.focusEmp.toUpperCase() && (!ctx.focusDate || dt === ctx.focusDate);
        chip.classList.toggle("is-focus-target", ok);
        if (ok) {
          chip.classList.add("ui-active");
          matched += 1;
          if (td) td.classList.add("is-focus-day");
        } else if (chip.dataset.focusLit === "1") {
          chip.classList.remove("ui-active");
        }
        chip.dataset.focusLit = ok ? "1" : "";
      });
      return matched;
    }

    function renderBar(ctx) {
      var bar = document.getElementById("lich-return-bar");
      if (!bar) return;
      if (!ctx) {
        bar.hidden = true;
        return;
      }
      bar.hidden = false;
      var link = document.getElementById("lich-return-link");
      if (link) {
        link.setAttribute("href", ctx.returnTo);
        var label = "← Quay lại Sơ duyệt";
        if (ctx.focusEmp || ctx.focusDateFmt) {
          label += " · " + (ctx.focusEmp || "") + (ctx.focusDateFmt ? " · " + ctx.focusDateFmt : "");
        }
        link.textContent = label;
      }
      var chipCount = document.querySelectorAll(".lich-chip.is-focus-target").length;
      if (chipCount === 0 && ctx.focusEmp) {
        chipCount = applyChipHighlight(ctx);
      }
      var status = document.getElementById("lich-focus-status");
      if (status && ctx.focusEmp) {
        if (chipCount > 0) {
          status.textContent = "✓ Đang tô nổi " + ctx.focusEmp + (ctx.focusDateFmt ? " ngày " + ctx.focusDateFmt : "") + " (" + chipCount + " ca)";
        } else {
          var totalChips = document.querySelectorAll(".lich-chip").length;
          if (totalChips === 0) {
            status.textContent = "⚠ Tuần này chưa có dữ liệu lịch" + (ctx.focusDateFmt ? " (" + ctx.focusDateFmt + ")" : "") + " — chưa có ca để tô nổi " + ctx.focusEmp + ".";
          } else {
            status.textContent = "⚠ Không thấy ca của " + ctx.focusEmp + (ctx.focusDateFmt ? " ngày " + ctx.focusDateFmt : "") + " ở chi nhánh/bộ phận này (chưa xếp ca hoặc khác CN).";
          }
        }
      }
      var chg = document.getElementById("lich-return-changes");
      if (chg) {
        var n = Number(ctx.changes || 0);
        if (n > 0) {
          chg.hidden = false;
          chg.textContent = "✓ Đã chỉnh " + n + " thao tác";
        } else {
          chg.hidden = true;
        }
      }
    }

    function bumpChange() {
      var ctx = loadCtx();
      if (!ctx) return;
      ctx.changes = Number(ctx.changes || 0) + 1;
      saveCtx(ctx);
      renderBar(ctx);
    }

    // Seed session context from URL/DOM whenever jumping from Sơ duyệt
    var barInit = document.getElementById("lich-return-bar");
    var urlRet = barInit ? (barInit.getAttribute("data-return-to") || "") : "";
    var ctx = loadCtx();
    if (urlRet && urlRet.indexOf("/duyet-cong/so-bo") === 0) {
      var isSameTarget = ctx && ctx.returnTo === urlRet;
      ctx = {
        returnTo: urlRet,
        focusEmp: (barInit.getAttribute("data-focus-emp") || "").trim(),
        focusDate: (barInit.getAttribute("data-focus-date") || "").trim(),
        focusDateFmt: (barInit.getAttribute("data-focus-date-fmt") || "").trim(),
        changes: isSameTarget ? Number(ctx.changes || 0) : 0,
      };
      saveCtx(ctx);
    }

    renderBar(ctx);

    var focusEl = document.querySelector(".lich-chip.is-focus-target") || document.querySelector(".lich-cell.is-focus-day");
    if (ctx && focusEl && typeof focusEl.scrollIntoView === "function") {
      setTimeout(function () {
        focusEl.scrollIntoView({ behavior: "smooth", block: "center", inline: "center" });
      }, 120);
    }

    // Bind dismiss & return click handlers (delegated so they survive swaps)
    if (!window.__pmkJumpSessionBound) {
      window.__pmkJumpSessionBound = true;
      document.addEventListener("click", function (evt) {
        if (evt.target && evt.target.closest && evt.target.closest("#lich-return-dismiss")) {
          evt.preventDefault();
          saveCtx(null);
          renderBar(null);
          return;
        }
        if (evt.target && evt.target.closest && evt.target.closest("#lich-return-link")) {
          saveCtx(null);
        }
      });
      // Track HTMX schedule edits (add/remove/move/override/edit)
      document.body.addEventListener("htmx:afterRequest", function (evt) {
        var detail = evt.detail || {};
        if (!detail.successful) return;
        var reqCfg = detail.requestConfig || {};
        var verb = String(reqCfg.verb || "").toUpperCase();
        var path = String(reqCfg.path || (detail.pathInfo && detail.pathInfo.requestPath) || "");
        if (verb && verb !== "GET" && (path.indexOf("/api/lich/") === 0 || path.indexOf("/api/schedule/") === 0 || path.indexOf("/partials/lich/") === 0)) {
          extractMutationTargets(reqCfg.parameters || detail.parameters || {}, detail.elt, loadCtx());
          bumpChange();
        }
      });
      // Track full-page form POST edits on /lich
      document.addEventListener("submit", function (evt) {
        var form = evt.target;
        if (!form || !form.getAttribute) return;
        var method = String(form.getAttribute("method") || "get").toUpperCase();
        var action = String(form.getAttribute("action") || "");
        if (method === "POST" && (action.indexOf("/api/lich/cell/") === 0 || action.indexOf("/api/schedule/") === 0)) {
          var fParams = {};
          try {
            new FormData(form).forEach(function (v, k) {
              if (typeof v === "string") fParams[k] = v;
            });
          } catch (_e) {
            /* ignore */
          }
          extractMutationTargets(fParams, form, loadCtx());
          bumpChange();
        }
      });
      // Seamless in-place POST submit for lock/run forms and any future [data-seamless="true"] form
      document.addEventListener("submit", function (evt) {
        var form = evt.target;
        if (!form || !form.matches || !form.matches('form.lich-lock-form, form[data-seamless="true"]')) return;
        if (evt.defaultPrevented) return;
        var action = form.getAttribute("action") || window.location.pathname;
        if (action.indexOf("/api/lich/") !== 0 && action.indexOf("/api/schedule/") !== 0) return;
        evt.preventDefault();
        var prevX = window.scrollX;
        var prevY = window.scrollY;
        var curShell = document.querySelector("section.lich-shell");
        if (curShell) curShell.setAttribute("aria-busy", "true");
        var origUrl = window.location.href;
        var finalUrl = origUrl;
        var encodedBody = new URLSearchParams();
        new FormData(form).forEach(function (v, k) {
          if (typeof v === "string") encodedBody.append(k, v);
        });
        fetch(action, {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" },
          body: encodedBody.toString(),
          credentials: "same-origin",
        })
          .then(function (r) {
            finalUrl = r.url || finalUrl;
            if (!r.ok) throw new Error("HTTP " + r.status);
            return r.text();
          })
          .then(function (html) {
            var doc = new DOMParser().parseFromString(html, "text/html");
            var oMain = document.querySelector("main");
            var nMain = doc.querySelector("main");
            if (!oMain || !nMain) {
              if (finalUrl && finalUrl.indexOf("/api/") === -1) window.location.href = finalUrl;
              return;
            }
            oMain.innerHTML = nMain.innerHTML;
            if (doc.title) document.title = doc.title;
            if (finalUrl && finalUrl.indexOf("/api/") === -1) {
              window.history.replaceState({}, "", finalUrl);
            }
            if (window.htmx && typeof window.htmx.process === "function") {
              window.htmx.process(oMain);
            }
            initDragDrop();
            syncUndoButton(loadUndoStack().length);
            if (typeof window.__pmkSyncCalPinUI === "function") {
              window.__pmkSyncCalPinUI(document.querySelector("details.lich-cal-picker"));
            }
            initSpotlight();
            if (typeof window.__pmkRefreshJumpSession === "function") {
              window.__pmkRefreshJumpSession();
            }
            window.scrollTo(prevX, prevY);
          })
          .catch(function (err) {
            var s = document.querySelector("section.lich-shell");
            if (s) s.removeAttribute("aria-busy");
            if (finalUrl && finalUrl !== origUrl && finalUrl.indexOf("/api/") === -1) {
              window.location.href = finalUrl;
            } else {
              showToast("⚠ Không thể thực hiện thao tác: " + (err && err.message ? err.message : "lỗi kết nối"), "err", false);
            }
          });
      });

      // Re-render sticky bar + highlight after smooth branch/week swap
      window.__pmkRefreshJumpSession = function () {
        var cur = loadCtx();
        if (cur) renderBar(cur);
        if (typeof window.__pmkRefreshQuickFilters === "function") {
          window.__pmkRefreshQuickFilters();
        }
      };
    }
  }

  function findNextDayCell(srcChip) {
    var td = srcChip && srcChip.closest ? srcChip.closest("td.lich-cell[data-date]") : null;
    if (!td) return null;
    var nextTd = td.nextElementSibling;
    while (nextTd && !nextTd.matches("td.lich-cell[data-drop-cell='1']")) {
      nextTd = nextTd.nextElementSibling;
    }
    return nextTd;
  }

  function copyChipToNextDay(srcChip) {
    if (!srcChip || srcChip.getAttribute("aria-disabled") === "true") {
      showToast("⚠ Ô này đang khóa hoặc chỉ đọc.", "warn", false);
      return;
    }
    var nextTd = findNextDayCell(srcChip);
    if (!nextTd) {
      showToast("⚠ Không có ngày kế tiếp đang mở khóa trong tuần này.", "warn", false);
      return;
    }
    var srcTd = srcChip.closest("td.lich-cell");
    var srcDate = srcTd ? srcTd.getAttribute("data-date") : "";
    var assignmentId = srcChip.getAttribute("data-assignment-id");
    var targetVersionId = nextTd.getAttribute("data-version-id");
    var targetShiftCode = nextTd.getAttribute("data-shift-code");
    var targetDate = nextTd.getAttribute("data-date");
    if (!assignmentId || !targetVersionId || !targetShiftCode || !targetDate) return;
    if (srcDate) {
      var d0 = new Date(srcDate + "T00:00:00Z");
      var d1 = new Date(targetDate + "T00:00:00Z");
      if (Math.round((d1.getTime() - d0.getTime()) / 86400000) !== 1) {
        showToast("⚠ Ngày kế tiếp (+1) đang khóa hoặc không hợp lệ — hủy Copy.", "warn", false);
        return;
      }
    }
    performMove({
      assignment_id: assignmentId,
      target_version_id: targetVersionId,
      target_shift_code: targetShiftCode,
      target_date: targetDate,
      copy_mode: true,
    }, "USER");
  }

  function initInteractiveExtras() {
    var activeQf = window.__pmkActiveQf || "all";

    function updateQuickFilterCounts() {
      var bar = document.getElementById("lich-quick-filters");
      if (!bar) return;
      var table = document.querySelector("table.lich-matrix");
      if (!table) return;
      var allChips = table.querySelectorAll(".lich-chip");
      var overlapCnt = table.querySelectorAll(".lich-chip.lich-chip-warn").length;
      var shortCnt = table.querySelectorAll("td.lich-cell.is-hc-short").length;
      var psCnt = table.querySelectorAll(".lich-chip .lich-flag-dot.is-ps").length;
      var flagsCnt = table.querySelectorAll(".lich-chip:has(.lich-flag-dot.is-early, .lich-flag-dot.is-late, .lich-flag-dot.is-note)").length;
      var map = { all: allChips.length, overlap: overlapCnt, short: shortCnt, ps: psCnt, flags: flagsCnt };
      Object.keys(map).forEach(function (k) {
        var el = bar.querySelector('[data-qf-cnt="' + k + '"]');
        if (el) el.textContent = "(" + map[k] + ")";
      });
    }

    var QF_STORAGE_KEY = "pmk_lich_qf_v1";
    function readSavedQf() {
      try {
        var v = window.sessionStorage.getItem(QF_STORAGE_KEY) || "all";
        return ["all", "overlap", "short", "ps", "flags"].indexOf(v) >= 0 ? v : "all";
      } catch (_e) {
        return "all";
      }
    }

    function applyQuickFilter(mode) {
      activeQf = ["all", "overlap", "short", "ps", "flags"].indexOf(mode) >= 0 ? mode : "all";
      window.__pmkActiveQf = activeQf;
      try {
        window.sessionStorage.setItem(QF_STORAGE_KEY, activeQf);
      } catch (_e) {
        // ignore storage errors
      }
      var bar = document.getElementById("lich-quick-filters");
      if (bar) {
        bar.querySelectorAll("[data-lich-qf]").forEach(function (btn) {
          btn.classList.toggle("ui-active", btn.getAttribute("data-lich-qf") === activeQf);
        });
      }
      var table = document.querySelector("table.lich-matrix");
      if (!table) return;
      table.classList.remove("qf-overlap", "qf-short", "qf-ps", "qf-flags");
      if (activeQf !== "all") table.classList.add("qf-" + activeQf);
      table.querySelectorAll(".lich-chip").forEach(function (chip) {
        chip.classList.remove("is-qf-hit");
        if (activeQf === "overlap" && chip.classList.contains("lich-chip-warn")) chip.classList.add("is-qf-hit");
        if (activeQf === "ps" && chip.querySelector(".lich-flag-dot.is-ps")) chip.classList.add("is-qf-hit");
        if (activeQf === "flags" && chip.querySelector(".lich-flag-dot.is-early, .lich-flag-dot.is-late, .lich-flag-dot.is-note")) chip.classList.add("is-qf-hit");
      });
      table.querySelectorAll("tbody tr").forEach(function (tr) {
        if (activeQf === "short") {
          tr.classList.toggle("is-qf-row-dim", !tr.querySelector("td.lich-cell.is-hc-short"));
        } else {
          tr.classList.remove("is-qf-row-dim");
        }
      });
      updateQuickFilterCounts();
    }

    window.__pmkRefreshQuickFilters = function () {
      var barInit = document.getElementById("lich-return-bar");
      var hasFocusJump = barInit && (barInit.getAttribute("data-focus-emp") || "").trim() !== "";
      if (hasFocusJump && !window.__pmkActiveQf) {
        applyQuickFilter("all");
        return;
      }
      applyQuickFilter(window.__pmkActiveQf || readSavedQf());
    };
    window.__pmkRefreshQuickFilters();

    function hideCtxMenu() {
      var m = document.getElementById("lich-ctx-menu");
      if (m) m.hidden = true;
    }

    function ensureCtxMenu() {
      var m = document.getElementById("lich-ctx-menu");
      if (m) return m;
      m = document.createElement("div");
      m.id = "lich-ctx-menu";
      m.className = "lich-ctx-menu";
      m.setAttribute("role", "menu");
      m.hidden = true;
      document.body.appendChild(m);
      return m;
    }

    if (window.__pmkExtrasBound) return;
    window.__pmkExtrasBound = true;

    // 1. Quick-filter toolbar clicks
    document.addEventListener("click", function (evt) {
      var qfBtn = evt.target && evt.target.closest ? evt.target.closest("[data-lich-qf]") : null;
      if (qfBtn) {
        evt.preventDefault();
        applyQuickFilter(qfBtn.getAttribute("data-lich-qf") || "all");
        return;
      }
      var menu = document.getElementById("lich-ctx-menu");
      if (menu && !menu.hidden && !menu.contains(evt.target)) {
        hideCtxMenu();
      }
    });

    // 2. Alt+Click quick copy to next day
    document.addEventListener("click", function (evt) {
      if (!evt.altKey) return;
      var chip = evt.target && evt.target.closest ? evt.target.closest(".lich-chip[data-assignment-id]") : null;
      if (!chip) return;
      evt.preventDefault();
      evt.stopPropagation();
      copyChipToNextDay(chip);
    }, true);

    // 3. Live hover spotlight across whole week for same employee
    var hoveredEmp = "";
    document.addEventListener("pointerover", function (evt) {
      var chip = evt.target && evt.target.closest ? evt.target.closest("table.lich-matrix .lich-chip[data-emp-code]") : null;
      if (!chip) return;
      var code = (chip.getAttribute("data-emp-code") || "").toUpperCase();
      if (!code || code === hoveredEmp) return;
      hoveredEmp = code;
      var table = chip.closest("table.lich-matrix");
      if (!table) return;
      table.classList.add("has-hover-emp");
      table.querySelectorAll(".lich-chip[data-emp-code]").forEach(function (c) {
        c.classList.toggle("is-hover-same", (c.getAttribute("data-emp-code") || "").toUpperCase() === code);
      });
    });
    document.addEventListener("pointerout", function (evt) {
      var fromChip = evt.target && evt.target.closest ? evt.target.closest("table.lich-matrix .lich-chip[data-emp-code]") : null;
      if (!fromChip) return;
      var toChip = evt.relatedTarget && evt.relatedTarget.closest ? evt.relatedTarget.closest("table.lich-matrix .lich-chip[data-emp-code]") : null;
      if (toChip && (toChip.getAttribute("data-emp-code") || "").toUpperCase() === hoveredEmp) return;
      hoveredEmp = "";
      document.querySelectorAll("table.lich-matrix.has-hover-emp").forEach(function (t) {
        t.classList.remove("has-hover-emp");
        t.querySelectorAll(".lich-chip.is-hover-same").forEach(function (c) {
          c.classList.remove("is-hover-same");
        });
      });
    });

    // 4. Right-click quick-action context menu on employee chip
    document.addEventListener("contextmenu", function (evt) {
      var chip = evt.target && evt.target.closest ? evt.target.closest("table.lich-matrix .lich-chip[data-assignment-id]") : null;
      if (!chip) return;
      evt.preventDefault();
      var code = (chip.getAttribute("data-emp-code") || "").trim();
      var name = (chip.getAttribute("data-emp-name") || code).trim();
      var td = chip.closest("td.lich-cell");
      var dateIso = td ? (td.getAttribute("data-date") || td.getAttribute("data-cell-date") || "") : "";
      var isLocked = chip.getAttribute("aria-disabled") === "true";
      var hasNext = !!findNextDayCell(chip);
      var menu = ensureCtxMenu();
      menu.innerHTML = "";

      var head = document.createElement("div");
      head.className = "lich-ctx-head";
      head.textContent = name + " · " + code + (dateIso ? " · " + dateIso : "");
      menu.appendChild(head);

      function addAction(label, onClick, disabled) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "lich-ctx-item";
        b.textContent = label;
        if (disabled) b.disabled = true;
        b.addEventListener("click", function () {
          hideCtxMenu();
          onClick();
        });
        menu.appendChild(b);
      }

      addAction("✎ Sửa / Đổi NV / Xóa", function () { chip.click(); }, isLocked);
      addAction("⧉ Copy sang ngày mai (+1)", function () { copyChipToNextDay(chip); }, isLocked || !hasNext);
      addAction("◎ Soi NV này cả tuần", function () {
        var inp = document.getElementById("lich-emp-spotlight");
        if (inp) {
          inp.value = name + " (" + code + ")";
          inp.dispatchEvent(new Event("input", { bubbles: true }));
          inp.focus();
        }
      }, false);
      if (dateIso) {
        var a = document.createElement("a");
        a.className = "lich-ctx-item";
        a.href = "/duyet-cong/so-bo?tab=all&date_from=" + encodeURIComponent(dateIso) +
          "&date_to=" + encodeURIComponent(dateIso) +
          "&hl_emp=" + encodeURIComponent(code) +
          "&hl_date=" + encodeURIComponent(dateIso);
        a.textContent = "↗ Sơ duyệt ngày " + dateIso;
        a.addEventListener("click", hideCtxMenu);
        menu.appendChild(a);
      }

      menu.hidden = false;
      var mw = menu.offsetWidth || 220;
      var mh = menu.offsetHeight || 160;
      var lx = Math.min(Math.max(8, evt.clientX), window.innerWidth - mw - 8);
      var ty = Math.min(Math.max(8, evt.clientY), window.innerHeight - mh - 8);
      menu.style.left = Math.round(lx) + "px";
      menu.style.top = Math.round(ty) + "px";
    });

    // 5. Keyboard shortcuts on /lich
    document.addEventListener("keydown", function (evt) {
      var tag = (evt.target && evt.target.tagName) ? evt.target.tagName.toLowerCase() : "";
      var typing = tag === "input" || tag === "textarea" || tag === "select" || (evt.target && evt.target.isContentEditable);
      if (evt.key === "Escape") {
        hideCtxMenu();
        if (window.__pmkActiveQf && window.__pmkActiveQf !== "all") {
          applyQuickFilter("all");
        }
        return;
      }
      if (typing || evt.metaKey || evt.ctrlKey || evt.altKey) return;
      if (evt.key === "/") {
        var spot = document.getElementById("lich-emp-spotlight");
        if (spot) {
          evt.preventDefault();
          spot.focus();
          spot.select();
        }
        return;
      }
      if (evt.key === "ArrowLeft") {
        var prevArrow = document.querySelectorAll(".lich-wk-arrow")[0];
        if (prevArrow) { evt.preventDefault(); prevArrow.click(); }
        return;
      }
      if (evt.key === "ArrowRight") {
        var nextArrow = document.querySelectorAll(".lich-wk-arrow")[1];
        if (nextArrow) { evt.preventDefault(); nextArrow.click(); }
        return;
      }
      if (evt.key >= "1" && evt.key <= "4") {
        var brCode = "CN" + evt.key;
        var brLink = document.querySelector('.lich-branches .lich-branch-btn[href*="branch=' + brCode + '"]');
        if (brLink) { evt.preventDefault(); brLink.click(); }
      }
    });
  }

  function boot() {
    syncUndoButton(loadUndoStack().length);
    restoreLastChipHighlight();
    initDragDrop();
    initSpotlight();
    initCalendarPicker();
    initJumpSessionBar();
    initInteractiveExtras();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
