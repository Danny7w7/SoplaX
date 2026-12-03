"use strict";
document.querySelectorAll("[data-seo-editor]").forEach(editor => {
  const form = editor.closest("form");
  const panel = editor.querySelector(".seo-preview");
  if (!form || !panel) return;
  let timer, controller, sequence = 0;
  const status = panel.querySelector("[data-seo-preview-status]");
  async function update() {
    const current = ++sequence;
    controller?.abort();
    if (!form.checkValidity()) {
      status.textContent = "Completa los campos obligatorios para actualizar la vista previa.";
      return;
    }
    controller = new AbortController();
    const data = new FormData(form);
    for (const [key, value] of Object.entries({ mode: editor.dataset.seoMode, entity: editor.dataset.seoEntity,
      key: editor.dataset.seoKey, prefix: editor.dataset.seoPrefix || "", object_id: editor.dataset.seoObjectId || "" })) data.set(key, value);
    // Never send video files to the preview endpoint.
    for (const [key, value] of [...data.entries()]) if (value instanceof File) data.delete(key);
    status.textContent = "Actualizando vista previa…";
    try {
      const response = await fetch(editor.dataset.seoPreviewUrl, { method: "POST", body: data,
        credentials: "same-origin", headers: { "X-CSRFToken": form.querySelector('[name="csrfmiddlewaretoken"]').value }, signal: controller.signal });
      const result = await response.json();
      if (current !== sequence) return;
      if (!response.ok) {
        status.textContent = Object.values(result.errors || {}).flat().map(error => error.message).join(" ") || "No se pudo previsualizar. Revisa los permisos y los campos.";
        return;
      }
      panel.querySelector("[data-seo-url]").textContent = result.url;
      panel.querySelector("[data-seo-empty]")?.remove();
      const socialImage = panel.querySelector("[data-seo-image]");
      socialImage.src = result.values.social_image;
      socialImage.hidden = !result.values.social_image;
      for (const [name, value] of Object.entries(result.values)) {
        if (!panel.querySelector(`[data-seo-detail="${name}"]`)) {
          const group = document.createElement("div"), term = document.createElement("dt"), detail = document.createElement("dd"), origin = document.createElement("span"), count = document.createElement("span");
          term.textContent = result.fields.find(field => field.name === name)?.label || name; detail.dataset.seoDetail = name; origin.dataset.seoOrigin = name; count.dataset.seoCount = name;
          group.append(term, detail, origin, count); panel.querySelector(".seo-preview__fields").append(group);
        }
        panel.querySelectorAll(`[data-seo-value="${name}"], [data-seo-detail="${name}"]`).forEach(node => { node.textContent = value; });
        const origin = panel.querySelector(`[data-seo-origin="${name}"]`);
        if (origin) origin.textContent = result.origins[name];
        const count = panel.querySelector(`[data-seo-count="${name}"]`);
        if (count) count.textContent = result.counts[name] === undefined ? "" : `· ${result.counts[name]} caracteres`;
      }
      const warnings = panel.querySelector("[data-seo-warnings]");
      warnings.replaceChildren(...result.warnings.map(message => { const item = document.createElement("li"); item.textContent = message; return item; }));
      status.textContent = "Vista previa actualizada. Los cambios aún no están guardados.";
    } catch (error) {
      if (error.name !== "AbortError") status.textContent = "No se pudo actualizar la vista previa. Puedes revisar los campos y volver a intentarlo.";
    }
  }
  form.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(update, 450); });
  form.addEventListener("change", () => { clearTimeout(timer); timer = setTimeout(update, 150); });
  // Existing forms render their resolved values immediately; populate source labels and counts too.
  if (!form.querySelector("button[type=submit]")) return;
  update();
});
