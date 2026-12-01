#!/usr/bin/env python3
"""
Los Angeles PostGIS 16 GeoServer, Dark-Mode GeoBlacklight & UCSB FrameFinder Web Server.
Runs on port 8080 using Tornado + asyncpg + httpx + Pillow.
"""

import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import math
import os
import re
import time
from urllib.parse import urlparse

import asyncpg
import httpx
import numpy as np
from PIL import Image, ImageCms
import tornado.ioloop
import tornado.web

PORT = int(os.environ.get("PORT", "8080"))
ADMIN_DSN = os.environ.get(
    "ADMIN_DSN", "postgresql://postgres:postgres@127.0.0.1:5432/geoserver"
)
SQL_CONSOLE_DSN = os.environ.get(
    "SQL_CONSOLE_DSN",
    "postgresql://sql_console_user:sql_console_readonly@127.0.0.1:5432/geoserver",
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
CACHE_DIR = "/tmp/opencode/ucsb_previews"
os.makedirs(CACHE_DIR, exist_ok=True)

PROXY_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

UCSB_ARCGIS_QUERY_URL = (
    "https://services1.arcgis.com/4TXrdeWh0RyCqPgB/arcgis/rest/services/"
    "All_Flights_Merge/FeatureServer/0/query"
)

ALLOWED_POSTGIS_TABLES = {
    "la_neighborhoods": {"geom_col": "geom", "label": "LA Neighborhoods"},
    "la_holc_redlining_1939": {"geom_col": "geom", "label": "1939 HOLC Redlining"},
    "la_historic_annexations": {"geom_col": "geom", "label": "LA Historic Annexations"},
    "la_metro_lines": {"geom_col": "geom", "label": "LA Metro Rail Lines"},
    "la_metro_stations": {"geom_col": "geom", "label": "LA Metro Rail Stations"},
    "la_fault_zones": {"geom_col": "geom", "label": "LA Earthquake Fault Zones"},
    "ucsb_airphoto_frames": {"geom_col": "geom", "label": "UCSB Air Photo Centerpoints"},
    "ucsb_airphoto_footprints": {
        "table": "ucsb_airphoto_frames",
        "geom_col": "footprint_geom",
        "where": "has_scan = TRUE AND footprint_geom IS NOT NULL",
        "label": "UCSB Scanned Air Photo Footprints",
    },
}

RESTRICTED_TOKENS = {"restricted", "stanford-only", "login", "campus-only", "private", "consortium"}


def json_default(obj):
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, bytes):
        return obj.hex()
    return str(obj)


def is_strictly_public(record: dict) -> bool:
    """
    Strictly enforce GeoBlacklight Public Open-Access mandate:
    dct_accessRights_s == 'Public' and dc_rights_s == 'Public'.
    Reject any Restricted, Stanford-only, or login-walled items.
    """
    access = str(
        record.get("dct_accessRights_s") or record.get("dct_accessrights_s") or ""
    ).strip()
    rights = str(record.get("dc_rights_s") or "Public").strip()
    if access != "Public" or rights != "Public":
        return False
    combined = f"{access} {rights} {record.get('dct_title_s', '')}".lower()
    for bad in RESTRICTED_TOKENS:
        if bad in combined and access.lower() != "public":
            return False
    return True


def parse_bbox(bbox_str: str | None) -> tuple[float, float, float, float] | None:
    if not bbox_str:
        return None
    try:
        parts = [float(x.strip()) for x in bbox_str.split(",")]
        if len(parts) != 4:
            return None
        w, s, e, n = parts
        if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= 90 and -90 <= n <= 90):
            return None
        return (min(w, e), min(s, n), max(w, e), max(s, n))
    except Exception:
        return None


def parse_scan_url(scan_html: str | None) -> str | None:
    if not scan_html:
        return None
    m = re.search(r'href=["\']?([^"\'\s>]+)', str(scan_html), re.IGNORECASE)
    if not m:
        return None
    url = m.group(1).strip()
    if url.startswith("http://"):
        url = "https://" + url[7:]
    return url


def epoch_ms_to_date(ms) -> tuple[date | None, int | None]:
    if ms is None:
        return None, None
    try:
        dt = datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc)
        return dt.date(), dt.year
    except Exception:
        return None, None


def compute_footprint_ring(lon: float, lat: float, width_m: float) -> list[list[float]]:
    half_m = width_m / 2.0
    dlat = half_m / 111320.0
    dlon = half_m / max(111320.0 * math.cos(math.radians(lat)), 1e-5)
    return [
        [round(lon - dlon, 6), round(lat - dlat, 6)],
        [round(lon + dlon, 6), round(lat - dlat, 6)],
        [round(lon + dlon, 6), round(lat + dlat, 6)],
        [round(lon - dlon, 6), round(lat + dlat, 6)],
        [round(lon - dlon, 6), round(lat - dlat, 6)],
    ]


