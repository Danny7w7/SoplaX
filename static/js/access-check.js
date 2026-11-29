"use strict";

(() => {
  const guard = document.querySelector("[data-access-guard]");
  if (!guard) return;

  const config = guard.dataset;
  const isGate = config.accessMode === "gate";
  const checkAdvertising = config.accessCheck === "true";
  const checkDevtools = config.accessDevtools === "true";
  const retry = guard.querySelector("[data-access-retry]");
  const title = guard.querySelector("[data-access-title]");
  const message = guard.querySelector("[data-access-message]");
  const instructions = guard.querySelector("[data-access-instructions]");
  const hint = guard.querySelector("[data-access-hint]");
  const serviceNote = guard.querySelector("[data-access-service-note]");
  const help = guard.querySelector("[data-access-help]");
  const csrf = guard.querySelector('[name="csrfmiddlewaretoken"]')?.value;
  let running = false;
  let blocked = false;
  let advertisingReady = !checkAdvertising;
  let devtoolsReady = !checkDevtools;
  let redirected = false;
  let lastCheck = 0;
  let devtoolsSamples = 0;
  let panelDetectedAt = 0;
  let consoleSamples = 0;
  let lastConsoleProbe = -Infinity;
  let maxConsoleLogTime = 0;
  let consoleProbeRows;
  let devtoolsPoll;
  let monitorPoll;
  let grantRevocations = Promise.resolve();

  function stopMedia() {
    document.documentElement.dataset.accessBlocked = "true";
    document.querySelectorAll("video, audio").forEach((media) => {
      media.pause();
      media.removeAttribute("src");
      media.removeAttribute("poster");
      media.querySelectorAll("source").forEach((source) => source.removeAttribute("src"));
      media.load();
    });
    document.querySelectorAll("iframe").forEach((frame) => frame.remove());
    document.querySelectorAll("[data-ad-url]").forEach((slot) => slot.removeAttribute("data-ad-url"));
    document.querySelectorAll("[data-preview-src]").forEach((host) => host.removeAttribute("data-preview-src"));
    document.dispatchEvent(new Event("soplax:access-blocked"));
  }

  function releaseMedia() {
    if (isGate || blocked || redirected || !advertisingReady || !devtoolsReady) return;
    document.querySelectorAll("[data-guarded-poster]").forEach((media) => {
      media.setAttribute("poster", media.dataset.guardedPoster);
      delete media.dataset.guardedPoster;
    });
    const players = new Set();
    document.querySelectorAll("[data-guarded-src]").forEach((source) => {
      source.setAttribute("src", source.dataset.guardedSrc);
      delete source.dataset.guardedSrc;
      players.add(source.closest("video, audio"));
    });
    players.forEach((media) => {
      if (media) {
        media.preload = "metadata";
        media.load();
      }
    });
  }

  function showState(state) {
    const states = {
      checking: ["Comprobando el acceso", "Un momento, estamos preparando tu visita."],
      blocked: ["¿Nos echas una patita?", "La publicidad nos ayuda a pagar los servidores y el dominio para que SoplaX siga disponible para ti."],
      advertising: ["¿Nos echas una patita?", "La publicidad nos ayuda a pagar los servidores y el dominio para que SoplaX siga disponible para ti."],
      unavailable: ["No pudimos comprobar el acceso", "Comprueba tu conexión y vuelve a intentarlo. Un fallo de red no significa que estés usando un bloqueador."],
      expired: ["Actualiza la comprobación", "La comprobación caducó. Recarga la página para volver a intentarlo."],
      cookies: ["Permite las cookies del sitio", "El navegador no conservó la comprobación. Permite las cookies de SoplaX y vuelve a intentarlo."],
    };
    [title.textContent, message.textContent] = states[state];
    guard.dataset.accessState = state;
    instructions.hidden = state !== "blocked" && state !== "advertising";
    if (help) help.hidden = instructions.hidden;
    if (serviceNote) serviceNote.hidden = state !== "advertising";
    retry.hidden = state === "checking";
    retry.disabled = state === "checking";
    hint.hidden = state === "blocked" || state === "advertising";
    retry.textContent = state === "expired" ? "Recargar comprobación" :
      state === "blocked" || state === "advertising" ? "Ya permití los anuncios" : "Volver a comprobar";
    retry.dataset.reload = state === "expired" ? "true" : "false";
  }

  function blockPage(state) {
    if (!isGate && !blocked) {
      blocked = true;
      stopMedia();
      // An open age dialog must not appear above the access restriction.
      const ageGate = document.getElementById("age-gate");
      if (ageGate?.open) {
        ageGate.remove();
      }
      if (typeof guard.showModal === "function") {
        guard.showModal();
      } else {
        guard.setAttribute("open", "");
        document.querySelector(".site-main")?.setAttribute("inert", "");
      }
    }
    showState(state);
    retry.focus({ preventScroll: true });
  }

  function loadProbe(url, eventName) {
    return new Promise((resolve) => {
      const script = document.createElement("script");
      let executed = false;
      let settled = false;
      const executedHandler = () => { executed = true; };
      const finish = (result) => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        window.removeEventListener(eventName, executedHandler);
        script.remove();
        resolve(result);
      };
      const timer = window.setTimeout(() => finish("timeout"), 4000);
      window.addEventListener(eventName, executedHandler, { once: true });
      script.addEventListener("load", () => finish(executed ? "ok" : "error"), { once: true });
      script.addEventListener("error", () => finish("error"), { once: true });
      const probeURL = new URL(url, window.location.href);
      probeURL.searchParams.set("check", String(Date.now()));
      script.src = probeURL.href;
      script.async = true;
      document.head.append(script);
    });
  }

  async function checkAdvertisingNetwork() {
    if (!config.accessNetworkUrl) return "allowed";
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 4000);
    try {
      // A resolved opaque response (even HTTP 403/405) proves reachability.
      // Reading .ok would mistake its deliberately hidden status for a block.
      await fetch(config.accessNetworkUrl, {
        method: "HEAD",
        mode: "no-cors",
        credentials: "omit",
        referrerPolicy: "no-referrer",
        // Fetch forbids no-cors with any redirect mode other than follow.
        redirect: "follow",
        cache: "no-store",
        signal: controller.signal,
      });
      return "allowed";
    } catch (_) {
      if (!navigator.onLine || controller.signal.aborted) return "unavailable";
      const control = await loadProbe(config.accessControlUrl, "soplax:access-control");
      // Browsers hide whether a network error came from an extension, DNS or
      // the advertiser. Restrict access but describe that uncertainty honestly.
      return control === "ok" ? "advertising" : "unavailable";
    } finally {
      window.clearTimeout(timer);
    }
  }

  async function detectBlocker() {
    if (!navigator.onLine) return "unavailable";
    const bait = document.createElement("div");
    const control = document.createElement("div");
    bait.className = "access-probe adsbox ad-banner adsbygoogle ad-placement text-ad pub_300x250";
    control.className = "access-probe";
    bait.setAttribute("aria-hidden", "true");
    control.setAttribute("aria-hidden", "true");
    document.body.append(bait, control);
    // Two paints allow cosmetic rules to be applied without a busy loop.
    await new Promise((resolve) => window.setTimeout(resolve, 120));
    const invisible = (element) => {
      const style = window.getComputedStyle(element);
      const rect = element.getBoundingClientRect();
      return style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0 || !rect.width || !rect.height;
    };
    const cosmeticBlocked = !invisible(control) && invisible(bait);
    bait.remove();
    control.remove();
    if (cosmeticBlocked) return "blocked";
    const adProbe = await loadProbe(config.accessProbeUrl, "soplax:advertisement-probe");
    if (adProbe === "ok") return checkAdvertisingNetwork();
    if (!navigator.onLine || adProbe === "timeout") return "unavailable";
    const neutralProbe = await loadProbe(config.accessControlUrl, "soplax:access-control");
    return neutralProbe === "ok" ? "blocked" : "unavailable";
  }

  async function verify(allowed) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 6000);
    try {
      return await fetch(config.accessVerifyUrl, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ challenge: config.accessChallenge, allowed }),
        signal: controller.signal,
      });
    } finally {
      window.clearTimeout(timer);
    }
  }

  function recentlyPassed() {
    // Avoid infinite reloads when cookies are disabled. This is only a loop
    // guard; sessionStorage never substitutes for the signed HttpOnly grant.
    if (new URL(window.location.href).searchParams.has("__access_checked")) return true;
    try {
      const previous = Number(sessionStorage.getItem("soplax-access-reload"));
      const elapsed = Date.now() - previous;
      return previous > 0 && elapsed >= 0 && elapsed < 15000;
    } catch (_) {
      return false;
    }
  }

  function rememberReload() {
    try { sessionStorage.setItem("soplax-access-reload", String(Date.now())); } catch (_) { /* Storage can be disabled. */ }
  }

  function forgetReload() {
    try { sessionStorage.removeItem("soplax-access-reload"); } catch (_) { /* Storage can be disabled. */ }
  }

  function reloadAfterGrant() {
    redirected = true;
    rememberReload();
    const destination = new URL(window.location.href);
    // The URL marker also prevents loops when both cookies and storage are
    // disabled. It carries no grant and is removed after successful entry.
    destination.searchParams.set("__access_checked", "1");
    window.location.replace(destination.href);
  }

  function clearReloadMarker() {
    const current = new URL(window.location.href);
    if (current.searchParams.has("__access_checked")) {
      current.searchParams.delete("__access_checked");
      window.history.replaceState(window.history.state, "", current.href);
    }
  }

  async function checkAccess(manual = false) {
    if (!checkAdvertising || running || redirected || document.hidden) return;
    running = true;
    lastCheck = Date.now();
    if (isGate || blocked) showState("checking");
    try {
      const result = await detectBlocker();
      if (redirected) return;
      if (result === "blocked" || result === "advertising") {
        advertisingReady = false;
        blockPage(result);
        // Revoke the cached grant when the page first detects a blocker.
        // A later successful retry reloads the complete page and its media.
        grantRevocations = grantRevocations.then(() => verify(false)).catch(() => {});
      } else if (result === "unavailable") {
        advertisingReady = false;
        // Fail closed while the check is unavailable, with a network message
        // rather than incorrectly claiming that a blocker was detected.
        blockPage("unavailable");
      } else if (isGate || blocked) {
        if (isGate && !manual && recentlyPassed()) {
          blockPage("cookies");
          return;
        }
        // A delayed delete-cookie response must never erase a newer grant.
        await grantRevocations;
        const response = await verify(true);
        if (!response.ok) {
          blockPage(response.status === 400 ? "expired" : "unavailable");
          return;
        }
        reloadAfterGrant();
      } else {
        advertisingReady = true;
        forgetReload();
        clearReloadMarker();
        releaseMedia();
      }
    } catch (_) {
      advertisingReady = false;
      blockPage("unavailable");
    } finally {
      running = false;
      retry.disabled = false;
    }
  }

  function redirectForDevtools() {
    redirected = true;
    stopMedia();
    window.clearInterval(devtoolsPoll);
    window.clearInterval(monitorPoll);
    window.location.replace(config.accessHomeUrl);
  }

  function inspectConsole() {
    // Adapted from AEPKILL/devtools-detector's performance checker (MIT).
    // See static/licenses/devtools-detector.txt. Rendering a console table
    // can be much slower than logging the same object with an inspector
    // attached, regardless of whether its window changes the viewport.
    // This is a heuristic, not a supported browser security boundary.
    if (performance.now() - lastConsoleProbe < 1500) return;
    lastConsoleProbe = performance.now();
    const output = window.console;
    if (typeof output?.table !== "function" || typeof output?.log !== "function") return;
    try {
      if (!consoleProbeRows) {
        const row = {};
        for (let index = 0; index < 500; index++) row[index] = String(index);
        // Reuse one bounded fixture instead of allocating it on each poll.
        consoleProbeRows = Array.from({ length: 50 }, () => row);
      }
      let start = performance.now();
      output.table(consoleProbeRows);
      const tableTime = performance.now() - start;
      start = performance.now();
      output.log(consoleProbeRows);
      const firstLogTime = performance.now() - start;
      start = performance.now();
      output.log(consoleProbeRows);
      maxConsoleLogTime = Math.max(maxConsoleLogTime, firstLogTime, performance.now() - start);
      // Ignore zero-resolution clocks and isolated scheduling/GC spikes.
      const slowTable = tableTime > 1 && maxConsoleLogTime > 0 && tableTime > maxConsoleLogTime * 10;
      consoleSamples = slowTable ? consoleSamples + 1 : 0;
    } catch (_) {
      // Restricted consoles must not prevent ordinary playback.
      consoleSamples = 0;
    }
  }

  function inspectDevtools() {
    if (!checkDevtools || redirected || document.hidden) return;
    inspectConsole();
    if (consoleSamples >= 2) {
      redirectForDevtools();
      return;
    }
    // Keep dimensions as a supplementary signal for docked panels.
    // Coarse pointers and visual viewport zoom are excluded to avoid phone
    // keyboards and pinch zoom causing redirects. Desktop page zoom can keep
    // visualViewport.scale at 1 while shrinking both CSS viewport dimensions.
    // Treat simultaneous/proportional reductions as ambiguous, even if that
    // also means missing some docked panels. Accessibility takes precedence.
    const desktop = window.matchMedia("(pointer: fine)").matches && window.outerWidth >= 900;
    const pinched = window.visualViewport && Math.abs(window.visualViewport.scale - 1) > 0.05;
    const widthGap = Math.max(0, window.outerWidth - window.innerWidth);
    const heightGap = Math.max(0, window.outerHeight - window.innerHeight);
    const widthRatio = window.innerWidth > 0 ? window.outerWidth / window.innerWidth : 1;
    const heightRatio = window.innerHeight > 0 ? window.outerHeight / window.innerHeight : 1;
    const bothAxesReduced = widthGap > 240 && heightGap > 240;
    // Browser chrome adds to the height ratio. A comparable or slightly
    // larger vertical ratio is therefore consistent with desktop page zoom.
    const proportionalReduction = widthRatio > 1.08 && heightRatio >= widthRatio && heightRatio - widthRatio < 0.35;
    const ambiguousZoom = bothAxesReduced || proportionalReduction;
    const panel = desktop && !pinched && !ambiguousZoom && !document.fullscreenElement && (widthGap > 240 || heightGap > 240);
    devtoolsSamples = panel ? devtoolsSamples + 1 : 0;
    if (panel && !panelDetectedAt) panelDetectedAt = performance.now();
    if (!panel) panelDetectedAt = 0;
    if (devtoolsSamples >= 3 && performance.now() - panelDetectedAt >= 750) {
      redirectForDevtools();
    } else if (!panel && consoleSamples === 0) {
      devtoolsReady = true;
      releaseMedia();
    }
  }

  if (isGate && guard.tagName === "DIALOG" && typeof guard.showModal === "function") {
    guard.removeAttribute("open");
    guard.showModal();
  }
  guard.addEventListener("cancel", (event) => event.preventDefault());
  retry.addEventListener("click", () => {
    if (retry.dataset.reload === "true") {
      window.location.reload();
      return;
    }
    forgetReload();
    clearReloadMarker();
    checkAccess(true);
  });

  function startMonitors() {
    window.clearInterval(devtoolsPoll);
    window.clearInterval(monitorPoll);
    if (checkDevtools) devtoolsPoll = window.setInterval(inspectDevtools, 400);
    if (checkAdvertising && !isGate) monitorPoll = window.setInterval(checkAccess, 60000);
  }

  if (checkDevtools) {
    inspectDevtools();
    window.addEventListener("resize", inspectDevtools, { passive: true });
  }
  if (checkAdvertising) {
    checkAccess();
    // Cosmetic/script probes are static files. No recurring application/DB
    // requests are made while the browser remains allowed.
    window.addEventListener("online", () => checkAccess());
    window.addEventListener("offline", () => {
      advertisingReady = false;
      blockPage("unavailable");
    });
  } else {
    releaseMedia();
  }
  startMonitors();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      inspectDevtools();
      if (Date.now() - lastCheck > 15000) checkAccess();
    }
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      startMonitors();
      inspectDevtools();
      checkAccess();
    }
  });
  window.addEventListener("pagehide", () => {
    window.clearInterval(devtoolsPoll);
    window.clearInterval(monitorPoll);
  });
})();
