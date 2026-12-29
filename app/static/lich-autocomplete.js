/* World-class CSP-safe autocomplete & keyboard navigation for /lich employee pickers.
 * Works identically for both Kho Hàng and Bán Hàng (add + edit forms).
 */
(function () {
  "use strict";

  function focusPicker(root) {
    if (!root) return;
    var input =
      root.matches && root.matches(".lich-picker-search")
        ? root
        : root.querySelector && root.querySelector(".lich-picker-search");
    if (input && !input.disabled) {
      input.focus();
      try {
        var len = input.value.length;
        input.setSelectionRange(len, len);
      } catch (_err) {
        // Ignore on input types that reject selection range
      }
    }
  }

  function getOptions(form) {
    return Array.prototype.slice.call(form.querySelectorAll(".lich-picker-option"));
  }

  function selectOption(form, opts, idx, updateInput) {
    if (!opts.length) return;
    var bounded = Math.max(0, Math.min(idx, opts.length - 1));
    opts.forEach(function (lbl, i) {
      var radio = lbl.querySelector('input[type="radio"]');
      if (i === bounded) {
        lbl.classList.add("is-selected");
        if (radio && !radio.disabled) {
          radio.checked = true;
        }
        lbl.scrollIntoView({ block: "nearest" });
        if (updateInput) {
          var nameEl = lbl.querySelector(".lich-picker-primary strong");
          var input = form.querySelector(".lich-picker-search");
          if (nameEl && input) {
            input.value = nameEl.textContent.trim();
          }
        }
      } else {
        lbl.classList.remove("is-selected");
      }
    });
  }

  function currentIndex(opts) {
    for (var i = 0; i < opts.length; i += 1) {
      if (opts[i].classList.contains("is-selected")) return i;
      var radio = opts[i].querySelector('input[type="radio"]');
      if (radio && radio.checked) return i;
    }
    return -1;
  }

  function resetSelection(form) {
    if (!form) return;
    var opts = getOptions(form);
    opts.forEach(function (lbl) {
      lbl.classList.remove("is-selected");
      var radio = lbl.querySelector('input[type="radio"]');
      if (radio) radio.checked = false;
    });
    var resultsWrap = form.querySelector(".lich-picker-results");
    if (resultsWrap) resultsWrap.scrollTop = 0;
  }

  function refreshInlineDiag(form) {
    if (!form || !form.classList.contains("lich-cell-editor")) return;
    if (form.classList.contains("lich-confirm-card")) return;
    var isAdd = form.classList.contains("lich-cell-add-form");
    var diagBox = form.querySelector(".lich-inline-diag");
    var saveBtn = form.querySelector(".lich-ed-save");
    var checked = form.querySelector('input[type="radio"]:checked');
    var expCode = String((form.querySelector('input[name="expected_employee_code"]') || {}).value || "").toUpperCase();
    var defaultLabel = isAdd ? "✓ Thêm nhân viên" : "✓ Lưu thay đổi";

    if (!checked || (!isAdd && expCode && String(checked.value || "").toUpperCase() === expCode)) {
      if (diagBox) diagBox.innerHTML = "";
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.classList.remove("is-warn");
        saveBtn.textContent = defaultLabel;
      }
      return;
    }
    var vid = (form.querySelector('input[name="version_id"]') || {}).value || "";
    var sc = (form.querySelector('input[name="shift_code"]') || {}).value || "";
    var dt = (form.querySelector('input[name="attendance_date"]') || {}).value || "";
    var bc = (form.querySelector('input[name="branch_code"]') || {}).value || "";
    var suf = (form.querySelector('input[name="cell_suffix"]') || {}).value || "";
    if (!vid || !sc || !dt) return;
    var url =
      "/partials/lich/cell/diagnostics?version_id=" + encodeURIComponent(vid) +
      "&shift_code=" + encodeURIComponent(sc) +
      "&attendance_date=" + encodeURIComponent(dt) +
      "&branch_code=" + encodeURIComponent(bc) +
      "&employee_code=" + encodeURIComponent(checked.value) +
      "&cell_suffix=" + encodeURIComponent(suf);
    fetch(url, { headers: { "HX-Request": "true" } })
      .then(function (r) { return r.ok ? r.text() : ""; })
      .then(function (html) {
        if (!diagBox || !form.isConnected) return;
        diagBox.innerHTML = html;
        var bar = diagBox.querySelector(".lich-inline-diag-bar");
        if (!bar || !saveBtn) return;
        var lvl = bar.getAttribute("data-diag-level") || "OK";
        var lbl = bar.getAttribute("data-emp-label") || checked.value;
        var verb = isAdd ? "thêm " : "đổi sang ";
        saveBtn.classList.remove("is-warn");
        if (lvl === "BLOCK") {
          saveBtn.disabled = true;
          saveBtn.textContent = "⛔ Bị chặn";
        } else if (lvl === "WARN") {
          saveBtn.disabled = false;
          saveBtn.classList.add("is-warn");
          saveBtn.textContent = "⚠ Vẫn " + verb + lbl;
        } else {
          saveBtn.disabled = false;
          saveBtn.textContent = "✓ " + (isAdd ? "Thêm " : "Đổi sang ") + lbl;
        }
      })
      .catch(function () { /* ignore */ });
  }

  // Immediately reset stale selection whenever the user types or clears a new search
  document.addEventListener("input", function (evt) {
    var input = evt.target;
    if (!input || !input.classList || !input.classList.contains("lich-picker-search")) {
      return;
    }
    var form = input.closest(".lich-cell-editor");
    resetSelection(form);
    refreshInlineDiag(form);
  });

  document.addEventListener("search", function (evt) {
    var input = evt.target;
    if (!input || !input.classList || !input.classList.contains("lich-picker-search")) {
      return;
    }
    var form = input.closest(".lich-cell-editor");
    resetSelection(form);
    refreshInlineDiag(form);
  });

  // Auto-focus search input whenever HTMX opens a + add or edit cell form
  document.addEventListener("htmx:afterSwap", function (evt) {
    var target = evt.detail && evt.detail.target;
    if (!target) return;
    if (target.classList && target.classList.contains("lich-cell-editor")) {
      resetSelection(target);
      focusPicker(target);
      refreshInlineDiag(target);
      return;
    }
    if (target.id && target.id.endsWith("-results")) {
      // Reset stale highlight/checked state and scroll top on every fresh result set
      var form = target.closest(".lich-cell-editor");
      if (!form) return;
      resetSelection(form);
      var input = form.querySelector(".lich-picker-search");
      if (input && input.value.trim().length > 0) {
        var opts = getOptions(form);
        if (opts.length > 0) {
          selectOption(form, opts, 0, false);
        }
      }
      refreshInlineDiag(form);
    }
  });

  // Keyboard navigation: ArrowDown / ArrowUp / Enter (direct save!) / Escape inside search input
  document.addEventListener("keydown", function (evt) {
    var input = evt.target;
    if (!input || !input.classList || !input.classList.contains("lich-picker-search")) {
      return;
    }
    var form = input.closest(".lich-cell-editor");
    if (!form) return;
    var opts = getOptions(form);

    if (evt.key === "ArrowDown") {
      evt.preventDefault();
      var nextIdx = currentIndex(opts) + 1;
      selectOption(form, opts, nextIdx >= opts.length ? 0 : nextIdx, false);
      refreshInlineDiag(form);
    } else if (evt.key === "ArrowUp") {
      evt.preventDefault();
      var prevIdx = currentIndex(opts) - 1;
      selectOption(form, opts, prevIdx < 0 ? opts.length - 1 : prevIdx, false);
      refreshInlineDiag(form);
    } else if (evt.key === "Enter") {
      if (opts.length > 0) {
        var idx = currentIndex(opts);
        if (idx === -1) idx = 0;
        selectOption(form, opts, idx, true);
        var saveBtn = form.querySelector(".lich-ed-save");
        if (saveBtn && !saveBtn.disabled && typeof form.requestSubmit === "function") {
          evt.preventDefault();
          form.requestSubmit(saveBtn);
        }
      }
    } else if (evt.key === "Escape") {
      var cancelBtn = form.querySelector(".lich-ed-close, .lich-ed-cancel, .lich-cancel");
      if (cancelBtn) {
        evt.preventDefault();
        cancelBtn.click();
      }
    }
  });

  // Sync visual highlight + search box text + live inline diagnostics when clicking an option
  document.addEventListener("change", function (evt) {
    var radio = evt.target;
    if (!radio || radio.type !== "radio") return;
    var form = radio.closest(".lich-cell-editor");
    if (!form) return;
    var opts = getOptions(form);
    var lbl = radio.closest(".lich-picker-option");
    var idx = opts.indexOf(lbl);
    if (idx !== -1) {
      selectOption(form, opts, idx, true);
      refreshInlineDiag(form);
    }
  });
})();
