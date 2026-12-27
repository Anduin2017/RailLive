"""Read-only SQLite runtime readers and span-flag helpers for osm-routes.sqlite."""
from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import json
import sqlite3
from typing import Dict, List, Optional, Sequence

from .geometry import FLAG_DIRECTED, FLAG_OSM_ROUTED, OSM_ROUTES, unpack_json_raw, unpack_track_arrays


def flags_for_range(spans: Sequence[Sequence], d_start: float, d_end: float) -> int:
    """Weighted dominant track flags bitmask across distance range [d_start, d_end]."""
    if not spans:
        return 0
    if d_end <= d_start:
        for _, _, a, b, flg in spans:
            if a <= d_start <= b:
                return int(flg)
        return int(spans[-1][4])
    tot = osm_w = dir_w = 0.0
    for _, _, a, b, flg in spans:
        ov = min(d_end, b) - max(d_start, a)
        if ov <= 0.0:
            continue
        tot += ov
        if flg & FLAG_OSM_ROUTED:
            osm_w += ov
        if flg & FLAG_DIRECTED:
            dir_w += ov
    if tot <= 0.0:
        return int(spans[0][4])
    out = 0
    if osm_w / tot >= 0.5:
        out |= FLAG_OSM_ROUTED
    if dir_w / tot >= 0.5:
        out |= FLAG_DIRECTED
    return out


@lru_cache(maxsize=1)
def _osm_routes_enabled() -> bool:
    if not OSM_ROUTES.is_file():
        return False
    try:
        with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
            row = db.execute('SELECT enabled FROM meta').fetchone()
            return bool(row and row[0])
    except sqlite3.Error:
        return False


@lru_cache(maxsize=1)
def _dispatched_trip_keys() -> frozenset:
    if not _osm_routes_enabled():
        return frozenset()
    with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
        return frozenset(r[0] for r in db.execute("SELECT shape FROM shape_routes WHERE shape LIKE 'trip:%'"))


def has_trip_route(trip: str) -> bool:
    return bool(trip and f'trip:{trip}' in _dispatched_trip_keys())


def load_trip_route(trip: str, shape: str):
    """Return per-trip dispatched platform route when present, else shared shape route."""
    if has_trip_route(trip):
        return load_shape_route(f'trip:{trip}')
    return load_shape_route(shape)


@lru_cache(maxsize=256)
def load_shape_route(shape: str):
    """Return (ds, coords, spans, inferred_legs, directed, osm_routed) or None."""
    if not shape or not _osm_routes_enabled():
        return None
    with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
        row = db.execute(
            'SELECT track, spans, inferred_legs, directed, osm_routed FROM shape_routes WHERE shape=?',
            (shape,),
        ).fetchone()
    if not row:
        return None
    ds, coords = unpack_track_arrays(row[0])
    return (
        ds, coords, unpack_json_raw(row[1]),
        unpack_json_raw(row[2]) if row[2] is not None else None,
        bool(row[3]), bool(row[4]),
    )


@lru_cache(maxsize=256)
def load_display_route(trip: str, seq: int):
    """Return (path, spans, directed, osm_routed) or None."""
    if not _osm_routes_enabled():
        return None
    with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
        row = db.execute(
            'SELECT track, spans, directed, osm_routed FROM display_routes WHERE trip=? AND seq=?',
            (trip, seq),
        ).fetchone()
    if not row:
        return None
    ds, coords = unpack_track_arrays(row[0])
    path = [[d, pt[0], pt[1]] for d, pt in zip(ds, coords)]
    return path, unpack_json_raw(row[1]), bool(row[2]), bool(row[3])


@lru_cache(maxsize=1)
def load_osm_route_summary():
    if not _osm_routes_enabled():
        return None
    with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
        row = db.execute('SELECT json FROM summary').fetchone()
        return json.loads(row[0]) if row else None


@lru_cache(maxsize=512)
def load_diagram_exclusions(line_name: str) -> Optional[Dict[str, List[int]]]:
    """Return {trip_id: [from_seq, ...]} of OSM-verified off-line legs for a canonical line name."""
    if not line_name or not _osm_routes_enabled():
        return None
    try:
        with closing(sqlite3.connect(f'{OSM_ROUTES.as_uri()}?mode=ro', uri=True)) as db:
            row = db.execute('SELECT json FROM diagram_exclusions WHERE line_name=?', (line_name,)).fetchone()
            return json.loads(row[0]) if row else None
    except sqlite3.Error:
        return None
