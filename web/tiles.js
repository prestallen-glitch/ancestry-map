/* Lineage Compass: pick the Leaflet basemap tiles from the server's public tileConfig. */
(function (root) {
  "use strict";

  var OSM = {
    provider: "default",
    url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    options: {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      maxZoom: 19,
    },
  };
  // OpenStreetMap's servers reject requests with no Referer, which is what a file:// page sends.
  var ESRI = {
    provider: "esri",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
    options: {
      attribution: "Tiles &copy; Esri &mdash; Esri, DeLorme, NAVTEQ, OpenStreetMap contributors",
      maxZoom: 18,
    },
  };
  var GEOAPIFY_HOST = /^https:\/\/maps\.geoapify\.com\/v1\/tile\/[a-z0-9-]+\/\{z\}\/\{x\}\/\{y\}(@2x)?\.png\?apiKey=[A-Za-z0-9_-]+$/;

  /**
   * @param {object|null} cfg   tileConfig from /api/config or /api/auth/status
   * @param {string} protocol   window.location.protocol
   * @param {number} dpr        window.devicePixelRatio
   * @returns {{provider: string, url: string, options: object}}
   */
  function tileLayerSpec(cfg, protocol, dpr) {
    if (protocol === "file:") return ESRI;
    if (cfg && cfg.provider === "geoapify" && typeof cfg.tileUrl === "string" && GEOAPIFY_HOST.test(cfg.tileUrl)) {
      var retina = (dpr || 1) > 1 && typeof cfg.retinaUrl === "string" && GEOAPIFY_HOST.test(cfg.retinaUrl);
      return {
        provider: "geoapify",
        url: retina ? cfg.retinaUrl : cfg.tileUrl,
        options: {
          attribution: cfg.attribution ||
            'Powered by <a href="https://www.geoapify.com/" target="_blank" rel="noopener">Geoapify</a> | © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',
          maxZoom: Math.min(Number(cfg.maxZoom) || 20, 20),
        },
      };
    }
    return OSM;
  }

  // Geocoding attribution required by Geoapify's terms (shown on every map, whatever the basemap).
  var GEOCODE_ATTRIBUTION =
    'Powered by <a href="https://www.geoapify.com/" target="_blank" rel="noopener">Geoapify</a> | ' +
    '© <a href="https://openmaptiles.org/" target="_blank" rel="noopener">OpenMapTiles</a> ' +
    '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors';

  var api = { tileLayerSpec: tileLayerSpec, OSM: OSM, ESRI: ESRI, GEOCODE_ATTRIBUTION: GEOCODE_ATTRIBUTION };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.LineageCompassTiles = api;
})(typeof window !== "undefined" ? window : globalThis);
