"use strict";

(() => {
  const cardMedia = document.querySelectorAll(".ad-slot__media");
  if (cardMedia.length) {
    const fitCards = new ResizeObserver((entries) => {
      for (const { target, contentRect } of entries) {
        const creative = target.querySelector(".ad-slot__creative");
        if (creative.hasAttribute("data-ad-native")) {
          // Match the title/brand area in providers/exoclick-native.css.
          creative.style.setProperty("--native-height", `${contentRect.width * 9 / 16 + 76}px`);
          continue;
        }
        const scale = Math.min(
          contentRect.width / creative.offsetWidth,
          contentRect.height / creative.offsetHeight
        );
        if (Number.isFinite(scale) && scale > 0) {
          creative.style.setProperty("--ad-scale", scale);
        }
      }
    });
    cardMedia.forEach((media) => fitCards.observe(media));
  }

  const creatives = document.querySelectorAll("[data-ad-url]");
  if (!creatives.length || !("IntersectionObserver" in window)) {
    return;
  }
  let accessBlocked = document.documentElement.dataset.accessBlocked === "true";
  let creativeObserver;
  let gateObserver;
  document.addEventListener("soplax:access-blocked", () => {
    accessBlocked = true;
    creativeObserver?.disconnect();
    gateObserver?.disconnect();
  });

  const start = () => {
    if (accessBlocked) return;
    const observer = new IntersectionObserver((entries) => {
      for (const { target, isIntersecting } of entries) {
        if (accessBlocked || !target.dataset.adUrl || !isIntersecting || target.querySelector(".ad-slot__frame")) {
          continue;
        }

        const { width, height } = target.getBoundingClientRect();
        const { adWidth, adHeight, adUrl } = target.dataset;
        if (!width || !height || target.clientWidth < Number(adWidth) || target.clientHeight < Number(adHeight)) {
          continue;
        }

        observer.unobserve(target);
        const frame = document.createElement("iframe");
        frame.className = "ad-slot__frame";
        frame.title = target.dataset.adTitle || "Advertisement";
        if (target.hasAttribute("data-ad-native")) {
          frame.width = String(Math.round(target.clientWidth));
          frame.height = String(Math.round(target.clientHeight));
        } else {
          frame.width = adWidth;
          frame.height = adHeight;
        }
        frame.scrolling = "no";
        frame.marginWidth = "0";
        frame.marginHeight = "0";
        frame.referrerPolicy = "strict-origin-when-cross-origin";
        // ExoClick needs its own origin to render creatives and access its storage.
        frame.sandbox.add("allow-scripts", "allow-popups", "allow-same-origin");
        frame.src = adUrl;
        target.append(frame);
      }
    }, { rootMargin: "200px 0px" });
    creativeObserver = observer;
    creatives.forEach((creative) => observer.observe(creative));
  };

  const ageGate = document.getElementById("age-gate");
  if (!ageGate) {
    start();
    return;
  }

  // El script común retira el diálogo solo después de aceptar la verificación.
  gateObserver = new MutationObserver(() => {
    if (!ageGate.isConnected) {
      gateObserver.disconnect();
      start();
    }
  });
  gateObserver.observe(ageGate.parentNode, { childList: true });
})();
