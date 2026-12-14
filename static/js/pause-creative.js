import { VASTClient, VASTTracker } from "./vendor/vast-client-6.5.0/vast-client.min.js";

const link = document.querySelector("[data-ad-link]");
const image = link.querySelector("img");
let tracker;
let shown = false;

function notify(state) {
  window.parent.postMessage({ type: `soplax:pause-ad:${state}` }, location.origin);
}

function httpsURL(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const url = new URL(value, location.href);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const onLoad = () => {
      cleanup();
      if (image.naturalWidth > 0) resolve();
      else reject(new Error("Empty ad image"));
    };
    const onError = () => {
      cleanup();
      reject(new Error("Ad image failed to load"));
    };
    const cleanup = () => {
      image.removeEventListener("load", onLoad);
      image.removeEventListener("error", onError);
    };
    image.addEventListener("load", onLoad);
    image.addEventListener("error", onError);
    image.src = url;
    if (image.complete && image.naturalWidth > 0) onLoad();
  }).then(() => (typeof image.decode === "function" ? image.decode().catch(() => {}) : undefined));
}

link.addEventListener("click", (event) => {
  if (!shown || !link.hasAttribute("href")) {
    event.preventDefault();
    return;
  }
  tracker.click();
});
window.addEventListener("message", (event) => {
  if (shown || !tracker || event.origin !== location.origin || event.source !== window.parent ||
      event.data?.type !== "soplax:pause-ad:shown") return;
  shown = true;
  tracker.trackImpression();
});

async function loadAd() {
  const client = new VASTClient();
  client.addURLTemplateFilter((value) => {
    const url = httpsURL(value);
    if (!url) throw new Error("Only HTTPS VAST documents are supported");
    return url;
  });
  const response = await client.get(document.body.dataset.vastUrl, {
    timeout: 6000, wrapperLimit: 3,
    // ExoClick ties its impression pixel to the cookies set by the VAST response.
    withCredentials: true,
    fetchOptions: { cache: "no-store", referrerPolicy: "strict-origin-when-cross-origin" },
  });
  for (const ad of response.ads) {
    for (const creative of ad.creatives) {
      if (creative.type !== "nonlinear") continue;
      for (const variation of creative.variations) {
        const resource = httpsURL(variation.staticResource);
        const supportedType = !variation.type || /^image\/(?:jpeg|jpg|png|gif|webp|avif)$/i.test(variation.type);
        if (!resource || !supportedType) continue;
        try {
          await loadImage(resource);
        } catch {
          continue;
        }
        tracker = new VASTTracker(client, ad, creative, variation);
        tracker.on("TRACKER-error", () => {});
        const destination = httpsURL(variation.nonlinearClickThroughURLTemplate);
        if (destination) link.href = destination;
        tracker.on("clickthrough", (url) => {
          const resolved = httpsURL(url);
          if (resolved) link.href = resolved;
        });
        notify("ready");
        return;
      }
    }
  }
  notify("done");
}

if (window.parent !== window) loadAd().catch(() => notify("done"));
