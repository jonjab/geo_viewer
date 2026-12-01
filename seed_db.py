#!/usr/bin/env python3
"""
Seed script for Los Angeles PostGIS 16 GeoServer & UCSB Aerial Photography FrameFinder.
Populates local PostGIS spatial layers, computes aerial photo ground footprints,
creates a safe SQL console role, and registers strictly Public GeoBlacklight catalog records.
"""

import json
import re
import time
from datetime import datetime, timezone
import httpx
import psycopg2
from psycopg2.extras import execute_values

DB_DSN = "dbname=geoserver user=postgres password=postgres host=127.0.0.1 port=5432"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
}


def wait_for_postgres(max_wait: int = 30):
    start = time.time()
    while time.time() - start < max_wait:
        try:
            conn = psycopg2.connect(DB_DSN)
            conn.close()
            return
        except psycopg2.OperationalError:
            time.sleep(1)
    raise RuntimeError("Timed out waiting for PostGIS on 127.0.0.1:5432")


def parse_scan_url(scan_html: str) -> str | None:
    if not scan_html or not scan_html.strip():
        return None
    m = re.search(r'href=["\']?([^"\'\s>]+)', scan_html, re.IGNORECASE)
    if m:
        url = m.group(1).strip()
        if url.startswith("http://"):
            url = "https://" + url[7:]
        return url
    return None


def epoch_ms_to_date(ms) -> tuple[str | None, int | None]:
    if ms is None:
        return None, None
    try:
        dt = datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d"), dt.year
    except Exception:
        return None, None


def parse_annex_year(date_str: str | None) -> int | None:
    if not date_str:
        return None
    m = re.search(r"\b(17\d{2}|18\d{2}|19\d{2}|20\d{2})\b", str(date_str))
    return int(m.group(1)) if m else None


def init_schema(conn):
    with conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS postgis;")

        # Dedicated role for Spatial SQL Console with safe permissions
        cur.execute("""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'sql_console_user') THEN
                    CREATE ROLE sql_console_user WITH LOGIN PASSWORD 'sql_console_readonly';
                END IF;
            END
            $$;
        """)
        cur.execute("CREATE SCHEMA IF NOT EXISTS sandbox AUTHORIZATION sql_console_user;")

        # Drop & recreate tables cleanly for deterministic seeding
        cur.execute("""
            DROP TABLE IF EXISTS geoblacklight_catalog CASCADE;
            DROP TABLE IF EXISTS la_neighborhoods CASCADE;
            DROP TABLE IF EXISTS la_holc_redlining_1939 CASCADE;
            DROP TABLE IF EXISTS la_historic_annexations CASCADE;
            DROP TABLE IF EXISTS la_metro_lines CASCADE;
            DROP TABLE IF EXISTS la_metro_stations CASCADE;
            DROP TABLE IF EXISTS la_fault_zones CASCADE;
            DROP TABLE IF EXISTS ucsb_airphoto_frames CASCADE;
        """)

        cur.execute("""
            CREATE TABLE la_neighborhoods (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                slug TEXT NOT NULL,
                area_sqkm NUMERIC(10, 3),
                geom GEOMETRY(MultiPolygon, 4326) NOT NULL
            );
            CREATE INDEX idx_la_neighborhoods_geom ON la_neighborhoods USING GIST (geom);

            CREATE TABLE la_holc_redlining_1939 (
                id SERIAL PRIMARY KEY,
                holc_id TEXT NOT NULL,
                grade TEXT NOT NULL,
                grade_desc TEXT NOT NULL,
                fill_color TEXT NOT NULL,
                residential BOOLEAN DEFAULT TRUE,
                commercial BOOLEAN DEFAULT FALSE,
                industrial BOOLEAN DEFAULT FALSE,
                area_sqkm NUMERIC(10, 3),
                geom GEOMETRY(MultiPolygon, 4326) NOT NULL
            );
            CREATE INDEX idx_la_holc_geom ON la_holc_redlining_1939 USING GIST (geom);

            CREATE TABLE la_historic_annexations (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT,
                annex_date TEXT,
                annex_year INTEGER,
                sq_mi NUMERIC(10, 2),
                ordinance TEXT,
                geom GEOMETRY(MultiPolygon, 4326) NOT NULL
            );
            CREATE INDEX idx_la_annex_geom ON la_historic_annexations USING GIST (geom);

            CREATE TABLE la_metro_lines (
                id SERIAL PRIMARY KEY,
                route_id INTEGER,
                route_letter TEXT,
                line_name TEXT NOT NULL,
                line_color TEXT NOT NULL,
                url TEXT,
                length_km NUMERIC(10, 2),
                geom GEOMETRY(MultiLineString, 4326) NOT NULL
            );
            CREATE INDEX idx_la_metro_lines_geom ON la_metro_lines USING GIST (geom);

            CREATE TABLE la_metro_stations (
                id SERIAL PRIMARY KEY,
                station_name TEXT NOT NULL,
                metro_line TEXT,
                stop_number INTEGER,
                url TEXT,
                geom GEOMETRY(Point, 4326) NOT NULL
            );
            CREATE INDEX idx_la_metro_stations_geom ON la_metro_stations USING GIST (geom);

            CREATE TABLE la_fault_zones (
                id SERIAL PRIMARY KEY,
                fault_name TEXT NOT NULL,
                hazard_type TEXT NOT NULL,
                area_sqkm NUMERIC(10, 3),
                geom GEOMETRY(MultiPolygon, 4326) NOT NULL
            );
            CREATE INDEX idx_la_fault_zones_geom ON la_fault_zones USING GIST (geom);

            CREATE TABLE ucsb_airphoto_frames (
                id SERIAL PRIMARY KEY,
                arcgis_fid INTEGER UNIQUE,
                flight_id TEXT NOT NULL,
                flight_slug TEXT NOT NULL,
                frame TEXT NOT NULL,
                flight_date DATE,
                flight_year INTEGER,
                decade INTEGER,
                scale INTEGER,
                has_scan BOOLEAN DEFAULT FALSE,
                scan_url TEXT,
                report_url TEXT,
                held_at_ucsb TEXT,
                frame_width_m NUMERIC(10, 1),
                geom GEOMETRY(Point, 4326) NOT NULL,
                footprint_geom GEOMETRY(Polygon, 4326)
            );
            CREATE INDEX idx_ucsb_frames_geom ON ucsb_airphoto_frames USING GIST (geom);
            CREATE INDEX idx_ucsb_frames_footprint ON ucsb_airphoto_frames USING GIST (footprint_geom);
            CREATE INDEX idx_ucsb_frames_year ON ucsb_airphoto_frames (flight_year);
            CREATE INDEX idx_ucsb_frames_flight ON ucsb_airphoto_frames (flight_id);
            CREATE INDEX idx_ucsb_frames_scan ON ucsb_airphoto_frames (has_scan);

            CREATE TABLE geoblacklight_catalog (
                id TEXT PRIMARY KEY,
                dct_title_s TEXT NOT NULL,
                dct_description_s TEXT,
                dct_accessRights_s TEXT NOT NULL CHECK (dct_accessRights_s = 'Public'),
                dc_rights_s TEXT NOT NULL DEFAULT 'Public' CHECK (dc_rights_s = 'Public'),
                dct_provenance_s TEXT NOT NULL,
                layer_geom_type_s TEXT NOT NULL,
                dct_temporal_sm JSONB DEFAULT '[]'::jsonb,
                dct_spatial_sm JSONB DEFAULT '[]'::jsonb,
                dc_subject_sm JSONB DEFAULT '[]'::jsonb,
                solr_year_i INTEGER,
                dcat_bbox TEXT,
                bbox_array JSONB,
                layer_source_type TEXT NOT NULL,
                dct_references_s JSONB NOT NULL,
                default_style JSONB DEFAULT '{}'::jsonb,
                featured_la BOOLEAN DEFAULT TRUE
            );
        """)
    conn.commit()


