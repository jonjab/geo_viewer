# AGENTS.md

High-signal guidance for agents working in `geoserver`.

## Architecture & Entrypoints

- `server.py` — Tornado + `asyncpg` + `httpx` + Pillow web server on port `8080` (Coder proxy: `https://8080--workspace--city-maps--jonjab.coder.dreamlab.ucsb.edu/`).
- `seed_db.py` — Initializes PostGIS 16 spatial tables (`la_*`, `ucsb_airphoto_frames`), read-only `sql_console_user`, and the 50-layer local `geoblacklight_catalog` cache (all strictly `Public`, landing in California south of San Jose, `lat <= 37.34° N`).
- `static/index.html`, `static/app.js`, `static/styles.css` — Zero-build vanilla ES6 + Leaflet 1.9.4 + `@allmaps/leaflet` UMD front end. Light editorial white/gray UI with dark red (`#8b1a1a`) highlights (`EB Garamond` / `Inter` / `JetBrains Mono`) and simultaneous multi-layer stack (opacity, visibility, z-index, color).
- When editing `static/app.js` or `static/styles.css`, bump their `?v=N` query-string cache busters in `static/index.html`.
- `boot()` in `static/app.js` depends on `GET /api/catalog` returning `allmaps-loc-la-railways-1906` and `postgis-la-neighborhoods` to load the initial Los Angeles starter stack.

## Environment & Toolchain

- **Python Runtime:** Do NOT use `/usr/bin/python3` (Python 3.14; lacks `pip`). Always use Pixi Python 3.12:
  ```bash
  /home/coder/.pixi/envs/coder-jupyter/bin/python3
  /home/coder/.pixi/envs/coder-jupyter/bin/pip
  ```
- **Missing tools/libs:** `node`/`npm` are NOT installed; `rasterio`, `tifffile`, `pyproj`, `shapely`, and headless browsers are NOT installed. GeoTIFF/COG/air-photo raster rendering uses `Pillow` + `numpy` (disk-cached under `/tmp/opencode/`). `tinycss2` is available for CSS validation.
- **PostGIS 16:** Runs in Docker on `127.0.0.1:5432` (`geoserver`, `postgres`/`postgres`).

## Core Commands

- **Start / Stop PostGIS:**
  ```bash
  docker run -d --name postgis -p 5432:5432 -e POSTGRES_DB=geoserver -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres postgis/postgis:16-3.4-alpine
  docker stop postgis && docker rm postgis
  ```
- **Seed Database (full vs. catalog cache only):**
  ```bash
  /home/coder/.pixi/envs/coder-jupyter/bin/python3 seed_db.py
  /home/coder/.pixi/envs/coder-jupyter/bin/python3 seed_db.py --catalog-only
  ```
- **Restart Web Server Safely:**
  Avoid `pkill -f "python3 server.py"` inside a chained command containing `server.py` (it kills the calling shell). Find the PID via `ss` and launch detached with `setsid` + `</dev/null` so the shell does not hang:
  ```bash
  ss -tulpn | grep -E "8080|5432"
  kill <PID>
  setsid /home/coder/.pixi/envs/coder-jupyter/bin/python3 /home/coder/geoserver/server.py </dev/null >/tmp/geoserver.log 2>&1 &
  ```
- **Verify Syntax, Health & Endpoints:**
  ```bash
  /home/coder/.pixi/envs/coder-jupyter/bin/python3 -m py_compile server.py seed_db.py
  curl -s http://127.0.0.1:8080/api/health
  curl -s "http://127.0.0.1:8080/api/catalog/federated?q=california&per_instance=2"
  ```

## Domain & Codebase Gotchas

- **Strict Public Access Only:** Enforce `dct_accessRights_s == "Public"` and `dc_rights_s == "Public"` everywhere (`seed_db.py`, `CatalogHandler`, `FederatedCatalogHandler`, `GeoBlacklightResolveHandler`). Reject `Restricted`, `Stanford-only`, or login-walled records even when an upstream catalog mislabels them.
- **20-Instance Federated GeoBlacklight Quirks (`GEOBLACKLIGHT_INSTANCES` in `server.py`):**
  - **User-Agent split:** Anubis-protected portals (UC Berkeley, UT Austin, Columbia) challenge `Mozilla/5.0` but return `200 application/json` to `API_HEADERS` (`LAOpenGeoServer/1.0`). CU Boulder (`geo.colorado.edu`) requires browser `PROXY_HEADERS` (`Mozilla/5.0`).
  - **Princeton public filter:** Uses `f[access][]=public` (lowercase), not `f[dct_accessRights_s][]=Public`.
  - **WAF / OpenGeoMetadata mirrors & rate limits:** Stanford, Harvard, NYU, and Big Ten portals block direct server requests with WAF/403/202 and are queried live via OpenGeoMetadata mirrors distributed across Berkeley, Columbia, UT Austin, and BTAA (`geo.btaa.org/api/v1/search`). Do NOT route more than 2–3 instances to `geo.btaa.org` or concurrent searches trip HTTP `429` rate limits.
  - **UCSD (`library.ucsd.edu/geodata`):** Enforces Anubis JS Proof-of-Work on all User-Agents and has no OGM mirror; the backend probes it directly and returns `state: "waf_blocked"` with a pre-filled browser search link.
  - **Format Limiter:** Both local and federated searches classify records into `format_category` (`vector`, `raster`, `scanned_map`) and support `?format=vector|raster|scanned_map`.
- **Leaflet Multi-Layer Rendering Gotchas:**
  - **Per-pane Canvas renderer:** The map uses `preferCanvas: true`. Always pass `renderer: L.canvas({ pane: paneName })` when creating `L.geoJSON` / `L.circleMarker` layers; otherwise Leaflet routes vectors onto the default `overlayPane` (`z-index: 400`), hiding them beneath custom WMS/Allmaps/image panes (`z-index: 420+`).
  - **Basemap CSS filters:** Do not apply CSS `filter` to the default `osm-standard` tile layer (can trigger GPU stacking-context conflicts over WebGL/Canvas layers).
  - **Allmaps:** Render warped maps via `@allmaps/leaflet` (`WarpedMapLayer`) from `https://annotations.allmaps.org/maps/{id}`; reference tiles live at `https://tiles.allmaps.org/maps/{id}/{z}/{x}/{y}.png` (never `allmaps.xyz`).
- **Upstream Proxies & Dead WMS Services:**
  - University metadata often points to dead/unpublished WMS layers (`geowebservices.stanford.edu` DNS is retired; Columbia `sde:` layers return `LayerNotDefined` XML). `GeoBlacklightResolveHandler` live-probes remote WMS (`probe_wms_layer`) before claiming a drawable WMS and falls back honestly to IIIF/COG/extent + error notice.
  - Remote WMS, IIIF images, COG GeoTIFFs, and external GeoJSON route through `/api/proxy/{wms,image,cog,geojson}` to avoid HTTPS mixed-content, CORS, and UA 403 failures. `/api/proxy/wms` auto-retries `EPSG:4326` if an upstream rejects `EPSG:3857`. All proxy endpoints must keep the `is_safe_public_url()` SSRF guard.
- **PostGIS Spatial SQL Safety:** `/api/sql` runs via read-only `sql_console_user` (`SQL_CONSOLE_DSN`) with `SET statement_timeout = '5s'`.
