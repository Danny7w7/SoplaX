const video = document.getElementById("my-video");
const player = video?.closest("[data-pause-ad-frame]");

if (player) {
  const surface = video.parentElement;
  let played = false;
  let frame;
  let ready = false;
  let timeout;

  function canShow() {
    return played && video.paused && !video.ended && !video.error &&
      !video.webkitDisplayingFullscreen && document.pictureInPictureElement !== video &&
      !player.hasAttribute("data-preroll-active") &&
      document.documentElement.dataset.accessBlocked !== "true" && !document.getElementById("age-gate");
  }

  function removeAd() {
    if (!frame) return;
    window.clearTimeout(timeout);
    const restoreFocus = document.activeElement === frame;
    frame.remove();
    frame = undefined;
    ready = false;
    if (restoreFocus) player.querySelector("[data-player-play]")?.focus({ preventScroll: true });
  }

  video.addEventListener("playing", () => { played = true; });
  video.addEventListener("pause", () => {
    if (frame || !canShow() || surface.clientHeight < 128) return;
    frame = document.createElement("iframe");
    frame.className = "player__pause-ad";
    frame.title = player.dataset.pauseAdTitle || "Advertisement during pause";
    frame.hidden = true;
    frame.src = player.dataset.pauseAdFrame;
    surface.append(frame);
    timeout = window.setTimeout(removeAd, 8000);
  });

  window.addEventListener("message", (event) => {
    if (!frame || event.origin !== location.origin || event.source !== frame.contentWindow) return;
    if (event.data?.type === "soplax:pause-ad:done" && !ready) {
      removeAd();
    } else if (event.data?.type === "soplax:pause-ad:ready" && !ready) {
      if (!canShow()) {
        removeAd();
        return;
      }
      window.clearTimeout(timeout);
      ready = true;
      frame.hidden = false;
      frame.contentWindow.postMessage({ type: "soplax:pause-ad:shown" }, location.origin);
    }
  });

  for (const event of ["play", "ended", "error", "enterpictureinpicture", "webkitbeginfullscreen"]) {
    video.addEventListener(event, removeAd);
  }
  video.addEventListener("emptied", () => {
    played = false;
    removeAd();
  });
  document.addEventListener("soplax:access-blocked", removeAd);
  window.addEventListener("pagehide", removeAd);
}