class BaseAPIHandler(tornado.web.RequestHandler):
    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.set_header("Access-Control-Allow-Headers", "Content-Type")

    def options(self, *_args, **_kwargs):
        self.set_status(204)
        self.finish()

    def write_json(self, payload: dict | list, status: int = 200):
        self.set_status(status)
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.finish(json.dumps(payload, default=json_default))

    @property
    def admin_pool(self) -> asyncpg.Pool:
        return self.application.settings["admin_pool"]

    @property
    def sql_pool(self) -> asyncpg.Pool:
        return self.application.settings["sql_pool"]

    @property
    def http_client(self) -> httpx.AsyncClient:
        return self.application.settings["http_client"]


class HealthHandler(BaseAPIHandler):
    async def get(self):
        try:
            async with self.admin_pool.acquire() as conn:
                pg_ver = await conn.fetchval("SELECT version();")
                postgis_ver = await conn.fetchval("SELECT PostGIS_Full_Version();")
                counts = {}
                for tbl in [
                    "la_neighborhoods",
                    "la_holc_redlining_1939",
                    "la_historic_annexations",
                    "la_metro_lines",
                    "la_metro_stations",
                    "la_fault_zones",
                    "ucsb_airphoto_frames",
                    "geoblacklight_catalog",
                ]:
                    counts[tbl] = await conn.fetchval(f"SELECT COUNT(*) FROM {tbl};")
                scanned_count = await conn.fetchval(
                    "SELECT COUNT(*) FROM ucsb_airphoto_frames WHERE has_scan = TRUE;"
                )
            self.write_json(
                {
                    "status": "ok",
                    "service": "Los Angeles PostGIS GeoServer & UCSB FrameFinder",
                    "default_region": {
                        "name": "Los Angeles, California",
                        "center": [34.0522, -118.2437],
                        "zoom": 11,
                    },
                    "database": {
                        "connected": True,
                        "postgres": pg_ver.split(",")[0] if pg_ver else "PostgreSQL 16",
                        "postgis": postgis_ver,
                        "tables": counts,
                        "ucsb_scanned_frames": scanned_count,
                    },
                    "access_policy": "Strictly Public (dct_accessRights_s = 'Public')",
                    "allmaps_renderer": "@allmaps/leaflet WebGL (annotations.allmaps.org/maps/{id})",
                }
            )
        except Exception as exc:
            self.write_json({"status": "error", "error": str(exc)}, status=500)


class CatalogHandler(BaseAPIHandler):
    async def get(self):
        q = (self.get_argument("q", "") or "").strip().lower()
        source = (self.get_argument("source", "") or "").strip().lower()
        geom_type = (self.get_argument("geom_type", "") or "").strip().lower()
        subject = (self.get_argument("subject", "") or "").strip().lower()
        bbox = parse_bbox(self.get_argument("bbox", None))

        async with self.admin_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, dct_title_s, dct_description_s,
                       dct_accessRights_s AS "dct_accessRights_s", dc_rights_s,
                       dct_provenance_s, layer_geom_type_s, dct_temporal_sm, dct_spatial_sm,
                       dc_subject_sm, solr_year_i, dcat_bbox, bbox_array, layer_source_type,
                       dct_references_s, default_style
                FROM geoblacklight_catalog
                WHERE dct_accessRights_s = 'Public' AND dc_rights_s = 'Public'
                ORDER BY
                    CASE layer_source_type
                        WHEN 'framefinder' THEN 1
                        WHEN 'postgis' THEN 2
                        WHEN 'allmaps' THEN 3
                        ELSE 4
                    END,
                    dct_title_s ASC
                """
            )

        all_public_records = []
        for r in rows:
            rec = dict(r)
            for jcol in (
                "dct_temporal_sm",
                "dct_spatial_sm",
                "dc_subject_sm",
                "bbox_array",
                "dct_references_s",
                "default_style",
            ):
                if isinstance(rec.get(jcol), str):
                    rec[jcol] = json.loads(rec[jcol])
            if not is_strictly_public(rec):
                continue
            all_public_records.append(rec)

        # Build facets across all public records
        facets = {"sources": {}, "geom_types": {}, "subjects": {}, "provenances": {}}
        for rec in all_public_records:
            st = rec["layer_source_type"]
            gt = rec["layer_geom_type_s"]
            pv = rec["dct_provenance_s"]
            facets["sources"][st] = facets["sources"].get(st, 0) + 1
            facets["geom_types"][gt] = facets["geom_types"].get(gt, 0) + 1
            facets["provenances"][pv] = facets["provenances"].get(pv, 0) + 1
            for subj in rec.get("dc_subject_sm") or []:
                facets["subjects"][subj] = facets["subjects"].get(subj, 0) + 1

        filtered = []
        for rec in all_public_records:
            if source and rec["layer_source_type"].lower() != source:
                continue
            if geom_type and rec["layer_geom_type_s"].lower() != geom_type:
                continue
            if subject:
                subjs = [s.lower() for s in (rec.get("dc_subject_sm") or [])]
                if subject not in subjs:
                    continue
            if q:
                haystack = " ".join(
                    [
                        rec.get("dct_title_s") or "",
                        rec.get("dct_description_s") or "",
                        rec.get("dct_provenance_s") or "",
                        " ".join(rec.get("dc_subject_sm") or []),
                        " ".join(rec.get("dct_spatial_sm") or []),
                        str(rec.get("solr_year_i") or ""),
                    ]
                ).lower()
                if q not in haystack:
                    continue
            if bbox and rec.get("bbox_array") and len(rec["bbox_array"]) == 4:
                rw, rs, re_, rn = rec["bbox_array"]
                bw, bs, be, bn = bbox
                if re_ < bw or rw > be or rn < bs or rs > bn:
                    continue
            filtered.append(rec)

        self.write_json(
            {
                "total": len(filtered),
                "access_filter": "dct_accessRights_s = 'Public'",
                "facets": facets,
                "records": filtered,
            }
        )


class PostGISLayerHandler(BaseAPIHandler):
    async def get(self, layer_key: str):
        spec = ALLOWED_POSTGIS_TABLES.get(layer_key)
        if not spec:
            self.write_json({"error": f"Unknown PostGIS layer '{layer_key}'"}, status=404)
            return

        table_name = spec.get("table", layer_key)
        geom_col = spec["geom_col"]
        extra_where = spec.get("where", "TRUE")
        bbox = parse_bbox(self.get_argument("bbox", None))
        try:
            limit = max(1, min(int(self.get_argument("limit", "2500")), 5000))
        except ValueError:
            limit = 2500

        async with self.admin_pool.acquire() as conn:
            col_rows = await conn.fetch(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = $1
                  AND udt_name NOT IN ('geometry', 'geography')
                ORDER BY ordinal_position
                """,
                table_name,
            )
            kv_pairs = [f"'{r['column_name']}', \"{r['column_name']}\"" for r in col_rows]
            props_expr = (
                f"jsonb_build_object({', '.join(kv_pairs)})"
                if kv_pairs
                else "'{}'::jsonb"
            )

            params = []
            where_clauses = [f'"{geom_col}" IS NOT NULL', extra_where]
            if bbox:
                params.extend(bbox)
                where_clauses.append(
                    f'ST_Intersects("{geom_col}", ST_MakeEnvelope($1, $2, $3, $4, 4326))'
                )

            limit_idx = len(params) + 1
            params.append(limit)

            sql = f"""
                SELECT
                    {props_expr}::text AS props,
                    ST_AsGeoJSON("{geom_col}", 6) AS geom_json
                FROM "{table_name}"
                WHERE {' AND '.join(where_clauses)}
                LIMIT ${limit_idx}
            """
            rows = await conn.fetch(sql, *params)

        features = []
        for idx, row in enumerate(rows):
            if not row["geom_json"]:
                continue
            props = json.loads(row["props"])
            features.append(
                {
                    "type": "Feature",
                    "id": props.get("id", idx + 1),
                    "properties": props,
                    "geometry": json.loads(row["geom_json"]),
                }
            )

        self.write_json(
            {
                "type": "FeatureCollection",
                "layer": layer_key,
                "count": len(features),
                "features": features,
            }
        )


