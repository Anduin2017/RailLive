"""Split offline vector tiles into scenery and wire OSM z=1..12 rails + unified precise stations."""
import copy
import json
from pathlib import Path

from index_rail_map import fields, varint

MAP = Path(__file__).resolve().parent / "map"
# Retire legacy /map/railway/ tiles completely: track/platform/subway geometry comes from
# z=1..12 /map/osm-rail/ vector tiles, and all stations come from /map/station-symbols/stations.geojson.
LEGACY_RAIL_LAYERS = {"rail", "platform", "railcluster", "subway", "railpoi0", "railpoi1"}
RAIL_POI_LAYERS = {"railpoi0", "railpoi1"}
REPLACED_BY_OSM = {"rail", "platform", "subway", "railcluster"}
FONT_STACK = ["Open Sans Regular", "Noto Sans Regular"]


def make_osm_layers():
    """4-tier LOD railway layers for OSM z=1..12 (extent=4096, buffer=128)."""
    layers = [
        {
            "id": "osm_platform",
            "type": "fill",
            "source": "osm-rail",
            "source-layer": "platform",
            "minzoom": 12,
            "paint": {
                "fill-antialias": True,
                "fill-color": "#cfc7be",
                "fill-outline-color": "#a69d93",
                "fill-opacity": {"stops": [[12, 0.55], [13.5, 0.92]]},
            },
        },
        {
            "id": "osm_subway",
            "type": "line",
            "source": "osm-rail",
            "source-layer": "subway",
            "minzoom": 11,
            "layout": {"line-cap": "round", "line-join": "round"},
            "paint": {
                "line-color": {"type": "identity", "property": "colour"},
                "line-opacity": {"stops": [[11, 0.18], [14, 0.42], [17, 0.55]]},
                "line-width": {"base": 1.2, "stops": [[11, 0.9], [14, 1.6], [17, 2.6]]},
            },
        },
        {
            "id": "osm_rail_yard",
            "type": "line",
            "source": "osm-rail",
            "source-layer": "rail",
            "minzoom": 11,
            "filter": ["in", "type", "YARD", "MINOR"],
            "layout": {"line-cap": "butt", "line-join": "round"},
            "paint": {
                "line-color": "#8e98a4",
                "line-opacity": {"stops": [[11, 0.55], [13, 0.88]]},
                "line-width": {"base": 1.2, "stops": [[11, 0.55], [13, 0.9], [15, 1.45], [17, 2.1]]},
            },
        },
        {
            "id": "osm_bridge_casing",
            "type": "line",
            "source": "osm-rail",
            "source-layer": "rail",
            "minzoom": 11,
            "filter": ["all", ["==", "brunnel", "bridge"], ["in", "type", "HSR", "RR", "R", "R2"]],
            "layout": {"line-cap": "butt", "line-join": "round"},
            "paint": {
                "line-color": "#4b5563",
                "line-opacity": {"stops": [[11, 0.45], [13, 0.85]]},
                "line-width": {"base": 1.2, "stops": [[11, 3.8], [13, 4.8], [15, 6.0], [17, 7.6]]},
            },
        },
        {
            "id": "osm_bridge_deck",
            "type": "line",
            "source": "osm-rail",
            "source-layer": "rail",
            "minzoom": 11,
            "filter": ["all", ["==", "brunnel", "bridge"], ["in", "type", "HSR", "RR", "R", "R2"]],
            "layout": {"line-cap": "butt", "line-join": "round"},
            "paint": {
                "line-color": "#f5f3ef",
                "line-width": {"base": 1.2, "stops": [[11, 2.6], [13, 3.4], [15, 4.4], [17, 5.6]]},
            },
        },
    ]

    specs = [
        ("r2", "R2", 6, "#48a842", "#7cc477", [[6, 0.8], [10, 1.25], [13, 1.7], [15, 2.2], [17, 2.8]]),
        ("r", "R", 1, "#2b9925", "#68be63", [[3, 0.7], [7, 1.3], [10, 1.7], [13, 2.0], [15, 2.5], [17, 3.2]]),
        ("rr", "RR", 1, "#f08c00", "#f6b352", [[3, 0.85], [7, 1.5], [10, 1.9], [13, 2.2], [15, 2.7], [17, 3.4]]),
        ("hsr", "HSR", 1, "#e62e00", "#f27255", [[3, 1.05], [7, 1.8], [10, 2.2], [13, 2.35], [15, 2.85], [17, 3.6]]),
    ]
    for slug, cls, minz, color, tunnel_color, width_stops in specs:
        layers.append({
            "id": f"osm_rail_{slug}_low",
            "type": "line",
            "source": "osm-rail",
            "source-layer": "rail",
            "minzoom": minz,
            "maxzoom": 11,
            "filter": ["==", "type", cls],
            "layout": {"line-cap": "round", "line-join": "round"},
            "paint": {"line-color": color, "line-width": {"base": 1.15, "stops": width_stops}},
        })
        layers.append({
            "id": f"osm_rail_{slug}_tunnel",
            "type": "line",
            "source": "osm-rail",
            "source-layer": "rail",
            "minzoom": 11,
            "filter": ["all", ["==", "type", cls], ["==", "brunnel", "tunnel"]],
            "layout": {"line-cap": "butt", "line-join": "round"},
            "paint": {
                "line-color": tunnel_color,
                "line-width": {"base": 1.15, "stops": width_stops},
                "line-dasharray": [2.5, 1.8],
            },
        })
        layers.append({
            "id": f"osm_rail_{slug}_surface",
            "type": "line",
            "source": "osm-rail",
            "source-layer": "rail",
            "minzoom": 11,
            "filter": ["all", ["==", "type", cls], ["!in", "brunnel", "tunnel"]],
            "layout": {"line-cap": "round", "line-join": "round"},
            "paint": {"line-color": color, "line-width": {"base": 1.15, "stops": width_stops}},
        })

    label_specs = [
        ("osm_subway_text", "subway", 14.5, None, {"type": "identity", "property": "colour"}, 10, 12),
        ("osm_rail_r2_text", "rail", 13, ["all", ["==", "type", "R2"], ["==", "trunk", "0"]], "#2b9925", 11, 13),
        ("osm_rail_r_text", "rail", 10.5, ["all", ["in", "type", "R", "R2"], ["==", "trunk", "1"]], "#24821f", 11.5, 13.5),
        ("osm_rail_rr_text", "rail", 10.5, ["==", "type", "RR"], "#d97706", 11.5, 13.5),
        ("osm_rail_hsr_text", "rail", 10, ["==", "type", "HSR"], "#d92600", 12, 14),
    ]
    for lid, sl, minz, flt, color, s1, s2 in label_specs:
        layer = {
            "id": lid,
            "type": "symbol",
            "source": "osm-rail",
            "source-layer": sl,
            "minzoom": minz,
            "layout": {
                "symbol-placement": "line",
                "symbol-spacing": 650,
                "text-field": "{name:zh}",
                "text-font": FONT_STACK,
                "text-size": {"base": 1, "stops": [[11, s1], [16, s2]]},
                "text-letter-spacing": 0.12,
                "text-padding": 14,
                "text-max-angle": 30,
                "text-rotation-alignment": "map",
                "text-pitch-alignment": "viewport",
            },
            "paint": {
                "text-color": color,
                "text-halo-color": "rgba(255,255,255,0.92)",
                "text-halo-width": 1.6,
                "text-halo-blur": 0.3,
            },
        }
        if flt is not None:
            layer["filter"] = flt
        layers.append(layer)

    return layers


