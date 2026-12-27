// World-class cascading menu controller (strict CSP: external 'self', zero inline JS).
(() => {
  const DESKTOP_MQ = window.matchMedia("(min-width: 768px)");
  const CLOSE_DELAY_MS = 140;

  const closeAll = (scope, except) => {
    scope.querySelectorAll("details[open]").forEach((d) => {
      if (d !== except && !d.contains(except)) {
        d.removeAttribute("open");
      }
    });
  };

  const nav = document.querySelector("nav.nav");
  if (!nav) return;

  // Close siblings when clicking/toggling any <details>
  nav.querySelectorAll("details").forEach((det) => {
    let closeTimer = null;
    const cancelClose = () => {
      if (closeTimer) {
        clearTimeout(closeTimer);
        closeTimer = null;
      }
    };
    const scheduleClose = () => {
      cancelClose();
      closeTimer = setTimeout(() => {
        det.removeAttribute("open");
      }, CLOSE_DELAY_MS);
    };

    det.addEventListener("toggle", () => {
      if (!det.open) return;
      const parent = det.parentElement;
      if (parent) {
        parent.querySelectorAll(":scope > details[open]").forEach((sib) => {
          if (sib !== det) sib.removeAttribute("open");
        });
      }
    });

    // Desktop hover-to-cascade with diagonal-movement grace timer
    det.addEventListener("mouseenter", () => {
      if (!DESKTOP_MQ.matches) return;
      cancelClose();
      const parent = det.parentElement;
      if (parent) {
        parent.querySelectorAll(":scope > details[open]").forEach((sib) => {
          if (sib !== det) sib.removeAttribute("open");
        });
      }
      det.setAttribute("open", "");
    });

    det.addEventListener("mouseleave", () => {
      if (!DESKTOP_MQ.matches) return;
      scheduleClose();
    });
  });

  // Close on outside click
  document.addEventListener("click", (ev) => {
    if (!nav.contains(ev.target)) {
      closeAll(nav, null);
    }
  });

  // Close on Escape
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      closeAll(nav, null);
    }
  });
})();
