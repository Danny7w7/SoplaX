"use strict";

// Tooltip de la gráfica de rendimiento: muestra el día con sus clics y reproducciones válidas.
// Los mismos datos están en la tabla de la gráfica, así que el tooltip solo complementa.
(() => {
  function row(keyClass, text) {
    const line = document.createElement("span");
    line.className = "perf-chart__tip-row";
    const key = document.createElement("span");
    key.className = `perf-chart__key ${keyClass}`;
    key.setAttribute("aria-hidden", "true");
    const label = document.createElement("strong");
    label.textContent = text;
    line.append(key, label);
    return line;
  }

  for (const plot of document.querySelectorAll("[data-perf-chart]")) {
    const tooltip = plot.querySelector(".perf-chart__tooltip");
    if (!tooltip) continue;

    for (const hit of plot.querySelectorAll(".perf-chart__hits rect")) {
      // El tooltip propio sustituye al nativo de <title>.
      hit.querySelector("title")?.remove();
      hit.addEventListener("pointerenter", () => {
        const { day, value, clicks, rate } = hit.dataset;
        const lines = [
          row("perf-chart__key--clicks", clicks ? `${clicks} clics` : "Clics: sin datos"),
          row("perf-chart__key--plays", `${value} reproducciones válidas`),
        ];
        const meta = document.createElement("span");
        meta.textContent = rate ? `${day} · ${rate} % de los clics` : day;
        tooltip.replaceChildren(...lines, meta);

        const plotBox = plot.getBoundingClientRect();
        const hitBox = hit.getBoundingClientRect();
        tooltip.hidden = false;
        const half = tooltip.offsetWidth / 2;
        const center = hitBox.left - plotBox.left + hitBox.width / 2;
        tooltip.style.left = `${Math.min(Math.max(center, half), plotBox.width - half)}px`;
        tooltip.style.top = `${hitBox.top - plotBox.top}px`;
      });
      hit.addEventListener("pointerleave", () => { tooltip.hidden = true; });
    }
  }
})();