def split_scenery_tile(tile):
    """Strip all legacy railway/station layers, retaining only geographical scenery."""
    scenery = bytearray()
    start = 0
    while start < len(tile):
        tag, pos = varint(tile, start)
        if tag != 26:  # MVT Tile.layers, length-delimited field 3
            raise ValueError(f"Unexpected tile field {tag}")
        size, pos = varint(tile, pos)
        end = pos + size
        name = next(value for key, value in fields(tile[pos:end]) if key == 1).decode()
        if name not in LEGACY_RAIL_LAYERS:
            scenery.extend(tile[start:end])
        start = end
    return scenery


def rewrite_station_layer(layer, layer_id, layer_filter, minzoom):
    """Convert a legacy vector-tile station layer onto the unified precise GeoJSON source."""
    out = copy.deepcopy(layer)
    out["id"] = layer_id
    out["source"] = "stations"
    out.pop("source-layer", None)
    out["minzoom"] = minzoom
    out["filter"] = layer_filter
    layout = out.get("layout")
    if isinstance(layout, dict) and "icon-image" in layout:
        layout["icon-image"] = ""
    return out


def build_split_style(style):
    """Transform offline-style.json into split-style.json using scenery + osm-rail + stations."""
    style = copy.deepcopy(style)
    source = style["sources"]["openmaptiles"]
    style["sources"] = {
        "scenery": {**source, "tiles": ["/map/scenery/{z}/{x}/{y}.pbf"]},
        "osm-rail": {
            "type": "vector",
            "tiles": ["/map/osm-rail/{z}/{x}/{y}.pbf"],
            "minzoom": 1,
            "maxzoom": 12,
            "bounds": [69, 17, 136, 56],
        },
        "stations": {
            "type": "geojson",
            "data": "/map/station-symbols/stations.geojson",
        },
    }

    new_layers = []
    osm_inserted = False
    for layer in style["layers"]:
        sl = layer.get("source-layer", "")
        if layer.get("source") == "openmaptiles" and sl not in LEGACY_RAIL_LAYERS:
            l2 = copy.deepcopy(layer)
            l2["source"] = "scenery"
            new_layers.append(l2)
        elif layer.get("source") == "openmaptiles" and sl in REPLACED_BY_OSM:
            if not osm_inserted:
                new_layers.extend(make_osm_layers())
                osm_inserted = True
        elif layer.get("source") == "openmaptiles" and sl == "railpoi1":
            # Stack stations by native zoom tier so medium zooms (z=5..6) stay uncluttered
            # while county stops appear at z=7+ and rescued metropolitan stops at z=9+.
            new_layers.append(rewrite_station_layer(
                layer, "station-pax-sub-LT", ["==", ["get", "group"], 2], minzoom=9,
            ))
            new_layers.append(rewrite_station_layer(
                layer, "station-pax-245-LT",
                ["all", ["==", ["get", "group"], 1], [">", ["%", ["get", "level"], 100], 6]],
                minzoom=7,
            ))
            new_layers.append(rewrite_station_layer(
                layer, "station-pax-mid-LT",
                ["all", ["==", ["get", "group"], 1], ["<=", ["%", ["get", "level"], 100], 6]],
                minzoom=5,
            ))
        elif layer.get("source") == "openmaptiles" and sl == "railpoi0":
            new_layers.append(rewrite_station_layer(
                layer, "station-pax-01-LT", ["==", ["get", "group"], 0], minzoom=3,
            ))
        else:
            new_layers.append(layer)
    style["layers"] = new_layers
    return style


def main():
    style = build_split_style(json.loads((MAP / "offline-style.json").read_text()))

    scenery_total = 0
    for src in (MAP / "tiles").glob("*/*/*.pbf"):
        data = split_scenery_tile(src.read_bytes())
        path = MAP / "scenery" / src.relative_to(MAP / "tiles")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        scenery_total += len(data)
    (MAP / "split-style.json").write_text(json.dumps(style, ensure_ascii=False, separators=(",", ":")))
    print(f"Scenery {scenery_total:,} bytes (legacy /map/railway/ tiles retired)")


if __name__ == "__main__":
    main()
