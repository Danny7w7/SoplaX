"use strict";

(() => {
  const video = document.getElementById("my-video");
  const form = document.querySelector("[data-reproduccion]");
  if (!video || !form) return;

  const player = video.closest(".player");
  const threshold = 5;
  let sample;
  let seconds = 0;
  let qualified = false;

  function canMeasure() {
    return !qualified && !video.seeking && !video.error &&
      !player.hasAttribute("data-preroll-active") &&
      document.documentElement.dataset.accessBlocked !== "true" && !document.getElementById("age-gate");
  }

  async function submit(retries = 2, url = form.action) {
    if (document.documentElement.dataset.accessBlocked === "true") return;
    try {
      const response = await fetch(url, {
        method: "POST",
        body: new URLSearchParams(new FormData(form)),
        credentials: "same-origin",
        keepalive: true,
      });
      if (response.status < 500) return;
    } catch {
      // The same attempt is safe to retry if the response was lost.
    }
    if (retries > 0) window.setTimeout(() => submit(retries - 1, url), (3 - retries) * 1000);
  }

  // Un clic por apertura de la página, contado después de aceptar la verificación de edad.
  function registerOpening() {
    const url = form.dataset.aperturaUrl;
    if (!url) return;
    const ageGate = document.getElementById("age-gate");
    if (!ageGate) {
      void submit(2, url);
      return;
    }
    const observer = new MutationObserver(() => {
      if (ageGate.isConnected) return;
      observer.disconnect();
      void submit(2, url);
    });
    observer.observe(ageGate.parentNode, { childList: true });
  }

  function count() {
    qualified = true;
    sample = undefined;
    void submit();
  }

  function takeSample() {
    if (!canMeasure()) {
      sample = undefined;
      return;
    }
    const current = { position: video.currentTime, time: performance.now(), rate: video.playbackRate };
    if (sample && sample.rate > 0) {
      const mediaSeconds = (current.position - sample.position) / sample.rate;
      const elapsedSeconds = (current.time - sample.time) / 1000;
      seconds += Math.max(0, Math.min(mediaSeconds, elapsedSeconds));
      if (!(video.duration < threshold) && seconds >= threshold) {
        count();
        return;
      }
    }
    sample = current;
  }

  function stopSampling() {
    if (sample) takeSample();
    sample = undefined;
  }

  video.addEventListener("playing", takeSample);
  for (const event of ["timeupdate", "ratechange"]) {
    video.addEventListener(event, () => { if (sample) takeSample(); });
  }
  for (const event of ["pause", "waiting"]) {
    video.addEventListener(event, stopSampling);
  }
  for (const event of ["seeking", "error", "emptied"]) {
    video.addEventListener(event, () => { sample = undefined; });
  }
  video.addEventListener("seeked", () => {
    if (!video.paused && video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) takeSample();
  });
  video.addEventListener("ended", () => {
    stopSampling();
    if (!canMeasure() || !(video.duration > 0 && video.duration < threshold)) return;
    let played = 0;
    for (let index = 0; index < video.played.length; index++) {
      played += video.played.end(index) - video.played.start(index);
    }
    if (played >= video.duration * 0.9) count();
  });
  document.addEventListener("soplax:access-blocked", () => { sample = undefined; });
  window.addEventListener("pagehide", stopSampling);
  registerOpening();
})();
