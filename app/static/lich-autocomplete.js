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

  // Immediately reset stale selection whenever the user types or clears a new search
  document.addEventListener("input", function (evt) {
    var input = evt.target;
    if (!input || !input.classList || !input.classList.contains("lich-picker-search")) {
      return;
    }
    resetSelection(input.closest(".lich-cell-editor"));
  });

  document.addEventListener("search", function (evt) {
    var input = evt.target;
    if (!input || !input.classList || !input.classList.contains("lich-picker-search")) {
      return;
    }
    resetSelection(input.closest(".lich-cell-editor"));
  });

  // Auto-focus search input whenever HTMX opens a + add or edit cell form
  document.addEventListener("htmx:afterSwap", function (evt) {
    var target = evt.detail && evt.detail.target;
    if (!target) return;
    if (target.classList && target.classList.contains("lich-cell-editor")) {
      resetSelection(target);
      focusPicker(target);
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
    }
  });

  // Keyboard navigation: ArrowDown / ArrowUp / Enter / Escape inside search input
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
    } else if (evt.key === "ArrowUp") {
      evt.preventDefault();
      var prevIdx = currentIndex(opts) - 1;
      selectOption(form, opts, prevIdx < 0 ? opts.length - 1 : prevIdx, false);
    } else if (evt.key === "Enter") {
      if (opts.length > 0) {
        var idx = currentIndex(opts);
        if (idx === -1) idx = 0;
        selectOption(form, opts, idx, true);
        // Move focus neatly to suffix or let native submit work if already selected
        var suffix = form.querySelector(".lich-suffix-input");
        if (suffix && !suffix.disabled && !evt.shiftKey) {
          evt.preventDefault();
          suffix.focus();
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

  // Sync visual highlight + search box text when clicking an autocomplete option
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
    }
  });
})();
