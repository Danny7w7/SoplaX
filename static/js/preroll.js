"use strict";

(() => {
  const video = document.getElementById("my-video");
  const player = video?.closest("[data-preroll-frame]");
  const overlay = player?.querySelector("[data-preroll]");
  if (!overlay) return;
  const status = overlay.querySelector("[data-preroll-status]");
  const controls = player.querySelector(".player__controls");
  let attempted = false;
  let active = false;
  let unlockingMain = false;
  let frame;
  let frameLoaded = false;
  let pendingStartOptions = null;
  let timer;
  let gateObserver;
  // Time the finished ad's document stays alive, hidden, so its last pixels can leave.
  const trackingGrace = 3000;

  function allowed() {
    return document.documentElement.dataset.accessBlocked !== "true" && !document.getElementById("age-gate");
  }

  function removeFrame({ afterTracking = false } = {}) {
    const finished = frame;
    frame = undefined;
    frameLoaded = false;
    pendingStartOptions = null;
    if (!finished) return;
    if (!afterTracking) {
      finished.remove();
      return;
    }
    // The ad has already stopped its own media. Removing its document right away
    // would cancel the skip, complete or error pixels it has just sent.
    finished.inert = true;
    window.setTimeout(() => finished.remove(), trackingGrace);
  }

  function dispatchFrameStart(options, { synchronous = false } = {}) {
    if (!frame?.contentWindow) return false;
    if (typeof frame.contentWindow.__soplaxPrerollStart === "function") {
      frame.contentWindow.__soplaxPrerollStart(
        { ...options, onDone: () => finish(true, { fromAd: true }) },
        { fromUserGesture: synchronous },
      );
      return true;
    }
    if (!synchronous && frameLoaded) {
      frame.contentWindow.postMessage({ type: "soplax:preroll:start", ...options }, location.origin);
      return true;
    }
    return false;
  }

  // Pre-mount the local shell document (zero VAST or remote ad requests until Play)
  // so iOS Safari can synchronously unlock the ad <video> inside the user's Play tap.
  function prepare({ force = false } = {}) {
    if (frame || (!force && attempted) || !allowed()) return;
    frame = document.createElement("iframe");
    frame.title = player.dataset.prerollTitle || "Advertisement before the video";
    frame.allow = "autoplay; fullscreen";
    frame.referrerPolicy = "strict-origin-when-cross-origin";
    frame.inert = true;
    // This is our own document, with its own CSP forbidding remote scripts.
    frame.addEventListener("load", () => {
      frameLoaded = true;
      if (active && pendingStartOptions) {
        const options = pendingStartOptions;
        pendingStartOptions = null;
        dispatchFrameStart(options);
      }
    }, { once: true });
    frame.addEventListener("error", () => {
      if (active) finish();
      else removeFrame();
    }, { once: true });
    frame.src = player.dataset.prerollFrame;
    overlay.append(frame);
  }

  function unlockMainVideo() {
    if (unlockingMain) return;
    unlockingMain = true;
    const prevMuted = video.muted;
    try {
      video.muted = true;
      const attempt = video.play();
      if (attempt && typeof attempt.catch === "function") attempt.catch(() => {});
      video.pause();
    } catch {
      // Ignore if the browser rejects priming before metadata loads.
    } finally {
      video.muted = prevMuted;
      unlockingMain = false;
    }
  }

  function finish(resume = true, { fromAd = false } = {}) {
    if (!active) {
      if (!resume) removeFrame();
      return;
    }
    active = false;
    window.clearTimeout(timer);
    const restoreFocus = document.activeElement === frame;
    removeFrame({ afterTracking: fromAd });
    overlay.hidden = true;
    delete player.dataset.prerollActive;
    video.inert = false;
    controls.inert = false;
    if (restoreFocus) controls.querySelector("[data-player-play]")?.focus({ preventScroll: true });
    if (resume && allowed()) {
      // Synchronous call when triggered from Skip keeps iOS Safari's user gesture active.
      const attempt = video.play();
      if (attempt && typeof attempt.catch === "function") attempt.catch(() => {});
    }
  }

  function start() {
    if (!allowed() || active) return true;
    if (attempted) return false;
    attempted = true;
    active = true;
    const startOptions = { muted: video.muted, volume: video.volume };
    video.pause();
    controls.inert = true;
    player.dataset.prerollActive = "";
    overlay.hidden = false;
    status.hidden = false;
    unlockMainVideo();
    video.inert = true;
    prepare({ force: true });
    if (frame) frame.inert = false;
    if (!dispatchFrameStart(startOptions, { synchronous: true })) {
      pendingStartOptions = startOptions;
    }
    // Includes the document, VAST wrappers and the first media frame.
    timer = window.setTimeout(() => finish(), 8000);
    return true;
  }

  video.addEventListener("soplax:before-play", (event) => {
    if (start()) event.preventDefault();
  });
  // Native controls and media keys use the same entry point as custom controls.
  video.addEventListener("play", () => {
    if (unlockingMain) return;
    if (start()) video.pause();
  });
  window.addEventListener("message", (event) => {
    if (!active || event.source !== frame?.contentWindow || event.origin !== location.origin) return;
    if (event.data?.type === "soplax:preroll:started") {
      window.clearTimeout(timer);
      status.hidden = true;
    } else if (event.data?.type === "soplax:preroll:interaction") {
      window.clearTimeout(timer);
      status.hidden = true;
    } else if (event.data?.type === "soplax:preroll:done") {
      finish(true, { fromAd: true });
    }
  });
  document.addEventListener("soplax:access-blocked", () => {
    gateObserver?.disconnect();
    finish(false);
  });
  window.addEventListener("pagehide", () => {
    gateObserver?.disconnect();
    finish(false);
  });

  const ageGate = document.getElementById("age-gate");
  if (ageGate && typeof MutationObserver === "function" && ageGate.parentNode) {
    gateObserver = new MutationObserver(() => {
      if (!ageGate.isConnected) {
        gateObserver.disconnect();
        prepare({ force: true });
      }
    });
    gateObserver.observe(ageGate.parentNode, { childList: true });
  } else {
    prepare({ force: true });
  }
})();
