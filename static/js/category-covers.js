// Studio · Portadas de categorías: vista previa del fotograma o de la miniatura antes de guardarla.
(() => {
  const format = (seconds) => {
    const total = Math.max(0, Math.floor(seconds));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = String(total % 60).padStart(2, "0");
    return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${secs}` : `${minutes}:${secs}`;
  };

  const parse = (text) => {
    const parts = (text || "").trim().split(":");
    if (!parts.length || parts.length > 3 || !parts.every((part) => /^\d{1,6}$/.test(part))) return null;
    const numbers = parts.map(Number);
    if (numbers.slice(1).some((number) => number > 59)) return null;
    return numbers.reduce((total, number) => total * 60 + number, 0);
  };

  // Marcadores parecidos: un clic los agrega a los marcadores asociados.
  const aliasInput = document.querySelector("[name='alias_marcadores']");
  document.querySelectorAll("[data-alias-add]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!aliasInput) return;
      const current = aliasInput.value.split(",").map((part) => part.trim()).filter(Boolean);
      const title = button.dataset.aliasAdd;
      if (!current.some((part) => part.toLowerCase() === title.toLowerCase())) current.push(title);
      aliasInput.value = current.join(", ");
      button.closest("li")?.remove();
      aliasInput.focus();
    });
  });

  const picker = document.querySelector("[data-cover-picker]");
  if (!picker) return;
  const select = picker.querySelector("[data-cover-video]");
  const time = picker.querySelector("[data-cover-time]");
  const timeField = picker.querySelector("[data-cover-time-field]");
  const preview = picker.querySelector("[data-cover-preview]");
  const video = picker.querySelector("[data-cover-preview-video]");
  const image = picker.querySelector("[data-cover-preview-image]");
  const scrub = picker.querySelector("[data-cover-scrub]");
  const status = picker.querySelector("[data-cover-preview-status]");
  const types = [...picker.querySelectorAll("[name='tipo']")];
  if (!select || !time || !preview || !video || !image || !scrub) return;

  let pending = null;
  let typingTimer = 0;

  const mode = () => types.find((input) => input.checked)?.value || "fotograma";
  const option = () => select.selectedOptions[0];
  const say = (text) => { status.textContent = text; };

  const seek = (seconds) => {
    if (!Number.isFinite(seconds)) return;
    if (video.readyState < 1) {
      pending = seconds;
      return;
    }
    const limit = Number.isFinite(video.duration) ? Math.max(0, video.duration - 0.1) : seconds;
    video.currentTime = Math.min(seconds, limit);
    say(`Buscando ${format(seconds)}…`);
  };

  const update = () => {
    const chosen = option();
    const thumbnail = mode() === "miniatura";
    timeField.hidden = thumbnail;
    if (!chosen || !chosen.value) {
      preview.hidden = true;
      return;
    }
    preview.hidden = false;
    if (thumbnail) {
      video.pause();
      video.hidden = true;
      scrub.hidden = true;
      image.hidden = false;
      if (chosen.dataset.thumb) {
        image.src = chosen.dataset.thumb;
        say("Miniatura actual del video.");
      } else {
        image.removeAttribute("src");
        say("Este video no tiene miniatura.");
      }
      return;
    }
    image.hidden = true;
    video.hidden = false;
    scrub.hidden = false;
    if (!chosen.dataset.src) {
      say("No se pudo preparar la vista previa de este video.");
      return;
    }
    if (video.dataset.source !== chosen.dataset.src) {
      video.dataset.source = chosen.dataset.src;
      scrub.max = chosen.dataset.duration || "0";
      say("Cargando el video…");
      video.src = chosen.dataset.src;
      video.load();
    }
    const seconds = parse(time.value);
    seek(seconds ?? 0);
    if (seconds === null && !time.value) time.value = format(0);
  };

  video.addEventListener("loadedmetadata", () => {
    if (!Number(scrub.max) && Number.isFinite(video.duration)) scrub.max = String(Math.floor(video.duration));
    const target = pending ?? parse(time.value) ?? 0;
    pending = null;
    seek(target);
  });
  video.addEventListener("seeked", () => {
    scrub.value = String(Math.floor(video.currentTime));
    say(`Fotograma en ${format(video.currentTime)}.`);
  });
  video.addEventListener("error", () => say("No se pudo cargar el video para la vista previa."));

  scrub.addEventListener("input", () => {
    time.value = format(Number(scrub.value));
    seek(Number(scrub.value));
  });
  time.addEventListener("input", () => {
    window.clearTimeout(typingTimer);
    typingTimer = window.setTimeout(() => {
      const seconds = parse(time.value);
      if (seconds === null) {
        say("Escribe el momento como 12:34 o en segundos.");
        return;
      }
      scrub.value = String(seconds);
      seek(seconds);
    }, 250);
  });
  select.addEventListener("change", update);
  types.forEach((input) => input.addEventListener("change", update));

  // Momentos sugeridos: llenan video y minuto y muestran el fotograma.
  picker.querySelectorAll("[data-cover-moment]").forEach((button) => {
    button.addEventListener("click", () => {
      const fotograma = types.find((input) => input.value === "fotograma");
      if (fotograma) fotograma.checked = true;
      select.value = button.dataset.video;
      const seconds = Number(button.dataset.second);
      time.value = format(seconds);
      scrub.value = String(seconds);
      update();
      seek(seconds);
      preview.scrollIntoView({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    });
  });

  update();
})();
