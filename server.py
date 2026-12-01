#!/usr/bin/env python3
"""
Los Angeles PostGIS 16 GeoServer, Dark-Mode GeoBlacklight & UCSB FrameFinder Web Server.
Runs on port 8080 using Tornado + asyncpg + httpx + Pillow.
"""

import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import html
import io
import ipaddress
import json
import math
import os
import re
import socket
import time
from urllib.parse import quote_plus, urlparse

import asyncpg
import httpx
import numpy as np
from PIL import Image, ImageCms
import tornado.ioloop
import tornado.log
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
COG_CACHE_DIR = "/tmp/opencode/cog_previews"
os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(COG_CACHE_DIR, exist_ok=True)
IIIF_MANIFEST_CACHE: dict[str, tuple[str | None, str | None]] = {}

PROXY_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

API_HEADERS = {
    "User-Agent": "LAOpenGeoServer/1.0 (Academic Geospatial Discovery)",
    "Accept": "application/json",
}

# 20 Federated Academic GeoBlacklight Instances (strictly Public open-access queries)
GEOBLACKLIGHT_INSTANCES = [
    {
        "id": "ucsd",
        "name": "UC San Diego (GeoData@UC San Diego)",
        "short_name": "UCSD",
        "home_url": "https://library.ucsd.edu/geodata",
        "mode": "gbl_aardvark",
        "search_url": "https://library.ucsd.edu/geodata/catalog.json",
        "raw_url_template": "https://library.ucsd.edu/geodata/catalog/{doc_id}/raw.json",
        "item_url_template": "https://library.ucsd.edu/geodata/catalog/{doc_id}",
        "browser_search_template": "https://library.ucsd.edu/geodata?q={q}",
        "public_params": {"f[dct_accessRights_s][]": "Public"},
        "headers_profile": "api",
        "featured": True,
        "via_mirror": None,
    },
    {
        "id": "stanford",
        "name": "Stanford University (EarthWorks)",
        "short_name": "Stanford",
        "home_url": "https://earthworks.stanford.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.lib.berkeley.edu/catalog.json",
        "raw_url_template": "https://geodata.lib.berkeley.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://earthworks.stanford.edu/catalog/{doc_id}",
        "browser_search_template": "https://earthworks.stanford.edu/?q={q}&f[dct_accessRights_s][]=Public",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "Stanford",
        },
        "headers_profile": "api",
        "featured": True,
        "via_mirror": "OpenGeoMetadata / Berkeley",
    },
    {
        "id": "berkeley",
        "name": "UC Berkeley (GeoData@UC Berkeley)",
        "short_name": "Berkeley",
        "home_url": "https://geodata.lib.berkeley.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.lib.berkeley.edu/catalog.json",
        "raw_url_template": "https://geodata.lib.berkeley.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geodata.lib.berkeley.edu/catalog/{doc_id}",
        "browser_search_template": "https://geodata.lib.berkeley.edu/?q={q}&f[dct_accessRights_s][]=Public",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "University of California Berkeley",
        },
        "headers_profile": "api",
        "featured": True,
        "via_mirror": None,
    },
    {
        "id": "princeton",
        "name": "Princeton University (Maps & Geospatial Data)",
        "short_name": "Princeton",
        "home_url": "https://maps.princeton.edu",
        "mode": "gbl_v1",
        "search_url": "https://maps.princeton.edu/catalog.json",
        "raw_url_template": "https://maps.princeton.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://maps.princeton.edu/catalog/{doc_id}",
        "browser_search_template": "https://maps.princeton.edu/?q={q}&f[access][]=public",
        "public_params": {"f[access][]": "public"},
        "headers_profile": "api",
        "featured": True,
        "via_mirror": None,
    },
    {
        "id": "ucsb",
        "name": "UC Santa Barbara (UCSB GeoData)",
        "short_name": "UCSB",
        "home_url": "https://geodata.library.ucsb.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.library.ucsb.edu/catalog.json",
        "raw_url_template": "https://geodata.library.ucsb.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geodata.library.ucsb.edu/catalog/{doc_id}",
        "browser_search_template": "https://geodata.library.ucsb.edu/?q={q}&f[dct_accessRights_s][]=Public",
        "public_params": {"f[dct_accessRights_s][]": "Public"},
        "headers_profile": "api",
        "featured": True,
        "via_mirror": None,
    },
    {
        "id": "cornell",
        "name": "Cornell University (CUGIR)",
        "short_name": "Cornell",
        "home_url": "https://cugir.library.cornell.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://cugir.library.cornell.edu/catalog.json",
        "raw_url_template": "https://cugir.library.cornell.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://cugir.library.cornell.edu/catalog/{doc_id}",
        "browser_search_template": "https://cugir.library.cornell.edu/?q={q}",
        "public_params": {},
        "headers_profile": "api",
        "featured": False,
        "via_mirror": None,
    },
    {
        "id": "utexas",
        "name": "UT Austin (Texas GeoData Portal)",
        "short_name": "UT Austin",
        "home_url": "https://geodata.lib.utexas.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.lib.utexas.edu/catalog.json",
        "raw_url_template": "https://geodata.lib.utexas.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geodata.lib.utexas.edu/catalog/{doc_id}",
        "browser_search_template": "https://geodata.lib.utexas.edu/?q={q}&f[dct_accessRights_s][]=Public",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "Texas",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": None,
    },
    {
        "id": "columbia",
        "name": "Columbia University (GeoData)",
        "short_name": "Columbia",
        "home_url": "https://geodata.library.columbia.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.library.columbia.edu/catalog.json",
        "raw_url_template": "https://geodata.library.columbia.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geodata.library.columbia.edu/catalog/{doc_id}",
        "browser_search_template": "https://geodata.library.columbia.edu/?q={q}&f[dct_accessRights_s][]=Public",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "Columbia",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": None,
    },
    {
        "id": "arizona",
        "name": "University of Arizona (GeoData)",
        "short_name": "U Arizona",
        "home_url": "https://geodata.lib.arizona.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.lib.arizona.edu/catalog.json",
        "raw_url_template": "https://geodata.lib.arizona.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geodata.lib.arizona.edu/catalog/{doc_id}",
        "browser_search_template": "https://geodata.lib.arizona.edu/?q={q}&f[dct_accessRights_s][]=Public",
        "public_params": {"f[dct_accessRights_s][]": "Public"},
        "headers_profile": "api",
        "featured": False,
        "via_mirror": None,
    },
    {
        "id": "colorado",
        "name": "CU Boulder (Colorado GeoLibrary)",
        "short_name": "CU Boulder",
        "home_url": "https://geo.colorado.edu",
        "mode": "gbl_v1",
        "search_url": "https://geo.colorado.edu/catalog.json",
        "raw_url_template": "https://geo.colorado.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geo.colorado.edu/catalog/{doc_id}",
        "browser_search_template": "https://geo.colorado.edu/?q={q}",
        "public_params": {},
        "headers_profile": "browser",
        "featured": False,
        "via_mirror": None,
    },
    {
        "id": "leventhal",
        "name": "Leventhal Map Center (Boston Public Library)",
        "short_name": "Leventhal",
        "home_url": "https://collections.leventhalmap.org",
        "mode": "blacklight_search",
        "search_url": "https://collections.leventhalmap.org/search.json",
        "raw_url_template": "https://collections.leventhalmap.org/search/{doc_id}.json",
        "item_url_template": "https://collections.leventhalmap.org/search/{doc_id}",
        "browser_search_template": "https://collections.leventhalmap.org/search?q={q}",
        "public_params": {},
        "headers_profile": "api",
        "featured": False,
        "via_mirror": None,
    },
    {
        "id": "harvard",
        "name": "Harvard Geospatial Library",
        "short_name": "Harvard",
        "home_url": "https://hgl.harvard.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.library.columbia.edu/catalog.json",
        "raw_url_template": "https://geodata.library.columbia.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://hgl.harvard.edu/catalog/{doc_id}",
        "browser_search_template": "https://hgl.harvard.edu/?q={q}",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "Harvard",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / Columbia",
    },
    {
        "id": "nyu",
        "name": "NYU Spatial Data Repository",
        "short_name": "NYU",
        "home_url": "https://geo.nyu.edu",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.lib.utexas.edu/catalog.json",
        "raw_url_template": "https://geodata.lib.utexas.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geodata.lib.utexas.edu/catalog/{doc_id}",
        "browser_search_template": "https://geo.nyu.edu",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "NYU",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / UT Austin",
    },
    {
        "id": "wisconsin",
        "name": "UW–Madison (GeoData@Wisconsin)",
        "short_name": "UW–Madison",
        "home_url": "https://geodata.wisc.edu",
        "mode": "btaa_api",
        "search_url": "https://geo.btaa.org/api/v1/search",
        "raw_url_template": "https://geo.btaa.org/api/v1/resources/{doc_id}",
        "item_url_template": "https://geo.btaa.org/catalog/{doc_id}",
        "browser_search_template": "https://geodata.wisc.edu/?q={q}",
        "public_params": {
            "include_filters[dct_accessRights_s][]": "Public",
            "include_filters[schema_provider_s][]": "University of Wisconsin-Madison",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / BTAA",
    },
    {
        "id": "uwm",
        "name": "UW–Milwaukee (AGSL GeoDiscovery)",
        "short_name": "UW–Milwaukee",
        "home_url": "https://geodiscovery.uwm.edu",
        "mode": "btaa_api",
        "search_url": "https://geo.btaa.org/api/v1/search",
        "raw_url_template": "https://geo.btaa.org/api/v1/resources/{doc_id}",
        "item_url_template": "https://geo.btaa.org/catalog/{doc_id}",
        "browser_search_template": "https://geodiscovery.uwm.edu/?q={q}",
        "public_params": {
            "include_filters[dct_accessRights_s][]": "Public",
            "include_filters[schema_provider_s][]": "American Geographical Society Library – UWM Libraries",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / BTAA",
    },
    {
        "id": "minnesota",
        "name": "University of Minnesota (BTAA Geoportal)",
        "short_name": "U Minnesota",
        "home_url": "https://geo.btaa.org",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.library.columbia.edu/catalog.json",
        "raw_url_template": "https://geodata.library.columbia.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geo.btaa.org/catalog/{doc_id}",
        "browser_search_template": "https://geo.btaa.org/search?q={q}",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "University of Minnesota",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / Columbia",
    },
    {
        "id": "indiana",
        "name": "Indiana University (Spatial Data Portal)",
        "short_name": "Indiana",
        "home_url": "https://geo.btaa.org",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.lib.berkeley.edu/catalog.json",
        "raw_url_template": "https://geodata.lib.berkeley.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geo.btaa.org/catalog/{doc_id}",
        "browser_search_template": "https://geo.btaa.org/search?q={q}",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "Indiana University",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / Berkeley",
    },
    {
        "id": "pennstate",
        "name": "Pennsylvania State University",
        "short_name": "Penn State",
        "home_url": "https://geo.btaa.org",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.library.columbia.edu/catalog.json",
        "raw_url_template": "https://geodata.library.columbia.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geo.btaa.org/catalog/{doc_id}",
        "browser_search_template": "https://geo.btaa.org/search?q={q}",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "Pennsylvania State University",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / Columbia",
    },
    {
        "id": "uchicago",
        "name": "University of Chicago",
        "short_name": "UChicago",
        "home_url": "https://geo.btaa.org",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.lib.berkeley.edu/catalog.json",
        "raw_url_template": "https://geodata.lib.berkeley.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geo.btaa.org/catalog/{doc_id}",
        "browser_search_template": "https://geo.btaa.org/search?q={q}",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "University of Chicago",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / Berkeley",
    },
    {
        "id": "michigan",
        "name": "University of Michigan",
        "short_name": "UMich",
        "home_url": "https://geo.btaa.org",
        "mode": "gbl_aardvark",
        "search_url": "https://geodata.library.columbia.edu/catalog.json",
        "raw_url_template": "https://geodata.library.columbia.edu/catalog/{doc_id}/raw.json",
        "item_url_template": "https://geo.btaa.org/catalog/{doc_id}",
        "browser_search_template": "https://geo.btaa.org/search?q={q}",
        "public_params": {
            "f[dct_accessRights_s][]": "Public",
            "f[schema_provider_s][]": "University of Michigan",
        },
        "headers_profile": "api",
        "featured": False,
        "via_mirror": "OpenGeoMetadata / Columbia",
    },
]

GEOBLACKLIGHT_INSTANCE_MAP = {inst["id"]: inst for inst in GEOBLACKLIGHT_INSTANCES}
FEDERATED_CACHE: dict[tuple, tuple[float, dict]] = {}
FEDERATED_CACHE_TTL = 300.0  # 5 minutes
RAW_RECORD_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
HOST_SEMAPHORES: dict[str, asyncio.Semaphore] = {}


def get_host_semaphore(url: str) -> asyncio.Semaphore:
    host = urlparse(url).hostname or "default"
    sem = HOST_SEMAPHORES.get(host)
    if sem is None:
        # Limit concurrent requests per upstream host to avoid burst 429 rate limits (e.g. BTAA API)
        sem = asyncio.Semaphore(2)
        HOST_SEMAPHORES[host] = sem
    return sem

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
            fcat = classify_format_category(rec)
            rec["format_category"] = fcat
            rec["format_label"] = FORMAT_CATEGORY_LABELS[fcat]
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


def strip_html(val) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        val = " ".join(str(x) for x in val if x)
    text = re.sub(r"<[^>]+>", " ", str(val))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_bl_attr(attrs: dict, *keys) -> str:
    for k in keys:
        v = attrs.get(k)
        if v is None:
            continue
        if isinstance(v, dict):
            inner = v.get("attributes", {}).get("value")
            if inner is not None:
                txt = strip_html(inner)
                if txt:
                    return txt
        elif isinstance(v, list):
            txt = strip_html(v)
            if txt:
                return txt
        else:
            txt = strip_html(v)
            if txt:
                return txt
    return ""


def parse_dcat_bbox(val) -> list[float] | None:
    if not val:
        return None
    if isinstance(val, list):
        if len(val) == 4 and all(isinstance(x, (int, float)) for x in val):
            w, s, e, n = map(float, val)
            return [round(min(w, e), 5), round(min(s, n), 5), round(max(w, e), 5), round(max(s, n), 5)]
        val = val[0] if val else ""
    s_val = str(val).strip()
    m = re.search(
        r"ENVELOPE\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)",
        s_val,
        re.IGNORECASE,
    )
    if m:
        w, e, n, so = map(float, m.groups())
        if -180 <= w <= 180 and -180 <= e <= 180 and -90 <= so <= 90 and -90 <= n <= 90:
            return [round(min(w, e), 5), round(min(so, n), 5), round(max(w, e), 5), round(max(so, n), 5)]
    # Comma-separated W,S,E,N (BTAA dcat_bbox style)
    parts = [p.strip() for p in s_val.split(",")]
    if len(parts) == 4:
        try:
            w, so, e, n = map(float, parts)
            if -180 <= w <= 180 and -180 <= e <= 180 and -90 <= so <= 90 and -90 <= n <= 90:
                return [round(min(w, e), 5), round(min(so, n), 5), round(max(w, e), 5), round(max(so, n), 5)]
        except ValueError:
            pass
    # WKT POLYGON(...)
    coords = re.findall(r"([-\d.]+)\s+([-\d.]+)", s_val)
    if len(coords) >= 3:
        try:
            lons = [float(x) for x, _ in coords]
            lats = [float(y) for _, y in coords]
            return [round(min(lons), 5), round(min(lats), 5), round(max(lons), 5), round(max(lats), 5)]
        except ValueError:
            pass
    return None


def parse_refs_dict(raw_refs) -> dict:
    if isinstance(raw_refs, dict):
        return raw_refs
    if isinstance(raw_refs, str) and raw_refs.strip():
        try:
            parsed = json.loads(raw_refs)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def parse_year_int(val) -> int | None:
    if val is None:
        return None
    if isinstance(val, list):
        val = val[0] if val else None
    if val is None:
        return None
    m = re.search(r"\b(1[5-9]\d{2}|20\d{2})\b", str(val))
    return int(m.group(1)) if m else None


FORMAT_CATEGORY_LABELS = {
    "vector": "GIS Vector",
    "raster": "GIS Raster",
    "scanned_map": "Scanned Map",
}


def classify_format_category(rec: dict, raw_doc: dict | None = None) -> str:
    """
    Classify any local or remote GeoBlacklight record into one of three canonical formats:
    - 'scanned_map': IIIF / Allmaps / historical scanned map sheets
    - 'raster': GeoTIFF / COG / DEM / imagery / XYZ raster tile services
    - 'vector': PostGIS / GeoJSON / Shapefile / Point / Line / Polygon GIS vector layers
    """
    src = str(rec.get("layer_source_type") or "").lower()
    geom = str(rec.get("layer_geom_type_s") or "").lower()
    fmt = ""
    rclass = ""
    rtype = ""
    if raw_doc:
        fmt = strip_html(raw_doc.get("dct_format_s") or raw_doc.get("dc_format_s") or "").lower()
        rclass = strip_html(raw_doc.get("gbl_resourceClass_sm") or "").lower()
        rtype = strip_html(raw_doc.get("gbl_resourceType_sm") or "").lower()
    title = str(rec.get("dct_title_s") or "").lower()

    if src in ("allmaps", "iiif"):
        return "scanned_map"
    if src in ("postgis", "remote_geojson", "framefinder"):
        return "vector"
    if src in ("cog", "xyz"):
        return "raster"

    # Explicit vector signals
    if any(k in fmt for k in ("shapefile", "geojson", "geopackage", "kml", "gml", "csv", "gdb", "geodatabase", "vector")):
        return "vector"
    if geom in ("point", "line", "polygon", "multipolygon", "linestring", "multipoint") or any(
        k in rtype for k in ("point", "line", "polygon", "vector")
    ):
        return "vector"

    # Explicit raster signals
    if any(k in fmt for k in ("geotiff", "tiff", "raster", "grid", "dem", "ascii", "netcdf", "img", "jp2", "mrsid", "ecw")) or any(
        k in rtype for k in ("raster", "imagery", "digital elevation")
    ) or "imagery" in rclass or geom == "raster":
        return "raster"

    # Scanned / historical map signals
    if geom == "image" or "maps" in rclass or "scanned" in title or "historic" in title:
        return "scanned_map"

    return "vector"


def normalize_geom_type(raw_doc: dict) -> str:
    for k in ("layer_geom_type_s", "layer_geom_type_sm", "gbl_resourceType_sm", "gbl_resourceClass_sm", "dc_type_s"):
        v = raw_doc.get(k)
        if not v:
            continue
        txt = (v[0] if isinstance(v, list) else str(v)).lower()
        if "point" in txt:
            return "Point"
        if "line" in txt:
            return "Line"
        if "polygon" in txt or "multipolygon" in txt:
            return "Polygon"
        if "image" in txt:
            return "Image"
        if "raster" in txt or "imagery" in txt:
            return "Raster"
        if "map" in txt:
            return "Image"
    return "Dataset"


def classify_gbl_references(refs: dict, wxs_id: str | None) -> tuple[str, dict]:
    """
    Determine the best Leaflet rendering strategy from GeoBlacklight dct_references_s.
    Returns (layer_source_type, normalized_refs).
    """
    norm_refs = dict(refs)
    if wxs_id:
        norm_refs["urn:wms:layers"] = wxs_id

    wms_url = refs.get("http://www.opengis.net/def/serviceType/ogc/wms")
    # Stanford's legacy geowebservices.stanford.edu DNS is retired; skip it so IIIF/bbox fallback works cleanly
    if wms_url and "geowebservices.stanford.edu" not in str(wms_url) and wxs_id:
        return "wms", norm_refs

    cog_url = refs.get("https://github.com/cogeotiff/cog-spec")
    if cog_url and str(cog_url).startswith(("http://", "https://")) and "{z}" not in str(cog_url):
        norm_refs["urn:cog:url"] = str(cog_url)
        return "cog", norm_refs

    xyz_url = refs.get("https://wiki.osgeo.org/wiki/Tile_Map_Service_Specification") or cog_url
    if xyz_url and "{z}" in str(xyz_url):
        norm_refs["https://schema.org/DownloadAction"] = xyz_url
        return "xyz", norm_refs

    arcgis_tile = refs.get("urn:x-esri:serviceType:ArcGIS#TiledMapLayer")
    if arcgis_tile:
        norm_refs["https://schema.org/DownloadAction"] = arcgis_tile.rstrip("/") + "/tile/{z}/{y}/{x}"
        return "xyz", norm_refs

    geojson_url = refs.get("http://geojson.org/geojson-spec.html")
    if geojson_url and str(geojson_url).startswith(("http://", "https://")):
        return "remote_geojson", norm_refs

    arcgis_feat = refs.get("urn:x-esri:serviceType:ArcGIS#FeatureLayer")
    if arcgis_feat and str(arcgis_feat).startswith(("http://", "https://")):
        norm_refs["http://geojson.org/geojson-spec.html"] = (
            arcgis_feat.rstrip("/") + "/query?where=1%3D1&outFields=*&outSR=4326&f=geojson&resultRecordCount=1000"
        )
        return "remote_geojson", norm_refs

    if refs.get("https://allmaps.org/annotation"):
        return "allmaps", norm_refs

    if refs.get("http://iiif.io/api/image") or refs.get("http://iiif.io/api/presentation#manifest"):
        iiif_img = refs.get("http://iiif.io/api/image")
        if iiif_img and str(iiif_img).startswith(("http://", "https://")):
            base = str(iiif_img).rstrip("/")
            if base.endswith("/info.json"):
                base = base[: -len("/info.json")]
            norm_refs["urn:iiif:service_base"] = base
            norm_refs["urn:iiif:image_url"] = f"{base}/full/1200,/0/default.jpg"
        return "iiif", norm_refs

    return "bbox_footprint", norm_refs


async def extract_iiif_image_service(
    client: httpx.AsyncClient, refs: dict
) -> tuple[str | None, str | None]:
    """
    Resolve (iiif_image_service_base, iiif_full_jpeg_url) from either
    http://iiif.io/api/image or a IIIF v2/v3 presentation manifest.
    """
    img_info = refs.get("http://iiif.io/api/image")
    if img_info and str(img_info).startswith(("http://", "https://")):
        base = str(img_info).rstrip("/")
        if base.endswith("/info.json"):
            base = base[: -len("/info.json")]
        return base, f"{base}/full/1200,/0/default.jpg"

    manifest_url = refs.get("http://iiif.io/api/presentation#manifest")
    if not manifest_url or not str(manifest_url).startswith(("http://", "https://")):
        return None, None
    manifest_url = str(manifest_url)

    cached = IIIF_MANIFEST_CACHE.get(manifest_url)
    if cached is not None:
        return cached

    service_base = None
    direct_img = None
    try:
        r = await client.get(manifest_url, headers=API_HEADERS, timeout=6.0)
        if r.status_code == 200 and "json" in (r.headers.get("content-type") or "").lower():
            m = r.json()
            # IIIF Presentation 3.0 (e.g. Stanford PURL)
            items = m.get("items")
            if isinstance(items, list) and items:
                c0 = items[0] if isinstance(items[0], dict) else {}
                ap_list = c0.get("items") or []
                ap0 = ap_list[0] if isinstance(ap_list, list) and ap_list else {}
                an_list = ap0.get("items") or []
                an0 = an_list[0] if isinstance(an_list, list) and an_list else {}
                body = an0.get("body")
                if isinstance(body, list) and body:
                    body = body[0]
                if isinstance(body, dict):
                    svcs = body.get("service")
                    if isinstance(svcs, list) and svcs and isinstance(svcs[0], dict):
                        service_base = svcs[0].get("id") or svcs[0].get("@id")
                    elif isinstance(svcs, dict):
                        service_base = svcs.get("id") or svcs.get("@id")
                    if not service_base and isinstance(body.get("id"), str):
                        direct_img = body["id"]

            # IIIF Presentation 2.x (e.g. Princeton Figgy, Leventhal Digital Commonwealth)
            if not service_base:
                seqs = m.get("sequences")
                if isinstance(seqs, list) and seqs and isinstance(seqs[0], dict):
                    canvases = seqs[0].get("canvases") or []
                    if isinstance(canvases, list) and canvases and isinstance(canvases[0], dict):
                        imgs = canvases[0].get("images") or []
                        if isinstance(imgs, list) and imgs and isinstance(imgs[0], dict):
                            res = imgs[0].get("resource") or {}
                            if isinstance(res, dict):
                                svc = res.get("service")
                                if isinstance(svc, list) and svc and isinstance(svc[0], dict):
                                    service_base = svc[0].get("@id") or svc[0].get("id")
                                elif isinstance(svc, dict):
                                    service_base = svc.get("@id") or svc.get("id")
                                if not service_base and isinstance(res.get("@id"), str):
                                    direct_img = res["@id"]

            # Thumbnail service fallback
            if not service_base:
                thumb = m.get("thumbnail")
                if isinstance(thumb, list) and thumb:
                    thumb = thumb[0]
                if isinstance(thumb, dict):
                    svc = thumb.get("service")
                    if isinstance(svc, list) and svc and isinstance(svc[0], dict):
                        service_base = svc[0].get("@id") or svc[0].get("id")
                    elif isinstance(svc, dict):
                        service_base = svc.get("@id") or svc.get("id")
                    if not direct_img and isinstance(thumb.get("@id") or thumb.get("id"), str):
                        direct_img = thumb.get("@id") or thumb.get("id")
    except Exception:
        pass

    if service_base:
        service_base = str(service_base).rstrip("/")
        if service_base.endswith("/info.json"):
            service_base = service_base[: -len("/info.json")]
        result = (service_base, f"{service_base}/full/1200,/0/default.jpg")
    else:
        result = (None, direct_img)

    IIIF_MANIFEST_CACHE[manifest_url] = result
    return result


async def prehydrate_rails_record(
    client: httpx.AsyncClient, inst: dict, rec: dict
) -> dict | None:
    """
    Fetch /raw.json for a Rails GeoBlacklight search hit so the card immediately displays
    its real render type (WMS, IIIF, COG, GeoJSON) and bounding box, and rejects non-Public items.
    """
    inst_id = inst["id"]
    doc_id = rec["remote_doc_id"]
    now = time.time()
    cached = RAW_RECORD_CACHE.get((inst_id, doc_id))
    raw_doc = cached[1] if cached and (now - cached[0]) < 1800 else None

    headers = PROXY_HEADERS if inst.get("headers_profile") == "browser" else API_HEADERS
    if raw_doc is None:
        raw_url = inst["raw_url_template"].format(doc_id=doc_id)
        try:
            sem = get_host_semaphore(raw_url)
            async with sem:
                r = await client.get(raw_url, headers=headers, timeout=4.0)
            if r.status_code != 200 or "json" not in (r.headers.get("content-type") or "").lower():
                return rec
            raw_doc = r.json()
            RAW_RECORD_CACHE[(inst_id, doc_id)] = (now, raw_doc)
        except Exception:
            return rec

    access = str(raw_doc.get("dct_accessRights_s") or raw_doc.get("dc_rights_s") or "Public").strip()
    if access.lower() != "public":
        return None

    refs = parse_refs_dict(raw_doc.get("dct_references_s"))
    wxs_id = raw_doc.get("gbl_wxsIdentifier_s") or raw_doc.get("layer_id_s")
    src_type, norm_refs = classify_gbl_references(refs, wxs_id)
    bbox_arr = parse_dcat_bbox(raw_doc.get("dcat_bbox") or raw_doc.get("solr_geom") or raw_doc.get("locn_geometry"))
    item_url = inst["item_url_template"].format(doc_id=doc_id)
    norm_refs.setdefault("http://schema.org/url", item_url)

    rec["dct_title_s"] = strip_html(raw_doc.get("dct_title_s") or raw_doc.get("dc_title_s") or rec["dct_title_s"])
    raw_desc = strip_html(raw_doc.get("dct_description_sm") or raw_doc.get("dc_description_s") or "")
    if raw_desc:
        rec["dct_description_s"] = raw_desc[:320]
    rec["solr_year_i"] = (
        parse_year_int(raw_doc.get("gbl_indexYear_im") or raw_doc.get("solr_year_i") or raw_doc.get("dct_issued_s"))
        or rec.get("solr_year_i")
    )
    rec["layer_geom_type_s"] = normalize_geom_type(raw_doc)
    rec["dcat_bbox"] = str(raw_doc.get("dcat_bbox") or raw_doc.get("solr_geom") or "")
    rec["bbox_array"] = bbox_arr
    rec["layer_source_type"] = src_type
    rec["dct_references_s"] = norm_refs
    rec["dct_spatial_sm"] = raw_doc.get("dct_spatial_sm") or []
    rec["dc_subject_sm"] = raw_doc.get("dct_subject_sm") or raw_doc.get("dc_subject_sm") or []
    fcat = classify_format_category(rec, raw_doc)
    rec["format_category"] = fcat
    rec["format_label"] = FORMAT_CATEGORY_LABELS[fcat]
    # Only mark fully hydrated if no manifest resolution is still needed for IIIF
    rec["hydrated"] = src_type != "iiif" or bool(norm_refs.get("urn:iiif:image_url"))
    return rec


SAFE_HOST_CACHE: dict[str, tuple[float, bool]] = {}
WMS_HEALTH_CACHE: dict[tuple[str, str], tuple[float, tuple[bool, str]]] = {}


async def probe_wms_layer(
    client: httpx.AsyncClient,
    wms_url: str,
    wxs_id: str,
    bbox_arr: list[float] | None,
) -> tuple[bool, str]:
    key = (wms_url, wxs_id)
    now = time.time()
    cached = WMS_HEALTH_CACHE.get(key)
    if cached and (now - cached[0]) < 900:
        return cached[1]

    if bbox_arr and len(bbox_arr) == 4:
        w, s, e, n = bbox_arr
        bbox_str = f"{w},{s},{e},{n}"
    else:
        bbox_str = "-120,33,-116,36"

    params = {
        "service": "WMS",
        "request": "GetMap",
        "layers": wxs_id,
        "styles": "",
        "format": "image/png",
        "transparent": "true",
        "version": "1.1.1",
        "width": "64",
        "height": "64",
        "srs": "EPSG:4326",
        "bbox": bbox_str,
    }
    try:
        r = await client.get(wms_url, params=params, headers=PROXY_HEADERS, timeout=5.5)
        ct = (r.headers.get("content-type") or "").lower()
        if r.status_code == 200 and ct.startswith("image/"):
            res = (True, "ok")
        else:
            txt = r.text[:400]
            m_code = re.search(r'code="([^"]+)"', txt)
            m_msg = re.search(r"<ServiceException\b[^>]*>([^<]+)</ServiceException>", txt, re.S)
            if m_msg:
                msg = re.sub(r"\s+", " ", m_msg.group(1)).strip()
                code = m_code.group(1) if m_code else "WMS Error"
                res = (False, f"{code}: {msg}")
            else:
                res = (False, f"HTTP {r.status_code} ({ct or 'non-image'})")
    except Exception as exc:
        res = (False, f"{type(exc).__name__}: {exc}")

    WMS_HEALTH_CACHE[key] = (now, res)
    return res


def is_safe_public_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = parsed.hostname
        if not host or host.lower() in ("localhost", "127.0.0.1", "::1"):
            return False
        now = time.time()
        cached = SAFE_HOST_CACHE.get(host)
        if cached and (now - cached[0]) < 600:
            return cached[1]
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
        ok = all(ipaddress.ip_address(info[4][0]).is_global for info in infos)
        SAFE_HOST_CACHE[host] = (now, ok)
        return ok
    except Exception:
        return False


async def query_single_gbl_instance(
    client: httpx.AsyncClient,
    inst: dict,
    q: str,
    bbox: tuple[float, float, float, float] | None,
    per_instance: int,
    format_filter: str = "",
) -> tuple[dict, list[dict]]:
    inst_id = inst["id"]
    fmt = format_filter.lower().strip() if format_filter else ""
    if fmt not in ("vector", "raster", "scanned_map"):
        fmt = ""
    bbox_key = tuple(round(x, 3) for x in bbox) if bbox else None
    cache_key = (inst_id, q.lower().strip(), bbox_key, per_instance, fmt)
    now = time.time()
    cached = FEDERATED_CACHE.get(cache_key)
    if cached and (now - cached[0]) < FEDERATED_CACHE_TTL:
        return cached[1]["status"], cached[1]["records"]

    t0 = time.monotonic()
    browser_url = inst["browser_search_template"].format(q=quote_plus(q or ""))

    # Leventhal Map Center holds scanned historical maps only
    if inst["mode"] == "blacklight_search" and fmt in ("vector", "raster"):
        status = {
            "id": inst_id,
            "name": inst["name"],
            "short_name": inst["short_name"],
            "home_url": inst["home_url"],
            "via_mirror": None,
            "state": "ok",
            "hits": 0,
            "shown": 0,
            "latency_ms": 0.0,
            "note": "Scanned maps only",
            "browser_search_url": browser_url,
        }
        return status, []

    headers = PROXY_HEADERS if inst.get("headers_profile") == "browser" else API_HEADERS
    params = dict(inst.get("public_params") or {})
    if q:
        params["q"] = q
    fetch_count = min(max(per_instance * 2, 6), 10) if fmt in ("vector", "raster") else per_instance
    params["per_page"] = str(fetch_count)

    # Apply upstream format facets where supported so targeted searches pull matching records
    if fmt:
        if inst["mode"] == "gbl_aardvark":
            if fmt == "scanned_map":
                params["f[gbl_resourceClass_sm][]"] = "Maps"
            elif fmt == "vector":
                params["f[gbl_resourceClass_sm][]"] = "Datasets"
        elif inst["mode"] == "btaa_api":
            if fmt == "scanned_map":
                params["include_filters[gbl_resourceClass_sm][]"] = "Maps"
            elif fmt == "vector":
                params["include_filters[gbl_resourceClass_sm][]"] = "Datasets"
        elif inst["mode"] == "gbl_v1" and inst_id == "princeton":
            if fmt == "scanned_map":
                params["f[layer_geom_type_sm][]"] = "Image"
            elif fmt == "raster":
                params["f[layer_geom_type_sm][]"] = "Raster"

    if bbox:
        w, s, e, n = bbox
        if inst["mode"] == "btaa_api":
            params["include_filters[geo][type]"] = "bbox"
            params["include_filters[geo][field]"] = "dcat_bbox"
            params["include_filters[geo][top_left][lat]"] = f"{n:.5f}"
            params["include_filters[geo][top_left][lon]"] = f"{w:.5f}"
            params["include_filters[geo][bottom_right][lat]"] = f"{s:.5f}"
            params["include_filters[geo][bottom_right][lon]"] = f"{e:.5f}"
        elif inst["mode"] in ("gbl_aardvark", "gbl_v1"):
            params["bbox"] = f"{w:.5f} {s:.5f} {e:.5f} {n:.5f}"

    sem = get_host_semaphore(inst["search_url"])
    try:
        async with sem:
            resp = await client.get(inst["search_url"], params=params, headers=headers, timeout=6.5)
            if resp.status_code == 429:
                await asyncio.sleep(0.45)
                resp = await client.get(inst["search_url"], params=params, headers=headers, timeout=6.5)
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        ct = (resp.headers.get("content-type") or "").lower()
        body_snippet = resp.text[:450] if "json" not in ct else ""

        if resp.status_code in (202, 403, 429, 503) or (
            "json" not in ct
            and any(
                tok in body_snippet.lower()
                for tok in ("within.website", "not a bot", "security check", "request rejected", "anubis")
            )
        ):
            note = (
                "Blocked by Anubis JS Proof-of-Work challenge"
                if "within.website" in body_snippet.lower() or "not a bot" in body_snippet.lower()
                else f"Blocked by upstream WAF (HTTP {resp.status_code})"
            )
            status = {
                "id": inst_id,
                "name": inst["name"],
                "short_name": inst["short_name"],
                "home_url": inst["home_url"],
                "via_mirror": inst.get("via_mirror"),
                "state": "waf_blocked",
                "hits": 0,
                "shown": 0,
                "latency_ms": latency_ms,
                "note": note,
                "browser_search_url": browser_url,
            }
            if resp.status_code != 429:
                FEDERATED_CACHE[cache_key] = (now, {"status": status, "records": []})
            return status, []

        if resp.status_code != 200 or "json" not in ct:
            status = {
                "id": inst_id,
                "name": inst["name"],
                "short_name": inst["short_name"],
                "home_url": inst["home_url"],
                "via_mirror": inst.get("via_mirror"),
                "state": "error",
                "hits": 0,
                "shown": 0,
                "latency_ms": latency_ms,
                "note": f"HTTP {resp.status_code}",
                "browser_search_url": browser_url,
            }
            return status, []

        payload = resp.json()
        raw_items = payload.get("data") if isinstance(payload.get("data"), list) else []
        meta = payload.get("meta") or {}
        total_hits = (
            (meta.get("pages") or {}).get("total_count")
            if isinstance(meta.get("pages"), dict)
            else meta.get("totalCount")
        )
        if total_hits is None:
            total_hits = len(raw_items)

        records = []
        for item in raw_items[:fetch_count]:
            doc_id = str(item.get("id") or "").strip()
            if not doc_id:
                continue
            attrs = item.get("attributes") or {}

            if inst["mode"] == "btaa_api":
                ogm = attrs.get("ogm") or {}
                access = str(ogm.get("dct_accessRights_s") or "Public").strip()
                if access.lower() != "public":
                    continue
                RAW_RECORD_CACHE[(inst_id, doc_id)] = (now, ogm)
                refs = parse_refs_dict(ogm.get("dct_references_s"))
                wxs_id = ogm.get("gbl_wxsIdentifier_s") or ogm.get("layer_id_s")
                src_type, norm_refs = classify_gbl_references(refs, wxs_id)
                bbox_arr = parse_dcat_bbox(ogm.get("dcat_bbox") or ogm.get("locn_geometry"))
                title = strip_html(ogm.get("dct_title_s") or doc_id)
                desc = strip_html(ogm.get("dct_description_sm") or "")
                year = parse_year_int(ogm.get("gbl_indexYear_im") or ogm.get("dct_issued_s"))
                geom_type = normalize_geom_type(ogm)
                prov = strip_html(ogm.get("schema_provider_s") or inst["name"])
                rec = {
                    "id": f"gbl:{inst_id}:{doc_id}",
                    "remote_doc_id": doc_id,
                    "instance_id": inst_id,
                    "instance_name": inst["name"],
                    "instance_short": inst["short_name"],
                    "via_mirror": inst.get("via_mirror"),
                    "is_remote": True,
                    "hydrated": True,
                    "item_url": inst["item_url_template"].format(doc_id=doc_id),
                    "dct_title_s": title,
                    "dct_description_s": desc[:320],
                    "dct_accessRights_s": "Public",
                    "dc_rights_s": "Public",
                    "dct_provenance_s": prov,
                    "layer_geom_type_s": geom_type,
                    "solr_year_i": year,
                    "dcat_bbox": ogm.get("dcat_bbox") or "",
                    "bbox_array": bbox_arr,
                    "layer_source_type": src_type,
                    "dct_references_s": norm_refs,
                    "default_style": {"opacity": 0.78, "color": "#8b1a1a"},
                }
                fcat = classify_format_category(rec, ogm)
                rec["format_category"] = fcat
                rec["format_label"] = FORMAT_CATEGORY_LABELS[fcat]
            elif inst["mode"] == "blacklight_search":
                # Leventhal Map Center (Boston Public Library) — all public digital collections
                title = extract_bl_attr(attrs, "title_info_primary_tsi", "title") or doc_id
                desc = extract_bl_attr(attrs, "abstract_tsi", "note_tsim", "subject_geographic_sim")
                year = parse_year_int(attrs.get("date_start_dtsi") or attrs.get("date_tsim"))
                iiif_manifest = f"https://collections.leventhalmap.org/search/{doc_id}/manifest"
                refs = {
                    "http://schema.org/url": inst["item_url_template"].format(doc_id=doc_id),
                    "http://iiif.io/api/presentation#manifest": iiif_manifest,
                }
                rec = {
                    "id": f"gbl:{inst_id}:{doc_id}",
                    "remote_doc_id": doc_id,
                    "instance_id": inst_id,
                    "instance_name": inst["name"],
                    "instance_short": inst["short_name"],
                    "via_mirror": None,
                    "is_remote": True,
                    "hydrated": False,
                    "item_url": inst["item_url_template"].format(doc_id=doc_id),
                    "dct_title_s": title,
                    "dct_description_s": desc[:320],
                    "dct_accessRights_s": "Public",
                    "dc_rights_s": "Public",
                    "dct_provenance_s": inst["name"],
                    "layer_geom_type_s": "Image",
                    "solr_year_i": year,
                    "dcat_bbox": "",
                    "bbox_array": None,
                    "layer_source_type": "iiif",
                    "format_category": "scanned_map",
                    "format_label": FORMAT_CATEGORY_LABELS["scanned_map"],
                    "dct_references_s": refs,
                    "default_style": {"opacity": 0.84, "color": "#6b2137"},
                }
            else:
                # Standard Rails GeoBlacklight (v4 Aardvark or v1)
                title = extract_bl_attr(attrs, "title", "dc_title_s", "dct_title_s") or doc_id
                desc = extract_bl_attr(attrs, "dct_description_sm", "dc_description_s", "dct_description_s")
                creator = extract_bl_attr(attrs, "dct_creator_sm", "dc_creator_sm", "dc_publisher_s", "dct_publisher_sm")
                if not desc and creator:
                    desc = f"Creator / Publisher: {creator}"
                year = parse_year_int(
                    extract_bl_attr(attrs, "gbl_indexYear_im", "solr_year_i", "dct_issued_s")
                )
                item_link = (item.get("links") or {}).get("self") or inst["item_url_template"].format(doc_id=doc_id)
                if inst.get("via_mirror"):
                    item_link = inst["item_url_template"].format(doc_id=doc_id)
                rec = {
                    "id": f"gbl:{inst_id}:{doc_id}",
                    "remote_doc_id": doc_id,
                    "instance_id": inst_id,
                    "instance_name": inst["name"],
                    "instance_short": inst["short_name"],
                    "via_mirror": inst.get("via_mirror"),
                    "is_remote": True,
                    "hydrated": False,
                    "item_url": item_link,
                    "dct_title_s": title,
                    "dct_description_s": desc[:320],
                    "dct_accessRights_s": "Public",
                    "dc_rights_s": "Public",
                    "dct_provenance_s": inst["name"],
                    "layer_geom_type_s": "Dataset",
                    "solr_year_i": year,
                    "dcat_bbox": "",
                    "bbox_array": None,
                    "layer_source_type": "geoblacklight",
                    "dct_references_s": {"http://schema.org/url": item_link},
                    "default_style": {"opacity": 0.75, "color": "#38bdf8"},
                }

            if is_strictly_public(rec):
                records.append(rec)

        if inst["mode"] in ("gbl_aardvark", "gbl_v1") and records:
            hydrated_list = await asyncio.gather(
                *(prehydrate_rails_record(client, inst, r) for r in records)
            )
            records = [r for r in hydrated_list if r is not None and is_strictly_public(r)]

        for r in records:
            if not r.get("format_category"):
                fcat = classify_format_category(r)
                r["format_category"] = fcat
                r["format_label"] = FORMAT_CATEGORY_LABELS[fcat]

        if fmt:
            records = [r for r in records if r.get("format_category") == fmt]
        records = records[:per_instance]

        status = {
            "id": inst_id,
            "name": inst["name"],
            "short_name": inst["short_name"],
            "home_url": inst["home_url"],
            "via_mirror": inst.get("via_mirror"),
            "state": "ok",
            "hits": int(total_hits),
            "shown": len(records),
            "latency_ms": latency_ms,
            "note": f"via {inst['via_mirror']}" if inst.get("via_mirror") else "Direct JSON",
            "browser_search_url": browser_url,
        }
        FEDERATED_CACHE[cache_key] = (now, {"status": status, "records": records})
        return status, records
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        status = {
            "id": inst_id,
            "name": inst["name"],
            "short_name": inst["short_name"],
            "home_url": inst["home_url"],
            "via_mirror": inst.get("via_mirror"),
            "state": "error",
            "hits": 0,
            "shown": 0,
            "latency_ms": latency_ms,
            "note": type(exc).__name__,
            "browser_search_url": browser_url,
        }
        return status, []


class CatalogInstancesHandler(BaseAPIHandler):
    async def get(self):
        async with self.admin_pool.acquire() as conn:
            local_count = await conn.fetchval(
                "SELECT COUNT(*) FROM geoblacklight_catalog WHERE dct_accessRights_s = 'Public' AND dc_rights_s = 'Public';"
            )
        self.write_json(
            {
                "total_instances": len(GEOBLACKLIGHT_INSTANCES),
                "local_cache_count": int(local_count or 0),
                "access_policy": "Strictly Public (dct_accessRights_s = 'Public')",
                "instances": [
                    {
                        "id": inst["id"],
                        "name": inst["name"],
                        "short_name": inst["short_name"],
                        "home_url": inst["home_url"],
                        "featured": inst["featured"],
                        "via_mirror": inst.get("via_mirror"),
                        "mode": inst["mode"],
                    }
                    for inst in GEOBLACKLIGHT_INSTANCES
                ],
            }
        )


class FederatedCatalogHandler(BaseAPIHandler):
    async def get(self):
        q = (self.get_argument("q", "") or "").strip()
        instances_param = (self.get_argument("instances", "all") or "all").strip().lower()
        fmt = (self.get_argument("format", "") or "").strip().lower()
        if fmt not in ("vector", "raster", "scanned_map"):
            fmt = ""
        bbox = parse_bbox(self.get_argument("bbox", None))
        include_local = (self.get_argument("include_local", "true") or "true").lower() in ("true", "1", "yes")
        try:
            per_instance = max(1, min(int(self.get_argument("per_instance", "4")), 15))
        except ValueError:
            per_instance = 4

        if instances_param in ("", "all"):
            selected = list(GEOBLACKLIGHT_INSTANCES)
        elif instances_param == "none":
            selected = []
        else:
            wanted = [s.strip() for s in instances_param.split(",") if s.strip()]
            selected = [GEOBLACKLIGHT_INSTANCE_MAP[i] for i in wanted if i in GEOBLACKLIGHT_INSTANCE_MAP]

        local_records = []
        if include_local:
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
                            WHEN 'wms' THEN 4
                            ELSE 5
                        END,
                        dct_title_s ASC
                    """
                )
            ql = q.lower()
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
                if ql:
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
                    if ql not in haystack:
                        continue
                if bbox and rec.get("bbox_array") and len(rec["bbox_array"]) == 4:
                    rw, rs, re_, rn = rec["bbox_array"]
                    bw, bs, be, bn = bbox
                    if re_ < bw or rw > be or rn < bs or rs > bn:
                        continue
                fcat = classify_format_category(rec)
                rec["format_category"] = fcat
                rec["format_label"] = FORMAT_CATEGORY_LABELS[fcat]
                if fmt and fcat != fmt:
                    continue
                rec["instance_id"] = "local"
                rec["instance_name"] = "Local CA Cache (PostGIS 16)"
                rec["instance_short"] = "Local Cache"
                rec["is_remote"] = False
                rec["hydrated"] = True
                rec["item_url"] = (rec.get("dct_references_s") or {}).get("http://schema.org/url")
                local_records.append(rec)

        instance_statuses = []
        remote_records = []
        if selected:
            tasks = [
                query_single_gbl_instance(self.http_client, inst, q, bbox, per_instance, fmt)
                for inst in selected
            ]
            results = await asyncio.gather(*tasks)
            seen_doc_ids = set()
            for st, recs in results:
                instance_statuses.append(st)
                for rec in recs:
                    dedup_key = rec.get("remote_doc_id") or rec["id"]
                    if dedup_key in seen_doc_ids:
                        continue
                    seen_doc_ids.add(dedup_key)
                    remote_records.append(rec)

        draw_rank = {
            "wms": 1,
            "allmaps": 2,
            "cog": 3,
            "iiif": 4,
            "remote_geojson": 5,
            "xyz": 6,
            "bbox_footprint": 9,
            "geoblacklight": 10,
        }
        remote_records.sort(key=lambda r: (draw_rank.get(r.get("layer_source_type"), 8), r.get("dct_title_s", "")))

        combined = local_records + remote_records
        ok_count = sum(1 for s in instance_statuses if s["state"] == "ok")
        waf_count = sum(1 for s in instance_statuses if s["state"] == "waf_blocked")
        total_remote_hits = sum(int(s.get("hits") or 0) for s in instance_statuses)

        self.write_json(
            {
                "query": q,
                "access_filter": "dct_accessRights_s = 'Public'",
                "instances_queried": len(selected),
                "instances_ok": ok_count,
                "instances_waf_blocked": waf_count,
                "local_count": len(local_records),
                "remote_shown": len(remote_records),
                "remote_total_hits": total_remote_hits,
                "total": len(combined),
                "instance_statuses": instance_statuses,
                "records": combined,
            }
        )


class GeoBlacklightResolveHandler(BaseAPIHandler):
    async def get(self):
        inst_id = (self.get_argument("instance", "") or "").strip().lower()
        doc_id = (self.get_argument("id", "") or "").strip()
        inst = GEOBLACKLIGHT_INSTANCE_MAP.get(inst_id)
        if not inst or not doc_id:
            self.write_json({"error": "Provide valid ?instance=<id>&id=<doc_id>"}, status=400)
            return

        now = time.time()
        cached = RAW_RECORD_CACHE.get((inst_id, doc_id))
        raw_doc = cached[1] if cached and (now - cached[0]) < 1800 else None

        headers = PROXY_HEADERS if inst.get("headers_profile") == "browser" else API_HEADERS
        if raw_doc is None:
            raw_url = inst["raw_url_template"].format(doc_id=doc_id)
            try:
                r = await self.http_client.get(raw_url, headers=headers, timeout=12.0)
                if r.status_code != 200 or "json" not in (r.headers.get("content-type") or "").lower():
                    self.write_json(
                        {
                            "error": f"Could not fetch raw GeoBlacklight metadata (HTTP {r.status_code})",
                            "item_url": inst["item_url_template"].format(doc_id=doc_id),
                        },
                        status=502,
                    )
                    return
                raw_doc = r.json()
                if inst["mode"] == "btaa_api" and isinstance(raw_doc.get("data"), dict):
                    raw_doc = (raw_doc["data"].get("attributes") or {}).get("ogm") or raw_doc
                RAW_RECORD_CACHE[(inst_id, doc_id)] = (now, raw_doc)
            except Exception as exc:
                self.write_json({"error": f"Upstream metadata error: {exc}"}, status=502)
                return

        # Enforce strictly Public open-access
        if inst["mode"] != "blacklight_search":
            access = str(
                raw_doc.get("dct_accessRights_s") or raw_doc.get("dc_rights_s") or "Public"
            ).strip()
            if access.lower() != "public":
                self.write_json(
                    {
                        "error": f"Rejected: record has access rights '{access}' (strictly Public open-access only).",
                        "dct_accessRights_s": access,
                    },
                    status=403,
                )
                return

        if inst["mode"] == "blacklight_search":
            data_obj = (raw_doc.get("data") or {}).get("attributes") or raw_doc
            title = extract_bl_attr(data_obj, "title_info_primary_tsi", "title") or doc_id
            desc = extract_bl_attr(data_obj, "abstract_tsi", "note_tsim")
            year = parse_year_int(data_obj.get("date_start_dtsi") or data_obj.get("date_tsim"))
            bbox_arr = parse_dcat_bbox(data_obj.get("bounding_box_ssim") or data_obj.get("subject_bbox_geospatial"))
            iiif_manifest = f"https://collections.leventhalmap.org/search/{doc_id}/manifest"
            refs = {
                "http://schema.org/url": inst["item_url_template"].format(doc_id=doc_id),
                "http://iiif.io/api/presentation#manifest": iiif_manifest,
            }
            wxs_id = None
            spatial = data_obj.get("subject_geographic_sim") or []
            subjects = data_obj.get("subject_topic_sim") or []
            geom_type = "Raster"
        else:
            title = strip_html(raw_doc.get("dct_title_s") or raw_doc.get("dc_title_s") or doc_id)
            desc = strip_html(raw_doc.get("dct_description_sm") or raw_doc.get("dc_description_s") or "")
            year = parse_year_int(
                raw_doc.get("gbl_indexYear_im") or raw_doc.get("solr_year_i") or raw_doc.get("dct_issued_s")
            )
            bbox_arr = parse_dcat_bbox(
                raw_doc.get("dcat_bbox") or raw_doc.get("solr_geom") or raw_doc.get("locn_geometry")
            )
            refs = parse_refs_dict(raw_doc.get("dct_references_s"))
            wxs_id = raw_doc.get("gbl_wxsIdentifier_s") or raw_doc.get("layer_id_s")
            spatial = raw_doc.get("dct_spatial_sm") or []
            subjects = raw_doc.get("dct_subject_sm") or raw_doc.get("dc_subject_sm") or []
            geom_type = normalize_geom_type(raw_doc)

        src_type, norm_refs = classify_gbl_references(refs, wxs_id)
        style = {"opacity": 0.78, "color": "#8b1a1a"}
        wms_error = None

        # Verify remote WMS actually serves an image (catch unpublished/deleted university GeoServer layers)
        if src_type == "wms":
            wms_url = norm_refs.get("http://www.opengis.net/def/serviceType/ogc/wms")
            if wms_url and wxs_id:
                ok_wms, reason = await probe_wms_layer(self.http_client, str(wms_url), str(wxs_id), bbox_arr)
                if not ok_wms:
                    wms_error = reason
                    fallback_refs = {
                        k: v
                        for k, v in refs.items()
                        if k != "http://www.opengis.net/def/serviceType/ogc/wms"
                    }
                    src_type, norm_refs = classify_gbl_references(fallback_refs, None)
                    norm_refs["http://www.opengis.net/def/serviceType/ogc/wms"] = wms_url
                    norm_refs["urn:wms:layers"] = wxs_id

        # If IIIF image/manifest exists, extract real IIIF JPEG overlay URL AND check Allmaps for warping!
        if src_type == "iiif":
            svc_base, jpg_url = await extract_iiif_image_service(self.http_client, norm_refs)
            if svc_base:
                norm_refs["urn:iiif:service_base"] = svc_base
            if jpg_url:
                norm_refs["urn:iiif:image_url"] = jpg_url

            candidates = []
            if svc_base:
                candidates.append(svc_base)
            man_url = norm_refs.get("http://iiif.io/api/presentation#manifest")
            if man_url:
                candidates.append(str(man_url))

            for cand in candidates:
                try:
                    am_resp = await self.http_client.get(
                        "https://annotations.allmaps.org/",
                        params={"url": cand},
                        timeout=3.5,
                    )
                    if am_resp.status_code == 200:
                        am_data = am_resp.json()
                        am_items = (
                            am_data.get("items")
                            if am_data.get("type") == "AnnotationPage"
                            else ([am_data] if am_data.get("type") == "Annotation" else [])
                        )
                        if am_items:
                            summary = summarize_allmaps_annotation(am_items[0])
                            if summary:
                                src_type = "allmaps"
                                norm_refs["https://allmaps.org/annotation"] = summary["annotation_url"]
                                norm_refs["https://schema.org/DownloadAction"] = summary["tile_url"]
                                style["allmaps_id"] = summary["allmaps_id"]
                                if not bbox_arr and summary.get("bbox"):
                                    bbox_arr = summary["bbox"]
                                break
                except Exception:
                    pass

        item_url = inst["item_url_template"].format(doc_id=doc_id)
        norm_refs.setdefault("http://schema.org/url", item_url)

        resolved_payload = {
            "id": f"gbl:{inst_id}:{doc_id}",
            "remote_doc_id": doc_id,
            "instance_id": inst_id,
            "instance_name": inst["name"],
            "instance_short": inst["short_name"],
            "via_mirror": inst.get("via_mirror"),
            "is_remote": True,
            "hydrated": True,
            "item_url": item_url,
            "dct_title_s": title,
            "dct_description_s": desc,
            "dct_accessRights_s": "Public",
            "dc_rights_s": "Public",
            "dct_provenance_s": strip_html(
                raw_doc.get("schema_provider_s") or raw_doc.get("dct_provenance_s") or inst["name"]
            ),
            "layer_geom_type_s": geom_type,
            "dct_spatial_sm": spatial if isinstance(spatial, list) else [spatial],
            "dc_subject_sm": subjects if isinstance(subjects, list) else [subjects],
            "solr_year_i": year,
            "dcat_bbox": str(raw_doc.get("dcat_bbox") or raw_doc.get("solr_geom") or ""),
            "bbox_array": bbox_arr,
            "layer_source_type": src_type,
            "wms_error": wms_error,
            "dct_references_s": norm_refs,
            "default_style": style,
        }
        fcat = classify_format_category(resolved_payload, raw_doc)
        resolved_payload["format_category"] = fcat
        resolved_payload["format_label"] = FORMAT_CATEGORY_LABELS[fcat]
        self.write_json(resolved_payload)


def _mercator_bbox_to_wgs84(bbox_str: str) -> str | None:
    try:
        x1, y1, x2, y2 = [float(p.strip()) for p in bbox_str.split(",")]
        def inv(x, y):
            lon = (x / 20037508.34) * 180.0
            lat = (y / 20037508.34) * 180.0
            lat = 180.0 / math.pi * (2.0 * math.atan(math.exp(lat * math.pi / 180.0)) - math.pi / 2.0)
            return lon, lat
        w, s = inv(x1, y1)
        e, n = inv(x2, y2)
        return f"{w:.6f},{s:.6f},{e:.6f},{n:.6f}"
    except Exception:
        return None


class ProxyWMSHandler(BaseAPIHandler):
    async def get(self):
        target = (self.get_argument("url", "") or "").strip()
        if not target or not is_safe_public_url(target):
            self.set_status(400)
            self.finish("Invalid WMS URL")
            return
        forward_params = {}
        for k, vals in self.request.query_arguments.items():
            if k.lower() == "url" or not vals:
                continue
            forward_params[k] = vals[-1].decode("utf-8", errors="ignore")
        try:
            resp = await self.http_client.get(
                target,
                params=forward_params,
                headers=PROXY_HEADERS,
                timeout=12.0,
            )
            ct = resp.headers.get("content-type", "image/png")
            # Auto-retry in EPSG:4326 if upstream WMS rejects EPSG:3857 with a ServiceException XML
            if (resp.status_code != 200 or not ct.lower().startswith("image/")) and (
                forward_params.get("srs", "").upper() == "EPSG:3857"
                or forward_params.get("SRS", "").upper() == "EPSG:3857"
            ):
                bbox_key = "bbox" if "bbox" in forward_params else ("BBOX" if "BBOX" in forward_params else None)
                if bbox_key:
                    wgs_bbox = _mercator_bbox_to_wgs84(forward_params[bbox_key])
                    if wgs_bbox:
                        retry_params = dict(forward_params)
                        retry_params[bbox_key] = wgs_bbox
                        if "srs" in retry_params:
                            retry_params["srs"] = "EPSG:4326"
                        if "SRS" in retry_params:
                            retry_params["SRS"] = "EPSG:4326"
                        resp = await self.http_client.get(
                            target,
                            params=retry_params,
                            headers=PROXY_HEADERS,
                            timeout=12.0,
                        )
                        ct = resp.headers.get("content-type", "image/png")

            if resp.status_code == 200 and ct.lower().startswith("image/"):
                self.set_header("Content-Type", ct)
                self.set_header("Cache-Control", "public, max-age=3600")
                self.finish(resp.content)
            else:
                print(f"[wms-proxy] non-image from {target}: HTTP {resp.status_code} {ct} {resp.text[:160]}")
                buf = io.BytesIO()
                Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(buf, format="PNG")
                self.set_header("Content-Type", "image/png")
                self.finish(buf.getvalue())
        except Exception as exc:
            print(f"[wms-proxy] error for {target}: {exc}")
            buf = io.BytesIO()
            Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(buf, format="PNG")
            self.set_header("Content-Type", "image/png")
            self.finish(buf.getvalue())


class ProxyImageHandler(BaseAPIHandler):
    async def get(self):
        target = (self.get_argument("url", "") or "").strip()
        if not target or not is_safe_public_url(target):
            self.set_status(400)
            self.finish("Invalid image URL")
            return
        try:
            resp = await self.http_client.get(target, headers=PROXY_HEADERS, timeout=20.0)
            ct = resp.headers.get("content-type", "image/jpeg")
            if resp.status_code == 200 and ct.lower().startswith("image/"):
                self.set_header("Content-Type", ct)
                self.set_header("Cache-Control", "public, max-age=86400")
                self.finish(resp.content)
            else:
                print(f"[img-proxy] failed {target}: HTTP {resp.status_code} {ct}")
                self.set_status(502)
                self.finish("Upstream image failed")
        except Exception as exc:
            print(f"[img-proxy] error {target}: {exc}")
            self.set_status(502)
            self.finish(str(exc))


def _render_cog_png_bytes(tif_bytes: bytes, max_dim: int = 1280) -> bytes:
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(io.BytesIO(tif_bytes)) as img:
        n_frames = getattr(img, "n_frames", 1)
        chosen = 0
        for idx in range(n_frames):
            img.seek(idx)
            if max(img.size) >= 700:
                chosen = idx
        img.seek(chosen)
        img.load()
        if img.mode not in ("RGB", "RGBA"):
            if img.mode in ("I", "I;16", "F"):
                arr = np.array(img, dtype=np.float32)
                valid = arr[np.isfinite(arr) & (arr > -9990)]
                if valid.size:
                    lo, hi = float(np.percentile(valid, 2)), float(np.percentile(valid, 98))
                    arr = np.clip((arr - lo) / max(hi - lo, 1e-5) * 255.0, 0, 255).astype(np.uint8)
                else:
                    arr = np.zeros_like(arr, dtype=np.uint8)
                img = Image.fromarray(arr, mode="L").convert("RGBA")
            else:
                img = img.convert("RGBA")
        else:
            img = img.convert("RGBA")
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        # Make pure-black nodata collar pixels transparent
        arr = np.array(img)
        if arr.ndim == 3 and arr.shape[2] == 4:
            black_mask = (arr[:, :, 0] < 4) & (arr[:, :, 1] < 4) & (arr[:, :, 2] < 4)
            arr[black_mask, 3] = 0
            img = Image.fromarray(arr, mode="RGBA")
        out = io.BytesIO()
        img.save(out, format="PNG", optimize=True)
        return out.getvalue()


class ProxyCOGHandler(BaseAPIHandler):
    async def get(self):
        target = (self.get_argument("url", "") or "").strip()
        if not target or not is_safe_public_url(target):
            self.write_json({"error": "Invalid or disallowed COG URL"}, status=400)
            return
        key = hashlib.sha256(target.encode("utf-8")).hexdigest()[:24]
        cache_path = os.path.join(COG_CACHE_DIR, f"{key}.png")
        if os.path.exists(cache_path):
            with open(cache_path, "rb") as f:
                self.set_header("Content-Type", "image/png")
                self.set_header("Cache-Control", "public, max-age=86400")
                self.finish(f.read())
            return

        try:
            head = await self.http_client.head(target, headers=API_HEADERS, timeout=10.0)
            clen = int(head.headers.get("content-length") or 0)
            if clen > 130 * 1024 * 1024:
                self.write_json({"error": "COG file exceeds 130 MB preview limit"}, status=413)
                return
            resp = await self.http_client.get(target, headers=API_HEADERS, timeout=45.0)
            resp.raise_for_status()
            png_bytes = await asyncio.to_thread(_render_cog_png_bytes, resp.content, 1280)
            with open(cache_path, "wb") as f:
                f.write(png_bytes)
            self.set_header("Content-Type", "image/png")
            self.set_header("Cache-Control", "public, max-age=86400")
            self.finish(png_bytes)
        except Exception as exc:
            self.write_json({"error": f"COG raster render failed: {exc}"}, status=502)


class ProxyGeoJSONHandler(BaseAPIHandler):
    async def get(self):
        target = (self.get_argument("url", "") or "").strip()
        if not target or not is_safe_public_url(target):
            self.write_json({"error": "Invalid or disallowed external URL"}, status=400)
            return
        try:
            resp = await self.http_client.get(target, headers=API_HEADERS, timeout=15.0)
            resp.raise_for_status()
            if len(resp.content) > 5 * 1024 * 1024:
                self.write_json({"error": "Remote GeoJSON exceeds 5 MB limit"}, status=413)
                return
            self.write_json(resp.json())
        except Exception as exc:
            self.write_json({"error": f"GeoJSON proxy failed: {exc}"}, status=502)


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
            (r"/api/catalog/instances", CatalogInstancesHandler),
            (r"/api/catalog/federated", FederatedCatalogHandler),
            (r"/api/geoblacklight/resolve", GeoBlacklightResolveHandler),
            (r"/api/layers/([a-z0-9_]+)/geojson", PostGISLayerHandler),
            (r"/api/tables", TablesMetadataHandler),
            (r"/api/sql", SpatialSQLConsoleHandler),
            (r"/api/framefinder/query", FrameFinderQueryHandler),
            (r"/api/framefinder/preview", FrameFinderPreviewHandler),
            (r"/api/allmaps/search", AllmapsSearchHandler),
            (r"/api/allmaps/resolve", AllmapsResolveHandler),
            (r"/api/proxy/wms", ProxyWMSHandler),
            (r"/api/proxy/image", ProxyImageHandler),
            (r"/api/proxy/cog", ProxyCOGHandler),
            (r"/api/proxy/geojson", ProxyGeoJSONHandler),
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
    tornado.log.enable_pretty_logging()
    app = await create_app()
    app.listen(PORT, address="0.0.0.0")
    print(f"[geoserver] Listening on http://0.0.0.0:{PORT}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
