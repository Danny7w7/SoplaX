"use strict";

// SoplaX — Interacciones de miembros, modal contextual y seguimiento de progreso.
(() => {
  // 1. Modal contextual para invitados al pulsar Me gusta, Guardar o Seguir.
  const modal = document.getElementById("member-modal");
  if (modal && typeof modal.showModal === "function") {
    const titleEl = modal.querySelector("[data-member-modal-title]");
    const leadEl = modal.querySelector("[data-member-modal-lead]");
    const registerLink = modal.querySelector("[data-member-modal-register]");
    const loginLink = modal.querySelector("[data-member-modal-login]");
    const defaultTitle = titleEl?.textContent || "";
    const defaultLead = leadEl?.textContent || "";
    const defaultRegister = registerLink?.getAttribute("href") || "";
    const defaultLogin = loginLink?.getAttribute("href") || "";
    let lastTrigger = null;

    document.addEventListener("click", (event) => {
      const trigger = event.target.closest?.("[data-member-prompt]");
      if (!trigger) return;
      event.preventDefault();
      lastTrigger = trigger;
      if (titleEl) titleEl.textContent = trigger.dataset.promptTitle || defaultTitle;
      if (leadEl) leadEl.textContent = trigger.dataset.promptLead || defaultLead;
      if (registerLink) registerLink.href = trigger.dataset.registerUrl || trigger.getAttribute("href") || defaultRegister;
      if (loginLink) loginLink.href = trigger.dataset.loginUrl || defaultLogin;
      if (!modal.open) modal.showModal();
    });

    modal.querySelector("[data-member-modal-close]")?.addEventListener("click", () => modal.close());
    modal.addEventListener("click", (event) => {
      if (event.target === modal) modal.close();
    });
    modal.addEventListener("close", () => {
      if (lastTrigger && typeof lastTrigger.focus === "function" && lastTrigger.isConnected) {
        lastTrigger.focus();
      }
      lastTrigger = null;
    });
  }

  // 2. Utilidad común para acciones POST de miembro con mejora progresiva.
  function announce(container, message) {
    const status = container?.querySelector("[data-action-status]");
    if (!status || !message) return;
    status.textContent = "";
    status.textContent = message;
  }

  async function postJson(form, extra = {}) {
    const params = new URLSearchParams(new FormData(form));
    for (const [key, value] of Object.entries(extra)) {
      params.set(key, String(value));
    }
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: params,
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "X-Requested-With": "XMLHttpRequest",
        },
      });
      if (response.status === 401) {
        const data = await response.json().catch(() => null);
        if (data?.login_url) window.location.assign(data.login_url);
        return null;
      }
      if (!response.ok) return null;
      return await response.json();
    } catch {
      return null;
    }
  }

  // 3. Reacciones (Me gusta / No me gusta) y barra de aprobación.
  document.querySelectorAll("[data-reaction-form]").forEach((form) => {
    let pending = false;
    form.addEventListener("submit", async (event) => {
      const submitter = event.submitter;
      const valor = submitter?.value;
      if (!valor || pending) {
        if (pending) event.preventDefault();
        return;
      }
      event.preventDefault();
      pending = true;
      const buttons = [...form.querySelectorAll("[data-reaction-btn]")];
      buttons.forEach((btn) => btn.setAttribute("aria-busy", "true"));

      const data = await postJson(form, { valor });
      pending = false;
      buttons.forEach((btn) => btn.removeAttribute("aria-busy"));
      if (!data) return;

      const wrapper = form.closest("[data-watch-actions]") || form.parentElement;
      const likeBtn = form.querySelector('[data-reaction-btn="1"]');
      const dislikeBtn = form.querySelector('[data-reaction-btn="-1"]');
      const likesCount = form.querySelector("[data-likes-count]");
      const approvalBox = wrapper?.querySelector("[data-approval-box]");
      const approvalBar = wrapper?.querySelector("[data-approval-bar]");
      const approvalText = wrapper?.querySelector("[data-approval-text]");

      const liked = data.reaction === 1;
      const disliked = data.reaction === -1;
      if (likeBtn) {
        likeBtn.setAttribute("aria-pressed", String(liked));
        likeBtn.classList.toggle("is-active", liked);
      }
      if (dislikeBtn) {
        dislikeBtn.setAttribute("aria-pressed", String(disliked));
        dislikeBtn.classList.toggle("is-active", disliked);
      }
      if (likesCount) {
        likesCount.textContent = String(data.likes);
        likesCount.hidden = !data.likes;
      }
      if (approvalBox) {
        approvalBox.hidden = !data.total_votes;
      }
      if (approvalBar) {
        approvalBar.value = data.approval_percent ?? 0;
      }
      if (approvalText) {
        approvalText.textContent = data.total_votes ? `${data.approval_percent}%` : "";
      }

      const statusText = liked
        ? form.dataset.statusLiked
        : disliked
          ? form.dataset.statusDisliked
          : form.dataset.statusCleared;
      announce(wrapper, statusText);
    });
  });

  // 4. Guardar video (Favoritos / Mi lista).
  document.querySelectorAll("[data-save-form]").forEach((form) => {
    let pending = false;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (pending) return;
      pending = true;
      const button = form.querySelector("[data-save-btn]");
      button?.setAttribute("aria-busy", "true");

      const data = await postJson(form);
      pending = false;
      button?.removeAttribute("aria-busy");
      if (!data) return;

      const saved = Boolean(data.saved);
      const label = form.querySelector("[data-save-label]");
      button?.setAttribute("aria-pressed", String(saved));
      button?.classList.toggle("is-active", saved);
      if (label) {
        label.textContent = saved ? form.dataset.labelSaved || "Saved" : form.dataset.labelSave || "Save";
      }
      const wrapper = form.closest("[data-watch-actions]") || form.parentElement;
      announce(wrapper, saved ? form.dataset.statusSaved : form.dataset.statusRemoved);
    });
  });

  // 5. Seguir actor o estudio.
  document.querySelectorAll("[data-follow-form]").forEach((form) => {
    let pending = false;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (pending) return;
      pending = true;
      const button = form.querySelector("[data-follow-btn]");
      button?.setAttribute("aria-busy", "true");

      const data = await postJson(form);
      pending = false;
      button?.removeAttribute("aria-busy");
      if (!data) return;

      const following = Boolean(data.following);
      const label = form.querySelector("[data-follow-label]");
      const count = form.querySelector("[data-follow-count]");
      button?.setAttribute("aria-pressed", String(following));
      button?.classList.toggle("is-active", following);
      form.querySelector('[data-icon="add"]')?.toggleAttribute("hidden", following);
      form.querySelector('[data-icon="check"]')?.toggleAttribute("hidden", !following);
      if (label) {
        label.textContent = following ? form.dataset.labelFollowing || "Following" : form.dataset.labelFollow || "Follow";
      }
      if (count) {
        count.textContent = String(data.followers_count || 0);
        count.hidden = !data.followers_count;
      }
      announce(form, following ? form.dataset.statusFollowed : form.dataset.statusUnfollowed);
    });
  });

  // 6. Controles de historial (confirmación al vaciar y borrado rápido de un elemento).
  document.querySelectorAll("[data-confirm-clear]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      const prompt = form.dataset.confirmClear;
      if (prompt && !window.confirm(prompt)) {
        event.preventDefault();
      }
    });
  });

  document.querySelectorAll("[data-history-delete-form]").forEach((form) => {
    let pending = false;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (pending) return;
      pending = true;
      const data = await postJson(form);
      pending = false;
      if (!data?.removed) return;
      const item = form.closest("[data-history-item]");
      const grid = item?.parentElement;
      item?.remove();
      if (grid && !grid.children.length) {
        window.location.reload();
      }
    });
  });

  // 7. Reanudación y guardado de progreso («Continuar viendo») en play.html.
  const video = document.getElementById("my-video");
  const player = video?.closest(".player");
  const progressUrl = player?.dataset.progressUrl;
  if (!video || !player || !progressUrl) return;

  const csrfInput = document.querySelector(
    '[data-reproduccion] input[name="csrfmiddlewaretoken"], [data-watch-actions] input[name="csrfmiddlewaretoken"]'
  );
  const csrfToken = csrfInput?.value || "";
  const historyPaused = player.dataset.historyPaused === "true";
  const resumeSeconds = Number.parseInt(player.dataset.resumeSeconds || "0", 10);
  const resumeBanner = document.querySelector("[data-resume-banner]");
  const restartButton = document.querySelector("[data-resume-restart]");

  let resumedApplied = false;
  function applyResume() {
    if (resumedApplied || !Number.isFinite(resumeSeconds) || resumeSeconds <= 0) return;
    if (!Number.isFinite(video.duration) || video.duration <= 0) return;
    resumedApplied = true;
    if (resumeSeconds < video.duration - 10) {
      video.currentTime = resumeSeconds;
      if (resumeBanner) resumeBanner.hidden = false;
    }
  }

  if (video.readyState >= 1) {
    applyResume();
  } else {
    video.addEventListener("loadedmetadata", applyResume, { once: true });
  }

  const MIN_PLAY_SECONDS = 5;
  const SYNC_INTERVAL_MS = 15_000;
  let sample = null;
  let playedSeconds = 0;
  let qualified = false;
  let lastSavedPosition = -1;
  let lastSavedAt = -Infinity;

  function canTrack() {
    return (
      !historyPaused &&
      !video.error &&
      !video.seeking &&
      !player.hasAttribute("data-preroll-active") &&
      document.documentElement.dataset.accessBlocked !== "true" &&
      !document.getElementById("age-gate")
    );
  }

  function sendProgress(positionSeconds, { force = false } = {}) {
    if (historyPaused || !csrfToken || document.documentElement.dataset.accessBlocked === "true") return;
    const rounded = Math.max(0, Math.floor(positionSeconds));
    const now = performance.now();
    if (!force && Math.abs(rounded - lastSavedPosition) < 2 && now - lastSavedAt < SYNC_INTERVAL_MS) {
      return;
    }
    lastSavedPosition = rounded;
    lastSavedAt = now;

    const body = new URLSearchParams();
    body.set("csrfmiddlewaretoken", csrfToken);
    body.set("posicion_segundos", String(rounded));
    if (Number.isFinite(video.duration) && video.duration > 0) {
      body.set("duracion_segundos", String(Math.floor(video.duration)));
    }
    void fetch(progressUrl, {
      method: "POST",
      body,
      credentials: "same-origin",
      keepalive: true,
    }).catch(() => {});
  }

  restartButton?.addEventListener("click", () => {
    sample = null;
    video.currentTime = 0;
    if (resumeBanner) resumeBanner.hidden = true;
    if (!historyPaused) sendProgress(0, { force: true });
  });

  if (historyPaused) return;

  function takeSample() {
    if (!canTrack()) {
      sample = null;
      return;
    }
    const current = { position: video.currentTime, time: performance.now(), rate: video.playbackRate || 1 };
    if (sample && sample.rate > 0) {
      const mediaDelta = (current.position - sample.position) / sample.rate;
      const clockDelta = (current.time - sample.time) / 1000;
      playedSeconds += Math.max(0, Math.min(mediaDelta, clockDelta));
      if (!qualified && playedSeconds >= MIN_PLAY_SECONDS) {
        qualified = true;
        sendProgress(video.currentTime, { force: true });
      } else if (qualified && current.time - lastSavedAt >= SYNC_INTERVAL_MS) {
        sendProgress(video.currentTime);
      }
    }
    sample = current;
  }

  function stopSample(flush = false) {
    if (sample) takeSample();
    sample = null;
    if (flush && qualified && !video.error) {
      sendProgress(video.currentTime, { force: true });
    }
  }

  video.addEventListener("playing", () => {
    if (resumeBanner && video.currentTime < Math.max(0, resumeSeconds - 5)) {
      resumeBanner.hidden = true;
    }
    takeSample();
  });
  video.addEventListener("timeupdate", () => {
    if (sample) takeSample();
  });
  video.addEventListener("pause", () => stopSample(true));
  video.addEventListener("waiting", () => stopSample(false));
  video.addEventListener("seeking", () => { sample = null; });
  video.addEventListener("seeked", () => {
    if (!video.paused && canTrack()) takeSample();
  });
  video.addEventListener("ended", () => {
    sample = null;
    if (!canTrack()) return;
    qualified = true;
    const endPosition = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : video.currentTime;
    sendProgress(endPosition, { force: true });
  });
  document.addEventListener("soplax:access-blocked", () => { sample = null; });
  window.addEventListener("pagehide", () => stopSample(true));
})();
