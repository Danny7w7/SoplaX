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
  let frame;
  let timer;

  function allowed() {
    return document.documentElement.dataset.accessBlocked !== "true" && !document.getElementById("age-gate");
  }

  function finish(resume = true) {
    if (!active) return;
    active = false;
    window.clearTimeout(timer);
    const restoreFocus = document.activeElement === frame;
    frame?.remove();
    frame = undefined;
    overlay.hidden = true;
    delete player.dataset.prerollActive;
    video.inert = false;
    controls.inert = false;
    if (restoreFocus) controls.querySelector("[data-player-play]")?.focus({ preventScroll: true });
    if (resume && allowed()) {
      // Some mobile browsers require another tap after asynchronous playback.
      video.play().catch(() => {});
    }
  }

  function start() {
    if (!allowed() || active) return true;
    if (attempted) return false;
    attempted = true;
    active = true;
    video.pause();
    video.inert = true;
    controls.inert = true;
    player.dataset.prerollActive = "";
    overlay.hidden = false;
    status.hidden = false;
    frame = document.createElement("iframe");
    frame.title = player.dataset.prerollTitle || "Advertisement before the video";
    frame.allow = "autoplay; fullscreen";
    frame.referrerPolicy = "strict-origin-when-cross-origin";
    // This is our own document, with its own CSP forbidding remote scripts.
    frame.addEventListener("load", () => {
      frame?.contentWindow.postMessage({ type: "soplax:preroll:start", muted: video.muted, volume: video.volume }, location.origin);
    }, { once: true });
    frame.addEventListener("error", () => finish(), { once: true });
    frame.src = player.dataset.prerollFrame;
    overlay.append(frame);
    // Includes the document, VAST wrappers and the first media frame.
    timer = window.setTimeout(() => finish(), 8000);
    return true;
  }

  video.addEventListener("soplax:before-play", (event) => {
    if (start()) event.preventDefault();
  });
  // Native controls and media keys use the same entry point as custom controls.
  video.addEventListener("play", () => {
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
      finish();
    }
  });
  document.addEventListener("soplax:access-blocked", () => finish(false));
  window.addEventListener("pagehide", () => finish(false));
})();
