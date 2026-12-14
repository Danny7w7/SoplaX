"use strict";

function formatVideoTime(seconds) {
  const total = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  const minutes = Math.floor(total / 60);
  const remainder = String(total % 60).padStart(2, "0");
  if (minutes < 60) {
    return `${minutes}:${remainder}`;
  }
  return `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}:${remainder}`;
}

// Vista previa de la barra: un segundo <video> pausado y silenciado reutiliza la URL firmada.
// No hace lecturas hasta 120 ms de interacción sostenida y limita las búsquedas a una cada 250 ms,
// con una en curso y solo el destino más reciente pendiente.
function createTimelinePreview(video, preview) {
  const previewVideo = preview.querySelector("video");
  const timestamp = preview.querySelector("[data-preview-time]");
  const activationDelay = 120;
  const seekInterval = 250;
  let openedAt;
  let lastSeekAt = -Infinity;
  let timer;
  let targetTime = null;
  let lastRequestedTime = -Infinity;

  function showFrame() {
    if (targetTime !== null && previewVideo.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
      preview.classList.add("has-frame");
    }
  }

  function updateFrame() {
    timer = undefined;
    if (targetTime === null || previewVideo.error || previewVideo.seeking) {
      return;
    }
    if (!previewVideo.hasAttribute("src")) {
      if (video.currentSrc) {
        previewVideo.preload = "metadata";
        previewVideo.src = video.currentSrc;
      } else {
        preview.classList.add("is-time-only");
      }
      return;
    }
    if (!Number.isFinite(previewVideo.duration)) {
      return;
    }

    const destination = Math.min(targetTime, Math.max(0, previewVideo.duration - 0.05));
    const alreadyRequested = Math.abs(lastRequestedTime - destination) < 0.1;
    const alreadyAvailable = Math.abs(previewVideo.currentTime - destination) < 0.1 &&
      previewVideo.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA;
    if (alreadyRequested || alreadyAvailable) {
      showFrame();
      return;
    }
    lastRequestedTime = destination;
    lastSeekAt = performance.now();
    previewVideo.currentTime = destination;
  }

  function scheduleFrame() {
    if (targetTime === null || timer !== undefined || previewVideo.error || previewVideo.seeking ||
        (previewVideo.hasAttribute("src") && previewVideo.readyState < HTMLMediaElement.HAVE_METADATA)) {
      return;
    }
    const delay = Math.max(openedAt + activationDelay, lastSeekAt + seekInterval) - performance.now();
    timer = window.setTimeout(updateFrame, Math.max(0, Math.ceil(delay)));
  }

  previewVideo.addEventListener("loadedmetadata", scheduleFrame);
  previewVideo.addEventListener("loadeddata", scheduleFrame);
  previewVideo.addEventListener("seeked", () => {
    if (lastSeekAt >= openedAt) {
      showFrame();
    }
    scheduleFrame();
  });
  // Si el fotograma falla, el tiempo y la búsqueda siguen disponibles.
  previewVideo.addEventListener("error", () => {
    preview.classList.remove("has-frame");
    preview.classList.add("is-time-only");
  });

  return {
    show(time, fraction) {
      if (targetTime === null) {
        openedAt = performance.now();
      }
      targetTime = time;
      timestamp.textContent = formatVideoTime(time);
      preview.style.setProperty("--preview-position", `${fraction * 100}%`);
      preview.hidden = false;
      scheduleFrame();
    },
    hide() {
      window.clearTimeout(timer);
      timer = undefined;
      targetTime = null;
      preview.hidden = true;
      preview.classList.remove("has-frame");
    },
  };
}

function setPlayerLabel(button, label) {
  button.setAttribute("aria-label", label);
  button.title = label;
}

