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
  let startupChecks = [];
  let adObserver;
  let adRecheckTimer;
  let recheckRequested = false;
  let pageActive = true;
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
    title.textContent = config.blockedTitle || "Can you lend us a paw?";
    message.textContent = config.blockedMessage || "Advertising helps cover the server and domain costs that keep SoplaX available.";
    instructions.hidden = false;
    if (help) help.hidden = false;
    hint.hidden = true;
    retry.hidden = false;
    retry.textContent = config.blockedRetry || "I have allowed ads";
    retry.focus({ preventScroll: true });
  }

  function setDetectionState(state) {
    guard.dataset.accessState = state;
    if (state === "detected") {
      blockPage();
      return;
    }
    const wasBlocked = blocked;
    delete guard.dataset.accessEvidence;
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
    const control = document.createElement("div");
    control.className = "access-probe";
    control.setAttribute("aria-hidden", "true");
    const baits = [
      ["div", "ad-banner", "adsbox ad-banner ad-placement text-ad pub_300x250"],
      ["ins", "", "adsbygoogle"],
      ["div", "ad_container", "ad-unit ad-container banner-ad advertisement"],
    ].map(([tag, id, classes]) => {
      const bait = document.createElement(tag);
      bait.className = `access-probe ${classes}`;
      if (id) bait.id = id;
      bait.setAttribute("aria-hidden", "true");
      return bait;
    });
    document.body.append(...baits, control);
    const invisible = (element) => {
      const style = window.getComputedStyle(element);
      const rect = element.getBoundingClientRect();
      return style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0 || !rect.width || !rect.height;
    };
    let controlInvisible;
    let cosmeticBlocked;
    try {
      // Require the same positive signal in two samples, allowing late
      // cosmetic rules to settle without mistaking a layout change for a filter.
      await new Promise((resolve) => window.setTimeout(resolve, 120));
      controlInvisible = invisible(control);
      const hiddenBaits = baits.filter((bait) => !controlInvisible && invisible(bait));
      const hiddenFrames = hiddenAdFrames();
      if (hiddenBaits.length || hiddenFrames.length) {
        await new Promise((resolve) => window.setTimeout(resolve, 120));
        controlInvisible = invisible(control);
        cosmeticBlocked = (!controlInvisible && hiddenBaits.some(invisible)) ||
          hiddenAdFrames().some((frame) => hiddenFrames.includes(frame));
      }
    } finally {
      baits.forEach((bait) => bait.remove());
      control.remove();
    }
    if (cosmeticBlocked) {
      guard.dataset.accessEvidence = "cosmetic";
      return "detected";
    }
    if (controlInvisible || !navigator.onLine) return "pending";
    let adProbe = await loadProbe(config.accessProbeUrl, "soplax:advertisement-probe");
    if (adProbe === "error" && navigator.onLine) {
      await new Promise((resolve) => window.setTimeout(resolve, 120));
      adProbe = await loadProbe(config.accessProbeUrl, "soplax:advertisement-probe");
    }
    const lateFrames = hiddenAdFrames();
    if (lateFrames.length) {
      await new Promise((resolve) => window.setTimeout(resolve, 120));
      if (hiddenAdFrames().some((frame) => lateFrames.includes(frame))) {
        guard.dataset.accessEvidence = "cosmetic";
        return "detected";
      }
    }
    // Script errors/timeouts cannot distinguish filters from DNS, connection
    // failures or missing files. Provider availability/ad fill is not evidence.
    if (adProbe !== "ok" || !navigator.onLine || !pageActive) return "pending";
    return detectSelectiveNetworkBlocking();
  }

  async function probeConnection(url) {
    const target = new URL(url, window.location.href);
    const external = target.origin !== new URL(window.location.href).origin;
    const controller = new AbortController();
    let policyBlocked = false;
    const onPolicyViolation = (event) => {
      if (event.effectiveDirective === "connect-src" && event.blockedURI && target.href.startsWith(event.blockedURI)) {
        policyBlocked = true;
      }
    };
    document.addEventListener("securitypolicyviolation", onPolicyViolation);
    const timer = window.setTimeout(() => controller.abort(), 3500);
    try {
      const response = await fetch(target.href, {
        method: "HEAD", mode: external ? "no-cors" : "same-origin", credentials: "omit",
        referrerPolicy: "no-referrer", redirect: "follow", cache: "no-store", signal: controller.signal,
      });
      // Opaque HTTP responses (including 403/404/503) prove reachability.
      return external || response.ok ? "ok" : "error";
    } catch (_) {
      // CSP reports are dispatched asynchronously after a rejected fetch.
      await new Promise((resolve) => window.setTimeout(resolve, 0));
      if (policyBlocked) return "policy";
      return controller.signal.aborted ? "timeout" : "error";
    } finally {
      window.clearTimeout(timer);
      document.removeEventListener("securitypolicyviolation", onPolicyViolation);
    }
  }

  async function detectSelectiveNetworkBlocking() {
    const advertising = (config.accessNetworkUrls || "").trim().split(/\s+/).filter(Boolean);
    const controls = (config.accessNetworkControls || "").trim().split(/\s+/).filter(Boolean);
    if (advertising.length !== 2 || controls.length !== 2 || !config.accessControlUrl) return "pending";
    const all = (results, state) => results.every((result) => result === state);
    const checkControls = () => Promise.all([config.accessControlUrl, ...controls].map(probeConnection));
    const first = await Promise.all(advertising.map(probeConnection));
    if (!navigator.onLine || !pageActive) return "pending";
    if (all(first, "ok")) return "not-detected";
    if (!all(first, "error") || !all(await checkControls(), "ok")) return "pending";
    if (!navigator.onLine || !pageActive) return "pending";
    await new Promise((resolve) => window.setTimeout(resolve, 120));
    const [second, confirmationControls] = await Promise.all([
      Promise.all(advertising.map(probeConnection)), checkControls(),
    ]);
    if (!navigator.onLine || !pageActive || !all(confirmationControls, "ok")) return "pending";
    if (all(second, "error")) {
      // Explicitly authorized heuristic: two advertisers fail in both rounds,
      // while local and independent external controls succeed in both rounds.
      guard.dataset.accessEvidence = "selective-network";
      return "detected";
    }
    return all(second, "ok") ? "not-detected" : "pending";
  }

  function hiddenAdFrames() {
    const hiddenByStyle = (element) => {
      const style = window.getComputedStyle(element);
      return style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0;
    };
    return Array.from(document.querySelectorAll("[data-ad-url] .ad-slot__frame")).filter((frame) => {
      const host = frame.parentElement;
      const rect = host.getBoundingClientRect();
      // Opera can hide the real iframe while allowing generic DIV/script bait.
      // Our ad loader never hides frames after network errors or empty fill.
      // Ignore responsive slots with no visible host and absent/unloaded ads.
      return rect.width > 0 && rect.height > 0 && !hiddenByStyle(host) && hiddenByStyle(frame);
    });
  }

  function queueAdCheck() {
    if (!pageActive || redirected) return;
    window.clearTimeout(adRecheckTimer);
    adRecheckTimer = window.setTimeout(() => {
      if (running) recheckRequested = true;
      else checkAccess();
    }, 120);
  }

  async function checkAccess() {
    if (!checkAdvertising || running || redirected || document.hidden || !pageActive) return;
    running = true;
    lastCheck = Date.now();
    retry.disabled = true;
    guard.setAttribute("aria-busy", "true");
    try {
      const result = await detectBlocker();
      if (!redirected && pageActive) setDetectionState(result);
    } catch (_) {
      if (!redirected && pageActive) setDetectionState("pending");
    } finally {
      running = false;
      retry.disabled = false;
      guard.removeAttribute("aria-busy");
      if (recheckRequested) {
        recheckRequested = false;
        queueAdCheck();
      }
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

  function isHeadlessCrawler() {
    return Boolean(navigator.webdriver) || window.outerWidth === 0 || window.outerHeight === 0;
  }

  function inspectDevtools() {
    if (!checkDevtools || redirected || document.hidden) return;
    if (isHeadlessCrawler()) {
      devtoolsReady = true;
      releaseMedia();
      return;
    }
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
    startupChecks.forEach((timer) => window.clearTimeout(timer));
    startupChecks = [];
    adObserver?.disconnect();
    if (checkDevtools) devtoolsPoll = window.setInterval(inspectDevtools, 400);
    if (checkAdvertising) {
      monitorPoll = window.setInterval(checkAccess, 60000);
      // Bounded follow-ups catch filters injected after the first paint.
      startupChecks = [1000, 3000].map((delay) => window.setTimeout(() => checkAccess(), delay));
    }
    if (checkAdvertising && typeof MutationObserver === "function") {
      adObserver = new MutationObserver(queueAdCheck);
      document.querySelectorAll("[data-ad-url]").forEach((host) => adObserver.observe(host, {
        childList: true, subtree: true, attributes: true, attributeFilter: ["style", "class", "hidden"],
      }));
    }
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
    pageActive = true;
    if (event.persisted) {
      startMonitors();
      inspectDevtools();
      checkAccess();
    }
  });
  window.addEventListener("pagehide", () => {
    pageActive = false;
    window.clearInterval(devtoolsPoll);
    window.clearInterval(monitorPoll);
    startupChecks.forEach((timer) => window.clearTimeout(timer));
    startupChecks = [];
    window.clearTimeout(adRecheckTimer);
    adObserver?.disconnect();
  });
})();
