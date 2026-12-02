"use strict";

// Initialize before the async container loads, without permitting inline scripts.
window.dataLayer = window.dataLayer || [];
window.gtag = function () { window.dataLayer.push(arguments); };
window.gtag("js", new Date());
