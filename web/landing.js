/* Brand: landing flow, mobile hand-off and anonymous funnel events.
 *
 * Events carry ONLY: event name, an anonymous random session id (sessionStorage, no cookies),
 * an event id (dedupes Meta Pixel + Conversions API when those are switched on), the page path,
 * the referring site's host name, UTM tags + fbclid, and a coarse count bucket. Never names,
 * places, dates or anything from a family tree. Third-party pixels/analytics run only when the
 * server injected their config (window.__LC_TRACK__), i.e. when the site owner set the env vars.
 */
(function () {
  "use strict";

  const CFG = window.__LC_TRACK__ || {};
  const UTM_KEYS = ["utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "fbclid"];
  const META = {
    landing_view: "PageView", yes_tap: "YesTap", sample_played: "ViewContent", upload_started: "UploadStarted",
    upload_completed: "CompleteRegistration", poster_preview: "PosterPreview", poster_19_click: "InitiateCheckout",
    purchase: "Purchase", handoff_email_click: "HandoffEmail",
  };
  const META_STANDARD = { PageView: 1, ViewContent: 1, CompleteRegistration: 1, InitiateCheckout: 1, Purchase: 1 };

  function store() {
    try { return window.sessionStorage; } catch (err) { return null; }
  }

  function randomId() {
    const bytes = new Uint8Array(12);
    (window.crypto || window.msCrypto).getRandomValues(bytes);
    return Array.prototype.map.call(bytes, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }

  const ss = store();
  let memSid = null;
  function sessionId() {
    let sid = ss && ss.getItem("lc-sid");
    if (!sid) {
      sid = memSid || randomId();
      memSid = sid;
      if (ss) ss.setItem("lc-sid", sid);
    }
    return sid;
  }

  // First-touch UTM capture for this browser tab session (later visits without tags keep the first ones).
  function captureUtm() {
    const params = new URLSearchParams(window.location.search);
    const found = {};
    UTM_KEYS.forEach(function (k) {
      const v = (params.get(k) || "").trim();
      if (v) found[k] = v.slice(0, k === "fbclid" ? 500 : 150);
    });
    if (Object.keys(found).length && ss && !ss.getItem("lc-utm")) ss.setItem("lc-utm", JSON.stringify(found));
    if (!ss) return found;
    try { return JSON.parse(ss.getItem("lc-utm") || "{}"); } catch (err) { return {}; }
  }
  const utm = captureUtm();

  // Referring site: host name only, and only when it's another site.
  function referrerHost() {
    if (ss && ss.getItem("lc-ref") != null) return ss.getItem("lc-ref");
    let host = "";
    try {
      const u = new URL(document.referrer);
      if (u.host && u.host !== window.location.host) host = u.host.toLowerCase();
    } catch (err) { host = ""; }
    if (ss) ss.setItem("lc-ref", host);
    return host;
  }
  const ref = referrerHost();

  function cleanUtm() {
    const out = {};
    UTM_KEYS.forEach(function (k) {
      const v = utm[k];
      if (!v) return;
      if (k === "fbclid" ? /^[A-Za-z0-9_-]{1,500}$/.test(v) : /^[\w .\-~+%:|/{}()]{1,150}$/u.test(v) && v.indexOf("@") < 0) out[k] = v;
    });
    return out;
  }

  function track(name, extra) {
    if (!META[name]) return;
    const eid = randomId();
    const body = { event: name, sid: sessionId(), eid: eid, page: window.location.pathname.slice(0, 60) || "/" };
    if (ref) body.ref = ref;
    const u = cleanUtm();
    if (Object.keys(u).length) body.utm = u;
    if (extra && extra.count) body.count = extra.count;
    if (/^https?:$/.test(window.location.protocol)) {
      try {
        fetch("/api/event", {
          method: "POST", headers: { "Content-Type": "application/json" }, credentials: "omit",
          keepalive: true, body: JSON.stringify(body),
        }).catch(function () { /* analytics must never break the page */ });
      } catch (err) { /* ignore */ }
    }
    try {
      const metaName = META[name];
      const custom = name === "purchase" || name === "poster_19_click" ? { value: 19, currency: "USD" } : {};
      if (CFG.pixel && typeof window.fbq === "function") {
        window.fbq(META_STANDARD[metaName] ? "track" : "trackCustom", metaName, custom, { eventID: eid });
      }
      if (CFG.goatcounter && window.goatcounter && typeof window.goatcounter.count === "function") {
        window.goatcounter.count({ path: "event-" + name, title: name, event: true });
      }
      if (CFG.plausible && typeof window.plausible === "function") window.plausible(name);
    } catch (err) { /* ignore */ }
  }
  window.lcTrack = track;

  /* ---------------- mobile hand-off: email / copy / share a link ---------------- */

  function handoffUrl() {
    const u = new URL(window.location.origin + "/");
    u.searchParams.set("utm_source", "mobile_handoff");
    u.searchParams.set("utm_medium", "email");
    u.searchParams.set("skip", "1");
    return u.toString();
  }

  function bindHandoff() {
    const url = handoffUrl();
    const brandName = (window.__BRAND__ && window.__BRAND__.name) || "";
    const subject = brandName ? "Finish my " + brandName + " family map" : "Finish my family map";
    const body = "Open this on the computer that has your family-tree file (.ged, .zip or .rmtree):\n\n" + url +
      "\n\n" + (brandName ? brandName + " maps" : "Maps") + " where your ancestors were born. Free to try. Your file is processed, then deleted immediately; we never keep a copy.";
    const mailto = "mailto:?subject=" + encodeURIComponent(subject) + "&body=" + encodeURIComponent(body);
    Array.prototype.forEach.call(document.querySelectorAll("[data-handoff]"), function (box) {
      const status = box.querySelector("[data-handoff-status]");
      const mail = box.querySelector("[data-handoff-mail]");
      const copy = box.querySelector("[data-handoff-copy]");
      const share = box.querySelector("[data-handoff-share]");
      if (mail) {
        mail.href = mailto;
        mail.addEventListener("click", function () { track("handoff_email_click"); });
      }
      if (copy) copy.addEventListener("click", function () {
        const done = function () { if (status) status.textContent = "Link copied. Paste it into an email or note to yourself."; };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(url).then(done, function () { if (status) status.textContent = url; });
        } else if (status) {
          status.textContent = url;
        }
      });
      if (share && typeof navigator.share === "function") {
        share.hidden = false;
        share.addEventListener("click", function () {
          navigator.share({ title: subject, text: "Finish my family map on my computer", url: url }).catch(function () {});
        });
      }
    });
  }

  /* ---------------- animated globe with glowing arcs ---------------- */

  // Generic, illustrative migration points (major historic ports and cities). Not anyone's family data.
  const POINTS = {
    liverpool: [53.41, -2.98], hamburg: [53.55, 9.99], oslo: [59.91, 10.75], stockholm: [59.33, 18.07],
    dublin: [53.35, -6.26], naples: [40.85, 14.27], glasgow: [55.86, -4.25], amsterdam: [52.37, 4.9],
    newyork: [40.71, -74.0], boston: [42.36, -71.06], philadelphia: [39.95, -75.17], chicago: [41.88, -87.63],
    saltlake: [40.76, -111.89], stlouis: [38.63, -90.2], sanfrancisco: [37.77, -122.42], toronto: [43.65, -79.38],
    minneapolis: [44.98, -93.27], denver: [39.74, -104.99], kansascity: [39.1, -94.58], portland: [45.52, -122.68],
  };
  const ROUTES = [
    ["liverpool", "newyork"], ["oslo", "minneapolis"], ["hamburg", "stlouis"], ["dublin", "boston"],
    ["naples", "newyork"], ["stockholm", "chicago"], ["glasgow", "toronto"], ["amsterdam", "philadelphia"],
    ["newyork", "chicago"], ["chicago", "saltlake"], ["stlouis", "kansascity"], ["kansascity", "denver"],
    ["denver", "saltlake"], ["saltlake", "sanfrancisco"], ["boston", "chicago"], ["minneapolis", "portland"],
    ["liverpool", "saltlake"], ["philadelphia", "stlouis"],
  ];
  const RAD = Math.PI / 180;

  function decodeLand() {
    const raw = window.__LC_LAND__;
    if (!raw || decodeLand.cache) return decodeLand.cache || null;
    decodeLand.cache = raw.map(function (ring) {
      const out = [];
      let x = 0;
      let y = 0;
      for (let i = 0; i < ring.length; i += 2) {
        x += ring[i];
        y += ring[i + 1];
        out.push([(y / 10) * RAD, (x / 10) * RAD]);
      }
      return out;
    });
    return decodeLand.cache;
  }

  function slerp(a, b, t) {
    // Great-circle interpolation between [lat, lon] (radians).
    const ax = Math.cos(a[0]) * Math.cos(a[1]), ay = Math.cos(a[0]) * Math.sin(a[1]), az = Math.sin(a[0]);
    const bx = Math.cos(b[0]) * Math.cos(b[1]), by = Math.cos(b[0]) * Math.sin(b[1]), bz = Math.sin(b[0]);
    const d = Math.acos(Math.max(-1, Math.min(1, ax * bx + ay * by + az * bz))) || 1e-6;
    const s1 = Math.sin((1 - t) * d) / Math.sin(d), s2 = Math.sin(t * d) / Math.sin(d);
    const x = s1 * ax + s2 * bx, y = s1 * ay + s2 * by, z = s1 * az + s2 * bz;
    return [Math.atan2(z, Math.sqrt(x * x + y * y)), Math.atan2(y, x), d];
  }

  function Globe(canvas) {
    const ctx = canvas.getContext("2d");
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const routes = ROUTES.map(function (r, i) {
      const a = POINTS[r[0]], b = POINTS[r[1]];
      return { a: [a[0] * RAD, a[1] * RAD], b: [b[0] * RAD, b[1] * RAD], delay: i * 0.55 };
    });
    let w = 0, h = 0, dpr = 1, raf = 0, t0 = 0, running = false;

    function resize() {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = canvas.clientWidth;
      h = canvas.clientHeight;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }

    function frame(ts) {
      if (!t0) t0 = ts;
      const t = reduce ? 9 : (ts - t0) / 1000;
      draw(t);
      if (running && !reduce) raf = requestAnimationFrame(frame);
    }

    function draw(t) {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const mobile = w < 700;
      const r = mobile ? Math.min(w * 0.62, h * 0.42) : Math.min(w * 0.36, h * 0.62);
      const cx = mobile ? w / 2 : w * 0.66;
      const cy = mobile ? h * 0.36 : h * 0.52;
      const lon0 = (-48 + Math.sin(t * 0.06) * 22) * RAD; // gentle sway over the Atlantic
      const lat0 = 34 * RAD;
      const sinL0 = Math.sin(lat0), cosL0 = Math.cos(lat0);
      function project(lat, lon) {
        const cosc = sinL0 * Math.sin(lat) + cosL0 * Math.cos(lat) * Math.cos(lon - lon0);
        const x = Math.cos(lat) * Math.sin(lon - lon0);
        const y = cosL0 * Math.sin(lat) - sinL0 * Math.cos(lat) * Math.cos(lon - lon0);
        return [cx + r * x, cy - r * y, cosc];
      }
      // Sphere + atmosphere glow.
      const glow = ctx.createRadialGradient(cx, cy, r * 0.85, cx, cy, r * 1.25);
      glow.addColorStop(0, "rgba(212,178,106,0.20)");
      glow.addColorStop(1, "rgba(212,178,106,0)");
      ctx.fillStyle = glow;
      ctx.beginPath(); ctx.arc(cx, cy, r * 1.25, 0, Math.PI * 2); ctx.fill();
      const sea = ctx.createRadialGradient(cx - r * 0.35, cy - r * 0.4, r * 0.1, cx, cy, r);
      sea.addColorStop(0, "#2a2a33");
      sea.addColorStop(1, "#14141a");
      ctx.fillStyle = sea;
      ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fill();
      // Graticule.
      ctx.strokeStyle = "rgba(239,230,212,0.07)";
      ctx.lineWidth = 0.7;
      for (let lon = -180; lon < 180; lon += 20) {
        ctx.beginPath();
        let pen = false;
        for (let lat = -80; lat <= 80; lat += 5) {
          const p = project(lat * RAD, lon * RAD);
          if (p[2] < 0) { pen = false; continue; }
          if (pen) ctx.lineTo(p[0], p[1]); else ctx.moveTo(p[0], p[1]);
          pen = true;
        }
        ctx.stroke();
      }
      for (let lat = -60; lat <= 80; lat += 20) {
        ctx.beginPath();
        let pen = false;
        for (let lon = -180; lon <= 180; lon += 5) {
          const p = project(lat * RAD, lon * RAD);
          if (p[2] < 0) { pen = false; continue; }
          if (pen) ctx.lineTo(p[0], p[1]); else ctx.moveTo(p[0], p[1]);
          pen = true;
        }
        ctx.stroke();
      }
      // Land.
      const land = decodeLand();
      if (land) {
        ctx.fillStyle = "rgba(212,178,106,0.16)";
        ctx.strokeStyle = "rgba(212,178,106,0.42)";
        ctx.lineWidth = 0.8;
        land.forEach(function (ring) {
          let visible = 0;
          ctx.beginPath();
          for (let i = 0; i < ring.length; i++) {
            const p = project(ring[i][0], ring[i][1]);
            let x = p[0], y = p[1];
            if (p[2] < 0) { // clamp hidden points to the horizon so fills stay sane
              const dx = x - cx, dy = y - cy, len = Math.sqrt(dx * dx + dy * dy) || 1;
              x = cx + (dx / len) * r; y = cy + (dy / len) * r;
            } else visible++;
            if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
          }
          if (!visible) return;
          ctx.closePath();
          ctx.fill();
          ctx.stroke();
        });
      }
      // Arcs: each draws itself, glows, then fades, on a loop.
      const cycle = ROUTES.length * 0.55 + 4;
      ctx.lineCap = "round";
      routes.forEach(function (route) {
        const local = reduce ? 3 : ((t - route.delay) % cycle + cycle) % cycle;
        if (local < 0 || local > 7) return;
        const grow = Math.min(1, local / 2.2);
        const fade = local > 5 ? Math.max(0, 1 - (local - 5) / 2) : 1;
        const steps = 40;
        const pts = [];
        let dist = 0;
        for (let i = 0; i <= steps * grow; i++) {
          const s = slerp(route.a, route.b, i / steps);
          dist = s[2];
          const p = project(s[0], s[1]);
          const lift = 1 + Math.sin((i / steps) * Math.PI) * Math.min(0.18, dist * 0.22);
          pts.push([cx + (p[0] - cx) * lift, cy + (p[1] - cy) * lift, p[2]]);
        }
        if (pts.length < 2) return;
        [[7, 0.10], [3.5, 0.22], [1.6, 0.95]].forEach(function (pass) {
          ctx.lineWidth = pass[0];
          ctx.strokeStyle = "rgba(244,206,128," + (pass[1] * fade).toFixed(3) + ")";
          ctx.beginPath();
          let pen = false;
          pts.forEach(function (p) {
            if (p[2] < -0.05) { pen = false; return; }
            if (pen) ctx.lineTo(p[0], p[1]); else ctx.moveTo(p[0], p[1]);
            pen = true;
          });
          ctx.stroke();
        });
        const head = pts[pts.length - 1];
        const tail = pts[0];
        [tail, head].forEach(function (p, idx) {
          if (p[2] < 0) return;
          ctx.fillStyle = "rgba(255,226,160," + ((idx ? 0.95 : 0.7) * fade).toFixed(3) + ")";
          ctx.beginPath(); ctx.arc(p[0], p[1], idx ? 3 : 2.2, 0, Math.PI * 2); ctx.fill();
        });
      });
    }

    return {
      start: function () {
        if (running) return;
        running = true;
        resize();
        t0 = 0;
        raf = requestAnimationFrame(frame);
        window.addEventListener("resize", resize);
      },
      stop: function () {
        running = false;
        cancelAnimationFrame(raf);
        window.removeEventListener("resize", resize);
      },
      redraw: function () { if (!running) { resize(); draw(9); } },
    };
  }

  /* ---------------- landing flow ---------------- */

  const flow = { shown: false, decided: false, appReady: false, pendingPlay: false, globe: null, ctaTimer: 0 };

  function el(id) { return document.getElementById(id); }

  function wantsLanding() {
    const params = new URLSearchParams(window.location.search);
    if (window.location.pathname !== "/" && window.location.pathname !== "/index.html") return false;
    if (window.__ANCESTRY_MAP_DATA__ || window.__LC_READ_ONLY__) return false;
    if (params.get("skip") === "1" || params.get("capture") === "1" || params.has("poster") || params.has("auth") || params.has("auth_error")) return false;
    if (ss && ss.getItem("lc-landed")) return false;
    return true;
  }

  function markLanded() {
    if (ss) ss.setItem("lc-landed", "1");
  }

  function showLanding() {
    const box = el("landing");
    if (!box) return;
    flow.shown = true;
    box.hidden = false;
    document.body.classList.add("landing-open");
    flow.globe = Globe(el("landing-globe"));
    flow.globe.start();
    const yes = el("landing-yes");
    const touch = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
    if (yes && !touch) setTimeout(function () { try { yes.focus({ preventScroll: true }); } catch (err) { /* old browsers */ } }, 50);
  }

  function hideLanding() {
    const box = el("landing");
    if (!box || box.hidden) return;
    box.classList.add("is-leaving");
    document.body.classList.remove("landing-open");
    setTimeout(function () {
      box.hidden = true;
      box.classList.remove("is-leaving");
      if (flow.globe) flow.globe.stop();
    }, 450);
  }

  function proceed(viaYes) {
    if (flow.decided) return;
    flow.decided = true;
    markLanded();
    if (viaYes) {
      track("yes_tap");
      const ask = el("landing-ask");
      const thanks = el("landing-thanks");
      if (ask) ask.hidden = true;
      if (thanks) thanks.hidden = false;
      setTimeout(function () { hideLanding(); playExample(); }, 900);
    } else {
      hideLanding();
      playExample();
    }
  }

  function playExample() {
    if (!flow.appReady) { flow.pendingPlay = true; return; }
    const app = window.lcApp;
    if (!app || !app.isExample()) return;
    if (app.playSample()) track("sample_played");
    // "Now see yours" appears when the example finishes unfolding (or after a few seconds).
    clearTimeout(flow.ctaTimer);
    const started = Date.now();
    (function waitForEnd() {
      if (!app.isPlaying() || Date.now() - started > 9000) { showCta(); return; }
      flow.ctaTimer = setTimeout(waitForEnd, 300);
    })();
  }

  function showCta() {
    const app = window.lcApp;
    if (!app || !app.isExample()) return;
    const cta = el("see-yours");
    if (cta) cta.hidden = false;
    document.body.classList.add("has-see-yours");
  }

  function hideCta() {
    const cta = el("see-yours");
    if (cta) cta.hidden = true;
    document.body.classList.remove("has-see-yours");
  }

  function bindLanding() {
    const yes = el("landing-yes");
    const skip = el("landing-skip");
    if (yes) yes.addEventListener("click", function () { proceed(true); });
    if (skip) skip.addEventListener("click", function () { proceed(false); });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && flow.shown && !flow.decided) proceed(false);
    });
    const ctaBtn = el("see-yours-btn");
    if (ctaBtn) ctaBtn.addEventListener("click", function () {
      hideCta();
      if (window.lcApp) window.lcApp.openUpload();
    });
    const dismiss = el("see-yours-dismiss");
    if (dismiss) dismiss.addEventListener("click", hideCta);
  }

  window.lcLanding = {
    // Called by app.js once the map, panels and session status are ready.
    appReady: function () {
      flow.appReady = true;
      const app = window.lcApp;
      if (flow.shown && app && (!app.isExample() || app.building())) {
        // A returning visitor's own map (or a build in progress): go straight to it.
        flow.decided = true;
        markLanded();
        hideLanding();
        return;
      }
      if (flow.pendingPlay) { flow.pendingPlay = false; playExample(); }
      else if (!flow.shown && app && app.isExample()) {
        // Came back to the example later in the same tab: keep the invitation handy.
        showCta();
      }
    },
    mapChanged: function (isExample) {
      if (!isExample) { hideCta(); markLanded(); }
    },
  };

  function init() {
    bindHandoff();
    bindLanding();
    if (wantsLanding()) showLanding();
    if (ss && !ss.getItem("lc-viewed") && (window.location.pathname === "/" || window.location.pathname === "/index.html")) {
      ss.setItem("lc-viewed", "1");
      track("landing_view");
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
