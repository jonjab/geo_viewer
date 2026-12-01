// Los Angeles Open GeoServer & UCSB FrameFinder — Zero-Build ES6 Studio

const LA_REGIONS = {
  dtla: { name: "Downtown LA", center: [34.0522, -118.2437], zoom: 13 },
  hollywood: { name: "Hollywood", center: [34.0955, -118.3320], zoom: 13 },
  santamonica: { name: "Santa Monica & Venice", center: [34.0150, -118.4850], zoom: 13 },
  harbor: { name: "LA Harbor / San Pedro", center: [33.7490, -118.2720], zoom: 12 },
  basin: { name: "Greater LA Basin", center: [34.0350, -118.2900], zoom: 11 },
};

const BASEMAPS = {
  "osm-dark": {
    url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    attribution: "&copy; OpenStreetMap contributors",
    maxZoom: 19,
    className: "basemap-dark-filter",
  },
  "osm-standard": {
    url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    attribution: "&copy; OpenStreetMap contributors",
    maxZoom: 19,
    className: "",
  },
  "usgs-imagery": {
    url: "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}",
    attribution: "Imagery &copy; USGS The National Map",
    maxZoom: 16,
    className: "",
  },
  "usgs-topo": {
    url: "https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}",
    attribution: "Map &copy; USGS The National Map",
    maxZoom: 16,
    className: "",
  },
};

const SQL_PRESETS = {
  holc_airphotos: `SELECT h.holc_id, h.grade, h.grade_desc, COUNT(f.id) AS scanned_photos, h.geom
FROM la_holc_redlining_1939 h
JOIN ucsb_airphoto_frames f
  ON ST_Intersects(h.geom, f.geom)
WHERE h.grade = 'D' AND f.has_scan = TRUE AND f.flight_year <= 1945
GROUP BY h.id, h.holc_id, h.grade, h.grade_desc, h.geom
ORDER BY scanned_photos DESC;`,

  hood_coverage: `SELECT n.name AS neighborhood, n.area_sqkm,
       COUNT(f.id) AS total_frames,
       COUNT(f.id) FILTER (WHERE f.has_scan) AS scanned_frames,
       MIN(f.flight_year) AS earliest_year,
       n.geom
FROM la_neighborhoods n
JOIN ucsb_airphoto_frames f ON ST_Intersects(n.geom, f.geom)
GROUP BY n.id, n.name, n.area_sqkm, n.geom
HAVING COUNT(f.id) > 0
ORDER BY scanned_frames DESC
LIMIT 40;`,

  metro_faults: `SELECT s.station_name, s.stop_number, f.fault_name,
       ST_Transform(ST_Buffer(ST_Transform(s.geom, 3310), 500), 4326) AS buffer_500m
FROM la_metro_stations s
JOIN la_fault_zones f
  ON ST_Intersects(ST_Transform(ST_Buffer(ST_Transform(s.geom, 3310), 500), 4326), f.geom)
ORDER BY s.station_name;`,

  annex_1920s: `SELECT name, annex_date, annex_year, sq_mi, ordinance, geom
FROM la_historic_annexations
WHERE annex_year IS NOT NULL AND annex_year <= 1926
ORDER BY annex_year ASC;`,

  fairchild_1927: `SELECT flight_slug, frame, flight_date, scale, frame_width_m, scan_url, footprint_geom
FROM ucsb_airphoto_frames
WHERE flight_year <= 1930 AND has_scan = TRUE AND footprint_geom IS NOT NULL
ORDER BY flight_date ASC
LIMIT 120;`,
};

// Application State
const state = {
  map: null,
  basemapLayer: null,
  catalogRecords: [],
  activeLayers: [], // Ordered top (index 0) -> bottom
  selectedHighlightLayer: null,
  catFilters: { q: "", source: "", useBbox: false },
  ff: {
    yearMin: 1927,
    yearMax: 2011,
    scannedOnly: true,
    showFootprints: false,
    flightId: "",
    lastData: null,
    debounceTimer: null,
  },
  lastSqlResult: null,
  sqlLayerCounter: 0,
};

// Utilities
function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg, variant = "info", duration = 3200) {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${variant === "error" ? "toast-error" : variant === "amber" ? "toast-amber" : ""}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s";
    setTimeout(() => el.remove(), 260);
  }, duration);
}

function yearToFrameColor(year) {
  if (!year) return "#94a3b8";
  if (year <= 1935) return "#ef4444";
  if (year <= 1952) return "#f97316";
  if (year <= 1972) return "#f59e0b";
  if (year <= 1990) return "#eab308";
  return "#fde047";
}

function getMapBboxParam() {
  const b = state.map.getBounds();
  return [
    b.getWest().toFixed(5),
    b.getSouth().toFixed(5),
    b.getEast().toFixed(5),
    b.getNorth().toFixed(5),
  ].join(",");
}

function formatCoordsHud() {
  const c = state.map.getCenter();
  const z = state.map.getZoom();
  const latStr = `${Math.abs(c.lat).toFixed(4)}° ${c.lat >= 0 ? "N" : "S"}`;
  const lonStr = `${Math.abs(c.lng).toFixed(4)}° ${c.lng >= 0 ? "E" : "W"}`;
  document.getElementById("hud-coords").textContent = `${latStr}, ${lonStr} · Z${z}`;
}

// =========================================================================
// MAP INITIALIZATION
// =========================================================================
function initMap() {
  const start = LA_REGIONS.dtla;
  state.map = L.map("map", {
    center: start.center,
    zoom: start.zoom,
    zoomControl: true,
    preferCanvas: true,
  });

  setBasemap("osm-dark");

  // Selection highlight pane always above active layers
  const hlPane = state.map.createPane("highlight-pane");
  hlPane.style.zIndex = "760";
  hlPane.style.pointerEvents = "none";

  state.map.on("moveend zoomend", () => {
    formatCoordsHud();
    if (isLayerActive("ucsb-framefinder-la-live")) {
      scheduleFrameFinderRefresh(false);
    }
    if (state.catFilters.useBbox) {
      fetchCatalog();
    }
  });

  state.map.on("mousemove", (e) => {
    const z = state.map.getZoom();
    const { lat, lng } = e.latlng;
    const latStr = `${Math.abs(lat).toFixed(4)}° ${lat >= 0 ? "N" : "S"}`;
    const lonStr = `${Math.abs(lng).toFixed(4)}° ${lng >= 0 ? "E" : "W"}`;
    document.getElementById("hud-coords").textContent = `${latStr}, ${lonStr} · Z${z}`;
  });

  formatCoordsHud();
}

function setBasemap(key) {
  const cfg = BASEMAPS[key] || BASEMAPS["osm-dark"];
  if (state.basemapLayer) {
    state.map.removeLayer(state.basemapLayer);
  }
  state.basemapLayer = L.tileLayer(cfg.url, {
    attribution: cfg.attribution,
    maxNativeZoom: cfg.maxZoom || 19,
    maxZoom: 20,
    className: cfg.className || "",
  }).addTo(state.map);
  state.basemapLayer.bringToBack();
}