def fetch_arcgis_all(client: httpx.Client, url: str, where: str = "1=1", max_records: int = 1000) -> list[dict]:
    features = []
    offset = 0
    while len(features) < max_records:
        params = {
            "where": where,
            "outFields": "*",
            "outSR": "4326",
            "f": "geojson",
            "resultOffset": str(offset),
            "resultRecordCount": str(min(500, max_records - len(features))),
        }
        r = client.get(url, params=params, timeout=25.0)
        r.raise_for_status()
        data = r.json()
        batch = data.get("features", [])
        if not batch:
            break
        features.extend(batch)
        if not data.get("properties", {}).get("exceededTransferLimit") and len(batch) < 500:
            break
        offset += len(batch)
    return features


def seed_la_vectors(conn, client: httpx.Client):
    with conn.cursor() as cur:
        # 1. LA Neighborhoods
        print("[seed] Fetching Los Angeles Neighborhoods...")
        r = client.get(
            "https://raw.githubusercontent.com/blackmad/neighborhoods/master/los-angeles.geojson",
            timeout=25.0,
        )
        r.raise_for_status()
        hood_feats = r.json().get("features", [])
        rows = []
        for f in hood_feats:
            if not f.get("geometry"):
                continue
            name = (f.get("properties", {}).get("name") or "Unknown").strip()
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            rows.append((name, slug, json.dumps(f["geometry"])))
        execute_values(
            cur,
            """
            INSERT INTO la_neighborhoods (name, slug, geom, area_sqkm)
            SELECT v.name, v.slug,
                   ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326))),
                   ROUND((ST_Area(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326)::geography) / 1000000.0)::numeric, 3)
            FROM (VALUES %s) AS v(name, slug, gjson)
            """,
            rows,
        )
        print(f"[seed] Inserted {len(rows)} LA neighborhoods.")

        # 2. LA 1939 HOLC Redlining Security Map
        print("[seed] Fetching 1939 Los Angeles HOLC Redlining polygons...")
        r = client.get(
            "https://dsl.richmond.edu/panorama/redlining/static/citiesData/CALosAngeles1939/geojson.json",
            timeout=25.0,
        )
        r.raise_for_status()
        holc_feats = r.json().get("features", [])
        grade_labels = {
            "A": "Best (A - Green)",
            "B": "Still Desirable (B - Blue)",
            "C": "Definitely Declining (C - Yellow)",
            "D": "Hazardous / Redlined (D - Red)",
        }
        grade_colors = {
            "A": "#4ade80",
            "B": "#38bdf8",
            "C": "#facc15",
            "D": "#f43f5e",
        }
        holc_rows = []
        for f in holc_feats:
            if not f.get("geometry"):
                continue
            p = f.get("properties", {})
            grade = (p.get("grade") or "C").strip()
            label = (p.get("label") or f"{grade}").strip()
            holc_rows.append(
                (
                    label,
                    grade,
                    grade_labels.get(grade, f"Grade {grade}"),
                    grade_colors.get(grade, p.get("fill") or "#f43f5e"),
                    bool(p.get("residential", True)),
                    bool(p.get("commercial", False)),
                    bool(p.get("industrial", False)),
                    json.dumps(f["geometry"]),
                )
            )
        execute_values(
            cur,
            """
            INSERT INTO la_holc_redlining_1939
                (holc_id, grade, grade_desc, fill_color, residential, commercial, industrial, geom, area_sqkm)
            SELECT v.holc_id, v.grade, v.grade_desc, v.fill_color, v.res, v.comm, v.ind,
                   ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326))),
                   ROUND((ST_Area(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326)::geography) / 1000000.0)::numeric, 3)
            FROM (VALUES %s) AS v(holc_id, grade, grade_desc, fill_color, res, comm, ind, gjson)
            """,
            holc_rows,
        )
        print(f"[seed] Inserted {len(holc_rows)} 1939 HOLC Redlining zones.")

        # 3. City of Los Angeles Historic Annexations
        print("[seed] Fetching City of LA Historic Annexations...")
        annex_feats = fetch_arcgis_all(
            client,
            "https://maps.lacity.org/lahub/rest/services/Boundaries/MapServer/3/query",
            max_records=600,
        )
        annex_rows = []
        for f in annex_feats:
            if not f.get("geometry"):
                continue
            p = f.get("properties", {})
            name = (p.get("NAME") or "Los Angeles Annexation").strip()
            status = (p.get("OBTAINED") or "Annexed").strip()
            dt_str = (p.get("DATE_") or "").strip()
            yr = parse_annex_year(dt_str)
            try:
                sq_mi = float(str(p.get("SQ_MI") or "0").replace(",", "").strip() or 0)
            except ValueError:
                sq_mi = 0.0
            ordinance = (p.get("ORDINANCE") or "").strip()
            annex_rows.append((name, status, dt_str, yr, sq_mi, ordinance, json.dumps(f["geometry"])))
        if annex_rows:
            execute_values(
                cur,
                """
                INSERT INTO la_historic_annexations
                    (name, status, annex_date, annex_year, sq_mi, ordinance, geom)
                SELECT v.name, v.status, v.dt_str, v.yr, v.sq_mi, v.ordinance,
                       ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326)))
                FROM (VALUES %s) AS v(name, status, dt_str, yr, sq_mi, ordinance, gjson)
                """,
                annex_rows,
            )
        print(f"[seed] Inserted {len(annex_rows)} LA Historic Annexation polygons.")

        # 4. LA Metro Rail Lines
        print("[seed] Fetching LA Metro Rail Lines...")
        line_feats = fetch_arcgis_all(
            client,
            "https://maps.lacity.org/lahub/rest/services/Metro_Bus_and_Rail/MapServer/2/query",
            max_records=100,
        )
        metro_palette = {
            "a": "#0072bc",
            "b": "#e3131b",
            "c": "#58a738",
            "d": "#a05da5",
            "e": "#fdb913",
            "k": "#e96bb0",
            "l": "#fdb913",
        }
        line_rows = []
        for f in line_feats:
            if not f.get("geometry"):
                continue
            p = f.get("properties", {})
            letter = str(p.get("RouteLetter") or "").strip().lower()
            line_name = (p.get("MetroLine") or p.get("TOOLTIP") or "Metro Rail Line").strip()
            color = metro_palette.get(letter, "#38bdf8")
            line_rows.append(
                (
                    p.get("RouteID"),
                    letter.upper() if letter else None,
                    line_name,
                    color,
                    p.get("NLA_URL"),
                    json.dumps(f["geometry"]),
                )
            )
        if line_rows:
            execute_values(
                cur,
                """
                INSERT INTO la_metro_lines (route_id, route_letter, line_name, line_color, url, geom, length_km)
                SELECT v.rid, v.rletter, v.lname, v.lcolor, v.url,
                       ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326))),
                       ROUND((ST_Length(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326)::geography) / 1000.0)::numeric, 2)
                FROM (VALUES %s) AS v(rid, rletter, lname, lcolor, url, gjson)
                """,
                line_rows,
            )
        print(f"[seed] Inserted {len(line_rows)} LA Metro Rail Lines.")

        # 5. LA Metro Rail Stations
        print("[seed] Fetching LA Metro Rail Stations...")
        st_feats = fetch_arcgis_all(
            client,
            "https://maps.lacity.org/lahub/rest/services/Metro_Bus_and_Rail/MapServer/1/query",
            max_records=300,
        )
        st_rows = []
        for f in st_feats:
            if not f.get("geometry") or f["geometry"].get("type") != "Point":
                continue
            p = f.get("properties", {})
            st_rows.append(
                (
                    (p.get("Station") or "Metro Station").strip(),
                    (p.get("MetroLine") or "Metro Rail").strip() or "Metro Rail",
                    p.get("StopNumber"),
                    p.get("NLA_URL"),
                    json.dumps(f["geometry"]),
                )
            )
        if st_rows:
            execute_values(
                cur,
                """
                INSERT INTO la_metro_stations (station_name, metro_line, stop_number, url, geom)
                SELECT v.sname, v.mline, v.snum, v.url,
                       ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326)
                FROM (VALUES %s) AS v(sname, mline, snum, url, gjson)
                """,
                st_rows,
            )
        print(f"[seed] Inserted {len(st_rows)} LA Metro Rail Stations.")

        # 6. LA Alquist-Priolo Earthquake Fault Zones
        print("[seed] Fetching LA Alquist-Priolo Earthquake Fault Zones...")
        fault_feats = fetch_arcgis_all(
            client,
            "https://maps.lacity.org/lahub/rest/services/Geotechnical_and_Hydrological_Information/MapServer/0/query",
            max_records=200,
        )
        fault_rows = []
        for f in fault_feats:
            if not f.get("geometry"):
                continue
            p = f.get("properties", {})
            fname = (p.get("HAZ_TYPE") or p.get("TOOLTIP") or "Earthquake Fault Zone").strip()
            fault_rows.append((fname, "Alquist-Priolo Fault Zone", json.dumps(f["geometry"])))
        if fault_rows:
            execute_values(
                cur,
                """
                INSERT INTO la_fault_zones (fault_name, hazard_type, geom, area_sqkm)
                SELECT v.fname, v.htype,
                       ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326))),
                       ROUND((ST_Area(ST_SetSRID(ST_GeomFromGeoJSON(v.gjson), 4326)::geography) / 1000000.0)::numeric, 3)
                FROM (VALUES %s) AS v(fname, htype, gjson)
                """,
                fault_rows,
            )
        print(f"[seed] Inserted {len(fault_rows)} LA Earthquake Fault Zones.")

    conn.commit()


