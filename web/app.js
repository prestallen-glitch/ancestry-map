/* Ancestry Map — reverse-chronological Leaflet visualization. */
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
    year: null,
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

  function sliderYear() {
    const slider = document.getElementById("year-slider");
    const { min, max } = yearBounds();
    const span = Math.max(max - min, 1);
    const offset = Number(slider.value) || 0;
    return max - offset;
  }

  function setSliderFromYear(year) {
    const slider = document.getElementById("year-slider");
    const { min, max } = yearBounds();
    const span = Math.max(max - min, 1);
    const clamped = Math.min(max, Math.max(min, year));
    slider.value = String(max - clamped);
    slider.setAttribute("aria-valuenow", slider.value);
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

  function eventYear(event, fallback) {
    if (event && event.year != null && Number.isFinite(event.year)) return event.year;
    return fallback;
  }

  function markerVisible(marker, year) {
    const reveal = eventYear(marker, yearBounds().max);
    return year <= reveal;
  }

  function interpolatePoint(from, to, t) {
    return [from[0] + (to[0] - from[0]) * t, from[1] + (to[1] - from[1]) * t];
  }

  function lineSegment(edge, year) {
    const { max } = yearBounds();
    const fromYear = eventYear(edge.from, max);
    const toYear = eventYear(edge.to, fromYear);
    if (year > fromYear) return null;
    const start = [edge.from.lat, edge.from.lon];
    const end = [edge.to.lat, edge.to.lon];
    if (start[0] === end[0] && start[1] === end[1]) return null;
    if (year <= toYear || fromYear === toYear) return [start, end];
    const t = (fromYear - year) / (fromYear - toYear);
    return [start, interpolatePoint(start, end, Math.min(1, Math.max(0, t)))];
  }

  function setOnMap(layer, visible) {
    if (!layer || !map) return;
    const onMap = map.hasLayer(layer);
    if (visible && !onMap) layer.addTo(map);
    if (!visible && onMap) map.removeLayer(layer);
  }

  function updateVisibility(year) {
    state.year = year;
    let ancestors = 0;
    let connections = 0;
    const seenPeople = new Set();

    state.items.burial.forEach(function (item) {
      const show = state.layersEnabled.burial && markerVisible(item.meta, year);
      setOnMap(item.layer, show);
      if (show) seenPeople.add(item.meta.personId);
    });

    state.items.birth.forEach(function (item) {
      const show = state.layersEnabled.birth && markerVisible(item.meta, year);
      setOnMap(item.layer, show);
      if (show) seenPeople.add(item.meta.personId);
    });

    state.items.life.forEach(function (item) {
      const segment = lineSegment(item.meta, year);
      const show = state.layersEnabled.life && !!segment;
      if (show) {
        item.layer.setLatLngs(segment);
        connections += 1;
        if (item.meta.personId) seenPeople.add(item.meta.personId);
      }
      setOnMap(item.layer, show);
    });

    state.items.lineage.forEach(function (item) {
      const segment = lineSegment(item.meta, year);
      const show = state.layersEnabled.lineage && !!segment;
      if (show) {
        item.layer.setLatLngs(segment);
        connections += 1;
        if (item.meta.childId) seenPeople.add(item.meta.childId);
        if (item.meta.parentId) seenPeople.add(item.meta.parentId);
      }
      setOnMap(item.layer, show);
    });

    ancestors = seenPeople.size;
    document.getElementById("current-year").textContent = String(Math.round(year));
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

    // OpenStreetMap's tile servers reject requests with no Referer, which is what a
    // file:// page sends - use Esri's keyless street basemap when opened as a local file.
    if (window.location.protocol === "file:") {
      L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}", {
        attribution: "Tiles &copy; Esri &mdash; Esri, DeLorme, NAVTEQ, OpenStreetMap contributors",
        maxZoom: 18,
      }).addTo(map);
    } else {
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution:
          '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        maxZoom: 19,
      }).addTo(map);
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
        icon: marker.kind === "burial" ? burialIcon(color) : birthIcon(color),
        zIndexOffset: marker.kind === "burial" ? 400 : 200,
        keyboard: true,
        title: (marker.name || "Ancestor") + " — " + (marker.kind === "burial" ? "burial" : "birth"),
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
        : (edge.childName || "Child") + " → " + (edge.parentName || "Parent");
      layer.bindPopup(escapeHtml(title));
      state.items[isLife ? "life" : "lineage"].push({ layer: layer, meta: edge });
      allPoints.push([edge.from.lat, edge.from.lon], [edge.to.lat, edge.to.lon]);
    });

    if (allPoints.length) {
      map.fitBounds(L.latLngBounds(allPoints), { paddingTopLeft: [60, 90], paddingBottomRight: [290, 150], maxZoom: 6 });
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
    list.innerHTML = keys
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
    const slider = document.getElementById("year-slider");
    const { min, max } = yearBounds();
    slider.min = "0";
    slider.max = String(Math.max(max - min, 1));
    slider.step = "1";
    slider.setAttribute("aria-valuemin", "0");
    slider.setAttribute("aria-valuemax", slider.max);
    document.getElementById("label-recent").textContent = String(max);
    document.getElementById("label-past").textContent = String(min);
    setSliderFromYear(max);
  }

  function bindControls() {
    const slider = document.getElementById("year-slider");

    slider.addEventListener("input", function () {
      stopPlayback();
      updateVisibility(sliderYear());
    });

    const playBtn = document.getElementById("btn-play");
    playBtn.addEventListener("click", function () {
      if (state.playing) stopPlayback();
      else startPlayback();
    });

    document.getElementById("btn-reset").addEventListener("click", function () {
      stopPlayback();
      setSliderFromYear(yearBounds().max);
      updateVisibility(sliderYear());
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
        updateVisibility(state.year);
      });
    });

    document.getElementById("fit-visible").addEventListener("click", fitVisible);

    document.addEventListener("keydown", function (event) {
      if (event.target && /^(INPUT|SELECT|TEXTAREA)$/.test(event.target.tagName)) return;
      if (event.code === "Space") {
        event.preventDefault();
        if (state.playing) stopPlayback();
        else startPlayback();
      } else if (event.code === "ArrowRight") {
        event.preventDefault();
        stopPlayback();
        setSliderFromYear(state.year - (event.shiftKey ? 10 : 1));
        updateVisibility(sliderYear());
      } else if (event.code === "ArrowLeft") {
        event.preventDefault();
        stopPlayback();
        setSliderFromYear(state.year + (event.shiftKey ? 10 : 1));
        updateVisibility(sliderYear());
      }
    });
  }

  function fitVisible() {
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
      map.fitBounds(L.latLngBounds(points), { paddingTopLeft: [60, 90], paddingBottomRight: [290, 150], maxZoom: 8 });
    }
  }

  function startPlayback() {
    const { min } = yearBounds();
    if (state.year <= min) {
      setSliderFromYear(yearBounds().max);
      updateVisibility(sliderYear());
    }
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
    const btn = document.getElementById("btn-play");
    btn.textContent = "Play";
    btn.setAttribute("aria-pressed", "false");
  }

  function tick(ts) {
    if (!state.playing) return;
    if (!state.lastTs) state.lastTs = ts;
    const elapsed = (ts - state.lastTs) / 1000;
    state.lastTs = ts;
    const rate = SPEED_YEARS_PER_SEC[state.speed] || SPEED_YEARS_PER_SEC[1];
    const next = state.year - rate * elapsed;
    const { min } = yearBounds();
    if (next <= min) {
      setSliderFromYear(min);
      updateVisibility(min);
      stopPlayback();
      return;
    }
    setSliderFromYear(next);
    updateVisibility(sliderYear());
    requestAnimationFrame(tick);
  }

  function showExampleBanner(isExample) {
    const banner = document.getElementById("example-banner");
    banner.textContent = isHosted()
      ? "Sample family shown. Connect FamilySearch or upload a GEDCOM file to map your own ancestors."
      : "Example data shown. Load your FamilySearch GEDCOM to see your own family tree.";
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

  function setPanelStatus(text, kind) {
    const el = panelEl("start-status");
    el.textContent = text || "";
    el.className = "start-status" + (kind ? " is-" + kind : "");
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
      document.querySelectorAll(".quick-pick, #acct-map-mine, #gedcom-root-go, #sample-btn"),
      function (btn) {
        btn.disabled = on;
      }
    );
    panelEl("gedcom-drop").classList.toggle("is-disabled", on);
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
          panelEl("start-panel").classList.add("is-collapsed");
          panelEl("start-toggle").setAttribute("aria-expanded", "false");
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
        body: JSON.stringify({ ids: ids, generations: generations, refresh: panelEl("start-refresh").checked }),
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
    panelEl("start-generations").addEventListener("change", function () {
      panel.genTouched = true;
    });
    panelEl("sample-btn").addEventListener("click", async function () {
      const result = await postJson("/api/sample", {});
      if (!result.ok) {
        setPanelStatus(result.data.error || "Could not load the sample map.", "error");
        return;
      }
      await reloadMapData();
      setPanelStatus("Showing the sample family.", "note");
    });
    panelEl("start-toggle").addEventListener("click", function () {
      const collapsed = panelEl("start-panel").classList.toggle("is-collapsed");
      panelEl("start-toggle").setAttribute("aria-expanded", collapsed ? "false" : "true");
    });
    if (window.matchMedia && window.matchMedia("(max-width: 860px)").matches) {
      panelEl("start-panel").classList.add("is-collapsed");
      panelEl("start-toggle").setAttribute("aria-expanded", "false");
    }
  }


  /* ---------- GEDCOM upload (works without any sign-in) ---------- */

  const gedcom = { candidates: [], rootId: null };

  function lifespan(c) {
    if (!c.birthYear && !c.deathYear) return "";
    return " (" + (c.birthYear || "?") + "–" + (c.deathYear || "") + ")";
  }

  function renderCandidates(candidates, rootId) {
    gedcom.candidates = candidates || [];
    gedcom.rootId = rootId || null;
    const select = panelEl("gedcom-root-select");
    select.innerHTML = "";
    gedcom.candidates.forEach(function (c) {
      const opt = document.createElement("option");
      opt.value = c.id;
      opt.textContent = (c.name || c.id) + lifespan(c) + (c.hasParents ? "" : " · no parents in file");
      if (c.id === rootId) opt.selected = true;
      select.appendChild(opt);
    });
    if (rootId && !gedcom.candidates.some(function (c) { return c.id === rootId; })) {
      const opt = document.createElement("option");
      opt.value = rootId;
      opt.textContent = rootId;
      opt.selected = true;
      select.insertBefore(opt, select.firstChild);
    }
    panelEl("gedcom-root").hidden = gedcom.candidates.length < 2;
  }

  async function uploadGedcom(file) {
    if (!file) return;
    const maxMb = (auth.status && auth.status.maxUploadMb) || 10;
    if (!/\.(ged|gedcom)$/i.test(file.name)) {
      setPanelStatus("Please choose a GEDCOM file (ending in .ged).", "error");
      return;
    }
    if (file.size > maxMb * 1024 * 1024) {
      setPanelStatus("That file is larger than " + maxMb + " MB. Try exporting fewer people.", "error");
      return;
    }
    if (!panel.api) {
      setPanelStatus(offlineNote(), "note");
      return;
    }
    setBuilding(true);
    setPanelStatus("Uploading " + file.name + "…", "running");
    try {
      const generations = Number(panelEl("start-generations").value) || 6;
      const response = await fetch("/api/upload-gedcom?generations=" + encodeURIComponent(generations), {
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
      renderCandidates(result.candidates, result.rootId);
      let note = "Found " + result.totalPeople + " people. Mapping " + result.personCount + " ancestors of " + (result.rootName || "the starting person");
      if (result.truncatedToMaxPeople) note += " (limited to " + result.truncatedToMaxPeople + ")";
      setPanelStatus(note + "…", "running");
      pollBuild();
    } catch (err) {
      setPanelStatus("Upload failed: " + err.message, "error");
      setBuilding(false);
    }
  }

  async function remapGedcom() {
    const rootId = panelEl("gedcom-root-select").value;
    if (!rootId) return;
    setBuilding(true);
    setPanelStatus("Re-mapping from the selected person…", "running");
    const result = await postJson("/api/gedcom/root", {
      rootId: rootId,
      generations: Number(panelEl("start-generations").value) || 6,
    });
    if (!result.ok) {
      setPanelStatus(result.data.error || "Could not re-map.", "error");
      setBuilding(false);
      return;
    }
    gedcom.rootId = result.data.rootId;
    pollBuild();
  }

  async function restoreGedcom() {
    try {
      const response = await fetch("/api/gedcom", { cache: "no-store", credentials: "same-origin" });
      if (!response.ok) return;
      const g = await response.json();
      renderCandidates(g.candidates, g.rootId);
    } catch (err) {
      /* nothing uploaded */
    }
  }

  function bindGedcom() {
    const drop = panelEl("gedcom-drop");
    const input = panelEl("gedcom-file");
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
    ["dragenter", "dragover"].forEach(function (type) {
      drop.addEventListener(type, function (event) {
        event.preventDefault();
        drop.classList.add("is-over");
      });
    });
    ["dragleave", "drop"].forEach(function (type) {
      drop.addEventListener(type, function (event) {
        event.preventDefault();
        drop.classList.remove("is-over");
      });
    });
    drop.addEventListener("drop", function (event) {
      const files = event.dataTransfer && event.dataTransfer.files;
      if (files && files.length) uploadGedcom(files[0]);
    });
    // Dropping a file anywhere else shouldn't navigate away from the map.
    window.addEventListener("dragover", function (event) { event.preventDefault(); });
    window.addEventListener("drop", function (event) { event.preventDefault(); });
    panelEl("gedcom-root-go").addEventListener("click", remapGedcom);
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
    panelEl("hosted-intro").hidden = !hosted || signedIn;
    // Preston's grandparents are personal shortcuts: local app only.
    panelEl("quick-picks-wrap").hidden = hosted;
    // Hosted: building by ID needs a FamilySearch sign-in; GEDCOM upload never does.
    panelEl("start-form").hidden = hosted && !signedIn;
    panelEl("start-refresh").parentNode.hidden = hosted;
    panelEl("gedcom").hidden = !panel.api;
    panelEl("gedcom-or").textContent = hosted && !signedIn && !(status && status.configured) ? "Upload" : "Or upload";
    if (status && status.maxUploadMb) panelEl("gedcom-max").textContent = String(status.maxUploadMb);
    panelEl("start-extra").hidden = !panel.api;
    panelEl("sample-btn").hidden = !hosted;
    panelEl("gedcom-help").textContent = hosted
      ? "Export one from FamilySearch, Ancestry, MyHeritage, RootsMagic, Gramps and similar apps. The file is only used to draw your map. It is never shared and is deleted when you sign out or leave for a few hours."
      : "Export one from FamilySearch, Ancestry, MyHeritage, RootsMagic, Gramps and similar apps. The map replaces the one shown here (web/data/ancestry_map_data.json) on this computer.";
    if (hosted && state.data && state.data.isExampleData && !panel.genTouched) {
      panelEl("start-generations").value = "6"; // sensible first map for newcomers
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
    box.hidden = false;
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
      const soon = status.hostedMode && !status.configured;
      connect.hidden = soon;
      connect.disabled = !status.configured;
      panelEl("acct-soon").hidden = !soon;
      panelEl("acct-setup").hidden = !!status.hostedMode;
      panelEl("acct-hint").textContent = soon
        ? ""
        : status.configured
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
        renderCandidates([], null);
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

  /* ---------- Data loading / rendering ---------- */

  function applyData(data) {
    stopPlayback();
    state.data = data;
    showExampleBanner(!!data.isExampleData);
    if (!map) initMap();
    clearMapItems();
    renderMapItems();
    configureTimeline();
    buildLegend();
    updateVisibility(sliderYear());
    startAtLatestEvent();
    syncPanelFromData(data);
    map.invalidateSize();
  }

  // If nothing has happened yet at the "present" end of the timeline (e.g. the newest
  // event is years ago), start at the most recent event so first-time visitors see pins.
  function startAtLatestEvent() {
    const markers = (state.data && state.data.markers) || [];
    const { max } = yearBounds();
    const years = markers
      .map(function (m) { return m.year; })
      .filter(function (y) { return y != null && Number.isFinite(y); });
    if (!years.length || markers.some(function (m) { return markerVisible(m, max); })) return;
    setSliderFromYear(Math.min(max, Math.max.apply(null, years)));
    updateVisibility(sliderYear());
  }

  async function loadInitialData() {
    if (window.__ANCESTRY_MAP_DATA__) return window.__ANCESTRY_MAP_DATA__; // standalone HTML
    return fetchMapData();
  }

  async function init() {
    let data;
    try {
      data = await loadInitialData();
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
    applyData(data);

    const status = await detectApi();
    await refreshAuth();
    handleAuthRedirect();
    if (status && status.gedcom) restoreGedcom();
    if (status && status.state === "running") {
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
