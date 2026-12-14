"use strict";

(() => {
  // Basic consent mode: this file and the container only run after analytics consent.
  if (!window.SoplaXConsent?.allows("analytics")) return;
  window["ga-disable-G-RYM2H98KM0"] = false;
  window.dataLayer = window.dataLayer || [];
  window.gtag = function () { window.dataLayer.push(arguments); };
  window.gtag("consent", "default", {
    analytics_storage: "denied", ad_storage: "denied",
    ad_user_data: "denied", ad_personalization: "denied",
  });
  // This choice only grants Analytics; Google advertising permissions stay denied.
  window.gtag("consent", "update", { analytics_storage: "granted" });
  window.gtag("js", new Date());
  const container = document.createElement("script");
  container.async = true;
  container.src = "https://www.googletagmanager.com/gtm.js?id=GTM-MQN22C98";
  document.head.append(container);
})();