class TablesMetadataHandler(BaseAPIHandler):
    async def get(self):
        async with self.admin_pool.acquire() as conn:
            geom_rows = await conn.fetch(
                """
                SELECT f_table_name AS table_name, f_geometry_column AS geom_column,
                       srid, type AS geom_type
                FROM geometry_columns
                WHERE f_table_schema = 'public'
                ORDER BY f_table_name, f_geometry_column
                """
            )
            tables_map = {}
            for r in geom_rows:
                tname = r["table_name"]
                if tname not in tables_map:
                    cnt = await conn.fetchval(f'SELECT COUNT(*) FROM "{tname}";')
                    cols = await conn.fetch(
                        """
                        SELECT column_name, data_type, udt_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = $1
                        ORDER BY ordinal_position
                        """,
                        tname,
                    )
                    tables_map[tname] = {
                        "table_name": tname,
                        "row_count": cnt,
                        "geometries": [],
                        "columns": [
                            {
                                "name": c["column_name"],
                                "type": c["udt_name"]
                                if c["data_type"] == "USER-DEFINED"
                                else c["data_type"],
                            }
                            for c in cols
                        ],
                    }
                tables_map[tname]["geometries"].append(
                    {
                        "column": r["geom_column"],
                        "srid": r["srid"],
                        "type": r["geom_type"],
                    }
                )

        self.write_json({"tables": list(tables_map.values())})


