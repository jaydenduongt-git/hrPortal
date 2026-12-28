/* CSP-safe Select All, bulk count & column picker helpers for Prelim Review */
(function () {
  "use strict";

  function updateCount() {
    var boxes = document.querySelectorAll(".pr-bulk-chk");
    var checked = 0;
    boxes.forEach(function (b) {
      if (b.checked) checked += 1;
    });
    var btn = document.getElementById("pr-bulk-submit");
    if (btn) {
      btn.textContent = "✓ Duyệt đã chọn (" + checked + ")";
      btn.disabled = checked === 0;
    }
    var master = document.getElementById("pr-select-all");
    if (master && boxes.length > 0) {
      master.checked = checked === boxes.length;
    }
  }

  document.addEventListener("change", function (evt) {
    var el = evt.target;
    if (!el) return;
    if (el.id === "pr-select-all") {
      document.querySelectorAll(".pr-bulk-chk").forEach(function (b) {
        b.checked = el.checked;
      });
      updateCount();
      return;
    }
    if (el.classList && el.classList.contains("pr-bulk-chk")) {
      updateCount();
    }
  });

  document.addEventListener("click", function (evt) {
    var btn = evt.target.closest("[data-pr-cols-action]");
    if (!btn) return;
    var action = btn.getAttribute("data-pr-cols-action");
    var boxes = document.querySelectorAll(".pr-col-chk-input");
    if (action === "all") {
      boxes.forEach(function (b) { b.checked = true; });
    } else if (action === "none") {
      boxes.forEach(function (b) { b.checked = false; });
    } else if (action === "default") {
      boxes.forEach(function (b) {
        b.checked = b.getAttribute("data-default") === "1";
      });
    }
  });
})();
