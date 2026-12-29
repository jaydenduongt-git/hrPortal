/* CSP-safe global instant tooltip (60ms vs browser native 500-1000ms delay).
 * Upgrades every [title] element across all pages & HTMX partials automatically.
 */
(function () {
  "use strict";

  var SHOW_DELAY_MS = 60;
  var MAX_VISIBLE_MS = 20000;
  var tipEl = null;
  var activeTarget = null;
  var showTimer = null;
  var hideTimer = null;

  function ensureTipEl() {
    if (tipEl && tipEl.isConnected) return tipEl;
    tipEl = document.createElement("div");
    tipEl.id = "hr-tip";
    tipEl.className = "hr-tip";
    tipEl.setAttribute("role", "tooltip");
    tipEl.hidden = true;
    document.body.appendChild(tipEl);
    return tipEl;
  }

  function findTipTarget(node) {
    if (!node || !node.closest) return null;
    return node.closest("[title], [data-hr-tip]");
  }

  function getTipText(el) {
    if (!el) return "";
    if (el.hasAttribute("title")) {
      var raw = (el.getAttribute("title") || "").trim();
      if (raw) {
        el.setAttribute("data-hr-tip", raw);
        if (!el.hasAttribute("aria-label") && !el.textContent.trim()) {
          el.setAttribute("aria-label", raw);
        }
      }
      el.removeAttribute("title");
    }
    return (el.getAttribute("data-hr-tip") || "").trim();
  }

  function positionTip(target, el) {
    var rect = target.getBoundingClientRect();
    var pad = 8;
    el.hidden = false;
    el.classList.remove("is-visible");

    var tw = el.offsetWidth || 160;
    var th = el.offsetHeight || 28;
    var left = rect.left + (rect.width - tw) / 2;
    if (left + tw > window.innerWidth - pad) left = window.innerWidth - tw - pad;
    if (left < pad) left = pad;

    var top = rect.top - th - 8;
    if (top < pad) {
      top = rect.bottom + 8;
    }
    if (top + th > window.innerHeight - pad) {
      top = Math.max(pad, window.innerHeight - th - pad);
    }

    el.style.left = Math.round(left) + "px";
    el.style.top = Math.round(top) + "px";
    el.classList.add("is-visible");
  }

  function hideTip() {
    if (showTimer) {
      window.clearTimeout(showTimer);
      showTimer = null;
    }
    if (hideTimer) {
      window.clearTimeout(hideTimer);
      hideTimer = null;
    }
    activeTarget = null;
    if (tipEl) {
      tipEl.classList.remove("is-visible");
      tipEl.hidden = true;
    }
  }

  function scheduleShow(target) {
    var text = getTipText(target);
    if (!text) {
      hideTip();
      return;
    }
    if (activeTarget === target && tipEl && !tipEl.hidden) return;
    if (showTimer) window.clearTimeout(showTimer);
    activeTarget = target;
    showTimer = window.setTimeout(function () {
      if (activeTarget !== target || !target.isConnected) return;
      var el = ensureTipEl();
      el.textContent = text;
      positionTip(target, el);
      if (hideTimer) window.clearTimeout(hideTimer);
      hideTimer = window.setTimeout(hideTip, MAX_VISIBLE_MS);
    }, SHOW_DELAY_MS);
  }

  document.addEventListener("pointerover", function (evt) {
    var target = findTipTarget(evt.target);
    if (!target) {
      if (activeTarget) hideTip();
      return;
    }
    scheduleShow(target);
  }, true);

  document.addEventListener("pointerout", function (evt) {
    if (!activeTarget) return;
    var next = evt.relatedTarget;
    if (next && activeTarget.contains && activeTarget.contains(next)) return;
    hideTip();
  }, true);

  document.addEventListener("focusin", function (evt) {
    var target = findTipTarget(evt.target);
    if (target) scheduleShow(target);
  }, true);

  document.addEventListener("focusout", hideTip, true);
  document.addEventListener("pointerdown", hideTip, true);
  document.addEventListener("scroll", hideTip, true);
  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape") hideTip();
  });
  document.addEventListener("htmx:beforeSwap", function (evt) {
    if (!activeTarget) return;
    var swapTarget = evt && evt.detail ? evt.detail.target : null;
    if (!swapTarget || swapTarget === activeTarget || (swapTarget.contains && swapTarget.contains(activeTarget))) {
      hideTip();
    }
  });
  window.addEventListener("blur", hideTip);
})();