class SpatialSQLConsoleHandler(BaseAPIHandler):
    """
    Executes spatial SQL against PostGIS using dedicated sql_console_user role
    and a strict 5-second statement_timeout inside a transaction.
    Automatically extracts any PostGIS geometry/geography or GeoJSON column into
    a map-ready GeoJSON FeatureCollection!
    """

    async def post(self):
        try:
            body = json.loads(self.request.body.decode("utf-8") or "{}")
        except Exception:
            self.write_json({"error": "Invalid JSON body"}, status=400)
            return

        raw_sql = (body.get("sql") or "").strip()
        if not raw_sql:
            self.write_json({"error": "SQL query cannot be empty."}, status=400)
            return

        # Strip trailing semicolons for CTE wrapping
        cleaned_sql = raw_sql.rstrip().rstrip(";").strip()
        if not cleaned_sql:
            self.write_json({"error": "Empty SQL statement."}, status=400)
            return

        t0 = time.perf_counter()
        try:
            async with self.sql_pool.acquire() as conn:
                async with conn.transaction():
                    # Enforce 5-second PostGIS statement timeout per AGENTS.md
                    await conn.execute("SET LOCAL statement_timeout = '5s';")

                    stmt = await conn.prepare(cleaned_sql)
                    attrs = stmt.get_attributes()
                    col_names = [a.name for a in attrs]
                    geom_cols = [
                        a.name
                        for a in attrs
                        if a.type.name in ("geometry", "geography")
                    ]

                    if geom_cols:
                        primary_geom = geom_cols[0]
                        non_geom_Selects = [
                            f'_q."{a.name}"'
                            for a in attrs
                            if a.type.name not in ("geometry", "geography")
                        ]
                        select_list = ", ".join(
                            non_geom_Selects
                            + [
                                f'ST_AsGeoJSON(ST_Transform(_q."{primary_geom}"::geometry, 4326), 6) AS "__AutoGeoJSON__"'
                            ]
                        )
                        wrapped = f"WITH _q AS ({cleaned_sql}) SELECT {select_list} FROM _q LIMIT 2500"
                        records = await conn.fetch(wrapped)
                        display_cols = [
                            a.name
                            for a in attrs
                            if a.type.name not in ("geometry", "geography")
                        ]
                    else:
                        records = await stmt.fetch()
                        records = records[:2500]
                        display_cols = col_names

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            rows_out = []
            features = []
            geojson_Candidate_col = None
            if not geom_cols:
                for cname in display_cols:
                    if cname.lower() in ("geojson", "geom_json", "st_asgeojson", "geometry"):
                        geojson_Candidate_col = cname
                        break

            for idx, rec in enumerate(records):
                d = dict(rec)
                geom_obj = None
                if "__AutoGeoJSON__" in d:
                    raw_g = d.pop("__AutoGeoJSON__")
                    if raw_g:
                        try:
                            geom_obj = json.loads(raw_g)
                        except Exception:
                            geom_obj = None
                elif geojson_Candidate_col and d.get(geojson_Candidate_col):
                    val = d[geojson_Candidate_col]
                    if isinstance(val, str) and val.strip().startswith("{"):
                        try:
                            parsed = json.loads(val)
                            if "type" in parsed and "coordinates" in parsed:
                                geom_obj = parsed
                        except Exception:
                            pass

                serializable_row = {
                    k: json_default(v) if not isinstance(v, (int, float, str, bool, type(None))) else v
                    for k, v in d.items()
                }
                rows_out.append(serializable_row)

                if geom_obj:
                    props = {
                        k: v for k, v in serializable_row.items() if k != geojson_Candidate_col
                    }
                    features.append(
                        {
                            "type": "Feature",
                            "id": idx + 1,
                            "properties": props,
                            "geometry": geom_obj,
                        }
                    )

            self.write_json(
                {
                    "status": "ok",
                    "execution_ms": elapsed_ms,
                    "row_count": len(rows_out),
                    "feature_count": len(features),
                    "columns": display_cols,
                    "rows": rows_out[:250],
                    "geojson": {
                        "type": "FeatureCollection",
                        "features": features,
                    }
                    if features
                    else None,
                }
            )
        except asyncpg.exceptions.QueryCanceledError:
            self.write_json(
                {
                    "error": "Spatial SQL query exceeded the 5-second statement_timeout and was safely canceled."
                },
                status=408,
            )
        except Exception as exc:
            self.write_json({"error": str(exc)}, status=400)


