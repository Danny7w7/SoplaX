"use strict";

// Comportamientos comunes de SoplaX. Mejora progresiva: todo funciona sin JavaScript.

// Verificación de edad: convierte el diálogo en modal y recuerda la aceptación durante un año.
const ageGate = document.getElementById("age-gate");
if (ageGate && typeof ageGate.showModal === "function") {
  ageGate.removeAttribute("open");
  ageGate.showModal();
  ageGate.addEventListener("cancel", (event) => event.preventDefault());
  ageGate.addEventListener("close", () => {
    if (ageGate.returnValue !== "accept") {
      ageGate.showModal();
      return;
    }
    const secure = window.location.protocol === "https:" ? "; Secure" : "";
    document.cookie = `soplax_age_ok=1; Max-Age=31536000; Path=/; SameSite=Lax${secure}`;
    ageGate.remove();
  });
}

// Cabecera: muestra el borde inferior al desplazarse.
const siteHeader = document.querySelector("[data-site-header]");
if (siteHeader) {
  const updateHeader = () => siteHeader.classList.toggle("is-scrolled", window.scrollY > 4);
  updateHeader();
  window.addEventListener("scroll", updateHeader, { passive: true });
}

// Menú de cuenta (Popover API): se alinea bajo su botón al abrirse.
const accountMenu = document.getElementById("account-menu");
const accountTrigger = document.querySelector('[popovertarget="account-menu"]');
if (accountMenu && accountTrigger && typeof accountMenu.showPopover === "function") {
  const placeMenu = () => {
    const rect = accountTrigger.getBoundingClientRect();
    const viewportWidth = document.documentElement.clientWidth;
    accountMenu.style.top = `${rect.bottom + 8}px`;
    accountMenu.style.right = `${Math.max(viewportWidth - rect.right, 8)}px`;
  };
  accountMenu.addEventListener("beforetoggle", (event) => {
    if (event.newState === "open") {
      placeMenu();
    }
  });
  window.addEventListener("resize", () => {
    if (accountMenu.matches(":popover-open")) {
      placeMenu();
    }
  });

  const actions = [...accountMenu.querySelectorAll(".menu__item")];
  const navigateMenu = (event) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
      return;
    }
    event.preventDefault();
    if (!accountMenu.matches(":popover-open")) {
      accountTrigger.click();
    }
    const current = actions.indexOf(document.activeElement);
    let next = current + 1;
    if (event.key === "ArrowUp") {
      next = current === -1 ? actions.length - 1 : current - 1;
    }
    actions[Math.max(0, Math.min(next, actions.length - 1))]?.focus();
  };
  accountTrigger.addEventListener("keydown", navigateMenu);
  accountMenu.addEventListener("keydown", navigateMenu);
}

// Miniaturas: detiene el skeleton cuando la imagen termina de cargar.
document.querySelectorAll("[data-skeleton] img").forEach((image) => {
  const markLoaded = () => image.closest("[data-skeleton]").classList.add("is-loaded");
  if (image.complete) {
    markLoaded();
  } else {
    image.addEventListener("load", markLoaded, { once: true });
    image.addEventListener("error", markLoaded, { once: true });
  }
});