function initializePlayer(video, player, controls) {
  const seek = controls.querySelector(".player__seek");
  const preview = createTimelinePreview(video, controls.querySelector(".player__preview"));
  const play = controls.querySelector("[data-player-play]");
  const currentLabel = controls.querySelector("[data-player-current]");
  const durationLabel = controls.querySelector("[data-player-duration]");
  const mute = controls.querySelector("[data-player-mute]");
  const volume = controls.querySelector(".player__volume");
  const rate = controls.querySelector(".player__rate");
  const pictureInPicture = controls.querySelector("[data-player-pip]");
  const fullscreen = controls.querySelector("[data-player-fullscreen]");
  const playLabel = play.title || "Play";
  const muteLabel = mute.title || "Mute";
  const fullscreenLabel = fullscreen.title || "Full screen";
  const seekFeedback = player.querySelector("[data-player-seek-feedback]");
  const volumeFeedback = player.querySelector("[data-player-volume-feedback]");
  const volumePercent = volumeFeedback.querySelector("[data-player-volume-percent]");
  const isIPhone = /\biPhone\b|\biPod\b/.test(navigator.userAgent);
  const useContainerFullscreen = !isIPhone && document.fullscreenEnabled &&
    typeof player.requestFullscreen === "function";
  const useNativeFullscreen = typeof video.webkitEnterFullscreen === "function";
  const idleDelay = 2500;
  let dragPointer = null;
  let controlsPointer = null;
  let idleTimer;
  let controlsFadeTimer;
  let lastPointerType = "mouse";
  const tapDelay = 350;
  const tapMoveThreshold = 16;
  const seekComboDelay = 750;
  const touchClickGuardMs = 750;
  let touchStart = null;
  let pendingTap = null;
  let seekCombo = null;
  let tapTimer;
  let seekComboTimer;
  let feedbackTimer;
  let lastTouchAt = -Infinity;
  let lastTouchResumeAt = -Infinity;
  let lastVideoPointerType = null;

  function clearSeekCombo() {
    window.clearTimeout(seekComboTimer);
    seekCombo = null;
  }

  function cancelTouchGesture() {
    window.clearTimeout(tapTimer);
    clearSeekCombo();
    touchStart = null;
    pendingTap = null;
  }

  function resetPlayerInteraction() {
    cancelTouchGesture();
    controlsPointer = null;
    lastVideoPointerType = null;
    window.clearTimeout(feedbackTimer);
    delete player.dataset.feedback;
  }

  function showFeedback(kind, duration = 700) {
    player.dataset.feedback = kind;
    window.clearTimeout(feedbackTimer);
    feedbackTimer = window.setTimeout(() => { delete player.dataset.feedback; }, duration);
  }

  // Visibilidad de los controles: se ocultan durante la reproducción tras un tiempo sin actividad.
  function canHideControls() {
    return !video.paused && !video.ended && dragPointer === null && controlsPointer === null &&
      document.activeElement !== rate &&
      !(lastPointerType === "mouse" && controls.matches(":hover"));
  }

  function hideControls() {
    window.clearTimeout(idleTimer);
    if (canHideControls()) {
      player.dataset.controls = "hidden";
      // Conservar los botones activos mientras aún se ven durante el desvanecimiento.
      window.clearTimeout(controlsFadeTimer);
      const fadeDuration = Number.parseFloat(getComputedStyle(controls).transitionDuration) * 1000;
      controlsFadeTimer = window.setTimeout(() => {
        player.dataset.controlsInactive = "";
      }, fadeDuration);
    }
  }

  function showControls() {
    window.clearTimeout(controlsFadeTimer);
    delete player.dataset.controlsInactive;
    player.dataset.controls = "shown";
    window.clearTimeout(idleTimer);
    idleTimer = window.setTimeout(hideControls, idleDelay);
  }

  document.addEventListener("pointerdown", (event) => {
    if (event.pointerType === "touch") {
      lastTouchAt = performance.now();
    }
    lastPointerType = event.pointerType;
    if (event.target !== video || !event.isPrimary || event.pointerType !== "touch") {
      cancelTouchGesture();
    }
  }, { capture: true });
  player.addEventListener("pointermove", (event) => {
    if (event.pointerType === "mouse" && performance.now() - lastTouchAt < touchClickGuardMs) {
      return;
    }
    lastPointerType = event.pointerType;
    if (event.pointerType === "mouse") {
      showControls();
    }
  });
  player.addEventListener("pointerleave", (event) => {
    if (event.pointerType === "mouse") {
      hideControls();
    }
  });
  controls.addEventListener("pointerdown", (event) => {
    if (event.isPrimary) {
      controlsPointer = event.pointerId;
      showControls();
    }
  });
  function releaseControlsPointer(event) {
    if (controlsPointer === null || (event.pointerId !== undefined && event.pointerId !== controlsPointer)) {
      return;
    }
    controlsPointer = null;
    showControls();
  }
  document.addEventListener("pointerup", releaseControlsPointer, { capture: true });
  document.addEventListener("pointercancel", releaseControlsPointer, { capture: true });
  window.addEventListener("blur", releaseControlsPointer);
  controls.addEventListener("focusin", showControls);
  controls.addEventListener("focusout", showControls);
  controls.addEventListener("keydown", showControls);
  controls.addEventListener("click", (event) => {
    if (event.detail > 0 && event.target.closest("button")) {
      player.focus({ preventScroll: true });
    }
  });

  function updateSeek(time) {
    const fraction = seek.disabled ? 0 : time / video.duration;
    seek.value = fraction * Number(seek.max);
    seek.style.setProperty("--seek-progress", `${fraction * 100}%`);
    seek.setAttribute("aria-valuetext", `${formatVideoTime(time)} de ${formatVideoTime(video.duration)}`);
  }

  function updateBuffered() {
    let end = 0;
    for (let index = 0; index < video.buffered.length; index += 1) {
      if (video.buffered.start(index) <= video.currentTime + 0.5) {
        end = Math.max(end, video.buffered.end(index));
      }
    }
    const fraction = seek.disabled ? 0 : Math.min(1, end / video.duration);
    seek.style.setProperty("--seek-buffered", `${fraction * 100}%`);
  }

  function updateTime() {
    seek.disabled = !Number.isFinite(video.duration) || video.duration <= 0;
    fullscreen.disabled = !useContainerFullscreen && video.readyState < HTMLMediaElement.HAVE_METADATA;
    pictureInPicture.disabled = video.readyState < HTMLMediaElement.HAVE_METADATA;
    currentLabel.textContent = formatVideoTime(video.currentTime);
    durationLabel.textContent = formatVideoTime(video.duration);
    if (dragPointer === null) {
      updateSeek(video.currentTime);
    }
    updateBuffered();
  }

  function seekBy(seconds, displaySeconds = seconds, feedbackDuration = 700) {
    preview.hide();
    video.currentTime = Math.min(video.duration, Math.max(0, video.currentTime + seconds));
    updateTime();
    const forward = displaySeconds > 0;
    seekFeedback.textContent = `${forward ? "+" : "−"}${Math.abs(displaySeconds)} s`;
    player.dataset.seekSide = forward ? "right" : "left";
    showFeedback("seek", feedbackDuration);
  }

  function pointerFraction(event) {
    const { left, width } = seek.getBoundingClientRect();
    return width > 0 ? Math.min(1, Math.max(0, (event.clientX - left) / width)) : 0;
  }

  function showPosition(event) {
    if (seek.disabled || (dragPointer !== null && dragPointer !== event.pointerId)) {
      return;
    }
    if (dragPointer === null && (event.pointerType === "touch" || event.buttons !== 0)) {
      return;
    }
    const fraction = pointerFraction(event);
    const time = fraction * video.duration;
    preview.show(time, fraction);
    if (dragPointer !== null) {
      updateSeek(time);
    }
  }

  // El salto ocurre una sola vez al soltar; si el gesto se cancela, la reproducción sigue donde estaba.
  function endDrag(event) {
    if (event.pointerId !== dragPointer) {
      return;
    }
    dragPointer = null;
    delete player.dataset.scrubbing;
    const commit = event.type === "pointerup" && !seek.disabled;
    if (commit) {
      video.currentTime = pointerFraction(event) * video.duration;
    }
    updateTime();
    showControls();

    const bounds = seek.getBoundingClientRect();
    if (commit && event.pointerType === "mouse" && event.clientX >= bounds.left && event.clientX <= bounds.right &&
        event.clientY >= bounds.top && event.clientY <= bounds.bottom) {
      showPosition(event);
    } else {
      preview.hide();
    }
  }

  seek.addEventListener("pointerdown", (event) => {
    if (seek.disabled || dragPointer !== null || !event.isPrimary || event.button !== 0) {
      return;
    }
    event.preventDefault();
    dragPointer = event.pointerId;
    player.dataset.scrubbing = "";
    seek.setPointerCapture(event.pointerId);
    if (event.pointerType !== "touch") {
      seek.focus({ preventScroll: true });
    }
    showControls();
    showPosition(event);
  });
  seek.addEventListener("pointerenter", showPosition);
  seek.addEventListener("pointermove", showPosition);
  seek.addEventListener("pointerleave", () => {
    if (dragPointer === null) {
      preview.hide();
    }
  });
  seek.addEventListener("pointerup", endDrag);
  seek.addEventListener("pointercancel", endDrag);
  seek.addEventListener("lostpointercapture", endDrag);
  seek.addEventListener("input", () => {
    if (dragPointer === null && !seek.disabled) {
      preview.hide();
      video.currentTime = seek.valueAsNumber / Number(seek.max) * video.duration;
      updateTime();
    }
  });
  video.addEventListener("loadedmetadata", updateTime);
  video.addEventListener("durationchange", updateTime);
  video.addEventListener("timeupdate", updateTime);
  video.addEventListener("progress", updateBuffered);

  function restoreNativeControls() {
    resetPlayerInteraction();
    preview.hide();
    window.clearTimeout(idleTimer);
    window.clearTimeout(controlsFadeTimer);
    delete player.dataset.controlsInactive;
    delete player.dataset.enhanced;
    player.dataset.controls = "shown";
    controls.hidden = true;
    video.controls = true;
  }

  function updatePlayButton() {
    const playing = !video.paused && !video.ended;
    // SVG no refleja la propiedad HTML hidden: actualizar el atributo directamente.
    play.querySelector('[data-icon="play"]').toggleAttribute("hidden", playing);
    play.querySelector('[data-icon="pause"]').toggleAttribute("hidden", !playing);
    player.dataset.state = playing ? "playing" : "paused";
    setPlayerLabel(play, playing ? play.dataset.pauseLabel || "Pause" : playLabel);
    showControls();
  }

  function togglePlayback() {
    if (video.paused || video.ended) {
      if (!video.dispatchEvent(new Event("soplax:before-play", { cancelable: true }))) return;
      video.play().catch((error) => {
        if (error.name !== "AbortError" && error.name !== "NotAllowedError") {
          restoreNativeControls();
        }
      });
    } else {
      video.pause();
    }
  }

  play.addEventListener("click", togglePlayback);
  function performTouchSeek(direction) {
    if (!Number.isFinite(video.duration) || video.duration <= 0) {
      clearSeekCombo();
      showControls();
      return;
    }
    const step = direction === "forward" ? 10 : -10;
    const total = seekCombo?.direction === direction ? seekCombo.total + 10 : 10;
    seekCombo = { direction, total };
    window.clearTimeout(seekComboTimer);
    seekComboTimer = window.setTimeout(clearSeekCombo, seekComboDelay);
    seekBy(step, direction === "forward" ? total : -total, seekComboDelay);
    showControls();
  }

  // En pausa reanuda al instante; en reproducción encadena saltos táctiles sin pausar por error.
  function handleTouchTap(event) {
    if (video.paused || video.ended) {
      cancelTouchGesture();
      lastTouchResumeAt = performance.now();
      togglePlayback();
      showControls();
      return;
    }

    const bounds = video.getBoundingClientRect();
    const direction = event.clientX < bounds.left + bounds.width / 2 ? "backward" : "forward";

    if (seekCombo) {
      window.clearTimeout(tapTimer);
      pendingTap = null;
      if (seekCombo.direction === direction) {
        performTouchSeek(direction);
        return;
      }
      clearSeekCombo();
      pendingTap = { direction, toggle: false };
      showControls();
      tapTimer = window.setTimeout(() => {
        pendingTap = null;
      }, tapDelay);
      return;
    }

    if (pendingTap?.direction === direction) {
      window.clearTimeout(tapTimer);
      pendingTap = null;
      performTouchSeek(direction);
      return;
    }

    const hadPendingTap = pendingTap !== null;
    window.clearTimeout(tapTimer);
    pendingTap = {
      direction,
      toggle: !hadPendingTap && player.dataset.controls !== "hidden" &&
        performance.now() - lastTouchResumeAt >= tapDelay,
    };
    showControls();
    tapTimer = window.setTimeout(() => {
      const toggle = pendingTap?.toggle;
      pendingTap = null;
      if (toggle && !video.controls && !video.paused && !video.ended) {
        togglePlayback();
      }
    }, tapDelay);
  }

  video.addEventListener("pointerdown", (event) => {
    if (event.isPrimary) {
      lastVideoPointerType = event.pointerType;
    }
    if (video.controls || event.pointerType !== "touch" || !event.isPrimary) {
      return;
    }
    lastTouchAt = performance.now();
    touchStart = { id: event.pointerId, x: event.clientX, y: event.clientY, at: performance.now() };
  });
  video.addEventListener("pointermove", (event) => {
    if (touchStart?.id === event.pointerId &&
        Math.hypot(event.clientX - touchStart.x, event.clientY - touchStart.y) > tapMoveThreshold) {
      cancelTouchGesture();
    }
  });
  video.addEventListener("pointerup", (event) => {
    if (event.pointerType === "touch") {
      lastTouchAt = performance.now();
    }
    if (touchStart?.id !== event.pointerId) {
      return;
    }
    const isTap = performance.now() - touchStart.at <= tapDelay &&
      Math.hypot(event.clientX - touchStart.x, event.clientY - touchStart.y) <= tapMoveThreshold;
    touchStart = null;
    if (isTap && !video.controls && !video.error) {
      handleTouchTap(event);
    } else {
      cancelTouchGesture();
    }
  });
  video.addEventListener("pointercancel", (event) => {
    if (event.pointerType === "touch") {
      lastTouchAt = performance.now();
    }
    cancelTouchGesture();
  });
  video.addEventListener("contextmenu", cancelTouchGesture);
  video.addEventListener("click", (event) => {
    const videoPointerType = lastVideoPointerType;
    lastVideoPointerType = null;
    const recentTouch = performance.now() - lastTouchAt < touchClickGuardMs;
    const pointerType = videoPointerType || event.pointerType || lastPointerType;
    if (video.controls || pointerType === "touch" ||
        (recentTouch && videoPointerType !== "mouse" && event.detail > 0)) {
      return;
    }
    if (pointerType !== "mouse" && player.dataset.controls === "hidden") {
      showControls();
      return;
    }
    if (event.detail > 0) player.focus({ preventScroll: true });
    togglePlayback();
  });
  for (const event of ["play", "pause", "ended"]) {
    video.addEventListener(event, updatePlayButton);
  }
  for (const event of ["pause", "ended"]) {
    video.addEventListener(event, cancelTouchGesture);
  }
  video.addEventListener("error", restoreNativeControls);
  video.querySelector("source")?.addEventListener("error", restoreNativeControls);

  let previousVolumePercent;
  function updateVolume() {
    const level = video.muted ? 0 : video.volume;
    const muted = level === 0;
    volume.value = level;
    volume.style.setProperty("--volume-level", `${volume.valueAsNumber * 100}%`);
    mute.dataset.muted = String(muted);
    setPlayerLabel(mute, muted ? mute.dataset.unmuteLabel || "Unmute" : muteLabel);
    volumeFeedback.dataset.muted = String(muted);

    const percent = Math.round(level * 100);
    if (percent === previousVolumePercent) return;
    volumePercent.textContent = `${percent}%`;
    volumeFeedback.style.setProperty("--volume-indicator-level", `${percent}%`);
    if (previousVolumePercent !== undefined && !video.controls && !controls.hidden && !controls.inert) {
      showFeedback("volume");
    }
    previousVolumePercent = percent;
  }

  mute.addEventListener("click", () => {
    const muted = video.muted || video.volume === 0;
    if (muted && video.volume === 0) {
      video.volume = 1;
    }
    video.muted = !muted;
  });
  volume.hidden = isIPhone || (CSS.supports("selector(video:volume-locked)") && video.matches(":volume-locked"));
  function applySliderVolume() {
    video.volume = volume.valueAsNumber;
    video.muted = false;
  }
  volume.addEventListener("input", applySliderVolume);
  video.addEventListener("volumechange", updateVolume);
  rate.addEventListener("change", () => { video.playbackRate = Number(rate.value); });
  video.addEventListener("ratechange", () => { rate.value = String(video.playbackRate); });

  document.addEventListener("keydown", (event) => {
    const { key, target } = event;
    const playbackKey = key === " ";
    const seekKey = key === "ArrowLeft" || key === "ArrowRight";
    const volumeKey = key === "ArrowUp" || key === "ArrowDown";
    if ((!playbackKey && !seekKey && !volumeKey) || event.defaultPrevented || event.altKey || event.ctrlKey ||
        event.metaKey || event.shiftKey || video.controls || controls.hidden || controls.inert ||
        document.documentElement.dataset.accessBlocked === "true") {
      return;
    }
    if (target instanceof Element) {
      const field = target.closest("input, select, textarea");
      if (target.isContentEditable || (field && field !== seek && field !== volume)) return;
      if (playbackKey && target.closest("button, summary, [role='button']")) return;
    }
    if (document.querySelector("dialog[open]")) return;

    if (playbackKey) {
      event.preventDefault();
      if (!event.repeat) {
        cancelTouchGesture();
        togglePlayback();
        showControls();
      }
      return;
    }

    if (seekKey) {
      if (seek.disabled || dragPointer !== null) return;
      seekBy(key === "ArrowLeft" ? -5 : 5);
    } else {
      if (volume.hidden) return;
      if (!video.muted || key === "ArrowUp") {
        volume.value = video.muted ? 0 : video.volume;
        if (key === "ArrowUp") {
          volume.stepUp();
        } else {
          volume.stepDown();
        }
        applySliderVolume();
      }
    }
    event.preventDefault();
    showControls();
  });

  if (document.pictureInPictureEnabled && typeof video.requestPictureInPicture === "function") {
    pictureInPicture.hidden = false;
    pictureInPicture.addEventListener("click", async () => {
      try {
        if (document.pictureInPictureElement === video) {
          await document.exitPictureInPicture();
        } else {
          await video.requestPictureInPicture();
        }
      } catch {
        // El navegador puede rechazar este modo durante la carga o en pantalla completa.
      }
    });
  }

  fullscreen.hidden = !useContainerFullscreen && !useNativeFullscreen;
  fullscreen.addEventListener("click", async () => {
    resetPlayerInteraction();
    preview.hide();
    try {
      if (document.fullscreenElement === player) {
        await document.exitFullscreen();
      } else if (useContainerFullscreen) {
        await player.requestFullscreen();
      } else if (useNativeFullscreen && video.readyState >= HTMLMediaElement.HAVE_METADATA) {
        video.controls = true;
        video.webkitEnterFullscreen();
      }
    } catch {
      video.controls = false;
    }
  });
  document.addEventListener("fullscreenchange", () => {
    resetPlayerInteraction();
    const active = document.fullscreenElement === player;
    preview.hide();
    fullscreen.dataset.active = String(active);
    setPlayerLabel(fullscreen, active ? fullscreen.dataset.exitLabel || "Exit full screen" : fullscreenLabel);
    showControls();
  });
  // iPhone: pantalla completa nativa de iOS; la miniatura queda disponible en la vista normal.
  video.addEventListener("webkitbeginfullscreen", () => {
    resetPlayerInteraction();
    preview.hide();
    controls.hidden = true;
  });
  video.addEventListener("webkitendfullscreen", () => {
    if (!video.error) {
      video.controls = false;
      controls.hidden = false;
      showControls();
      fullscreen.focus({ preventScroll: true });
    }
  });
  window.addEventListener("pagehide", preview.hide);
  window.addEventListener("pagehide", resetPlayerInteraction);
  window.addEventListener("pagehide", () => { window.clearTimeout(controlsFadeTimer); });
  window.addEventListener("pageshow", showControls);
  window.addEventListener("blur", cancelTouchGesture);

  player.dataset.enhanced = "";
  updatePlayButton();
  updateVolume();
  updateTime();
  video.controls = false;
  controls.hidden = false;
}

