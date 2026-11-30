import { VASTClient, VASTTracker } from "./vendor/vast-client-6.5.0/vast-client.min.js";

// This document only renders linear media. VPAID, remote scripts and HTML are never executed.
const video = document.querySelector("video");
const controls = document.querySelector(".preroll__controls");
const pause = document.querySelector("[data-ad-pause]");
const mute = document.querySelector("[data-ad-mute]");
const skip = document.querySelector("[data-ad-skip]");
const link = document.querySelector("[data-ad-link]");
const resume = document.querySelector("[data-ad-resume]");
const fullscreen = document.querySelector("[data-ad-fullscreen]");
const time = document.querySelector("[data-ad-time]");
let tracker;
let skipDelay = null;
let initialized = false;
let started = false;
let finished = false;
let stallTimer;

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

function done(errorCode) {
  if (finished) return;
  finished = true;
  window.clearTimeout(stallTimer);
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

async function playAd() {
  watchStall();
  try {
    await video.play();
    resume.hidden = true;
  } catch (error) {
    if (finished) return;
    if (error.name === "NotAllowedError") {
      window.clearTimeout(stallTimer);
      resume.hidden = false;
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
  const remaining = Math.max(0, Math.ceil(video.duration - current));
  time.textContent = Number.isFinite(remaining) ? `· ${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, "0")}` : "";
  if (skipDelay !== null) {
    skip.disabled = current < skipDelay;
    skip.textContent = skip.disabled ? `Omitir en ${Math.ceil(skipDelay - current)} s` : "Omitir anuncio";
  }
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
  controls.hidden = false;
  resume.hidden = true;
  pause.textContent = "Pausar";
  pause.setAttribute("aria-label", "Pausar anuncio");
});
video.addEventListener("pause", () => {
  if (!started || finished || video.ended) return;
  window.clearTimeout(stallTimer);
  tracker.setPaused(true);
  pause.textContent = "Seguir";
  pause.setAttribute("aria-label", "Reanudar anuncio");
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
video.addEventListener("volumechange", () => {
  tracker?.setMuted(video.muted || video.volume === 0);
  mute.textContent = video.muted || video.volume === 0 ? "Sonido" : "Silenciar";
});
pause.addEventListener("click", () => video.paused ? playAd() : video.pause());
resume.addEventListener("click", () => { watchStall(); playAd(); });
mute.addEventListener("click", () => { video.muted = !(video.muted || video.volume === 0); if (!video.volume) video.volume = 1; });
skip.addEventListener("click", () => {
  if (finished || !started || skipDelay === null || video.currentTime < skipDelay) return;
  tracker.skip();
  done();
});
link.addEventListener("click", () => { video.pause(); tracker?.click(); });
fullscreen.hidden = !document.fullscreenEnabled;
fullscreen.addEventListener("click", async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch { /* The browser may require a new user gesture. */ }
});
document.addEventListener("fullscreenchange", () => tracker?.setFullscreen(Boolean(document.fullscreenElement)));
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
      if (destination) link.href = destination;
    }); // The link navigates once, after VAST macros have been resolved.
    tracker.on("TRACKER-error", () => {});
    skipDelay = Number.isFinite(creative.skipDelay) && creative.skipDelay >= 0 ? creative.skipDelay : null;
    skip.hidden = skipDelay === null;
    const destination = httpsURL(creative.videoClickThroughURLTemplate?.url || creative.videoClickThroughURLTemplate);
    if (destination) { link.href = destination; link.hidden = false; }
    video.src = file.fileURL;
    watchStall();
    await playAd();
  } catch {
    done(301);
  }
});
