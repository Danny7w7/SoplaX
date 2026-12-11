"use strict";

// Buscador de la cabecera: atajo «/», sugerencias en vivo (combobox ARIA) y filtros que se aplican solos.
(() => {
  const MIN_LENGTH = 2;
  const DEBOUNCE_MS = 150;
  const CACHE_LIMIT = 40;

  // Minúsculas sin acentos, carácter por carácter, para resaltar sin desplazar posiciones.
  function foldChar(char) {
    const base = char.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
    return base.length === 1 ? base : char.toLowerCase().slice(0, 1) || " ";
  }

  function foldText(text) {
    return Array.from(text, foldChar).join("");
  }

  function queryWords(query) {
    return foldText(query).split(/[^\p{L}\p{N}]+/u).filter((word) => word.length > 0);
  }

  // Rangos [inicio, fin) donde una palabra del texto empieza por alguna palabra de la consulta.
  function highlightRanges(text, words) {
    const chars = Array.from(text);
    const folded = chars.map(foldChar);
    const ranges = [];
    for (let index = 0; index < folded.length; index += 1) {
      const startsWord = index === 0 || !/[\p{L}\p{N}]/u.test(folded[index - 1]);
      if (!startsWord) continue;
      for (const word of words) {
        if (folded.slice(index, index + word.length).join("") === word) {
          ranges.push([index, index + word.length]);
          break;
        }
      }
    }
    return { chars, ranges };
  }

  function appendHighlighted(doc, parent, text, words) {
    const { chars, ranges } = highlightRanges(text, words);
    let cursor = 0;
    for (const [start, end] of ranges) {
      if (start < cursor) continue;
      if (start > cursor) parent.append(doc.createTextNode(chars.slice(cursor, start).join("")));
      const mark = doc.createElement("mark");
      mark.textContent = chars.slice(start, end).join("");
      parent.append(mark);
      cursor = end;
    }
    if (cursor < chars.length) parent.append(doc.createTextNode(chars.slice(cursor).join("")));
  }

  function format(template, value) {
    return (template || "%s").replace("%s", String(value));
  }

  function createSuggest({ doc, win, form, input, panel, status }) {
    const endpoint = panel.dataset.endpoint;
    const cache = new Map();
    let timer = 0;
    let controller = null;
    let options = [];
    let active = -1;
    let lastQuery = "";
    let sequence = 0;

    function setExpanded(open) {
      panel.hidden = !open;
      input.setAttribute("aria-expanded", open ? "true" : "false");
      if (!open) setActive(-1);
    }

    function setActive(index) {
      options.forEach((option, position) => option.setAttribute("aria-selected", position === index ? "true" : "false"));
      active = index;
      if (index >= 0 && options[index]) {
        input.setAttribute("aria-activedescendant", options[index].id);
        if (typeof options[index].scrollIntoView === "function") options[index].scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function close() {
      setExpanded(false);
    }

    function option(href, className) {
      const link = doc.createElement("a");
      link.className = `search-suggest__option ${className}`.trim();
      link.href = href;
      link.id = `search-suggest-option-${options.length}`;
      link.setAttribute("role", "option");
      link.setAttribute("aria-selected", "false");
      link.tabIndex = -1;
      options.push(link);
      return link;
    }

    function group(key, heading) {
      const wrapper = doc.createElement("div");
      wrapper.className = "search-suggest__group";
      wrapper.setAttribute("role", "group");
      const title = doc.createElement("p");
      title.className = "search-suggest__heading";
      title.id = `search-suggest-heading-${key}`;
      title.setAttribute("role", "presentation");
      title.textContent = heading;
      wrapper.setAttribute("aria-labelledby", title.id);
      wrapper.append(title);
      return wrapper;
    }

    const MEDIA_CLASSES = {
      performers: "search-suggest__media--portrait",
      studios: "search-suggest__media--video search-suggest__media--logo",
      categories: "search-suggest__media--video",
    };

    function media(src, fallback, className) {
      const box = doc.createElement("span");
      box.className = `search-suggest__media ${className}`.trim();
      box.setAttribute("aria-hidden", "true");
      if (src) {
        const image = doc.createElement("img");
        image.src = src;
        image.alt = "";
        image.loading = "lazy";
        image.decoding = "async";
        box.append(image);
      } else {
        box.textContent = fallback;
      }
      return box;
    }

    function textBlock(title, meta, words) {
      const block = doc.createElement("span");
      block.className = "search-suggest__text";
      const name = doc.createElement("span");
      name.className = "search-suggest__title";
      appendHighlighted(doc, name, title, words);
      block.append(name);
      if (meta) {
        const detail = doc.createElement("span");
        detail.className = "search-suggest__meta";
        detail.textContent = meta;
        block.append(detail);
      }
      return block;
    }

    function countLabel(count) {
      return format(count === 1 ? panel.dataset.countOne : panel.dataset.countOther, count);
    }

    function render(query, data) {
      options = [];
      panel.replaceChildren();
      const words = queryWords(data.correction || query);
      if (data.correction) {
        const note = doc.createElement("p");
        note.className = "search-suggest__note";
        note.textContent = format(panel.dataset.correctionLabel, data.correction);
        panel.append(note);
      }
      const sections = [
        ["videos", panel.dataset.headingVideos, data.videos || []],
        ["performers", panel.dataset.headingPerformers, data.performers || []],
        ["studios", panel.dataset.headingStudios, data.studios || []],
        ["categories", panel.dataset.headingCategories, data.categories || []],
      ];
      for (const [key, heading, items] of sections) {
        if (!items.length) continue;
        const wrapper = group(key, heading);
        for (const item of items) {
          if (key === "videos") {
            const link = option(item.url, "search-suggest__option--video");
            link.append(media(item.thumbnail, "", "search-suggest__media--video"), textBlock(item.title, item.duration, words));
            wrapper.append(link);
          } else {
            const link = option(item.url, `search-suggest__option--${key}`);
            const initial = Array.from(item.name)[0] || "";
            link.append(
              media(item.image, initial.toUpperCase(), MEDIA_CLASSES[key]),
              textBlock(item.name, countLabel(item.count), words),
            );
            wrapper.append(link);
          }
        }
        panel.append(wrapper);
      }
      const found = options.length;
      if (!found) {
        const empty = doc.createElement("p");
        empty.className = "search-suggest__note";
        empty.textContent = panel.dataset.emptyLabel;
        panel.append(empty);
      }
      const all = option(data.searchUrl || `${form.action}?search=${encodeURIComponent(query)}`, "search-suggest__all");
      all.textContent = format(panel.dataset.allLabel, query);
      panel.append(all);
      status.textContent = found ? format(panel.dataset.statusLabel, found) : panel.dataset.emptyLabel;
      setExpanded(true);
    }

    function remember(query, data) {
      cache.set(query, data);
      if (cache.size > CACHE_LIMIT) cache.delete(cache.keys().next().value);
    }

    async function load(query) {
      if (cache.has(query)) {
        render(query, cache.get(query));
        return;
      }
      if (controller) controller.abort();
      controller = new win.AbortController();
      const ticket = ++sequence;
      try {
        const url = `${endpoint}?q=${encodeURIComponent(query)}`;
        const response = await win.fetch(url, {
          headers: { Accept: "application/json" },
          credentials: "same-origin",
          signal: controller.signal,
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        remember(query, data);
        // Solo pinta la respuesta más reciente y si el texto no cambió mientras llegaba.
        if (ticket === sequence && input.value.trim() === query) render(query, data);
      } catch (error) {
        if (error && error.name === "AbortError") return;
        if (ticket === sequence) close();
      }
    }

    function schedule() {
      const query = input.value.trim();
      win.clearTimeout(timer);
      if (query.length < MIN_LENGTH) {
        lastQuery = "";
        if (controller) controller.abort();
        status.textContent = "";
        close();
        return;
      }
      if (query === lastQuery && !panel.hidden) return;
      lastQuery = query;
      timer = win.setTimeout(() => load(query), cache.has(query) ? 0 : DEBOUNCE_MS);
    }

    function move(step) {
      if (panel.hidden) {
        if (options.length) setExpanded(true);
        else schedule();
        return;
      }
      if (!options.length) return;
      const next = active < 0 ? (step > 0 ? 0 : options.length - 1) : (active + step + options.length) % options.length;
      setActive(next);
    }

    input.addEventListener("input", (event) => {
      if (event.isComposing) return;
      schedule();
    });
    input.addEventListener("compositionend", schedule);
    input.addEventListener("focus", () => {
      if (input.value.trim().length >= MIN_LENGTH && options.length) setExpanded(true);
    });
    input.addEventListener("keydown", (event) => {
      if (event.isComposing) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        move(event.key === "ArrowDown" ? 1 : -1);
      } else if (event.key === "Enter" && !panel.hidden && active >= 0 && options[active]) {
        event.preventDefault();
        const target = options[active];
        close();
        target.click();
      } else if (event.key === "Escape" && !panel.hidden) {
        event.preventDefault();
        event.stopPropagation();
        close();
      } else if (event.key === "Tab") {
        close();
      }
    });
    panel.addEventListener("pointermove", (event) => {
      const target = event.target instanceof win.Element ? event.target.closest("[role='option']") : null;
      const index = target ? options.indexOf(target) : -1;
      if (index >= 0 && index !== active) setActive(index);
    });
    // Evita que el clic quite el foco al campo antes de seguir el enlace.
    panel.addEventListener("pointerdown", (event) => event.preventDefault());
    panel.addEventListener("click", () => close());
    doc.addEventListener("pointerdown", (event) => {
      if (!panel.hidden && event.target instanceof win.Node && !form.contains(event.target)) close();
    });
    form.addEventListener("submit", () => close());
    win.addEventListener("pageshow", () => close());

    return { schedule, close, render, move, get options() { return options; }, get active() { return active; } };
  }

  function enhanceFilters(doc) {
    for (const filters of doc.querySelectorAll("[data-search-filters]")) {
      const apply = filters.querySelector("[data-filters-apply]");
      if (apply) apply.hidden = true;
      filters.addEventListener("change", (event) => {
        if (event.target && event.target.tagName === "SELECT") {
          if (typeof filters.requestSubmit === "function") filters.requestSubmit();
          else filters.submit();
        }
      });
    }
  }

  function init(doc, win) {
    const input = doc.getElementById("search-input");
    if (!input) return null;

    // Atajo «/»: enfoca el buscador salvo que se esté escribiendo en otro campo.
    doc.addEventListener("keydown", (event) => {
      if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) {
        return;
      }
      const target = event.target;
      if (target instanceof win.HTMLElement &&
          (target.isContentEditable || target.closest("input, textarea, select, [role='textbox']"))) {
        return;
      }
      event.preventDefault();
      input.focus();
      input.select();
    });

    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !input.value && !event.defaultPrevented) {
        input.blur();
      }
    });

    enhanceFilters(doc);

    const form = input.form;
    const panel = doc.getElementById("search-suggest");
    const status = doc.getElementById("search-status");
    if (!form || !panel || !status || !panel.dataset.endpoint || typeof win.fetch !== "function") return null;
    return createSuggest({ doc, win, form, input, panel, status });
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { foldText, queryWords, highlightRanges, init };
  } else {
    init(document, window);
  }
})();
