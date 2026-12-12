"use strict";

// Video Slider: ExoClick's script runs only inside a sandboxed frame (no
// allow-same-origin), so it cannot touch this page. The frame stays invisible
// and click-through until the creative appears, and is removed if nothing
// shows, when the provider closes it or when the visitor closes it.
(() => {
  const config = document.querySelector("[data-video-slider]");
  if (!config) return;

  const { videoSliderFrame: src, videoSliderTitle: title, videoSliderClose: closeLabel } = config.dataset;
  const period = Number(config.dataset.videoSliderPeriod) * 60_000;
  if (!src || !(period > 0)) return;

  const STORAGE_KEY = "soplax:video-slider:last-shown";
  const START_DELAY = 4_000;
  const NO_FILL_TIMEOUT = 20_000;
  const LOADING_SIZE = { width: 420, height: 300 };
  const MAX_SIZE = { width: 480, height: 400 };
  const MIN_SIZE = 40;
  const desktop = window.matchMedia("(width >= 70rem)");

  let accessBlocked = document.documentElement.dataset.accessBlocked === "true";
  let slider = null;
  let frame = null;
  let shown = false;
  let noFillTimer;

  const shownRecently = () => {
    try {
      const last = Number(localStorage.getItem(STORAGE_KEY));
      const elapsed = Date.now() - last;
      return last > 0 && elapsed >= 0 && elapsed < period;
    } catch {
      return false;
    }
  };

  const remember = () => {
    try {
      localStorage.setItem(STORAGE_KEY, String(Date.now()));
    } catch {
      /* Without storage the slider still shows only once per page. */
    }
  };

  const fit = ({ width, height }) => {
    frame.width = String(width);
    frame.height = String(height);
  };

  const remove = () => {
    window.clearTimeout(noFillTimer);
    window.removeEventListener("message", onMessage);
    desktop.removeEventListener("change", onViewportChange);
    slider?.remove();
    slider = null;
    frame = null;
  };

  function onMessage(event) {
    if (!frame || event.source !== frame.contentWindow || event.data?.type !== "soplax:video-slider") return;
    const width = Math.min(Number(event.data.width) || 0, MAX_SIZE.width);
    const height = Math.min(Number(event.data.height) || 0, MAX_SIZE.height);

    if (width < MIN_SIZE || height < MIN_SIZE) {
      // Nothing yet, or the provider's own close button removed the creative.
      if (shown) remove();
      return;
    }
    if (!shown) {
      shown = true;
      window.clearTimeout(noFillTimer);
      remember();
      slider.dataset.state = "ready";
    }
    fit({ width, height });
  }

  function onViewportChange() {
    if (!desktop.matches) remove();
  }

  const mount = () => {
    if (accessBlocked || slider || !desktop.matches || shownRecently()) return;

    slider = document.createElement("aside");
    slider.className = "video-slider";
    slider.dataset.state = "loading";
    slider.setAttribute("aria-label", title || "Advertisement");

    const close = document.createElement("button");
    close.type = "button";
    close.className = "video-slider__close";
    close.setAttribute("aria-label", closeLabel || "Close advertisement");
    close.innerHTML = '<span aria-hidden="true">×</span>';
    close.addEventListener("click", remove);

    frame = document.createElement("iframe");
    frame.className = "video-slider__frame";
    frame.title = title || "Advertisement";
    frame.scrolling = "no";
    frame.allow = "autoplay";
    frame.referrerPolicy = "strict-origin-when-cross-origin";
    // No allow-same-origin or allow-top-navigation: the provider cannot reach this page.
    frame.sandbox.add("allow-scripts", "allow-popups", "allow-popups-to-escape-sandbox");
    fit(LOADING_SIZE);
    frame.src = src;

    slider.append(close, frame);
    window.addEventListener("message", onMessage);
    desktop.addEventListener("change", onViewportChange);
    noFillTimer = window.setTimeout(() => {
      if (!shown) remove();
    }, NO_FILL_TIMEOUT);
    document.body.append(slider);
  };

  document.addEventListener("soplax:access-blocked", () => {
    accessBlocked = true;
    remove();
  });

  const start = () => window.setTimeout(mount, START_DELAY);

  const ageGate = document.getElementById("age-gate");
  if (!ageGate) {
    start();
    return;
  }
  // The shared script removes the dialog only after the visitor confirms their age.
  const gateObserver = new MutationObserver(() => {
    if (!ageGate.isConnected) {
      gateObserver.disconnect();
      start();
    }
  });
  gateObserver.observe(ageGate.parentNode, { childList: true });
})();
