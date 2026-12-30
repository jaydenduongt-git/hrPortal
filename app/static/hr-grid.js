/* PMK Foods — Unified World-Class Grid Enhancement (CSP-safe)
 * Automatically adds to every standard data <table> (and HTMX-swapped partials):
 *   - Single-row sticky header (border-collapse: separate)
 *   - Smart client-side sort (number, date, Vietnamese text) with ↑/↓/⇅
 *   - Compact ▾ filter button per header -> viewport-clamped position:fixed
 *     Excel-style multi-select distinct value popup with auto-focus search
 * Opt out with data-grid="off" or data-grid="server" (e.g., Prelim Review).
 */
(function () {
  "use strict";

  var SKIP_CLASSES = ["lich-matrix", "treegrid", "nested-grid", "matrix-table"];
  var POP_ID = "hr-grid-active-pop";
  var activeState = null; // { table, colIdx, btn, panel }

  function normText(s) {
    return (s || "")
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/đ/g, "d")
      .trim();
  }

  function cellText(tr, colIdx) {
    var cell = tr.children[colIdx];
    if (!cell) return "";
    return (cell.textContent || "").replace(/\s+/g, " ").trim();
  }

  function shouldSkip(table) {
    if (!table || table.getAttribute("data-hr-grid-init") === "1") return true;
    var mode = (table.getAttribute("data-grid") || "").toLowerCase();
    if (mode === "off" || mode === "server") return true;
    for (var i = 0; i < SKIP_CLASSES.length; i++) {
      if (table.classList.contains(SKIP_CLASSES[i])) return true;
    }
    var thead = table.querySelector("thead");
    var tbody = table.querySelector("tbody");
    if (!thead || !tbody) return true;
    var headRows = thead.querySelectorAll("tr");
    if (headRows.length !== 1) return true;
    return false;
  }

  function parseComparable(raw) {
    var s = (raw || "").trim();
    if (!s || s === "—" || s === "-") return { t: 3, v: "" };
    // ISO date YYYY-MM-DD
    if (/^\d{4}-\d{2}-\d{2}/.test(s)) {
      var ts = Date.parse(s.slice(0, 10));
      if (!isNaN(ts)) return { t: 1, v: ts };
    }
    // VN date DD/MM or DD/MM/YYYY
    var dm = /^(\d{1,2})\/(\d{1,2})(?:\/(\d{4}))?$/.exec(s);
    if (dm) {
      var yr = dm[3] ? parseInt(dm[3], 10) : 2026;
      return { t: 1, v: new Date(yr, parseInt(dm[2], 10) - 1, parseInt(dm[1], 10)).getTime() };
    }
    // Numeric (strip trailing 'p', '%', '+', commas)
    var numStr = s.replace(/[+%,\s]/g, "").replace(/p$/i, "");
    if (/^-?\d+(?:\.\d+)?$/.test(numStr)) {
      return { t: 0, v: parseFloat(numStr) };
    }
    return { t: 2, v: normText(s) };
  }

  function closePopup() {
    var old = document.getElementById(POP_ID);
    if (old && old.parentNode) old.parentNode.removeChild(old);
    activeState = null;
  }

  function getTableState(table) {
    if (!table._hrGrid) {
      table._hrGrid = {
        sortCol: -1,
        sortDir: "asc",
        filters: {} // colIdx -> Set<string> ("__EMPTY__" allowed)
      };
    }
    return table._hrGrid;
  }

  function applyFiltersAndSort(table) {
    var st = getTableState(table);
    var tbody = table.querySelector("tbody");
    if (!tbody) return;
    var rows = Array.from(tbody.querySelectorAll("tr")).filter(function (r) {
      return !r.classList.contains("hr-grid-empty-row");
    });

    // Sort
    if (st.sortCol >= 0) {
      var col = st.sortCol;
      var mult = st.sortDir === "desc" ? -1 : 1;
      rows.sort(function (a, b) {
        var ca = parseComparable(cellText(a, col));
        var cb = parseComparable(cellText(b, col));
        if (ca.t !== cb.t) return (ca.t - cb.t) * mult;
        if (ca.v < cb.v) return -1 * mult;
        if (ca.v > cb.v) return 1 * mult;
        return 0;
      });
      rows.forEach(function (r) { tbody.appendChild(r); });
    }

    // Filter
    var filterKeys = Object.keys(st.filters);
    var visibleCount = 0;
    rows.forEach(function (r) {
      if (r.children.length <= 1) return;
      var show = true;
      for (var i = 0; i < filterKeys.length; i++) {
        var ck = parseInt(filterKeys[i], 10);
        var wanted = st.filters[ck];
        if (!wanted || wanted.size === 0) continue;
        var val = cellText(r, ck);
        var empty = !val || val === "—";
        if (empty) {
          if (!wanted.has("__EMPTY__")) { show = false; break; }
        } else if (!wanted.has(val)) {
          show = false; break;
        }
      }
      r.hidden = !show;
      if (show) visibleCount += 1;
    });

    // Empty state row
    var emptyRow = tbody.querySelector(".hr-grid-empty-row");
    if (visibleCount === 0) {
      if (!emptyRow) {
        var thCount = table.querySelectorAll("thead tr th").length || 1;
        emptyRow = document.createElement("tr");
        emptyRow.className = "hr-grid-empty-row";
        var td = document.createElement("td");
        td.colSpan = thCount;
        td.className = "muted lich-empty-row";
        td.textContent = "Không có dòng nào khớp bộ lọc cột.";
        emptyRow.appendChild(td);
        tbody.appendChild(emptyRow);
      }
    } else if (emptyRow && emptyRow.parentNode) {
      emptyRow.parentNode.removeChild(emptyRow);
    }

    // Sync header indicator badges
    var ths = table.querySelectorAll("thead tr th");
    for (var j = 0; j < ths.length; j++) {
      var arrow = ths[j].querySelector(".hr-grid-sort-arrow");
      if (arrow) {
        if (st.sortCol === j) {
          arrow.textContent = st.sortDir === "asc" ? "↑" : "↓";
          arrow.classList.add("is-active");
        } else {
          arrow.textContent = "⇅";
          arrow.classList.remove("is-active");
        }
      }
      var fbtn = ths[j].querySelector(".hr-grid-cf-btn");
      if (fbtn) {
        var hasF = st.filters[j] && st.filters[j].size > 0;
        fbtn.classList.toggle("is-filtered", Boolean(hasF));
      }
    }
  }

  function openFilterPopup(table, colIdx, labelText, btn) {
    if (activeState && activeState.table === table && activeState.colIdx === colIdx) {
      closePopup();
      return;
    }
    closePopup();
    var st = getTableState(table);
    var existing = st.filters[colIdx] ? new Set(st.filters[colIdx]) : new Set();

    // Gather distinct values from all rows in tbody
    var tbody = table.querySelector("tbody");
    var valSet = new Set();
    var hasEmpty = false;
    Array.from(tbody.querySelectorAll("tr")).forEach(function (r) {
      if (r.classList.contains("hr-grid-empty-row") || r.children.length <= 1) return;
      var v = cellText(r, colIdx);
      if (!v || v === "—") {
        hasEmpty = true;
      } else {
        valSet.add(v);
      }
    });
    var distinctVals = Array.from(valSet).sort(function (a, b) {
      return a.localeCompare(b, "vi");
    });

    var panel = document.createElement("div");
    panel.id = POP_ID;
    panel.className = "pr-cf-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Lọc " + labelText);

    // Header
    var head = document.createElement("div");
    head.className = "pr-cf-head";
    var title = document.createElement("span");
    title.className = "pr-cf-title";
    title.textContent = "Lọc: " + labelText;
    var xBtn = document.createElement("button");
    xBtn.type = "button";
    xBtn.className = "pr-cf-close";
    xBtn.setAttribute("aria-label", "Đóng");
    xBtn.textContent = "✕";
    xBtn.addEventListener("click", closePopup);
    head.appendChild(title);
    head.appendChild(xBtn);
    panel.appendChild(head);

    // Search box
    var search = document.createElement("input");
    search.type = "search";
    search.className = "pr-cf-search";
    search.placeholder = "🔍 Tìm nhanh giá trị…";
    search.autocomplete = "off";
    panel.appendChild(search);

    // Quick row + count badge
    var quick = document.createElement("div");
    quick.className = "pr-cf-quick";
    var selAllBtn = document.createElement("button");
    selAllBtn.type = "button";
    selAllBtn.className = "pr-link-btn";
    selAllBtn.textContent = "Chọn tất cả (đang hiện)";
    var dot = document.createElement("span");
    dot.className = "muted";
    dot.textContent = "·";
    var selNoneBtn = document.createElement("button");
    selNoneBtn.type = "button";
    selNoneBtn.className = "pr-link-btn";
    selNoneBtn.textContent = "Bỏ chọn";
    var countBadge = document.createElement("span");
    countBadge.className = "pr-cf-count";
    quick.appendChild(selAllBtn);
    quick.appendChild(dot);
    quick.appendChild(selNoneBtn);
    quick.appendChild(countBadge);
    panel.appendChild(quick);

    // Scrollable checkbox list
    var list = document.createElement("div");
    list.className = "pr-cf-list";

    function addOption(val, display, isItalic) {
      var lbl = document.createElement("label");
      lbl.className = "pr-cf-opt";
      lbl.setAttribute("data-cf-text", display);
      var chk = document.createElement("input");
      chk.type = "checkbox";
      chk.className = "pr-cf-chk";
      chk.value = val;
      chk.checked = existing.has(val);
      chk.addEventListener("change", syncCount);
      var sp = document.createElement("span");
      if (isItalic) {
        var em = document.createElement("em");
        em.className = "muted";
        em.textContent = display;
        sp.appendChild(em);
      } else {
        sp.textContent = display;
      }
      lbl.appendChild(chk);
      lbl.appendChild(sp);
      list.appendChild(lbl);
    }

    if (hasEmpty) addOption("__EMPTY__", "(Trống)", true);
    distinctVals.forEach(function (v) { addOption(v, v, false); });
    panel.appendChild(list);

    function syncCount() {
      var n = 0;
      list.querySelectorAll(".pr-cf-chk").forEach(function (c) { if (c.checked) n += 1; });
      countBadge.textContent = n + " đã chọn";
    }
    syncCount();

    search.addEventListener("input", function () {
      var q = normText(search.value);
      list.querySelectorAll(".pr-cf-opt").forEach(function (opt) {
        var hay = normText(opt.getAttribute("data-cf-text"));
        opt.hidden = Boolean(q) && hay.indexOf(q) === -1;
      });
    });

    selAllBtn.addEventListener("click", function () {
      list.querySelectorAll(".pr-cf-opt").forEach(function (opt) {
        var chk = opt.querySelector(".pr-cf-chk");
        if (chk && !opt.hidden) chk.checked = true;
      });
      syncCount();
    });
    selNoneBtn.addEventListener("click", function () {
      list.querySelectorAll(".pr-cf-chk").forEach(function (chk) { chk.checked = false; });
      syncCount();
    });

    // Footer actions
    var actions = document.createElement("div");
    actions.className = "pr-cf-actions";
    var clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "btn pr-btn-xs";
    clearBtn.textContent = "Xoá lọc cột";
    clearBtn.addEventListener("click", function () {
      delete st.filters[colIdx];
      applyFiltersAndSort(table);
      closePopup();
    });
    var applyBtn = document.createElement("button");
    applyBtn.type = "button";
    applyBtn.className = "btn btn-primary pr-btn-xs";
    applyBtn.textContent = "✓ Áp dụng";
    applyBtn.addEventListener("click", function () {
      var chosen = new Set();
      list.querySelectorAll(".pr-cf-chk").forEach(function (c) {
        if (c.checked) chosen.add(c.value);
      });
      if (chosen.size > 0) {
        st.filters[colIdx] = chosen;
      } else {
        delete st.filters[colIdx];
      }
      applyFiltersAndSort(table);
      closePopup();
    });
    actions.appendChild(clearBtn);
    actions.appendChild(applyBtn);
    panel.appendChild(actions);

    document.body.appendChild(panel);
    activeState = { table: table, colIdx: colIdx, btn: btn, panel: panel };
    positionPopup(btn, panel);
    setTimeout(function () { search.focus(); }, 0);
  }

  function positionPopup(btn, panel) {
    var rect = btn.getBoundingClientRect();
    var pw = Math.min(290, window.innerWidth - 16);
    panel.style.width = pw + "px";
    var ph = panel.offsetHeight || 330;
    var left = rect.left;
    if (left + pw > window.innerWidth - 8) left = window.innerWidth - pw - 8;
    if (left < 8) left = 8;
    var top = rect.bottom + 6;
    if (top + ph > window.innerHeight - 8) {
      var above = rect.top - ph - 6;
      top = above >= 8 ? above : Math.max(8, window.innerHeight - ph - 8);
    }
    panel.style.left = Math.round(left) + "px";
    panel.style.top = Math.round(top) + "px";
  }

  function enhanceTable(table) {
    if (shouldSkip(table)) return;
    table.setAttribute("data-hr-grid-init", "1");
    table.classList.add("hr-grid-table");

    var ths = table.querySelectorAll("thead tr th");
    ths.forEach(function (th, colIdx) {
      if (th.querySelector("input[type='checkbox']") && !th.textContent.trim()) return;
      var labelText = (th.textContent || "").replace(/\s+/g, " ").trim();
      if (!labelText) return;
      // Skip action columns with no filterable data
      if (/^(thao tác|hành động|quyết định)/i.test(labelText)) return;

      var hasExistingLink = Boolean(th.querySelector("a, button"));
      var wrap = document.createElement("div");
      wrap.className = "hr-grid-th-inner";

      if (hasExistingLink) {
        while (th.firstChild) wrap.appendChild(th.firstChild);
      } else {
        var sortBtn = document.createElement("button");
        sortBtn.type = "button";
        sortBtn.className = "hr-grid-sort-btn";
        sortBtn.title = "Sắp xếp theo " + labelText;
        var spanTxt = document.createElement("span");
        spanTxt.textContent = labelText;
        var arrow = document.createElement("span");
        arrow.className = "hr-grid-sort-arrow";
        arrow.textContent = "⇅";
        sortBtn.appendChild(spanTxt);
        sortBtn.appendChild(arrow);
        sortBtn.addEventListener("click", function () {
          var st = getTableState(table);
          if (st.sortCol === colIdx) {
            st.sortDir = st.sortDir === "asc" ? "desc" : "asc";
          } else {
            st.sortCol = colIdx;
            st.sortDir = "asc";
          }
          applyFiltersAndSort(table);
        });
        while (th.firstChild) th.removeChild(th.firstChild);
        wrap.appendChild(sortBtn);
      }

      var fbtn = document.createElement("button");
      fbtn.type = "button";
      fbtn.className = "hr-grid-cf-btn";
      fbtn.title = "Lọc cột " + labelText;
      fbtn.setAttribute("aria-label", "Lọc cột " + labelText);
      fbtn.textContent = "▾";
      fbtn.addEventListener("click", function (evt) {
        evt.stopPropagation();
        openFilterPopup(table, colIdx, labelText, fbtn);
      });
      wrap.appendChild(fbtn);
      th.appendChild(wrap);
    });
  }

  function enhanceMultiSelect(sel) {
    if (!sel || sel.getAttribute("data-ms-init") === "1") return;
    sel.setAttribute("data-ms-init", "1");
    sel.classList.add("ui-ms-hidden-select");
    sel.disabled = true; // prevent duplicate empty submission; hidden inputs carry selected values

    var name = sel.getAttribute("name") || "";
    var placeholder = sel.getAttribute("data-placeholder") || "Tất cả";
    var opts = Array.from(sel.querySelectorAll("option")).map(function (o) {
      return { value: o.value, label: (o.textContent || o.value).trim(), selected: o.selected };
    });

    var wrap = document.createElement("div");
    wrap.className = "ui-ms-wrap";
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ui-ms-btn";
    var lbl = document.createElement("span");
    lbl.className = "ui-ms-btn-label";
    var caret = document.createElement("span");
    caret.className = "ui-ms-caret";
    caret.textContent = "▾";
    btn.appendChild(lbl);
    btn.appendChild(caret);
    wrap.appendChild(btn);

    var hiddenBox = document.createElement("div");
    wrap.appendChild(hiddenBox);

    function selectedItems() {
      return opts.filter(function (o) { return o.selected; });
    }

    function syncInputsAndLabel() {
      hiddenBox.innerHTML = "";
      var chosen = selectedItems();
      chosen.forEach(function (o) {
        var inp = document.createElement("input");
        inp.type = "hidden";
        inp.name = name;
        inp.value = o.value;
        hiddenBox.appendChild(inp);
      });
      if (chosen.length === 0) {
        lbl.textContent = placeholder;
        btn.classList.remove("is-filtered");
      } else if (chosen.length <= 2) {
        lbl.textContent = chosen.map(function (o) { return o.value || o.label; }).join(", ");
        btn.classList.add("is-filtered");
      } else {
        lbl.textContent = chosen.length + " đã chọn";
        btn.classList.add("is-filtered");
      }
    }
    syncInputsAndLabel();

    btn.addEventListener("click", function (evt) {
      evt.stopPropagation();
      if (activeState && activeState.btn === btn) {
        closePopup();
        return;
      }
      closePopup();
      var panel = document.createElement("div");
      panel.id = POP_ID;
      panel.className = "pr-cf-panel";
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-label", placeholder);

      var head = document.createElement("div");
      head.className = "pr-cf-head";
      var title = document.createElement("span");
      title.className = "pr-cf-title";
      title.textContent = "Chọn nhiều: " + placeholder;
      var xBtn = document.createElement("button");
      xBtn.type = "button";
      xBtn.className = "pr-cf-close";
      xBtn.textContent = "✕";
      xBtn.addEventListener("click", closePopup);
      head.appendChild(title);
      head.appendChild(xBtn);
      panel.appendChild(head);

      var search = document.createElement("input");
      search.type = "search";
      search.className = "pr-cf-search";
      search.placeholder = "🔍 Tìm nhanh…";
      search.autocomplete = "off";
      panel.appendChild(search);

      var quick = document.createElement("div");
      quick.className = "pr-cf-quick";
      var selAll = document.createElement("button");
      selAll.type = "button";
      selAll.className = "pr-link-btn";
      selAll.textContent = "Chọn tất cả";
      var dot = document.createElement("span");
      dot.className = "muted";
      dot.textContent = "·";
      var selNone = document.createElement("button");
      selNone.type = "button";
      selNone.className = "pr-link-btn";
      selNone.textContent = "Bỏ chọn";
      var countBadge = document.createElement("span");
      countBadge.className = "pr-cf-count";
      quick.appendChild(selAll);
      quick.appendChild(dot);
      quick.appendChild(selNone);
      quick.appendChild(countBadge);
      panel.appendChild(quick);

      var list = document.createElement("div");
      list.className = "pr-cf-list";
      var draft = new Set(selectedItems().map(function (o) { return o.value; }));

      function syncDraftCount() {
        countBadge.textContent = draft.size + " đã chọn";
      }
      syncDraftCount();

      opts.forEach(function (o) {
        var item = document.createElement("label");
        item.className = "pr-cf-opt";
        item.setAttribute("data-cf-text", o.label + " " + o.value);
        var chk = document.createElement("input");
        chk.type = "checkbox";
        chk.className = "pr-cf-chk";
        chk.checked = draft.has(o.value);
        chk.addEventListener("change", function () {
          if (chk.checked) draft.add(o.value);
          else draft.delete(o.value);
          syncDraftCount();
        });
        var sp = document.createElement("span");
        sp.textContent = o.label;
        item.appendChild(chk);
        item.appendChild(sp);
        list.appendChild(item);
      });
      panel.appendChild(list);

      search.addEventListener("input", function () {
        var q = normText(search.value);
        list.querySelectorAll(".pr-cf-opt").forEach(function (item) {
          item.hidden = Boolean(q) && normText(item.getAttribute("data-cf-text")).indexOf(q) === -1;
        });
      });
      selAll.addEventListener("click", function () {
        list.querySelectorAll(".pr-cf-opt").forEach(function (item, idx) {
          var chk = item.querySelector(".pr-cf-chk");
          if (chk && !item.hidden) {
            chk.checked = true;
            draft.add(opts[idx].value);
          }
        });
        syncDraftCount();
      });
      selNone.addEventListener("click", function () {
        draft.clear();
        list.querySelectorAll(".pr-cf-chk").forEach(function (chk) { chk.checked = false; });
        syncDraftCount();
      });

      var actions = document.createElement("div");
      actions.className = "pr-cf-actions";
      var clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "btn pr-btn-xs";
      clearBtn.textContent = "Xoá chọn";
      clearBtn.addEventListener("click", function () {
        opts.forEach(function (o) { o.selected = false; });
        syncInputsAndLabel();
        closePopup();
        if (sel.form) sel.form.submit();
      });
      var applyBtn = document.createElement("button");
      applyBtn.type = "button";
      applyBtn.className = "btn btn-primary pr-btn-xs";
      applyBtn.textContent = "✓ Áp dụng";
      applyBtn.addEventListener("click", function () {
        opts.forEach(function (o) { o.selected = draft.has(o.value); });
        syncInputsAndLabel();
        closePopup();
        if (sel.form) sel.form.submit();
      });
      actions.appendChild(clearBtn);
      actions.appendChild(applyBtn);
      panel.appendChild(actions);

      document.body.appendChild(panel);
      activeState = { table: null, colIdx: -1, btn: btn, panel: panel };
      positionPopup(btn, panel);
      setTimeout(function () { search.focus(); }, 0);
    });

    sel.parentNode.insertBefore(wrap, sel.nextSibling);
  }

  function enhanceAll(root) {
    var scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll("table").forEach(enhanceTable);
    scope.querySelectorAll("select[data-multi='true']").forEach(enhanceMultiSelect);
  }

  document.addEventListener("click", function (evt) {
    if (!activeState) return;
    if (!activeState.panel.contains(evt.target) && !activeState.btn.contains(evt.target)) {
      closePopup();
    }
  });
  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape") {
      if (activeState) closePopup();
      document.querySelectorAll(".alias-edit-pop[open]").forEach(function (el) {
        el.removeAttribute("open");
      });
    }
  });
  // Position .alias-edit-panel fixed inside viewport so table-wrap never clips it
  document.addEventListener("toggle", function (evt) {
    var pop = evt.target;
    if (!pop || !pop.classList || !pop.classList.contains("alias-edit-pop") || !pop.open) return;
    document.querySelectorAll(".alias-edit-pop[open]").forEach(function (other) {
      if (other !== pop) other.removeAttribute("open");
    });
    var summary = pop.querySelector("summary");
    var panel = pop.querySelector(".alias-edit-panel");
    if (summary && panel) positionPopup(summary, panel);
  }, true);
  // Quick filter pills + accent-insensitive search on /aliases
  var aliasFilterMode = "ALL";
  function normAliasVi(s) {
    return String(s || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/đ/g, "d")
      .replace(/Đ/g, "D")
      .toLowerCase()
      .replace(/\s+/g, " ")
      .trim();
  }
  function applyAliasFilters() {
    var searchEl = document.getElementById("alias-quick-search");
    var q = searchEl ? normAliasVi(searchEl.value) : "";
    document.querySelectorAll(".alias-table tbody tr").forEach(function (tr) {
      if (tr.children.length <= 1) return;
      var src = tr.getAttribute("data-alias-source") || "";
      var pref = tr.getAttribute("data-alias-pref") === "1";
      var act = tr.getAttribute("data-alias-active") === "1";
      var cnt = parseInt(tr.getAttribute("data-alias-count") || "1", 10);
      var hasRet = tr.getAttribute("data-alias-has-retired") === "1";
      var show = true;
      if (aliasFilterMode === "SHEET_SEED" || aliasFilterMode === "MITA_NICK" || aliasFilterMode === "MANUAL") show = (src === aliasFilterMode);
      else if (aliasFilterMode === "PREFERRED") show = pref;
      else if (aliasFilterMode === "NO_PREFERRED") show = !pref;
      else if (aliasFilterMode === "MULTI") show = (cnt > 1);
      else if (aliasFilterMode === "ACTIVE") show = act;
      else if (aliasFilterMode === "RETIRED") show = (hasRet || !act);
      if (show && q) {
        var hay = normAliasVi(tr.textContent);
        show = (hay.indexOf(q) >= 0);
      }
      tr.hidden = !show;
    });
  }
  document.addEventListener("click", function (evt) {
    var pill = evt.target.closest("[data-alias-filter]");
    if (!pill) return;
    aliasFilterMode = pill.getAttribute("data-alias-filter") || "ALL";
    document.querySelectorAll("[data-alias-filter]").forEach(function (p) {
      p.classList.toggle("is-active", p === pill);
    });
    applyAliasFilters();
  });
  document.addEventListener("input", function (evt) {
    if (evt.target && evt.target.id === "alias-quick-search") {
      applyAliasFilters();
      renderAliasSearchMenu(evt.target);
    } else if (evt.target && evt.target.id === "mita-unmapped-search") {
      filterMitaList(evt.target);
    }
  });
  var mitaKbIdx = -1;
  function getVisibleMitaRows() {
    return Array.prototype.slice.call(document.querySelectorAll("[data-mita-row]:not([hidden])"));
  }
  function syncMitaKbHighlight() {
    var rows = getVisibleMitaRows();
    rows.forEach(function (r, i) {
      r.classList.toggle("is-kb-active", i === mitaKbIdx);
    });
    if (mitaKbIdx >= 0 && rows[mitaKbIdx]) {
      rows[mitaKbIdx].scrollIntoView({ block: "nearest" });
    }
  }
  function filterMitaList(input) {
    var q = normAliasVi(input.value);
    var list = document.querySelector(".alias-mita-list");
    var allRows = Array.prototype.slice.call(document.querySelectorAll("[data-mita-row]"));
    var scored = [];
    allRows.forEach(function (row) {
      var pick = row.querySelector("[data-mita-pick]");
      var code = normAliasVi(pick ? pick.getAttribute("data-code") : "");
      var name = normAliasVi(pick ? pick.getAttribute("data-name") : "");
      var hay = normAliasVi(row.textContent);
      var sc = -1;
      if (!q) sc = 100;
      else if (code === q || name === q) sc = 1;
      else if (code.indexOf(q) === 0 || name.indexOf(q) === 0) sc = 2;
      else if (code.indexOf(q) >= 0) sc = 3;
      else if (name.indexOf(q) >= 0) sc = 4;
      else if (hay.indexOf(q) >= 0) sc = 5;
      row.hidden = (sc < 0);
      if (sc >= 0) scored.push({ row: row, score: sc });
    });
    if (list && q) {
      scored.sort(function (a, b) { return a.score - b.score; });
      scored.forEach(function (s) { list.appendChild(s.row); });
      list.scrollTop = 0;
    }
    mitaKbIdx = (q && scored.length) ? 0 : -1;
    syncMitaKbHighlight();
    var countBadge = document.querySelector(".alias-mita-col .badge.warn");
    if (countBadge) {
      countBadge.textContent = q ? (scored.length + "/" + allRows.length) : String(allRows.length);
    }
  }
  var aliasMenuActiveIdx = -1;
  var aliasMenuItems = [];
  function ensureAliasMenu(input) {
    if (!input || !input.parentNode) return null;
    var wrap = input.closest(".lich-spot-wrap");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.className = "lich-spot-wrap";
      input.parentNode.insertBefore(wrap, input);
      wrap.appendChild(input);
      var clr = document.createElement("button");
      clr.type = "button";
      clr.className = "lich-spot-clear";
      clr.textContent = "✕";
      clr.title = "Xóa tìm kiếm";
      clr.hidden = !input.value;
      clr.addEventListener("click", function () {
        input.value = "";
        clr.hidden = true;
        applyAliasFilters();
        hideAliasMenu();
        input.focus();
      });
      wrap.appendChild(clr);
    }
    var menu = wrap.querySelector(".lich-spot-menu");
    if (!menu) {
      menu = document.createElement("div");
      menu.className = "lich-spot-menu";
      menu.hidden = true;
      wrap.appendChild(menu);
    }
    return menu;
  }
  function hideAliasMenu() {
    var m = document.querySelector(".alias-head-right .lich-spot-menu");
    if (m) m.hidden = true;
    aliasMenuActiveIdx = -1;
  }
  function collectAliasPeople() {
    var seen = {};
    var out = [];
    document.querySelectorAll(".alias-table tbody tr").forEach(function (tr) {
      if (tr.children.length <= 1) return;
      var code = (tr.querySelector(".alias-code-col")?.textContent || "").trim();
      var name = (tr.querySelector(".alias-name-col")?.textContent || "").trim();
      var nick = (tr.querySelector(".alias-nick-col")?.textContent || "").trim();
      if (!code || seen[code + "|" + nick]) return;
      seen[code + "|" + nick] = true;
      out.push({
        code: code,
        name: name,
        nick: nick,
        norm: normAliasVi(code + " " + nick + " " + name),
      });
    });
    return out;
  }
  function pickAliasSuggestion(input, item) {
    if (!input || !item) return;
    input.value = item.code;
    var clr = input.closest(".lich-spot-wrap")?.querySelector(".lich-spot-clear");
    if (clr) clr.hidden = false;
    applyAliasFilters();
    hideAliasMenu();
  }
  function renderAliasSearchMenu(input) {
    var menu = ensureAliasMenu(input);
    if (!menu) return;
    var clr = input.closest(".lich-spot-wrap")?.querySelector(".lich-spot-clear");
    if (clr) clr.hidden = !input.value;
    var q = normAliasVi(input.value);
    if (!q) {
      hideAliasMenu();
      return;
    }
    var people = collectAliasPeople();
    aliasMenuItems = people.filter(function (p) { return p.norm.indexOf(q) >= 0; }).slice(0, 10);
    menu.innerHTML = "";
    if (!aliasMenuItems.length) {
      var empty = document.createElement("div");
      empty.className = "lich-spot-empty";
      empty.textContent = "Không tìm thấy alias phù hợp.";
      menu.appendChild(empty);
      menu.hidden = false;
      aliasMenuActiveIdx = -1;
      return;
    }
    aliasMenuActiveIdx = 0;
    aliasMenuItems.forEach(function (it, idx) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "lich-spot-item" + (idx === 0 ? " is-active" : "");
      var top = document.createElement("span");
      top.className = "lich-spot-item-top";
      var st = document.createElement("strong");
      st.textContent = it.nick || it.name;
      var cc = document.createElement("span");
      cc.className = "lich-spot-cnt";
      cc.textContent = it.code;
      top.appendChild(st);
      top.appendChild(cc);
      var meta = document.createElement("span");
      meta.className = "lich-spot-meta";
      meta.textContent = it.name;
      btn.appendChild(top);
      btn.appendChild(meta);
      btn.addEventListener("pointerdown", function (ev) {
        ev.preventDefault();
        pickAliasSuggestion(input, it);
      });
      menu.appendChild(btn);
    });
    menu.hidden = false;
  }
  document.addEventListener("keydown", function (evt) {
    if (evt.target && evt.target.id === "mita-unmapped-search") {
      var mRows = getVisibleMitaRows();
      if (evt.key === "ArrowDown" && mRows.length) {
        evt.preventDefault();
        mitaKbIdx = (mitaKbIdx + 1) % mRows.length;
        syncMitaKbHighlight();
      } else if (evt.key === "ArrowUp" && mRows.length) {
        evt.preventDefault();
        mitaKbIdx = mitaKbIdx <= 0 ? mRows.length - 1 : mitaKbIdx - 1;
        syncMitaKbHighlight();
      } else if (evt.key === "Enter" && mRows.length) {
        var targetRow = mRows[mitaKbIdx >= 0 ? mitaKbIdx : 0];
        var pickBtn = targetRow ? targetRow.querySelector("[data-mita-pick]") : null;
        if (pickBtn) {
          evt.preventDefault();
          pickBtn.click();
        }
      } else if (evt.key === "Escape") {
        evt.target.value = "";
        filterMitaList(evt.target);
      }
      return;
    }
    if (!evt.target || evt.target.id !== "alias-quick-search") return;
    var menu = document.querySelector(".alias-head-right .lich-spot-menu");
    if (!menu || menu.hidden) return;
    var btns = menu.querySelectorAll(".lich-spot-item");
    if (evt.key === "ArrowDown" && btns.length) {
      evt.preventDefault();
      aliasMenuActiveIdx = (aliasMenuActiveIdx + 1) % btns.length;
      btns.forEach(function (b, i) { b.classList.toggle("is-active", i === aliasMenuActiveIdx); });
    } else if (evt.key === "ArrowUp" && btns.length) {
      evt.preventDefault();
      aliasMenuActiveIdx = aliasMenuActiveIdx <= 0 ? btns.length - 1 : aliasMenuActiveIdx - 1;
      btns.forEach(function (b, i) { b.classList.toggle("is-active", i === aliasMenuActiveIdx); });
    } else if (evt.key === "Enter" && aliasMenuItems.length) {
      evt.preventDefault();
      pickAliasSuggestion(evt.target, aliasMenuItems[aliasMenuActiveIdx >= 0 ? aliasMenuActiveIdx : 0]);
    } else if (evt.key === "Escape") {
      hideAliasMenu();
    }
  });
  document.addEventListener("click", function (evt) {
    if (!evt.target.closest(".alias-head-right .lich-spot-wrap")) {
      hideAliasMenu();
    }
  });
  document.addEventListener("click", function (evt) {
    var closeBtn = evt.target.closest("[data-alias-add-close]");
    if (closeBtn) {
      var pop = closeBtn.closest(".alias-add-pop");
      if (pop) pop.open = false;
      return;
    }
    var pickBtn = evt.target.closest("[data-mita-pick]");
    if (!pickBtn) return;
    var codeEl = document.getElementById("alias-new-code");
    var nameEl = document.getElementById("alias-new-name");
    var aliasEl = document.getElementById("alias-new-alias");
    var branchEl = document.getElementById("alias-new-branch");
    var devEl = document.getElementById("alias-new-device");
    if (codeEl) codeEl.value = pickBtn.getAttribute("data-code") || "";
    if (nameEl) nameEl.value = pickBtn.getAttribute("data-name") || "";
    if (aliasEl) {
      aliasEl.value = pickBtn.getAttribute("data-name") || "";
      aliasEl.focus();
      aliasEl.select();
    }
    if (branchEl) branchEl.value = pickBtn.getAttribute("data-branch") || "";
    if (devEl) devEl.value = pickBtn.getAttribute("data-device") || "";
    document.querySelectorAll("[data-mita-row]").forEach(function (r) {
      r.classList.remove("is-picked");
      var b = r.querySelector("[data-mita-pick]");
      if (b) b.textContent = "Chọn →";
    });
    var row = pickBtn.closest("[data-mita-row]");
    if (row) row.classList.add("is-picked");
    pickBtn.textContent = "✓ Đã chọn";
  });
  window.addEventListener("resize", function () {
    if (activeState) positionPopup(activeState.btn, activeState.panel);
  });
  window.addEventListener("scroll", function () {
    if (activeState) positionPopup(activeState.btn, activeState.panel);
  }, true);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { enhanceAll(document); });
  } else {
    enhanceAll(document);
  }
  document.addEventListener("htmx:afterSwap", function (evt) {
    enhanceAll(evt.detail && evt.detail.elt ? evt.detail.elt : document);
  });
})();
