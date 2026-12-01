"use strict";

(() => {
  const guard = document.querySelector("[data-access-guard]");
  if (!guard) return;

  const config = guard.dataset;
  const checkAdvertising = config.accessCheck === "true";
  const checkDevtools = config.accessDevtools === "true";
  const retry = guard.querySelector("[data-access-retry]");
  const title = guard.querySelector("[data-access-title]");
  const message = guard.querySelector("[data-access-message]");
  const instructions = guard.querySelector("[data-access-instructions]");
  const hint = guard.querySelector("[data-access-hint]");
  const help = guard.querySelector("[data-access-help]");
  let running = false;
  let blocked = false;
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
  let previousFocus;
  const inertByGuard = new Set();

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
    if (blocked || redirected || !devtoolsReady) return;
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

  function blockPage() {
    if (!blocked) {
      blocked = true;
      previousFocus = document.activeElement;
      document.documentElement.dataset.accessBlocked = "true";
      // Pause playback without deleting catalog, media, ad frames or URLs.
      document.querySelectorAll("video, audio").forEach((media) => media.pause());
      // Keep the age dialog open underneath; closing this modal restores it.
      if (typeof guard.showModal === "function") {
        guard.showModal();
      } else {
        guard.setAttribute("open", "");
        for (const element of document.body.children) {
          if (element !== guard && !element.hasAttribute("inert")) {
            element.setAttribute("inert", "");
            inertByGuard.add(element);
          }
        }
      }
    }
    title.textContent = "¿Nos echas una patita?";
    message.textContent = "La publicidad nos ayuda a pagar los servidores y el dominio para que SoplaX siga disponible para ti.";
    instructions.hidden = false;
    if (help) help.hidden = false;
    hint.hidden = true;
    retry.hidden = false;
    retry.textContent = "Ya permití los anuncios";
    retry.focus({ preventScroll: true });
  }

  function setDetectionState(state) {
    guard.dataset.accessState = state;
    if (state === "detected") {
      blockPage();
      return;
    }
    const wasBlocked = blocked;
    blocked = false;
    document.documentElement.dataset.accessBlocked = "false";
    if (guard.open && typeof guard.close === "function") guard.close();
    else guard.removeAttribute("open");
    inertByGuard.forEach((element) => element.removeAttribute("inert"));
    inertByGuard.clear();
    if (wasBlocked && previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
    releaseMedia();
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

  async function detectBlocker() {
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
    let controlInvisible;
    let cosmeticBlocked;
    try {
      controlInvisible = invisible(control);
      cosmeticBlocked = !controlInvisible && invisible(bait);
    } finally {
      bait.remove();
      control.remove();
    }
    if (cosmeticBlocked) return "detected";
    if (controlInvisible || !navigator.onLine) return "pending";
    const adProbe = await loadProbe(config.accessProbeUrl, "soplax:advertisement-probe");
    // Script errors/timeouts cannot distinguish filters from DNS, connection
    // failures or missing files. Provider availability/ad fill is not evidence.
    return adProbe === "ok" && navigator.onLine ? "not-detected" : "pending";
  }

  async function checkAccess() {
    if (!checkAdvertising || running || redirected || document.hidden) return;
    running = true;
    lastCheck = Date.now();
    retry.disabled = true;
    guard.setAttribute("aria-busy", "true");
    try {
      const result = await detectBlocker();
      if (!redirected) setDetectionState(result);
    } catch (_) {
      if (!redirected) setDetectionState("pending");
    } finally {
      running = false;
      retry.disabled = false;
      guard.removeAttribute("aria-busy");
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

  guard.addEventListener("cancel", (event) => event.preventDefault());
  retry.addEventListener("click", () => checkAccess());
  // A programmatic/autoplay request must not resume media behind the modal.
  document.addEventListener("play", (event) => {
    if (blocked && typeof event.target.pause === "function") event.target.pause();
  }, true);

  function startMonitors() {
    window.clearInterval(devtoolsPoll);
    window.clearInterval(monitorPoll);
    if (checkDevtools) devtoolsPoll = window.setInterval(inspectDevtools, 400);
    if (checkAdvertising) monitorPoll = window.setInterval(checkAccess, 60000);
  }

  if (checkDevtools) {
    inspectDevtools();
    window.addEventListener("resize", inspectDevtools, { passive: true });
  }
  // Defer advertising detection until after the initial render has painted.
  releaseMedia();
  if (checkAdvertising) {
    window.requestAnimationFrame(() => window.setTimeout(() => checkAccess(), 0));
    window.addEventListener("online", () => checkAccess());
    window.addEventListener("offline", () => checkAccess());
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
