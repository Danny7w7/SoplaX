"use strict";

(() => {
  const root = document.querySelector("[data-cookie-consent]");
  if (!root) return;
  const { cookieName, cookieVersion, cookieMaxAge } = root.dataset;
  const maxAge = Number(cookieMaxAge);
  const banner = root.querySelector("[data-cookie-banner]");
  const dialog = root.querySelector("[data-cookie-dialog]");
  const form = root.querySelector("[data-cookie-form]");
  const errors = root.querySelectorAll("[data-cookie-error]");
  const syncKey = "soplax:consent:sync";
  const ageGate = document.getElementById("age-gate");
  let launcher;
  let reloading = false;
  let deniedForPage = false;
  let expiryTimer;

  function rawCookie() {
    try {
      const entry = document.cookie.split(";").map(value => value.trim()).find(value => value.startsWith(`${cookieName}=`));
      return entry ? entry.slice(cookieName.length + 1) : "";
    } catch { return ""; }
  }

  function preferences() {
    const parts = rawCookie().split(".");
    if (parts.length !== 3 || parts[0] !== `v${cookieVersion}` || !/^\d{10}$/.test(parts[1]) ||
        !/^[01]$/.test(parts[2])) return null;
    const age = Math.floor(Date.now() / 1000) - Number(parts[1]);
    if (age < 0 || age >= maxAge) return null;
    return { analytics: parts[2] === "1", savedAt: Number(parts[1]) };
  }

  window.SoplaXConsent = Object.freeze({ allows: category => !deniedForPage && preferences()?.[category] === true });
  const initialCookie = rawCookie();
  const initialDecision = preferences();

  function deleteCookies(pattern) {
    const host = location.hostname;
    const labels = host.split(".");
    const domains = new Set(["", host]);
    if (!/^\d[\d.]*$/.test(host)) {
      for (let i = 0; i < labels.length - 1; i++) {
        domains.add(labels.slice(i).join("."));
        domains.add(`.${labels.slice(i).join(".")}`);
      }
    }
    try {
      for (const part of document.cookie.split(";")) {
        const name = part.trim().split("=", 1)[0];
        if (!pattern.test(name)) continue;
        for (const domain of domains) {
          document.cookie = `${name}=; Max-Age=0; Path=/; SameSite=Lax${domain ? `; Domain=${domain}` : ""}${location.protocol === "https:" ? "; Secure" : ""}`;
        }
      }
    } catch { /* Analytics remains denied if browser storage is unavailable. */ }
  }

  function stopOptionalServices(next) {
    if (!next?.analytics) {
      // Stop the loaded GA property synchronously; reloading unloads its listeners.
      window["ga-disable-G-RYM2H98KM0"] = true;
      deleteCookies(/^(_ga(?:_|$)|_gid$|_gat(?:_|$)|_gac_|_gcl_)/);
    }
    document.dispatchEvent(new Event("soplax:consent-changed"));
  }

  function reloadForChoice(next) {
    if (reloading) return;
    reloading = true;
    stopOptionalServices(next);
    // New server HTML and CSP must agree with the Analytics choice.
    window.location.reload();
  }

  function save(analytics) {
    errors.forEach(error => { error.hidden = true; });
    const value = `v${cookieVersion}.${Math.floor(Date.now() / 1000)}.${Number(analytics)}`;
    try {
      document.cookie = `${cookieName}=${value}; Max-Age=${maxAge}; Path=/; SameSite=Lax${location.protocol === "https:" ? "; Secure" : ""}`;
    } catch { /* Verify persistence below before granting anything. */ }
    if (rawCookie() !== value) {
      deniedForPage = true;
      stopOptionalServices(null);
      errors.forEach(error => {
        error.textContent = "No pudimos guardar tu elección. Google Analytics se ha detenido en esta página. Revisa las cookies necesarias del sitio y vuelve a intentarlo.";
        error.hidden = false;
      });
      return;
    }
    // The cookie is the source of truth; this value only notifies other tabs.
    try { localStorage.setItem(syncKey, `${value}.${Date.now()}`); } catch { /* Focus also checks for changes. */ }
    reloadForChoice({ analytics });
  }

  function showBanner() {
    banner.hidden = Boolean(preferences()) || Boolean(ageGate?.isConnected && ageGate.open);
  }

  function openPreferences(event) {
    const current = preferences();
    form.elements.analytics.checked = current?.analytics === true;
    errors.forEach(error => { error.hidden = true; });
    launcher = event.currentTarget;
    if (!dialog.open) dialog.showModal();
  }

  function synchronize() {
    const current = preferences();
    if (rawCookie() !== initialCookie || Boolean(current) !== Boolean(initialDecision)) {
      reloadForChoice(current);
    }
  }

  function checkExpiry() {
    synchronize();
    window.clearTimeout(expiryTimer);
    const current = preferences();
    if (current && !reloading) {
      expiryTimer = window.setTimeout(checkExpiry, Math.min(86_400_000, (current.savedAt + maxAge) * 1000 - Date.now() + 1000));
    }
  }

  document.querySelectorAll("[data-cookie-settings]").forEach(button => {
    button.hidden = false;
    button.addEventListener("click", openPreferences);
  });
  root.querySelectorAll("[data-cookie-reject]").forEach(button => button.addEventListener("click", () => save(false)));
  root.querySelectorAll("[data-cookie-accept]").forEach(button => button.addEventListener("click", () => save(true)));
  form.addEventListener("submit", event => {
    event.preventDefault();
    save(form.elements.analytics.checked);
  });
  root.querySelector("[data-cookie-close]").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { showBanner(); launcher?.focus(); });
  ageGate?.addEventListener("close", () => queueMicrotask(showBanner));
  window.addEventListener("storage", event => { if (event.key === syncKey || event.key === null) synchronize(); });
  window.addEventListener("focus", synchronize);
  window.addEventListener("pageshow", synchronize);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) synchronize(); });
  stopOptionalServices(initialDecision);
  showBanner();
  checkExpiry();
})();
