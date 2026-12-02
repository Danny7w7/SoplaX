import { initializePopunder } from "./vendor/exoclick-popunder-21/popunder.js";

const catalog = document.querySelector("[data-popunder-zone]");
if (catalog) {
  const targets = [...document.querySelectorAll("[data-popunder-trigger]")];
  const notices = [...document.querySelectorAll("[data-popunder-notice]")];
  const desktop = window.matchMedia("(hover: hover) and (pointer: fine)");
  const mobile = /Android|iPhone|iPad|iPod|IEMobile|Opera Mini/i.test(navigator.userAgent);
  const zone = Number(catalog.dataset.popunderZone);
  const period = Number(catalog.dataset.popunderPeriod);
  const triggerClass = catalog.dataset.popunderClass;
  const storageKey = "soplax:popunder:last-open";
  let initialized = false;
  let leaving = false;
  let lastOpenedAt = 0;
  let timer;

  function recent(key, interval) {
    try {
      const last = Number(localStorage.getItem(key));
      const elapsed = Date.now() - last;
      return last > 0 && elapsed >= 0 && elapsed < interval;
    } catch { return false; }
  }

  function cookieCapped() {
    const entry = document.cookie.split(";").find((part) => part.trim().startsWith(`zone-cap-${zone}=`));
    if (!entry) return false;
    try { return Number.parseInt(decodeURIComponent(entry.slice(entry.indexOf("=") + 1)), 10) >= 1; }
    catch { return false; }
  }

  function eligible() {
    const elapsed = Date.now() - lastOpenedAt;
    const openedRecently = lastOpenedAt > 0 && elapsed >= 0 && elapsed < period * 60_000;
    return !openedRecently && !leaving && !mobile && desktop.matches && targets.length &&
      document.documentElement.dataset.accessBlocked !== "true" && !document.getElementById("age-gate") &&
      !cookieCapped() && !recent(storageKey, period * 60_000);
  }

  function setTriggers(enabled) {
    targets.forEach((target) => target.classList.toggle(triggerClass, enabled));
    notices.forEach((notice) => { notice.hidden = !enabled; });
  }

  function refresh() {
    window.clearTimeout(timer);
    const enabled = Boolean(eligible());
    setTriggers(enabled);
    if (enabled && !initialized) {
      initialized = true;
      initializePopunder({
        ads_host: "a.pemsrv.com", syndication_host: "s.pemsrv.com", idzone: zone,
        popup_force: false, popup_fallback: false, chrome_enabled: true, new_tab: false,
        frequency_period: period, frequency_count: 1, trigger_method: 2, trigger_class: triggerClass,
        trigger_delay: 0, capping_enabled: true, tcf_enabled: true, agego_cross_site_enabled: true,
        // Ad delivery is independent of this site's Analytics choice.
        // Do not manufacture advertising-cookie consent from that choice.
        cookieconsent: false,
      });
    }
    if (!leaving && !enabled && !mobile && desktop.matches && targets.length && !document.getElementById("age-gate")) {
      timer = window.setTimeout(refresh, 60_000);
    }
  }

  // Restrict the provider's capture listeners to real, unmodified video link clicks.
  // Suppressing mousedown activation also preserves dragging and canceled clicks.
  function guard(event) {
    const target = event.target?.closest?.("[data-popunder-trigger]");
    if (!target || !targets.includes(target)) return;
    const modified = event.type !== "click" || !event.isTrusted || event.button !== 0 ||
      event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.detail === 0 || event.defaultPrevented;
    if (modified) {
      targets.forEach((item) => item.classList.remove(triggerClass));
      window.setTimeout(() => setTriggers(Boolean(eligible())), 0);
    } else {
      refresh();
    }
  }

  if (Number.isInteger(zone) && zone > 0 && Number.isInteger(period) && period >= 1 && period <= 1440 && /^[a-z][\w-]*$/i.test(triggerClass)) {
    window.addEventListener("mousedown", guard, true);
    window.addEventListener("click", guard, true);
    document.addEventListener(`creativeDisplayed-${zone}`, () => {
      lastOpenedAt = Date.now();
      try { localStorage.setItem(storageKey, String(lastOpenedAt)); } catch { /* The in-page cap still prevents repeats. */ }
      setTriggers(false);
      timer = window.setTimeout(refresh, period * 60_000);
    });
    document.addEventListener("soplax:access-blocked", refresh);
    desktop.addEventListener("change", refresh);
    window.addEventListener("storage", refresh);
    window.addEventListener("pagehide", () => { leaving = true; window.clearTimeout(timer); setTriggers(false); });
    window.addEventListener("pageshow", () => { leaving = false; refresh(); });
    const ageGate = document.getElementById("age-gate");
    if (ageGate) {
      const observer = new MutationObserver(() => {
        if (!ageGate.isConnected) { observer.disconnect(); refresh(); }
      });
      observer.observe(ageGate.parentNode, { childList: true });
    }
    refresh();
  }
}
