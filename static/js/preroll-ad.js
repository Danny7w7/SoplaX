import { VASTClient, VASTTracker } from "./vendor/vast-client-6.5.0/vast-client.min.js";

// This document only renders linear media. VPAID, remote scripts and HTML are never executed.
const video = document.querySelector("video");
const heading = document.querySelector(".preroll__heading");
const controls = document.querySelector(".preroll__controls");
const pause = document.querySelector("[data-ad-pause]");
const mute = document.querySelector("[data-ad-mute]");
const skip = document.querySelector("[data-ad-skip]");
const skipLabel = document.querySelector("[data-ad-skip-label]");
const links = [...document.querySelectorAll("[data-ad-link], [data-ad-creative-link]")];
const resume = document.querySelector("[data-ad-resume]");
const fullscreen = document.querySelector("[data-ad-fullscreen]");
const volume = document.querySelector("[data-ad-volume]");
const currentLabel = document.querySelector("[data-ad-current]");
const durationLabel = document.querySelector("[data-ad-duration]");
const progress = document.querySelector("[data-ad-progress]");
const pauseLabel = pause.title || "Pause ad";
const muteLabel = mute.title || "Mute";
const fullscreenLabel = fullscreen.title || "Full screen";
const skipText = skipLabel.textContent || "Skip ad";
const skipCountdown = document.body.dataset.skipCountdown || "Skip in {seconds} s";
let tracker;
let skipDelay = null;
let initialized = false;
let started = false;
let finished = false;
let stallTimer;

function setLabel(button, label) {
  button.setAttribute("aria-label", label);
  button.title = label;
}

function formatTime(seconds) {
  const total = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  const minutes = Math.floor(total / 60);
  const tail = String(total % 60).padStart(2, "0");
  return minutes < 60 ? `${minutes}:${tail}` : `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}:${tail}`;
}

function updatePlaybackControls() {
  const playing = !video.paused && !video.ended;
  pause.querySelector('[data-icon="play"]').toggleAttribute("hidden", playing);
  pause.querySelector('[data-icon="pause"]').toggleAttribute("hidden", !playing);
  setLabel(pause, playing ? pauseLabel : pause.dataset.resumeLabel || "Resume ad");
}

function updateVolume() {
  const muted = video.muted || video.volume === 0;
  volume.value = video.muted ? 0 : video.volume;
  volume.style.setProperty("--volume-level", `${Number(volume.value) * 100}%`);
  mute.dataset.muted = String(muted);
  setLabel(mute, muted ? mute.dataset.unmuteLabel || "Unmute" : muteLabel);
  tracker?.setMuted(muted);
}

function notify(state) {
  if (window.parent !== window) window.parent.postMessage({ type: `soplax:preroll:${state}` }, location.origin);
}

