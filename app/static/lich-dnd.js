/* CSP-safe Drag & Drop (MOVE / Alt+COPY + Undo) & Employee Spotlight for /lich.
 * Zero inline style=, zero external dependencies.
 */
(function () {
  "use strict";

  var UNDO_KEY = "pmk_lich_last_move";
  var dragChip = null;

  function getCsrf() {
    var el = document.querySelector('input[name="csrf_token"]');
    return el ? el.value : "";
  }

  function showToast(msg, kind, undoPayload) {
    var t = document.getElementById("lich-toast");
    if (!t) return;
    t.textContent = "";
    t.className = "lich-toast lich-toast-" + (kind || "ok");
    var span = document.createElement("span");
    span.textContent = msg;
    t.appendChild(span);
    if (undoPayload) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "lich-undo-btn";
      btn.textContent = "↺ Hoàn tác";
      btn.addEventListener("click", function () {
        sessionStorage.removeItem(UNDO_KEY);
        performMove(undoPayload, false);
      });
      t.appendChild(btn);
    }
  }

  function performMove(payload, saveUndo) {
    var body = {
      csrf_token: getCsrf(),
      assignment_id: Number(payload.assignment_id),
      target_version_id: Number(payload.target_version_id),
      target_shift_code: String(payload.target_shift_code),
      target_date: String(payload.target_date),
      copy_mode: payload.copy_mode ? "1" : "0"
    };

    fetch("/api/lich/cell/move", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data || !data.ok) {
          showToast("⚠ " + ((data && data.error) || "Không thể di chuyển ca."), "err", null);
          return;
        }
        if (data.actionCode === "NOOP") return;
        if (saveUndo && data.actionCode === "MOVE") {
          sessionStorage.setItem(UNDO_KEY, JSON.stringify({
            label: "Đã chuyển " + (data.employeeNickName || data.employeeCode) + " → " + data.targetShiftCode + " (" + data.targetDate + ")" + (data.overlapCount > 0 ? " · ⚠ Trùng ca" : ""),
            undo: {
              assignment_id: data.newAssignmentId,
              target_version_id: data.sourceVersionId,
              target_shift_code: data.sourceShiftCode,
              target_date: data.sourceDate,
              copy_mode: false
            }
          }));
        } else if (saveUndo && data.actionCode === "COPY") {
          sessionStorage.setItem(UNDO_KEY, JSON.stringify({
            label: "Đã sao chép " + (data.employeeNickName || data.employeeCode) + " → " + data.targetShiftCode + " (" + data.targetDate + ")" + (data.overlapCount > 0 ? " · ⚠ Trùng ca" : ""),
            undo: null
          }));
        }
        window.location.reload();
      })
      .catch(function () {
        showToast("⚠ Lỗi kết nối khi di chuyển ca.", "err", null);
      });
  }

  function restoreLastMoveToast() {
    var raw = sessionStorage.getItem(UNDO_KEY);
    if (!raw) return;
    sessionStorage.removeItem(UNDO_KEY);
    try {
      var info = JSON.parse(raw);
      if (info && info.label) {
        showToast(info.label, info.label.indexOf("⚠") >= 0 ? "warn" : "ok", info.undo || null);
      }
    } catch (_e) {
      /* ignore malformed */
    }
  }

  function initDragDrop() {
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
      }, true);
    });
  }

  function initSpotlight() {
    var input = document.getElementById("lich-emp-spotlight");
    if (!input) return;
    input.addEventListener("input", function () {
      var q = (input.value || "").trim().toLowerCase();
      var chips = document.querySelectorAll(".lich-matrix .lich-chip");
      for (var i = 0; i < chips.length; i++) {
        var c = chips[i];
        if (!q) {
          c.classList.remove("is-spot-match", "is-spot-dim");
          continue;
        }
        var hay = (
          (c.getAttribute("data-emp-code") || "") + " " +
          (c.getAttribute("data-emp-name") || "") + " " +
          (c.textContent || "")
        ).toLowerCase();
        if (hay.indexOf(q) >= 0) {
          c.classList.add("is-spot-match");
          c.classList.remove("is-spot-dim");
        } else {
          c.classList.add("is-spot-dim");
          c.classList.remove("is-spot-match");
        }
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      restoreLastMoveToast();
      initDragDrop();
      initSpotlight();
    });
  } else {
    restoreLastMoveToast();
    initDragDrop();
    initSpotlight();
  }
})();