class FrameFinderQueryHandler(BaseAPIHandler):
    """
    UCSB Library Aerial Photography FrameFinder endpoint.
    Supports local PostGIS queries AND live viewport queries against UCSB's
    All_Flights_Merge ArcGIS FeatureServer, caching newly discovered frames into PostGIS!
    """

    async def get(self):
        bbox = parse_bbox(self.get_argument("bbox", "-118.58,33.70,-118.10,34.25"))
        try:
            year_min = int(self.get_argument("year_min", "1925"))
            year_max = int(self.get_argument("year_max", "2015"))
        except ValueError:
            year_min, year_max = 1925, 2015

        scanned_only = self.get_argument("scanned_only", "false").lower() == "true"
        flight_filter = (self.get_argument("flight_id", "") or "").strip()
        include_footprints = self.get_argument("footprints", "false").lower() == "true"
        live_fetch = self.get_argument("live", "false").lower() == "true"
        try:
            limit = max(20, min(int(self.get_argument("limit", "900")), 2000))
        except ValueError:
            limit = 900

        # Optionally fetch live frames from UCSB FeatureServer for current viewport & cache in PostGIS
        if live_fetch and bbox:
            await self._fetch_and_cache_live_ucsb(
                bbox, year_min, year_max, scanned_only, flight_filter
            )

        params = []
        where = ["geom IS NOT NULL"]

        if bbox:
            params.extend(bbox)
            where.append("ST_Intersects(geom, ST_MakeEnvelope($1, $2, $3, $4, 4326))")

        p_ymin = len(params) + 1
        params.append(year_min)
        p_ymax = len(params) + 1
        params.append(year_max)
        where.append(f"(flight_year IS NULL OR (flight_year >= ${p_ymin} AND flight_year <= ${p_ymax}))")

        if scanned_only:
            where.append("has_scan = TRUE")

        if flight_filter:
            p_fl = len(params) + 1
            params.append(f"%{flight_filter.replace('-', '_')}%")
            p_fl2 = len(params) + 1
            params.append(f"%{flight_filter}%")
            where.append(f"(flight_id ILIKE ${p_fl} OR flight_slug ILIKE ${p_fl2})")

        where_sql = " AND ".join(where)

        async with self.admin_pool.acquire() as conn:
            # If current viewport has 0 cached frames (e.g. user panned to Santa Barbara or San Diego!),
            # automatically fetch live from UCSB FrameFinder FeatureServer!
            count_in_view = await conn.fetchval(
                f"SELECT COUNT(*) FROM ucsb_airphoto_frames WHERE {where_sql}", *params
            )
            if count_in_view < 15 and bbox and not live_fetch:
                await self._fetch_and_cache_live_ucsb(
                    bbox, year_min, year_max, scanned_only, flight_filter
                )

            p_lim = len(params) + 1
            query_params = params + [limit]

            fp_select = (
                "ST_AsGeoJSON(footprint_geom, 5) AS fp_json"
                if include_footprints
                else "NULL AS fp_json"
            )
            rows = await conn.fetch(
                f"""
                SELECT id, arcgis_fid, flight_id, flight_slug, frame,
                       flight_date, flight_year, decade, scale, has_scan,
                       scan_url, report_url, held_at_ucsb, frame_width_m,
                       ST_X(geom) AS lon, ST_Y(geom) AS lat,
                       {fp_select}
                FROM ucsb_airphoto_frames
                WHERE {where_sql}
                ORDER BY has_scan DESC, flight_year ASC NULLS LAST
                LIMIT ${p_lim}
                """,
                *query_params,
            )

            decade_rows = await conn.fetch(
                f"""
                SELECT decade, COUNT(*) AS cnt,
                       COUNT(*) FILTER (WHERE has_scan = TRUE) AS scanned_cnt
                FROM ucsb_airphoto_frames
                WHERE {where_sql} AND decade IS NOT NULL
                GROUP BY decade
                ORDER BY decade ASC
                """,
                *params,
            )

            flight_rows = await conn.fetch(
                f"""
                SELECT flight_id, flight_slug, MIN(flight_year) AS year,
                       MIN(scale) AS scale, COUNT(*) AS frames,
                       COUNT(*) FILTER (WHERE has_scan = TRUE) AS scanned
                FROM ucsb_airphoto_frames
                WHERE {where_sql}
                GROUP BY flight_id, flight_slug
                ORDER BY scanned DESC, year ASC NULLS LAST
                LIMIT 30
                """,
                *params,
            )

        features = []
        footprint_features = []
        for r in rows:
            lon, lat = float(r["lon"]), float(r["lat"])
            width_m = float(r["frame_width_m"] or 3000.0)
            ring = compute_footprint_ring(lon, lat, width_m)
            props = {
                "id": r["id"],
                "arcgis_fid": r["arcgis_fid"],
                "flight_id": r["flight_id"],
                "flight_slug": r["flight_slug"],
                "frame": r["frame"],
                "flight_date": r["flight_date"].isoformat() if r["flight_date"] else None,
                "flight_year": r["flight_year"],
                "decade": r["decade"],
                "scale": r["scale"],
                "has_scan": r["has_scan"],
                "scan_url": r["scan_url"],
                "report_url": r["report_url"],
                "held_at_ucsb": r["held_at_ucsb"],
                "frame_width_m": width_m,
                "footprint_bbox": [ring[0][0], ring[0][1], ring[2][0], ring[2][1]],
            }
            features.append(
                {
                    "type": "Feature",
                    "id": r["arcgis_fid"] or r["id"],
                    "properties": props,
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                }
            )
            if include_footprints:
                fp_geom = (
                    json.loads(r["fp_json"])
                    if r["fp_json"]
                    else {"type": "Polygon", "coordinates": [ring]}
                )
                footprint_features.append(
                    {
                        "type": "Feature",
                        "id": f"fp-{r['arcgis_fid'] or r['id']}",
                        "properties": props,
                        "geometry": fp_geom,
                    }
                )

        self.write_json(
            {
                "type": "FeatureCollection",
                "count": len(features),
                "features": features,
                "footprints": {
                    "type": "FeatureCollection",
                    "features": footprint_features,
                }
                if include_footprints
                else None,
                "decades": [dict(d) for d in decade_rows],
                "flights": [dict(f) for f in flight_rows],
            }
        )

    async def _fetch_and_cache_live_ucsb(
        self, bbox, year_min: int, year_max: int, scanned_only: bool, flight_filter: str
    ):
        clauses = [
            f"BeginDate >= DATE '{year_min}-01-01'",
            f"BeginDate <= DATE '{year_max}-12-31'",
        ]
        if scanned_only:
            clauses.append("Scan IS NOT NULL AND Scan <> '' AND Scan <> ' '")
        if flight_filter:
            safe_fl = re.sub(r"[^A-Za-z0-9_-]", "", flight_filter).replace("-", "_")
            if safe_fl:
                clauses.append(f"FlightID LIKE '%{safe_fl}%'")

        params = {
            "where": " AND ".join(clauses),
            "geometry": f"{bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]}",
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "outFields": "FID,FlightID,Frame,BeginDate,Scale,Held,Scan",
            "resultRecordCount": "500",
            "orderByFields": "BeginDate ASC",
            "outSR": "4326",
            "f": "geojson",
        }
        try:
            resp = await self.http_client.get(UCSB_ARCGIS_QUERY_URL, params=params, timeout=12.0)
            if resp.status_code != 200:
                return
            feats = resp.json().get("features", [])
            if not feats:
                return

            insert_rows = []
            for f in feats:
                geom = f.get("geometry")
                if not geom or geom.get("type") != "Point":
                    continue
                p = f.get("properties", {})
                fid = p.get("FID")
                if fid is None:
                    continue
                flight_id = str(p.get("FlightID") or "UNKNOWN").strip()
                flight_slug = flight_id.replace("_", "-")
                frame = str(p.get("Frame") or "").strip()
                fdate, fyear = epoch_ms_to_date(p.get("BeginDate"))
                decade = (fyear // 10) * 10 if fyear else None
                try:
                    scale = int(p.get("Scale") or 20000)
                except Exception:
                    scale = 20000
                scale = max(2400, min(scale, 130000))
                scan_url = parse_scan_url(p.get("Scan"))
                has_scan = bool(scan_url)
                report_url = f"https://mil.library.ucsb.edu/apcatalog/report/report.php?filed_by={flight_slug}"
                held = str(p.get("Held") or "YES").strip()
                width_m = round(0.2286 * scale, 1)
                lon, lat = float(geom["coordinates"][0]), float(geom["coordinates"][1])
                insert_rows.append(
                    (
                        int(fid),
                        flight_id,
                        flight_slug,
                        frame,
                        fdate,
                        fyear,
                        decade,
                        scale,
                        has_scan,
                        scan_url,
                        report_url,
                        held,
                        width_m,
                        lon,
                        lat,
                    )
                )

            if insert_rows:
                async with self.admin_pool.acquire() as conn:
                    await conn.executemany(
                        """
                        INSERT INTO ucsb_airphoto_frames (
                            arcgis_fid, flight_id, flight_slug, frame, flight_date, flight_year,
                            decade, scale, has_scan, scan_url, report_url, held_at_ucsb,
                            frame_width_m, geom, footprint_geom
                        )
                        VALUES (
                            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13,
                            ST_SetSRID(ST_MakePoint($14, $15), 4326),
                            ST_Transform(
                                ST_Envelope(
                                    ST_Buffer(
                                        ST_Transform(ST_SetSRID(ST_MakePoint($14, $15), 4326), 3310),
                                        ($13 / 2.0)
                                    )
                                ),
                                4326
                            )
                        )
                        ON CONFLICT (arcgis_fid) DO NOTHING
                        """,
                        insert_rows,
                    )
        except Exception as exc:
            print(f"[framefinder-live] warning: {exc}")


class FrameFinderPreviewHandler(BaseAPIHandler):
    """
    Streams and converts UCSB MIL historical .TIF aerial photo scans into
    browser-native JPEGs (cached in /tmp/opencode/ucsb_previews) so users can
    inspect scans inline AND drape aerial photo frames directly on the map!
    """

    async def get(self):
        scan_url = (self.get_argument("url", "") or "").strip()
        try:
            max_size = max(256, min(int(self.get_argument("size", "1024")), 1800))
        except ValueError:
            max_size = 1024

        parsed = urlparse(scan_url)
        if parsed.hostname != "mil.library.ucsb.edu" or not parsed.path.startswith("/ap_images/"):
            self.write_json(
                {"error": "Preview restricted to mil.library.ucsb.edu/ap_images/ scans."},
                status=400,
            )
            return

        cache_key = hashlib.sha256(f"v2:{scan_url}:{max_size}".encode("utf-8")).hexdigest()[:24]
        jpg_path = os.path.join(CACHE_DIR, f"{cache_key}.jpg")
        raw_tif_path = os.path.join(CACHE_DIR, f"{hashlib.sha256(scan_url.encode()).hexdigest()[:24]}.tif")

        if os.path.exists(jpg_path):
            with open(jpg_path, "rb") as f:
                data = f.read()
            self.set_header("Content-Type", "image/jpeg")
            self.set_header("Cache-Control", "public, max-age=86400")
            self.finish(data)
            return

        try:
            if not os.path.exists(raw_tif_path):
                resp = await self.http_client.get(scan_url, timeout=45.0)
                if resp.status_code != 200:
                    self.write_json(
                        {"error": f"UCSB MIL returned HTTP {resp.status_code}"},
                        status=502,
                    )
                    return
                with open(raw_tif_path, "wb") as f:
                    f.write(resp.content)

            def _convert_tif():
                Image.MAX_IMAGE_PIXELS = 350_000_000
                with Image.open(raw_tif_path) as im:
                    icc = im.info.get("icc_profile")
                    photometric = (
                        im.tag_v2.get(262) if hasattr(im, "tag_v2") and im.tag_v2 else None
                    )

                    if im.mode.startswith("I;16") or im.mode in ("I", "F"):
                        arr = np.asarray(im, dtype=np.float32)
                        if im.mode.startswith("I;16"):
                            arr = np.clip(np.round(arr / 257.0), 0, 255)
                        else:
                            lo, hi = float(arr.min()), float(arr.max())
                            if hi > lo:
                                arr = np.clip(np.round((arr - lo) * 255.0 / (hi - lo)), 0, 255)
                            else:
                                arr = np.zeros_like(arr)
                        if photometric == 0:
                            arr = 255.0 - arr
                        out_im = Image.fromarray(arr.astype(np.uint8), mode="L")
                    elif im.mode == "RGB":
                        out_im = im.copy()
                    elif im.mode == "L":
                        out_im = im.copy()
                    elif im.mode in ("RGBA", "LA", "P", "1", "CMYK"):
                        out_im = im.convert("RGB")
                    else:
                        out_im = im.convert("RGB")

                    out_im.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)

                    if icc:
                        try:
                            src_prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
                            dst_prof = ImageCms.createProfile("sRGB")
                            out_im = ImageCms.profileToProfile(
                                out_im, src_prof, dst_prof, outputMode="RGB"
                            )
                        except Exception:
                            if out_im.mode != "RGB":
                                out_im = out_im.convert("RGB")
                    elif out_im.mode not in ("RGB", "L"):
                        out_im = out_im.convert("RGB")

                    buf = io.BytesIO()
                    out_im.save(buf, format="JPEG", quality=88, optimize=True)
                    jpg_bytes = buf.getvalue()
                with open(jpg_path, "wb") as out:
                    out.write(jpg_bytes)
                return jpg_bytes

            jpg_bytes = await asyncio.get_running_loop().run_in_executor(None, _convert_tif)
            self.set_header("Content-Type", "image/jpeg")
            self.set_header("Cache-Control", "public, max-age=86400")
            self.finish(jpg_bytes)
        except Exception as exc:
            self.write_json({"error": f"Failed to render TIF preview: {exc}"}, status=500)


