"use strict";

// Tooltip de la gráfica de rendimiento: muestra el día y su valor al pasar sobre cada barra.
// Los mismos datos están en la tabla de la gráfica, así que el tooltip solo complementa.
(() => {
  for (const plot of document.querySelectorAll("[data-perf-chart]")) {
    const tooltip = plot.querySelector(".perf-chart__tooltip");
    const svg = plot.querySelector("svg");
    if (!tooltip || !svg) continue;

    const value = document.createElement("strong");
    const day = document.createElement("span");
    tooltip.append(value, day);

    for (const hit of plot.querySelectorAll(".perf-chart__hits rect")) {
      // El tooltip propio sustituye al nativo de <title>.
      hit.querySelector("title")?.remove();
      hit.addEventListener("pointerenter", () => {
        value.textContent = `${hit.dataset.value} reproducciones válidas`;
        day.textContent = hit.dataset.day;
        const plotBox = plot.getBoundingClientRect();
        const hitBox = hit.getBoundingClientRect();
        const half = tooltip.offsetWidth / 2 || 80;
        const center = hitBox.left - plotBox.left + hitBox.width / 2;
        tooltip.style.left = `${Math.min(Math.max(center, half), plotBox.width - half)}px`;
        tooltip.style.top = `${hitBox.top - plotBox.top}px`;
        tooltip.hidden = false;
      });
      hit.addEventListener("pointerleave", () => { tooltip.hidden = true; });
    }
  }
})();
