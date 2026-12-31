/* Smart search autocomplete + print/CSV actions for /my (CSP-safe, zero inline handlers) */
(function () {
  "use strict";

  function norm(s) {
    return (s || "")
      .toString()
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/đ/g, "d")
      .trim();
  }

  function initMySearch() {
    var input = document.getElementById("my-emp-search");
    var hidden = document.getElementById("my-emp-code");
    var list = document.getElementById("my-emp-suggest");
    var dataEl = document.getElementById("my-emp-options-data");
    var form = document.getElementById("my-filter-form");
    if (!input || !hidden || !list || !dataEl || !form) return;

    var options = [];
    try {
      options = JSON.parse(dataEl.textContent || "[]");
    } catch (_e) {
      return;
    }

    var activeIdx = -1;
    var currentMatches = [];

    function go(code) {
      hidden.value = code;
      form.submit();
    }

    function render(qRaw) {
      var q = norm(qRaw);
      currentMatches = options.filter(function (o) {
        if (!q) return o.approvedShifts > 0;
        var hay = norm(
          [o.employeeCode, o.displayName, o.employeeNickName, o.branchCode, o.deptName].join(" ")
        );
        return hay.indexOf(q) !== -1;
      }).slice(0, 14);

      if (!currentMatches.length) {
        list.innerHTML = '<div class="my-suggest-empty">Không tìm thấy nhân viên phù hợp.</div>';
        list.hidden = false;
        activeIdx = -1;
        return;
      }

      activeIdx = 0;
      list.innerHTML = "";
      currentMatches.forEach(function (o, idx) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "my-suggest-item" + (idx === activeIdx ? " is-active" : "");
        btn.dataset.code = o.employeeCode;
        btn.setAttribute("role", "option");

        var main = document.createElement("span");
        main.className = "my-suggest-main";
        var nick = o.employeeNickName || o.displayName || o.employeeCode;
        main.textContent = nick + (o.displayName && o.displayName !== nick ? " · " + o.displayName : "");

        var meta = document.createElement("span");
        meta.className = "my-suggest-meta";
        var cnt = o.approvedShifts > 0 ? o.approvedShifts + " ca duyệt" : "Chưa có ca duyệt";
        meta.textContent = o.employeeCode + " · " + (o.branchCode || "—") + " · " + cnt;

        btn.appendChild(main);
        btn.appendChild(meta);
        btn.addEventListener("mousedown", function (ev) {
          ev.preventDefault();
          go(o.employeeCode);
        });
        list.appendChild(btn);
      });
      list.hidden = false;
    }

    function syncActive() {
      var items = list.querySelectorAll(".my-suggest-item");
      items.forEach(function (el, i) {
        el.classList.toggle("is-active", i === activeIdx);
      });
      if (items[activeIdx]) items[activeIdx].scrollIntoView({ block: "nearest" });
    }

    input.addEventListener("focus", function () {
      render(input.value);
    });
    input.addEventListener("input", function () {
      hidden.value = "";
      render(input.value);
      filterGrid();
    });

    var tbody = document.getElementById("my-emp-tbody");
    var emptyMsg = document.getElementById("my-grid-empty");
    var branchPills = document.querySelectorAll(".my-branch-pill");
    var selectedBranch = "ALL";

    function filterGrid() {
      if (!tbody) return;
      var q = norm(input.value);
      var visible = 0;
      tbody.querySelectorAll(".my-emp-row").forEach(function (row) {
        var b = row.dataset.branch || "";
        var hay = norm(row.dataset.search || "");
        var okBranch = selectedBranch === "ALL" || b === selectedBranch;
        var okText = !q || hay.indexOf(q) !== -1;
        var show = okBranch && okText;
        row.hidden = !show;
        if (show) visible += 1;
      });
      if (emptyMsg) emptyMsg.hidden = visible > 0;
    }

    if (tbody) {
      tbody.querySelectorAll(".my-emp-row").forEach(function (row) {
        row.addEventListener("click", function (ev) {
          if (ev.target.closest("a, button")) return;
          var href = row.dataset.href;
          if (href) window.location.href = href;
        });
      });
    }

    branchPills.forEach(function (pill) {
      pill.addEventListener("click", function () {
        selectedBranch = pill.dataset.branch || "ALL";
        branchPills.forEach(function (p) {
          var active = p === pill;
          p.classList.toggle("is-active", active);
          p.setAttribute("aria-selected", active ? "true" : "false");
        });
        filterGrid();
      });
    });
    input.addEventListener("keydown", function (ev) {
      if (list.hidden && (ev.key === "ArrowDown" || ev.key === "ArrowUp")) {
        render(input.value);
        return;
      }
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        if (currentMatches.length) {
          activeIdx = (activeIdx + 1) % currentMatches.length;
          syncActive();
        }
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        if (currentMatches.length) {
          activeIdx = (activeIdx - 1 + currentMatches.length) % currentMatches.length;
          syncActive();
        }
      } else if (ev.key === "Enter") {
        if (!list.hidden && currentMatches[activeIdx]) {
          ev.preventDefault();
          go(currentMatches[activeIdx].employeeCode);
        }
      } else if (ev.key === "Escape") {
        list.hidden = true;
      }
    });
    document.addEventListener("click", function (ev) {
      if (!form.contains(ev.target)) {
        list.hidden = true;
      }
    });

    // Clear hidden code if user submits empty search box
    form.addEventListener("submit", function () {
      var v = input.value.trim();
      if (!hidden.value && v) {
        var exact = options.find(function (o) {
          return norm(o.employeeCode) === norm(v);
        });
        hidden.value = exact ? exact.employeeCode : v.toUpperCase();
      }
    });
  }

  function initMyActions() {
    var printBtn = document.getElementById("my-print-btn");
    if (printBtn) {
      printBtn.addEventListener("click", function () {
        window.print();
      });
    }
    var monthSel = document.getElementById("my-month-select");
    if (monthSel && monthSel.form) {
      monthSel.addEventListener("change", function () {
        monthSel.form.submit();
      });
    }
    var csvBtn = document.getElementById("my-csv-btn");
    if (csvBtn) {
      csvBtn.addEventListener("click", function () {
        var table = document.getElementById("my-detail-table");
        if (!table) return;
        var rows = [];
        table.querySelectorAll("tr").forEach(function (tr) {
          var cols = [];
          tr.querySelectorAll("th, td").forEach(function (cell) {
            var t = (cell.innerText || "").replace(/\s+/g, " ").trim().replace(/"/g, '""');
            cols.push('"' + t + '"');
          });
          if (cols.length) rows.push(cols.join(","));
        });
        var blob = new Blob(["\uFEFF" + rows.join("\n")], { type: "text/csv;charset=utf-8;" });
        var url = URL.createObjectURL(blob);
        var a = document.createElement("a");
        a.href = url;
        a.download = "gio-lam-da-duyet-" + (csvBtn.dataset.emp || "pmk") + ".csv";
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    initMySearch();
    initMyActions();
  });
})();