class AllmapsSearchHandler(BaseAPIHandler):
    """
    Discovers georeferenced IIIF maps in Allmaps intersecting a point (default Downtown LA),
    strictly returning tiles.allmaps.org/{id}/{z}/{x}/{y}.png templates.
    """

    async def get(self):
        try:
            lat = float(self.get_argument("lat", "34.0522"))
            lon = float(self.get_argument("lon", "-118.2437"))
            limit = max(1, min(int(self.get_argument("limit", "12")), 25))
        except ValueError:
            self.write_json({"error": "Invalid lat/lon parameters"}, status=400)
            return

        url = f"https://annotations.allmaps.org/maps?intersects={lat},{lon}&limit={limit}"
        try:
            resp = await self.http_client.get(url, timeout=15.0)
            resp.raise_for_status()
            data = resp.json()
            items = data.get("items", []) if isinstance(data, dict) else data
            results = []
            for item in items:
                parsed_item = _extract_allmaps_map_info(item)
                if parsed_item:
                    results.append(parsed_item)
            self.write_json({"count": len(results), "maps": results})
        except Exception as exc:
            self.write_json({"error": f"Allmaps discovery failed: {exc}"}, status=502)


class AllmapsResolveHandler(BaseAPIHandler):
    """
    Resolves an Allmaps Map ID, Allmaps Annotation URL, or IIIF Manifest/Image URL
    into a renderable tiles.allmaps.org XYZ layer descriptor.
    """

    async def get(self):
        query = (self.get_argument("url", "") or "").strip()
        if not query:
            self.write_json({"error": "Provide a 'url' or Allmaps map ID."}, status=400)
            return

        try:
            # Direct 16-hex Allmaps map ID or annotations.allmaps.org/maps/{id}
            m_id = re.search(r"(?:annotations\.allmaps\.org/maps/|^)([a-f0-9]{12,24})$", query.rstrip("/"))
            if m_id:
                map_id = m_id.group(1)
                resp = await self.http_client.get(
                    f"https://annotations.allmaps.org/maps/{map_id}", timeout=12.0
                )
                resp.raise_for_status()
                info = _extract_allmaps_map_info(resp.json())
                if not info:
                    self.write_json({"error": "No valid GCPs in Allmaps annotation."}, status=404)
                    return
                self.write_json({"maps": [info]})
                return

            # Otherwise resolve IIIF Manifest / Image URL via annotations.allmaps.org/?url=...
            clean_iiif = re.sub(r"/info\.json$", "", query)
            resp = await self.http_client.get(
                "https://annotations.allmaps.org/", params={"url": clean_iiif}, timeout=15.0
            )
            if resp.status_code != 200:
                self.write_json(
                    {"error": "No georeference annotation found on annotations.allmaps.org for that URL."},
                    status=404,
                )
                return
            payload = resp.json()
            items = payload.get("items", [payload]) if isinstance(payload, dict) else payload
            maps = [m for m in (_extract_allmaps_map_info(it) for it in items) if m]
            if not maps:
                self.write_json({"error": "No valid georeferenced maps found."}, status=404)
                return
            self.write_json({"maps": maps})
        except Exception as exc:
            self.write_json({"error": f"Failed to resolve Allmaps resource: {exc}"}, status=502)


