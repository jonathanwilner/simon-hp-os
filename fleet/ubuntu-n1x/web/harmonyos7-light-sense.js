/**
 * HarmonyOS 7 Immersive Light Sense (光随指动) progressive pointer tracker.
 * Updates --hds-mx and --hds-my on any .hds-light-follow element on pointermove.
 */
(() => {
  if (typeof window === "undefined" || window.__hdsLightSenseBound) return;
  window.__hdsLightSenseBound = true;

  document.addEventListener(
    "pointermove",
    (event) => {
      const target =
        event.target instanceof Element
          ? event.target.closest(".hds-light-follow")
          : null;
      if (!target) return;
      const rect = target.getBoundingClientRect();
      target.style.setProperty("--hds-mx", `${Math.round(event.clientX - rect.left)}px`);
      target.style.setProperty("--hds-my", `${Math.round(event.clientY - rect.top)}px`);
    },
    { passive: true }
  );
})();