// =========================================================================
// SIMULTANEOUS MULTI-LAYER REGISTRY
// =========================================================================
function isLayerActive(id) {
  return state.activeLayers.some((l) => l.id === id);
}

function getLayerEntry(id) {
  return state.activeLayers.find((l) => l.id === id);
}

function ensurePane(layerId) {
  const paneName = `pane-${layerId.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
  let pane = state.map.getPane(paneName);
  if (!pane) {
    pane = state.map.createPane(paneName);
  }
  return paneName;
}

function syncLayerZIndexes() {
  const total = state.activeLayers.length;
  state.activeLayers.forEach((entry, idx) => {
    const pane = state.map.getPane(entry.paneName);
    if (pane) {
      // Index 0 sits on top
      pane.style.zIndex = String(420 + (total - idx) * 12);
    }
  });
  document.getElementById("stack-count-badge").textContent = String(total);
  document.getElementById("hud-active-count").textContent = `${total} active layer${total === 1 ? "" : "s"}`;
}

function registerLayer(entry, insertTop = true) {
  if (isLayerActive(entry.id)) {
    removeLayer(entry.id);
  }
  if (insertTop) {
    state.activeLayers.unshift(entry);
  } else {
    state.activeLayers.push(entry);
  }
  if (entry.visible && entry.leafletLayer) {
    entry.leafletLayer.addTo(state.map);
  }
  applyLayerVisuals(entry);
  syncLayerZIndexes();
  renderActiveLayersStack();
  renderCatalogList();
}

function createAllmapsWarpedLayer(annotationUrl, paneName, opacity) {
  if (!window.Allmaps || !window.Allmaps.WarpedMapLayer) {
    throw new Error("@allmaps/leaflet failed to load");
  }
  return new window.Allmaps.WarpedMapLayer(annotationUrl, {
    pane: paneName,
    opacity,
    interactive: false,
  });
}

function removeLayer(id) {
  const idx = state.activeLayers.findIndex((l) => l.id === id);
  if (idx === -1) return;
  const [entry] = state.activeLayers.splice(idx, 1);
  if (entry.leafletLayer) {
    if (state.map.hasLayer(entry.leafletLayer)) {
      state.map.removeLayer(entry.leafletLayer);
    }
    if (entry.sourceType === "allmaps") {
      try {
        entry.leafletLayer.resizeObserver?.disconnect();
        entry.leafletLayer.gl?.getExtension("WEBGL_lose_context")?.loseContext();
      } catch (_e) {
        // non-fatal cleanup
      }
    }
  }
  if (id === "ucsb-framefinder-la-live") {
    document.getElementById("ff-active-toggle").checked = false;
  }
  syncLayerZIndexes();
  renderActiveLayersStack();
  renderCatalogList();
}

function moveLayer(id, delta) {
  const idx = state.activeLayers.findIndex((l) => l.id === id);
  if (idx === -1) return;
  const nextIdx = idx + delta;
  if (nextIdx < 0 || nextIdx >= state.activeLayers.length) return;
  const [item] = state.activeLayers.splice(idx, 1);
  state.activeLayers.splice(nextIdx, 0, item);
  syncLayerZIndexes();
  renderActiveLayersStack();
}

function toggleLayerVisibility(id) {
  const entry = getLayerEntry(id);
  if (!entry) return;
  entry.visible = !entry.visible;
  if (entry.leafletLayer) {
    if (entry.sourceType === "allmaps" && entry.leafletLayer.container) {
      entry.leafletLayer.container.style.display = entry.visible ? "" : "none";
      if (entry.visible) {
        applyLayerVisuals(entry);
      }
    } else if (entry.visible) {
      entry.leafletLayer.addTo(state.map);
      applyLayerVisuals(entry);
    } else if (state.map.hasLayer(entry.leafletLayer)) {
      state.map.removeLayer(entry.leafletLayer);
    }
  }
  if (id === "ucsb-framefinder-la-live") {
    document.getElementById("ff-active-toggle").checked = entry.visible;
  }
  renderActiveLayersStack();
}

function setLayerOpacity(id, opacity) {
  const entry = getLayerEntry(id);
  if (!entry) return;
  entry.opacity = Math.max(0, Math.min(1, opacity));
  applyLayerVisuals(entry);
}

function setLayerColor(id, hexColor) {
  const entry = getLayerEntry(id);
  if (!entry) return;
  entry.color = hexColor;
  entry.customColor = true;
  applyLayerVisuals(entry);
}

function applyLayerVisuals(entry) {
  const layer = entry.leafletLayer;
  if (!layer) return;

  // TileLayer, WMS, ImageOverlay
  if (typeof layer.setOpacity === "function") {
    layer.setOpacity(entry.opacity);
    return;
  }

  // GeoJSON / LayerGroup styling
  const applySubLayer = (sub) => {
    if (typeof sub.setOpacity === "function") {
      sub.setOpacity(entry.opacity);
      return;
    }
    if (typeof sub.setStyle === "function") {
      const feat = sub.feature;
      const geomType = feat?.geometry?.type || "";
      let stroke = entry.color || "#38bdf8";
      let fill = entry.color || "#38bdf8";

      if (!entry.customColor) {
        if (entry.categorical === "holc" && feat?.properties?.fill_color) {
          stroke = feat.properties.fill_color;
          fill = feat.properties.fill_color;
        } else if (entry.categorical === "metro_line" && feat?.properties?.line_color) {
          stroke = feat.properties.line_color;
          fill = feat.properties.line_color;
        } else if (entry.sourceType === "framefinder" && feat?.properties) {
          const yrColor = yearToFrameColor(feat.properties.flight_year);
          stroke = feat.properties.has_scan ? "#ffffff" : yrColor;
          fill = yrColor;
        }
      }

      if (geomType.includes("Line")) {
        sub.setStyle({
          color: stroke,
          opacity: entry.opacity,
          weight: entry.weight || 3.2,
        });
      } else if (sub instanceof L.CircleMarker) {
        sub.setStyle({
          color: stroke,
          fillColor: fill,
          opacity: entry.opacity,
          fillOpacity: Math.min(0.95, entry.opacity * 0.88),
        });
      } else {
        sub.setStyle({
          color: stroke,
          fillColor: fill,
          opacity: Math.min(1, entry.opacity + 0.25),
          fillOpacity: entry.opacity * 0.55,
          weight: entry.weight || 1.4,
        });
      }
    } else if (typeof sub.eachLayer === "function") {
      sub.eachLayer(applySubLayer);
    }
  };

  if (typeof layer.eachLayer === "function") {
    layer.eachLayer(applySubLayer);
  }
}

function zoomToBbox(bbox) {
  if (!bbox || bbox.length !== 4) return;
  const [w, s, e, n] = bbox;
  state.map.fitBounds(
    [
      [s, w],
      [n, e],
    ],
    { padding: [28, 28], maxZoom: 16 }
  );
}

function renderActiveLayersStack() {
  const list = document.getElementById("active-layers-list");
  if (!state.activeLayers.length) {
    list.innerHTML = `<div class="empty-state">No active layers. Add PostGIS, FrameFinder, or Allmaps layers from the left panel.</div>`;
    return;
  }

  list.innerHTML = state.activeLayers
    .map((layer, idx) => {
      const pct = Math.round(layer.opacity * 100);
      const supportsColor = ["postgis", "remote_geojson", "sql", "framefinder"].includes(layer.sourceType);
      return `
        <div class="layer-card ${layer.visible ? "" : "hidden-layer"}" data-layer-id="${escapeHtml(layer.id)}">
          <div class="layer-card-top">
            <div class="layer-card-title-wrap">
              <input type="checkbox" class="layer-eye" ${layer.visible ? "checked" : ""} title="Toggle visibility" />
              <div>
                <div class="layer-card-title">${escapeHtml(layer.title)}</div>
                <div class="card-badges" style="margin-top:3px; margin-bottom:0;">
                  <span class="tag tag-${escapeHtml(layer.sourceType)}">${escapeHtml(layer.sourceType)}</span>
                  <span class="tag tag-public">PUBLIC</span>
                </div>
              </div>
            </div>
            <div class="layer-card-tools">
              <button class="icon-btn move-up-btn" ${idx === 0 ? "disabled" : ""} title="Bring forward (z-index +)">▲</button>
              <button class="icon-btn move-down-btn" ${idx === state.activeLayers.length - 1 ? "disabled" : ""} title="Send backward (z-index -)">▼</button>
              ${layer.bbox ? `<button class="icon-btn zoom-btn" title="Zoom to layer extent">⌖</button>` : ""}
              <button class="icon-btn danger remove-btn" title="Remove layer">✕</button>
            </div>
          </div>
          <div class="layer-card-controls">
            <div class="opacity-wrap">
              <span>Opacity</span>
              <input type="range" class="layer-opacity-slider" min="0" max="100" value="${pct}" />
              <span class="opacity-val">${pct}%</span>
            </div>
            ${
              supportsColor
                ? `<input type="color" class="color-picker layer-color-input" value="${escapeHtml(layer.color || "#38bdf8")}" title="Override vector color" />`
                : ""
            }
          </div>
        </div>
      `;
    })
    .join("");

  list.querySelectorAll(".layer-card").forEach((card) => {
    const id = card.dataset.layerId;
    card.querySelector(".layer-eye").addEventListener("change", () => toggleLayerVisibility(id));
    card.querySelector(".move-up-btn").addEventListener("click", () => moveLayer(id, -1));
    card.querySelector(".move-down-btn").addEventListener("click", () => moveLayer(id, 1));
    card.querySelector(".remove-btn").addEventListener("click", () => removeLayer(id));
    const zBtn = card.querySelector(".zoom-btn");
    if (zBtn) {
      zBtn.addEventListener("click", () => {
        const entry = getLayerEntry(id);
        if (entry?.bbox) zoomToBbox(entry.bbox);
      });
    }
    const opSlider = card.querySelector(".layer-opacity-slider");
    const opVal = card.querySelector(".opacity-val");
    opSlider.addEventListener("input", (e) => {
      const v = Number(e.target.value);
      opVal.textContent = `${v}%`;
      setLayerOpacity(id, v / 100);
    });
    const colPicker = card.querySelector(".layer-color-input");
    if (colPicker) {
      colPicker.addEventListener("input", (e) => setLayerColor(id, e.target.value));
    }
  });
}

// =========================================================================
// LOADING LAYERS FROM CATALOG / ALLMAPS / POSTGIS / FRAMEFINDER
// =========================================================================
async function toggleCatalogLayer(record) {
  if (isLayerActive(record.id)) {
    removeLayer(record.id);
    showToast(`Removed "${record.dct_title_s}"`);
    return;
  }

  if (record.layer_source_type === "framefinder") {
    document.getElementById("ff-active-toggle").checked = true;
    await refreshFrameFinder(false);
    return;
  }

  const paneName = ensurePane(record.id);
  const style = record.default_style || {};
  const refs = record.dct_references_s || {};

  try {
    let leafletLayer = null;

    if (record.layer_source_type === "allmaps") {
      const mapId = style.allmaps_id;
      const annotationUrl =
        refs["https://allmaps.org/annotation"] ||
        `https://annotations.allmaps.org/maps/${mapId}`;
      leafletLayer = createAllmapsWarpedLayer(
        annotationUrl,
        paneName,
        style.opacity ?? 0.82
      );
    } else if (record.layer_source_type === "wms") {
      const wmsUrl = refs["http://www.opengis.net/def/serviceType/ogc/wms"];
      const wmsLayers = refs["urn:wms:layers"] || "0";
      leafletLayer = L.tileLayer.wms(wmsUrl, {
        pane: paneName,
        layers: wmsLayers,
        format: "image/png",
        transparent: true,
        opacity: style.opacity ?? 0.72,
        attribution: record.dct_provenance_s,
      });
    } else if (record.layer_source_type === "xyz") {
      const xyzUrl = refs["https://schema.org/DownloadAction"];
      leafletLayer = L.tileLayer(xyzUrl, {
        pane: paneName,
        maxZoom: 19,
        opacity: style.opacity ?? 0.6,
        attribution: record.dct_provenance_s,
      });
    } else if (
      record.layer_source_type === "postgis" ||
      record.layer_source_type === "remote_geojson"
    ) {
      const geojsonUrl = refs["http://geojson.org/geojson-spec.html"];
      showToast(`Loading ${record.dct_title_s}…`, "info", 1600);
      const resp = await fetch(geojsonUrl);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const geojson = await resp.json();
      leafletLayer = buildVectorGeoJSONLayer(geojson, {
        paneName,
        color: style.color || "#38bdf8",
        opacity: style.opacity ?? 0.65,
        weight: style.weight || 1.8,
        radius: style.radius || 5,
        categorical: style.categorical || null,
        layerTitle: record.dct_title_s,
      });
    }

    if (!leafletLayer) {
      throw new Error("Unsupported layer source type");
    }

    registerLayer({
      id: record.id,
      title: record.dct_title_s,
      sourceType: record.layer_source_type,
      visible: true,
      opacity: style.opacity ?? 0.75,
      color: style.color || "#38bdf8",
      customColor: false,
      weight: style.weight || 1.8,
      categorical: style.categorical || null,
      bbox: record.bbox_array || null,
      paneName,
      leafletLayer,
    });
    showToast(`Added "${record.dct_title_s}"`);
  } catch (err) {
    showToast(`Failed to load layer: ${err.message}`, "error");
  }
}