def _extract_allmaps_map_info(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    ann_id = str(item.get("id") or "")
    map_id = ann_id.rstrip("/").split("/")[-1]
    if not map_id:
        return None

    feats = item.get("body", {}).get("features", [])
    coords = [
        f["geometry"]["coordinates"]
        for f in feats
        if f.get("geometry") and f["geometry"].get("coordinates")
    ]
    if not coords:
        return None

    lons = [c[0] for c in coords]
    lats = [c[1] for c in coords]
    bbox = [round(min(lons), 5), round(min(lats), 5), round(max(lons), 5), round(max(lats), 5)]

    target = item.get("target", {})
    source = target.get("source", {})
    source_id = source.get("id") or ""

    # Extract human-readable label if embedded in partOf hierarchy
    label = None
    po = source.get("partOf") or target.get("partOf") or []
    curr = po[0] if isinstance(po, list) and po else None
    while isinstance(curr, dict):
        lbl = curr.get("label")
        if isinstance(lbl, dict):
            vals = next(iter(lbl.values()), [])
            if vals:
                label = str(vals[0])
        elif isinstance(lbl, str) and lbl.strip():
            label = lbl.strip()
        nxt = curr.get("partOf")
        curr = nxt[0] if isinstance(nxt, list) and nxt else None

    host = urlparse(source_id).hostname or "IIIF Repository"
    if not label:
        label = f"Georeferenced IIIF Map ({host}) [{map_id[:8]}]"

    return {
        "allmaps_id": map_id,
        "title": label,
        "institution": host,
        "iiif_source": source_id,
        "annotation_url": f"https://annotations.allmaps.org/maps/{map_id}",
        "tile_url": f"https://tiles.allmaps.org/maps/{map_id}/{{z}}/{{x}}/{{y}}.png",
        "bbox": bbox,
        "gcp_count": len(coords),
        "dct_accessRights_s": "Public",
    }


class ProxyLARiverHandler(BaseAPIHandler):
    _cached_geojson = None

    async def get(self):
        if ProxyLARiverHandler._cached_geojson:
            self.write_json(ProxyLARiverHandler._cached_geojson)
            return
        url = (
            "https://maps.lacity.org/lahub/rest/services/"
            "Geotechnical_and_Hydrological_Information/MapServer/10/query"
        )
        params = {"where": "1=1", "outFields": "*", "outSR": "4326", "f": "geojson"}
        try:
            resp = await self.http_client.get(url, params=params, timeout=20.0)
            resp.raise_for_status()
            ProxyLARiverHandler._cached_geojson = resp.json()
            self.write_json(ProxyLARiverHandler._cached_geojson)
        except Exception as exc:
            self.write_json({"error": str(exc)}, status=502)


class IndexHandler(tornado.web.RequestHandler):
    def get(self):
        self.set_header("Cache-Control", "no-cache")
        with open(os.path.join(STATIC_DIR, "index.html"), "rb") as f:
            self.set_header("Content-Type", "text/html; charset=utf-8")
            self.finish(f.read())


async def create_app() -> tornado.web.Application:
    admin_pool = await asyncpg.create_pool(ADMIN_DSN, min_size=2, max_size=10)
    sql_pool = await asyncpg.create_pool(SQL_CONSOLE_DSN, min_size=1, max_size=5)
    http_client = httpx.AsyncClient(follow_redirects=True, headers=PROXY_HEADERS)

    return tornado.web.Application(
        [
            (r"/", IndexHandler),
            (r"/api/health", HealthHandler),
            (r"/api/catalog", CatalogHandler),
            (r"/api/layers/([a-z0-9_]+)/geojson", PostGISLayerHandler),
            (r"/api/tables", TablesMetadataHandler),
            (r"/api/sql", SpatialSQLConsoleHandler),
            (r"/api/framefinder/query", FrameFinderQueryHandler),
            (r"/api/framefinder/preview", FrameFinderPreviewHandler),
            (r"/api/allmaps/search", AllmapsSearchHandler),
            (r"/api/allmaps/resolve", AllmapsResolveHandler),
            (r"/api/proxy/la-river-geojson", ProxyLARiverHandler),
            (
                r"/static/(.*)",
                tornado.web.StaticFileHandler,
                {"path": STATIC_DIR},
            ),
        ],
        admin_pool=admin_pool,
        sql_pool=sql_pool,
        http_client=http_client,
    )


async def main():
    app = await create_app()
    app.listen(PORT, address="0.0.0.0")
    print(f"[geoserver] Listening on http://0.0.0.0:{PORT}")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