// Miniaturas: hover con ratón o arrastre táctil; preview en bucle, sin sonido ni bloqueo del scroll.
{
  const PREVIEW_DELAY_MS = 1000;
  const TOUCH_DRAG_PX = 10;
  const TOUCH_CLICK_GUARD_MS = 750;
  const finePointer = window.matchMedia("(hover: hover) and (pointer: fine)");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let active = null;
  let accessBlocked = false;
  let touchGesture = null;
  let suppressedClick = null;

  const previewAllowed = () =>
    document.documentElement.dataset.sfw !== "true" &&
    !accessBlocked && document.documentElement.dataset.accessBlocked !== "true" &&
    !document.hidden && !reducedMotion.matches && !navigator.connection?.saveData;

  const hostVisible = (host) => {
    const rect = host.getBoundingClientRect();
    return rect.bottom > 0 && rect.right > 0 && rect.top < window.innerHeight && rect.left < window.innerWidth;
  };

  const visibilityObserver = typeof IntersectionObserver === "function"
    ? new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.target === active?.host && !entry.isIntersecting)) {
        stopPreview();
      }
    })
    : null;

  const stopPreview = () => {
    if (!active) {
      return;
    }
    const { host, timer, video, progress, frame } = active;
    active = null;
    window.clearTimeout(timer);
    window.cancelAnimationFrame(frame);
    visibilityObserver?.unobserve(host);
    host.classList.remove("is-previewing");
    if (video) {
      video.pause();
      video.removeAttribute("src");
      video.load();
      video.remove();
    }
    progress?.remove();
  };

  const startPreview = (preview) => {
    if (!previewAllowed() || !hostVisible(preview.host)) {
      stopPreview();
      return;
    }
    const { host } = preview;
    const video = document.createElement("video");
    const progress = document.createElement("span");
    video.className = "thumb-preview";
    video.muted = true;
    video.defaultMuted = true;
    video.loop = true;
    video.playsInline = true;
    video.preload = "auto";
    video.disablePictureInPicture = true;
    video.setAttribute("aria-hidden", "true");
    video.tabIndex = -1;
    progress.className = "thumb-preview__progress";
    progress.setAttribute("aria-hidden", "true");

    const isCurrent = () => active === preview;
    const trackProgress = () => {
      if (!isCurrent()) {
        return;
      }
      if (video.duration > 0) {
        progress.style.setProperty("--preview-progress", String(video.currentTime / video.duration));
      }
      preview.frame = window.requestAnimationFrame(trackProgress);
    };
    video.addEventListener("playing", () => {
      if (isCurrent()) {
        host.classList.add("is-previewing");
        preview.frame = window.requestAnimationFrame(trackProgress);
      }
    }, { once: true });
    video.addEventListener("error", () => isCurrent() && stopPreview(), { once: true });

    preview.video = video;
    preview.progress = progress;
    video.src = host.dataset.previewSrc;
    host.append(video, progress);
    visibilityObserver?.observe(host);
    video.play().catch(() => isCurrent() && stopPreview());
  };

  document.addEventListener("pointerover", (event) => {
    const host = event.target.closest?.("[data-preview-src]");
    if (!host || host === active?.host || event.pointerType !== "mouse" || !finePointer.matches || !previewAllowed()) {
      return;
    }
    stopPreview();
    const preview = { host, mode: "mouse" };
    preview.timer = window.setTimeout(() => active === preview && startPreview(preview), PREVIEW_DELAY_MS);
    active = preview;
  });

  document.addEventListener("pointerout", (event) => {
    if (event.pointerType === "mouse" && active?.mode === "mouse" && !active.host.contains(event.relatedTarget)) {
      stopPreview();
    }
  });

  // Los Pointer Events se cancelan cuando el navegador toma el scroll. Touch Events
  // pasivos permiten reconocer también el arrastre vertical sin impedirlo.
  document.addEventListener("touchstart", (event) => {
    touchGesture = null;
    suppressedClick = null;
    if (event.touches.length !== 1 || !previewAllowed()) {
      return;
    }
    const host = event.target.closest?.("[data-preview-src]");
    if (host) {
      const touch = event.touches[0];
      touchGesture = { host, id: touch.identifier, x: touch.clientX, y: touch.clientY, started: false };
    }
  }, { passive: true });

  document.addEventListener("touchmove", (event) => {
    if (!touchGesture || touchGesture.started || event.touches.length !== 1 || !previewAllowed()) {
      return;
    }
    const touch = [...event.touches].find((point) => point.identifier === touchGesture.id);
    if (!touch || Math.hypot(touch.clientX - touchGesture.x, touch.clientY - touchGesture.y) < TOUCH_DRAG_PX) {
      return;
    }
    const { host } = touchGesture;
    touchGesture.started = true;
    if (!hostVisible(host)) {
      return;
    }
    suppressedClick = { link: host.closest("a[href]"), until: Infinity };
    if (active?.host === host && active.video) {
      active.mode = "touch";
      return;
    }
    stopPreview();
    active = { host, mode: "touch" };
    startPreview(active);
  }, { passive: true });

  const finishTouch = (event) => {
    if (!touchGesture || ![...event.changedTouches].some((point) => point.identifier === touchGesture.id)) {
      return;
    }
    if (suppressedClick) {
      suppressedClick.until = Date.now() + TOUCH_CLICK_GUARD_MS;
    }
    touchGesture = null;
  };
  document.addEventListener("touchend", finishTouch, { passive: true });
  document.addEventListener("touchcancel", finishTouch, { passive: true });

  document.addEventListener("click", (event) => {
    const guard = suppressedClick;
    suppressedClick = null;
    // Un nuevo touchstart ya retiró el bloqueo: el siguiente toque real abre el enlace.
    if (guard && Date.now() <= guard.until && event.detail !== 0 && event.pointerType !== "mouse" &&
        guard.link?.contains(event.target)) {
      event.preventDefault();
    }
  }, true);

  if (!visibilityObserver) {
    window.addEventListener("scroll", () => {
      if (active && !hostVisible(active.host)) {
        stopPreview();
      }
    }, { passive: true });
  }

  const resetPreviews = () => {
    touchGesture = null;
    suppressedClick = null;
    stopPreview();
  };
  document.addEventListener("visibilitychange", () => document.hidden && resetPreviews());
  window.addEventListener("pagehide", resetPreviews);
  reducedMotion.addEventListener("change", () => reducedMotion.matches && resetPreviews());
  document.addEventListener("soplax:access-blocked", () => {
    accessBlocked = true;
    resetPreviews();
  });
}

