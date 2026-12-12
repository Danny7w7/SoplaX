"use strict";

// Runs inside the sandboxed slider frame, next to ExoClick's ad-provider.js.
// It only reports how much of the frame's bottom-right corner the creative
// covers, so the page can show the frame, fit it and remove it when it closes.
(window.AdProvider = window.AdProvider || []).push({ serve: {} });

(() => {
  const IGNORED = new Set(["SCRIPT", "STYLE", "LINK", "META", "NOSCRIPT"]);
  let last = "";

  const measure = () => {
    let left = innerWidth;
    let top = innerHeight;
    for (const element of document.body.querySelectorAll("*")) {
      if (IGNORED.has(element.tagName)) continue;
      const box = element.getBoundingClientRect();
      if (box.width < 2 || box.height < 2 || box.right <= 0 || box.bottom <= 0) continue;
      const style = getComputedStyle(element);
      if (style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0) continue;
      left = Math.min(left, Math.max(0, box.left));
      top = Math.min(top, Math.max(0, box.top));
    }
    return { width: Math.ceil(innerWidth - left), height: Math.ceil(innerHeight - top) };
  };

  setInterval(() => {
    const size = measure();
    const key = `${size.width}x${size.height}`;
    if (key === last) return;
    last = key;
    // The frame has an opaque origin; the page checks the message source instead.
    parent.postMessage({ type: "soplax:video-slider", ...size }, "*");
  }, 500);
})();
