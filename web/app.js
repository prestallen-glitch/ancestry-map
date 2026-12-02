/* Lineage Compass: reverse-chronological Leaflet map of where your ancestors were born and buried. */
(function () {
  "use strict";

  const GENERATION_COLORS = [
    "#f3ead8",
    "#d4b26a",
    "#c4844a",
    "#c96b5a",
    "#7ea0b8",
    "#7b9e8a",
    "#9b7bb8",
    "#b8876b",
  ];

  const SPEED_YEARS_PER_SEC = {
    0.5: 8,
    1: 16,
    2: 32,
    4: 64,
  };

  const state = {
    data: null,
    rangeStart: null, // timeline window [rangeStart, rangeEnd] (years, inclusive)
    rangeEnd: null,
    playMode: null, // "sweep" (full span: build up from the earliest year) or "slide" (move the window forward)
    lineSel: null, // null = all family lines, otherwise a Set of branch ids
    playing: false,
    speed: 1,
    lastTs: 0,
    layersEnabled: {
      burial: true,
      birth: true,
      life: true,
      lineage: true,
    },
    items: {
      burial: [],
      birth: [],
      life: [],
      lineage: [],
    },
  };

  let map;
  let baseLayer = null;
  let tileConfig = null;

  function generationColor(generation) {
    const idx = Number.isFinite(generation) ? generation : 0;
    return GENERATION_COLORS[idx % GENERATION_COLORS.length];
  }

  function generationScheme() {
    return ((state.data && state.data.meta && state.data.meta.generationScheme) || "starting_person")
      .toString()
      .toLowerCase();
  }

  function generationLabel(generation, provided) {
    if (provided) return provided;
    if (generation == null) return "Ancestor";
    if (generationScheme() === "grandparents" || generationScheme() === "grandparent") {
      if (generation <= 0) return "Grandparents";
      if (generation === 1) return "Great-Grandparents";
      return generation + "x Great-Grandparents";
    }
    const labels = {
      0: "Starting person",
      1: "Parents",
      2: "Grandparents",
      3: "Great-grandparents",
    };
    if (labels[generation]) return labels[generation];
    return generation - 2 + "x Great-grandparents";
  }

  function yearBounds() {
    const bounds = (state.data && state.data.yearBounds) || {};
    const min = Number.isFinite(bounds.min) ? bounds.min : 1800;
    const max = Number.isFinite(bounds.max) ? bounds.max : new Date().getFullYear();
    return { min: min, max: max };
  }

  function rangeInputs() {
    return { start: document.getElementById("year-start"), end: document.getElementById("year-end") };
  }

  function isFullSpan() {
    const { min, max } = yearBounds();
    return state.rangeStart <= min && state.rangeEnd >= max;
  }

  // Set the window (clamped, start <= end) and redraw the dual slider.
  function setRange(start, end) {
    const { min, max } = yearBounds();
    let s = Math.min(max, Math.max(min, Number(start)));
    let e = Math.min(max, Math.max(min, Number(end)));
    if (s > e) {
      const tmp = s;
      s = e;
      e = tmp;
    }
    state.rangeStart = s;
    state.rangeEnd = e;
    const inputs = rangeInputs();
    if (!inputs.start) return;
    inputs.start.value = String(Math.round(s));
    inputs.end.value = String(Math.round(e));
    inputs.start.setAttribute("aria-valuenow", inputs.start.value);
    inputs.end.setAttribute("aria-valuenow", inputs.end.value);
    inputs.start.setAttribute("aria-valuetext", "From " + Math.round(s));
    inputs.end.setAttribute("aria-valuetext", "To " + Math.round(e));
    const span = Math.max(max - min, 1);
    const wrap = document.getElementById("range-dual");
    if (wrap) {
      wrap.style.setProperty("--lo", (((s - min) / span) * 100).toFixed(3) + "%");
      wrap.style.setProperty("--hi", (((e - min) / span) * 100).toFixed(3) + "%");
    }
    // Keep both handles grabbable when they meet: near the right end the start handle
    // goes on top (it can only move left), near the left end the end handle does.
    const startOnTop = Math.round(s) >= Math.round(e) && s > min + span / 2;
    inputs.start.classList.toggle("is-top", startOnTop);
    inputs.end.classList.toggle("is-top", !startOnTop);
    renderRangeReadout();
  }

  function renderRangeReadout() {
    const s = Math.round(state.rangeStart);
    const e = Math.round(state.rangeEnd);
    const el = document.getElementById("current-year");
    if (el) {
      el.innerHTML = s === e
        ? '<span class="yr">' + s + "</span>"
        : '<span class="yr">' + s + '</span><span class="yr-dash">–</span><span class="yr">' + e + "</span>";
      el.setAttribute("aria-label", s === e ? "Showing " + s : "Showing " + s + " to " + e);
    }
    const hint = document.getElementById("year-hint");
    if (hint) {
      hint.textContent = isFullSpan() ? "Full span" : (e - s) + "-year window";
    }
    const reset = document.getElementById("btn-reset");
    if (reset) reset.disabled = isFullSpan() && !state.playing;
  }

  function formatPlace(eventOrMarker) {
    if (!eventOrMarker) return "Unknown";
    return eventOrMarker.place || eventOrMarker.displayName || "Unknown";
  }

  function formatYearDate(eventOrMarker) {
    if (!eventOrMarker) return "—";
    if (eventOrMarker.date) {
      return eventOrMarker.year != null
        ? eventOrMarker.date + " (" + eventOrMarker.year + ")"
        : eventOrMarker.date;
    }
    return eventOrMarker.year != null ? String(eventOrMarker.year) : "—";
  }

  function personById(id) {
    const people = (state.data && state.data.people) || [];
    for (let i = 0; i < people.length; i += 1) {
      if (people[i].id === id) return people[i];
    }
    return null;
  }

  function popupHtml(marker) {
    const person = personById(marker.personId) || {};
    if (marker.anchor || person.isRootAnchor) {
      return (
        '<div class="popup-card popup-anchor"><h3>★ You</h3><p class="gen">Starting person · Birthplace</p><dl>' +
        "<dt>Born</dt><dd>" + escapeHtml(formatYearDate({ year: marker.year })) + " · " + escapeHtml(formatPlace(marker)) + "</dd></dl>" +
        '<p class="popup-note">Only your own birthplace is shown. Other living relatives always stay private.</p></div>'
      );
    }
    const gen = generationLabel(marker.generation, marker.generationLabel);
    const rows = [
      ["Born", formatYearDate(person.birth), formatPlace(person.birth)],
      ["Died", formatYearDate(person.death), formatPlace(person.death)],
      ["Buried", formatYearDate(person.burial), formatPlace(person.burial)],
    ];
    let body = "";
    rows.forEach(function (row) {
      const hasPlace = row[2] && row[2] !== "Unknown";
      const hasDate = row[1] && row[1] !== "—";
      if (!hasPlace && !hasDate) return;
      body +=
        "<dt>" +
        row[0] +
        "</dt><dd>" +
        (hasDate ? row[1] : "") +
        (hasDate && hasPlace ? " · " : "") +
        (hasPlace ? row[2] : "") +
        "</dd>";
    });
    const kind = marker.kind === "burial" ? "Burial place" : "Birth place";
    return (
      '<div class="popup-card">' +
      "<h3>" +
      escapeHtml(person.name || marker.name || "Unknown") +
      "</h3>" +
      '<p class="gen">' +
      escapeHtml(gen) +
      " · " +
      kind +
      "</p>" +
      "<dl>" +
      body +
      "</dl></div>"
    );
  }

  function escapeHtml(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function burialIcon(color) {
    const svg =
      '<svg width="24" height="30" viewBox="0 0 24 30" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<path d="M5 10.5C5 5.8 8.4 3 12 3s7 2.8 7 7.5V26H5V10.5Z" fill="' +
      color +
      '" stroke="#1a1714" stroke-width="1.4"/>' +
      '<path d="M12 8v8M8.5 12H15.5" stroke="#1a1714" stroke-width="1.4" stroke-linecap="round"/>' +
      "</svg>";
    return L.divIcon({
      className: "marker-icon",
      html: svg,
      iconSize: [24, 30],
      iconAnchor: [12, 28],
      popupAnchor: [0, -24],
    });
  }

  function birthIcon(color) {
    const svg =
      '<svg width="18" height="18" viewBox="0 0 18 18" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<circle cx="9" cy="9" r="5.2" fill="' +
      color +
      '" stroke="#1a1714" stroke-width="1.3"/>' +
      '<circle cx="9" cy="9" r="7.4" fill="none" stroke="' +
      color +
      '" stroke-width="1.1" opacity="0.85"/>' +
      "</svg>";
    return L.divIcon({
      className: "marker-icon",
      html: svg,
      iconSize: [18, 18],
      iconAnchor: [9, 9],
      popupAnchor: [0, -10],
    });
  }

  function anchorIcon() {
    const svg =
      '<svg width="30" height="30" viewBox="0 0 30 30" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<circle cx="15" cy="15" r="13" fill="#1a1714" stroke="#d4b26a" stroke-width="1.6"/>' +
      '<path d="M15 4.8l2.6 6.6 7 .4-5.4 4.5 1.8 6.9L15 19.3l-6 3.9 1.8-6.9-5.4-4.5 7-.4z" fill="#d4b26a" stroke="#f3ead8" stroke-width="0.8" stroke-linejoin="round"/>' +
      "</svg>";
    return L.divIcon({
      className: "marker-icon marker-anchor",
      html: svg,
      iconSize: [30, 30],
      iconAnchor: [15, 15],
      popupAnchor: [0, -14],
    });
  }

  function eventYear(event, fallback) {
    if (event && event.year != null && Number.isFinite(event.year)) return event.year;
    return fallback;
  }

  function markerYear(marker) {
    return marker && marker.year != null && Number.isFinite(marker.year) ? marker.year : null;
  }

  // A pin shows when its year falls inside the window. Undated pins show at full span only.
  function markerVisible(marker) {
    const y = markerYear(marker);
    if (y == null) return isFullSpan();
    return y >= state.rangeStart && y <= state.rangeEnd;
  }

  function interpolatePoint(from, to, t) {
    return [from[0] + (to[0] - from[0]) * t, from[1] + (to[1] - from[1]) * t];
  }

  // A line shows when its time span [older end, newer end] overlaps the window. While the
  // window's end is still before the newer end, the line grows from the older end toward
  // it (so Play draws each journey forward in time).
  function lineSegment(edge) {
    const a = [edge.from.lat, edge.from.lon];
    const b = [edge.to.lat, edge.to.lon];
    if (a[0] === b[0] && a[1] === b[1]) return null;
    let ya = eventYear(edge.from, null);
    let yb = eventYear(edge.to, null);
    if (ya == null && yb == null) return isFullSpan() ? [a, b] : null;
    if (ya == null) ya = yb;
    if (yb == null) yb = ya;
    const older = ya <= yb ? a : b;
    const newer = ya <= yb ? b : a;
    const yo = Math.min(ya, yb);
    const yn = Math.max(ya, yb);
    if (yn < state.rangeStart || yo > state.rangeEnd) return null;
    if (state.rangeEnd >= yn || yn === yo) return [older, newer];
    const t = (state.rangeEnd - yo) / (yn - yo);
    return [older, interpolatePoint(older, newer, Math.min(1, Math.max(0, t)))];
  }

  function setOnMap(layer, visible) {
    if (!layer || !map) return;
    const onMap = map.hasLayer(layer);
    if (visible && !onMap) layer.addTo(map);
    if (!visible && onMap) map.removeLayer(layer);
  }

  /* ---------- Family-line filter ---------- */

  function branchList() {
    return (state.data && Array.isArray(state.data.branches) && state.data.branches) || [];
  }

  function personVisible(personId) {
    if (!state.lineSel) return true;
    const p = personById(personId);
    if (!p) return true;
    const ids = p.branchIds || [];
    if (p.isRootAnchor || ids.indexOf("root") !== -1) return true;
    for (let i = 0; i < ids.length; i += 1) {
      if (state.lineSel.has(ids[i])) return true;
    }
    return false;
  }

  function edgeVisibleForLines(edge) {
    if (!state.lineSel) return true;
    if (edge.kind === "life") return personVisible(edge.personId);
    return personVisible(edge.parentId) && personVisible(edge.childId);
  }

  function setLineSelection(ids) {
    const all = branchList().map(function (b) { return b.id; });
    const sel = ids == null ? null : new Set(ids.filter(function (id) { return all.indexOf(id) !== -1; }));
    state.lineSel = sel && sel.size < all.length ? sel : null;
    renderLineFilter();
    updateVisibility();
    renderPlaceHealth();
  }

  function renderLineFilter() {
    const section = document.getElementById("lines-section");
    const toggle = document.getElementById("lines-toggle");
    if (!section) return;
    const branches = branchList();
    section.hidden = branches.length < 2;
    if (toggle) toggle.hidden = branches.length < 2;
    if (branches.length < 2) {
      state.lineSel = null;
      return;
    }
    const sides = { paternal: [], maternal: [] };
    branches.forEach(function (b) {
      if (sides[b.side]) sides[b.side].push(b.id);
    });
    const selected = function (id) { return !state.lineSel || state.lineSel.has(id); };
    const onlySide = function (side) {
      return !!state.lineSel && sides[side].length > 0 && state.lineSel.size === sides[side].length &&
        sides[side].every(function (id) { return state.lineSel.has(id); });
    };
    Array.prototype.forEach.call(document.querySelectorAll(".line-pill"), function (pill) {
      const kind = pill.getAttribute("data-lines");
      const active = kind === "all" ? !state.lineSel : onlySide(kind);
      pill.classList.toggle("is-active", active);
      pill.setAttribute("aria-pressed", active ? "true" : "false");
      if (kind !== "all") pill.hidden = !sides[kind] || !sides[kind].length;
    });
    const chips = document.getElementById("line-chips");
    chips.innerHTML = branches
      .map(function (b) {
        const name = b.surname || b.label;
        return (
          '<label class="line-chip" title="' + escapeHtml(b.label) + '">' +
          '<input type="checkbox" data-branch="' + escapeHtml(b.id) + '"' + (selected(b.id) ? " checked" : "") + ">" +
          '<i style="background:' + escapeHtml(b.color || "#d4b26a") + '"></i>' +
          '<span class="line-name">' + escapeHtml(name) + "</span>" +
          '<span class="line-count">' + Number(b.count || 0) + "</span></label>"
        );
      })
      .join("");
    const sum = document.getElementById("lines-summary");
    if (sum) {
      sum.textContent = !state.lineSel
        ? "All " + branches.length + " lines"
        : state.lineSel.size + " of " + branches.length + " lines";
    }
  }

  function bindLineFilter() {
    const section = document.getElementById("lines-section");
    if (!section) return;
    section.addEventListener("click", function (event) {
      const pill = event.target.closest && event.target.closest(".line-pill");
      if (!pill) return;
      const kind = pill.getAttribute("data-lines");
      if (kind === "all") {
        setLineSelection(null);
        return;
      }
      setLineSelection(branchList().filter(function (b) { return b.side === kind; }).map(function (b) { return b.id; }));
    });
    section.addEventListener("change", function (event) {
      const box = event.target;
      if (!box || !box.getAttribute || !box.getAttribute("data-branch")) return;
      const ids = Array.prototype.map.call(
        section.querySelectorAll("input[data-branch]:checked"),
        function (el) { return el.getAttribute("data-branch"); }
      );
      if (!ids.length) {
        // never leave the map empty: unticking the last line shows that line alone again
        box.checked = true;
        return;
      }
      setLineSelection(ids);
    });
    const toggle = document.getElementById("lines-toggle");
    if (toggle) {
      toggle.addEventListener("click", function () {
        const panelNode = document.querySelector(".side-panel");
        const open = !panelNode.classList.contains("is-open");
        panelNode.classList.toggle("is-open", open);
        toggle.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }
  }

  function updateVisibility() {
    let connections = 0;
    const seenPeople = new Set();

    ["burial", "birth"].forEach(function (kind) {
      state.items[kind].forEach(function (item) {
        const show = state.layersEnabled[kind] && personVisible(item.meta.personId) && markerVisible(item.meta);
        setOnMap(item.layer, show);
        if (show) seenPeople.add(item.meta.personId);
      });
    });

    ["life", "lineage"].forEach(function (kind) {
      state.items[kind].forEach(function (item) {
        const segment = state.layersEnabled[kind] && edgeVisibleForLines(item.meta) ? lineSegment(item.meta) : null;
        const show = !!segment;
        if (show) {
          item.layer.setLatLngs(segment);
          connections += 1;
          if (item.meta.personId) seenPeople.add(item.meta.personId);
          if (item.meta.childId) seenPeople.add(item.meta.childId);
          if (item.meta.parentId) seenPeople.add(item.meta.parentId);
        }
        setOnMap(item.layer, show);
      });
    });

    let ancestors = 0;
    seenPeople.forEach(function (id) {
      const p = personById(id);
      if (!p || !p.isRootAnchor) ancestors += 1;
    });
    renderRangeReadout();
    document.getElementById("counts").textContent =
      ancestors + " ancestor" + (ancestors === 1 ? "" : "s") +
      " · " +
      connections + " connection" + (connections === 1 ? "" : "s");
  }

  function initMap() {
    map = L.map("map", {
      zoomControl: true,
      attributionControl: true,
    });
    applyTileConfig(tileConfig);
  }

  // Basemap tiles: Geoapify when the server publishes a tileConfig for it, otherwise the
  // default OpenStreetMap tiles (Esri from file://). See web/tiles.js.
  function applyTileConfig(cfg) {
    tileConfig = cfg || null;
    if (!map) return;
    const tiles = window.LineageCompassTiles;
    const spec = tiles
      ? tiles.tileLayerSpec(tileConfig, window.location.protocol, window.devicePixelRatio)
      : { provider: "default", url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
          options: { attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors', maxZoom: 19 } };
    if (baseLayer && baseLayer._lcUrl === spec.url) return;
    if (baseLayer) map.removeLayer(baseLayer);
    baseLayer = L.tileLayer(spec.url, spec.options);
    baseLayer._lcUrl = spec.url;
    baseLayer.addTo(map);
    document.body.dataset.tiles = spec.provider;
  }

  async function loadClientConfig() {
    if (!/^https?:$/.test(window.location.protocol)) return null;
    try {
      const response = await fetch("/api/config", { cache: "no-store", credentials: "same-origin" });
      if (!response.ok) return null;
      const cfg = await response.json();
      tileConfig = cfg.tileConfig || null;
      return cfg;
    } catch (err) {
      return null;
    }
  }

  function clearMapItems() {
    ["burial", "birth", "life", "lineage"].forEach(function (kind) {
      state.items[kind].forEach(function (item) {
        if (map.hasLayer(item.layer)) map.removeLayer(item.layer);
      });
      state.items[kind] = [];
    });
    map.closePopup();
  }

  function renderMapItems() {
    const allPoints = [];
    const markers = state.data.markers || [];
    const edges = state.data.edges || [];

    markers.forEach(function (marker) {
      const color = generationColor(marker.generation);
      const layer = L.marker([marker.lat, marker.lon], {
        icon: marker.anchor ? anchorIcon() : marker.kind === "burial" ? burialIcon(color) : birthIcon(color),
        zIndexOffset: marker.anchor ? 900 : marker.kind === "burial" ? 400 : 200,
        keyboard: true,
        title: marker.anchor ? "You — birthplace" : (marker.name || "Ancestor") + " — " + (marker.kind === "burial" ? "burial" : "birth"),
      });
      layer.bindPopup(popupHtml(marker), { maxWidth: 320 });
      state.items[marker.kind].push({ layer: layer, meta: marker });
      allPoints.push([marker.lat, marker.lon]);
    });

    edges.forEach(function (edge) {
      const isLife = edge.kind === "life";
      const layer = L.polyline(
        [
          [edge.from.lat, edge.from.lon],
          [edge.to.lat, edge.to.lon],
        ],
        {
          color: isLife ? "#e0a45a" : "#7ea0b8",
          weight: isLife ? 2.4 : 2,
          opacity: isLife ? 0.9 : 0.8,
          dashArray: isLife ? null : "6 7",
          lineCap: "round",
          lineJoin: "round",
          interactive: true,
        }
      );
      const title = isLife
        ? (edge.name || "Ancestor") + " — life path"
        : (edge.childName || "Child") + " → " + (edge.parentName || "Parent") +
          (edge.bridged ? " (through a living parent, kept private)" : "");
      layer.bindPopup(escapeHtml(title));
      state.items[isLife ? "life" : "lineage"].push({ layer: layer, meta: edge });
      allPoints.push([edge.from.lat, edge.from.lon], [edge.to.lat, edge.to.lon]);
    });

    if (allPoints.length) {
      const pad = fitPadding();
      map.fitBounds(L.latLngBounds(allPoints), {
        paddingTopLeft: pad.paddingTopLeft, paddingBottomRight: pad.paddingBottomRight, maxZoom: 6,
      });
    } else {
      map.setView([40.5, -95], 4);
    }
  }

  function buildLegend() {
    const list = document.getElementById("generation-legend");
    const gens = (state.data && state.data.generations) || { min: 0, max: 0 };
    const seen = new Map();
    ((state.data && state.data.people) || []).forEach(function (person) {
      if (person.generation == null || seen.has(person.generation)) return;
      seen.set(person.generation, generationLabel(person.generation, person.generationLabel));
    });
    if (!seen.size) {
      for (let g = gens.min; g <= gens.max; g += 1) {
        seen.set(g, generationLabel(g));
      }
    }
    const keys = Array.from(seen.keys()).sort(function (a, b) {
      return a - b;
    });
    const hasAnchor = ((state.data && state.data.people) || []).some(function (p) { return p.isRootAnchor; });
    list.innerHTML = (hasAnchor ? '<li class="legend-anchor"><b aria-hidden="true">★</b>You (birthplace)</li>' : "") + keys
      .filter(function (gen) { return !(hasAnchor && gen === 0); })
      .map(function (gen) {
        return (
          "<li><i style=\"background:" +
          generationColor(gen) +
          "\"></i>" +
          escapeHtml(seen.get(gen)) +
          "</li>"
        );
      })
      .join("");
  }

  function configureTimeline() {
    const { min, max } = yearBounds();
    const inputs = rangeInputs();
    [inputs.start, inputs.end].forEach(function (input) {
      input.min = String(min);
      input.max = String(max);
      input.step = "1";
      input.setAttribute("aria-valuemin", String(min));
      input.setAttribute("aria-valuemax", String(max));
    });
    document.getElementById("label-start").textContent = String(min);
    document.getElementById("label-end").textContent = String(max);
    setRange(min, max);
  }

  function shiftWindow(delta) {
    const { min, max } = yearBounds();
    const width = state.rangeEnd - state.rangeStart;
    let s = state.rangeStart + delta;
    s = Math.max(min, Math.min(max - width, s));
    setRange(s, s + width);
    updateVisibility();
  }

  function bindControls() {
    const inputs = rangeInputs();
    inputs.start.addEventListener("input", function () {
      stopPlayback();
      const s = Math.min(Number(inputs.start.value), state.rangeEnd);
      setRange(s, state.rangeEnd);
      updateVisibility();
    });
    inputs.end.addEventListener("input", function () {
      stopPlayback();
      const e = Math.max(Number(inputs.end.value), state.rangeStart);
      setRange(state.rangeStart, e);
      updateVisibility();
    });
    bindLineFilter();

    const playBtn = document.getElementById("btn-play");
    playBtn.addEventListener("click", function () {
      if (state.playing) stopPlayback();
      else startPlayback();
    });

    document.getElementById("btn-reset").addEventListener("click", function () {
      stopPlayback();
      const { min, max } = yearBounds();
      setRange(min, max);
      updateVisibility();
    });

    document.getElementById("speed-select").addEventListener("change", function (event) {
      state.speed = Number(event.target.value) || 1;
    });

    [
      ["toggle-burial", "burial"],
      ["toggle-birth", "birth"],
      ["toggle-life", "life"],
      ["toggle-lineage", "lineage"],
    ].forEach(function (pair) {
      document.getElementById(pair[0]).addEventListener("change", function (event) {
        state.layersEnabled[pair[1]] = !!event.target.checked;
        updateVisibility();
      });
    });

    document.getElementById("fit-visible").addEventListener("click", function () {
      fitVisible();
    });

    document.addEventListener("keydown", function (event) {
      if (event.target && /^(INPUT|SELECT|TEXTAREA)$/.test(event.target.tagName)) return;
      if (event.code === "Space") {
        event.preventDefault();
        if (state.playing) stopPlayback();
        else startPlayback();
      } else if (event.code === "ArrowRight" || event.code === "ArrowLeft") {
        // Move the whole window later (right) or earlier (left); Shift = 10 years.
        event.preventDefault();
        stopPlayback();
        const step = event.shiftKey ? 10 : 1;
        shiftWindow(event.code === "ArrowRight" ? step : -step);
      }
    });
  }

  function isMobileView() {
    return !!(window.matchMedia && window.matchMedia("(max-width: 860px)").matches);
  }

  // Keep the family clear of the floating panels: the Controls panel (only when it's open on a
  // wide screen), the layers panel on the right and the timeline at the bottom. Phones only
  // have the header at the top and the timeline at the bottom.
  function fitPadding() {
    if (isMobileView()) return { paddingTopLeft: [24, 130], paddingBottomRight: [24, 230] };
    const sp = document.getElementById("start-panel");
    const open = sp && !sp.classList.contains("is-collapsed");
    return { paddingTopLeft: [open ? sp.offsetWidth + 40 : 60, 90], paddingBottomRight: [290, 150] };
  }

  function fitVisible(maxZoom) {
    const points = [];
    ["burial", "birth"].forEach(function (kind) {
      state.items[kind].forEach(function (item) {
        if (map.hasLayer(item.layer)) points.push(item.layer.getLatLng());
      });
    });
    ["life", "lineage"].forEach(function (kind) {
      state.items[kind].forEach(function (item) {
        if (map.hasLayer(item.layer)) {
          item.layer.getLatLngs().forEach(function (ll) {
            points.push(ll);
          });
        }
      });
    });
    if (points.length) {
      const pad = fitPadding();
      map.fitBounds(L.latLngBounds(points), {
        paddingTopLeft: pad.paddingTopLeft, paddingBottomRight: pad.paddingBottomRight,
        maxZoom: typeof maxZoom === "number" ? maxZoom : 8, animate: typeof maxZoom !== "number",
      });
    }
  }

  // Play: at full span, sweep the end year forward from the earliest year (the story builds
  // up generation by generation). With a narrower window, slide that window forward in time.
  function startPlayback() {
    const { min, max } = yearBounds();
    if (isFullSpan()) {
      state.playMode = "sweep";
      setRange(min, min);
    } else {
      state.playMode = "slide";
      if (state.rangeEnd >= max) {
        const width = state.rangeEnd - state.rangeStart;
        setRange(min, min + width);
      }
    }
    updateVisibility();
    state.playing = true;
    state.lastTs = 0;
    const btn = document.getElementById("btn-play");
    btn.textContent = "Pause";
    btn.setAttribute("aria-pressed", "true");
    requestAnimationFrame(tick);
  }

  function stopPlayback() {
    state.playing = false;
    state.lastTs = 0;
    state.playMode = null;
    const btn = document.getElementById("btn-play");
    if (!btn) return;
    btn.textContent = "Play";
    btn.setAttribute("aria-pressed", "false");
    if (state.rangeStart != null) renderRangeReadout();
  }

  function tick(ts) {
    if (!state.playing) return;
    if (!state.lastTs) state.lastTs = ts;
    const elapsed = (ts - state.lastTs) / 1000;
    state.lastTs = ts;
    const rate = SPEED_YEARS_PER_SEC[state.speed] || SPEED_YEARS_PER_SEC[1];
    const { max } = yearBounds();
    const step = rate * elapsed;
    let s = state.rangeStart;
    let e = state.rangeEnd + step;
    if (state.playMode === "slide") s += step;
    let done = false;
    if (e >= max) {
      if (state.playMode === "slide") s -= e - max;
      e = max;
      done = true;
    }
    setRange(s, e);
    updateVisibility();
    if (done) {
      stopPlayback();
      return;
    }
    requestAnimationFrame(tick);
  }

  function showExampleBanner(isExample) {
    const banner = document.getElementById("example-banner");
    const canSignIn = !!(auth.status && auth.status.configured);
    banner.textContent = isHosted()
      ? canSignIn
        ? "Sample family shown. Connect FamilySearch or upload a .ged or .rmtree file to map your own ancestors."
        : "Sample family shown. Upload your own family tree file (.ged, .zip or RootsMagic .rmtree) to map your ancestors."
      : "Example data shown. Load your FamilySearch GEDCOM to see your own family tree.";
    const intro = document.getElementById("hosted-intro");
    if (intro) intro.hidden = !isHosted() || !isExample || !!(auth.status && auth.status.authenticated);
    const dl = document.getElementById("download-map");
    if (dl) {
      dl.hidden = !!isExample || !panel.api;
      syncExtra();
    }
    if (isExample) banner.removeAttribute("hidden");
    else banner.setAttribute("hidden", "");
  }

  function showFatal(message) {
    const banner = document.getElementById("example-banner");
    banner.textContent = message;
    banner.removeAttribute("hidden");
  }

  /* ---------- Starting Person panel (build any FamilySearch ID) ---------- */

  const ID_PATTERN = /^[A-Z0-9]{4}-[A-Z0-9]{3,4}$/;
  const panel = { api: false, polling: null, building: false, hosted: false };

  function isHosted() {
    return !!panel.hosted;
  }

  function panelEl(id) {
    return document.getElementById(id);
  }

  /* ---- Controls panel: open/close, floating toggle label, status toast ---- */

  function setPanelCollapsed(collapsed, refit) {
    const sp = panelEl("start-panel");
    sp.classList.toggle("is-collapsed", collapsed);
    panelEl("start-toggle").setAttribute("aria-expanded", collapsed ? "false" : "true");
    if (!map) return;
    map.invalidateSize({ animate: false });
    if (refit && state.data) fitVisible(8); // re-centre so nothing sits behind the panel
  }

  // The floating pill: "Upload your tree" (gold, pulsing) on a first visit to the hosted site,
  // otherwise a plain "Controls".
  function syncToggleLabel() {
    const invite = !!(panel.hosted && state.data && state.data.isExampleData && !gedcom.loaded);
    panelEl("start-panel").classList.toggle("is-invite", invite);
    panelEl("start-title").textContent = invite ? "Upload your tree" : "Controls";
  }

  function showToast(text, kind, autoHideMs) {
    const el = document.getElementById("map-toast");
    if (!el) return;
    window.clearTimeout(panel.toastTimer);
    if (!text) {
      el.hidden = true;
      return;
    }
    document.getElementById("map-toast-text").textContent = text;
    el.className = "map-toast is-" + (kind || "note");
    el.hidden = false;
    if (autoHideMs) panel.toastTimer = window.setTimeout(function () { el.hidden = true; }, autoHideMs);
  }

  function setPanelStatus(text, kind) {
    const el = panelEl("start-status");
    el.textContent = text || "";
    el.className = "start-status" + (kind ? " is-" + kind : "");
    if (text && (kind === "error" || kind === "ok") && el.scrollIntoView) el.scrollIntoView({ block: "nearest", behavior: "smooth" });
    // Mirror progress on the map itself: the panel's own status line sits below the fold on phones.
    if (kind === "running") {
      showToast(text, "running");
      const busy = document.getElementById("gedcom-busy-text");
      if (busy && panel.building) busy.textContent = text;
    } else if (kind === "ok") showToast(text, "ok", 5000);
    else if (kind === "error") showToast(text, "error", 9000);
  }

  function renderMapSummary(data) {
    const el = document.getElementById("map-summary");
    if (!el) return;
    const meta = (data && data.meta) || {};
    if (!data || data.isExampleData) {
      el.hidden = true;
      return;
    }
    const people = (data.people || []).filter(function (p) { return !p.isRootAnchor; });
    const count = meta.personCount != null ? meta.personCount : people.length;
    let gens = meta.generationsRequested || meta.maxGenerations;
    if (!gens) {
      const g = people.map(function (p) { return p.generation; }).filter(Number.isFinite);
      gens = g.length ? Math.max.apply(null, g) + 1 : 0;
    }
    const places = {};
    (data.markers || []).forEach(function (m) { if (m.place) places[m.place] = true; });
    const parts = [count + " ancestor" + (count === 1 ? "" : "s")];
    if (gens) parts.push(gens + " generation" + (gens === 1 ? "" : "s"));
    const nPlaces = Object.keys(places).length;
    if (nPlaces) parts.push(nPlaces + " place" + (nPlaces === 1 ? "" : "s"));
    const living = Number(meta.livingExcludedCount) || 0;
    if (living) parts.push(living + " living excluded");
    if (meta.truncatedToMaxPeople) parts.push("capped at " + meta.truncatedToMaxPeople + " people");
    el.textContent = parts.join(" · ");
    el.title = meta.truncatedToMaxPeople
      ? "Your file goes deeper, but a map is limited to " + meta.truncatedToMaxPeople + " ancestors, so the deepest generation was left off."
      : "Ancestors on this map. Living people are never shown.";
    el.hidden = false;
  }

  function parseIdsInput(value) {
    const ids = [];
    String(value || "")
      .split(/[\s,;]+/)
      .forEach(function (part) {
        const id = part.trim().toUpperCase();
        if (id && ids.indexOf(id) === -1) ids.push(id);
      });
    return ids;
  }

  function describeDataset(data) {
    const meta = (data && data.meta) || {};
    const names = meta.rootNames || [];
    const count = meta.personCount != null ? meta.personCount : ((data && data.people) || []).length;
    if (!names.length) return count + " ancestors";
    const who = names.length > 2 ? names[0] + " + " + (names.length - 1) + " others" : names.join(" & ");
    const gens = meta.generationsRequested || meta.maxGenerations;
    return who + " · " + count + " ancestors" + (gens ? " · " + gens + " generations" : "");
  }

  function syncPanelFromData(data) {
    const meta = (data && data.meta) || {};
    const ids = (meta.startIds || meta.rootIds || []).filter(function (id) {
      return ID_PATTERN.test(String(id)); // FamilySearch IDs only (not GEDCOM @I1@ xrefs)
    });
    if (ids.length && !panel.building && meta.dataSource !== "gedcom") panelEl("start-ids").value = ids.join(", ");
    const gens = meta.generationsRequested || meta.maxGenerations;
    if (gens) {
      const select = panelEl("start-generations");
      if (!Array.prototype.some.call(select.options, function (o) { return Number(o.value) === Number(gens); })) {
        const opt = document.createElement("option");
        opt.value = String(gens);
        opt.textContent = gens + " generations";
        select.appendChild(opt);
      }
      select.value = String(gens);
    }
    panelEl("start-current").textContent = describeDataset(data);
  }

  function offlineNote() {
    return (
      "Building needs the local server. Run  python3 scripts/serve_map.py  (then open http://localhost:8000) " +
      "or build from the command line:  python3 scripts/build_ancestry_map.py --ids <ID>"
    );
  }

  function setBuilding(on) {
    panel.building = on;
    panelEl("start-build").disabled = on;
    panelEl("start-build").textContent = on ? "Building…" : "Build Map";
    panelEl("start-panel").classList.toggle("is-building", on);
    Array.prototype.forEach.call(
      document.querySelectorAll(".quick-pick, #acct-map-mine, #gedcom-another, #sample-btn"),
      function (btn) {
        btn.disabled = on;
      }
    );
    panelEl("gedcom-drop").classList.toggle("is-disabled", on);
    panelEl("gedcom-search").disabled = on;
    panelEl("gedcom-root-select").disabled = on;
    panelEl("gedcom-generations").disabled = on;
    const bp = document.getElementById("opt-birthplace");
    if (bp) bp.disabled = on;
    const busy = document.getElementById("gedcom-busy");
    if (busy) busy.hidden = !(on && gedcom.loaded);
    const toast = document.getElementById("map-toast");
    if (!on && toast && toast.classList.contains("is-running")) showToast(null); // keep "Map ready" visible
  }

  async function fetchStatus() {
    const response = await fetch("/api/status", { cache: "no-store" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
  }

  async function detectApi() {
    if (!/^https?:$/.test(window.location.protocol)) return null;
    try {
      const status = await fetchStatus();
      panel.api = true;
      panel.hosted = !!status.hostedMode;
      return status;
    } catch (err) {
      panel.api = false;
      return null;
    }
  }

  async function fetchMapData() {
    // Server mode: this visitor's own map. Static hosting: the bundled JSON file.
    if (/^https?:$/.test(window.location.protocol)) {
      try {
        const response = await fetch("/api/map-data", { cache: "no-store", credentials: "same-origin" });
        if (response.ok) return response.json();
      } catch (err) {
        /* fall through to the static file */
      }
    }
    const response = await fetch("data/ancestry_map_data.json", { cache: "no-store" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
  }

  async function reloadMapData() {
    applyData(await fetchMapData());
  }

  function pollBuild() {
    if (panel.polling) return;
    panel.polling = window.setInterval(async function () {
      let status;
      try {
        status = await fetchStatus();
      } catch (err) {
        return;
      }
      if (status.state === "running") {
        setPanelStatus(status.message || "Working…", "running");
        return;
      }
      window.clearInterval(panel.polling);
      panel.polling = null;
      if (status.state === "done") {
        try {
          await reloadMapData();
          setPanelStatus(status.message || "Map ready.", "ok");
          // Get the panel out of the way so the whole new map (not just what's right of it) is visible.
          setPanelCollapsed(true, true);
        } catch (err) {
          setPanelStatus("Build finished but the new map data could not be loaded. Reload the page.", "error");
        }
      } else if (status.state === "error") {
        setPanelStatus("Build failed: " + (status.message || "unknown error"), "error");
        if (status.authRequired) {
          await refreshAuth();
          panelEl("acct").classList.add("needs-attention");
        }
      }
      setBuilding(false);
    }, 1000);
  }

  async function startBuild(ids, generations) {
    if (!ids.length) {
      setPanelStatus("Enter a FamilySearch person ID (like KWZX-DPL). It's shown under the name on any person page.", "error");
      return;
    }
    const bad = ids.filter(function (id) {
      return !ID_PATTERN.test(id);
    });
    if (bad.length) {
      setPanelStatus("“" + bad.join(", ") + "” doesn’t look like a FamilySearch ID (like KWZX-DPL).", "error");
      return;
    }
    if (!panel.api) {
      await detectApi();
      if (!panel.api) {
        setPanelStatus(offlineNote(), "note");
        return;
      }
    }
    setBuilding(true);
    setPanelStatus("Starting build…", "running");
    try {
      const response = await fetch("/api/build", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ids: ids, generations: generations, refresh: panelEl("start-refresh").checked,
          includeRootBirthplace: showBirthplace(),
        }),
      });
      const result = await response.json().catch(function () {
        return {};
      });
      if (response.status === 401 || result.authRequired) {
        setPanelStatus(result.error || "Connect your FamilySearch account first.", "error");
        panelEl("acct").classList.add("needs-attention");
        setBuilding(false);
        return;
      }
      if (!response.ok && response.status !== 409) {
        setPanelStatus(result.error || "Could not start the build (HTTP " + response.status + ").", "error");
        setBuilding(false);
        return;
      }
      pollBuild();
    } catch (err) {
      setPanelStatus(offlineNote(), "note");
      setBuilding(false);
    }
  }

  function bindStartPanel() {
    panelEl("start-form").addEventListener("submit", function (event) {
      event.preventDefault();
      startBuild(parseIdsInput(panelEl("start-ids").value), Number(panelEl("start-generations").value) || 4);
    });
    Array.prototype.forEach.call(document.querySelectorAll(".quick-pick"), function (btn) {
      btn.addEventListener("click", function () {
        const ids = btn.getAttribute("data-ids");
        panelEl("start-ids").value = ids.split(",").join(", ");
        startBuild(parseIdsInput(ids), Number(panelEl("start-generations").value) || 4);
      });
    });
    bindGedcom();
    bindBirthplaceOption();
    panelEl("start-generations").addEventListener("change", function () {
      panel.genTouched = true;
    });
    panelEl("clear-data").addEventListener("click", async function () {
      if (panel.building) {
        setPanelStatus("Hang on, a map is still being built.", "note");
        return;
      }
      const result = await postJson("/api/session/clear", {});
      if (!result.ok) {
        setPanelStatus(result.data.error || "Could not clear your data.", "error");
        return;
      }
      clearGedcom();
      await refreshAuth();
      try {
        await reloadMapData();
      } catch (err) {
        /* keep the current view */
      }
      setPanelStatus("Done. Your uploaded file and map were deleted from this site.", "ok");
    });
    panelEl("sample-btn").addEventListener("click", async function () {
      const result = await postJson("/api/sample", {});
      if (!result.ok) {
        setPanelStatus(result.data.error || "Could not load the sample map.", "error");
        return;
      }
      clearGedcom();
      await reloadMapData();
      setPanelStatus("Playing the sample family forward through time. Drag either end of the timeline or press Pause to explore.", "ok");
      stopPlayback();
      setRange(yearBounds().min, yearBounds().max);
      startPlayback();
      setPanelCollapsed(true, true);
    });
    panelEl("start-toggle").addEventListener("click", function () {
      setPanelCollapsed(!panelEl("start-panel").classList.contains("is-collapsed"), false);
    });
  }


  /* ---------- GEDCOM upload (works without any sign-in) ---------- */

  const gedcom = {
    people: [],
    rootId: null, // person the current map starts from
    generations: 6, // generations of the current map (uploads default to 6; the guide recommends a 4-generation download)
    loaded: false,
    filename: "",
    totalPeople: 0,
  };
  const MAX_LIST = 200;

  function lifespan(c) {
    if (!c.birthYear && !c.deathYear) return "";
    return " (" + (c.birthYear || "?") + "–" + (c.deathYear || "") + ")";
  }

  function personLabel(c) {
    return (c.name || c.id) + lifespan(c);
  }

  // The picked person, falling back to the person the map currently starts from (a list can't
  // show everyone: a starting person who has children sorts after 200+ childless relatives).
  function selectedRoot() {
    return panelEl("gedcom-root-select").value || gedcom.rootId || "";
  }

  function selectionChanged() {
    const gens = Number(panelEl("gedcom-generations").value) || 6;
    return !!selectedRoot() && (selectedRoot() !== gedcom.rootId || gens !== gedcom.generations);
  }

  // Changing the generations, or picking someone else, rebuilds the map right away (debounced so
  // arrow-keying through the list doesn't fire a build per row). No separate "Update Map" tap.
  function scheduleRemap(delay) {
    window.clearTimeout(panel.remapTimer);
    panel.remapTimer = window.setTimeout(function () {
      panel.remapTimer = null;
      if (gedcom.loaded && !panel.building && selectionChanged()) remapGedcom();
    }, delay);
  }

  function renderPeopleList() {
    const select = panelEl("gedcom-root-select");
    const query = panelEl("gedcom-search").value.trim().toLowerCase();
    const tokens = query ? query.split(/\s+/) : [];
    const keep = select.value || gedcom.rootId;
    const matches = gedcom.people.filter(function (c) {
      return matchesTokens(c, tokens);
    });
    // Pin the current starting person to the top so it is always listed and selected (a person
    // with children of their own otherwise falls past the 200-name cut-off in a big file).
    const rootAt = matches.findIndex(function (c) { return c.id === gedcom.rootId; });
    if (rootAt > 0) matches.unshift(matches.splice(rootAt, 1)[0]);
    const shown = matches.slice(0, MAX_LIST);
    select.innerHTML = "";
    shown.forEach(function (c) {
      const opt = document.createElement("option");
      opt.value = c.id;
      opt.textContent = personLabel(c) + (c.living ? " · living, not plotted" : "") + (c.hasParents ? "" : " · no parents in file");
      select.appendChild(opt);
    });
    // Keep the current choice if it is still listed; otherwise pick the first match.
    if (shown.some(function (c) { return c.id === keep; })) select.value = keep;
    else if (shown.length) select.selectedIndex = 0;
    const note = panelEl("gedcom-matches");
    if (!matches.length) note.textContent = "No one in this file matches “" + panelEl("gedcom-search").value.trim() + "”.";
    else if (matches.length > shown.length) note.textContent = "Showing " + shown.length + " of " + matches.length + " people. Keep typing to narrow it down.";
    else if (tokens.length) note.textContent = matches.length + (matches.length === 1 ? " person matches." : " people match.");
    else note.textContent = gedcom.people.length + " people in this file. Tap a name to map from them, or type to search.";
  }

  function matchesTokens(c, tokens) {
    if (!tokens.length) return true;
    const hay = ((c.name || "") + " " + (c.birthYear || "") + " " + (c.deathYear || "")).toLowerCase();
    return tokens.every(function (t) { return hay.indexOf(t) !== -1; });
  }

  function syncExtra() {
    const another = panelEl("gedcom-another");
    const dl = panelEl("download-map");
    const clear = panelEl("clear-data");
    clear.hidden = !panel.api || !panel.hosted || (!gedcom.loaded && !!(state.data && state.data.isExampleData));
    panelEl("start-extra").hidden = !panel.api || (another.hidden && dl.hidden && clear.hidden);
    const opt = document.getElementById("opt-birthplace-wrap");
    if (opt) opt.hidden = !panel.api;
  }

  function showGedcomLoaded(info) {
    gedcom.people = info.candidates || [];
    gedcom.rootId = info.rootId || null;
    gedcom.generations = Number(info.generations) || gedcom.generations;
    gedcom.filename = info.filename || gedcom.filename;
    gedcom.totalPeople = info.totalPeople || gedcom.people.length;
    gedcom.loaded = gedcom.people.length > 0;
    if (typeof info.rootBirthplace === "boolean" && document.getElementById("opt-birthplace")) {
      document.getElementById("opt-birthplace").checked = info.rootBirthplace;
    }
    panelEl("gedcom-hero").hidden = gedcom.loaded;
    panelEl("gedcom-loaded").hidden = !gedcom.loaded;
    panelEl("gedcom-another").hidden = !gedcom.loaded;
    syncExtra();
    if (!gedcom.loaded) return;
    panelEl("gedcom-filename").textContent = gedcom.filename;
    panelEl("gedcom-count").textContent = gedcom.totalPeople + " people";
    panelEl("gedcom-generations").value = String(gedcom.generations);
    panelEl("gedcom-search").value = "";
    renderPeopleList();
    if (gedcom.rootId) panelEl("gedcom-root-select").value = gedcom.rootId;
    syncToggleLabel();
  }

  function clearGedcom() {
    gedcom.people = [];
    gedcom.rootId = null;
    gedcom.loaded = false;
    panelEl("gedcom-hero").hidden = false;
    panelEl("gedcom-loaded").hidden = true;
    panelEl("gedcom-another").hidden = true;
    syncExtra();
    syncToggleLabel();
  }

  async function uploadGedcom(file) {
    if (!file) return;
    const maxMb = (auth.status && auth.status.maxUploadMb) || 10;
    if (!/\.(ged|gedcom|zip|rmtree)$/i.test(file.name)) {
      setPanelStatus("That doesn’t look like a family tree file. Choose a .ged file, Ancestry’s .zip, or a RootsMagic .rmtree file. Need help? Open “How to get a .ged file” below.", "error");
      panelEl("gedcom-guide").open = true;
      return;
    }
    if (file.size > maxMb * 1024 * 1024) {
      setPanelStatus("That file is larger than " + maxMb + " MB. Try exporting fewer generations.", "error");
      return;
    }
    if (!panel.api) {
      setPanelStatus(offlineNote(), "note");
      return;
    }
    if (panel.building) {
      setPanelStatus("Hang on, your current map is still being built.", "note");
      return;
    }
    setBuilding(true);
    setPanelStatus("Uploading " + file.name + "…", "running");
    try {
      const generations = Number(panelEl("gedcom-generations").value) || 6;
      const response = await fetch("/api/upload-gedcom?generations=" + encodeURIComponent(generations) +
        "&rootBirthplace=" + (showBirthplace() ? "1" : "0"), {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) },
        body: file,
      });
      const result = await response.json().catch(function () {
        return {};
      });
      if (!response.ok) {
        setPanelStatus(result.error || "Upload failed (HTTP " + response.status + ").", "error");
        setBuilding(false);
        return;
      }
      showGedcomLoaded({
        candidates: result.candidates,
        rootId: result.rootId,
        generations: generations,
        filename: result.filename,
        totalPeople: result.totalPeople,
      });
      setPanelStatus("Reading family tree…", "running");
      pollBuild();
    } catch (err) {
      setPanelStatus("Upload failed: " + err.message, "error");
      setBuilding(false);
    }
  }

  async function remapGedcom() {
    const rootId = selectedRoot();
    const generations = Number(panelEl("gedcom-generations").value) || 6;
    if (!rootId) return;
    setBuilding(true);
    setPanelStatus("Rebuilding with " + generations + " generations…", "running");
    const result = await postJson("/api/gedcom/root", {
      rootId: rootId, generations: generations, includeRootBirthplace: showBirthplace(),
    });
    if (!result.ok) {
      setPanelStatus(result.data.error || "Could not update the map.", "error");
      setBuilding(false);
      return;
    }
    gedcom.rootId = result.data.rootId || rootId;
    gedcom.generations = generations;
    pollBuild();
  }

  function showBirthplace() {
    const box = document.getElementById("opt-birthplace");
    return !box || box.checked;
  }

  function bindBirthplaceOption() {
    const box = document.getElementById("opt-birthplace");
    if (!box) return;
    box.addEventListener("change", function () {
      if (gedcom.loaded && selectedRoot() && !panel.building) {
        remapGedcom();
      } else if (!gedcom.loaded) {
        setPanelStatus(box.checked
          ? "Your birthplace will be shown on your next map (only yours; other living relatives stay private)."
          : "Your birthplace will be left off your next map.", "note");
      }
    });
  }

  async function restoreGedcom() {
    try {
      const response = await fetch("/api/gedcom", { cache: "no-store", credentials: "same-origin" });
      if (!response.ok) return;
      showGedcomLoaded(await response.json());
    } catch (err) {
      /* nothing uploaded */
    }
  }

  function bindGedcom() {
    const drop = panelEl("gedcom-drop");
    const input = panelEl("gedcom-file");
    // Android's file picker greys out files whose extension it can't map to a MIME type (.rmtree,
    // .ged), so don't filter there; every upload is validated by name and content anyway.
    // Elsewhere the extension list just helps the picker.
    if (!/Android/i.test(navigator.userAgent || "")) input.accept = ".ged,.gedcom,.GED,.zip,.rmtree";
    input.addEventListener("change", function () {
      uploadGedcom(input.files && input.files[0]);
      input.value = "";
    });
    drop.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        input.click();
      }
    });
    panelEl("gedcom-another").addEventListener("click", function () {
      input.click();
    });
    // Drop a file on the zone, or anywhere on the page, without navigating away.
    let depth = 0;
    window.addEventListener("dragenter", function (event) {
      event.preventDefault();
      depth += 1;
      drop.classList.add("is-over");
    });
    window.addEventListener("dragover", function (event) {
      event.preventDefault();
    });
    window.addEventListener("dragleave", function () {
      depth = Math.max(0, depth - 1);
      if (!depth) drop.classList.remove("is-over");
    });
    window.addEventListener("drop", function (event) {
      event.preventDefault();
      depth = 0;
      drop.classList.remove("is-over");
      const files = event.dataTransfer && event.dataTransfer.files;
      if (files && files.length && !panelEl("gedcom").hidden) uploadGedcom(files[0]);
    });
    panelEl("gedcom-search").addEventListener("input", renderPeopleList);
    panelEl("gedcom-search").addEventListener("keydown", function (event) {
      const select = panelEl("gedcom-root-select");
      if (event.key === "Enter") {
        event.preventDefault();
        const select = panelEl("gedcom-root-select");
        if (select.options.length && !panel.building) {
          if (select.selectedIndex < 0) select.selectedIndex = 0;
          if (selectionChanged()) scheduleRemap(0);
        }
      } else if (event.key === "ArrowDown" && select.options.length) {
        event.preventDefault();
        select.focus();
      }
    });
    panelEl("gedcom-root-select").addEventListener("change", function () {
      scheduleRemap(500);
    });
    panelEl("gedcom-generations").addEventListener("change", function () {
      scheduleRemap(120);
    });
    bindGuideTabs();
  }

  function bindGuideTabs() {
    const tabs = Array.prototype.slice.call(document.querySelectorAll(".guide-tab"));
    function select(tab, focus) {
      tabs.forEach(function (t) {
        const on = t === tab;
        t.classList.toggle("is-active", on);
        t.setAttribute("aria-selected", on ? "true" : "false");
        t.tabIndex = on ? 0 : -1;
        panelEl("panel-" + t.getAttribute("data-tab")).hidden = !on;
      });
      if (focus) tab.focus();
    }
    tabs.forEach(function (tab, i) {
      tab.addEventListener("click", function () {
        select(tab, false);
      });
      tab.addEventListener("keydown", function (event) {
        if (event.key === "ArrowRight") select(tabs[(i + 1) % tabs.length], true);
        else if (event.key === "ArrowLeft") select(tabs[(i + tabs.length - 1) % tabs.length], true);
      });
    });
  }

  /* ---------- FamilySearch account (OAuth 2.0 + PKCE via serve_map.py) ---------- */

  const auth = { status: null };

  async function postJson(url, body) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const data = await response.json().catch(function () {
      return {};
    });
    return { ok: response.ok, status: response.status, data: data };
  }

  function renderModeChrome(status) {
    const hosted = !!(status && status.hostedMode);
    const signedIn = !!(status && status.authenticated);
    panel.hosted = hosted;
    document.body.classList.toggle("is-hosted", hosted);
    panelEl("start-title").textContent = hosted ? "Your family map" : "Starting person";
    // Preston's grandparents are personal shortcuts: local app only.
    panelEl("quick-picks-wrap").hidden = hosted;
    // Hosted: building by ID needs a FamilySearch sign-in; GEDCOM upload never does.
    panelEl("start-form").hidden = hosted && !signedIn;
    panelEl("start-refresh").parentNode.hidden = hosted;
    panelEl("gedcom").hidden = !panel.api;
    const configured = !!(status && status.configured);
    const heroOnly = hosted && !signedIn && !configured; // nothing else to offer yet: upload is the main action
    panelEl("gedcom-title").textContent = heroOnly
      ? "Upload your family tree (.ged or .rmtree)"
      : hosted
        ? "Or upload a family tree (.ged or .rmtree)"
        : "Or upload a family tree (.ged or .rmtree)";
    panelEl("gedcom").classList.toggle("is-hero", heroOnly);
    panelEl("gedcom-privacy-text").textContent = hosted
      ? "Private to your session. Your file is kept in a private temporary file and deleted automatically after 4 hours of inactivity, when you clear your data or sign out, or when the server restarts. Living people are left off the map."
      : "Stays on this computer; it replaces the map shown here. Living people are left off the map.";
    panelEl("hosted-intro").textContent = !configured
      ? "See where your ancestors were born and buried, and how your family moved over time. Upload a family tree file to get started."
      : "See where your ancestors were born and buried, and how your family moved over time. Connect FamilySearch, or upload a family tree file.";
    if (status && status.maxUploadMb) panelEl("gedcom-max").textContent = String(status.maxUploadMb);
    syncExtra();
    panelEl("sample-btn").hidden = !hosted;
    syncToggleLabel();
    if (hosted && state.data && state.data.isExampleData && !panel.genTouched) {
      panelEl("start-generations").value = "4"; // sensible first map for newcomers
    }
    showExampleBanner(!!(state.data && state.data.isExampleData));
  }

  function renderAuth(status) {
    auth.status = status;
    renderModeChrome(status);
    const box = panelEl("acct");
    if (!status) {
      box.hidden = true;
      return;
    }
    // Hosted without an App Key: no sign-in UI at all. It reappears once FAMILYSEARCH_CLIENT_ID is set.
    box.hidden = !!(status.hostedMode && !status.configured && !status.authenticated);
    if (box.hidden) return;
    box.classList.remove("needs-attention");
    panelEl("acct-in").hidden = !status.authenticated;
    panelEl("acct-out").hidden = !!status.authenticated;
    panelEl("acct-browser").hidden = !(status.browserFallbackAvailable && !status.authenticated);
    panelEl("acct-redirect").textContent = status.redirectUri || "";
    if (status.authenticated) {
      panelEl("acct-name").textContent = (status.user && status.user.displayName) || "FamilySearch user";
      panelEl("acct-env").textContent = status.sessionEnv === "production" ? "" : (status.sessionEnv || "");
      const hasPid = !!(status.user && status.user.personId);
      panelEl("acct-use-my-id").disabled = !hasPid;
      panelEl("acct-map-mine").hidden = !hasPid;
      panelEl("acct-use-my-id").hidden = status.hostedMode;
    } else {
      const connect = panelEl("acct-connect");
      connect.disabled = !status.configured;
      panelEl("acct-setup").hidden = !!status.hostedMode;
      panelEl("acct-hint").textContent = status.configured
          ? "You sign in on FamilySearch.org" + (status.env === "production" ? "" : " (" + (status.env || "beta") + ")") +
            ". This site never sees your password and only reads what your account can see."
          : "Add a FamilySearch App Key below to enable sign-in.";
      panelEl("acct-setup").open = !status.hostedMode && !status.configured && !status.browserFallbackAvailable;
      Array.prototype.forEach.call(document.querySelectorAll('input[name="acct-env"]'), function (radio) {
        radio.checked = radio.value === (status.env || "beta");
      });
    }
  }

  async function refreshAuth() {
    if (!panel.api) {
      renderAuth(null);
      return null;
    }
    try {
      const response = await fetch("/api/auth/status", { cache: "no-store" });
      if (!response.ok) throw new Error("HTTP " + response.status);
      const status = await response.json();
      renderAuth(status);
      if (status && status.tileConfig) applyTileConfig(status.tileConfig);
      return status;
    } catch (err) {
      renderAuth(null);
      return null;
    }
  }

  function bindAuth() {
    panelEl("acct-connect").addEventListener("click", function () {
      window.location.href = "/api/auth/login";
    });
    panelEl("acct-logout").addEventListener("click", async function () {
      const result = await postJson("/api/auth/logout", {});
      await refreshAuth();
      if (result.data && result.data.hostedMode) {
        clearGedcom();
        try {
          await reloadMapData();
        } catch (err) {
          /* keep the current view */
        }
        setPanelStatus("Signed out. Your map and uploaded file were cleared from this site.", "note");
      } else {
        setPanelStatus("Signed out of FamilySearch.", "note");
      }
    });
    panelEl("acct-map-mine").addEventListener("click", function () {
      const pid = auth.status && auth.status.user && auth.status.user.personId;
      if (!pid) return;
      panelEl("start-ids").value = pid;
      startBuild([pid], Number(panelEl("start-generations").value) || 4);
    });
    panelEl("acct-use-my-id").addEventListener("click", function () {
      const pid = auth.status && auth.status.user && auth.status.user.personId;
      if (pid) {
        panelEl("start-ids").value = pid;
        panelEl("start-ids").focus();
        setPanelStatus("Filled your own FamilySearch ID (" + pid + "). Click Build Map.", "note");
      }
    });
    panelEl("acct-config").addEventListener("submit", async function (event) {
      event.preventDefault();
      const checked = document.querySelector('input[name="acct-env"]:checked');
      const result = await postJson("/api/auth/config", {
        client_id: panelEl("acct-client-id").value.trim(),
        env: checked ? checked.value : "beta",
      });
      if (!result.ok) {
        setPanelStatus(result.data.error || "Could not save the App Key.", "error");
        return;
      }
      panelEl("acct-client-id").value = "";
      renderAuth(result.data);
      setPanelStatus("App Key saved. Click Connect FamilySearch Account to sign in.", "ok");
    });
  }

  function handleAuthRedirect() {
    const params = new URLSearchParams(window.location.search);
    if (!params.has("auth") && !params.has("auth_error")) return;
    if (params.get("auth") === "ok") {
      setPanelStatus(
        isHosted()
          ? "Connected to FamilySearch. Click Map My Tree, or enter any person ID and Build Map."
          : "Connected to FamilySearch. Enter any person ID (or Use my ID) and Build Map.",
        "ok"
      );
    } else if (params.get("auth_error")) {
      setPanelStatus(params.get("auth_error"), "error");
    }
    params.delete("auth");
    params.delete("auth_error");
    const query = params.toString();
    window.history.replaceState(null, "", window.location.pathname + (query ? "?" + query : "") + window.location.hash);
  }

  /* ---------- Privacy note + Place Health (read-only audit) ---------- */

  function renderLivingNote(data) {
    const el = document.getElementById("living-note");
    if (!el) return;
    const meta = (data && data.meta) || {};
    const n = Number(meta.livingExcludedCount) || 0;
    el.hidden = !n;
    el.textContent = n ? "\uD83D\uDD12 " + n + " living " + (n === 1 ? "person" : "people") + " excluded for privacy" : "";
    el.title = n
      ? "Living people are never plotted, listed or included in downloads." +
        (meta.rootAnchor
          ? " Only the starting person's own birthplace is shown for them (★)."
          : meta.rootIsLiving ? " The starting person is living, so only their deceased ancestors are shown." : "")
      : "";
  }

  const placeHealth = { filter: "all", open: false };
  const PH_CATEGORY = {
    missing: { label: "Missing place", short: "Missing" },
    unstandardized: { label: "Unstandardized", short: "Unstandardized" },
    ambiguous: { label: "Unlocated / approximate", short: "Unlocated" },
  };
  const PH_EVENT = { birth: "Birth", death: "Death", burial: "Burial" };

  function phData() {
    return (state.data && state.data.placeHealth) || null;
  }

  function renderPlaceHealth() {
    const ph = phData();
    const pill = document.getElementById("ph-pill");
    if (!pill) return;
    if (!ph) {
      pill.hidden = true;
      closePlaceHealth();
      return;
    }
    let counts = ph.counts || {};
    let people = ph.peopleAudited || 0;
    let withIssues = ph.peopleWithIssues || 0;
    if (state.lineSel) {
      // Family-line filter: count only the issues of people in the selected lines.
      const issues = (ph.issues || []).filter(function (i) { return !i.personId || personVisible(i.personId); });
      counts = { total: issues.length };
      issues.forEach(function (i) { counts[i.category] = (counts[i.category] || 0) + 1; });
      withIssues = new Set(issues.map(function (i) { return i.personId; })).size;
      people = ((state.data && state.data.people) || []).filter(function (p) {
        return !p.isRootAnchor && personVisible(p.id);
      }).length;
    }
    pill.hidden = false;
    pill.classList.toggle("is-clean", !counts.total);
    document.getElementById("ph-count").textContent = String(counts.total || 0);
    pill.setAttribute("aria-label", "Place Health: " + (counts.total || 0) + " place issues");
    Array.prototype.forEach.call(document.querySelectorAll("#ph-drawer [data-count]"), function (el) {
      el.textContent = String(counts[el.getAttribute("data-count")] || 0);
    });
    document.getElementById("ph-summary").textContent = counts.total
      ? counts.total + " place issue" + (counts.total === 1 ? "" : "s") + " across " + withIssues +
        " of " + people + " mapped ancestors."
      : "All " + people + " mapped ancestors have complete, locatable places. Nice work!";
    renderPlaceHealthList();
  }

  function renderPlaceHealthList() {
    const ph = phData();
    const list = document.getElementById("ph-list");
    if (!ph || !list) return;
    const issues = (ph.issues || []).filter(function (i) {
      return (placeHealth.filter === "all" || i.category === placeHealth.filter) && (!i.personId || personVisible(i.personId));
    });
    Array.prototype.forEach.call(document.querySelectorAll(".ph-tab"), function (tab) {
      const active = tab.getAttribute("data-filter") === placeHealth.filter;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    if (!issues.length) {
      list.innerHTML = '<p class="ph-empty">' + (placeHealth.filter === "all" ? "No place issues found." : "Nothing in this group.") + "</p>";
      return;
    }
    const groups = placeHealth.filter === "all" ? ["missing", "unstandardized", "ambiguous"] : [placeHealth.filter];
    let html = "";
    groups.forEach(function (cat) {
      const rows = issues.filter(function (i) { return i.category === cat; });
      if (!rows.length) return;
      html += '<h3 class="ph-group ph-cat-' + cat + '">' + escapeHtml(PH_CATEGORY[cat].label) + " <span>" + rows.length + "</span></h3><ul>";
      rows.forEach(function (i) {
        const idx = (ph.issues || []).indexOf(i);
        html +=
          '<li class="ph-item ph-cat-' + cat + '">' +
          '<button type="button" class="ph-person" data-idx="' + idx + '" title="' +
          (i.mapped ? "Show on the map" : i.editUrl ? "Open on FamilySearch" : "Not on the map") + '">' +
          '<span class="ph-name">' + escapeHtml(i.name || "Unknown") + "</span>" +
          (i.lifespan ? ' <span class="ph-life">' + escapeHtml(i.lifespan) + "</span>" : "") +
          "</button>" +
          '<p class="ph-event"><span class="ph-chip">' + escapeHtml(PH_EVENT[i.eventType] || i.eventType) + "</span> " +
          (i.rawPlace ? '<span class="ph-raw">“' + escapeHtml(i.rawPlace) + "”</span>" : '<span class="ph-raw is-empty">no place</span>') +
          "</p>" +
          '<p class="ph-hint">' + escapeHtml(i.hint || "") + "</p>" +
          (i.editUrl
            ? '<a class="ph-fix" href="' + escapeHtml(i.editUrl) + '" target="_blank" rel="noopener noreferrer" ' +
              'title="Opens FamilySearch in a new tab. You make any change there; nothing is edited from here.">Fix on FamilySearch ↗</a>'
            : '<p class="ph-fix-hint">' + escapeHtml(i.fixHint || "Update this place in your genealogy software or tree.") + "</p>") +
          "</li>";
      });
      html += "</ul>";
    });
    list.innerHTML = html;
  }

  function openPlaceHealth() {
    const drawer = document.getElementById("ph-drawer");
    if (!drawer || !phData()) return;
    placeHealth.open = true;
    drawer.hidden = false;
    document.getElementById("ph-pill").setAttribute("aria-expanded", "true");
    document.getElementById("ph-close").focus();
  }

  function closePlaceHealth() {
    const drawer = document.getElementById("ph-drawer");
    if (!drawer) return;
    const wasOpen = placeHealth.open;
    placeHealth.open = false;
    drawer.hidden = true;
    const pill = document.getElementById("ph-pill");
    if (pill) pill.setAttribute("aria-expanded", "false");
    if (wasOpen && pill && !pill.hidden) pill.focus();
  }

  function focusPerson(personId) {
    const items = state.items.burial.concat(state.items.birth).filter(function (item) {
      return item.meta.personId === personId;
    });
    if (!items.length || !map) return false;
    // Show the full time span and every family line so the pin is on the map.
    stopPlayback();
    setRange(yearBounds().min, yearBounds().max);
    if (state.lineSel && !personVisible(personId)) setLineSelection(null);
    updateVisibility();
    const target = items.find(function (item) { return map.hasLayer(item.layer); }) || items[0];
    if (!map.hasLayer(target.layer)) target.layer.addTo(map);
    map.flyTo(target.layer.getLatLng(), Math.max(map.getZoom(), 7), { duration: 0.8 });
    window.setTimeout(function () { target.layer.openPopup(); }, 850);
    return true;
  }

  function bindPlaceHealth() {
    const pill = document.getElementById("ph-pill");
    if (!pill) return;
    pill.addEventListener("click", function () {
      if (placeHealth.open) closePlaceHealth();
      else openPlaceHealth();
    });
    document.getElementById("ph-close").addEventListener("click", closePlaceHealth);
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && placeHealth.open) closePlaceHealth();
    });
    Array.prototype.forEach.call(document.querySelectorAll(".ph-tab"), function (tab) {
      tab.addEventListener("click", function () {
        placeHealth.filter = tab.getAttribute("data-filter") || "all";
        renderPlaceHealthList();
      });
    });
    document.getElementById("ph-list").addEventListener("click", function (event) {
      const btn = event.target.closest(".ph-person");
      if (!btn) return;
      const issue = ((phData() || {}).issues || [])[Number(btn.getAttribute("data-idx"))];
      if (!issue) return;
      if (issue.mapped && focusPerson(issue.personId)) {
        if (window.matchMedia && window.matchMedia("(max-width: 860px)").matches) closePlaceHealth();
        return;
      }
      if (issue.editUrl) window.open(issue.editUrl, "_blank", "noopener");
    });
  }

  function bindLegalLinks() {
    // A downloaded standalone map has no server: point the links at nothing rather than broken file:// paths.
    if (window.location.protocol !== "file:") return;
    Array.prototype.forEach.call(document.querySelectorAll(".legal-links, .inline-link"), function (el) {
      el.hidden = true;
    });
  }

  /* ---------- Poster Studio ($19 printable poster) ---------- */

  const poster = { status: null, open: false, timer: null, seq: 0, titleEdited: false, token: null, lastFocus: null };

  function posterEl(id) {
    return document.getElementById(id);
  }

  function posterAvailable() {
    return panel.api && /^https?:$/.test(window.location.protocol) && !window.__ANCESTRY_MAP_DATA__ && !!state.data;
  }

  function syncPosterButton() {
    const btn = posterEl("poster-btn");
    if (btn) btn.hidden = !posterAvailable();
  }

  function posterOptions() {
    const form = posterEl("poster-form");
    const size = form.querySelector('input[name="poster-size"]:checked');
    const theme = form.querySelector('input[name="poster-theme"]:checked');
    return {
      title: posterEl("poster-title-input").value.trim(),
      subtitle: posterEl("poster-subtitle-input").value,
      size: size ? size.value : "18x24",
      theme: theme ? theme.value : "heirloom",
    };
  }

  function setPosterStatus(text, tone) {
    const el = posterEl("poster-status");
    el.textContent = text || "";
    el.dataset.tone = tone || "";
  }

  async function refreshPosterStatus() {
    try {
      const response = await fetch("/api/poster/status", { cache: "no-store", credentials: "same-origin" });
      if (!response.ok) throw new Error("HTTP " + response.status);
      poster.status = await response.json();
    } catch (err) {
      poster.status = null;
    }
    renderPosterLock();
    return poster.status;
  }

  function renderPosterLock() {
    const st = poster.status || {};
    const entitled = !!st.entitled;
    posterEl("poster-locked").hidden = entitled;
    posterEl("poster-unlocked").hidden = !entitled;
    const unlock = st.unlock || {};
    const code = posterEl("poster-code");
    code.hidden = !unlock.available;
    posterEl("poster-code-input").placeholder = unlock.local && !unlock.code ? "Any code works in local mode" : "Preview code";
    const titleInput = posterEl("poster-title-input");
    if (!poster.titleEdited && st.defaultTitle) titleInput.value = st.defaultTitle;
    const checkout = st.checkout || {};
    const note = posterEl("poster-checkout-note");
    if (!entitled && !checkout.live) {
      note.hidden = false;
      note.textContent = "Secure checkout is opening soon. Your free watermarked preview works now, and nothing will be charged until checkout is live.";
    } else {
      note.hidden = true;
    }
    const sizes = (st.sizes || []).reduce(function (acc, s) { acc[s.id] = s; return acc; }, {});
    const pngBtn = document.querySelector('.poster-dl[data-format="png"]');
    const chosen = sizes[posterOptions().size];
    if (pngBtn && chosen && chosen.pngPixels) {
      pngBtn.title = chosen.pngPixels[0] + " × " + chosen.pngPixels[1] + " px (" + chosen.pngDpi + " DPI)";
    }
  }

  function schedulePosterPreview(delay) {
    if (!poster.open) return;
    clearTimeout(poster.timer);
    poster.timer = setTimeout(renderPosterPreview, delay == null ? 350 : delay);
  }

  async function renderPosterPreview() {
    const box = posterEl("poster-preview");
    const seq = ++poster.seq;
    box.setAttribute("aria-busy", "true");
    box.classList.add("is-loading");
    try {
      const response = await fetch("/api/poster/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(posterOptions()),
      });
      if (!response.ok) {
        const err = await response.json().catch(function () { return {}; });
        throw new Error(err.error || "Preview failed (HTTP " + response.status + ").");
      }
      const text = await response.text();
      if (seq !== poster.seq) return;
      const doc = new DOMParser().parseFromString(text, "image/svg+xml");
      const svg = doc.documentElement;
      if (!svg || svg.nodeName.toLowerCase() !== "svg" || doc.getElementsByTagName("parsererror").length) {
        throw new Error("The preview couldn't be displayed.");
      }
      Array.prototype.forEach.call(svg.querySelectorAll("script, foreignObject"), function (n) { n.remove(); });
      svg.removeAttribute("width");
      svg.removeAttribute("height");
      svg.setAttribute("role", "img");
      svg.setAttribute("aria-label", "Poster preview with watermark");
      box.replaceChildren(document.importNode(svg, true));
      box.dataset.size = posterOptions().size;
      setPosterStatus("", "");
    } catch (err) {
      if (seq !== poster.seq) return;
      box.replaceChildren();
      const p = document.createElement("p");
      p.className = "poster-loading";
      p.textContent = err.message || "Preview failed.";
      box.appendChild(p);
    } finally {
      if (seq === poster.seq) {
        box.setAttribute("aria-busy", "false");
        box.classList.remove("is-loading");
      }
    }
  }

  async function openPosterStudio() {
    const studio = posterEl("poster-studio");
    poster.lastFocus = document.activeElement;
    studio.hidden = false;
    poster.open = true;
    document.body.classList.add("poster-open");
    posterEl("poster-btn").setAttribute("aria-expanded", "true");
    await refreshPosterStatus();
    renderPosterPreview();
    posterEl("poster-title-input").focus();
  }

  function closePosterStudio() {
    posterEl("poster-studio").hidden = true;
    poster.open = false;
    document.body.classList.remove("poster-open");
    posterEl("poster-btn").setAttribute("aria-expanded", "false");
    if (poster.lastFocus && poster.lastFocus.focus) poster.lastFocus.focus();
  }

  function posterDataChanged() {
    syncPosterButton();
    poster.titleEdited = false;
    poster.token = null;
    if (poster.open) refreshPosterStatus().then(function () { schedulePosterPreview(0); });
  }

  async function startPosterCheckout() {
    const btn = posterEl("poster-unlock");
    btn.disabled = true;
    setPosterStatus("Opening checkout…", "running");
    try {
      const result = await postJson("/api/poster/checkout", posterOptions());
      const data = result.data || {};
      if (data.url && /^https:\/\//.test(data.url)) {
        window.location.href = data.url;
        return;
      }
      if (data.status === "already_unlocked") {
        await refreshPosterStatus();
        setPosterStatus("This map is already unlocked.", "ok");
        return;
      }
      setPosterStatus(data.message || data.error || "Checkout is opening soon.", data.ok === false && data.status !== "coming_soon" ? "error" : "note");
    } catch (err) {
      setPosterStatus("Couldn't start checkout. Please try again.", "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function applyPosterCode(event) {
    event.preventDefault();
    const input = posterEl("poster-code-input");
    const result = await postJson("/api/poster/unlock", { code: input.value.trim() });
    if (result.ok && result.data.entitled) {
      poster.token = result.data.token || null;
      input.value = "";
      await refreshPosterStatus();
      setPosterStatus("Unlocked. Choose a format to download your full-resolution poster.", "ok");
    } else {
      setPosterStatus((result.data && result.data.error) || "That code didn't work.", "error");
    }
  }

  function filenameFrom(disposition, fallback) {
    const m = /filename="([^"]+)"/.exec(disposition || "");
    return m ? m[1] : fallback;
  }

  async function downloadPoster(format, button) {
    const labels = { pdf: "print PDF", png: "high-res PNG", svg: "SVG" };
    button.disabled = true;
    setPosterStatus("Rendering your " + labels[format] + "… this can take a few seconds.", "running");
    try {
      const body = Object.assign(posterOptions(), { format: format });
      if (poster.token) body.token = poster.token;
      const response = await fetch("/api/poster/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(body),
      });
      if (response.status === 402) {
        poster.token = null;
        await refreshPosterStatus();
        setPosterStatus("Unlock the full-resolution poster to download it.", "error");
        return;
      }
      if (!response.ok) {
        const err = await response.json().catch(function () { return {}; });
        throw new Error(err.error || "Download failed (HTTP " + response.status + ").");
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filenameFrom(response.headers.get("Content-Disposition"), "lineage-compass-poster." + format);
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 4000);
      setPosterStatus("Downloaded " + a.download + ".", "ok");
    } catch (err) {
      setPosterStatus(err.message || "Download failed.", "error");
    } finally {
      button.disabled = false;
    }
  }

  function handlePosterRedirect() {
    const params = new URLSearchParams(window.location.search);
    const flag = params.get("poster");
    if (!flag) return;
    params.delete("poster");
    const qs = params.toString();
    window.history.replaceState(null, "", window.location.pathname + (qs ? "?" + qs : "") + window.location.hash);
    if (!posterAvailable()) return;
    openPosterStudio().then(function () {
      if (flag === "unlocked") setPosterStatus("Payment confirmed. Your full-resolution poster is unlocked.", "ok");
      else if (flag === "cancelled") setPosterStatus("Checkout was cancelled. Nothing was charged.", "note");
      else setPosterStatus("We couldn't confirm that payment yet. If you were charged, contact support@lineagecompass.com.", "error");
    });
  }

  function bindPoster() {
    const btn = posterEl("poster-btn");
    if (!btn) return;
    btn.addEventListener("click", openPosterStudio);
    posterEl("poster-close").addEventListener("click", closePosterStudio);
    posterEl("poster-studio").addEventListener("click", function (event) {
      if (event.target && event.target.dataset && event.target.dataset.close) closePosterStudio();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && poster.open) closePosterStudio();
    });
    const form = posterEl("poster-form");
    form.addEventListener("submit", function (event) { event.preventDefault(); schedulePosterPreview(0); });
    form.addEventListener("input", function (event) {
      if (event.target && event.target.id === "poster-title-input") poster.titleEdited = true;
      const isText = event.target && event.target.type === "text";
      schedulePosterPreview(isText ? 450 : 0);
      renderPosterLock();
    });
    posterEl("poster-unlock").addEventListener("click", startPosterCheckout);
    posterEl("poster-code-form").addEventListener("submit", applyPosterCode);
    Array.prototype.forEach.call(document.querySelectorAll(".poster-dl"), function (b) {
      b.addEventListener("click", function () { downloadPoster(b.dataset.format, b); });
    });
  }

  /* ---------- Data loading / rendering ---------- */

  function applyData(data) {
    stopPlayback();
    state.data = data;
    showExampleBanner(!!data.isExampleData);
    if (!map) initMap();
    clearMapItems();
    renderMapItems();
    state.lineSel = null;
    configureTimeline();
    buildLegend();
    renderLineFilter();
    updateVisibility();
    syncPanelFromData(data);
    renderLivingNote(data);
    renderPlaceHealth();
    renderMapSummary(data);
    syncToggleLabel();
    posterDataChanged();
    map.invalidateSize();
  }

  async function loadInitialData() {
    if (window.__ANCESTRY_MAP_DATA__) return window.__ANCESTRY_MAP_DATA__; // standalone HTML
    return fetchMapData();
  }

  async function init() {
    let data;
    try {
      const results = await Promise.all([loadInitialData(), loadClientConfig()]);
      data = results[0];
    } catch (err) {
      showFatal(
        "Could not load ancestry map data. Run python3 scripts/serve_map.py (or serve the web/ folder) and build a map first, or open ancestry_map_standalone.html."
      );
      console.error(err);
      return;
    }

    bindControls();
    bindStartPanel();
    bindAuth();
    bindPlaceHealth();
    bindPoster();
    bindLegalLinks();
    applyData(data);

    const status = await detectApi();
    syncExtra();
    // The map is loaded: tuck the Controls panel away (a floating pill reopens it) so the whole
    // map, including the western US, is visible. Stay open only while a build is in progress.
    if (!(status && status.state === "running")) setPanelCollapsed(true, true);
    await refreshAuth();
    handleAuthRedirect();
    syncPosterButton();
    handlePosterRedirect();
    if (status && status.gedcom) restoreGedcom();
    if (status && status.state === "running") {
      setPanelCollapsed(false, false);
      setBuilding(true);
      setPanelStatus(status.message || "Build in progress…", "running");
      pollBuild();
    } else if (!panel.api) {
      setPanelStatus("Offline view. Run serve_map.py to build new maps.", "note");
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
