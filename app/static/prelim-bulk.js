/* CSP-safe Select All, bulk count & grouped column picker for Prelim Review */
(function () {
  "use strict";

  var PRESETS = {
    timing: [
      "attendanceDate", "branchCode", "employeeNickName", "shiftCode",
      "startLocal", "endLocal", "punch1", "punch2", "punch3", "punch4",
      "lateInMin", "earlyOutMin", "lateOutMin", "punchStatusFlag"
    ],
    payroll: [
      "attendanceDate", "branchCode", "employeeCode", "employeeNickName",
      "shiftCode", "totalWorkingMin", "dayMin", "nightMin", "otMin",
      "totalManDay", "extraShiftFlag"
    ]
  };

  function updateBulkCount() {
    var boxes = document.querySelectorAll(".pr-bulk-chk");
    var checked = 0;
    boxes.forEach(function (b) { if (b.checked) checked += 1; });
    var btn = document.getElementById("pr-bulk-submit");
    if (btn) {
      btn.textContent = "✓ Duyệt đã chọn (" + checked + ")";
      btn.disabled = checked === 0;
    }
    var master = document.getElementById("pr-select-all");
    if (master && boxes.length > 0) master.checked = checked === boxes.length;
  }

  function updateColCount() {
    var boxes = document.querySelectorAll(".pr-col-chk-input");
    if (!boxes.length) return;
    var checked = 0;
    boxes.forEach(function (b) { if (b.checked) checked += 1; });
    var out = document.getElementById("pr-col-selected-count");
    if (out) out.textContent = "Đang chọn: " + checked + " / " + boxes.length;
  }

  function normText(s) {
    return (s || "")
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/đ/g, "d");
  }

  document.addEventListener("change", function (evt) {
    var el = evt.target;
    if (!el) return;
    if (el.id === "pr-select-all") {
      document.querySelectorAll(".pr-bulk-chk").forEach(function (b) { b.checked = el.checked; });
      updateBulkCount();
      return;
    }
    if (el.classList && el.classList.contains("pr-bulk-chk")) {
      updateBulkCount();
      return;
    }
    if (el.classList && el.classList.contains("pr-col-chk-input")) {
      updateColCount();
    }
  });

  document.addEventListener("input", function (evt) {
    var el = evt.target;
    if (!el || el.id !== "pr-col-search") return;
    var q = normText(el.value.trim());
    document.querySelectorAll(".pr-col-group").forEach(function (grp) {
      var visible = 0;
      grp.querySelectorAll(".pr-col-picker-item").forEach(function (item) {
        var hay = normText(item.getAttribute("data-col-search") || item.textContent);
        var show = !q || hay.indexOf(q) !== -1;
        item.hidden = !show;
        if (show) visible += 1;
      });
      grp.hidden = visible === 0;
    });
  });

  document.addEventListener("click", function (evt) {
    var groupBtn = evt.target.closest("[data-pr-group-toggle]");
    if (groupBtn) {
      var gid = groupBtn.getAttribute("data-pr-group-toggle");
      var mode = groupBtn.getAttribute("data-mode");
      var grpBoxes = document.querySelectorAll('.pr-col-chk-input[data-group="' + gid + '"]');
      grpBoxes.forEach(function (b) { b.checked = (mode === "all"); });
      updateColCount();
      return;
    }
    var btn = evt.target.closest("[data-pr-cols-action]");
    if (!btn) return;
    var action = btn.getAttribute("data-pr-cols-action");
    var boxes = document.querySelectorAll(".pr-col-chk-input");
    if (action === "all") {
      boxes.forEach(function (b) { b.checked = true; });
    } else if (action === "none") {
      boxes.forEach(function (b) { b.checked = false; });
    } else if (action === "default") {
      boxes.forEach(function (b) { b.checked = b.getAttribute("data-default") === "1"; });
    } else if (PRESETS[action]) {
      var wanted = PRESETS[action];
      boxes.forEach(function (b) { b.checked = wanted.indexOf(b.value) !== -1; });
    }
    updateColCount();
  });

  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape") {
      var picker = document.querySelector(".pr-col-picker[open]");
      if (picker) picker.removeAttribute("open");
    }
  });
})();
