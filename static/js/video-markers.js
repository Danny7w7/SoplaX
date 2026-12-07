document.querySelectorAll("[data-video-markers]").forEach((editor) => {
  const add = editor.querySelector("[data-marker-add]");
  if (!add) return;
  const total = editor.querySelector('[name="marcadores-TOTAL_FORMS"]');
  const limit = Number(editor.dataset.max);
  const rows = editor.querySelector("[data-marker-rows]");
  const template = editor.querySelector("[data-marker-template]");

  add.hidden = Number(total.value) >= limit;
  add.addEventListener("click", () => {
    const index = Number(total.value);
    if (index >= limit) return;
    const row = template.content.cloneNode(true);
    row.querySelectorAll("[name], [id], [for], [aria-describedby]").forEach((element) => {
      ["name", "id", "for", "aria-describedby"].forEach((attribute) => {
        const value = element.getAttribute(attribute);
        if (value?.includes("__prefix__")) element.setAttribute(attribute, value.replaceAll("__prefix__", String(index)));
      });
    });
    const title = row.querySelector('[name$="-titulo"]');
    rows.append(row);
    total.value = index + 1;
    add.hidden = index + 1 >= limit;
    title?.focus();
  });
});