const video = document.getElementById("my-video");
video?.addEventListener("contextmenu", (event) => event.preventDefault());
const player = video?.closest(".player");
const playerControls = player?.querySelector(".player__controls");
if (playerControls && "PointerEvent" in window && !video.error) {
  try {
    initializePlayer(video, player, playerControls);
  } catch (error) {
    // Si la inicialización falla, el navegador conserva sus controles nativos.
    playerControls.hidden = true;
    video.controls = true;
    console.error(error);
  }
}

// Descripción: se recorta a cuatro líneas y se expande bajo demanda.
const description = document.querySelector("[data-clamp]");
const descriptionToggle = document.querySelector("[data-clamp-toggle]");
if (description && descriptionToggle) {
  const showMore = descriptionToggle.textContent;
  description.classList.add("is-clamped");

  const updateToggle = () => {
    if (description.classList.contains("is-clamped")) {
      descriptionToggle.hidden = description.scrollHeight <= description.clientHeight + 1;
    }
  };

  updateToggle();
  window.addEventListener("resize", updateToggle, { passive: true });
  document.fonts?.ready.then(updateToggle);

  descriptionToggle.addEventListener("click", () => {
    const expanded = !description.classList.toggle("is-clamped");
    descriptionToggle.setAttribute("aria-expanded", String(expanded));
    descriptionToggle.textContent = expanded ? descriptionToggle.dataset.showLess : showMore;
    updateToggle();
  });
}
