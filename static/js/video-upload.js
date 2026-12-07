"use strict";

// Progress measures browser → web server, including multipart overhead.
// Validation, ffprobe and storage writes happen afterwards without a measured %.
(() => {
  const forms = document.querySelectorAll("form[data-upload-form], form#videos_form");
  const number = new Intl.NumberFormat("es-CO", { maximumFractionDigits: 1 });
  const bytes = (value) => {
    const amount = Math.max(0, Number(value) || 0);
    const units = ["B", "KB", "MB", "GB"];
    const unit = Math.max(0, Math.min(units.length - 1, Math.floor(Math.log10(amount || 1) / 3)));
    return `${number.format(amount / (1000 ** unit))} ${units[unit]}`;
  };
  const duration = (seconds) => {
    if (!Number.isFinite(seconds)) return "Calculando…";
    const total = Math.max(0, Math.ceil(seconds));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const rest = String(total % 60).padStart(2, "0");
    return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
  };

  forms.forEach((form) => {
    const panel = form.querySelector("[data-upload-panel]");
    if (!panel || !window.XMLHttpRequest || !window.FormData) return;
    const field = (name) => panel.querySelector(`[data-upload-${name}]`);
    const status = field("status");
    const bar = field("bar");
    const percent = field("percent");
    const errors = field("errors");
    const errorTitle = field("error-title");
    const errorList = field("error-list");
    const library = field("library");
    const toggle = field("toggle");
    const details = field("details");
    const headline = field("headline");
    const summary = field("summary");
    const fileInputs = [...form.querySelectorAll('input[type="file"]')];
    let active = false;
    let transferring = false;
    let startedAt = 0;
    let loaded = 0;
    let total = 0;
    let totalKnown = false;
    let timer = null;
    let samples = [];
    let controlStates = [];

    const setExpanded = (expanded) => {
      details.hidden = !expanded;
      toggle.setAttribute("aria-expanded", String(expanded));
      field("toggle-label").textContent = expanded ? "Ocultar detalles" : "Ver detalles";
    };
    toggle.addEventListener("click", () => setExpanded(details.hidden));
    panel.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !details.hidden) {
        event.preventDefault();
        setExpanded(false);
        toggle.focus();
      }
    });

    const setStatus = (message, state) => {
      if (status.textContent !== message) status.textContent = message;
      panel.dataset.state = state;
      headline.textContent = {
        ready: "Todo listo para subir",
        uploading: "Subiendo tu video",
        processing: "Guardando tu video",
        success: "Video guardado",
        error: "Tu carga necesita atención",
      }[state];
      if (state === "processing") summary.textContent = "Envío completo · estamos terminando";
      if (state === "success") summary.textContent = "Todo listo · abriendo la biblioteca";
      if (state === "error") summary.textContent = "Abre los detalles para revisar lo ocurrido";
    };
    const selectedFiles = () => fileInputs.flatMap((input) => [...input.files]);
    const showSelection = () => {
      if (active) return;
      if (!errors.hidden) clearServerErrors();
      const files = selectedFiles();
      panel.hidden = files.length === 0;
      const list = field("files");
      list.replaceChildren();
      files.forEach((file) => {
        const item = document.createElement("li");
        item.textContent = `${file.name} · ${bytes(file.size)}`;
        list.append(item);
      });
      total = files.reduce((sum, file) => sum + file.size, 0);
      field("total").textContent = total ? bytes(total) : "—";
      field("remaining").textContent = total ? bytes(total) : "—";
      field("sent").textContent = "0 B";
      field("speed").textContent = "—";
      field("elapsed").textContent = "0:00";
      field("eta").textContent = "—";
      bar.value = 0;
      percent.textContent = "0 %";
      setStatus(files.length ? "Archivos listos para enviar." : "Selecciona los archivos para ver su tamaño.", "ready");
      summary.textContent = `${files.length === 1 ? "1 archivo" : `${files.length} archivos`} · ${bytes(total)}`;
    };
    const updateMetrics = () => {
      const now = performance.now();
      const elapsed = (now - startedAt) / 1000;
      field("elapsed").textContent = duration(elapsed);
      field("sent").textContent = bytes(loaded);
      field("total").textContent = totalKnown ? bytes(total) : "Calculando…";
      field("remaining").textContent = totalKnown ? bytes(Math.max(0, total - loaded)) : "Calculando…";
      if (!transferring) return;
      samples.push({ time: now, loaded });
      while (samples.length > 2 && samples[1].time < now - 5000) samples.shift();
      const first = samples[0];
      const windowSeconds = (now - first.time) / 1000;
      const speed = windowSeconds > 0 ? (loaded - first.loaded) / windowSeconds : 0;
      field("speed").textContent = `${bytes(speed)}/s`;
      field("eta").textContent = speed > 0 && totalKnown ? duration((total - loaded) / speed) : "Calculando…";
      summary.textContent = `${bytes(loaded)} de ${totalKnown ? bytes(total) : "tamaño por confirmar"} · ${bytes(speed)}/s`;
      if (navigator.onLine === false) {
        setStatus("Sin conexión. Esperando a que el navegador confirme el resultado del envío…", "uploading");
      } else if (elapsed >= 10 && speed === 0) {
        setStatus("El envío está tardando. Esperando más datos de la conexión…", "uploading");
      } else {
        setStatus("Enviando archivos al servidor…", "uploading");
      }
    };
    const clearServerErrors = () => {
      errors.hidden = true;
      errorList.replaceChildren();
      if (library) library.hidden = true;
      form.querySelectorAll("[data-upload-invalid]").forEach((input) => {
        input.removeAttribute("data-upload-invalid");
        input.removeAttribute("aria-invalid");
        input.setCustomValidity("");
      });
    };
    const restoreControls = () => {
      active = false;
      transferring = false;
      window.clearInterval(timer);
      form.removeAttribute("aria-busy");
      controlStates.forEach(([control, disabled]) => {
        control.disabled = disabled;
        control.removeAttribute("aria-busy");
      });
    };
    const showFailure = (message, details = null, uncertain = false) => {
      updateMetrics();
      restoreControls();
      setStatus(uncertain ? "No se pudo confirmar la publicación." : "No se pudo guardar el video.", "error");
      errorTitle.textContent = message;
      errorList.replaceChildren();
      if (details) {
        Object.entries(details).forEach(([name, issues]) => {
          const input = form.elements.namedItem(name);
          const label = input?.labels?.[0]?.textContent.trim() || name;
          issues.forEach((issue) => {
            const item = document.createElement("li");
            item.textContent = name === "__all__" ? issue.message : `${label}: ${issue.message}`;
            errorList.append(item);
          });
          if (input && typeof input.setCustomValidity === "function") {
            const section = input.closest?.("details");
            if (section) section.open = true;
            input.setAttribute("aria-invalid", "true");
            input.setAttribute("data-upload-invalid", "");
            input.setCustomValidity(issues.map((issue) => issue.message).join(" "));
          }
        });
      }
      if (library) library.hidden = !uncertain;
      panel.hidden = false;
      setExpanded(true);
      errors.hidden = false;
      errors.focus();
    };
    const validateFile = (input) => {
      if (!input.dataset.maxBytes) return;
      const tooLarge = input.files[0]?.size > Number(input.dataset.maxBytes);
      input.setCustomValidity(tooLarge ? input.dataset.sizeError : "");
      if (tooLarge) input.reportValidity();
    };

    fileInputs.forEach((input) => {
      input.addEventListener("change", () => {
        clearServerErrors();
        validateFile(input);
        showSelection();
      });
    });
    form.addEventListener("input", (event) => {
      const input = event.target;
      if (input.hasAttribute("data-upload-invalid")) {
        input.removeAttribute("data-upload-invalid");
        input.removeAttribute("aria-invalid");
        input.setCustomValidity("");
      }
    });
    form.addEventListener("submit", (event) => {
      if (active) {
        event.preventDefault();
        return;
      }
      if (!form.reportValidity()) {
        event.preventDefault();
        return;
      }
      event.preventDefault();
      clearServerErrors();
      showSelection();
      panel.hidden = false;
      setExpanded(false);
      const payload = new FormData(form);
      if (event.submitter?.name) payload.append(event.submitter.name, event.submitter.value);
      const xhr = new XMLHttpRequest();
      xhr.open("POST", form.action || window.location.href);
      xhr.responseType = "json";
      xhr.setRequestHeader("Accept", "application/json");
      xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
      active = true;
      transferring = true;
      loaded = 0;
      totalKnown = false;
      startedAt = performance.now();
      samples = [{ time: startedAt, loaded: 0 }];
      controlStates = [...form.querySelectorAll("input, select, textarea, button")]
        .filter((input) => input !== toggle)
        .map((input) => [input, input.disabled]);
      controlStates.forEach(([input]) => { input.disabled = true; });
      event.submitter?.setAttribute("aria-busy", "true");
      form.setAttribute("aria-busy", "true");
      setStatus("Preparando el envío…", "uploading");
      bar.removeAttribute("value");
      percent.textContent = "Enviando";
      timer = window.setInterval(updateMetrics, 1000);

      xhr.upload.addEventListener("progress", (progressEvent) => {
        loaded = progressEvent.loaded;
        if (progressEvent.lengthComputable && progressEvent.total > 0) {
          total = progressEvent.total;
          totalKnown = true;
          const completed = Math.min(100, (loaded / total) * 100);
          bar.value = completed;
          percent.textContent = `${Math.floor(completed)} %`;
        }
        updateMetrics();
      });
      xhr.upload.addEventListener("load", () => {
        transferring = false;
        if (totalKnown) {
          loaded = total;
        } else {
          total = loaded;
          totalKnown = true;
        }
        bar.value = 100;
        percent.textContent = "Envío 100 %";
        field("speed").textContent = "Envío finalizado";
        field("eta").textContent = "Envío finalizado";
        updateMetrics();
        setStatus("Archivos enviados. El servidor está validando y guardando el video. Mantén esta página abierta…", "processing");
      });
      xhr.addEventListener("load", () => {
        const response = xhr.response;
        if (xhr.status >= 200 && xhr.status < 300 && response?.ok === true && response.redirect_url) {
          let destination;
          try {
            destination = new URL(response.redirect_url, window.location.href);
          } catch {
            destination = null;
          }
          if (!destination || destination.origin !== window.location.origin) {
            showFailure("Se recibió una respuesta inesperada. Revisa la biblioteca antes de volver a publicar.", null, true);
            return;
          }
          updateMetrics();
          restoreControls();
          bar.value = 100;
          percent.textContent = "100 %";
          setStatus("Video guardado. Abriendo la confirmación…", "success");
          window.location.assign(destination.href);
          return;
        }
        if (xhr.status === 422 && response?.ok === false && response.errors) {
          showFailure("No se guardó el video. Corrige los datos indicados y vuelve a intentarlo; los archivos siguen seleccionados.", response.errors);
        } else if (xhr.status === 413) {
          showFailure("El servidor rechazó el tamaño del envío. Reduce el archivo o revisa el límite de carga del servidor.");
        } else if (xhr.status === 403 || xhr.status === 401 || xhr.status === 429) {
          showFailure("El servidor rechazó la carga. Comprueba que tu sesión siga activa y que tengas permiso para publicar.");
        } else {
          showFailure("No se recibió una confirmación válida. Comprueba la biblioteca antes de volver a publicar para evitar duplicados.", null, true);
        }
      });
      xhr.addEventListener("error", () => showFailure(
        "Se perdió la conexión y no se pudo confirmar el resultado. Comprueba la biblioteca antes de volver a publicar; no se reintentará automáticamente.", null, true,
      ));
      xhr.addEventListener("abort", () => showFailure(
        "El envío se interrumpió. Comprueba la biblioteca antes de volver a publicar; detener el navegador no garantiza cancelar el guardado en el servidor.", null, true,
      ));
      try {
        xhr.send(payload);
      } catch {
        showFailure("No se pudo iniciar el envío. Revisa la conexión y vuelve a intentarlo.");
      }
    });
    window.addEventListener("beforeunload", (event) => {
      if (!active) return;
      event.preventDefault();
      event.returnValue = "";
    });
    showSelection();

    const thumbnailInput = form.elements.namedItem("miniatura");
    const preview = form.querySelector("[data-thumbnail-preview]");
    if (!thumbnailInput || !preview) return;
    const image = preview.querySelector("img");
    const placeholder = preview.querySelector("[data-thumbnail-placeholder]");
    preview.hidden = false;
    thumbnailInput.addEventListener("change", () => {
      image.hidden = true;
      image.removeAttribute("src");
      placeholder.hidden = false;
      const file = thumbnailInput.files[0];
      if (!file || !thumbnailInput.validity.valid) return;
      const reader = new FileReader();
      reader.addEventListener("load", () => {
        if (thumbnailInput.files[0] === file) image.src = reader.result;
      });
      reader.readAsDataURL(file);
    });
    image.addEventListener("load", () => {
      image.hidden = false;
      placeholder.hidden = true;
    });
  });
})();
