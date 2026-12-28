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
      return;
    }
    if (el.classList && el.classList.contains("pr-col-filter-select")) {
      var form = document.getElementById("pr-col-filter-form");
      if (form) form.submit();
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
    var clearBtn = evt.target.closest("[data-pr-cf-clear]");
    if (clearBtn) {
      var fname = clearBtn.getAttribute("data-pr-cf-clear");
      var inp = document.querySelector('[form="pr-col-filter-form"][name="' + fname + '"]');
      if (inp) inp.value = "";
      var cfForm = document.getElementById("pr-col-filter-form");
      if (cfForm) cfForm.submit();
      return;
    }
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
      document.querySelectorAll(".pr-col-picker[open], .pr-cf-pop[open]").forEach(function (el) {
        el.removeAttribute("open");
      });
    }
  });

  // Close other column filter popovers when opening a new one
  document.addEventListener("toggle", function (evt) {
    var el = evt.target;
    if (!el || !el.classList || !el.classList.contains("pr-cf-pop") || !el.open) return;
    document.querySelectorAll(".pr-cf-pop[open]").forEach(function (other) {
      if (other !== el) other.removeAttribute("open");
    });
  }, true);

  function applyFrozenOffsets() {
    var table = document.querySelector(".pr-table");
    if (!table) return;
    var headerRows = table.querySelectorAll("thead tr");
    if (!headerRows.length) return;
    var firstRow = headerRows[0];
    var ths = firstRow.children;
    var leftPx = 0;
    var offsets = [];
    for (var i = 0; i < ths.length; i++) {
      var th = ths[i];
      if (!th.classList.contains("is-frozen")) continue;
      offsets.push({ idx: i, left: leftPx });
      th.style.left = leftPx + "px";
      leftPx += Math.round(th.getBoundingClientRect().width);
    }
    if (!offsets.length) return;
    var topPx = 0;
    headerRows.forEach(function (tr) {
      for (var j = 0; j < tr.children.length; j++) {
        tr.children[j].style.top = topPx + "px";
      }
      offsets.forEach(function (o) {
        var cell = tr.children[o.idx];
        if (cell && cell.classList.contains("is-frozen")) {
          cell.style.left = o.left + "px";
        }
      });
      topPx += Math.round(tr.getBoundingClientRect().height);
    });
    var rows = table.querySelectorAll("tbody tr");
    rows.forEach(function (tr) {
      offsets.forEach(function (o) {
        var td = tr.children[o.idx];
        if (td && td.classList.contains("is-frozen")) {
          td.style.left = o.left + "px";
        }
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", applyFrozenOffsets);
  } else {
    applyFrozenOffsets();
  }
  window.addEventListener("load", applyFrozenOffsets);
  window.addEventListener("resize", applyFrozenOffsets);
})();
