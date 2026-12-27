"""Snap nationwide train trajectories onto real OSM railway switch topology.

Thin backwards-compatible CLI and re-export facade over the `osm_routing` package:
  - `osm_routing.geometry`: packing, metric math, DP simplification, hooks, stop reparameterization
  - `osm_routing.graph`: directed edge-state OSM railway graph, double-track & <= 42 deg turnouts
  - `osm_routing.matcher`: stop-anchored 3-tier corridor A*, guarded Pass 2 & rescue split
  - `osm_routing.pipeline`: build orchestration, content-hashed cache, SQLite I/O & runtime readers
"""
from osm_routing import (  # noqa: F401
    ALGO_VERSION,
    DEG_M,
    EARTH_M,
    FLAG_DIRECTED,
    FLAG_OSM_ROUTED,
    MIXED_CONV_ON_HSR_LINES,
    OSM_ROUTES,
    ROOT,
    DirEdge,
    OsmRailGraph,
    adaptive_simplify_dp_m,
    angle_diff,
    bearing_deg,
    build,
    chord_bearing_from_start,
    chord_bearing_to_end,
    classify_train_tier,
    compute_cache_key,
    decode_microdeg,
    detect_reversals,
    dispatch_hub_platforms,
    dist_m,
    flags_for_range,
    gtfs_dist_m,
    has_trip_route,
    inject_stops_into_polyline,
    is_fast_train_number,
    load_display_route,
    load_osm_route_summary,
    load_shape_route,
    load_trip_route,
    main,
    match_corridor,
    meters_xy,
    normalize_train_tier,
    pack_blob,
    pack_json_raw,
    pack_track_arrays,
    point_seg_dist_m,
    polyline_cum_m,
    polyline_length_m,
    project_point_on_polyline,
    reparameterize_chunk_with_stops,
    resolve_osm_archive,
    sanitize_way_zfolds,
    simplify_dp_m,
    splice_station_departure,
    split_span_into_chunks,
    stitch_display_seams,
    stitch_shape_internal_seams,
    strip_endpoint_hooks,
    unpack_blob,
    unpack_json_raw,
    unpack_track_arrays,
)

if __name__ == '__main__':
    main()