// Formularios: indicador de carga en el botón de envío.
document.querySelectorAll("form[data-loading]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    const button = event.submitter || form.querySelector('[type="submit"]');
    if (!button || button.getAttribute("aria-busy") === "true") {
      return;
    }
    const loader = document.createElement("span");
    loader.className = "x-loader";
    loader.setAttribute("aria-hidden", "true");
    button.prepend(loader);
    button.setAttribute("aria-busy", "true");
  });
});

// Al volver con el botón Atrás, la página puede restaurarse con el botón aún ocupado.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) {
    return;
  }
  document.querySelectorAll('[aria-busy="true"]').forEach((button) => {
    button.removeAttribute("aria-busy");
    button.querySelector(".x-loader")?.remove();
  });
});

// Contraseñas: botón para mostrar u ocultar el texto.
document.querySelectorAll('.field__control input[type="password"]').forEach((input) => {
  const control = input.parentElement;
  const labels = control.dataset;
  const toggle = document.createElement("button");

  toggle.type = "button";
  toggle.className = "field__toggle";
  toggle.setAttribute("aria-controls", input.id);
  function setLabel(reveal) {
    toggle.textContent = reveal ? labels.hide || "Hide" : labels.show || "Show";
    toggle.setAttribute("aria-label", reveal ? labels.hidePassword || "Hide password" : labels.showPassword || "Show password");
  }
  setLabel(false);

  toggle.addEventListener("click", () => {
    const reveal = input.type === "password";
    input.type = reveal ? "text" : "password";
    setLabel(reveal);
  });

  control.classList.add("field__control--password");
  control.append(toggle);
});

// Notificaciones: botón de cierre.
document.querySelectorAll("[data-dismiss-toast]").forEach((button) => {
  button.addEventListener("click", () => button.closest(".toast")?.remove());
});

// Listas extensas de etiquetas: colapsa tras las primeras y expande bajo demanda.
document.querySelectorAll("[data-chips-collapse]").forEach((list) => {
  const toggleItem = list.querySelector("[data-chips-toggle-item]");
  const toggle = list.querySelector("[data-chips-toggle]");
  if (!toggleItem || !toggle) {
    return;
  }
  const showMore = toggle.textContent.trim();
  const showLess = toggle.dataset.showLess || "Show less";
  list.classList.add("is-collapsed");
  toggleItem.hidden = false;

  toggle.addEventListener("click", () => {
    const expanded = !list.classList.toggle("is-collapsed");
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.textContent = expanded ? showLess : showMore;
  });
});

// Pestaña en segundo plano: intercala el título con frases que invitan a volver, una distinta en cada vuelta.
const awayTitles = (document.documentElement.dataset.awayTitles || "").split("|").filter(Boolean);
if (awayTitles.length) {
  const AWAY_BLINK_MS = 1000;
  const reducedMotionTitle = window.matchMedia("(prefers-reduced-motion: reduce)");
  let pageTitle = document.title;
  let blinkTimer = null;
  let awayIndex = 0;
  let showingPhrase = false;

  const restoreTitle = () => {
    window.clearInterval(blinkTimer);
    blinkTimer = null;
    document.title = pageTitle;
  };

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      restoreTitle();
      return;
    }
    if (blinkTimer !== null) {
      return;
    }
    pageTitle = document.title;
    awayIndex = 0;
    showingPhrase = true;
    document.title = awayTitles[awayIndex];
    if (reducedMotionTitle.matches) {
      blinkTimer = 0;
      return;
    }
    blinkTimer = window.setInterval(() => {
      if (showingPhrase) {
        document.title = pageTitle;
      } else {
        awayIndex = (awayIndex + 1) % awayTitles.length;
        document.title = awayTitles[awayIndex];
      }
      showingPhrase = !showingPhrase;
    }, AWAY_BLINK_MS);
  });
  window.addEventListener("pagehide", restoreTitle);
}
