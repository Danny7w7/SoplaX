import { VASTClient, VASTTracker } from "./vendor/vast-client-6.5.0/vast-client.min.js";

const link = document.querySelector("[data-ad-link]");
const image = link.querySelector("img");
const closeButton = document.querySelector(".pause-ad__close");
let tracker;
let shown = false;

function notify(state) {
  window.parent.postMessage({ type: `soplax:pause-ad:${state}` }, location.origin);
}

function httpsURL(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

function closeAd() {
  if (shown) tracker.close();
  notify("done");
}

closeButton.addEventListener("click", closeAd);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeAd();
});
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
    timeout: 3000, wrapperLimit: 3, withCredentials: false,
    fetchOptions: { cache: "no-store", referrerPolicy: "strict-origin-when-cross-origin" },
  });
  for (const ad of response.ads) {
    for (const creative of ad.creatives) {
      if (creative.type !== "nonlinear") continue;
      const variation = creative.variations.find((candidate) =>
        /^image\/(?:jpeg|png|gif)$/i.test(candidate.type) && httpsURL(candidate.staticResource)
      );
      if (!variation) continue;
      image.src = variation.staticResource;
      await image.decode();
      tracker = new VASTTracker(client, ad, creative, variation);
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
  notify("done");
}

if (window.parent !== window) loadAd().catch(() => notify("done"));
