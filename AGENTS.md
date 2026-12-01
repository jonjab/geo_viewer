# AGENTS.md

Guidance for automated agents working in `geoserver`.

## Project Overview

- Browser-based GeoServer running off a local PostGIS 16 database.
- Front end: Dark-mode GeoBlacklight UI/UX supporting simultaneous multi-layer rendering (PostGIS vectors, remote GeoBlacklight WMS/WFS/GeoJSON, and Allmaps IIIF georeferenced maps).
- Access restriction: Strictly public open-access data (`dct_accessRights_s = "Public"`).
- Allmaps integration: Resolves and renders IIIF georeferenced maps from `allmaps.org` via `tiles.allmaps.org`.

## Environment & Toolchain

- **Python Runtime:** Do NOT use `/usr/bin/python3` (Python 3.14; lacks `pip`). Always use the Pixi Python 3.12 runtime:
  ```bash
  /home/coder/.pixi/envs/coder-jupyter/bin/python3
  /home/coder/.pixi/envs/coder-jupyter/bin/pip
  ```
- **Node / npm:** NOT installed. Front end must be zero-build vanilla ES6 / CSS / HTML.
- **Dev Server Port:** Runs on `8080` (Coder proxy: `https://8080--workspace--city-maps--jonjab.coder.dreamlab.ucsb.edu/`).
- **PostGIS Port:** Runs on `5432` via Docker.

## Core Commands

- **Start PostGIS Container:**
  ```bash
  docker run -d --name postgis -p 5432:5432 -e POSTGRES_DB=geoserver -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres postgis/postgis:16-3.4-alpine
  ```
- **Install Python Dependencies:**
  ```bash
  /home/coder/.pixi/envs/coder-jupyter/bin/pip install asyncpg psycopg2-binary
  ```
- **Start Web Application Server:**
  ```bash
  nohup /home/coder/.pixi/envs/coder-jupyter/bin/python3 server.py > /tmp/geoserver.log 2>&1 &
  ```
- **Verify Health & Services:**
  ```bash
  ss -tulpn | grep -E "8080|5432"
  curl -s http://localhost:8080/api/health
  ```
- **Stop Server / PostGIS:**
  ```bash
  pkill -f "python3 server.py"
  docker stop postgis && docker rm postgis
  ```

## Critical Domain & Codebase Quirks

- **Allmaps Tile Server:** Use `https://tiles.allmaps.org/maps/{id}/{z}/{x}/{y}.png`. Do NOT use `allmaps.xyz` (unreliable routing / 404s). Annotations live at `https://annotations.allmaps.org/maps/{id}`.
- **GeoBlacklight Public Rights:** Strictly filter records to `dct_accessRights_s = "Public"` or `dc_rights_s = "Public"`. Reject any record with `Restricted`, `Stanford-only`, or login requirements.
- **GeoBlacklight Upstream Endpoints:** Upstream university Solr/API endpoints (e.g. Stanford EarthWorks) block curl with WAF bot detection. The catalog must use pre-indexed public records with proxy headers (`User-Agent: Mozilla/5.0`).
- **Multi-Layer Architecture:** Standard GeoBlacklight displays only one active layer at a time. This application maintains an active layer registry with independent opacity sliders (0–100%), visibility toggles, z-index ordering, and color styling.
- **PostGIS Spatial SQL Safety:** SQL queries executed via the SQL console run against a dedicated read/write user or transaction with statement timeouts (`SET statement_timeout = '5s'`) to prevent server hangs.