function httpsURL(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const url = new URL(value, location.href);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

function updateSkip() {
  if (finished || !started || skipDelay === null) {
    skip.hidden = true;
    skip.disabled = true;
    delete skip.dataset.skipReady;
    return;
  }
  const locked = video.currentTime < skipDelay;
  skip.hidden = false;
  skip.disabled = locked;
  skip.dataset.skipReady = String(!locked);
  skipLabel.textContent = locked
    ? skipCountdown.replace("{seconds}", String(Math.max(1, Math.ceil(skipDelay - video.currentTime))))
    : skipText;
}

function done(errorCode) {
  if (finished) return;
  finished = true;
  window.clearTimeout(stallTimer);
  updateSkip();
  if (errorCode) tracker?.error({ ERRORCODE: errorCode });
  video.pause();
  video.removeAttribute("src");
  video.load();
  notify("done");
}

function watchStall() {
  window.clearTimeout(stallTimer);
  stallTimer = window.setTimeout(() => done(402), 6000);
}

async function playAd({ allowMutedFallback = false } = {}) {
  watchStall();
  const initialMuted = video.muted;
  try {
    await video.play();
    resume.hidden = true;
  } catch (error) {
    if (finished) return;
    if (error.name === "NotAllowedError" && allowMutedFallback && !video.muted) {
      video.defaultMuted = true;
      video.muted = true;
      updateVolume();
      try {
        watchStall();
        await video.play();
        resume.hidden = true;
        return;
      } catch (mutedError) {
        if (finished) return;
        if (mutedError.name === "NotAllowedError") {
          video.defaultMuted = initialMuted;
          video.muted = initialMuted;
          updateVolume();
        }
        error = mutedError;
      }
    }
    if (error.name === "NotAllowedError") {
      window.clearTimeout(stallTimer);
      if (heading) heading.hidden = false;
      resume.hidden = false;
      updateSkip();
      notify("interaction");
    } else {
      done(405);
    }
  }
}

function updateProgress() {
  if (finished) return;
  const current = video.currentTime;
  tracker?.setProgress(current);
  currentLabel.textContent = formatTime(current);
  durationLabel.textContent = formatTime(video.duration);
  progress.value = Number.isFinite(video.duration) && video.duration > 0 ? Math.min(1, current / video.duration) : 0;
  progress.setAttribute("aria-valuetext", `${formatTime(current)} de ${formatTime(video.duration)}`);
  updateSkip();
}

video.addEventListener("playing", () => {
  if (finished) return;
  window.clearTimeout(stallTimer);
  if (!started) {
    started = true;
    tracker.trackImpression();
    tracker.track("start", { once: true });
    notify("started");
  } else {
    tracker.setPaused(false);
  }
  if (heading) heading.hidden = false;
  controls.hidden = false;
  resume.hidden = true;
  links.forEach((link) => { link.hidden = !link.hasAttribute("href"); });
  updatePlaybackControls();
  updateProgress();
});
video.addEventListener("pause", () => {
  if (!started || finished || video.ended) return;
  window.clearTimeout(stallTimer);
  tracker.setPaused(true);
  resume.hidden = false;
  updatePlaybackControls();
});
video.addEventListener("loadeddata", () => { if (!finished) tracker?.load(); }, { once: true });
video.addEventListener("loadedmetadata", () => {
  if (finished) return;
  tracker?.setDuration(video.duration);
  updateProgress();
});
video.addEventListener("timeupdate", updateProgress);
video.addEventListener("waiting", watchStall);
video.addEventListener("stalled", () => { if (!video.paused) watchStall(); });
video.addEventListener("error", () => done(405));
video.addEventListener("ended", () => {
  if (finished) return;
  tracker?.complete();
  done();
});
video.addEventListener("volumechange", updateVolume);
pause.addEventListener("click", () => video.paused ? playAd() : video.pause());
resume.addEventListener("click", () => playAd());
mute.addEventListener("click", () => { video.muted = !(video.muted || video.volume === 0); if (!video.volume) video.volume = 1; });
volume.hidden = /\biPhone\b|\biPod\b/.test(navigator.userAgent);
volume.addEventListener("input", () => {
  video.volume = Number(volume.value);
  video.muted = false;
});
skip.addEventListener("click", () => {
  if (finished || !started || skipDelay === null || video.currentTime < skipDelay) return;
  tracker.skip();
  done();
});
// Only actual advertising links navigate or emit click tracking.
links.forEach((link) => link.addEventListener("click", (event) => {
  if (!started || finished || !link.hasAttribute("href")) { event.preventDefault(); return; }
  video.pause();
  tracker?.click();
}));
fullscreen.hidden = !document.fullscreenEnabled;
fullscreen.addEventListener("click", async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch { /* The browser may require a new user gesture. */ }
});
document.addEventListener("fullscreenchange", () => {
  const active = Boolean(document.fullscreenElement);
  fullscreen.dataset.active = String(active);
  setLabel(fullscreen, active ? fullscreen.dataset.exitLabel || "Exit full screen" : fullscreenLabel);
  tracker?.setFullscreen(active);
});
window.addEventListener("pagehide", () => { if (started && !finished) tracker?.close(); });

window.addEventListener("message", async (event) => {
  if (initialized || event.source !== window.parent || event.origin !== location.origin || event.data?.type !== "soplax:preroll:start") return;
  initialized = true;
  video.muted = Boolean(event.data.muted);
  video.volume = Number.isFinite(event.data.volume) ? Math.max(0, Math.min(1, event.data.volume)) : 1;
  const client = new VASTClient();
  client.addURLTemplateFilter((url) => {
    const safe = httpsURL(url);
    if (!safe) throw new Error("Only HTTPS VAST documents are supported");
    return safe;
  });
  try {
    const response = await client.get(document.body.dataset.vastUrl, {
      timeout: 3000, wrapperLimit: 3, resolveAll: false, withCredentials: false,
      fetchOptions: { cache: "no-store", referrerPolicy: "strict-origin-when-cross-origin" },
    });
    if (finished) return;
    let chosen;
    for (const ad of response.ads) {
      for (const creative of ad.creatives) {
        if (creative.type !== "linear") continue;
        const files = creative.mediaFiles.filter((file) =>
          !file.apiFramework && httpsURL(file.fileURL) && video.canPlayType(file.mimeType || "")
        );
        const width = innerWidth * Math.min(devicePixelRatio || 1, 2);
        files.sort((a, b) => Math.abs(a.width - width) - Math.abs(b.width - width));
        if (files.length) { chosen = { ad, creative, file: files[0] }; break; }
      }
      if (chosen) break;
    }
    if (!chosen) { done(); return; }
    const { ad, creative, file } = chosen;
    tracker = new VASTTracker(client, ad, creative, null, video.muted);
    tracker.on("clickthrough", (url) => {
      const destination = httpsURL(url);
      if (destination) links.forEach((link) => { link.href = destination; });
    }); // The link navigates once, after VAST macros have been resolved.
    tracker.on("TRACKER-error", () => {});
    skipDelay = Number.isFinite(creative.skipDelay) && creative.skipDelay >= 0 ? creative.skipDelay : null;
    updateSkip();
    const destination = httpsURL(creative.videoClickThroughURLTemplate?.url || creative.videoClickThroughURLTemplate);
    if (destination) links.forEach((link) => { link.href = destination; });
    updateVolume();
    video.src = file.fileURL;
    watchStall();
    await playAd({ allowMutedFallback: true });
  } catch {
    done(301);
  }
});
