/* CSP-safe Select All, bulk count, grouped column picker, frozen offsets & Excel-grade filter popups */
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

  function normText(s) {
    return (s || "")
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/đ/g, "d");
  }

  function updateBulkCount() {
    var boxes = document.querySelectorAll(".pr-bulk-chk");
    var checked = 0;
    var pendingChecked = 0;
    boxes.forEach(function (b) {
      if (b.checked) {
        checked += 1;
        if (b.getAttribute("data-is-pending") === "1") pendingChecked += 1;
      }
    });
    var btn = document.getElementById("pr-bulk-submit");
    if (btn) {
      btn.textContent = "✓ Duyệt đã chọn (" + pendingChecked + ")";
      btn.disabled = pendingChecked === 0;
    }
    var qbar = document.getElementById("pr-bulk-quick-form");
    var qcnt = document.getElementById("pr-bulk-quick-count");
    if (qbar) qbar.hidden = checked === 0;
    if (qcnt) qcnt.textContent = "Đã chọn " + checked + " dòng";
    var master = document.getElementById("pr-select-all");
    if (master && boxes.length > 0) master.checked = checked === boxes.length;
  }

  document.addEventListener("submit", function (evt) {
    var form = evt.target;
    if (!form || form.id !== "pr-bulk-quick-form") return;
    var items = [];
    document.querySelectorAll(".pr-bulk-chk:checked").forEach(function (b) {
      items.push({
        employee_code: b.getAttribute("data-emp-code") || "",
        attendance_date: b.getAttribute("data-att-date") || "",
        shift_code: b.getAttribute("data-shift-code") || "",
        expected_rev: b.getAttribute("data-rev") || ""
      });
    });
    if (!items.length) {
      evt.preventDefault();
      return;
    }
    var out = document.getElementById("pr-bulk-quick-items");
    if (out) out.value = JSON.stringify(items);
  });

  document.addEventListener("click", function (evt) {
    var clr = evt.target && evt.target.closest ? evt.target.closest("#pr-bulk-quick-clear") : null;
    if (!clr) return;
    document.querySelectorAll(".pr-bulk-chk:checked").forEach(function (b) { b.checked = false; });
    var master = document.getElementById("pr-select-all");
    if (master) master.checked = false;
    updateBulkCount();
  });

  function updateColCount() {
    var boxes = document.querySelectorAll(".pr-col-chk-input");
    if (!boxes.length) return;
    var checked = 0;
    boxes.forEach(function (b) { if (b.checked) checked += 1; });
    var out = document.getElementById("pr-col-selected-count");
    if (out) out.textContent = "Đang chọn: " + checked + " / " + boxes.length;
  }

  function updateCfCount(pop) {
    if (!pop) return;
    var checked = 0;
    pop.querySelectorAll(".pr-cf-chk").forEach(function (b) {
      if (b.checked) checked += 1;
    });
    var badge = pop.querySelector(".pr-cf-count");
    if (badge) badge.textContent = checked + " đã chọn";
  }

  function positionCfPanel(pop) {
    var summary = pop.querySelector("summary");
    var panel = pop.querySelector(".pr-cf-panel");
    if (!summary || !panel) return;
    var rect = summary.getBoundingClientRect();
    var pw = Math.min(290, window.innerWidth - 16);
    panel.style.width = pw + "px";
    var ph = panel.offsetHeight || 340;

    var left = rect.left;
    if (left + pw > window.innerWidth - 8) {
      left = window.innerWidth - pw - 8;
    }
    if (left < 8) left = 8;

    var top = rect.bottom + 6;
    if (top + ph > window.innerHeight - 8) {
      var above = rect.top - ph - 6;
      top = above >= 8 ? above : Math.max(8, window.innerHeight - ph - 8);
    }
    panel.style.left = Math.round(left) + "px";
    panel.style.top = Math.round(top) + "px";

    var search = panel.querySelector(".pr-cf-search");
    if (search) {
      setTimeout(function () { search.focus(); }, 0);
    }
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
    if (el.classList && el.classList.contains("pr-cf-chk")) {
      updateCfCount(el.closest(".pr-cf-pop"));
    }
  });

  document.addEventListener("input", function (evt) {
    var el = evt.target;
    if (!el) return;
    if (el.id === "pr-col-search") {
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
      return;
    }
    if (el.classList && el.classList.contains("pr-cf-search")) {
      var pop = el.closest(".pr-cf-pop");
      if (!pop) return;
      var q2 = normText(el.value.trim());
      pop.querySelectorAll(".pr-cf-opt").forEach(function (opt) {
        var hay = normText(opt.getAttribute("data-cf-text") || opt.textContent);
        opt.hidden = Boolean(q2) && hay.indexOf(q2) === -1;
      });
    }
  });

  document.addEventListener("click", function (evt) {
    var closeBtn = evt.target.closest("[data-pr-cf-close]");
    if (closeBtn) {
      var p = closeBtn.closest(".pr-cf-pop");
      if (p) p.removeAttribute("open");
      return;
    }
    var selBtn = evt.target.closest("[data-pr-cf-select]");
    if (selBtn) {
      var pop = selBtn.closest(".pr-cf-pop");
      if (!pop) return;
      var mode = selBtn.getAttribute("data-pr-cf-select");
      pop.querySelectorAll(".pr-cf-opt").forEach(function (opt) {
        var chk = opt.querySelector(".pr-cf-chk");
        if (!chk) return;
        if (mode === "visible" && !opt.hidden) chk.checked = true;
        if (mode === "none") chk.checked = false;
      });
      updateCfCount(pop);
      return;
    }
    var clearBtn = evt.target.closest("[data-pr-cf-clear]");
    if (clearBtn) {
      var fname = clearBtn.getAttribute("data-pr-cf-clear");
      document.querySelectorAll('[form="pr-col-filter-form"][name="' + fname + '"]').forEach(function (inp) {
        inp.checked = false;
      });
      var cfForm = document.getElementById("pr-col-filter-form");
      if (cfForm) cfForm.submit();
      return;
    }
    var groupBtn = evt.target.closest("[data-pr-group-toggle]");
    if (groupBtn) {
      var gid = groupBtn.getAttribute("data-pr-group-toggle");
      var gmode = groupBtn.getAttribute("data-mode");
      document.querySelectorAll('.pr-col-chk-input[data-group="' + gid + '"]').forEach(function (b) {
        b.checked = (gmode === "all");
      });
      updateColCount();
      return;
    }
    var btn = evt.target.closest("[data-pr-cols-action]");
    if (btn) {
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
      return;
    }
    // Click outside closes open filter popovers
    document.querySelectorAll(".pr-cf-pop[open]").forEach(function (openPop) {
      if (!openPop.contains(evt.target)) openPop.removeAttribute("open");
    });
  });

  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape") {
      document.querySelectorAll(".pr-col-picker[open], .pr-cf-pop[open]").forEach(function (el) {
        el.removeAttribute("open");
      });
    }
  });

  document.addEventListener("toggle", function (evt) {
    var el = evt.target;
    if (!el || !el.classList || !el.classList.contains("pr-cf-pop") || !el.open) return;
    document.querySelectorAll(".pr-cf-pop[open]").forEach(function (other) {
      if (other !== el) other.removeAttribute("open");
    });
    updateCfCount(el);
    positionCfPanel(el);
    var list = el.querySelector(".pr-cf-list");
    if (list && list.dataset.cfLoaded === "0" && list.dataset.cfUrl && !list.dataset.cfLoading) {
      list.dataset.cfLoading = "1";
      var existing = new Set();
      list.querySelectorAll(".pr-cf-chk").forEach(function (chk) { existing.add(chk.value); });
      fetch(list.dataset.cfUrl, { credentials: "same-origin" })
        .then(function (resp) { return resp.ok ? resp.text() : ""; })
        .then(function (html) {
          if (!html) return;
          var tmp = document.createElement("div");
          tmp.innerHTML = html;
          Array.prototype.slice.call(tmp.children).forEach(function (node) {
            var chk = node.querySelector(".pr-cf-chk");
            if (chk && existing.has(chk.value)) return;
            list.appendChild(node);
          });
          list.dataset.cfLoaded = "1";
          updateCfCount(el);
          positionCfPanel(el);
        })
        .catch(function () { /* keep currently rendered values */ })
        .finally(function () { delete list.dataset.cfLoading; });
    }
  }, true);

  function repositionOpenCf() {
    var openPop = document.querySelector(".pr-cf-pop[open]");
    if (openPop) positionCfPanel(openPop);
  }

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

  function applyLichChangedHighlights() {
    var CHANGED_KEY = "pmk_lich_changed_rows_v1";
    var TTL_MS = 24 * 3600 * 1000;
    var banner = document.getElementById("pr-lich-changed-banner");
    var txt = document.getElementById("pr-lich-changed-text");
    var list = [];
    try {
      var raw = window.localStorage.getItem(CHANGED_KEY);
      var parsed = raw ? JSON.parse(raw) : [];
      var now = Date.now();
      if (Array.isArray(parsed)) {
        list = parsed.filter(function (it) {
          return it && it.emp && it.date && (now - Number(it.ts || 0) < TTL_MS);
        });
      }
    } catch (_e) {
      list = [];
    }
    var changedSet = {};
    list.forEach(function (it) {
      changedSet[String(it.emp).toUpperCase() + "|" + String(it.date).slice(0, 10)] = true;
    });

    var matchedRows = [];
    document.querySelectorAll("tbody tr[data-emp-code][data-att-date]").forEach(function (tr) {
      var key = (tr.getAttribute("data-emp-code") || "").toUpperCase() + "|" + (tr.getAttribute("data-att-date") || "").slice(0, 10);
      if (!changedSet[key]) return;
      tr.classList.add("pr-row-lich-changed");
      matchedRows.push(tr);
      var actionCell = tr.querySelector(".pr-action-cell");
      if (actionCell && !actionCell.querySelector(".pr-lich-changed-badge")) {
        var badge = document.createElement("span");
        badge.className = "pr-lich-changed-badge";
        badge.textContent = "↻ Đã sửa từ Lịch";
        actionCell.insertBefore(badge, actionCell.firstChild);
      }
    });

    if (banner && txt) {
      if (matchedRows.length > 0) {
        banner.hidden = false;
        txt.textContent = "✓ Có " + matchedRows.length + " dòng vừa được thay đổi từ Lịch (đánh dấu xanh lá).";
      } else {
        banner.hidden = true;
      }
    }

    var jumpBtn = document.getElementById("pr-lich-changed-jump");
    if (jumpBtn && !jumpBtn.dataset.bound) {
      jumpBtn.dataset.bound = "1";
      jumpBtn.addEventListener("click", function () {
        var first = document.querySelector("tbody tr.pr-row-lich-changed");
        if (first) first.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    }
    var clearBtn = document.getElementById("pr-lich-changed-clear");
    if (clearBtn && !clearBtn.dataset.bound) {
      clearBtn.dataset.bound = "1";
      clearBtn.addEventListener("click", function () {
        try {
          window.localStorage.removeItem(CHANGED_KEY);
        } catch (_e) {
          /* ignore */
        }
        document.querySelectorAll("tbody tr.pr-row-lich-changed").forEach(function (tr) {
          tr.classList.remove("pr-row-lich-changed");
        });
        document.querySelectorAll(".pr-lich-changed-badge").forEach(function (b) {
          if (b.parentNode) b.parentNode.removeChild(b);
        });
        if (banner) banner.hidden = true;
      });
    }
  }

  function focusReturnedRow() {
    var qs = new URLSearchParams(window.location.search || "");
    var hlEmp = (qs.get("hl_emp") || "").trim().toUpperCase();
    var hlDate = (qs.get("hl_date") || "").trim().slice(0, 10);
    var targets = [];
    if (hlEmp) {
      document.querySelectorAll("tbody tr[data-emp-code][data-att-date]").forEach(function (row) {
        var re = (row.getAttribute("data-emp-code") || "").toUpperCase();
        var rd = (row.getAttribute("data-att-date") || "").slice(0, 10);
        if (re === hlEmp && (!hlDate || rd === hlDate)) {
          targets.push(row);
        }
      });
    }
    var h = window.location.hash || "";
    if (!targets.length && h && h.indexOf("#pr-row-") === 0) {
      var id = decodeURIComponent(h.slice(1));
      var hashTr = document.getElementById(id);
      if (hashTr) targets.push(hashTr);
    }
    if (!targets.length) return;
    document.querySelectorAll("tr.pr-row-return-flash").forEach(function (el) {
      el.classList.remove("pr-row-return-flash");
    });
    targets.forEach(function (row) {
      row.classList.add("pr-row-return-flash");
    });
    var first = targets[0];
    setTimeout(function () {
      first.scrollIntoView({ behavior: "auto", block: "center" });
    }, 80);
    // Keep highlight visible until user interacts with another row
    document.addEventListener("click", function clearOnOtherRow(evt) {
      var clickedTr = evt.target && evt.target.closest ? evt.target.closest("tbody tr[id^='pr-row-']") : null;
      if (clickedTr && targets.indexOf(clickedTr) === -1) {
        targets.forEach(function (row) {
          row.classList.remove("pr-row-return-flash");
        });
        document.removeEventListener("click", clearOnOtherRow);
      }
    });
  }

  function initSeamlessAutoFilter() {
    var searchTimer = null;

    function buildFilterUrl(form) {
      var fd = new FormData(form);
      var qs = new URLSearchParams();
      fd.forEach(function (v, k) {
        if (typeof v === "string" && v.trim() !== "") {
          qs.append(k, v.trim());
        }
      });
      var action = form.getAttribute("action") || "/duyet-cong/so-bo";
      var qstr = qs.toString();
      return qstr ? action + "?" + qstr : action;
    }

    function swapPrelimSmooth(url) {
      var shell = document.querySelector("section.pr-cmd-shell");
      if (shell) shell.setAttribute("aria-busy", "true");
      var prevX = window.scrollX;
      var prevY = window.scrollY;
      fetch(url, { credentials: "same-origin" })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.text();
        })
        .then(function (html) {
          var doc = new DOMParser().parseFromString(html, "text/html");
          var oMain = document.querySelector("main");
          var nMain = doc.querySelector("main");
          if (!oMain || !nMain) {
            window.location.href = url;
            return;
          }
          var activeEl = document.activeElement;
          var activeName = activeEl && activeEl.getAttribute ? activeEl.getAttribute("name") : "";
          var selStart = activeEl && typeof activeEl.selectionStart === "number" ? activeEl.selectionStart : null;
          oMain.innerHTML = nMain.innerHTML;
          if (doc.title) document.title = doc.title;
          window.history.replaceState({}, "", url);
          applyFrozenOffsets();
          applyLichChangedHighlights();
          applySavedRowHighlights();
          updateBulkCount();
          if (window.htmx && typeof window.htmx.process === "function") {
            window.htmx.process(oMain);
          }
          if (activeName) {
            var restored = oMain.querySelector('.pr-filter-form [name="' + activeName + '"]');
            if (restored && typeof restored.focus === "function") {
              restored.focus();
              if (selStart !== null && typeof restored.setSelectionRange === "function") {
                try { restored.setSelectionRange(selStart, selStart); } catch (_e) { /* ignore */ }
              }
            }
          }
          window.scrollTo(prevX, prevY);
        })
        .catch(function () {
          window.location.href = url;
        });
    }

    document.addEventListener("change", function (evt) {
      var el = evt.target;
      if (!el || !el.closest) return;
      var form = el.closest("form.pr-filter-form");
      if (!form) return;
      if (el.name === "date_from" || el.name === "date_to" || el.name === "branch" || el.type === "checkbox") {
        swapPrelimSmooth(buildFilterUrl(form));
      }
    });

    document.addEventListener("input", function (evt) {
      var el = evt.target;
      if (!el || el.name !== "q" || !el.closest) return;
      var form = el.closest("form.pr-filter-form");
      if (!form) return;
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(function () {
        swapPrelimSmooth(buildFilterUrl(form));
      }, 320);
    });

    document.addEventListener("submit", function (evt) {
      var form = evt.target;
      if (!form || !form.classList || !form.classList.contains("pr-filter-form")) return;
      evt.preventDefault();
      if (searchTimer) clearTimeout(searchTimer);
      swapPrelimSmooth(buildFilterUrl(form));
    });

    // Seamless tab / group / triage / sort links on /duyet-cong/so-bo
    document.addEventListener("click", function (evt) {
      if (evt.button !== 0 || evt.metaKey || evt.ctrlKey || evt.shiftKey) return;
      var a = evt.target && evt.target.closest ? evt.target.closest('section.pr-cmd-shell a[href^="/duyet-cong/so-bo"], table.pr-table thead a[href^="/duyet-cong/so-bo"]') : null;
      if (!a) return;
      var href = a.getAttribute("href") || "";
      if (!href) return;
      evt.preventDefault();
      swapPrelimSmooth(href);
    });
  }

  var SAVED_SESSION_KEY = "pmk_pr_saved_rows_v1";

  function applySavedRowHighlights() {
    var saved = {};
    try {
      var raw = window.sessionStorage.getItem(SAVED_SESSION_KEY);
      if (raw) saved = JSON.parse(raw) || {};
    } catch (_e) {
      saved = {};
    }
    document.querySelectorAll("tbody tr[data-emp-code][data-att-date]").forEach(function (tr) {
      var emp = (tr.getAttribute("data-emp-code") || "").toUpperCase();
      var dt = (tr.getAttribute("data-att-date") || "").slice(0, 10);
      var key = emp + "|" + dt;
      var form = tr.querySelector("form.pr-inline-form");
      var shiftInp = form ? form.querySelector('input[name="shift_code"]') : null;
      var shiftKey = shiftInp ? key + "|" + (shiftInp.value || "") : key;
      if (!saved[shiftKey] && !saved[key]) return;
      tr.classList.add("pr-row-saved");
      var actionCell = tr.querySelector(".pr-action-cell");
      if (actionCell && !actionCell.querySelector(".pr-saved-badge")) {
        var badge = document.createElement("span");
        badge.className = "pr-saved-badge";
        badge.textContent = "✓ Đã lưu";
        actionCell.insertBefore(badge, actionCell.firstChild);
      }
    });
  }

  document.addEventListener("submit", function (evt) {
    var form = evt.target;
    if (!form || !form.classList) return;
    var isInline = form.classList.contains("pr-inline-form");
    var isModal = form.classList.contains("pr-modal-form");
    if (!isInline && !isModal) return;
    if (isModal && (!evt.submitter || evt.submitter.value !== "save_draft")) return;
    if (isInline && evt.submitter && evt.submitter.name === "quick_code") return;
    var empInp = form.querySelector('input[name="employee_code"]');
    var dtInp = form.querySelector('input[name="attendance_date"]');
    var shiftInp = form.querySelector('input[name="shift_code"]');
    if (!empInp || !dtInp) return;
    var emp = (empInp.value || "").trim().toUpperCase();
    var dt = (dtInp.value || "").trim().slice(0, 10);
    var sh = shiftInp ? (shiftInp.value || "").trim() : "";
    if (!emp || !dt) return;
    var key = emp + "|" + dt + (sh ? "|" + sh : "");
    try {
      var raw = window.sessionStorage.getItem(SAVED_SESSION_KEY);
      var saved = raw ? JSON.parse(raw) || {} : {};
      saved[key] = Date.now();
      window.sessionStorage.setItem(SAVED_SESSION_KEY, JSON.stringify(saved));
    } catch (_e) {
      // Ignore storage errors
    }
  });

  function initEditModal() {
    var backdrop = document.getElementById("pr-edit-modal-backdrop");
    var host = document.getElementById("pr-edit-modal-host");
    if (!backdrop || !host) return;

    function updateModalPunchCount() {
      var badge = document.getElementById("pr-modal-active-count");
      if (!badge) return;
      var kept = host.querySelectorAll(".pr-mp-keep:checked").length;
      var addInp = host.querySelector('input[name="add_punch_time"]');
      var total = kept + (addInp && addInp.value ? 1 : 0);
      var expRaw = badge.getAttribute("data-expected-punches");
      var exp = (expRaw && /^\d+$/.test(expRaw)) ? parseInt(expRaw, 10) : null;
      var ok;
      var label;
      if (exp !== null) {
        ok = (total === exp);
        if (total === exp) {
          label = "Đang dùng: " + total + " / " + exp + " lượt ✓ Khớp chuẩn";
        } else if (total > exp) {
          label = "Đang dùng: " + total + " / " + exp + " lượt ⚠ Dư " + (total - exp) + " lượt";
        } else {
          label = "Đang dùng: " + total + " / " + exp + " lượt ⚠ Thiếu " + (exp - total) + " lượt";
        }
      } else {
        ok = (total === 2 || total === 4);
        label = "Đang dùng: " + total + " lượt " + (ok ? "✓" : "⚠");
      }
      badge.textContent = label;
      badge.classList.toggle("is-ok", ok);
      badge.classList.toggle("is-warn", !ok);
    }

    var PIN_KEY = "pmk_pr_modal_pinned_v1";
    var currentModalUrl = "";

    function isPinned() {
      try {
        return window.localStorage.getItem(PIN_KEY) === "1";
      } catch (_e) {
        return false;
      }
    }

    function syncPinUI() {
      var pinned = isPinned();
      backdrop.classList.toggle("is-pinned", pinned);
      var pinBtn = host.querySelector("[data-pr-modal-pin]");
      if (pinBtn) {
        pinBtn.classList.toggle("is-pinned", pinned);
        pinBtn.setAttribute("aria-pressed", pinned ? "true" : "false");
        pinBtn.textContent = pinned ? "📌" : "📍";
        pinBtn.title = pinned ? "Bỏ ghim cửa sổ" : "Ghim cửa sổ";
        pinBtn.setAttribute("aria-label", pinBtn.title);
      }
    }

    function closeModal() {
      backdrop.hidden = true;
      backdrop.classList.remove("is-pinned");
      host.innerHTML = "";
    }

    document.addEventListener("click", function (evt) {
      var openBtn = evt.target && evt.target.closest ? evt.target.closest(".pr-open-edit-modal") : null;
      if (openBtn) {
        var url = openBtn.getAttribute("data-modal-url") || "";
        if (!url) return;
        currentModalUrl = url;
        backdrop.hidden = false;
        host.innerHTML = '<div class="pr-modal-card"><p class="muted">Đang tải dữ liệu...</p></div>';
        fetch(url, { credentials: "same-origin" })
          .then(function (r) {
            if (!r.ok) throw new Error("HTTP " + r.status);
            return r.text();
          })
          .then(function (html) {
            host.innerHTML = html;
            updateModalPunchCount();
            syncPinUI();
          })
          .catch(function (err) {
            var card = document.createElement("div");
            card.className = "pr-modal-card";
            var msg = document.createElement("p");
            msg.className = "muted";
            msg.textContent = "Không tải được popup (" + String(err) + ").";
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn lich-ctl-btn";
            btn.setAttribute("data-pr-modal-close", "");
            btn.textContent = "Đóng";
            card.appendChild(msg);
            card.appendChild(btn);
            host.textContent = "";
            host.appendChild(card);
          });
        return;
      }
      var pinClick = evt.target && evt.target.closest ? evt.target.closest("[data-pr-modal-pin]") : null;
      if (pinClick) {
        var next = !isPinned();
        try {
          window.localStorage.setItem(PIN_KEY, next ? "1" : "0");
        } catch (_e) {
          // ignore
        }
        syncPinUI();
        return;
      }
      var undoBtn = evt.target && evt.target.closest ? evt.target.closest(".pr-mp-undo-btn") : null;
      if (undoBtn) {
        var form = host.querySelector("form.pr-modal-form");
        if (!form) return;
        var csrfInp = form.querySelector('input[name="csrf_token"]');
        var retInp = form.querySelector('input[name="return_to"]');
        var params = new URLSearchParams();
        params.set("csrf_token", csrfInp ? csrfInp.value : "");
        params.set("adjustment_key", undoBtn.getAttribute("data-adj-key") || "");
        params.set("expected_revision", undoBtn.getAttribute("data-adj-rev") || "1");
        params.set("return_to", retInp ? retInp.value : "/duyet-cong/so-bo");
        undoBtn.disabled = true;
        undoBtn.textContent = "Đang hoàn tác...";
        fetch("/api/duyet-cong/edit-modal-undo", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: params.toString(),
          credentials: "same-origin",
        })
          .then(function (r) {
            if (!r.ok) throw new Error("HTTP " + r.status);
            if (currentModalUrl) {
              return fetch(currentModalUrl, { credentials: "same-origin" }).then(function (mr) {
                if (!mr.ok) throw new Error("HTTP " + mr.status);
                return mr.text();
              });
            }
            window.location.reload();
            return null;
          })
          .then(function (html) {
            if (html) {
              host.innerHTML = html;
              updateModalPunchCount();
              syncPinUI();
            }
          })
          .catch(function () {
            undoBtn.disabled = false;
            undoBtn.textContent = "↩ Hoàn tác";
          });
        return;
      }
      if (evt.target === backdrop && !isPinned()) {
        closeModal();
        return;
      }
      if (evt.target && evt.target.closest && evt.target.closest("[data-pr-modal-close]")) {
        closeModal();
      }
    });

    host.addEventListener("change", function (evt) {
      if (evt.target && (evt.target.classList.contains("pr-mp-keep") || evt.target.name === "add_punch_time")) {
        updateModalPunchCount();
      }
    });

    document.addEventListener("keydown", function (evt) {
      if (evt.key === "Escape" && !backdrop.hidden) {
        closeModal();
      }
    });

    // Drag anywhere per UI_COMPONENT_STANDARD Section 6
    var dragState = null;
    host.addEventListener("pointerdown", function (evt) {
      if (evt.button !== 0) return;
      if (evt.target.closest("button, a, input, select, textarea, label")) return;
      var card = host.querySelector(".pr-modal-card");
      if (!card) return;
      var rect = card.getBoundingClientRect();
      card.classList.add("is-dragging");
      card.style.position = "fixed";
      card.style.margin = "0";
      card.style.left = rect.left + "px";
      card.style.top = rect.top + "px";
      dragState = {
        card: card,
        dx: evt.clientX - rect.left,
        dy: evt.clientY - rect.top,
      };
    });
    window.addEventListener("pointermove", function (evt) {
      if (!dragState) return;
      var c = dragState.card;
      var maxL = Math.max(8, window.innerWidth - c.offsetWidth - 8);
      var maxT = Math.max(8, window.innerHeight - c.offsetHeight - 8);
      var nextL = Math.min(maxL, Math.max(8, evt.clientX - dragState.dx));
      var nextT = Math.min(maxT, Math.max(8, evt.clientY - dragState.dy));
      c.style.left = nextL + "px";
      c.style.top = nextT + "px";
    });
    window.addEventListener("pointerup", function () {
      if (!dragState) return;
      dragState.card.classList.remove("is-dragging");
      dragState = null;
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      applyFrozenOffsets();
      applyLichChangedHighlights();
      applySavedRowHighlights();
      focusReturnedRow();
      initSeamlessAutoFilter();
      initEditModal();
    });
  } else {
    applyFrozenOffsets();
    applyLichChangedHighlights();
    applySavedRowHighlights();
    focusReturnedRow();
    initSeamlessAutoFilter();
    initEditModal();
  }
  window.addEventListener("load", applyFrozenOffsets);
  window.addEventListener("resize", function () {
    applyFrozenOffsets();
    repositionOpenCf();
  });
  window.addEventListener("scroll", repositionOpenCf, true);

  // Persist last-used column selection in localStorage as a mirror of the server cookie.
  var COL_STORE_KEY = "pmk_cols:" + window.location.pathname;
  document.addEventListener("submit", function (evt) {
    var form = evt.target;
    if (!form || !form.classList || !form.classList.contains("pr-col-picker-panel")) return;
    var chosen = [];
    form.querySelectorAll(".pr-col-chk-input:checked").forEach(function (inp) {
      chosen.push(inp.value);
    });
    if (!chosen.length) return;
    try {
      window.localStorage.setItem(COL_STORE_KEY, chosen.join(","));
    } catch (_err) {
      // Ignore storage quota/privacy mode errors; cookie still persists selection.
    }
  });
})();
