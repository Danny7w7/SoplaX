"use strict";

// Changing the preference reloads the page so media and ads are decided server-side.
{
  const dirtyForms = new Set();
  const markDirty = (event) => {
    const form = event.target.closest?.("form");
    if (form?.method.toLowerCase() === "post" && !form.hasAttribute("data-sfw-toggle")) {
      dirtyForms.add(form);
    }
  };
  document.addEventListener("input", markDirty);
  document.addEventListener("change", markDirty);
  document.addEventListener("reset", (event) => dirtyForms.delete(event.target));
  document.addEventListener("submit", (event) => {
    if (event.target.hasAttribute("data-sfw-toggle") && dirtyForms.size &&
        !window.confirm(event.target.getAttribute("data-sfw-confirm") || "Changing SFW reloads the page and discards unsaved changes. Continue?")) {
      event.preventDefault();
    }
  });
  // Re-check the HttpOnly preference when restoring a historical document.
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) window.location.reload();
  });
}
