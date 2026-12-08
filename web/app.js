/* Brand: a Leaflet map of where your ancestors were born, unfolding backward in time from you. */
(function () {
  "use strict";

  // A frozen, read-only snapshot (build_ancestry_map.render_standalone(read_only=True)) sets this flag and
  // ships without the upload/controls/poster/Place Health markup; the sections between the
  // "@ro-skip" markers below are stripped from its copy of this file.
  const READ_ONLY = !!window.__LC_READ_ONLY__;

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

  // Curved arcs are coloured by family line: warm amber = paternal (father's side), cool blue =
  // maternal (mother's side). Orange vs. blue stays distinguishable for the common colour-vision
  // deficiencies and reads clearly on the light basemap.
  const LINE_COLORS = { paternal: "#d97706", maternal: "#0284c7" };
  const NEUTRAL_LINE = "#8a7f72";

  const ARC_STEPS = 22; // interpolated points per arc
  const ARC_LIFT = 0.085; // arc height as a fraction of its length

  const SPEED_YEARS_PER_SEC = {
    0.5: 8,
    1: 16,
    2: 32,
    4: 64,
  };

  const state = {
    data: null,
    // The single timeline slider runs BACKWARD in time: far left = the latest year (just you),
    // far right = the earliest birth year (every ancestor). `cutoff` is the year T: a birthplace
    // shows when its year >= T.
    cutoff: null,
    playing: false,
    speed: 1,
    lastTs: 0,
    showLines: true,
    // Focus mode: {id, cone: Set of the selected ancestor + everyone above them, side: Map id ->
    // "paternal"/"maternal" relative to the selected ancestor}. null = the full tree.
    focus: null,
    // Filters: gens = Set of generation numbers to show (null = every generation);
    // side = "all" | "paternal" | "maternal" (the starting person's star always stays).
    filters: { gens: null, side: "all" },
    byId: new Map(),
    edgesByChild: new Map(),
    items: {
      birth: [],
      lineage: [],
    },
  };

  let map;
  let baseLayer = null;
  let tileConfig = null;

  // Anonymous funnel events (web/landing.js). A no-op in frozen views and standalone files.
  function lcTrack(name, extra) {
    try { if (typeof window.lcTrack === "function") window.lcTrack(name, extra); } catch (err) { /* never break the map */ }
  }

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

  // The UI counts ancestor generations above the starting person (Gen 0 = you); the API's
  // `generations` counts levels including you, so it is always one more.
  function ordinal(n) {
    const v = n % 100;
    const s = ["th", "st", "nd", "rd"];
    return n + (s[(v - 20) % 10] || s[v] || s[0]);
  }

  function ancestorGensLabel(levels) {
    const n = Math.max(0, Number(levels) - 1);
    const to = n === 1 ? "parents" : n === 2 ? "grandparents" : n === 3 ? "great-grandparents"
      : ordinal(n - 2) + " great-grandparents";
    return n + " ancestor gen" + (n === 1 ? "" : "s") + " (to " + to + ")";
  }

  function yearBounds() {
    const bounds = (state.data && state.data.yearBounds) || {};
    const min = Number.isFinite(bounds.min) ? bounds.min : 1800;
    const max = Number.isFinite(bounds.max) ? bounds.max : new Date().getFullYear();
    return { min: min, max: max };
  }

  // Full timeline = the cutoff has reached the earliest year (slider at the far right).
  function isFullSpan() {
    const { min } = yearBounds();
    return state.cutoff <= min;
  }

  function sliderSpan() {
    const { min, max } = yearBounds();
    return Math.max(max - min, 1);
  }

  // Slider value 0 = latest year (left), value span = earliest year (right).
  function setCutoff(year) {
    const { min, max } = yearBounds();
    state.cutoff = Math.min(max, Math.max(min, Number(year)));
    const slider = document.getElementById("year-slider");
    if (slider) {
      const value = Math.round(max - state.cutoff);
      slider.value = String(value);
      slider.setAttribute("aria-valuenow", slider.value);
      slider.setAttribute("aria-valuetext", "Showing " + max + " back to " + Math.round(state.cutoff));
      slider.style.setProperty("--fill", ((value / sliderSpan()) * 100).toFixed(3) + "%");
    }
    renderRangeReadout();
  }

  function cutoffFromSlider(value) {
    const { max } = yearBounds();
    return max - Number(value);
  }

  function renderRangeReadout() {
    const { max } = yearBounds();
    const t = Math.round(state.cutoff);
    const el = document.getElementById("current-year");
    if (el) {
      el.textContent = max + " \u2192 " + t;
      el.setAttribute("aria-label", "Showing " + t + " to " + max);
    }
    const hint = document.getElementById("year-hint");
    if (hint) hint.textContent = isFullSpan() ? "Full timeline" : t >= max ? "Just you" : "Drag or press Play";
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

  /* ---------- Ancestor card (town list, full birth & death info) ---------- */

  function lifeYears(p) {
    const b = p && (p.birth_year != null ? p.birth_year : p.birth && p.birth.year);
    const d = p && (p.death_year != null ? p.death_year : p.death && p.death.year);
    if (p && (p.is_living || p.living)) return b != null ? "b. " + b : "Living";
    if (b == null && d == null) return "";
    return (b != null ? b : "?") + "\u2013" + (d != null ? d : "?");
  }

  function eventLine(date, year, place) {
    const when = date ? String(date) + (year != null && String(date).indexOf(String(year)) < 0 ? " (" + year + ")" : "") : year != null ? String(year) : "";
    return { when: when, where: place || "" };
  }

  function personFields(p, marker) {
    const birth = p.birth || {};
    const death = p.death || {};
    return {
      birth: eventLine(p.birth_date !== undefined ? p.birth_date : birth.date,
                       p.birth_year !== undefined ? p.birth_year : (birth.year != null ? birth.year : marker && marker.year),
                       p.birth_place !== undefined ? p.birth_place : (birth.place || (marker && marker.place))),
      death: eventLine(p.death_date !== undefined ? p.death_date : death.date,
                       p.death_year !== undefined ? p.death_year : death.year,
                       p.death_place !== undefined ? p.death_place : death.place),
    };
  }

  function relationshipOf(p, marker) {
    return (p && p.relationship) || (marker && marker.relationship) ||
      generationLabel(p && p.generation != null ? p.generation : marker && marker.generation, (p && p.generationLabel) || (marker && marker.generationLabel));
  }

  function eventRow(label, ev, missing) {
    const parts = [];
    if (ev.when) parts.push('<span class="pc-when">' + escapeHtml(ev.when) + "</span>");
    // Date and place sit side by side ("12 MAR 1945 \u00b7 Salt Lake City, Utah"); long places wrap.
    if (ev.when && ev.where) parts.push('<span class="pc-sep" aria-hidden="true"> \u00b7 </span>');
    if (ev.where) parts.push('<span class="pc-where">' + escapeHtml(ev.where) + "</span>");
    return "<dt>" + label + "</dt><dd>" + (parts.length ? parts.join("") : '<span class="pc-missing">' + escapeHtml(missing) + "</span>") + "</dd>";
  }

  function personCardHtml(id, opts) {
    const p = state.byId.get(id) || {};
    const marker = markerFor(id) || {};
    if ((p.isRootAnchor || marker.anchor) && (p.name === "You" || !p.name)) {
      // Public maps keep a living starting person anonymous: birthplace only.
      return '<div class="pc-head"><h3>\u2605 You</h3><p class="pc-rel">Starting person \u00b7 birthplace</p></div><dl class="pc-events">' +
        eventRow("Born", eventLine(null, marker.year != null ? marker.year : p.birth && p.birth.year, marker.place || (p.birth && p.birth.place)), "Not recorded") +
        '</dl><p class="pc-note">Only your own birthplace is shown. Living relatives always stay private.</p>';
    }
    const f = personFields(p, marker);
    const living = !!(p.is_living || p.living);
    const span = lifeYears(p);
    let html = "";
    if (opts && opts.backTo) {
      // The town list is tucked away while one person is open; this pill slides it back out.
      html += '<button type="button" class="pc-back pc-townpill" data-town="' + escapeHtml(opts.backTo) + '" title="Back to ' + escapeHtml(opts.backLabel || "the town") + '">\u2190 Town list' +
        (opts.backCount ? " (" + opts.backCount + ")" : "") + "</button>";
    }
    html += '<div class="pc-head"><h3>' + (p.isRootAnchor ? "\u2605 " : "") + escapeHtml(p.name || marker.name || "Unknown") + "</h3>" +
      '<p class="pc-rel">' + escapeHtml(relationshipOf(p, marker) || "Ancestor") + (span ? " \u00b7 " + escapeHtml(span) : "") + "</p></div>" +
      '<dl class="pc-events">' + eventRow("Born", f.birth, "Not recorded") +
      (living ? "<dt>Died</dt><dd><span class=\"pc-missing\">Living</span></dd>" : eventRow("Died", f.death, "Not recorded")) + "</dl>";
    if (typeof fsLinkHtml === "function") html += fsLinkHtml(p);
    if (READ_ONLY && miMissingFor(id).length) {
      html += '<button type="button" class="pc-mi" data-id="' + escapeHtml(id) + '">\u270E Add missing ' +
        escapeHtml(miMissingFor(id).map(function (k) { return MI_LABELS[k]; }).join(", ")) + "</button>";
    }
    if (living) html += '<p class="pc-note">\uD83D\uDD12 Living relative: shown only to you in this private session.</p>';
    if (state.focus && state.focus.id === id) {
      const n = state.focus.cone.size - 1;
      html += '<p class="pc-focus">Highlighting ' + (n ? n + " ancestor" + (n === 1 ? "" : "s") + " of this person: " +
        '<i class="sw sw-pat"></i>father\u2019s side \u00b7 <i class="sw sw-mat"></i>mother\u2019s side' : "this person (no ancestors recorded above them)") + "</p>";
    }
    return html;
  }

  function townCardHtml(item) {
    const list = item.visible.slice().sort(function (a, b) {
      const ga = a.generation == null ? 99 : a.generation, gb = b.generation == null ? 99 : b.generation;
      if (ga !== gb) return ga - gb;
      return (a.year == null ? 9999 : a.year) - (b.year == null ? 9999 : b.year);
    });
    const place = item.members[0].place || "This town";
    return '<div class="pc-head"><h3>' + escapeHtml(shortPlace(place)) + "</h3>" +
      '<p class="pc-rel">' + list.length + " ancestors born here \u00b7 tap one</p></div>" +
      '<ul class="pc-list">' + list.map(function (m) {
        const p = state.byId.get(m.personId) || {};
        const span = lifeYears(p) || (m.year != null ? String(m.year) : "");
        return '<li><button type="button" class="pc-pick" data-id="' + escapeHtml(m.personId) + '">' +
          '<i class="pc-dot" style="background:' + generationColor(m.generation) + '"></i>' +
          '<span class="pc-name">' + escapeHtml(p.name || m.name || "Unknown") + "</span>" +
          '<span class="pc-meta">' + escapeHtml([span, relationshipOf(p, m)].filter(Boolean).join(" \u00b7 ")) + "</span></button></li>";
      }).join("") + "</ul>";
  }

  function shortPlace(place) {
    const parts = String(place || "").split(",").map(function (x) { return x.trim(); }).filter(Boolean);
    return parts.slice(0, 2).join(", ") || "Town";
  }

  function markerFor(id) {
    const markers = (state.data && state.data.markers) || [];
    for (let i = 0; i < markers.length; i += 1) {
      if (markers[i].personId === id) return markers[i];
    }
    return null;
  }

  function escapeHtml(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function birthIcon(color, extra) {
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
      className: "marker-icon" + (extra ? " " + extra : ""),
      html: svg,
      iconSize: [18, 18],
      iconAnchor: [9, 9],
      popupAnchor: [0, -10],
    });
  }

  // Several visible ancestors born in the same town: one slightly larger pin with a count badge.
  function townIcon(count, color, extra) {
    const label = count > 99 ? "99+" : String(count);
    return L.divIcon({
      className: "marker-icon marker-town" + (extra ? " " + extra : ""),
      html: '<span class="town-dot" style="--pin:' + color + '"><b>' + label + "</b></span>",
      iconSize: [26, 26],
      iconAnchor: [13, 13],
      popupAnchor: [0, -14],
    });
  }

  function anchorIcon(extra) {
    const svg =
      '<svg width="30" height="30" viewBox="0 0 30 30" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<circle cx="15" cy="15" r="13" fill="#1a1714" stroke="#d4b26a" stroke-width="1.6"/>' +
      '<path d="M15 4.8l2.6 6.6 7 .4-5.4 4.5 1.8 6.9L15 19.3l-6 3.9 1.8-6.9-5.4-4.5 7-.4z" fill="#d4b26a" stroke="#f3ead8" stroke-width="0.8" stroke-linejoin="round"/>' +
      "</svg>";
    return L.divIcon({
      className: "marker-icon marker-anchor" + (extra ? " " + extra : ""),
      html: svg,
      iconSize: [30, 30],
      iconAnchor: [15, 15],
      popupAnchor: [0, -14],
    });
  }

  function markerYear(marker) {
    return marker && marker.year != null && Number.isFinite(marker.year) ? marker.year : null;
  }

  // A birthplace shows once the cutoff has reached its year (year >= T). The starting person's
  // star is always visible; undated pins appear only when the full timeline is showing.
  function markerVisible(marker) {
    if (!filterPass(marker)) return false;
    if (marker && marker.anchor) return true;
    const y = markerYear(marker);
    if (y == null) return isFullSpan();
    return y >= state.cutoff;
  }

  /* ---------- Filters: generations (multi-select) and father's / mother's side ---------- */

  function markerGeneration(marker) {
    if (marker && marker.anchor) return 0;
    return marker && Number.isFinite(marker.generation) ? marker.generation : 0;
  }

  function markerLine(marker) {
    if (marker && marker.line) return marker.line;
    const p = marker && state.byId.get(marker.personId);
    return (p && (p.line || p.side)) || null;
  }

  function filterPass(marker) {
    const f = state.filters;
    if (!f || !marker) return true;
    const gen = markerGeneration(marker);
    if (f.gens && !f.gens.has(gen)) return false;
    if (f.side !== "all" && !marker.anchor && gen !== 0) return markerLine(marker) === f.side;
    return true;
  }

  function availableGenerations() {
    const set = new Set();
    ((state.data && state.data.markers) || []).forEach(function (m) { set.add(markerGeneration(m)); });
    return Array.from(set).sort(function (a, b) { return a - b; });
  }

  function genChipLabel(g) {
    if (g === 0) return "You";
    const short = { 1: "Parents", 2: "Grandparents", 3: "Great-GP" };
    return ordinal(g) + " \u00b7 " + (short[g] || (g - 2) + "x Great-GP");
  }

  function activeFilterCount() {
    return (state.filters.gens ? 1 : 0) + (state.filters.side !== "all" ? 1 : 0);
  }

  function renderFilterUi() {
    const f = state.filters;
    const box = document.getElementById("filter-gens");
    if (!box) return;
    const gens = availableGenerations();
    box.innerHTML = '<button type="button" class="chip' + (f.gens ? "" : " is-on") + '" data-gen="all" aria-pressed="' + (f.gens ? "false" : "true") + '">All</button>' +
      gens.map(function (g) {
        const on = !f.gens || f.gens.has(g);
        const on2 = !!f.gens && on;
        return '<button type="button" class="chip' + (on2 ? " is-on" : "") + '" data-gen="' + g + '" aria-pressed="' + (on2 ? "true" : "false") +
          '" title="' + escapeHtml(generationLabel(g, null)) + '">' + escapeHtml(genChipLabel(g)) + "</button>";
      }).join("");
    Array.prototype.forEach.call(document.querySelectorAll("#filter-sides .seg"), function (b) {
      const on = b.dataset.side === f.side;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-checked", on ? "true" : "false");
    });
    const n = activeFilterCount();
    const count = document.getElementById("filter-count");
    count.hidden = n === 0;
    count.textContent = String(n);
    document.getElementById("filter-title").textContent = n ? "Filters (" + n + ")" : "Filters";
    document.getElementById("filter-reset").hidden = n === 0;
    document.getElementById("filter-panel").classList.toggle("has-filters", n > 0);
  }

  function setFilterCollapsed(collapsed) {
    const fp = document.getElementById("filter-panel");
    if (!fp) return;
    fp.classList.toggle("is-collapsed", collapsed);
    document.getElementById("filter-toggle").setAttribute("aria-expanded", collapsed ? "false" : "true");
    if (!collapsed && isMobileView() && typeof setPanelCollapsed === "function") setPanelCollapsed(true, false);
    if (map) {
      map.invalidateSize({ animate: false });
      if (!collapsed && isMobileView() && state.data) setTimeout(function () { fitVisible(8); }, 260);
    }
  }

  function applyFilters() {
    renderFilterUi();
    if (state.focus && !(state.items.birth.some(function (it) {
      return it.members.some(function (m) { return m.personId === state.focus.id && markerVisible(m); });
    }))) {
      exitFocus();
    }
    updateVisibility();
    if (map && state.data) fitVisible(8);
  }

  function resetFilters() {
    state.filters = { gens: null, side: "all" };
  }

  function bindFilters() {
    const fp = document.getElementById("filter-panel");
    if (!fp || fp.dataset.bound) return;
    fp.dataset.bound = "1";
    if (window.L) { L.DomEvent.disableClickPropagation(fp); L.DomEvent.disableScrollPropagation(fp); }
    document.getElementById("filter-toggle").addEventListener("click", function () {
      setFilterCollapsed(!fp.classList.contains("is-collapsed"));
    });
    document.getElementById("filter-gens").addEventListener("click", function (event) {
      const chip = event.target.closest(".chip");
      if (!chip) return;
      const all = availableGenerations();
      const f = state.filters;
      if (chip.dataset.gen === "all") {
        f.gens = null;
      } else {
        const g = Number(chip.dataset.gen);
        if (!f.gens) f.gens = new Set([g]); // from "All": narrow to just this generation
        else if (f.gens.has(g)) f.gens.delete(g);
        else f.gens.add(g);
        if (!f.gens.size || f.gens.size >= all.length) f.gens = null;
      }
      applyFilters();
    });
    document.getElementById("filter-sides").addEventListener("click", function (event) {
      const seg = event.target.closest(".seg");
      if (!seg) return;
      state.filters.side = seg.dataset.side;
      applyFilters();
    });
    document.getElementById("filter-reset").addEventListener("click", function () {
      resetFilters();
      applyFilters();
    });
  }

  /* ---------- Curved arcs ---------- */

  // Sample a quadratic Bezier between two places in Web Mercator space, so a long hop bows
  // gently (about 8% of its length, always toward the north) instead of ballooning.
  function mercY(lat) {
    const clamped = Math.max(-85, Math.min(85, lat));
    return (Math.log(Math.tan(Math.PI / 4 + (clamped * Math.PI) / 360)) * 180) / Math.PI;
  }

  function unmercY(y) {
    return ((2 * Math.atan(Math.exp((y * Math.PI) / 180)) - Math.PI / 2) * 180) / Math.PI;
  }

  function curvePoints(from, to, steps, lift) {
    const x0 = from[1], y0 = mercY(from[0]);
    const x1 = to[1], y1 = mercY(to[0]);
    const dx = x1 - x0, dy = y1 - y0;
    const len = Math.sqrt(dx * dx + dy * dy);
    if (!len) return [from, to];
    let nx = -dy / len, ny = dx / len;
    if (ny < 0 || (Math.abs(ny) < 1e-9 && nx < 0)) { nx = -nx; ny = -ny; }
    // A quadratic Bezier peaks at half its control offset: 2 * lift * len puts the peak at lift * len.
    const cx = (x0 + x1) / 2 + nx * len * lift * 2;
    const cy = (y0 + y1) / 2 + ny * len * lift * 2;
    const pts = [];
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps, u = 1 - t;
      const x = u * u * x0 + 2 * u * t * cx + t * t * x1;
      const y = u * u * y0 + 2 * u * t * cy + t * t * y1;
      pts.push([unmercY(y), x]);
    }
    return pts;
  }

  function setOnMap(layer, visible) {
    if (!layer || !map) return;
    const onMap = map.hasLayer(layer);
    if (visible && !onMap) layer.addTo(map);
    if (!visible && onMap) map.removeLayer(layer);
  }

  function pinColor(members) {
    let best = null;
    members.forEach(function (m) {
      const g = Number.isFinite(m.generation) ? m.generation : 99;
      if (best === null || g < best) best = g;
    });
    return generationColor(best === 99 ? 0 : best);
  }

  // Re-draw one pin for the ancestors visible at the slider's year (count badge for 2+), dimmed
  // when focus mode is on and none of them is in the selected ancestor's cone.
  function refreshPin(item) {
    const vis = item.visible;
    const f = state.focus;
    const inCone = !f || vis.some(function (m) { return f.cone.has(m.personId); });
    const selected = !!f && vis.some(function (m) { return m.personId === f.id; });
    const cls = (inCone ? "" : "is-dim") + (selected ? " is-selected" : "");
    const color = pinColor(f && inCone ? vis.filter(function (m) { return f.cone.has(m.personId); }) : vis);
    const sig = [item.anchor ? "a" : vis.length > 1 ? "t" + vis.length : "s", color, cls].join("|");
    if (sig === item.sig) return;
    item.sig = sig;
    item.layer.setIcon(item.anchor ? anchorIcon(cls.trim()) : vis.length > 1 ? townIcon(vis.length, color, cls.trim()) : birthIcon(color, cls.trim()));
    item.layer.setZIndexOffset(item.anchor ? 900 : selected ? 800 : inCone ? (vis.length > 1 ? 300 : 200) : 0);
    const one = vis[0];
    const title = item.anchor ? "You \u2014 birthplace"
      : vis.length > 1 ? vis.length + " ancestors born in " + shortPlace(one.place)
      : (one.name || "Ancestor") + " \u2014 birthplace";
    const el = item.layer.getElement();
    if (el) { el.setAttribute("title", title); el.setAttribute("aria-label", title); }
  }

  function arcStyle(edge) {
    const f = state.focus;
    if (f) {
      if (f.cone.has(edge.childId) && f.cone.has(edge.parentId)) {
        const side = edge.childId === f.id ? roleSide(edge) : f.side.get(edge.childId);
        return { color: LINE_COLORS[side] || NEUTRAL_LINE, opacity: 0.92, weight: 2.8 };
      }
      return { color: NEUTRAL_LINE, opacity: 0.1, weight: 1.6 };
    }
    return { color: LINE_COLORS[edge.line] || NEUTRAL_LINE, opacity: 0.74, weight: 2.2 };
  }

  function roleSide(edge) {
    if (edge.parent_role === "mother") return "maternal";
    if (edge.parent_role === "father") return "paternal";
    if (edge.relationship === "mother") return "maternal";
    if (edge.relationship === "father") return "paternal";
    return edge.line || null;
  }

  function updateVisibility() {
    const visibleIds = new Set();
    state.items.birth.forEach(function (item) {
      item.visible = item.members.filter(markerVisible);
      const show = item.visible.length > 0;
      setOnMap(item.layer, show);
      if (show) {
        refreshPin(item);
        item.visible.forEach(function (m) { visibleIds.add(m.personId); });
      }
    });

    // An arc shows once BOTH ends are visible (child year >= T and parent year >= T).
    let connections = 0;
    state.items.lineage.forEach(function (item) {
      const both = visibleIds.has(item.meta.childId) && visibleIds.has(item.meta.parentId);
      if (both) connections += 1;
      const show = both && state.showLines;
      setOnMap(item.layer, show);
      if (show) {
        const st = arcStyle(item.meta);
        const sig = st.color + st.opacity + st.weight;
        if (sig !== item.sig) {
          item.sig = sig;
          item.layer.setStyle(st);
          if (state.focus && st.opacity > 0.5) item.layer.bringToFront();
        }
      }
    });

    let ancestors = 0;
    visibleIds.forEach(function (id) {
      const p = state.byId.get(id);
      if (!p || !p.isRootAnchor) ancestors += 1;
    });
    renderRangeReadout();
    document.getElementById("counts").textContent =
      ancestors + " ancestor" + (ancestors === 1 ? "" : "s") +
      " \u00b7 " +
      connections + " connection" + (connections === 1 ? "" : "s");
    const fs = document.getElementById("filter-summary");
    if (fs) {
      const total = ((state.data && state.data.markers) || []).filter(function (m) { return !m.anchor; }).length;
      fs.textContent = activeFilterCount() ? "Showing " + ancestors + " of " + total + " ancestors on the map" : "";
    }
    if (state.cardTown) {
      // A town card follows the slider: re-list (or close) as ancestors appear and disappear.
      const town = state.items.birth.find(function (it) { return it.key === state.cardTown; });
      if (!town || !town.visible.length) closeCard();
      else if (town.visible.length === 1 && !town.anchor) selectPerson(town.visible[0].personId);
      else if (town.cardCount !== town.visible.length) openTownCard(town);
    }
  }

  /* ---------- Focus mode: one ancestor's backward cone ---------- */

  function parentLinks(id) {
    const p = state.byId.get(id);
    const out = [];
    const seen = new Set();
    function add(pid, role) {
      if (!pid || seen.has(pid) || !state.byId.has(pid)) return;
      seen.add(pid);
      out.push({ id: pid, role: role });
    }
    if (p) {
      add(p.father_id || p.fatherId, "father");
      add(p.mother_id || p.motherId, "mother");
    }
    (state.edgesByChild.get(id) || []).forEach(function (e) {
      const side = roleSide(e);
      add(e.parentId, side === "maternal" ? "mother" : "father");
    });
    return out;
  }

  function computeCone(id) {
    const cone = new Set([id]);
    const side = new Map();
    const queue = [[id, null]];
    while (queue.length) {
      const cur = queue.shift();
      parentLinks(cur[0]).forEach(function (link) {
        if (cone.has(link.id)) return;
        const s = cur[1] || (link.role === "mother" ? "maternal" : "paternal");
        cone.add(link.id);
        side.set(link.id, s);
        queue.push([link.id, s]);
      });
    }
    return { id: id, cone: cone, side: side };
  }

  function cardEl() {
    return document.getElementById("person-card");
  }

  function showCard(html, label) {
    const card = cardEl();
    if (!card) return;
    document.getElementById("person-card-body").innerHTML = html;
    card.setAttribute("aria-label", label || "Ancestor details");
    card.hidden = false;
    card.classList.remove("is-sliding");
    void card.offsetWidth; // restart the slide-in
    card.classList.add("is-sliding");
    document.body.classList.add("has-card");
  }

  function closeCard() {
    const card = cardEl();
    state.cardTown = null;
    if (card) card.hidden = true;
    document.body.classList.remove("has-card");
  }

  // Make room for the map: tuck the Controls panel away (and the Filters panel on phones).
  function tuckAwayPanels() {
    if (typeof setPanelCollapsed === "function") {
      const sp = document.getElementById("start-panel");
      if (sp && !sp.classList.contains("is-collapsed") && !sp.classList.contains("is-building")) setPanelCollapsed(true, false);
    }
    if (isMobileView()) setFilterCollapsed(true);
  }

  function openTownCard(item) {
    tuckAwayPanels();
    state.cardTown = item.key;
    item.cardCount = item.visible.length;
    if (state.focus) exitFocus(true);
    showCard(townCardHtml(item), "Ancestors born in " + shortPlace(item.members[0].place));
  }

  function selectPerson(id, opts) {
    tuckAwayPanels();
    state.cardTown = null;
    state.focus = computeCone(id);
    document.body.classList.add("is-focus");
    const pill = document.getElementById("focus-exit");
    if (pill) pill.hidden = false;
    updateVisibility();
    const p = state.byId.get(id) || {};
    showCard(personCardHtml(id, opts), (p.name || "Ancestor") + " details");
    if (isMobileView()) fitFocus();
  }

  // Phones: the card covers the lower part of the map, so frame the selected ancestor's cone in the
  // part that stays visible (between the header and the card).
  function fitFocus() {
    if (!state.focus || !map) return;
    const pts = [];
    state.items.birth.forEach(function (item) {
      if (!map.hasLayer(item.layer)) return;
      if (item.visible.some(function (m) { return state.focus.cone.has(m.personId); })) pts.push(item.layer.getLatLng());
    });
    if (!pts.length) return;
    const card = cardEl();
    const bottom = 240 + (card && !card.hidden ? card.offsetHeight : 0);
    map.fitBounds(L.latLngBounds(pts), { paddingTopLeft: [30, 150], paddingBottomRight: [30, bottom], maxZoom: Math.max(map.getZoom(), 6) });
  }

  function exitFocus(keepCard) {
    state.focus = null;
    document.body.classList.remove("is-focus");
    const pill = document.getElementById("focus-exit");
    if (pill) pill.hidden = true;
    if (!keepCard) closeCard();
    if (state.data) updateVisibility();
  }

  function onPinClick(item) {
    const vis = item.visible || [];
    if (!vis.length) return;
    if (item.anchor || vis.length === 1) {
      selectPerson(vis[0].personId);
    } else {
      openTownCard(item);
    }
  }

  function bindCard() {
    const card = cardEl();
    if (!card || card.dataset.bound) return;
    card.dataset.bound = "1";
    L.DomEvent.disableClickPropagation(card);
    L.DomEvent.disableScrollPropagation(card);
    card.addEventListener("click", function (event) {
      const pick = event.target.closest(".pc-pick");
      if (pick) {
        const town = state.items.birth.find(function (it) { return it.key === state.cardTown; });
        selectPerson(pick.dataset.id, town ? { backTo: town.key, backLabel: shortPlace(town.members[0].place), backCount: town.visible.length } : null);
        return;
      }
      const back = event.target.closest(".pc-back");
      if (back) {
        const town = state.items.birth.find(function (it) { return it.key === back.dataset.town; });
        if (town && town.visible.length) openTownCard(town);
        else exitFocus();
      }
    });
    document.getElementById("person-card-close").addEventListener("click", function () { exitFocus(); });
    const pill = document.getElementById("focus-exit");
    if (pill) {
      L.DomEvent.disableClickPropagation(pill);
      pill.addEventListener("click", function () { exitFocus(); });
    }
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && (state.focus || state.cardTown)) exitFocus();
    });
  }

  function initMap() {
    map = L.map("map", {
      zoomControl: true,
      attributionControl: true,
    });
    applyTileConfig(tileConfig);
    // Tapping empty map space closes a card and leaves focus mode (back to the full tree).
    map.on("click", function () {
      if (state.focus || state.cardTown) exitFocus();
    });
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
    if (baseLayer && baseLayer._lcUrl === spec.url) {
      addGeocodeAttribution();
      return;
    }
    if (baseLayer) map.removeLayer(baseLayer);
    baseLayer = L.tileLayer(spec.url, spec.options);
    baseLayer._lcUrl = spec.url;
    baseLayer.addTo(map);
    document.body.dataset.tiles = spec.provider;
    addGeocodeAttribution();
  }

  // Geoapify geocoding credit in Leaflet's attribution control (always visible, main app + frozen views).
  function addGeocodeAttribution() {
    const tiles = window.LineageCompassTiles;
    const text = tiles && tiles.GEOCODE_ATTRIBUTION;
    if (!text) return;
    // Phones: Leaflet's attribution strip sits behind the timeline bar, so the credit goes in the
    // footer's legal line (always visible) instead.
    const legal = document.querySelector(".footer-legal");
    if (legal && !document.getElementById("geocode-credit")) {
      const span = document.createElement("span");
      span.id = "geocode-credit";
      span.className = "geocode-credit";
      span.innerHTML = " \u00b7 " + text;
      legal.appendChild(span);
    }
    if (!map || !map.attributionControl) return;
    const box = map.attributionControl.getContainer && map.attributionControl.getContainer();
    if (box && box.innerHTML.indexOf("openmaptiles.org") >= 0) return;
    map.attributionControl.addAttribution(text);
  }

  /* @ro-skip-start */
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
  /* @ro-skip-end */

  function clearMapItems() {
    ["birth", "lineage"].forEach(function (kind) {
      state.items[kind].forEach(function (item) {
        if (map.hasLayer(item.layer)) map.removeLayer(item.layer);
      });
      state.items[kind] = [];
    });
    map.closePopup();
    state.focus = null;
    closeCard();
    document.body.classList.remove("is-focus");
    const pill = document.getElementById("focus-exit");
    if (pill) pill.hidden = true;
  }

  function renderMapItems() {
    const allPoints = [];
    const markers = state.data.markers || [];
    const edges = state.data.edges || [];

    // Ancestors born at the same spot (coordinates rounded to 4 decimals, about 11 m) share one
    // town pin; the starting person's gold star always stays its own pin.
    const towns = new Map();
    markers.forEach(function (marker) {
      if (marker.kind && marker.kind !== "birth") return; // birthplaces only
      if (!Number.isFinite(marker.lat) || !Number.isFinite(marker.lon)) return;
      const key = marker.anchor ? "anchor:" + marker.personId : Number(marker.lat).toFixed(4) + "," + Number(marker.lon).toFixed(4);
      let item = towns.get(key);
      if (!item) {
        item = { key: key, anchor: !!marker.anchor, members: [], visible: [], sig: "" };
        towns.set(key, item);
      }
      item.members.push(marker);
      allPoints.push([marker.lat, marker.lon]);
    });
    towns.forEach(function (item) {
      const first = item.members[0];
      const layer = L.marker([first.lat, first.lon], {
        icon: item.anchor ? anchorIcon() : birthIcon(pinColor(item.members)),
        zIndexOffset: item.anchor ? 900 : 200,
        keyboard: true,
        title: item.anchor ? "You \u2014 birthplace" : (first.name || "Ancestor") + " \u2014 birthplace",
        riseOnHover: true,
      });
      layer.on("click", function (event) {
        if (event && event.originalEvent) L.DomEvent.stopPropagation(event.originalEvent);
        onPinClick(item);
      });
      item.layer = layer;
      item.meta = first; // kept for older helpers (first member)
      state.items.birth.push(item);
    });

    edges.forEach(function (edge) {
      if (edge.kind === "life") return; // no life paths: one clean curved line per parent link
      const pts = curvePoints([edge.from.lat, edge.from.lon], [edge.to.lat, edge.to.lon], ARC_STEPS, ARC_LIFT);
      const st = arcStyle(edge);
      const layer = L.polyline(pts, {
        color: st.color,
        weight: st.weight,
        opacity: st.opacity,
        dashArray: null,
        smoothFactor: 0, // keep every sampled point so the curve stays smooth
        lineCap: "round",
        lineJoin: "round",
        interactive: false, // taps go to the pins (and empty map space exits focus mode)
        className: "lineage-arc",
      });
      state.items.lineage.push({ layer: layer, meta: edge, sig: "" });
      allPoints.push([edge.from.lat, edge.from.lon], [edge.to.lat, edge.to.lon]);
    });

    if (state.keepView) {
      // a live "still locating places" refresh: leave the map where the visitor put it
    } else if (allPoints.length) {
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
    const edges = (state.data && state.data.edges) || [];
    const lines = edges.some(function (e) { return e.line || e.parent_role; })
      ? '<li class="legend-lines"><span><i class="ln ln-pat"></i>Paternal</span><span><i class="ln ln-mat"></i>Maternal</span></li>' : "";
    list.innerHTML = lines + (hasAnchor ? '<li class="legend-anchor"><b aria-hidden="true">★</b>You (birthplace)</li>' : "") + keys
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
    const slider = document.getElementById("year-slider");
    slider.min = "0";
    slider.max = String(sliderSpan());
    slider.step = "1";
    slider.setAttribute("aria-valuemin", "0");
    slider.setAttribute("aria-valuemax", String(sliderSpan()));
    document.getElementById("label-start").textContent = String(max); // left: the latest year
    document.getElementById("label-end").textContent = String(min); // right: the earliest year
    setCutoff(min); // start with every ancestor visible
  }

  // Positive delta = later in the slider (further back in time).
  function nudgeYear(delta) {
    setCutoff(state.cutoff - delta);
    updateVisibility();
  }

  function bindControls() {
    bindFilters();
    document.getElementById("year-slider").addEventListener("input", function (event) {
      stopPlayback();
      setCutoff(cutoffFromSlider(event.target.value));
      updateVisibility();
    });

    const playBtn = document.getElementById("btn-play");
    playBtn.addEventListener("click", function () {
      if (state.playing) stopPlayback();
      else startPlayback();
    });

    document.getElementById("btn-reset").addEventListener("click", function () {
      stopPlayback();
      setCutoff(yearBounds().min); // back to the full timeline
      updateVisibility();
    });

    document.getElementById("speed-select").addEventListener("change", function (event) {
      state.speed = Number(event.target.value) || 1;
    });

    document.getElementById("toggle-lines").addEventListener("change", function (event) {
      state.showLines = !!event.target.checked;
      updateVisibility();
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
        // Right arrow = further back in time (slider right); Left = toward today. Shift = 10 years.
        event.preventDefault();
        stopPlayback();
        const step = event.shiftKey ? 10 : 1;
        nudgeYear(event.code === "ArrowRight" ? step : -step);
      }
    });
  }

  function isMobileView() {
    return !!(window.matchMedia && window.matchMedia("(max-width: 860px)").matches);
  }

  // Keep the family clear of the floating panels: the Controls panel (only when it's open on a
  // wide screen), the legend on the right and the timeline at the bottom. Phones only
  // have the header at the top and the timeline at the bottom.
  function fitPadding() {
    if (isMobileView()) {
      const fp = document.getElementById("filter-panel");
      const open = fp && !fp.classList.contains("is-collapsed");
      return { paddingTopLeft: [24, 130], paddingBottomRight: [24, 230 + (open ? fp.offsetHeight + 76 : 0)] };
    }
    const sp = document.getElementById("start-panel");
    const open = sp && !sp.classList.contains("is-collapsed");
    return { paddingTopLeft: [open ? sp.offsetWidth + 40 : 60, 90], paddingBottomRight: [290, 150] };
  }

  function fitVisible(maxZoom) {
    const points = [];
    state.items.birth.forEach(function (item) {
      if (map.hasLayer(item.layer)) points.push(item.layer.getLatLng());
    });
    state.items.lineage.forEach(function (item) {
      if (map.hasLayer(item.layer)) {
        item.layer.getLatLngs().forEach(function (ll) {
          points.push(ll);
        });
      }
    });
    if (points.length) {
      const pad = fitPadding();
      map.fitBounds(L.latLngBounds(points), {
        paddingTopLeft: pad.paddingTopLeft, paddingBottomRight: pad.paddingBottomRight,
        maxZoom: typeof maxZoom === "number" ? maxZoom : 8, animate: typeof maxZoom !== "number",
      });
    }
  }

  // Play: the family unfolds backward in time from you. At the right end it first rewinds to the
  // left (today, just you); otherwise it continues from where the slider is.
  function startPlayback() {
    if (isFullSpan()) setCutoff(yearBounds().max);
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
    const btn = document.getElementById("btn-play");
    if (!btn) return;
    btn.textContent = "Play";
    btn.setAttribute("aria-pressed", "false");
    if (state.cutoff != null) renderRangeReadout();
  }

  function tick(ts) {
    if (!state.playing) return;
    if (!state.lastTs) state.lastTs = ts;
    const elapsed = (ts - state.lastTs) / 1000;
    state.lastTs = ts;
    const rate = SPEED_YEARS_PER_SEC[state.speed] || SPEED_YEARS_PER_SEC[1];
    const { min } = yearBounds();
    const next = state.cutoff - rate * elapsed;
    const done = next <= min;
    setCutoff(done ? min : next);
    updateVisibility();
    if (done) {
      stopPlayback();
      return;
    }
    requestAnimationFrame(tick);
  }

  /* @ro-skip-start */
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

  /* @ro-skip-end */

  function showFatal(message) {
    const banner = document.getElementById("example-banner") || document.getElementById("map-summary");
    if (!banner) return;
    banner.textContent = message;
    banner.removeAttribute("hidden");
  }

  // Read-only snapshots: one quiet summary pill ("28 ancestors · 1808 – 2026") and the living note.
  /* ---------- Frozen /view pages: "Add missing info" (saved only in this browser) ---------- */

  // A visitor can add a birthplace, birth date, death date or death place an ancestor is missing. Edits live
  // in this browser's localStorage (keyed to the page path) and are applied to the embedded data on every
  // load; only a typed birthplace's text is sent (POST /api/geocode-place) to place its pin.
  const MI_FIELDS = [
    ["birth_place", "Birthplace", "e.g. Boise, Idaho"],
    ["birth_date", "Birth date or year", "e.g. 12 Mar 1890 or 1890"],
    ["death_date", "Death date or year", "e.g. 1961"],
    ["death_place", "Death place", "e.g. Ogden, Utah"],
  ];
  const MI_LABELS = { birth_place: "birthplace", birth_date: "birth date", death_date: "death date", death_place: "death place" };
  const mi = { audit: [], open: false, saving: false };

  function miKey() { return "lc-missing:" + window.location.pathname; }

  function miLoad() {
    try {
      const raw = window.localStorage.getItem(miKey());
      const obj = raw ? JSON.parse(raw) : null;
      if (obj && typeof obj === "object") return { edits: obj.edits || {}, dismissed: obj.dismissed || "" };
    } catch (err) { /* private mode / bad JSON: start fresh */ }
    return { edits: {}, dismissed: "" };
  }

  function miStore(st) {
    try { window.localStorage.setItem(miKey(), JSON.stringify(st)); return true; } catch (err) { return false; }
  }

  function miYear(text) {
    const m = String(text || "").match(/\b(1[0-9]{3}|20[0-9]{2})\b/);
    return m ? Number(m[1]) : null;
  }

  // Patch one person (and their birth pin) in the embedded data from a saved edit.
  function miApplyEdit(data, id, ed) {
    const p = (data.people || []).find(function (x) { return x.id === id; });
    if (!p || p.isRootAnchor || !ed) return;
    p.birth = p.birth || {};
    if (ed.birth_date) { p.birth.date = ed.birth_date; const y = miYear(ed.birth_date); if (y) p.birth.year = y; }
    if (ed.death_date) { p.death_date = ed.death_date; const y = miYear(ed.death_date); if (y) p.death_year = y; }
    if (ed.death_place) p.death_place = ed.death_place;
    if (ed.birth_place && typeof ed.lat === "number" && typeof ed.lon === "number") {
      p.birth.place = ed.birth_place;
      data.markers = (data.markers || []).filter(function (m) { return m.personId !== id; });
      data.markers.push({ id: "b:" + id, personId: id, kind: "birth", lat: ed.lat, lon: ed.lon, place: ed.birth_place,
        year: p.birth.year != null ? p.birth.year : null, name: p.name, generation: p.generation,
        generationLabel: p.generationLabel, relationship: p.relationship, line: p.line, userAdded: true });
    } else if (!(data.markers || []).some(function (m) { return m.personId === id; })) {
      if (ed.birth_place) p.birth.place = ed.birth_place;
    }
    (data.markers || []).forEach(function (m) {
      if (m.personId === id && p.birth && p.birth.year != null && m.year == null) m.year = p.birth.year;
    });
  }

  // Child -> parent arcs from father_id / mother_id, reaching past anyone without a pin (like the builder).
  function miRebuildEdges(data) {
    const byId = new Map((data.people || []).map(function (p) { return [p.id, p]; }));
    const pin = new Map();
    (data.markers || []).forEach(function (m) { pin.set(m.personId, m); });
    const old = new Map();
    (data.edges || []).forEach(function (e) { old.set(e.childId + "|" + e.parentId, e); });
    const ups = function (id) {
      const p = byId.get(id) || {};
      const out = [];
      if (p.father_id && byId.has(p.father_id)) out.push([p.father_id, "father"]);
      if (p.mother_id && byId.has(p.mother_id)) out.push([p.mother_id, "mother"]);
      (data.edges || []).forEach(function (e) {
        if (e.bridged && e.childId === id && !out.some(function (x) { return x[0] === e.parentId; })) out.push([e.parentId, e.parent_role || "father"]);
      });
      return out;
    };
    const reach = function (id, depth, seen) {
      if (!byId.has(id) || depth > 12 || seen.has(id)) return [];
      if (pin.has(id)) return [id];
      const next = new Set(seen); next.add(id);
      let found = [];
      ups(id).forEach(function (u) { found = found.concat(reach(u[0], depth + 1, next)); });
      return found;
    };
    const edges = [], seenPairs = new Set();
    (data.people || []).forEach(function (child) {
      if (!pin.has(child.id)) return;
      ups(child.id).forEach(function (u) {
        reach(u[0], 0, new Set()).forEach(function (target) {
          const key = child.id + "|" + target;
          if (seenPairs.has(key) || target === child.id) return;
          seenPairs.add(key);
          const parent = byId.get(target) || {}, a = pin.get(child.id), b = pin.get(target);
          const line = child.isRootAnchor ? (u[1] === "father" ? "paternal" : "maternal") : (child.line || (u[1] === "father" ? "paternal" : "maternal"));
          const prev = old.get(key) || {};
          const e = Object.assign({}, prev, { id: "l:" + child.id + ":" + target, kind: "lineage", childId: child.id, parentId: target,
            generation: parent.generation, childName: child.name, parentName: parent.name, parent_role: u[1], line: line,
            relationship: parent.relationship, from: { lat: a.lat, lon: a.lon }, to: { lat: b.lat, lon: b.lon } });
          if (a.lat === b.lat && a.lon === b.lon) e.samePlace = true; else delete e.samePlace;
          edges.push(e);
        });
      });
    });
    data.edges = edges;
    const years = (data.markers || []).map(function (m) { return m.year; }).filter(function (y) { return typeof y === "number"; });
    if (years.length) {
      data.yearBounds = data.yearBounds || {};
      data.yearBounds.min = Math.min.apply(null, years.concat(data.yearBounds.min != null ? [data.yearBounds.min] : []));
    }
  }

  // What each audited ancestor is still missing, after this browser's edits.
  function miRemaining(data) {
    const pinned = new Set((data.markers || []).filter(function (m) { return !m.anchor; }).map(function (m) { return m.personId; }));
    const byId = new Map((data.people || []).map(function (p) { return [p.id, p]; }));
    return mi.audit.map(function (a) {
      const p = byId.get(a.personId) || {};
      const b = p.birth || {};
      const left = a.missing.filter(function (k) {
        if (k === "birth_place") return !pinned.has(a.personId);
        if (k === "death_place") return !String(p.death_place || "").trim();
        if (k === "death_date") return !(p.death_date || p.death_year);
        if (k === "birth_date") return !(b.date || b.year);
        return false;
      });
      return { personId: a.personId, name: p.name || a.name, relationship: p.relationship || a.relationship, missing: a.missing, left: left };
    });
  }

  function miSignature(rows) {
    return rows.filter(function (r) { return r.left.length; }).map(function (r) { return r.personId + ":" + r.left.join(","); }).join("|");
  }

  function miPrepare(data) {
    mi.audit = Array.isArray(data.missingInfo) ? data.missingInfo.slice() : [];
    const st = miLoad();
    Object.keys(st.edits).forEach(function (id) { miApplyEdit(data, id, st.edits[id]); });
    if (Object.keys(st.edits).length) miRebuildEdges(data);
    return data;
  }

  function miEnsureUi() {
    if (document.getElementById("mi-panel")) return;
    const wrap = document.createElement("div");
    wrap.innerHTML =
      '<button type="button" id="mi-chip" class="mi-chip" hidden></button>' +
      '<div id="mi-backdrop" class="mi-backdrop" hidden></div>' +
      '<section id="mi-panel" class="mi-panel" role="dialog" aria-modal="true" aria-labelledby="mi-title" hidden>' +
      '<header class="mi-head"><h2 id="mi-title">Help complete this map</h2>' +
      '<button type="button" id="mi-close" class="mi-x" aria-label="Close">\u00d7</button></header>' +
      '<p id="mi-intro" class="mi-intro"></p>' +
      '<div id="mi-list" class="mi-list"></div>' +
      '<p id="mi-status" class="mi-status" role="status" aria-live="polite"></p>' +
      '<footer class="mi-foot"><button type="button" id="mi-skip" class="mi-btn mi-ghost">Skip &amp; view map</button>' +
      '<button type="button" id="mi-save" class="mi-btn mi-gold">Save</button></footer></section>';
    const app = document.getElementById("app") || document.body;
    while (wrap.firstChild) app.appendChild(wrap.firstChild);
    const body = document.getElementById("filter-body");
    if (body) {
      const b = document.createElement("button");
      b.type = "button"; b.id = "mi-open"; b.className = "filter-reset mi-open"; b.hidden = true;
      body.appendChild(b);
      b.addEventListener("click", function () { miOpen(); });
    }
    document.getElementById("mi-chip").addEventListener("click", function () { miOpen(); });
    document.getElementById("mi-close").addEventListener("click", function () { miClose(true); });
    document.getElementById("mi-skip").addEventListener("click", function () { miClose(true); });
    document.getElementById("mi-backdrop").addEventListener("click", function () { miClose(true); });
    document.getElementById("mi-save").addEventListener("click", miSave);
    document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && mi.open) miClose(true); });
    document.getElementById("person-card-body").addEventListener("click", function (ev) {
      const t = ev.target.closest && ev.target.closest(".pc-mi");
      if (t) miOpen(t.getAttribute("data-id"));
    });
  }

  function miSync() {
    if (!mi.audit.length || !state.data) return;
    miEnsureUi();
    const n = miRemaining(state.data).filter(function (r) { return r.left.length; }).length;
    const label = n ? "\u270E Add missing info (" + n + ")" : "\u270E Edit missing info";
    const chip = document.getElementById("mi-chip"), open = document.getElementById("mi-open");
    chip.textContent = label; chip.hidden = false;
    if (open) { open.textContent = label; open.hidden = false; }
  }

  function miMissingFor(id) {
    if (!READ_ONLY || !state.data || !mi.audit.length) return [];
    const r = miRemaining(state.data).find(function (x) { return x.personId === id; });
    return r ? r.left : [];
  }

  function miOpen(focusId) {
    miEnsureUi();
    const rows = miRemaining(state.data);
    rows.sort(function (a, b) { return (b.left.length ? 1 : 0) - (a.left.length ? 1 : 0); });
    const st = miLoad();
    const n = rows.filter(function (r) { return r.left.length; }).length;
    document.getElementById("mi-intro").innerHTML = (n
      ? n + " ancestor" + (n === 1 ? " is" : "s are") + " missing a birthplace or other details. Fill in anything you know (leave the rest blank)."
      : "Everything is filled in. You can still change what you added.") +
      ' <span class="mi-private">\uD83D\uDD12 Saved privately on this device only. Only a birthplace\u2019s town name is looked up, to place its pin.</span>';
    const byId = state.byId;
    document.getElementById("mi-list").innerHTML = rows.map(function (r) {
      const p = byId.get(r.personId) || {};
      const ed = st.edits[r.personId] || {};
      const b = p.birth || {};
      const cur = { birth_place: ed.birth_place || (b.place && r.missing.indexOf("birth_place") < 0 ? b.place : "") || ed.birth_place || "",
        birth_date: ed.birth_date || b.date || (b.year != null ? String(b.year) : ""),
        death_date: ed.death_date || p.death_date || (p.death_year != null ? String(p.death_year) : ""),
        death_place: ed.death_place || p.death_place || "" };
      if (!cur.birth_place && ed.birth_place) cur.birth_place = ed.birth_place;
      const need = r.left.length ? "Missing: " + r.left.map(function (k) { return MI_LABELS[k]; }).join(", ") : "\u2713 Complete";
      return '<fieldset class="mi-row' + (r.left.length ? "" : " is-done") + '" data-id="' + escapeHtml(r.personId) + '">' +
        '<legend><span class="mi-name">' + escapeHtml(r.name || "Unknown") + '</span><span class="mi-rel">' +
        escapeHtml([r.relationship, need].filter(Boolean).join(" \u00b7 ")) + "</span></legend>" +
        '<div class="mi-grid">' + MI_FIELDS.filter(function (f) { return r.missing.indexOf(f[0]) >= 0; }).map(function (f) {
          return '<label class="mi-field' + (r.left.indexOf(f[0]) >= 0 ? " is-missing" : "") + '"><span>' + f[1] + "</span>" +
            '<input type="text" maxlength="120" autocomplete="off" data-k="' + f[0] + '" placeholder="' + escapeHtml(f[2]) + '" value="' + escapeHtml(cur[f[0]] || "") + '"></label>';
        }).join("") + "</div></fieldset>";
    }).join("");
    document.getElementById("mi-status").textContent = "";
    document.getElementById("mi-panel").hidden = false;
    document.getElementById("mi-backdrop").hidden = false;
    document.body.classList.add("mi-is-open");
    mi.open = true;
    const target = focusId && document.querySelector('.mi-row[data-id="' + focusId + '"]');
    if (target) { target.scrollIntoView({ block: "start" }); const i = target.querySelector("input"); if (i) i.focus({ preventScroll: true }); }
  }

  function miClose(dismiss) {
    const panel = document.getElementById("mi-panel");
    if (!panel) return;
    panel.hidden = true;
    document.getElementById("mi-backdrop").hidden = true;
    document.body.classList.remove("mi-is-open");
    mi.open = false;
    if (dismiss && state.data) {
      const st = miLoad();
      st.dismissed = miSignature(miRemaining(state.data)) || "none";
      miStore(st);
    }
  }

  async function miGeocode(place) {
    const res = await fetch("/api/geocode-place", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ place: place }), credentials: "omit" });
    const out = await res.json().catch(function () { return {}; });
    if (!res.ok || !out.ok) throw new Error(out.error || "Place lookup failed");
    return out.found ? { lat: out.lat, lon: out.lon } : null;
  }

  async function miSave() {
    if (mi.saving) return;
    const status = document.getElementById("mi-status");
    const st = miLoad();
    const rows = Array.prototype.slice.call(document.querySelectorAll("#mi-list .mi-row"));
    const notFound = [];
    let failed = "";
    mi.saving = true;
    document.getElementById("mi-save").disabled = true;
    status.textContent = "Saving\u2026";
    try {
      for (let i = 0; i < rows.length; i += 1) {
        const id = rows[i].getAttribute("data-id");
        const prev = st.edits[id] || {};
        const ed = {};
        rows[i].querySelectorAll("input[data-k]").forEach(function (inp) {
          const v = inp.value.replace(/\s+/g, " ").trim().slice(0, 120);
          if (v) ed[inp.getAttribute("data-k")] = v;
        });
        if (ed.birth_place) {
          if (prev.birth_place === ed.birth_place && typeof prev.lat === "number") {
            ed.lat = prev.lat; ed.lon = prev.lon;
          } else if (window.location.protocol.indexOf("http") === 0) {
            try {
              const hit = await miGeocode(ed.birth_place);
              if (hit) { ed.lat = hit.lat; ed.lon = hit.lon; } else notFound.push(ed.birth_place);
            } catch (err) { failed = err.message || String(err); notFound.push(ed.birth_place); }
          } else notFound.push(ed.birth_place);
        }
        if (Object.keys(ed).length) st.edits[id] = ed; else delete st.edits[id];
      }
    } finally {
      mi.saving = false;
      document.getElementById("mi-save").disabled = false;
    }
    // Rebuild from the pristine embedded data so cleared fields really clear.
    const fresh = JSON.parse(JSON.stringify(mi.pristine));
    Object.keys(st.edits).forEach(function (id) { miApplyEdit(fresh, id, st.edits[id]); });
    miRebuildEdges(fresh);
    st.dismissed = miSignature(miRemaining(fresh)) || "none";
    if (!miStore(st)) { status.textContent = "Couldn\u2019t save on this device (private browsing?)."; return; }
    applyData(fresh, { keepView: true });
    if (notFound.length) {
      status.textContent = "Saved. Couldn\u2019t find " + notFound.map(function (x) { return "\u201c" + x + "\u201d"; }).join(", ") +
        " on the map" + (failed ? " (" + failed + ")" : "") + ". Try adding a state or country.";
      miOpen();
      document.getElementById("mi-status").textContent = status.textContent;
      return;
    }
    miClose(false);
  }

  function miAutoPrompt() {
    if (!mi.audit.length || !state.data) return;
    const sig = miSignature(miRemaining(state.data));
    const st = miLoad();
    if (!sig || st.dismissed === sig) return;
    miOpen();
  }

  // A link to a deceased person's FamilySearch record (living people: private sessions only), plus a note
  // when the visitor replaced the ID. Kept outside the @ro-skip blocks so frozen /view cards link too.
  function fsLinkHtml(p) {
    if (!(p && p.fsftid && /^[A-Z0-9]{4}-[A-Z0-9]{3,4}$/.test(p.fsftid))) return "";
    const priv = !!(state.data && state.data.meta && state.data.meta.privateSession);
    if ((p.is_living || p.living) && !priv) return "";
    return '<p class="pc-note pc-fs">FamilySearch: <a href="https://www.familysearch.org/tree/person/details/' + encodeURIComponent(p.fsftid) +
      '" target="_blank" rel="noopener noreferrer">' + escapeHtml(p.fsftid) + (p.fsIdReplaced ? " (your replacement ID)" : "") + "</a></p>";
  }

  function renderReadOnlySummary(data) {
    const el = document.getElementById("map-summary");
    const meta = (data && data.meta) || {};
    const { min, max } = yearBounds();
    // Ancestors that have a plotted birthplace (matches the "N ancestors" counter in the timeline bar).
    const pinned = {};
    ((data && data.markers) || []).forEach(function (m) { if (!m.anchor) pinned[m.personId] = true; });
    const count = Object.keys(pinned).length;
    if (el) {
      el.textContent = count + " ancestor" + (count === 1 ? "" : "s") + " \u00b7 " + min + " \u2013 " + max;
      el.hidden = false;
    }
    const note = document.getElementById("living-note");
    const n = Number(meta.livingExcludedCount) || 0;
    if (note) {
      note.hidden = !n;
      note.textContent = n ? "\uD83D\uDD12 " + n + " living " + (n === 1 ? "person" : "people") + " excluded for privacy" : "";
    }
  }

  /* @ro-skip-start */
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
    if (!collapsed && isMobileView()) setFilterCollapsed(true);
    panelEl("start-toggle").setAttribute("aria-expanded", collapsed ? "false" : "true");
    const backdrop = panelEl("start-backdrop");
    if (backdrop) backdrop.hidden = !!collapsed;
    document.body.classList.toggle("has-start-panel", !collapsed);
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
    if (gens) parts.push(ancestorGensLabel(gens));
    const nPlaces = Object.keys(places).length;
    if (nPlaces) parts.push(nPlaces + " place" + (nPlaces === 1 ? "" : "s"));
    const living = Number(meta.livingExcludedCount) || 0;
    if (living) parts.push(living + " living excluded");
    if (meta.truncatedToMaxPeople) parts.push("capped at " + meta.truncatedToMaxPeople + " people");
    if (meta.partial) parts.push("still locating places " + (meta.partialPlacesDone || 0) + "/" + (meta.partialPlacesTotal || "?"));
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
    return who + " · " + count + " ancestors" + (gens ? " · " + ancestorGensLabel(gens) : "");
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
        opt.textContent = ancestorGensLabel(gens);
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
      document.querySelectorAll("#acct-map-mine, #gedcom-another, #sample-btn"),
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

  async function reloadMapData(opts) {
    applyData(await fetchMapData(), opts);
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
        // The server publishes a partial map every few seconds while it locates places (hosted uploads),
        // so a big tree is usable right away instead of after a minute or two.
        if (status.partialVersion && status.partialVersion !== panel.partialSeen) {
          const first = !panel.partialSeen;
          panel.partialSeen = status.partialVersion;
          try {
            await reloadMapData({ keepView: !first });
            if (first) setPanelCollapsed(true, true);
          } catch (err) { /* the next poll tries again */ }
        }
        return;
      }
      panel.partialSeen = 0;
      window.clearInterval(panel.polling);
      panel.polling = null;
      if (status.state === "done") {
        try {
          await reloadMapData();
          if (panel.uploadPending) {
            panel.uploadPending = false;
            const n = state.data && state.data.people ? state.data.people.length : 0;
            lcTrack("upload_completed", { count: n < 25 ? "1-24" : n < 50 ? "25-49" : n < 100 ? "50-99" : "100+" });
          }
          if (window.lcLanding) window.lcLanding.mapChanged(!!(state.data && state.data.isExampleData));
          setPanelStatus(status.message || "Map ready.", "ok");
          // Get the panel out of the way so the whole new map (not just what's right of it) is visible.
          setPanelCollapsed(true, true);
          maybePromptLiving(status);
        } catch (err) {
          setPanelStatus("Build finished but the new map data could not be loaded. Reload the page.", "error");
        }
      } else if (status.state === "error") {
        panel.uploadPending = false;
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
      startBuild(parseIdsInput(panelEl("start-ids").value), Number(panelEl("start-generations").value) || 6);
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
      updateLivingFromStatus(result.data);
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
      setPanelStatus("Unfolding the sample family backward in time. Drag the timeline or press Pause to explore.", "ok");
      lcTrack("sample_played");
      stopPlayback();
      startPlayback();
      setPanelCollapsed(true, true);
    });
    panelEl("start-toggle").addEventListener("click", function () {
      setPanelCollapsed(!panelEl("start-panel").classList.contains("is-collapsed"), false);
    });
    bindPanelDismiss();
  }

  // Close the Upload / Controls drawer without touching browser history: the × button,
  // a tap on the dimmed backdrop, Escape, or a downward swipe on the sheet handle.
  function bindPanelDismiss() {
    const close = panelEl("start-close");
    const backdrop = panelEl("start-backdrop");
    const header = panelEl("start-header") || panelEl("start-toggle");
    function hide() {
      if (!panelEl("start-panel").classList.contains("is-collapsed")) setPanelCollapsed(true, true);
      const btn = panelEl("start-toggle");
      if (btn && btn.focus) btn.focus();
    }
    if (close) close.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      hide();
    });
    if (backdrop) {
      if (window.L) L.DomEvent.disableClickPropagation(backdrop);
      backdrop.addEventListener("click", function (event) {
        event.preventDefault();
        hide();
      });
    }
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (living.open || (typeof poster !== "undefined" && poster.open) || (typeof placeHealth !== "undefined" && placeHealth.open)) return;
      const sp = panelEl("start-panel");
      if (sp && !sp.classList.contains("is-collapsed")) {
        event.preventDefault();
        hide();
      }
    });
    if (!header) return;
    let startY = null;
    header.addEventListener("touchstart", function (event) {
      if (panelEl("start-panel").classList.contains("is-collapsed")) return;
      startY = event.changedTouches[0].clientY;
    }, { passive: true });
    header.addEventListener("touchend", function (event) {
      if (startY == null) return;
      const dy = event.changedTouches[0].clientY - startY;
      startY = null;
      if (dy > 56) hide();
    });
  }


  /* ---------- GEDCOM upload (works without any sign-in) ---------- */

  const gedcom = {
    people: [],
    rootId: null, // person the current map starts from
    generations: 6, // levels incl. you: 6 = 5 ancestor gens, through 3rd great-grandparents (the default)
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
    const editLiving = panelEl("edit-living");
    panelEl("start-extra").hidden = !panel.api || (another.hidden && dl.hidden && clear.hidden && (!editLiving || editLiving.hidden));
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
    closeLivingEditor(false);
    living.skipped = "";
    lcTrack("upload_started");
    try { window.sessionStorage.setItem("lc-landed", "1"); } catch (err) { /* private mode */ }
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
        setPanelCollapsed(false, false);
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
      panel.uploadPending = true;
      pollBuild();
    } catch (err) {
      setPanelStatus("Upload failed: " + err.message, "error");
      setBuilding(false);
      setPanelCollapsed(false, false);
    }
  }

  async function remapGedcom() {
    const rootId = selectedRoot();
    const generations = Number(panelEl("gedcom-generations").value) || 6;
    if (!rootId) return;
    setBuilding(true);
    setPanelStatus("Rebuilding to " + ancestorGensLabel(generations) + "…", "running");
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
      // Drag-and-drop uses the same path as the file picker, even if the drawer is closed.
      if (files && files.length && (panel.api || !panelEl("gedcom").hidden)) uploadGedcom(files[0]);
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
    // Hosted: building by ID needs a FamilySearch sign-in; GEDCOM upload never does.
    panelEl("start-form").hidden = hosted && !signedIn;
    panelEl("start-refresh").parentNode.hidden = hosted;
    panelEl("gedcom").hidden = !panel.api;
    const configured = !!(status && status.configured);
    const heroOnly = hosted && !signedIn && !configured; // nothing else to offer yet: upload is the main action
    panelEl("gedcom-title").textContent = heroOnly
      ? "Upload your tree"
      : "Or upload your tree";
    panelEl("gedcom").classList.toggle("is-hero", heroOnly);
    panelEl("gedcom-privacy-text").textContent = hosted
      ? "Your file is processed, then deleted immediately; we never keep a copy. Your map stays private to this session, in server memory only, and is cleared after 4 hours of inactivity, when you clear your data, or when the server restarts. Other living relatives are left off the map."
      : "Stays on this computer; it replaces the map shown here. Living people are left off the map.";
    panelEl("hosted-intro").textContent = !configured
      ? "See where your ancestors were born, and how your family moved over time. Upload a family tree file to get started."
      : "See where your ancestors were born, and how your family moved over time. Connect FamilySearch, or upload a family tree file.";
    if (status && status.maxUploadMb) panelEl("gedcom-max").textContent = String(status.maxUploadMb);
    syncExtra();
    panelEl("sample-btn").hidden = !hosted;
    syncToggleLabel();
    if (hosted && state.data && state.data.isExampleData && !panel.genTouched) {
      panelEl("start-generations").value = "6"; // default: 5 ancestor generations, to 3rd great-grandparents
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
      startBuild([pid], Number(panelEl("start-generations").value) || 6);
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

  /* ---- Private session: living relatives' birthplaces (prompt after upload + "Edit living relatives") ---- */

  const living = { editable: [], missing: [], skipped: "", open: false };

  function updateLivingFromStatus(status) {
    const priv = !!(status && status.privateSession);
    living.editable = priv ? (status.editable_living_ancestors || []) : [];
    living.missing = priv ? (status.missing_living_ancestors || []) : [];
    const btn = panelEl("edit-living");
    if (btn) btn.hidden = !living.editable.length;
    const note = panelEl("private-note");
    if (note) note.hidden = !(priv || gedcom.loaded);
    if (!priv && living.open) closeLivingEditor();
    syncExtra();
  }

  function livingKey(list) {
    return (list || []).map(function (e) { return e.id; }).sort().join("|");
  }

  // Right after a private upload finishes: a quick, skippable prompt for living direct ancestors
  // (you .. great-grandparents) whose birthplace the file left blank. Never shown twice for the same people.
  function maybePromptLiving(status) {
    // The upload drawer would cover this prompt — tuck it away first (does not use history).
    if (typeof setPanelCollapsed === "function") setPanelCollapsed(true, false);
    updateLivingFromStatus(status);
    if (!living.missing.length) return;
    const key = livingKey(living.missing);
    if (key === living.skipped) return;
    openLivingEditor(living.missing, true);
  }

  function openLivingEditor(list, isPrompt) {
    const box = panelEl("living-editor");
    if (!box || !list || !list.length) return;
    panelEl("living-editor-title").textContent = isPrompt
      ? (list.length === 1 ? "1 living relative is" : list.length + " living relatives are") + " missing a birthplace"
      : "Edit living relatives";
    panelEl("living-rows").innerHTML = list.map(function (e, i) {
      const id = "le-" + i;
      const dup = !!e.suspected_living_duplicate;
      const name = e.name || "Living relative";
      let more = "";
      if (!e.placeholder) {
        const fsLink = e.fs_url
          ? ' <a class="le-fslink" href="' + escapeHtml(e.fs_url) + '" target="_blank" rel="noopener noreferrer">Open their FamilySearch record \u2197</a>' : "";
        more =
          (dup
            ? '<p class="le-dup" role="note">Flagged as living in your file with no birth/death info' +
              (e.fs_id ? " (FamilySearch ID <code>" + escapeHtml(e.fs_id) + "</code>)" : "") +
              ". This is often a living-duplicate record \u2014 are they actually deceased?" + fsLink + "</p>"
            : (e.fs_url ? '<p class="le-dup le-dup-soft">FamilySearch ID <code>' + escapeHtml(e.fs_id) + "</code>." + fsLink + "</p>" : "")) +
          '<details class="le-more"' + (dup || e.is_deceased ? " open" : "") + "><summary>" +
          (dup ? "They are deceased \u2014 add details" : "More: deceased? replacement FamilySearch ID") + "</summary>" +
          '<label class="le-check"><input type="checkbox" name="is_deceased" id="' + id + '-dead"' + (e.is_deceased ? " checked" : "") + "> They are deceased</label>" +
          '<div class="le-dead-fields"' + (e.is_deceased ? "" : " hidden") + ">" +
          '<label class="le-field"><span class="sr-only">Death date or year for ' + escapeHtml(name) + '</span><input type="text" name="death_date" maxlength="40" autocomplete="off" placeholder="Death date or year" value="' + escapeHtml(e.death_date || (e.death_year != null ? e.death_year : "")) + '"></label>' +
          '<label class="le-field"><span class="sr-only">Death place for ' + escapeHtml(name) + '</span><input type="text" name="death_place" maxlength="120" autocomplete="off" placeholder="Death place (city, state)" value="' + escapeHtml(e.death_place || "") + '"></label></div>' +
          '<label class="le-field"><span class="sr-only">Replacement FamilySearch ID for ' + escapeHtml(name) + '</span><input type="text" name="replacement_fs_id" maxlength="9" autocomplete="off" spellcheck="false" placeholder="Replacement FamilySearch ID (optional, e.g. ABCD-123)"></label>' +
          '<p class="le-fsnote">Saved on this map right away. Automatic FamilySearch lookup needs a FamilySearch sign-in (API approval), so what you type here is used.</p></details>';
      }
      return '<div class="le-row' + (dup ? " is-dup" : "") + '" data-id="' + escapeHtml(e.id) + '">' +
        '<p class="le-who"><span class="le-name">' + escapeHtml(name) + "</span>" +
        '<span class="le-rel">' + escapeHtml(e.placeholder ? "Not in your file yet" : (e.relationship || "")) +
        (e.has_coords ? " \u00b7 on the map" : " \u00b7 not on the map yet") + "</span></p>" +
        '<label class="le-field le-place"><span class="sr-only">Birthplace for ' + escapeHtml(name) + "</span>" +
        '<input id="' + id + '-place" type="text" name="birth_place" autocomplete="off" maxlength="120" placeholder="Birthplace (city, state)" value="' + escapeHtml(e.birth_place || "") + '"></label>' +
        '<label class="le-field le-year"><span class="sr-only">Birth year (optional)</span>' +
        '<input id="' + id + '-year" type="number" name="birth_year" inputmode="numeric" min="1850" max="' + new Date().getFullYear() + '" placeholder="Year" value="' + escapeHtml(e.birth_year != null ? e.birth_year : "") + '"></label>' +
        more + "</div>";
    }).join("");
    Array.prototype.forEach.call(document.querySelectorAll("#living-rows .le-check input"), function (cb) {
      cb.addEventListener("change", function () {
        const f = cb.closest(".le-more").querySelector(".le-dead-fields");
        if (f) f.hidden = !cb.checked;
      });
    });
    panelEl("living-status").textContent = "";
    box.dataset.prompt = isPrompt ? "1" : "";
    box.dataset.key = livingKey(list);
    box.hidden = false;
    living.open = true;
    document.body.classList.add("has-living-editor");
  }

  function closeLivingEditor(skipped) {
    const box = panelEl("living-editor");
    if (!box) return;
    if (skipped && box.dataset.prompt) living.skipped = box.dataset.key || "";
    box.hidden = true;
    living.open = false;
    document.body.classList.remove("has-living-editor");
  }

  async function saveLiving(event) {
    if (event) event.preventDefault();
    const rows = Array.prototype.slice.call(document.querySelectorAll("#living-rows .le-row"));
    const ancestors = [];
    rows.forEach(function (row) {
      const val = function (n) { const el = row.querySelector('[name="' + n + '"]'); return el ? el.value.trim() : ""; };
      const dead = row.querySelector('[name="is_deceased"]');
      const place = val("birth_place");
      const year = val("birth_year");
      const deadOn = !!(dead && dead.checked);
      const dDate = deadOn ? val("death_date") : "";
      const dPlace = deadOn ? val("death_place") : "";
      const rfs = val("replacement_fs_id").toUpperCase();
      const before = living.editable.find(function (e) { return e.id === row.dataset.id; }) || {};
      const changed = place !== (before.birth_place || "") || year !== (before.birth_year != null ? String(before.birth_year) : "") ||
        deadOn !== !!before.is_deceased || dDate !== (before.death_date || (before.death_year != null ? String(before.death_year) : "")) ||
        dPlace !== (before.death_place || "") || !!rfs;
      if ((place || year || deadOn || rfs) && changed) {
        ancestors.push({ id: row.dataset.id, birth_place: place, birth_year: year || null, is_deceased: deadOn,
          death_date: dDate, death_place: dPlace, replacement_fs_id: rfs });
      }
    });
    const status = panelEl("living-status");
    if (!ancestors.length) {
      status.textContent = "Type a birthplace (and optionally a year or death details), or tap Skip.";
      return;
    }
    const save = panelEl("living-save");
    save.disabled = true;
    status.textContent = "Finding " + (ancestors.length === 1 ? "that place" : "those places") + "\u2026";
    try {
      const result = await postJson("/api/session/living-ancestors", { ancestors: ancestors });
      if (!result.ok) {
        status.textContent = result.data.error || "Couldn\u2019t save (HTTP " + result.status + ").";
        return;
      }
      updateLivingFromStatus(result.data);
      await reloadMapData();
      const missed = Object.keys(result.data.geocoded || {}).filter(function (k) { return !result.data.geocoded[k]; });
      if (missed.length) {
        status.textContent = "Saved. Couldn\u2019t find " + missed.join("; ") + " on the map. Try adding the state or country.";
      } else {
        closeLivingEditor(false);
        showToast(result.data.message || "Living relatives updated.", "ok", 4000);
      }
    } catch (err) {
      status.textContent = "Couldn\u2019t save: " + err.message;
    } finally {
      save.disabled = false;
    }
  }

  function bindLivingEditor() {
    const box = panelEl("living-editor");
    if (!box) return;
    if (window.L) { L.DomEvent.disableClickPropagation(box); L.DomEvent.disableScrollPropagation(box); }
    panelEl("living-form").addEventListener("submit", saveLiving);
    panelEl("living-skip").addEventListener("click", function () { closeLivingEditor(true); });
    panelEl("living-close").addEventListener("click", function () { closeLivingEditor(true); });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && living.open) closeLivingEditor(true);
    });
    panelEl("edit-living").addEventListener("click", function () {
      openLivingEditor(living.editable, false);
    });
  }

  function renderLivingNote(data) {
    const el = document.getElementById("living-note");
    if (!el) return;
    const meta = (data && data.meta) || {};
    const n = Number(meta.livingExcludedCount) || 0;
    const shown = data && !data.isExampleData && meta.privateSession ? Number(meta.livingShownPrivately) || 0 : 0;
    el.hidden = !n && !shown;
    el.textContent = (shown ? "\uD83D\uDD12 " + shown + " living " + (shown === 1 ? "relative" : "relatives") + " shown only to you" + (n ? " \u00b7 " : "") : n ? "\uD83D\uDD12 " : "") +
      (n ? n + " living " + (n === 1 ? "person" : "people") + " excluded for privacy" : "");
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
    if (!ph || (state.data && state.data.meta && state.data.meta.partial)) {
      // (while places are still being located every missing place would look like an issue)
      pill.hidden = true;
      closePlaceHealth();
      return;
    }
    let counts = ph.counts || {};
    let people = ph.peopleAudited || 0;
    let withIssues = ph.peopleWithIssues || 0;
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
      return (placeHealth.filter === "all" || i.category === placeHealth.filter);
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
    const items = state.items.birth.filter(function (item) {
      return item.members.some(function (m) { return m.personId === personId; });
    });
    if (!items.length || !map) return false;
    // Show the full time span and every family line so the pin is on the map.
    stopPlayback();
    setCutoff(yearBounds().min);
    updateVisibility();
    const target = items.find(function (item) { return map.hasLayer(item.layer); }) || items[0];
    if (!map.hasLayer(target.layer)) target.layer.addTo(map);
    map.flyTo(target.layer.getLatLng(), Math.max(map.getZoom(), 7), { duration: 0.8 });
    window.setTimeout(function () { selectPerson(personId); }, 850);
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
    const unlockBtn = posterEl("poster-unlock");
    unlockBtn.dataset.checkout = checkout.live ? "live" : "soon";
    unlockBtn.innerHTML = checkout.live
      ? "Unlock Full-Res Poster ($19)"
      : "Unlock Full-Res Poster ($19) <small class=\"poster-soon\">Checkout opens soon</small>";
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
    lcTrack("poster_preview");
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
    lcTrack("poster_19_click");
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
      a.download = filenameFrom(response.headers.get("Content-Disposition"), ((window.__BRAND__ && window.__BRAND__.slug) || "poster") + "-poster." + format);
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
      if (flag === "unlocked") lcTrack("purchase");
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

  /* @ro-skip-end */

  /* ---------- Data loading / rendering ---------- */

  function applyData(data, opts) {
    const keep = !!(opts && opts.keepView);
    stopPlayback();
    state.data = data;
    if (!keep) resetFilters();
    else if (state.filters.gens) {
      const have = new Set(availableGenerations());
      state.filters.gens = new Set(Array.from(state.filters.gens).filter(function (g) { return have.has(g); }));
      if (!state.filters.gens.size) state.filters.gens = null;
    }
    state.byId = new Map();
    state.edgesByChild = new Map();
    (data.people || []).forEach(function (p) { if (p && p.id != null) state.byId.set(p.id, p); });
    (data.edges || []).forEach(function (e) {
      if (!e || e.kind === "life") return;
      if (!state.edgesByChild.has(e.childId)) state.edgesByChild.set(e.childId, []);
      state.edgesByChild.get(e.childId).push(e);
    });
    if (!READ_ONLY) showExampleBanner(!!data.isExampleData);
    if (!map) initMap();
    clearMapItems();
    state.keepView = keep;
    renderMapItems();
    state.keepView = false;
    configureTimeline();
    buildLegend();
    renderFilterUi();
    updateVisibility();
    if (READ_ONLY) {
      renderReadOnlySummary(data);
      miSync();
    } else {
      syncPanelFromData(data);
      renderLivingNote(data);
      renderPlaceHealth();
      renderMapSummary(data);
      syncToggleLabel();
      posterDataChanged();
    }
    map.invalidateSize();
  }

  async function loadInitialData() {
    if (window.__ANCESTRY_MAP_DATA__) return window.__ANCESTRY_MAP_DATA__; // standalone HTML
    return fetchMapData();
  }

  async function init() {
    if (READ_ONLY) {
      // Frozen snapshot: the data is embedded; no server calls, no panels.
      bindControls();
      bindCard();
      mi.pristine = JSON.parse(JSON.stringify(window.__ANCESTRY_MAP_DATA__));
      applyData(miPrepare(window.__ANCESTRY_MAP_DATA__));
      miAutoPrompt();
      return;
    }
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
    bindCard();
    bindLivingEditor();
    bindStartPanel();
    bindAuth();
    bindPlaceHealth();
    bindPoster();
    bindLegalLinks();
    applyData(data);

    const status = await detectApi();
    syncExtra();
    if (status) updateLivingFromStatus(status);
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
    exposeLandingApi(status);
  }

  /* @ro-skip-start */
  // The landing flow (web/landing.js) drives the example map through this small API.
  function exposeLandingApi(status) {
    window.lcApp = {
      isExample: function () { return !!(state.data && state.data.isExampleData) && !gedcom.loaded; },
      building: function () { return !!panel.building || !!(status && status.state === "running"); },
      playSample: function () {
        if (!state.data) return false;
        setPanelCollapsed(true, false);
        fitVisible(8);
        setCutoff(yearBounds().max);
        startPlayback();
        return true;
      },
      isPlaying: function () { return !!state.playing; },
      // Ad-clip capture (?capture=1): zoom/centre so the basemap fills the whole frame (no dark
      // bands above or below the world), centred on the ancestors' birthplaces.
      captureFill: function () {
        if (!map) return false;
        map.invalidateSize({ animate: false });
        const size = map.getSize();
        const world = L.CRS.EPSG3857;
        let z = 0;
        // Whole zoom levels only: fractional zooms scale the tiles and show seams between them.
        for (let k = 0; k <= 8; k += 1) {
          const span = Math.abs(world.latLngToPoint(L.latLng(-85.0511, 0), k).y - world.latLngToPoint(L.latLng(85.0511, 0), k).y);
          const wide = world.latLngToPoint(L.latLng(0, 180), k).x - world.latLngToPoint(L.latLng(0, -180), k).x;
          if (span >= size.y && wide >= size.x) { z = k; break; }
        }
        const pts = [];
        state.items.birth.forEach(function (item) { pts.push(item.layer.getLatLng()); });
        const c = pts.length ? L.latLngBounds(pts).getCenter() : L.latLng(30, -30);
        const cp = world.latLngToPoint(c, z);
        const top = world.latLngToPoint(L.latLng(85.0511, 0), z).y;
        const bottom = world.latLngToPoint(L.latLng(-85.0511, 0), z).y;
        const y = Math.min(Math.max(cp.y, top + size.y / 2), bottom - size.y / 2);
        map.setView(world.pointToLatLng(L.point(cp.x, y), z), z, { animate: false });
        return true;
      },
      openUpload: function () {
        stopPlayback();
        setPanelCollapsed(false, false);
        const sec = panelEl("gedcom");
        if (sec && !sec.hidden) {
          sec.scrollIntoView({ block: "start", behavior: "smooth" });
          const drop = panelEl("gedcom-drop");
          if (drop) drop.focus({ preventScroll: true });
        }
      },
    };
    if (window.lcLanding) window.lcLanding.appReady();
  }
  /* @ro-skip-end */

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