def seed_ucsb_framefinder_la(conn, client: httpx.Client):
    """
    Seed authentic UCSB Library Aerial Photography FrameFinder records across Los Angeles
    from UCSB's All_Flights_Merge FeatureServer, across historical eras (1927-2011),
    with PostGIS-calculated ground footprint polygons derived from 1:Scale (9x9 inch format).
    """
    print("[seed] Indexing UCSB Aerial Photography FrameFinder frames for Los Angeles...")
    q_url = "https://services1.arcgis.com/4TXrdeWh0RyCqPgB/arcgis/rest/services/All_Flights_Merge/FeatureServer/0/query"

    # Query scanned frames across LA eras + iconic LA flights so every decade 1920s-2000s is well represented
    queries = [
        # Earliest 1920s-1945 scanned LA frames (Fairchild C-87, C-300, USDA AXJ, etc.)
        {
            "where": "Scan IS NOT NULL AND Scan <> '' AND Scan <> ' ' AND BeginDate >= DATE '1925-01-01' AND BeginDate <= DATE '1945-12-31'",
            "bbox": "-118.56,33.72,-118.12,34.22",
            "limit": 550,
            "order": "BeginDate ASC",
        },
        # 1946-1975 postwar LA boom scanned frames
        {
            "where": "Scan IS NOT NULL AND Scan <> '' AND Scan <> ' ' AND BeginDate > DATE '1945-12-31' AND BeginDate <= DATE '1975-12-31'",
            "bbox": "-118.56,33.72,-118.12,34.22",
            "limit": 550,
            "order": "BeginDate ASC",
        },
        # 1976-2015 modern LA scanned frames
        {
            "where": "Scan IS NOT NULL AND Scan <> '' AND Scan <> ' ' AND BeginDate > DATE '1975-12-31'",
            "bbox": "-118.56,33.72,-118.12,34.22",
            "limit": 550,
            "order": "BeginDate DESC",
        },
        # Additional central LA / Hollywood / Santa Monica cataloged frames (including physical MIL holdings)
        {
            "where": "1=1",
            "bbox": "-118.36,34.01,-118.21,34.11",
            "limit": 450,
            "order": "BeginDate ASC",
        },
    ]

    seen_fids = set()
    rows = []

    for q in queries:
        params = {
            "where": q["where"],
            "geometry": q["bbox"],
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "outFields": "FID,FlightID,Frame,BeginDate,Scale,Held,Scan",
            "resultRecordCount": str(q["limit"]),
            "orderByFields": q["order"],
            "outSR": "4326",
            "f": "geojson",
        }
        try:
            r = client.get(q_url, params=params, timeout=25.0)
            r.raise_for_status()
            feats = r.json().get("features", [])
        except Exception as exc:
            print(f"[seed] Warning fetching UCSB batch: {exc}")
            continue

        for f in feats:
            geom = f.get("geometry")
            if not geom or geom.get("type") != "Point":
                continue
            p = f.get("properties", {})
            fid = p.get("FID")
            if fid is None or fid in seen_fids:
                continue
            seen_fids.add(fid)

            flight_id = str(p.get("FlightID") or "UNKNOWN").strip()
            flight_slug = flight_id.replace("_", "-")
            frame = str(p.get("Frame") or "").strip()
            dt_str, year = epoch_ms_to_date(p.get("BeginDate"))
            decade = (year // 10) * 10 if year else None

            raw_scale = p.get("Scale")
            try:
                scale = int(raw_scale) if raw_scale and int(raw_scale) > 0 else 20000
            except Exception:
                scale = 20000
            scale = max(2400, min(scale, 130000))

            scan_url = parse_scan_url(p.get("Scan") or "")
            has_scan = bool(scan_url)
            report_url = f"https://mil.library.ucsb.edu/apcatalog/report/report.php?filed_by={flight_slug}"
            held = str(p.get("Held") or "YES").strip()

            # Standard 9x9 inch (0.2286m) aerial film frame width in meters
            frame_width_m = round(0.2286 * scale, 1)
            lon, lat = geom["coordinates"][0], geom["coordinates"][1]

            rows.append(
                (
                    int(fid),
                    flight_id,
                    flight_slug,
                    frame,
                    dt_str,
                    year,
                    decade,
                    scale,
                    has_scan,
                    scan_url,
                    report_url,
                    held,
                    frame_width_m,
                    float(lon),
                    float(lat),
                )
            )

    with conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO ucsb_airphoto_frames (
                arcgis_fid, flight_id, flight_slug, frame, flight_date, flight_year, decade,
                scale, has_scan, scan_url, report_url, held_at_ucsb, frame_width_m, geom, footprint_geom
            )
            SELECT
                v.fid, v.flight_id, v.flight_slug, v.frame, v.fdate::date, v.fyear, v.decade,
                v.scale, v.has_scan, v.scan_url, v.report_url, v.held, v.width_m,
                pt.g,
                ST_Transform(
                    ST_Envelope(
                        ST_Buffer(
                            ST_Transform(pt.g, 3310),
                            (v.width_m / 2.0)
                        )
                    ),
                    4326
                )
            FROM (VALUES %s) AS v(
                fid, flight_id, flight_slug, frame, fdate, fyear, decade,
                scale, has_scan, scan_url, report_url, held, width_m, lon, lat
            )
            CROSS JOIN LATERAL (
                SELECT ST_SetSRID(ST_MakePoint(v.lon, v.lat), 4326) AS g
            ) AS pt
            ON CONFLICT (arcgis_fid) DO NOTHING
            """,
            rows,
        )
    conn.commit()
    print(f"[seed] Indexed {len(rows)} UCSB LA Aerial Photography frames with ground footprints in PostGIS.")


def seed_geoblacklight_catalog(conn):
    """
    Populate OpenGeoMetadata / GeoBlacklight v1/Aardvark hybrid catalog.
    Every single record strictly enforces dct_accessRights_s = 'Public' and dc_rights_s = 'Public'.
    """
    catalog_records = [
        # --- UCSB AERIAL PHOTOGRAPHY FRAMEFINDER LAYERS ---
        {
            "id": "ucsb-framefinder-la-live",
            "dct_title_s": "UCSB Aerial Photography FrameFinder — Los Angeles Flight Index (1927–2011)",
            "dct_description_s": (
                "Interactive index of historical and modern vertical aerial photography frames held by the "
                "UC Santa Barbara Library Map & Imagery Laboratory (MIL). Includes Fairchild Aerial Surveys "
                "(1927–1928), USDA, USGS, and California coastal/urban flights across Greater Los Angeles "
                "with direct links to free high-resolution .TIF scans, flight reports, and estimated 9×9-inch frame footprints."
            ),
            "dct_provenance_s": "UC Santa Barbara Library (MIL)",
            "layer_geom_type_s": "Point",
            "dct_temporal_sm": ["1927-2011", "1920s", "1930s", "1940s", "1950s", "1970s", "1980s", "2000s"],
            "dct_spatial_sm": ["Los Angeles, California", "Los Angeles County, California", "California"],
            "dc_subject_sm": ["Aerial photographs", "Historical imagery", "UCSB FrameFinder", "Remote sensing"],
            "solr_year_i": 1928,
            "dcat_bbox": "ENVELOPE(-118.67, -118.10, 34.34, 33.70)",
            "bbox_array": [-118.56, 33.72, -118.12, 34.22],
            "layer_source_type": "framefinder",
            "dct_references_s": {
                "http://schema.org/url": "https://mil.library.ucsb.edu/ap_indexes/FrameFinder/",
                "urn:x-ogp:spec:arcgis-featureserver": "https://services1.arcgis.com/4TXrdeWh0RyCqPgB/arcgis/rest/services/All_Flights_Merge/FeatureServer/0",
                "http://geojson.org/geojson-spec.html": "/api/framefinder/query",
            },
            "default_style": {"color": "#f97316", "fillColor": "#fb923c", "opacity": 0.92, "radius": 5},
        },
        {
            "id": "postgis-ucsb-la-footprints",
            "dct_title_s": "UCSB LA Scanned Air Photo Ground Footprints (PostGIS 9×9 Scale Envelopes)",
            "dct_description_s": (
                "PostGIS-computed ground coverage polygons for scanned UCSB MIL aerial photographs over Los Angeles, "
                "derived from camera scale (1:4,800 to 1:60,000) in California Albers (EPSG:3310). Ideal for spatial SQL "
                "intersections with neighborhoods, transit corridors, and historic HOLC redlining zones."
            ),
            "dct_provenance_s": "PostGIS Local / UCSB MIL",
            "layer_geom_type_s": "Polygon",
            "dct_temporal_sm": ["1927-2005"],
            "dct_spatial_sm": ["Los Angeles, California"],
            "dc_subject_sm": ["Aerial photographs", "Footprints", "PostGIS", "UCSB FrameFinder"],
            "solr_year_i": 1947,
            "dcat_bbox": "ENVELOPE(-118.56, -118.12, 34.22, 33.72)",
            "bbox_array": [-118.42, 33.92, -118.16, 34.14],
            "layer_source_type": "postgis",
            "dct_references_s": {
                "http://geojson.org/geojson-spec.html": "/api/layers/ucsb_airphoto_footprints/geojson",
                "urn:postgis:table": "ucsb_airphoto_frames",
            },
            "default_style": {"color": "#f59e0b", "fillColor": "#f59e0b", "opacity": 0.35, "weight": 1.2},
        },
        # --- LOCAL POSTGIS 16 LOS ANGELES LAYERS ---
        {
            "id": "postgis-la-neighborhoods",
            "dct_title_s": "Los Angeles Neighborhood Boundaries (PostGIS Vector Layer)",
            "dct_description_s": (
                "114 neighborhood boundaries across the City of Los Angeles and adjacent communities, stored in "
                "PostGIS 16 with GIST spatial indexing and geodesic area calculations (sq km)."
            ),
            "dct_provenance_s": "PostGIS Local / LA Open Data",
            "layer_geom_type_s": "Polygon",
            "dct_temporal_sm": ["2023"],
            "dct_spatial_sm": ["Los Angeles, California"],
            "dc_subject_sm": ["Boundaries", "Neighborhoods", "Society", "PlanningCadastre"],
            "solr_year_i": 2023,
            "dcat_bbox": "ENVELOPE(-118.67, -118.15, 34.34, 33.70)",
            "bbox_array": [-118.67, 33.70, -118.15, 34.34],
            "layer_source_type": "postgis",
            "dct_references_s": {
                "http://geojson.org/geojson-spec.html": "/api/layers/la_neighborhoods/geojson",
                "urn:postgis:table": "la_neighborhoods",
            },
            "default_style": {"color": "#38bdf8", "fillColor": "#0ea5e9", "opacity": 0.45, "weight": 1.5},
        },
        {
            "id": "postgis-la-holc-1939",
            "dct_title_s": "1939 Los Angeles HOLC Redlining Security Map (Grades A–D, PostGIS)",
            "dct_description_s": (
                "Digitized 1939 Home Owners' Loan Corporation (HOLC) residential security grades (A: Best, "
                "B: Still Desirable, C: Definitely Declining, D: Hazardous/Redlined) across 417 Greater Los Angeles "
                "tracts from Mapping Inequality. Pairs directly with 1927–1940 UCSB aerial photographs."
            ),
            "dct_provenance_s": "PostGIS Local / Mapping Inequality",
            "layer_geom_type_s": "Polygon",
            "dct_temporal_sm": ["1939", "1930s"],
            "dct_spatial_sm": ["Los Angeles, California", "Pasadena, California", "Santa Monica, California"],
            "dc_subject_sm": ["Redlining", "Housing policy", "Historical geography", "HOLC"],
            "solr_year_i": 1939,
            "dcat_bbox": "ENVELOPE(-118.53, -118.06, 34.22, 33.71)",
            "bbox_array": [-118.53, 33.71, -118.06, 34.22],
            "layer_source_type": "postgis",
            "dct_references_s": {
                "http://geojson.org/geojson-spec.html": "/api/layers/la_holc_redlining_1939/geojson",
                "urn:postgis:table": "la_holc_redlining_1939",
            },
            "default_style": {"color": "#f43f5e", "fillColor": "#f43f5e", "opacity": 0.55, "weight": 1.3, "categorical": "holc"},
        },
        {
            "id": "postgis-la-metro-lines",
            "dct_title_s": "LA Metro Rail Transit Corridors (A, B, C, D, E, K Lines — PostGIS)",
            "dct_description_s": (
                "Active light rail and heavy subway lines operated by LA Metro across Los Angeles County, "
                "including geodesic corridor lengths and official route designations."
            ),
            "dct_provenance_s": "PostGIS Local / City of LA GeoHub",
            "layer_geom_type_s": "Line",
            "dct_temporal_sm": ["2025"],
            "dct_spatial_sm": ["Los Angeles County, California", "Los Angeles, California"],
            "dc_subject_sm": ["Transportation", "Railways", "Subways", "Transit"],
            "solr_year_i": 2025,
            "dcat_bbox": "ENVELOPE(-118.50, -117.88, 34.18, 33.76)",
            "bbox_array": [-118.50, 33.76, -117.88, 34.18],
            "layer_source_type": "postgis",
            "dct_references_s": {
                "http://geojson.org/geojson-spec.html": "/api/layers/la_metro_lines/geojson",
                "urn:postgis:table": "la_metro_lines",
            },
            "default_style": {"color": "#22d3ee", "opacity": 0.95, "weight": 3.5, "categorical": "metro_line"},
        },
        {
            "id": "postgis-la-metro-stations",
            "dct_title_s": "LA Metro Rail Stations (PostGIS Point Layer)",
            "dct_description_s": (
                "All light-rail and subway passenger stations across the Los Angeles Metro rail system "
                "with stop numbers, line assignments, and schedule links."
            ),
            "dct_provenance_s": "PostGIS Local / City of LA GeoHub",
            "layer_geom_type_s": "Point",
            "dct_temporal_sm": ["2025"],
            "dct_spatial_sm": ["Los Angeles, California"],
            "dc_subject_sm": ["Transportation", "Transit stations", "Infrastructure"],
            "solr_year_i": 2025,
            "dcat_bbox": "ENVELOPE(-118.50, -117.88, 34.18, 33.76)",
            "bbox_array": [-118.50, 33.76, -117.88, 34.18],
            "layer_source_type": "postgis",
            "dct_references_s": {
                "http://geojson.org/geojson-spec.html": "/api/layers/la_metro_stations/geojson",
                "urn:postgis:table": "la_metro_stations",
            },
            "default_style": {"color": "#ffffff", "fillColor": "#06b6d4", "opacity": 0.95, "radius": 5},
        },
        {
            "id": "postgis-la-annexations",
            "dct_title_s": "Historical Annexations & Territorial Growth of Los Angeles (1781–Present)",
            "dct_description_s": (
                "Official City of Los Angeles Bureau of Engineering annexation history showing the Spanish Pueblo grant, "
                "the 1906 Shoestring Strip, 1909 Harbor consolidation, 1910 Hollywood annexation, and 1915 San Fernando Valley expansion."
            ),
            "dct_provenance_s": "PostGIS Local / City of LA BOE",
            "layer_geom_type_s": "Polygon",
            "dct_temporal_sm": ["1781-2020", "1900s", "1910s", "1920s"],
            "dct_spatial_sm": ["Los Angeles, California"],
            "dc_subject_sm": ["Historical boundaries", "Annexation", "Urban growth", "PlanningCadastre"],
            "solr_year_i": 1915,
            "dcat_bbox": "ENVELOPE(-118.67, -118.15, 34.34, 33.70)",
            "bbox_array": [-118.67, 33.70, -118.15, 34.34],
            "layer_source_type": "postgis",
            "dct_references_s": {
                "http://geojson.org/geojson-spec.html": "/api/layers/la_historic_annexations/geojson",
                "urn:postgis:table": "la_historic_annexations",
            },
            "default_style": {"color": "#a78bfa", "fillColor": "#8b5cf6", "opacity": 0.45, "weight": 1.4},
        },
        {
            "id": "postgis-la-fault-zones",
            "dct_title_s": "Alquist-Priolo Earthquake Fault Zones — Los Angeles (PostGIS)",
            "dct_description_s": (
                "State-designated Alquist-Priolo surface fault rupture hazard zones across Los Angeles, including the "
                "Hollywood, Santa Monica, Raymond, Newport-Inglewood, Verdugo, and San Fernando fault zones."
            ),
            "dct_provenance_s": "PostGIS Local / CGS & LA GeoHub",
            "layer_geom_type_s": "Polygon",
            "dct_temporal_sm": ["2022"],
            "dct_spatial_sm": ["Los Angeles, California"],
            "dc_subject_sm": ["GeoscientificInformation", "Earthquakes", "Fault zones", "Natural hazards"],
            "solr_year_i": 2022,
            "dcat_bbox": "ENVELOPE(-118.55, -118.14, 34.33, 33.95)",
            "bbox_array": [-118.55, 33.95, -118.14, 34.33],
            "layer_source_type": "postgis",
            "dct_references_s": {
                "http://geojson.org/geojson-spec.html": "/api/layers/la_fault_zones/geojson",
                "urn:postgis:table": "la_fault_zones",
            },
            "default_style": {"color": "#ef4444", "fillColor": "#dc2626", "opacity": 0.55, "weight": 2.0},
        },
        # --- ALLMAPS IIIF GEOREFERENCED HISTORICAL MAPS OF LOS ANGELES ---
        {
            "id": "allmaps-ucla-cox-sanders-la",
            "dct_title_s": "Cox & Sanders Index Map of Los Angeles City (UCLA Library IIIF / Allmaps)",
            "dct_description_s": (
                "Early 20th-century georeferenced index street and tract map of central Los Angeles held by the "
                "UCLA Library Digital Collections, warped dynamically via Allmaps thin-plate spline transformation."
            ),
            "dct_provenance_s": "UCLA Library / Allmaps",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["1905", "1900s"],
            "dct_spatial_sm": ["Los Angeles, California", "Downtown Los Angeles"],
            "dc_subject_sm": ["Historical maps", "IIIF", "Allmaps", "Cadastral maps"],
            "solr_year_i": 1905,
            "dcat_bbox": "ENVELOPE(-118.2768, -118.2271, 34.0683, 34.0281)",
            "bbox_array": [-118.2768, 34.0281, -118.2271, 34.0683],
            "layer_source_type": "allmaps",
            "dct_references_s": {
                "http://iiif.io/api/image": "https://iiif.library.ucla.edu/iiif/2/ark%3A%2F21198%2Fzz00096fkt/info.json",
                "http://iiif.io/api/presentation#manifest": "https://iiif.library.ucla.edu/ark%3A%2F21198%2Fzz00096fkt/manifest",
                "https://allmaps.org/annotation": "https://annotations.allmaps.org/maps/2d7aaa26201b7f90",
                "https://schema.org/DownloadAction": "https://tiles.allmaps.org/maps/2d7aaa26201b7f90/{z}/{x}/{y}.png",
            },
            "default_style": {"opacity": 0.85, "allmaps_id": "2d7aaa26201b7f90"},
        },
        {
            "id": "allmaps-loc-la-railways-1906",
            "dct_title_s": "Map of the City of Los Angeles Showing Railway Systems (Library of Congress / Allmaps)",
            "dct_description_s": (
                "Georeferenced historical map of Los Angeles Pacific Electric & Los Angeles Railway streetcar lines, "
                "parks, and early subdivisions from the Library of Congress Geography and Map Division."
            ),
            "dct_provenance_s": "Library of Congress / Allmaps",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["1906", "1900s"],
            "dct_spatial_sm": ["Los Angeles, California"],
            "dc_subject_sm": ["Streetcars", "Railways", "Historical maps", "IIIF", "Allmaps"],
            "solr_year_i": 1906,
            "dcat_bbox": "ENVELOPE(-118.2842, -118.1970, 34.0951, 34.0039)",
            "bbox_array": [-118.2842, 34.0039, -118.1970, 34.0951],
            "layer_source_type": "allmaps",
            "dct_references_s": {
                "http://iiif.io/api/image": "https://tile.loc.gov/image-services/iiif/service:gmd:gmd436:g4364:g4364l:ct001797/info.json",
                "http://iiif.io/api/presentation#manifest": "https://www.loc.gov/item/2006627666/manifest.json",
                "https://allmaps.org/annotation": "https://annotations.allmaps.org/maps/49bc30bdb3bfb8ef",
                "https://schema.org/DownloadAction": "https://tiles.allmaps.org/maps/49bc30bdb3bfb8ef/{z}/{x}/{y}.png",
            },
            "default_style": {"opacity": 0.82, "allmaps_id": "49bc30bdb3bfb8ef"},
        },
        {
            "id": "allmaps-rumsey-dtla-baist-plate3",
            "dct_title_s": "Baist's Real Estate Atlas Survey of Downtown Los Angeles — Plate 3 (Rumsey / Allmaps)",
            "dct_description_s": (
                "Detailed parcel, building material, and street-level real estate survey plate covering Historic Core, "
                "Civic Center, Bunker Hill, and Little Tokyo in Downtown Los Angeles (1921 Baist Atlas)."
            ),
            "dct_provenance_s": "David Rumsey Map Collection / Allmaps",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["1921", "1920s"],
            "dct_spatial_sm": ["Downtown Los Angeles", "Los Angeles, California"],
            "dc_subject_sm": ["Real estate", "Building footprints", "Historical maps", "Allmaps"],
            "solr_year_i": 1921,
            "dcat_bbox": "ENVELOPE(-118.2475, -118.2374, 34.0583, 34.0497)",
            "bbox_array": [-118.2475, 34.0497, -118.2374, 34.0583],
            "layer_source_type": "allmaps",
            "dct_references_s": {
                "http://iiif.io/api/image": "https://www.davidrumsey.com/luna/servlet/iiif/RUMSEY~8~1~246082~5514737/info.json",
                "https://allmaps.org/annotation": "https://annotations.allmaps.org/maps/dc5586e53afeb188",
                "https://schema.org/DownloadAction": "https://tiles.allmaps.org/maps/dc5586e53afeb188/{z}/{x}/{y}.png",
            },
            "default_style": {"opacity": 0.88, "allmaps_id": "dc5586e53afeb188"},
        },
        {
            "id": "allmaps-rumsey-hollywood",
            "dct_title_s": "Historical Street & Studio Map of Hollywood, Los Angeles (Rumsey / Allmaps)",
            "dct_description_s": (
                "Georeferenced historical map of Hollywood Boulevard, Sunset Boulevard, Cahuenga Pass, and early "
                "motion-picture studio districts from the David Rumsey Map Collection."
            ),
            "dct_provenance_s": "David Rumsey Map Collection / Allmaps",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["1926", "1920s"],
            "dct_spatial_sm": ["Hollywood, Los Angeles", "Los Angeles, California"],
            "dc_subject_sm": ["Hollywood", "Historical maps", "IIIF", "Allmaps"],
            "solr_year_i": 1926,
            "dcat_bbox": "ENVELOPE(-118.3627, -118.3092, 34.1053, 34.0834)",
            "bbox_array": [-118.3627, 34.0834, -118.3092, 34.1053],
            "layer_source_type": "allmaps",
            "dct_references_s": {
                "http://iiif.io/api/image": "https://www.davidrumsey.com/luna/servlet/iiif/RUMSEY~8~1~276068~90049305/info.json",
                "https://allmaps.org/annotation": "https://annotations.allmaps.org/maps/f5a0b69e2cd77498",
                "https://schema.org/DownloadAction": "https://tiles.allmaps.org/maps/f5a0b69e2cd77498/{z}/{x}/{y}.png",
            },
            "default_style": {"opacity": 0.85, "allmaps_id": "f5a0b69e2cd77498"},
        },
        {
            "id": "allmaps-lapl-central-la",
            "dct_title_s": "Central Los Angeles Pueblo & Street Grid Map (LA Public Library Tessa IIIF / Allmaps)",
            "dct_description_s": (
                "Historical survey map from the Los Angeles Public Library Tessa Digital Collections covering "
                "the Los Angeles River, Elysian Park, Plaza, and Boyle Heights."
            ),
            "dct_provenance_s": "Los Angeles Public Library / Allmaps",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["1894", "1890s"],
            "dct_spatial_sm": ["Los Angeles, California"],
            "dc_subject_sm": ["Historical maps", "Los Angeles River", "IIIF", "Allmaps"],
            "solr_year_i": 1894,
            "dcat_bbox": "ENVELOPE(-118.2799, -118.2004, 34.0768, 34.0435)",
            "bbox_array": [-118.2799, 34.0435, -118.2004, 34.0768],
            "layer_source_type": "allmaps",
            "dct_references_s": {
                "http://iiif.io/api/image": "https://tessa2.lapl.org/iiif/2/maps:100/info.json",
                "https://allmaps.org/annotation": "https://annotations.allmaps.org/maps/c7e4aaa02b2b3f2c",
                "https://schema.org/DownloadAction": "https://tiles.allmaps.org/maps/c7e4aaa02b2b3f2c/{z}/{x}/{y}.png",
            },
            "default_style": {"opacity": 0.85, "allmaps_id": "c7e4aaa02b2b3f2c"},
        },
        {
            "id": "allmaps-rumsey-santa-monica",
            "dct_title_s": "Santa Monica, Ocean Park & Venice Coastal Survey (Rumsey / Allmaps)",
            "dct_description_s": (
                "Historical coastal street and Pacific Electric corridor map of Santa Monica Canyon, Palisades, "
                "Ocean Park, and Venice rendered via tiles.allmaps.org."
            ),
            "dct_provenance_s": "David Rumsey Map Collection / Allmaps",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["1928", "1920s"],
            "dct_spatial_sm": ["Santa Monica, California", "Los Angeles, California"],
            "dc_subject_sm": ["Coasts", "Historical maps", "IIIF", "Allmaps"],
            "solr_year_i": 1928,
            "dcat_bbox": "ENVELOPE(-118.5178, -118.4499, 34.0467, 33.9985)",
            "bbox_array": [-118.5178, 33.9985, -118.4499, 34.0467],
            "layer_source_type": "allmaps",
            "dct_references_s": {
                "http://iiif.io/api/image": "https://www.davidrumsey.com/luna/servlet/iiif/RUMSEY~8~1~248680~5515997/info.json",
                "https://allmaps.org/annotation": "https://annotations.allmaps.org/maps/780e4f2c0dd8e8ff",
                "https://schema.org/DownloadAction": "https://tiles.allmaps.org/maps/780e4f2c0dd8e8ff/{z}/{x}/{y}.png",
            },
            "default_style": {"opacity": 0.85, "allmaps_id": "780e4f2c0dd8e8ff"},
        },
        {
            "id": "allmaps-rumsey-la-harbor-san-pedro",
            "dct_title_s": "Port of Los Angeles, San Pedro, Wilmington & Long Beach Map (Rumsey / Allmaps)",
            "dct_description_s": (
                "Georeferenced historical map of San Pedro Bay, Port of Los Angeles, Terminal Island, Wilmington, "
                "Palos Verdes, and Long Beach Harbor."
            ),
            "dct_provenance_s": "David Rumsey Map Collection / Allmaps",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["1930", "1930s"],
            "dct_spatial_sm": ["San Pedro, Los Angeles", "Long Beach, California"],
            "dc_subject_sm": ["Harbors", "Ports", "Historical maps", "Allmaps"],
            "solr_year_i": 1930,
            "dcat_bbox": "ENVELOPE(-118.4134, -118.1676, 33.8080, 33.7070)",
            "bbox_array": [-118.4134, 33.7070, -118.1676, 33.8080],
            "layer_source_type": "allmaps",
            "dct_references_s": {
                "http://iiif.io/api/image": "https://www.davidrumsey.com/luna/servlet/iiif/RUMSEY~8~1~248655~5515988/info.json",
                "https://allmaps.org/annotation": "https://annotations.allmaps.org/maps/aa2e2634252bed6f",
                "https://schema.org/DownloadAction": "https://tiles.allmaps.org/maps/aa2e2634252bed6f/{z}/{x}/{y}.png",
            },
            "default_style": {"opacity": 0.85, "allmaps_id": "aa2e2634252bed6f"},
        },
        {
            "id": "allmaps-rumsey-la-basin-wide",
            "dct_title_s": "Greater Los Angeles Basin, Beverly Hills & Pasadena Regional Map (Rumsey / Allmaps)",
            "dct_description_s": (
                "Regional historical street and electric railway map spanning Santa Monica to Pasadena and "
                "Hollywood to Inglewood across the Los Angeles Basin."
            ),
            "dct_provenance_s": "David Rumsey Map Collection / Allmaps",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["1928", "1920s"],
            "dct_spatial_sm": ["Los Angeles, California", "Beverly Hills, California", "Pasadena, California"],
            "dc_subject_sm": ["Regional maps", "Historical maps", "IIIF", "Allmaps"],
            "solr_year_i": 1928,
            "dcat_bbox": "ENVELOPE(-118.5294, -118.1505, 34.1316, 34.0255)",
            "bbox_array": [-118.5294, 34.0255, -118.1505, 34.1316],
            "layer_source_type": "allmaps",
            "dct_references_s": {
                "http://iiif.io/api/image": "https://www.davidrumsey.com/luna/servlet/iiif/RUMSEY~8~1~248636~5515985/info.json",
                "https://allmaps.org/annotation": "https://annotations.allmaps.org/maps/32707ca21965d674",
                "https://schema.org/DownloadAction": "https://tiles.allmaps.org/maps/32707ca21965d674/{z}/{x}/{y}.png",
            },
            "default_style": {"opacity": 0.80, "allmaps_id": "32707ca21965d674"},
        },
        # --- REMOTE OPEN-ACCESS GEOBLACKLIGHT WMS / XYZ / GEOJSON SERVICES ---
        {
            "id": "gbl-lacity-community-plans-wms",
            "dct_title_s": "City of Los Angeles Community Plan Areas (Official LA GeoHub Public WMS)",
            "dct_description_s": (
                "Live OGC Web Map Service (WMS) published by the City of Los Angeles Department of City Planning / "
                "BOE depicting the 35 Community Plan Areas of Los Angeles."
            ),
            "dct_provenance_s": "GeoBlacklight / City of Los Angeles",
            "layer_geom_type_s": "Polygon",
            "dct_temporal_sm": ["2025"],
            "dct_spatial_sm": ["Los Angeles, California"],
            "dc_subject_sm": ["PlanningCadastre", "Land use", "Zoning", "WMS"],
            "solr_year_i": 2025,
            "dcat_bbox": "ENVELOPE(-118.67, -118.15, 34.34, 33.70)",
            "bbox_array": [-118.67, 33.70, -118.15, 34.34],
            "layer_source_type": "wms",
            "dct_references_s": {
                "http://www.opengis.net/def/serviceType/ogc/wms": "https://maps.lacity.org/lahub/services/Boundaries/MapServer/WMSServer",
                "urn:wms:layers": "9",
            },
            "default_style": {"opacity": 0.70},
        },
        {
            "id": "gbl-usgs-3dep-hillshade-la",
            "dct_title_s": "USGS 3DEP LiDAR Elevation Hillshade — Los Angeles Basin & San Gabriel Mountains",
            "dct_description_s": (
                "Public-domain USGS 3D Elevation Program (3DEP) bare-earth hillshade service highlighting the "
                "Santa Monica Mountains, San Gabriel Mountains, Baldwin Hills, and Palos Verdes Peninsula."
            ),
            "dct_provenance_s": "GeoBlacklight / USGS National Map",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["2024"],
            "dct_spatial_sm": ["Los Angeles, California", "United States"],
            "dc_subject_sm": ["Elevation", "LiDAR", "Topography", "GeoscientificInformation"],
            "solr_year_i": 2024,
            "dcat_bbox": "ENVELOPE(-118.90, -117.65, 34.45, 33.65)",
            "bbox_array": [-118.67, 33.70, -118.05, 34.34],
            "layer_source_type": "xyz",
            "dct_references_s": {
                "https://schema.org/DownloadAction": "https://basemap.nationalmap.gov/arcgis/rest/services/USGSShadedReliefOnly/MapServer/tile/{z}/{y}/{x}"
            },
            "default_style": {"opacity": 0.55},
        },
        {
            "id": "gbl-usgs-historical-topo-la",
            "dct_title_s": "USGS National Map Topographic Contours & Hydrography — Southern California",
            "dct_description_s": (
                "Open-access USGS Topo raster tile service showing elevation contours, canyons, arroyos, "
                "and hydrographic features across Los Angeles and Santa Barbara counties."
            ),
            "dct_provenance_s": "GeoBlacklight / USGS",
            "layer_geom_type_s": "Raster",
            "dct_temporal_sm": ["2024"],
            "dct_spatial_sm": ["Los Angeles, California", "Santa Barbara, California"],
            "dc_subject_sm": ["Topographic maps", "Hydrography", "Elevation"],
            "solr_year_i": 2024,
            "dcat_bbox": "ENVELOPE(-120.65, -117.65, 34.65, 33.65)",
            "bbox_array": [-118.67, 33.70, -118.05, 34.34],
            "layer_source_type": "xyz",
            "dct_references_s": {
                "https://schema.org/DownloadAction": "https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}"
            },
            "default_style": {"opacity": 0.60},
        },
        {
            "id": "gbl-lacity-la-river-geojson",
            "dct_title_s": "Los Angeles River Channel Centerline (City of LA Hydrological Service)",
            "dct_description_s": (
                "Public hydrological vector centerline of the 51-mile Los Angeles River from Canoga Park through "
                "Glendale Narrows and Downtown Los Angeles to San Pedro Bay in Long Beach."
            ),
            "dct_provenance_s": "GeoBlacklight / City of Los Angeles",
            "layer_geom_type_s": "Line",
            "dct_temporal_sm": ["2023"],
            "dct_spatial_sm": ["Los Angeles, California", "Long Beach, California"],
            "dc_subject_sm": ["InlandWaters", "Rivers", "Hydrology", "Los Angeles River"],
            "solr_year_i": 2023,
            "dcat_bbox": "ENVELOPE(-118.61, -118.18, 34.20, 33.75)",
            "bbox_array": [-118.61, 33.75, -118.18, 34.20],
            "layer_source_type": "remote_geojson",
            "dct_references_s": {
                "http://geojson.org/geojson-spec.html": "/api/proxy/la-river-geojson"
            },
            "default_style": {"color": "#38bdf8", "opacity": 0.95, "weight": 3.5},
        },
    ]

    with conn.cursor() as cur:
        rows = []
        for rec in catalog_records:
            # Strict public-access verification before inserting
            access = rec.get("dct_accessRights_s", "Public")
            rights = rec.get("dc_rights_s", "Public")
            if access != "Public" or rights != "Public":
                continue
            rows.append(
                (
                    rec["id"],
                    rec["dct_title_s"],
                    rec["dct_description_s"],
                    "Public",
                    "Public",
                    rec["dct_provenance_s"],
                    rec["layer_geom_type_s"],
                    json.dumps(rec["dct_temporal_sm"]),
                    json.dumps(rec["dct_spatial_sm"]),
                    json.dumps(rec["dc_subject_sm"]),
                    rec["solr_year_i"],
                    rec["dcat_bbox"],
                    json.dumps(rec["bbox_array"]),
                    rec["layer_source_type"],
                    json.dumps(rec["dct_references_s"]),
                    json.dumps(rec.get("default_style", {})),
                )
            )
        execute_values(
            cur,
            """
            INSERT INTO geoblacklight_catalog (
                id, dct_title_s, dct_description_s, dct_accessRights_s, dc_rights_s,
                dct_provenance_s, layer_geom_type_s, dct_temporal_sm, dct_spatial_sm,
                dc_subject_sm, solr_year_i, dcat_bbox, bbox_array, layer_source_type,
                dct_references_s, default_style
            ) VALUES %s
            """,
            rows,
        )

        # Grant SELECT on all public spatial & catalog tables to sql_console_user
        cur.execute("GRANT USAGE ON SCHEMA public TO sql_console_user;")
        cur.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO sql_console_user;")
        cur.execute("GRANT ALL PRIVILEGES ON SCHEMA sandbox TO sql_console_user;")

    conn.commit()
    print(f"[seed] Registered {len(rows)} strictly Public GeoBlacklight catalog layers.")


def main():
    print("[seed] Waiting for PostGIS 16 on 127.0.0.1:5432...")
    wait_for_postgres()
    conn = psycopg2.connect(DB_DSN)
    try:
        init_schema(conn)
        with httpx.Client(follow_redirects=True, headers=HEADERS) as client:
            seed_la_vectors(conn, client)
            seed_ucsb_framefinder_la(conn, client)
        seed_geoblacklight_catalog(conn)
        print("[seed] PostGIS 16 database initialization complete!")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