function buildVectorGeoJSONLayer(geojson, opts) {
  return L.geoJSON(geojson, {
    pane: opts.paneName,
    pointToLayer: (feature, latlng) => {
      return L.circleMarker(latlng, {
        pane: opts.paneName,
        radius: opts.radius || 5,
        color: "#ffffff",
        fillColor: opts.color || "#06b6d4",
        weight: 1.2,
        opacity: opts.opacity ?? 0.9,
        fillOpacity: (opts.opacity ?? 0.9) * 0.85,
      });
    },
    style: (feature) => {
      const gtype = feature?.geometry?.type || "";
      let stroke = opts.color || "#38bdf8";
      let fill = opts.color || "#38bdf8";
      if (opts.categorical === "holc" && feature.properties?.fill_color) {
        stroke = feature.properties.fill_color;
        fill = feature.properties.fill_color;
      } else if (opts.categorical === "metro_line" && feature.properties?.line_color) {
        stroke = feature.properties.line_color;
      }
      if (gtype.includes("Line")) {
        return { color: stroke, weight: opts.weight || 3.2, opacity: opts.opacity ?? 0.9 };
      }
      return {
        color: stroke,
        fillColor: fill,
        weight: opts.weight || 1.4,
        opacity: Math.min(1, (opts.opacity ?? 0.6) + 0.2),
        fillOpacity: (opts.opacity ?? 0.6) * 0.55,
      };
    },
    onEachFeature: (feature, layer) => {
      layer.on("click", (ev) => {
        L.DomEvent.stopPropagation(ev);
        highlightFeatureGeometry(feature.geometry);
        renderVectorInspector(opts.layerTitle, feature.properties || {});
      });
    },
  });
}

function highlightFeatureGeometry(geometry) {
  if (state.selectedHighlightLayer && state.map.hasLayer(state.selectedHighlightLayer)) {
    state.map.removeLayer(state.selectedHighlightLayer);
  }
  if (!geometry) return;
  state.selectedHighlightLayer = L.geoJSON(geometry, {
    pane: "highlight-pane",
    pointToLayer: (_, latlng) =>
      L.circleMarker(latlng, {
        pane: "highlight-pane",
        radius: 10,
        color: "#38bdf8",
        fillColor: "#38bdf8",
        fillOpacity: 0.25,
        weight: 2.5,
      }),
    style: {
      color: "#38bdf8",
      weight: 3,
      dashArray: "6 4",
      fillColor: "#38bdf8",
      fillOpacity: 0.14,
    },
  }).addTo(state.map);
}

// =========================================================================
// UCSB AERIAL PHOTOGRAPHY FRAMEFINDER ENGINE
// =========================================================================
function scheduleFrameFinderRefresh(live = false) {
  clearTimeout(state.ff.debounceTimer);
  state.ff.debounceTimer = setTimeout(() => refreshFrameFinder(live), 260);
}

async function refreshFrameFinder(live = false) {
  const isEnabled = document.getElementById("ff-active-toggle").checked;
  if (!isEnabled && !live) return;

  const params = new URLSearchParams({
    bbox: getMapBboxParam(),
    year_min: String(state.ff.yearMin),
    year_max: String(state.ff.yearMax),
    scanned_only: String(state.ff.scannedOnly),
    footprints: String(state.ff.showFootprints),
    live: String(live),
    limit: "1000",
  });
  if (state.ff.flightId.trim()) {
    params.set("flight_id", state.ff.flightId.trim());
  }

  const liveBtn = document.getElementById("ff-live-query-btn");
  if (live) {
    liveBtn.disabled = true;
    liveBtn.textContent = "Querying UCSB ArcGIS Live…";
  }

  try {
    const resp = await fetch(`/api/framefinder/query?${params.toString()}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    state.ff.lastData = data;

    document.getElementById("ff-count-badge").textContent = String(data.count);
    document.getElementById("ff-viewport-stats").textContent = `${data.count} frames · ${data.flights.length} flights`;

    renderFrameFinderDecadeBars(data.decades || []);
    renderFrameFinderFlightsList(data.flights || []);
    renderFrameFinderMapLayer(data);

    if (live) {
      showToast(`UCSB Live Query complete: ${data.count} frames in viewport`, "amber");
    }
  } catch (err) {
    showToast(`FrameFinder query error: ${err.message}`, "error");
  } finally {
    if (live) {
      liveBtn.disabled = false;
      liveBtn.textContent = "Query Live UCSB Service in Viewport";
    }
  }
}

function renderFrameFinderMapLayer(data) {
  const layerId = "ucsb-framefinder-la-live";
  const existing = getLayerEntry(layerId);
  const paneName = ensurePane(layerId);
  const opacity = existing ? existing.opacity : 0.92;
  const customColor = existing ? existing.customColor : false;
  const color = existing ? existing.color : "#f59e0b";
  const visible = existing ? existing.visible : true;

  const group = L.layerGroup();

  // Optional 9x9 ground footprints underneath points
  if (state.ff.showFootprints && data.footprints?.features?.length) {
    const fpLayer = L.geoJSON(data.footprints, {
      pane: paneName,
      style: (f) => {
        const c = customColor ? color : yearToFrameColor(f.properties.flight_year);
        return {
          color: c,
          fillColor: c,
          weight: 1,
          opacity: opacity * 0.75,
          fillOpacity: opacity * 0.12,
        };
      },
      onEachFeature: (f, l) => {
        l.on("click", (ev) => {
          L.DomEvent.stopPropagation(ev);
          inspectAirPhotoFrame(f);
        });
      },
    });
    group.addLayer(fpLayer);
  }

  // Centerpoints
  const ptsLayer = L.geoJSON(data, {
    pane: paneName,
    pointToLayer: (feature, latlng) => {
      const p = feature.properties;
      const fill = customColor ? color : yearToFrameColor(p.flight_year);
      return L.circleMarker(latlng, {
        pane: paneName,
        radius: p.has_scan ? 6 : 4,
        color: p.has_scan ? "#ffffff" : "#0b0f17",
        weight: p.has_scan ? 1.5 : 1,
        fillColor: fill,
        opacity,
        fillOpacity: opacity * 0.9,
      });
    },
    onEachFeature: (feature, layer) => {
      const p = feature.properties;
      layer.bindTooltip(
        `<div class="mono"><strong>${escapeHtml(p.flight_slug)}</strong> · Frame ${escapeHtml(p.frame)}<br/>${escapeHtml(p.flight_date || "Undated")} · 1:${(p.scale || 0).toLocaleString()} ${p.has_scan ? "· ⬇ TIF" : ""}</div>`,
        { direction: "top", offset: [0, -6] }
      );
      layer.on("click", (ev) => {
        L.DomEvent.stopPropagation(ev);
        inspectAirPhotoFrame(feature);
      });
    },
  });
  group.addLayer(ptsLayer);

  if (existing) {
    if (existing.leafletLayer && state.map.hasLayer(existing.leafletLayer)) {
      state.map.removeLayer(existing.leafletLayer);
    }
    existing.leafletLayer = group;
    if (visible) {
      group.addTo(state.map);
    }
    syncLayerZIndexes();
  } else {
    registerLayer(
      {
        id: layerId,
        title: "UCSB Aerial Photo FrameFinder (Los Angeles)",
        sourceType: "framefinder",
        visible: true,
        opacity,
        color,
        customColor,
        bbox: [-118.56, 33.72, -118.12, 34.22],
        paneName,
        leafletLayer: group,
      },
      true
    );
  }
}

function renderFrameFinderDecadeBars(decades) {
  const container = document.getElementById("ff-decade-bars");
  if (!decades.length) {
    container.innerHTML = `<div class="muted mono" style="font-size:10px; padding:6px;">No dated flights in view</div>`;
    return;
  }
  const maxCnt = Math.max(...decades.map((d) => d.cnt), 1);
  container.innerHTML = decades
    .map((d) => {
      const hPct = Math.max(12, Math.round((d.cnt / maxCnt) * 100));
      const c = yearToFrameColor(d.decade + 5);
      return `
        <div class="decade-bar-col" data-decade="${d.decade}" title="${d.decade}s: ${d.cnt} frames (${d.scanned_cnt} scanned) — Click to filter">
          <div class="decade-bar-fill" style="height:${hPct}%; background:${c};"></div>
          <span class="decade-bar-lbl">${String(d.decade).slice(2)}s</span>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".decade-bar-col").forEach((col) => {
    col.addEventListener("click", () => {
      const dec = Number(col.dataset.decade);
      state.ff.yearMin = dec;
      state.ff.yearMax = dec + 9;
      document.getElementById("ff-year-min").value = String(state.ff.yearMin);
      document.getElementById("ff-year-max").value = String(state.ff.yearMax);
      document.getElementById("ff-year-readout").textContent = `${state.ff.yearMin} – ${state.ff.yearMax}`;
      refreshFrameFinder(false);
    });
  });
}

function renderFrameFinderFlightsList(flights) {
  const list = document.getElementById("ff-flights-list");
  if (!flights.length) {
    list.innerHTML = `<div class="empty-state">No UCSB flights match the current filter/viewport. Try widening the year slider or clicking <strong>Query Live UCSB Service</strong>.</div>`;
    return;
  }
  list.innerHTML = flights
    .map((f) => {
      const isSelected = state.ff.flightId.toLowerCase() === f.flight_slug.toLowerCase();
      const dotColor = yearToFrameColor(f.year);
      return `
        <div class="flight-item ${isSelected ? "active" : ""}" data-flight="${escapeHtml(f.flight_slug)}">
          <div class="flight-item-top">
            <span class="flight-id">
              <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${dotColor};margin-right:5px;"></span>
              ${escapeHtml(f.flight_slug)}
            </span>
            <span class="tag ${f.scanned > 0 ? "tag-framefinder" : "tag-wms"}">${f.scanned}/${f.frames} scanned</span>
          </div>
          <div class="flight-meta">
            <span>Year: ${f.year || "N/A"}</span>
            <span>Scale: 1:${(f.scale || 0).toLocaleString()}</span>
          </div>
        </div>
      `;
    })
    .join("");

  list.querySelectorAll(".flight-item").forEach((item) => {
    item.addEventListener("click", () => {
      const slug = item.dataset.flight;
      if (state.ff.flightId === slug) {
        state.ff.flightId = "";
      } else {
        state.ff.flightId = slug;
      }
      document.getElementById("ff-flight-input").value = state.ff.flightId;
      refreshFrameFinder(false);
    });
  });
}

function inspectAirPhotoFrame(feature) {
  const p = feature.properties;
  const [lon, lat] = feature.geometry.type === "Point"
    ? feature.geometry.coordinates
    : [
        (p.footprint_bbox[0] + p.footprint_bbox[2]) / 2,
        (p.footprint_bbox[1] + p.footprint_bbox[3]) / 2,
      ];

  // Draw the estimated 9x9 ground coverage polygon as the highlight
  const [w, s, e, n] = p.footprint_bbox;
  highlightFeatureGeometry({
    type: "Polygon",
    coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
  });

  const widthKm = ((p.frame_width_m || 2000) / 1000).toFixed(2);
  const previewApiUrl = p.scan_url
    ? `/api/framefinder/preview?url=${encodeURIComponent(p.scan_url)}&size=960&v=2`
    : null;

  const body = document.getElementById("inspector-body");
  body.innerHTML = `
    <div class="inspector-header">
      <div class="card-badges">
        <span class="tag tag-framefinder">UCSB MIL FrameFinder</span>
        <span class="tag tag-public">PUBLIC</span>
        ${p.has_scan ? `<span class="tag tag-postgis">FREE TIF SCAN</span>` : `<span class="tag tag-wms">PRINT ONLY</span>`}
      </div>
      <h3>Flight ${escapeHtml(p.flight_slug)} · Frame ${escapeHtml(p.frame)}</h3>
    </div>

    ${
      previewApiUrl
        ? `
      <div class="preview-box" id="airphoto-preview-box">
        <div class="preview-loading">Rendering UCSB .TIF scan via PostGIS GeoServer…</div>
      </div>
      <div class="inspector-actions">
        <button id="drape-airphoto-btn" class="btn btn-amber btn-sm">Drape Photo on Map</button>
        <a href="${escapeHtml(p.scan_url)}" target="_blank" rel="noopener" class="btn btn-secondary btn-sm">Download .TIF ↗</a>
        <a href="${escapeHtml(p.report_url)}" target="_blank" rel="noopener" class="btn btn-ghost btn-sm">MIL Report ↗</a>
      </div>
    `
        : `
      <div class="inspector-actions">
        <a href="${escapeHtml(p.report_url)}" target="_blank" rel="noopener" class="btn btn-secondary btn-sm">Open UCSB MIL Flight Report ↗</a>
      </div>
    `
    }

    <table class="kv-table">
      <tr><th>Flight ID</th><td>${escapeHtml(p.flight_slug)} (${escapeHtml(p.flight_id)})</td></tr>
      <tr><th>Frame</th><td>${escapeHtml(p.frame)}</td></tr>
      <tr><th>Flight Date</th><td>${escapeHtml(p.flight_date || "Unknown")}</td></tr>
      <tr><th>Scale</th><td>1:${(p.scale || 0).toLocaleString()}</td></tr>
      <tr><th>Est. 9×9" Coverage</th><td>${widthKm} km × ${widthKm} km</td></tr>
      <tr><th>Centerpoint</th><td>${lat.toFixed(5)}, ${lon.toFixed(5)}</td></tr>
      <tr><th>UCSB MIL Held</th><td>${escapeHtml(p.held_at_ucsb || "YES")}</td></tr>
      <tr><th>Catalog Report</th><td><a href="${escapeHtml(p.report_url)}" target="_blank" rel="noopener">mil.library.ucsb.edu ↗</a></td></tr>
    </table>
  `;

  if (previewApiUrl) {
    const img = new Image();
    img.alt = `UCSB Aerial Photo ${p.flight_slug} Frame ${p.frame}`;
    img.onload = () => {
      const box = document.getElementById("airphoto-preview-box");
      if (box) {
        box.innerHTML = "";
        box.appendChild(img);
      }
    };
    img.onerror = () => {
      const box = document.getElementById("airphoto-preview-box");
      if (box) {
        box.innerHTML = `<div class="preview-loading" style="color:#fb7185;">Could not transcode .TIF preview; use Download .TIF link below.</div>`;
      }
    };
    img.src = previewApiUrl;

    document.getElementById("drape-airphoto-btn").addEventListener("click", () => {
      const drapeId = `drape-${p.flight_slug}-${p.frame}`.replace(/[^a-zA-Z0-9_-]/g, "_");
      const paneName = ensurePane(drapeId);
      const bounds = [
        [s, w],
        [n, e],
      ];
      const overlay = L.imageOverlay(previewApiUrl, bounds, {
        pane: paneName,
        opacity: 0.78,
        interactive: false,
      });
      registerLayer(
        {
          id: drapeId,
          title: `Air Photo Overlay: ${p.flight_slug} #${p.frame} (${p.flight_year || ""})`,
          sourceType: "framefinder",
          visible: true,
          opacity: 0.78,
          bbox: [w, s, e, n],
          paneName,
          leafletLayer: overlay,
        },
        true
      );
      zoomToBbox([w, s, e, n]);
      showToast(`Draped ${p.flight_slug} #${p.frame} onto Los Angeles footprint`, "amber");
    });
  }
}

function renderVectorInspector(layerTitle, props) {
  const entries = Object.entries(props).filter(
    ([k, v]) => v !== null && v !== "" && !k.startsWith("__")
  );
  const body = document.getElementById("inspector-body");
  body.innerHTML = `
    <div class="inspector-header">
      <div class="card-badges">
        <span class="tag tag-postgis">Vector Feature</span>
        <span class="tag tag-public">PUBLIC</span>
      </div>
      <h3>${escapeHtml(layerTitle)}</h3>
    </div>
    <table class="kv-table">
      ${entries
        .map(([k, v]) => {
          const sv = String(v);
          const cell =
            sv.startsWith("http://") || sv.startsWith("https://")
              ? `<a href="${escapeHtml(sv)}" target="_blank" rel="noopener">${escapeHtml(sv)}</a>`
              : escapeHtml(sv);
          return `<tr><th>${escapeHtml(k)}</th><td>${cell}</td></tr>`;
        })
        .join("")}
    </table>
  `;
}

// =========================================================================
// GEOBLACKLIGHT PUBLIC CATALOG
// =========================================================================
async function fetchCatalog() {
  const params = new URLSearchParams();
  if (state.catFilters.q) params.set("q", state.catFilters.q);
  if (state.catFilters.source) params.set("source", state.catFilters.source);
  if (state.catFilters.useBbox && state.map) params.set("bbox", getMapBboxParam());

  try {
    const resp = await fetch(`/api/catalog?${params.toString()}`);
    const data = await resp.json();
    state.catalogRecords = data.records || [];
    document.getElementById("cat-count-badge").textContent = String(data.total || 0);
    renderCatalogList();
  } catch (err) {
    showToast(`Failed to load catalog: ${err.message}`, "error");
  }
}

function renderCatalogList() {
  const list = document.getElementById("catalog-list");
  if (!state.catalogRecords.length) {
    list.innerHTML = `<div class="empty-state">No public GeoBlacklight records match your filters.</div>`;
    return;
  }

  list.innerHTML = state.catalogRecords
    .map((rec) => {
      const loaded = isLayerActive(rec.id);
      return `
        <div class="catalog-card ${loaded ? "loaded" : ""}" data-rec-id="${escapeHtml(rec.id)}">
          <div class="card-badges">
            <span class="tag tag-${escapeHtml(rec.layer_source_type)}">${escapeHtml(rec.layer_source_type)}</span>
            <span class="tag tag-public">${escapeHtml(rec.dct_accessRights_s)}</span>
            ${rec.solr_year_i ? `<span class="tag tag-year">${rec.solr_year_i}</span>` : ""}
            <span class="tag tag-year">${escapeHtml(rec.layer_geom_type_s)}</span>
          </div>
          <div class="catalog-title">${escapeHtml(rec.dct_title_s)}</div>
          <div class="catalog-desc">${escapeHtml(rec.dct_description_s || "")}</div>
          <div class="catalog-footer">
            <span class="catalog-prov">${escapeHtml(rec.dct_provenance_s)}</span>
            <div class="card-actions">
              ${rec.bbox_array ? `<button class="btn btn-ghost btn-sm cat-zoom-btn" title="Zoom to extent">⌖</button>` : ""}
              <button class="btn ${loaded ? "btn-danger" : "btn-primary"} btn-sm cat-toggle-btn">
                ${loaded ? "Remove" : "+ Add"}
              </button>
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  list.querySelectorAll(".catalog-card").forEach((card) => {
    const rec = state.catalogRecords.find((r) => r.id === card.dataset.recId);
    if (!rec) return;
    card.querySelector(".cat-toggle-btn").addEventListener("click", () => toggleCatalogLayer(rec));
    const zBtn = card.querySelector(".cat-zoom-btn");
    if (zBtn) {
      zBtn.addEventListener("click", () => zoomToBbox(rec.bbox_array));
    }
  });
}

// =========================================================================
// ALLMAPS IIIF DISCOVERY & RESOLVER (@allmaps/leaflet WebGL)
// =========================================================================
async function discoverAllmapsAtCenter() {
  const c = state.map.getCenter();
  const btn = document.getElementById("allmaps-discover-btn");
  btn.disabled = true;
  btn.textContent = "Searching annotations.allmaps.org…";
  try {
    const resp = await fetch(`/api/allmaps/search?lat=${c.lat.toFixed(5)}&lon=${c.lng.toFixed(5)}&limit=15`);
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    const maps = data.maps || [];
    document.getElementById("allmaps-discover-count").textContent = String(maps.length);
    renderDiscoveredAllmaps(maps);
    showToast(`Found ${maps.length} georeferenced IIIF maps at map center`);
  } catch (err) {
    showToast(`Allmaps discovery failed: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Discover Allmaps at Map Center";
  }
}

function renderDiscoveredAllmaps(maps) {
  const list = document.getElementById("allmaps-discover-list");
  if (!maps.length) {
    list.innerHTML = `<div class="empty-state">No georeferenced Allmaps maps intersect this point. Pan over Downtown LA, Hollywood, or Santa Monica and try again.</div>`;
    return;
  }

  list.innerHTML = maps
    .map((m) => {
      const lid = `allmaps-${m.allmaps_id}`;
      const loaded = isLayerActive(lid);
      return `
        <div class="catalog-card ${loaded ? "loaded" : ""}" data-mid="${escapeHtml(m.allmaps_id)}">
          <div class="card-badges">
            <span class="tag tag-allmaps">ALLMAPS IIIF</span>
            <span class="tag tag-public">PUBLIC</span>
            <span class="tag tag-year">${m.gcp_count} GCPs</span>
          </div>
          <div class="catalog-title">${escapeHtml(m.title)}</div>
          <div class="catalog-desc mono" style="font-size:10.5px;">ID: ${escapeHtml(m.allmaps_id)} · ${escapeHtml(m.institution)}</div>
          <div class="catalog-footer">
            <a href="${escapeHtml(m.annotation_url)}" target="_blank" rel="noopener" class="btn-link">Annotation ↗</a>
            <div class="card-actions">
              <button class="btn btn-ghost btn-sm am-zoom-btn">⌖</button>
              <button class="btn ${loaded ? "btn-danger" : "btn-primary"} btn-sm am-add-btn">
                ${loaded ? "Remove" : "+ Add"}
              </button>
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  list.querySelectorAll(".catalog-card").forEach((card) => {
    const m = maps.find((item) => item.allmaps_id === card.dataset.mid);
    if (!m) return;
    card.querySelector(".am-zoom-btn").addEventListener("click", () => zoomToBbox(m.bbox));
    card.querySelector(".am-add-btn").addEventListener("click", () => {
      const lid = `allmaps-${m.allmaps_id}`;
      if (isLayerActive(lid)) {
        removeLayer(lid);
      } else {
        addAllmapsLayer(m);
      }
      renderDiscoveredAllmaps(maps);
    });
  });
}

function addAllmapsLayer(m) {
  const lid = `allmaps-${m.allmaps_id}`;
  const paneName = ensurePane(lid);
  const annotationUrl =
    m.annotation_url || `https://annotations.allmaps.org/maps/${m.allmaps_id}`;
  try {
    const warpedLayer = createAllmapsWarpedLayer(annotationUrl, paneName, 0.84);
    registerLayer(
      {
        id: lid,
        title: m.title,
        sourceType: "allmaps",
        visible: true,
        opacity: 0.84,
        bbox: m.bbox,
        paneName,
        leafletLayer: warpedLayer,
      },
      true
    );
    showToast(`Loaded Allmaps IIIF layer "${m.title}"`);
  } catch (err) {
    showToast(`Failed to load Allmaps layer: ${err.message}`, "error");
  }
}

async function resolveCustomAllmaps() {
  const input = document.getElementById("allmaps-url-input");
  const msg = document.getElementById("allmaps-resolve-msg");
  const val = input.value.trim();
  if (!val) return;
  msg.style.color = "var(--cyan)";
  msg.textContent = "Resolving via annotations.allmaps.org…";
  try {
    const resp = await fetch(`/api/allmaps/resolve?url=${encodeURIComponent(val)}`);
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    const maps = data.maps || [];
    maps.forEach((m) => addAllmapsLayer(m));
    if (maps[0]?.bbox) zoomToBbox(maps[0].bbox);
    msg.style.color = "var(--green)";
    msg.textContent = `Loaded ${maps.length} georeferenced IIIF map(s) via @allmaps/leaflet.`;
    input.value = "";
  } catch (err) {
    msg.style.color = "var(--rose)";
    msg.textContent = err.message;
  }
}

// =========================================================================
// POSTGIS 16 SPATIAL SQL CONSOLE
// =========================================================================
async function loadPostGISTablesSchema() {
  try {
    const resp = await fetch("/api/tables");
    const data = await resp.json();
    const bar = document.getElementById("sql-schema-chips");
    bar.innerHTML = (data.tables || [])
      .map(
        (t) =>
          `<button class="schema-chip" data-tbl="${escapeHtml(t.table_name)}" title="${t.columns.map((c) => `${c.name} (${c.type})`).join(", ")}">${escapeHtml(t.table_name)} (${t.row_count})</button>`
      )
      .join("");
    bar.querySelectorAll(".schema-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tbl = btn.dataset.tbl;
        document.getElementById("sql-editor").value = `SELECT * FROM ${tbl} LIMIT 100;`;
      });
    });
  } catch (_err) {
    // non-fatal
  }
}

async function runSpatialSQL() {
  const sql = document.getElementById("sql-editor").value.trim();
  const meta = document.getElementById("sql-result-meta");
  const wrap = document.getElementById("sql-table-wrap");
  const addBtn = document.getElementById("sql-add-layer-btn");
  if (!sql) return;

  meta.textContent = "Executing against PostGIS 16 (5s statement_timeout)…";
  addBtn.disabled = true;

  try {
    const resp = await fetch("/api/sql", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);

    state.lastSqlResult = data;
    meta.innerHTML = `<span style="color:var(--green);">OK</span> · ${data.row_count} rows · ${data.feature_count} geometries · ${data.execution_ms} ms`;
    addBtn.disabled = !data.geojson || !data.feature_count;

    if (!data.rows.length) {
      wrap.innerHTML = `<div class="muted mono" style="padding:10px;">Query returned 0 rows.</div>`;
      return;
    }

    const cols = data.columns;
    wrap.innerHTML = `
      <table class="sql-table">
        <thead><tr>${cols.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr></thead>
        <tbody>
          ${data.rows
            .slice(0, 120)
            .map(
              (r) =>
                `<tr>${cols.map((c) => `<td title="${escapeHtml(r[c])}">${escapeHtml(r[c])}</td>`).join("")}</tr>`
            )
            .join("")}
        </tbody>
      </table>
    `;
  } catch (err) {
    state.lastSqlResult = null;
    meta.innerHTML = `<span style="color:var(--rose);">Error:</span> ${escapeHtml(err.message)}`;
    wrap.innerHTML = "";
  }
}

function addSqlResultToMap() {
  const res = state.lastSqlResult;
  if (!res?.geojson?.features?.length) return;
  state.sqlLayerCounter += 1;
  const lid = `sql-result-${state.sqlLayerCounter}`;
  const title = `SQL Query #${state.sqlLayerCounter} (${res.feature_count} features)`;
  const paneName = ensurePane(lid);
  const color = "#22d3ee";

  const layer = buildVectorGeoJSONLayer(res.geojson, {
    paneName,
    color,
    opacity: 0.78,
    weight: 2.2,
    radius: 6,
    layerTitle: title,
  });

  const bounds = layer.getBounds();
  const bbox = bounds.isValid()
    ? [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()]
    : null;

  registerLayer(
    {
      id: lid,
      title,
      sourceType: "sql",
      visible: true,
      opacity: 0.78,
      color,
      customColor: false,
      weight: 2.2,
      bbox,
      paneName,
      leafletLayer: layer,
    },
    true
  );

  if (bbox) zoomToBbox(bbox);
  showToast(`Added "${title}" to Active Layer Stack`);
}

// =========================================================================
// HEALTH & INITIAL LA BOOTSTRAP
// =========================================================================
async function checkHealth() {
  try {
    const resp = await fetch("/api/health");
    const data = await resp.json();
    const pill = document.getElementById("postgis-status");
    if (data.status === "ok") {
      const frames = data.database?.tables?.ucsb_airphoto_frames || 0;
      pill.textContent = `PostGIS 16 · ${frames.toLocaleString()} LA Air Photos`;
    } else {
      pill.textContent = "PostGIS Error";
    }
  } catch (_e) {
    document.getElementById("postgis-status").textContent = "Backend Offline";
  }
}

function wireEvents() {
  // Left tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      if (btn.dataset.tab === "allmaps" && !document.getElementById("allmaps-discover-list").children.length) {
        discoverAllmapsAtCenter();
      }
    });
  });

  // LA Quick Region Presets
  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const r = LA_REGIONS[btn.dataset.region];
      if (!r) return;
      document.querySelectorAll(".preset-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.map.flyTo(r.center, r.zoom, { duration: 0.7 });
    });
  });

  // Basemap switcher
  document.getElementById("basemap-select").addEventListener("change", (e) => {
    setBasemap(e.target.value);
  });

  // SQL Drawer toggle
  const sqlDrawer = document.getElementById("sql-drawer");
  const toggleSql = () => {
    sqlDrawer.classList.toggle("collapsed");
    setTimeout(() => state.map.invalidateSize(), 230);
  };
  document.getElementById("toggle-sql-btn").addEventListener("click", toggleSql);
  document.getElementById("sql-close-btn").addEventListener("click", toggleSql);

  document.getElementById("sql-preset-select").addEventListener("change", (e) => {
    const q = SQL_PRESETS[e.target.value];
    if (q) {
      document.getElementById("sql-editor").value = q;
      runSpatialSQL();
    }
  });
  document.getElementById("sql-run-btn").addEventListener("click", runSpatialSQL);
  document.getElementById("sql-add-layer-btn").addEventListener("click", addSqlResultToMap);
  document.getElementById("sql-editor").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      runSpatialSQL();
    }
  });

  // FrameFinder controls
  document.getElementById("ff-active-toggle").addEventListener("change", (e) => {
    if (e.target.checked) {
      if (isLayerActive("ucsb-framefinder-la-live")) {
        const entry = getLayerEntry("ucsb-framefinder-la-live");
        if (!entry.visible) toggleLayerVisibility("ucsb-framefinder-la-live");
      } else {
        refreshFrameFinder(false);
      }
    } else if (isLayerActive("ucsb-framefinder-la-live")) {
      const entry = getLayerEntry("ucsb-framefinder-la-live");
      if (entry.visible) toggleLayerVisibility("ucsb-framefinder-la-live");
    }
  });

  const minSlider = document.getElementById("ff-year-min");
  const maxSlider = document.getElementById("ff-year-max");
  const syncYears = () => {
    let a = Number(minSlider.value);
    let b = Number(maxSlider.value);
    if (a > b) [a, b] = [b, a];
    state.ff.yearMin = a;
    state.ff.yearMax = b;
    document.getElementById("ff-year-readout").textContent = `${a} – ${b}`;
    scheduleFrameFinderRefresh(false);
  };
  minSlider.addEventListener("input", syncYears);
  maxSlider.addEventListener("input", syncYears);

  document.getElementById("ff-scanned-only").addEventListener("change", (e) => {
    state.ff.scannedOnly = e.target.checked;
    refreshFrameFinder(false);
  });
  document.getElementById("ff-show-footprints").addEventListener("change", (e) => {
    state.ff.showFootprints = e.target.checked;
    refreshFrameFinder(false);
  });

  const flightInput = document.getElementById("ff-flight-input");
  flightInput.addEventListener("input", (e) => {
    state.ff.flightId = e.target.value;
    scheduleFrameFinderRefresh(false);
  });
  document.getElementById("ff-clear-flight").addEventListener("click", () => {
    flightInput.value = "";
    state.ff.flightId = "";
    refreshFrameFinder(false);
  });
  document.getElementById("ff-live-query-btn").addEventListener("click", () => refreshFrameFinder(true));

  // GeoBlacklight Catalog controls
  let catDebounce = null;
  document.getElementById("cat-search-input").addEventListener("input", (e) => {
    clearTimeout(catDebounce);
    catDebounce = setTimeout(() => {
      state.catFilters.q = e.target.value.trim();
      fetchCatalog();
    }, 200);
  });
  document.getElementById("cat-source-facets").querySelectorAll(".facet-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("#cat-source-facets .facet-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      state.catFilters.source = pill.dataset.source;
      fetchCatalog();
    });
  });
  document.getElementById("cat-bbox-filter").addEventListener("change", (e) => {
    state.catFilters.useBbox = e.target.checked;
    fetchCatalog();
  });

  // Allmaps IIIF controls
  document.getElementById("allmaps-discover-btn").addEventListener("click", discoverAllmapsAtCenter);
  document.getElementById("allmaps-resolve-btn").addEventListener("click", resolveCustomAllmaps);
  document.getElementById("allmaps-url-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") resolveCustomAllmaps();
  });

  // Inspector clear
  document.getElementById("inspector-clear-btn").addEventListener("click", () => {
    if (state.selectedHighlightLayer && state.map.hasLayer(state.selectedHighlightLayer)) {
      state.map.removeLayer(state.selectedHighlightLayer);
    }
    document.getElementById("inspector-body").innerHTML = `
      <div class="empty-state">
        <p>Click any <strong>UCSB FrameFinder</strong> dot to inspect flight metadata, preview the scanned <code>.TIF</code> aerial photo, or drape it onto Los Angeles.</p>
      </div>
    `;
  });
}

async function boot() {
  initMap();
  wireEvents();
  await Promise.all([checkHealth(), fetchCatalog(), loadPostGISTablesSchema()]);

  // Activate curated Los Angeles starter stack simultaneously:
  // 1. 1906 Library of Congress LA Streetcar Map (Allmaps IIIF) at 60% opacity (bottom)
  // 2. Los Angeles Neighborhood Boundaries (PostGIS 16) (middle)
  // 3. UCSB Aerial Photography FrameFinder (Los Angeles 1927-2011) (top)
  const locRailways = state.catalogRecords.find((r) => r.id === "allmaps-loc-la-railways-1906");
  if (locRailways) {
    locRailways.default_style = { ...locRailways.default_style, opacity: 0.62 };
    await toggleCatalogLayer(locRailways);
  }
  const laHoods = state.catalogRecords.find((r) => r.id === "postgis-la-neighborhoods");
  if (laHoods) {
    laHoods.default_style = { ...laHoods.default_style, opacity: 0.35 };
    await toggleCatalogLayer(laHoods);
  }
  await refreshFrameFinder(false);
}

boot();
